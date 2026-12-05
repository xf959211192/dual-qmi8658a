"""现有精简 CRC 固件的 Windows 六轴采集上位机。"""
import csv
from dataclasses import dataclass, field
from datetime import datetime
import queue
import threading
import time
import tkinter as tk
from tkinter import filedialog, ttk

import serial
from serial.tools import list_ports

from measurements.capture_split import RATES, SCALES, decode_buffer

READY = "#READY minimal-test 4"
ROUTES = {"双路 A+B": "D", "仅 A 路": "A", "仅 B 路": "B"}
SPI = {"标准逐读": "L", "快速逐读": "F"}
AXES = ("AX", "AY", "AZ", "GX", "GY", "GZ")


def format_rate(rate):
    return f"{rate:.2f}".rstrip("0").rstrip(".") + " Hz"


@dataclass(frozen=True)
class FirmwareCapabilities:
    rates: dict[str, float]
    round_seconds: float
    scales: tuple[int, ...]
    reported: bool

    def rate_labels(self):
        return {format_rate(rate): code for code, rate in self.rates.items()}


LEGACY = FirmwareCapabilities(dict(zip("0123456", RATES)), 12, SCALES, False)


def parse_capabilities(line):
    parts = line.split()
    if len(parts) < 2 or parts[0] != "#CAPS":
        raise RuntimeError("固件能力协议版本缺失")
    _, version, *fields = parts
    if version != "1":
        raise RuntimeError(f"固件能力协议版本不受支持（{version}）")
    try:
        settings = dict(field.split("=", 1) for field in fields)
        rates = {}
        for entry in settings["rates"].split(","):
            code, value = entry.split(":", 1)
            centihertz = int(value)
            if (len(code) != 1 or code not in "0123456789" or code in rates
                    or not 0 < centihertz <= 0xFFFFFFFF):
                raise ValueError(entry)
            rates[code] = centihertz / 100
        round_ms = int(settings["round_ms"])
        accel = int(settings["accel_lsb_g"])
        gyro = int(settings["gyro_lsb_dps"])
        if (len(set(rates.values())) != len(rates)
                or not all(0 < value <= 0xFFFFFFFF for value in (round_ms, accel, gyro))):
            raise ValueError("频率或换算参数")
        return FirmwareCapabilities(rates, round_ms / 1000, (accel,) * 3 + (gyro,) * 3, True)
    except (KeyError, ValueError, OverflowError) as error:
        raise RuntimeError("固件能力信息格式有误") from error


def fields_to_counts(fields, required):
    try:
        counts = dict((name, int(value)) for name, value in
                      (field.split("=", 1) for field in fields))
    except ValueError:
        return None
    if required <= counts.keys() and all(value >= 0 for value in counts.values()):
        return counts
    return None


@dataclass
class Channel:
    count: int = 0
    first_us: int = 0
    span_us: int = 0
    latest: tuple = ()
    initialization: str = "等待初始化"
    path: str = ""
    summary: dict = field(default_factory=dict)

    def statistics(self):
        if self.summary:
            elapsed = self.summary["elapsed_us"]
            return (self.count * 1e6 / elapsed, self.summary["missed"],
                    max(0, self.summary["samples"] - self.count))
        if self.span_us >= 250_000:
            return (self.count - 1) * 1e6 / self.span_us, None, None
        return None, None, None


