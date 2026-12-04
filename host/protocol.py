"""解析 QMI1 串口帧，并提供两种固件共用的校验和分帧。"""

from binascii import crc_hqx
from dataclasses import dataclass
import re

MAX_LINE = 180


@dataclass(frozen=True)
class Sample:
    boot: str
    round_number: int
    mode: int
    index: int
    id_a: int
    id_b: int
    mode_a: int
    mode_b: int
    round_a: int
    round_b: int
    total: int
    passed_a: int
    passed_b: int

    @property
    def round_total(self):
        return self.index + (20 if self.mode == 0 else 0)


def checked_fields(line):
    match = re.fullmatch(rb"\$([!-~]+)\*([0-9A-F]{4})", line)
    if not match or len(line) > MAX_LINE:
        raise ValueError("帧格式错误")
    payload, checksum = match.groups()
    if crc_hqx(payload, 0xFFFF) != int(checksum, 16):
        raise ValueError("校验失败")
    return payload.decode("ascii").split(",")


def parse(line):
    fields = checked_fields(line)
    if len(fields) != 14 or fields[0] != "QMI1":
        raise ValueError("版本或字段数错误")
    if not re.fullmatch(r"[0-9A-F]{8}", fields[1]) or any(
        not re.fullmatch(r"[0-9A-F]{2}", fields[i]) for i in (5, 6)
    ):
        raise ValueError("会话编号或 ID 格式错误")
    decimal_fields = fields[2:5] + fields[7:]
    if any(not re.fullmatch(r"[0-9]{1,20}", field) for field in decimal_fields):
        raise ValueError("数字字段格式错误")
    rnd, mode, index, ma, mb, ra, rb, total, pa, pb = map(int, decimal_fields)
    a, b = (int(fields[i], 16) for i in (5, 6))
    sample = Sample(fields[1], rnd, mode, index, a, b, ma, mb, ra, rb, total, pa, pb)
    if (not rnd or mode not in (3, 0) or not 1 <= index <= 20
            or total != (rnd - 1) * 40 + sample.round_total or total >= 2**64):
        raise ValueError("轮次或序号无效")
    for device_id, mode_ok, round_ok, all_ok in ((a, ma, ra, pa), (b, mb, rb, pb)):
        success = int(device_id == 5)
        if not (0 <= mode_ok - success < index
                and 0 <= round_ok - mode_ok <= sample.round_total - index
                and 0 <= all_ok - round_ok <= total - sample.round_total):
            raise ValueError("成功计数不一致")
    return sample


class LineReader:
    """限制缓冲长度，超长行丢弃至下一个换行符。"""

    def __init__(self):
        self.buffer = bytearray()
        self.dropping = False

    def feed(self, data):
        for byte in data:
            if byte == 10:
                if not self.dropping:
                    yield bytes(self.buffer).removesuffix(b"\r")
                self.buffer.clear()
                self.dropping = False
            elif not self.dropping:
                if len(self.buffer) < MAX_LINE:
                    self.buffer.append(byte)
                else:
                    self.buffer.clear()
                    self.dropping = True
                    yield None
