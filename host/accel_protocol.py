"""双路三轴加速度采集协议 QMA1。"""

from dataclasses import dataclass
import re

from protocol import checked_fields

RANGE_G = 4
SCALE = 8192
ODR_HZ = 62.5
STANDARD_GRAVITY = 9.80665
SENSOR_STATES = {
    "OK": "采集中",
    "BAD_ID": "芯片 ID 异常",
    "CONFIG": "寄存器配置失败",
    "NO_DATA": "等待芯片新数据",
}


class PreviousFirmwareError(ValueError):
    """已收到旧版通信实验固件的有效数据。"""


@dataclass(frozen=True, slots=True)
class Acceleration:
    boot: str
    sensor: str
    sequence: int
    time_us: int
    sensor_tick: int
    raw: tuple[int, int, int]

    @property
    def axes_g(self):
        return tuple(value / SCALE for value in self.raw)

    @property
    def axes_ms2(self):
        return tuple(value * STANDARD_GRAVITY / SCALE for value in self.raw)


@dataclass(frozen=True, slots=True)
class SensorStatus:
    boot: str
    sensor: str
    state: str
    device_id: int


@dataclass(frozen=True, slots=True)
class ConfigReadback:
    boot: str
    sensor: str
    mode: int
    revision: int
    reset_result: int
    ctrl1: int
    ctrl2: int
    ctrl7: int
    fifo: int

    def summary(self):
        return f"Mode {self.mode}   CTRL1={self.ctrl1:02X}  CTRL2={self.ctrl2:02X}  CTRL7={self.ctrl7:02X}"

    def details(self):
        return (f"{self.summary()}  FIFO={self.fifo:02X}  "
                f"REV={self.revision:02X}  RESET={self.reset_result:02X}")


@dataclass(frozen=True, slots=True)
class IdentityReadback:
    boot: str
    sensor: str
    mode: int
    ids: tuple[int, int, int]
    revision: int

    def details(self):
        ids = " ".join(f"{value:02X}" for value in self.ids)
        return f"Mode {self.mode}   ID={ids}  REV={self.revision:02X}"


def unsigned(field, maximum):
    if not re.fullmatch(r"[0-9]{1,20}", field):
        raise ValueError("无符号字段格式错误")
    value = int(field)
    if value > maximum:
        raise ValueError("无符号字段越界")
    return value


def signed_axis(field):
    if not re.fullmatch(r"-?[0-9]{1,5}", field):
        raise ValueError("轴数据格式错误")
    value = int(field)
    if not -32768 <= value <= 32767:
        raise ValueError("轴数据越界")
    return value


def parse_acceleration(line):
    fields = checked_fields(line)
    if fields[0] == "QMI1":
        raise PreviousFirmwareError("检测到旧版固件，请烧录加速度采集固件")
    if len(fields) < 4 or fields[0] != "QMA1":
        raise ValueError("协议版本或字段数错误")
    _, boot, kind, sensor, *values = fields
    if sensor not in ("A", "B") or not re.fullmatch(r"[0-9A-F]{8}", boot):
        raise ValueError("传感器编号或会话编号错误")
    if kind == "D" and len(values) == 6:
        seq, time_us, tick, *xyz = values
        sequence = unsigned(seq, 2**64 - 1)
        if sequence == 0:
            raise ValueError("序号必须从 1 开始")
        return Acceleration(boot, sensor, sequence, unsigned(time_us, 2**63 - 1),
                            unsigned(tick, 0xFFFFFF), tuple(map(signed_axis, xyz)))
    if kind == "I" and len(values) == 5:
        mode, *registers = values
        if mode not in ("0", "3") or any(not re.fullmatch(r"[0-9A-F]{2}", val) for val in registers):
            raise ValueError("身份诊断字段错误")
        ids = tuple(int(val, 16) for val in registers[:3])
        return IdentityReadback(boot, sensor, int(mode), ids, int(registers[3], 16))
    if kind == "C" and len(values) == 7:
        mode, *registers = values
        if mode not in ("0", "3") or any(not re.fullmatch(r"[0-9A-F]{2}", val) for val in registers):
            raise ValueError("配置诊断字段错误")
        return ConfigReadback(boot, sensor, int(mode), *(int(val, 16) for val in registers))
    if kind == "S" and len(values) == 2:
        state, device_hex = values
        if state not in SENSOR_STATES or not re.fullmatch(r"[0-9A-F]{2}", device_hex):
            raise ValueError("状态或芯片 ID 错误")
        device_id = int(device_hex, 16)
        if (state == "BAD_ID") == (device_id == 5):
            raise ValueError("状态与芯片 ID 不一致")
        return SensorStatus(boot, sensor, state, device_id)
    raise ValueError("帧类型或字段数错误")