class AcquisitionRound:
    def __init__(self, number, command, capabilities=LEGACY):
        self.number = number
        self.command = command
        self.rate = capabilities.rates[command[1]]
        self.scales = capabilities.scales
        self.confirmed = False
        self.done = None
        self.next_sequence = 0
        self.accepted = 0
        self.gaps = 0
        self.duplicates = 0
        self.transport = {"crc_errors": 0, "invalid_packets": 0}
        self.channels = {name: Channel() for name in ("A", "B")}
        for name, channel in self.channels.items():
            if command[0] not in (name, "D"):
                channel.initialization = "本轮未选择"

    def consume_line(self, line):
        kind, *fields = line.split()
        if kind == "#INIT" and len(fields) >= 3 and fields[0] in self.channels:
            self.channels[fields[0]].initialization = " ".join(fields[1:3])
        if kind == "#SPIPATH" and len(fields) == 2 and fields[0] in self.channels:
            self.channels[fields[0]].path = {"SINGLE": "逐读", "OFF": "未启用"}.get(fields[1], fields[1])
        if kind == "#START":
            if "".join(fields) != self.command:
                raise RuntimeError(f"收到其他采集命令的应答（{line}）")
            self.confirmed = True
        if not self.confirmed:
            return
        if kind == "#END" and len(fields) > 1 and fields[0] in self.channels:
            counts = fields_to_counts(fields[1:], {"elapsed_us", "samples", "missed"})
            if counts and counts["elapsed_us"] > 0:
                self.channels[fields[0]].summary = counts
        if kind == "#DONE":
            self.done = fields_to_counts(fields, {"packets", "rejected_packets", "rejected_samples"})

    def consume_packet(self, sequence, frames, writer):
        if not self.confirmed or self.done is not None:
            return
        if sequence < self.next_sequence:
            self.duplicates += 1
            return
        self.accepted += 1
        self.gaps += sequence - self.next_sequence
        self.next_sequence = sequence + 1
        rows = []
        for _, label, _, board_us, tick, *axes in frames:
            name = label.decode("ascii")
            channel = self.channels[name]
            physical = tuple(value / scale for value, scale in zip(axes, self.scales))
            if channel.count == 0:
                channel.first_us = board_us
            channel.count += 1
            channel.span_us = (board_us - channel.first_us) & 0xFFFFFFFF
            channel.latest = physical
            if writer is not None:
                rows.append((self.number, self.rate, name, board_us, tick, sequence, *physical, *axes))
        if writer is not None:
            writer.writerows(rows)

    def snapshot(self):
        channels = {}
        for name, channel in self.channels.items():
            rate, missed, usb_missing = channel.statistics()
            channels[name] = (channel.initialization, channel.path, channel.count,
                              rate, missed, usb_missing, channel.latest)
        tail = None if self.done is None else max(0, self.done["packets"] - self.next_sequence)
        rejected = None if self.done is None else self.done["rejected_packets"]
        return (self.number, self.command, self.confirmed, channels, self.accepted,
                self.transport["crc_errors"], self.transport["invalid_packets"],
                self.gaps, tail, self.duplicates, rejected)


