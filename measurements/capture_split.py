"""运行 QMI8658A 分路测试并保存逐样本 CSV 和统计。"""
import argparse
import csv
from datetime import datetime
import json
from pathlib import Path
import statistics
import struct
import time
import zlib

import serial

FRAME = struct.Struct("<2scBII6h")
PACKET_MAGIC = b"\xff\x5aQM"
PACKET_HEADER = struct.Struct("<4sIH")
PACKET_CRC = struct.Struct("<I")
RATES = (56.05, 112.1, 224.2, 448.4, 896.8, 1793.6, 3587.2)
MASK = (1 << 24) - 1
SCALES = (8192, 8192, 8192, 128, 128, 128)


def receive(port, raw_output, deadline, packet_mode, transport):
    buffer = bytearray()
    last_data = time.monotonic()
    while time.monotonic() < deadline:
        try:
            chunk = port.read(max(1, min(port.in_waiting, 65536)))
        except (serial.SerialException, OSError) as error:
            transport["serial_error"] = str(error)
            return
        if chunk:
            last_data = time.monotonic()
            raw_output.write(chunk)
            buffer.extend(chunk)
        if not buffer:
            continue
        expired = time.monotonic() - last_data >= 0.5
        yield from decode_buffer(buffer, expired, packet_mode, transport)


def decode_buffer(buffer, expired, packet_mode, transport):
    """解析串口缓冲区并保留尚未收齐的数据。"""
    offset = 0
    while offset < len(buffer):
        remaining = len(buffer) - offset
        if packet_mode and buffer[offset] == 0xFF:
            if remaining < len(PACKET_MAGIC) and not expired:
                break
            if buffer.startswith(PACKET_MAGIC, offset):
                if remaining < PACKET_HEADER.size:
                    if not expired:
                        break
                    transport["invalid_packets"] += 1
                else:
                    _, sequence, length = PACKET_HEADER.unpack_from(buffer, offset)
                    payload = offset + PACKET_HEADER.size
                    end = payload + length
                    if not FRAME.size <= length <= 32 * FRAME.size or length % FRAME.size:
                        transport["invalid_packets"] += 1
                    elif remaining < PACKET_HEADER.size + length + PACKET_CRC.size:
                        if not expired:
                            break
                        transport["invalid_packets"] += 1
                    elif zlib.crc32(buffer[offset + len(PACKET_MAGIC):end]) != PACKET_CRC.unpack_from(buffer, end)[0]:
                        transport["crc_errors"] += 1
                    else:
                        frames = tuple(FRAME.iter_unpack(buffer[payload:end]))
                        if all(marker == b"\xff\xa5" and sensor in (b"A", b"B")
                               and reserved == 0 and tick <= MASK
                               for marker, sensor, reserved, _, tick, *_ in frames):
                            yield sequence, frames
                        else:
                            transport["invalid_packets"] += 1
                        offset = end + PACKET_CRC.size
                        continue
        elif buffer[offset] == 0xFF:
            if remaining < 2 and not expired:
                break
            if buffer.startswith(b"\xff\xa5", offset):
                if remaining < FRAME.size and not expired:
                    break
                if remaining >= FRAME.size:
                    _, sensor, reserved, board_us, tick, *axes = FRAME.unpack_from(buffer, offset)
                    if sensor in (b"A", b"B") and reserved == 0 and tick <= MASK:
                        yield sensor.decode(), board_us, tick, axes
                        offset += FRAME.size
                        continue
        elif buffer[offset] == ord("#"):
            end = buffer.find(b"\n", offset)
            if end < 0 and remaining <= 512 and not expired:
                break
            if 0 <= end - offset <= 512 and buffer.find(b"\xff", offset, end) == -1:
                yield bytes(buffer[offset:end]).decode("ascii", errors="replace").rstrip()
                offset = end + 1
                continue
        offset += 1
    del buffer[:offset]