class SerialWorker:
    def __init__(self, port_name, events):
        self.name = port_name
        self.events = events
        self.actions = queue.Queue()
        self.closed = threading.Event()
        self.capture = None
        self.writer = None
        self.wanted = None
        self.current = None
        self.number = 0
        self.thread = threading.Thread(target=self.run, daemon=True)
        self.thread.start()

    def emit(self, kind, value):
        self.events.put((kind, value))

    def drain_actions(self, port):
        while True:
            try:
                kind, value = self.actions.get_nowait()
            except queue.Empty:
                return
            if kind == "start":
                self.wanted, path = value
                if path:
                    self.capture = open(path, "w", encoding="utf-8-sig", newline="")
                    self.writer = csv.writer(self.capture)
                    self.writer.writerow(("轮次", "标称采样率_Hz", "传感器", "板端时间_us",
                                          "芯片计数", "USB包序号", "AX_g", "AY_g", "AZ_g",
                                          "GX_dps", "GY_dps", "GZ_dps",
                                          *(f"{axis}_原始" for axis in AXES)))
            elif kind == "change":
                if self.wanted is not None:
                    self.wanted = value
            elif kind == "stop":
                self.wanted = None
                if self.current is not None:
                    # 固件在当前采样轮中轮询单字节停止命令，收到后立即收尾。
                    port.write(b"X\n")

    def close_csv(self):
        if self.capture is not None:
            self.capture.close()
            self.capture = self.writer = None

    def handshake(self, port):
        deadline = time.monotonic() + 18
        last_query = float("-inf")
        last_received = time.monotonic()
        buffer = bytearray()
        transport = {"crc_errors": 0, "invalid_packets": 0}
        version_confirmed = False
        while not self.closed.is_set() and time.monotonic() < deadline:
            if not version_confirmed and time.monotonic() - last_query >= 2:
                port.write(b"?\n")
                last_query = time.monotonic()
            chunk = port.read(max(1, min(port.in_waiting, 65536)))
            if chunk:
                buffer.extend(chunk)
                last_received = time.monotonic()
            for event in decode_buffer(buffer, time.monotonic() - last_received >= .5, True, transport):
                if not isinstance(event, str):
                    continue
                if event.startswith("#READY"):
                    if event != READY:
                        raise RuntimeError(f"USB 采集协议不兼容（{event}）")
                    if not version_confirmed:
                        version_confirmed = True
                        deadline = time.monotonic() + 3
                        port.write(b"!\n")
                elif version_confirmed:
                    if event == "#CAPS" or event.startswith("#CAPS "):
                        return parse_capabilities(event)
                    if event == "#ERROR command":
                        return LEGACY
        if not self.closed.is_set():
            detail = "已识别数据协议，但未收到档位信息" if version_confirmed else "未收到精简 CRC 固件应答"
            raise RuntimeError(detail)
        return None

    def collect(self, port, capabilities):
        buffer = bytearray()
        idle_counts = {"crc_errors": 0, "invalid_packets": 0}
        last_received = time.monotonic()
        last_update = 0
        deadline = 0
        while not self.closed.is_set():
            self.drain_actions(port)
            now = time.monotonic()
            if self.current is None and self.wanted is not None:
                self.number += 1
                self.current = AcquisitionRound(self.number, self.wanted, capabilities)
                port.write((self.wanted + "\n").encode("ascii"))
                deadline = now + capabilities.round_seconds + 23
                self.emit("round", self.current.snapshot())

            chunk = port.read(max(1, min(port.in_waiting, 65536)))
            now = time.monotonic()
            if chunk:
                buffer.extend(chunk)
                last_received = now
            counters = self.current.transport if self.current else idle_counts
            for event in decode_buffer(buffer, now - last_received >= .5, True, counters):
                if isinstance(event, str):
                    if not event.startswith(("#READY", "#ERROR")):
                        self.emit("log", event)
                    if self.current is not None and self.current.done is None:
                        if event == "#ERROR command":
                            raise RuntimeError("固件拒绝了采集命令")
                        self.current.consume_line(event)
                elif self.current is not None:
                    self.current.consume_packet(*event, self.writer)

            current = self.current
            if current is None:
                if self.wanted is None:
                    self.close_csv()
                continue
            if current.done is not None:
                self.emit("round", current.snapshot())
                if self.capture is not None:
                    self.capture.flush()
                self.current = None
                self.drain_actions(port)
                if self.wanted == current.command and not current.next_sequence:
                    self.emit("log", "本轮没有收到有效样本，连续采集已停止。")
                    self.wanted = None
                if self.wanted is None:
                    self.close_csv()
                    self.emit("idle", None)
            elif now >= deadline:
                raise RuntimeError(f"采集命令 {current.command} 超时，未收到完整轮次统计")
            elif now - last_update >= .15:
                self.emit("round", current.snapshot())
                last_update = now

    def run(self):
        reason = "串口已断开"
        try:
            port = serial.Serial(port=None, baudrate=115200, timeout=.04, write_timeout=1)
            # 与已实测的采集脚本使用相同的 USB 控制线状态。
            port.port, port.dtr, port.rts = self.name, True, False
            with port:
                port.reset_input_buffer()
                capabilities = self.handshake(port)
                if capabilities is not None:
                    self.emit("connected", (self.name, capabilities))
                    self.collect(port, capabilities)
        except (serial.SerialException, OSError, RuntimeError) as error:
            reason = str(error)
        finally:
            try:
                self.close_csv()
            except OSError as error:
                reason += f" · 保存 CSV 失败（{error}）"
            self.emit("disconnected", reason)


class MainWindow:
    def __init__(self, root):
        self.root = root
        self.worker = None
        self.events = queue.Queue()
        self.connected = False
        self.capturing = False
        self.stopping = False
        self.closing = False
        self.csv_path = None
        self.port = tk.StringVar()
        self.route = tk.StringVar(value=next(iter(ROUTES)))
        self.capabilities = LEGACY
        self.rates = self.capabilities.rate_labels()
        self.rate = tk.StringVar(value=next(iter(self.rates)))
        self.spi = tk.StringVar(value=next(iter(SPI)))
        self.link_status = tk.StringVar(value="串口未连接")
        self.round_status = tk.StringVar(value="等待采集")
        self.usb_status = tk.StringVar(value="等待 USB 数据")
        self.file_status = tk.StringVar(value="仅监看")
        self.channel_labels = {}
        root.title("双 QMI8658A 六轴采集")
        root.geometry("980x615")
        root.minsize(825, 530)
        root.option_add("*Font", "{Microsoft YaHei UI} 10")
        root.protocol("WM_DELETE_WINDOW", self.close)
        self.build()
        self.refresh_ports()
        self.update_controls()
        root.after(80, self.poll)

    def build(self):
        panel = ttk.Frame(self.root, padding=16)
        panel.pack(fill="both", expand=True)
        ttk.Label(panel, text="双 QMI8658A 六轴采集",
                  font=("Microsoft YaHei UI", 17, "bold")).pack(anchor="w")
        serial_bar = ttk.Frame(panel)
        serial_bar.pack(fill="x", pady=(12, 6))
        ttk.Label(serial_bar, text="串口").pack(side="left", padx=(0, 6))
        self.ports = ttk.Combobox(serial_bar, textvariable=self.port, width=10, state="readonly")
        self.ports.pack(side="left")
        self.refresh_button = ttk.Button(serial_bar, text="刷新", command=self.refresh_ports)
        self.refresh_button.pack(side="left", padx=6)
        self.connect_button = ttk.Button(serial_bar, text="连接", command=self.toggle_link)
        self.connect_button.pack(side="left")
        ttk.Label(serial_bar, textvariable=self.link_status).pack(side="left", padx=12)

        controls = ttk.Frame(panel)
        controls.pack(fill="x", pady=(0, 6))
        for label, variable, options, width in (
                ("采集路数", self.route, tuple(ROUTES), 11),
                ("采样率", self.rate, tuple(self.rates), 12),
                ("SPI", self.spi, tuple(SPI), 10)):
            ttk.Label(controls, text=label).pack(side="left", padx=(0, 5))
            menu = ttk.Combobox(controls, textvariable=variable, values=options,
                                width=width, state="readonly")
            menu.pack(side="left", padx=(0, 10))
            menu.bind("<<ComboboxSelected>>", self.change_settings)
            if variable is self.rate:
                self.rate_menu = menu
        self.start_button = ttk.Button(controls, text="开始采集", command=self.toggle_capture)
        self.start_button.pack(side="left")
        self.file_button = ttk.Button(controls, text="选择 CSV", command=self.choose_file)
        self.file_button.pack(side="left", padx=6)
        self.clear_file = ttk.Button(controls, text="清除 CSV", width=8, command=self.clear_path)
        self.clear_file.pack(side="left")
        self.clear_log_button = ttk.Button(controls, text="清空日志", command=self.clear_log)
        self.clear_log_button.pack(side="left", padx=(6, 0))

        ttk.Label(panel, textvariable=self.round_status).pack(anchor="w")
        ttk.Label(panel, textvariable=self.usb_status).pack(anchor="w", pady=(2, 0))
        ttk.Label(panel, textvariable=self.file_status).pack(anchor="w", pady=(2, 0))
        channels = ttk.Frame(panel)
        channels.pack(fill="x", pady=10)
        for column, name in enumerate(("A", "B")):
            channels.columnconfigure(column, weight=1, uniform="sensor")
            frame = ttk.LabelFrame(channels, text=f"传感器 {name}", padding=8)
            frame.grid(row=0, column=column, padx=(0, 8) if not column else (0, 0), sticky="nsew")
            status = tk.StringVar(value="等待采集")
            counts = tk.StringVar()
            ttk.Label(frame, textvariable=status).grid(row=0, column=0, columnspan=3, sticky="w")
            ttk.Label(frame, textvariable=counts).grid(row=1, column=0, columnspan=3, sticky="w")
            values = []
            for index, axis in enumerate(AXES):
                frame.columnconfigure(index % 3, weight=1)
                unit = "g" if index < 3 else "°/s"
                value = tk.StringVar(value=f"{axis}  — {unit}")
                ttk.Label(frame, textvariable=value).grid(row=2 + index // 3, column=index % 3,
                                                          sticky="w", pady=3)
                values.append(value)
            self.channel_labels[name] = status, counts, values
        log_panel = ttk.LabelFrame(panel, text="串口日志", padding=5)
        log_panel.pack(fill="both", expand=True)
        self.log = tk.Text(log_panel, height=7, wrap="word", state="disabled")
        scroll = ttk.Scrollbar(log_panel, command=self.log.yview)
        self.log.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.log.pack(fill="both", expand=True)

    def refresh_ports(self):
        try:
            names = sorted(port.device for port in list_ports.comports())
        except (OSError, serial.SerialException) as error:
            self.log_line(str(error))
            return
        self.ports["values"] = names
        if self.port.get() not in names:
            self.port.set("COM5" if "COM5" in names else next(iter(names), ""))

    def choose_file(self):
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        path = filedialog.asksaveasfilename(defaultextension=".csv", initialfile=f"QMI8658A-{stamp}.csv",
                                            filetypes=[("CSV 文件", "*.csv")])
        if path:
            self.csv_path = path
            self.file_status.set(path)
        self.update_controls()

    def clear_path(self):
        self.csv_path = None
        self.file_status.set("仅监看")
        self.update_controls()

    def clear_log(self):
        self.log.configure(state="normal")
        self.log.delete("1.0", "end")
        self.log.configure(state="disabled")

    def command(self):
        rate_code = self.rates[self.rate.get()]
        return f"{ROUTES[self.route.get()]}{rate_code}{SPI[self.spi.get()]}Y"

    def set_capabilities(self, capabilities):
        self.capabilities = capabilities
        self.rates = capabilities.rate_labels()
        self.rate_menu.configure(values=tuple(self.rates))
        if self.rate.get() not in self.rates:
            self.rate.set(next(iter(self.rates)))

    def toggle_link(self):
        if self.worker is not None:
            self.link_status.set("正在断开")
            self.connect_button.state(["disabled"])
            self.worker.closed.set()
        elif self.port.get():
            self.link_status.set(f"{self.port.get()} · 正在识别固件")
            self.worker = SerialWorker(self.port.get(), self.events)
            self.update_controls()
        else:
            self.link_status.set("请选择串口")

    def toggle_capture(self):
        if self.capturing:
            self.stopping = True
            self.round_status.set("正在停止 · 已发送停止命令")
            self.worker.actions.put(("stop", None))
        else:
            self.capturing = True
            self.round_status.set("正在启动 · 等待固件初始化")
            self.worker.actions.put(("start", (self.command(), self.csv_path)))
            if self.csv_path:
                self.file_status.set(f"正在保存 · {self.csv_path}")
        self.update_controls()

    def change_settings(self, _event):
        if self.capturing and not self.stopping:
            self.worker.actions.put(("change", self.command()))
            self.round_status.set(f"已选择 {self.rate.get()} · 等待下一轮生效")

    def update_controls(self):
        active_link = self.worker is not None
        self.ports.configure(state="disabled" if active_link else "readonly")
        self.refresh_button.configure(state="disabled" if active_link else "normal")
        self.connect_button.configure(text="断开" if active_link else "连接")
        self.start_button.configure(text="停止采集" if self.capturing else "开始采集",
                                    state="normal" if self.connected and not self.stopping else "disabled")
        self.file_button.configure(state="disabled" if self.capturing else "normal")
        self.clear_file.configure(state="normal" if self.csv_path and not self.capturing else "disabled")

    def render(self, snapshot):
        number, command, confirmed, channels, packets, crc, invalid, gaps, tail, duplicates, rejected = snapshot
        rate = format_rate(self.capabilities.rates[command[1]])
        phase = "初始化"
        if confirmed:
            phase = "本轮完成" if tail is not None else "采集中"
        note = " · 本轮结束后停止" if self.stopping else ""
        if not note and command != self.command():
            note = f" · 下轮切换至 {self.rate.get()}"
        self.round_status.set(f"第 {number} 轮 · {rate} · {phase}{note}")
        tail_text = "待本轮结束" if tail is None else str(tail)
        rejected_text = "—" if rejected is None else str(rejected)
        self.usb_status.set(f"USB 有效 {packets:,} 包 · CRC 错误 {crc:,} · 无效 {invalid:,} · "
                            f"序号缺口 {gaps:,} · 尾缺包 {tail_text} · 重复/乱序 {duplicates:,} · 板端拒发 {rejected_text}")
        for name, entry in channels.items():
            initialization, path, count, actual, missed, usb_missing, latest = entry
            status, counts, values = self.channel_labels[name]
            initialization = initialization.replace("OK ID=", "初始化成功 · ID ").replace(
                "FAIL ID=", "初始化失败 · ID ")
            status.set(" · ".join(item for item in (initialization, path) if item))
            actual_text = "—" if actual is None else f"{actual:.1f}"
            missed_text = "—" if missed is None else str(missed)
            usb_text = "—" if usb_missing is None else str(usb_missing)
            counts.set(f"实收 {count:,} 组 · {actual_text} 组/秒 · 芯片缺口 {missed_text} · USB 少收 {usb_text}")
            for index, (value, axis) in enumerate(zip(values, AXES)):
                reading = f"{latest[index]:+.4f}" if latest else "—"
                unit = "g" if index < 3 else "°/s"
                value.set(f"{axis}  {reading} {unit}")

    def log_line(self, line):
        self.log.configure(state="normal")
        self.log.insert("end", f"{datetime.now():%H:%M:%S}  {line}\n")
        if int(self.log.index("end-1c").split(".")[0]) > 251:
            self.log.delete("1.0", "51.0")
        self.log.see("end")
        self.log.configure(state="disabled")

    def end_capture(self):
        self.capturing = self.stopping = False
        if self.csv_path:
            self.file_status.set(f"已保存 · {self.csv_path}")
            # 新一轮默认保留上次文件，重新选择路径后才录制。
            self.csv_path = None
        self.update_controls()

    def poll(self):
        for _ in range(200):
            try:
                kind, value = self.events.get_nowait()
            except queue.Empty:
                break
            if kind == "connected":
                port, capabilities = value
                self.connected = True
                self.set_capabilities(capabilities)
                self.link_status.set(f"{port} · 已连接 · {len(capabilities.rates)} 个档位")
                self.log_line(READY)
                frequency_source = "固件回报" if capabilities.reported else "旧固件固定档位"
                self.log_line(f"{frequency_source} · 每轮约 {capabilities.round_seconds:g} 秒")
                self.update_controls()
            elif kind == "round":
                self.render(value)
            elif kind == "log":
                self.log_line(value)
            elif kind == "idle":
                self.round_status.set("采集已停止 · 保留末轮统计")
                self.end_capture()
            elif kind == "disconnected":
                self.worker = None
                self.connected = False
                self.link_status.set(value)
                self.log_line(value)
                if self.capturing:
                    self.round_status.set("采集结束 · 串口已断开")
                    if self.csv_path:
                        self.file_status.set(f"录制已结束 · {self.csv_path}")
                        self.csv_path = None
                    self.end_capture()
                self.update_controls()
                self.connect_button.state(["!disabled"])
        if self.closing and self.worker is None:
            self.root.destroy()
        else:
            self.root.after(80, self.poll)

    def close(self):
        self.closing = True
        if self.worker:
            self.worker.closed.set()
        else:
            self.root.destroy()


def main():
    root = tk.Tk()
    MainWindow(root)
    root.mainloop()


if __name__ == "__main__":
    main()