def measure(port, command, prefix, packet_mode):
    values = {"A": [], "B": []}
    summaries, diagnostics = {}, []
    confirmed = False
    done = None
    transport = {"accepted_packets": 0, "crc_errors": 0, "invalid_packets": 0,
                 "out_of_order_packets": 0, "sequence_gaps": 0}
    next_sequence = 0
    with prefix.with_suffix(".bin").open("wb") as raw, \
            prefix.with_suffix(".csv").open("w", newline="", encoding="utf-8") as samples:
        writer = csv.writer(samples)
        writer.writerow(("传感器", "板端时间_us", "芯片计数",
                         "AX_g", "AY_g", "AZ_g", "GX_dps", "GY_dps", "GZ_dps",
                         "AX_原始", "AY_原始", "AZ_原始", "GX_原始", "GY_原始", "GZ_原始"))
        port.write((command + "\n").encode("ascii"))
        for event in receive(port, raw, time.monotonic() + 38, packet_mode, transport):
            if isinstance(event, str):
                diagnostics.append(event)
                print(event, flush=True)
                fields = event.split()
                if fields[0] == "#START":
                    confirmed = "".join(fields[1:]) == command
                if fields[0] in ("#END", "#DONE") and confirmed:
                    try:
                        start = 2 if fields[0] == "#END" else 1
                        stats = dict((name, int(value)) for name, value in
                                     (field.split("=", 1) for field in fields[start:]))
                        if fields[0] == "#END" and fields[1] in values and stats["elapsed_us"] > 0:
                            if {"samples", "missed", "retries", "max_us"} <= stats.keys():
                                summaries[fields[1]] = stats
                        if fields[0] == "#DONE" and "usb_rejected_bytes" in stats:
                            if not packet_mode or {"packets", "rejected_packets", "rejected_samples"} <= stats.keys():
                                done = stats
                                break
                    except (ValueError, KeyError, IndexError):
                        continue
            elif confirmed:
                if packet_mode:
                    sequence, frames = event
                    if sequence < next_sequence:
                        transport["out_of_order_packets"] += 1
                        continue
                    transport["accepted_packets"] += 1
                    transport["sequence_gaps"] += sequence - next_sequence
                    next_sequence = sequence + 1
                    decoded = ((sensor.decode(), board_us, tick, axes)
                               for _, sensor, _, board_us, tick, *axes in frames)
                else:
                    decoded = (event,)
                for sensor, board_us, tick, axes in decoded:
                    physical = tuple(value / scale for value, scale in zip(axes, SCALES, strict=True))
                    writer.writerow((sensor, board_us, tick, *physical, *axes))
                    values[sensor].append((tick, physical))

    for label, summary in summaries.items():
        measured = values[label]
        summary["board_hz"] = summary["samples"] * 1e6 / summary["elapsed_us"]
        summary["pc_hz"] = len(measured) * 1e6 / summary["elapsed_us"]
        summary["pc_samples"] = len(measured)
        if command[3] == "Y":
            summary["usb_missing_samples"] = summary["samples"] - len(measured)
        if measured:
            ticks, points = zip(*measured)
            summary["pc_internal_gaps"] = sum(
                max(0, ((next_tick - tick) & MASK) - 1)
                for tick, next_tick in zip(ticks, ticks[1:])
            )
            summary["accel_norm_median_g"] = statistics.median(
                sum(component ** 2 for component in point[:3]) ** .5 for point in points
            )
            summary["gyro_medians_dps"] = [statistics.median(axis) for axis in zip(*points)][3:]
    if done is not None and packet_mode:
        transport["trailing_missing_packets"] = max(0, done["packets"] - next_sequence)
        transport["missing_packets"] = transport["sequence_gaps"] + transport["trailing_missing_packets"]
        transport.update(done)
    result = {"command": command, "nominal_hz": RATES[int(command[1])],
              "diagnostics": diagnostics, "sensors": summaries,
              "usb_rejected_bytes": None if done is None else done["usb_rejected_bytes"]}
    if packet_mode or "serial_error" in transport:
        result["usb"] = transport
    prefix.with_suffix(".json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summaries, ensure_ascii=False), flush=True)
    if packet_mode:
        print(json.dumps(transport, ensure_ascii=False), flush=True)
    if done is None:
        detail = transport.get("serial_error", "未收到完整的板端统计")
        raise RuntimeError(f"{command} {detail}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", default="COM5")
    parser.add_argument("--output", type=Path, default=Path("measurements"))
    parser.add_argument("commands", nargs="+", help="例如 A0LY B4FY D3FY")
    args = parser.parse_args()
    for command in args.commands:
        if (len(command) != 4
                or command[0] not in "ABD" or command[1] not in "0123456"
                or command[2] not in "LSHKFP" or command[3] not in "YN"):
            parser.error(f"无效命令 {command}")
    output = args.output / datetime.now().strftime("split-%Y%m%d-%H%M%S-%f")
    output.mkdir(parents=True)
    print(output.resolve(), flush=True)
    port = serial.Serial(port=None, baudrate=115200, timeout=.03, write_timeout=1)
    port.port, port.dtr, port.rts = args.port, True, False
    with port:
        port.reset_input_buffer()
        port.write(b"?\n")
        for _ in range(40):
            ready = port.readline().strip()
            if ready.startswith(b"#READY"):
                break
        else:
            raise RuntimeError("未收到分路测试固件应答")
        packet_mode = ready == b"#READY minimal-test 4"
        repetitions = {}
        for command in args.commands:
            repetitions[command] = repetitions.get(command, 0) + 1
            attempt = repetitions[command]
            prefix = output / (command if attempt == 1 else f"{command}-{attempt}")
            measure(port, command, prefix, packet_mode)


if __name__ == "__main__":
    main()
