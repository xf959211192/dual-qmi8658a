"""显示双路三轴加速度并将收到的采样写入 CSV。"""

from collections import deque
import csv
from datetime import datetime
import time
import tkinter as tk
from tkinter import filedialog, ttk

import serial
from serial.tools import list_ports

from accel_protocol import (
    ODR_HZ, RANGE_G, SENSOR_STATES, Acceleration, ConfigReadback, IdentityReadback,
    PreviousFirmwareError,
    parse_acceleration,
)
from protocol import LineReader

TITLE = "双 QMI8658A · 三轴加速度采集"
HISTORY_US = 5_000_000
COLORS = ("#b52e39", "#167548", "#235bb1")
CSV_FIELDS = (
    "received_local_iso", "boot_id", "sensor", "sequence", "board_time_us", "sensor_tick",
    "x_raw", "y_raw", "z_raw", "x_g", "y_g", "z_g", "x_ms2", "y_ms2", "z_ms2",
)


class Channel:
    def __init__(self, parent, name):
        panel = ttk.LabelFrame(parent, text=f"传感器 {name}", padding=10)
        panel.pack(side="left", fill="both", expand=True, padx=4)
        self.health = tk.StringVar()
        self.register_values = tk.StringVar()
        self.axes = [tk.StringVar() for _ in COLORS]
        ttk.Label(panel, textvariable=self.health).pack(anchor="w", pady=(0, 3))
        ttk.Label(panel, textvariable=self.register_values).pack(anchor="w", pady=(0, 6))
        for axis, color, value in zip("XYZ", COLORS, self.axes):
            row = ttk.Frame(panel)
            row.pack(fill="x", pady=2)
            ttk.Label(row, text=axis, foreground=color, width=3).pack(side="left")
            ttk.Label(row, textvariable=value).pack(side="left")
        self.chart = tk.Canvas(panel, background="white", height=190, highlightthickness=0)
        self.chart.pack(fill="both", expand=True, pady=(8, 0))
        self.reset()

    def reset(self):
        self.history = deque(maxlen=700)
        self.last = None
        self.received_at = 0.0
        self.missing = 0
        self.status = None
        self.configurations = {}
        self.identities = {}
        self.health.set("等待数据")
        self.register_values.set("等待寄存器回读")
        for value in self.axes:
            value.set("—")

    def accept(self, sample, now):
        if self.last is not None:
            if sample.sequence <= self.last.sequence or sample.time_us <= self.last.time_us:
                return False
            self.missing += sample.sequence - self.last.sequence - 1
        self.last = sample
        self.received_at = now
        if self.status is not None and self.status.state != 'OK':
            self.status = None
        self.history.append((sample, sample.axes_g))
        return True

    def update_configuration(self, readback):
        self.configurations[readback.mode] = readback
        self.update_readbacks()

    def update_readbacks(self):
        modes = sorted(self.identities.keys() | self.configurations.keys())
        lines = []
        for mode in modes:
            if mode in self.configurations:
                lines.append(self.configurations[mode].summary())
            elif mode in self.identities:
                lines.append(self.identities[mode].details())
        self.register_values.set("\n".join(lines))

    def render(self, now, chart_end, connected):
        fresh = bool(connected and self.last and now - self.received_at < 0.7)
        status = self.status
        if not connected:
            message = "串口未连接"
        elif fresh and (status is None or status.state == "OK"):
            message = "采集中"
        elif status is not None and status.state != "OK":
            message = SENSOR_STATES[status.state]
            fresh = False
        else:
            message = "等待新读数"
        if status is not None:
            message += f" · ID 0x{status.device_id:02X}"
        self.health.set(f"{message} · 序号缺口 {self.missing}")
        if fresh:
            for value, axis_g, axis_ms2 in zip(self.axes, self.last.axes_g, self.last.axes_ms2):
                value.set(f"{axis_g:+.3f} g      {axis_ms2:+.3f} m/s²")
        else:
            for value in self.axes:
                value.set("—")
        self.draw_chart(chart_end)

    def draw_chart(self, chart_end):
        chart = self.chart
        chart.delete("all")
        left, top = 38, 12
        right, bottom = chart.winfo_width() - 12, chart.winfo_height() - 24
        if right <= left or bottom <= top:
            return
        for level in range(-RANGE_G, RANGE_G + 1, 2):
            y = top + (RANGE_G - level) * (bottom - top) / (2 * RANGE_G)
            chart.create_line(left, y, right, y, fill="#d9e0e9")
            chart.create_text(left - 5, y, text=f"{level:g} g", anchor="e", fill="#455066")
        chart.create_text(left, bottom + 12, text="−5 秒", anchor="w", fill="#455066")
        chart.create_text(right, bottom + 12, text="当前", anchor="e", fill="#455066")
        start = chart_end - HISTORY_US
        while self.history and self.history[0][0].time_us < start:
            self.history.popleft()

        previous = None
        segments = [[], [], []]
        for sample, axes in self.history:
            x = left + (sample.time_us - start) * (right - left) / HISTORY_US
            if previous is not None and (
                sample.sequence != previous.sequence + 1 or sample.time_us - previous.time_us > 100_000
            ):
                self.draw_segments(segments)
                segments = [[], [], []]
            for segment, value in zip(segments, axes):
                y = top + (RANGE_G - value) * (bottom - top) / (2 * RANGE_G)
                segment.extend((x, y))
            previous = sample
        self.draw_segments(segments)

    def draw_segments(self, segments):
        for segment, color in zip(segments, COLORS):
            if len(segment) >= 4:
                self.chart.create_line(*segment, fill=color, width=1.5)
            elif segment:
                x, y = segment
                self.chart.create_oval(x - 2, y - 2, x + 2, y + 2, fill=color, outline="")


class AccelApp:
    def __init__(self, root):
        self.root = root
        self.port = None
        self.reader = LineReader()
        self.csv_file = None
        self.csv_writer = None
        self.csv_next_flush = 0.0
        self.csv_rows = 0
        self.port_name = tk.StringVar()
        self.connection = tk.StringVar(value="未连接")
        self.record_state = tk.StringVar(value="未记录")

        root.title(TITLE)
        root.geometry("920x570")
        root.minsize(720, 490)
        root.protocol("WM_DELETE_WINDOW", self.close)
        panel = ttk.Frame(root, padding=14)
        panel.pack(fill="both", expand=True)
        ttk.Label(panel, text=TITLE, font=("Microsoft YaHei UI", 17, "bold")).pack(anchor="w")
        ttk.Label(panel, text=f"量程 ±{RANGE_G} g · 每路标称 {ODR_HZ:g} Hz · 两路独立采样").pack(anchor="w")
        bar = ttk.Frame(panel)
        bar.pack(fill="x", pady=(9, 5))
        ttk.Label(bar, text="COM 端口").pack(side="left")
        self.ports = ttk.Combobox(bar, textvariable=self.port_name, width=11, state="readonly")
        self.ports.pack(side="left", padx=6)
        ttk.Button(bar, text="刷新", command=self.refresh_ports).pack(side="left")
        self.connect_button = ttk.Button(bar, text="连接", command=self.toggle_connection)
        self.connect_button.pack(side="left", padx=(6, 12))
        self.record_button = ttk.Button(bar, text="开始记录 CSV", command=self.toggle_record,
                                        state="disabled")
        self.record_button.pack(side="left")
        self.copy_button = ttk.Button(bar, text="复制诊断", command=self.copy_diagnostics)
        self.copy_button.pack(side="left", padx=6)
        self.copy_feedback = None
        ttk.Label(panel, textvariable=self.connection).pack(anchor="w")
        ttk.Label(panel, textvariable=self.record_state).pack(anchor="w", pady=(0, 5))
        charts = ttk.Frame(panel)
        charts.pack(fill="both", expand=True)
        self.channels = {name: Channel(charts, name) for name in ("A", "B")}
        self.reset_stream()
        self.refresh_ports()
        root.after(20, self.poll)
        root.after(100, self.render)

    def reset_stream(self):
        self.reader = LineReader()
        self.boot = None
        self.last_valid = time.monotonic()
        self.last_board_us = 0
        self.last_board_receive = self.last_valid
        self.invalid_frames = 0
        self.previous_firmware = False
        for channel in self.channels.values():
            channel.reset()

    def refresh_ports(self):
        try:
            names = sorted(port.device for port in list_ports.comports())
        except OSError as error:
            self.connection.set(f"枚举串口失败：{error}")
            return
        self.ports["values"] = names
        if self.port is None and self.port_name.get() not in names:
            self.port_name.set(names[0] if names else "")
        if self.port is None:
            self.connection.set("未连接" if names else "未发现 COM 端口，请检查 USB 数据线")

    def toggle_connection(self):
        if self.port is not None:
            self.disconnect("串口已断开")
            return
        name = self.port_name.get()
        if not name:
            self.connection.set("请刷新并选择 COM 端口")
            return
        try:
            self.port = serial.Serial(name, baudrate=115200, timeout=0)
        except OSError as error:
            self.connection.set(f"无法打开 {name}：{error}")
            return
        self.reset_stream()
        self.ports.configure(state="disabled")
        self.connect_button.configure(text="断开")
        self.record_button.configure(state="normal")

    def disconnect(self, reason):
        port, self.port = self.port, None
        if port is not None:
            try:
                port.close()
            except OSError:
                pass
        self.stop_record()
        self.ports.configure(state="readonly")
        self.connect_button.configure(text="连接")
        self.record_button.configure(state="disabled")
        self.connection.set(reason)

    def copy_diagnostics(self):
        lines = [f"双 QMI8658A v1.1.2 · {self.connection.get()}"]
        for name, channel in self.channels.items():
            lines.append(f"传感器 {name} · {channel.health.get()}")
            lines.extend(value.details() for _, value in sorted(channel.identities.items()))
            lines.extend(value.details() for _, value in sorted(channel.configurations.items()))
            if not channel.identities and not channel.configurations:
                lines.append("暂无身份和配置回读帧")
        self.root.clipboard_clear()
        self.root.clipboard_append("\n".join(lines))
        self.copy_button.configure(text="已复制")
        if self.copy_feedback is not None:
            self.root.after_cancel(self.copy_feedback)
        self.copy_feedback = self.root.after(1600, self.reset_copy_button)

    def reset_copy_button(self):
        self.copy_feedback = None
        self.copy_button.configure(text="复制诊断")

    def toggle_record(self):
        if self.csv_file is not None:
            self.stop_record()
            return
        path = filedialog.asksaveasfilename(
            parent=self.root, title="保存三轴加速度 CSV", defaultextension=".csv",
            initialfile=f"acceleration_{datetime.now():%Y%m%d_%H%M%S}.csv",
            filetypes=[("CSV 文件", "*.csv")],
        )
        if path and self.port is not None:
            self.start_record(path)

    def start_record(self, path):
        self.csv_rows = 0
        try:
            self.csv_file = open(path, "w", encoding="utf-8-sig", newline="")
            self.csv_writer = csv.writer(self.csv_file)
            self.csv_writer.writerow(CSV_FIELDS)
            self.csv_file.flush()
        except OSError as error:
            self.stop_record(f"CSV 打开失败：{error}")
            return
        self.csv_next_flush = time.monotonic() + 1
        self.record_button.configure(text="停止记录 CSV")
        self.record_state.set("正在记录 CSV · 0 条")

    def stop_record(self, error_message=None):
        file, self.csv_file = self.csv_file, None
        self.csv_writer = None
        if file is not None:
            try:
                file.close()
            except OSError as error:
                error_message = error_message or f"CSV 保存失败：{error}"
            self.record_state.set(f"已结束记录 · {self.csv_rows} 条")
        if error_message:
            self.record_state.set(error_message)
        self.record_button.configure(text="开始记录 CSV")

    def handle_line(self, line, now):
        try:
            if line is None:
                raise ValueError("超长帧")
            packet = parse_acceleration(line)
        except PreviousFirmwareError:
            self.previous_firmware = True
            return
        except ValueError:
            self.invalid_frames += 1
            return

        self.previous_firmware = False
        if self.boot != packet.boot:
            self.boot = packet.boot
            self.last_board_us = 0
            self.last_board_receive = now
            for channel in self.channels.values():
                channel.reset()

        channel = self.channels[packet.sensor]
        if isinstance(packet, Acceleration):
            if not channel.accept(packet, now):
                self.invalid_frames += 1
                return
            if packet.time_us >= self.last_board_us:
                self.last_board_us = packet.time_us
                self.last_board_receive = now
            self.record(packet)
        elif isinstance(packet, IdentityReadback):
            channel.identities[packet.mode] = packet
            channel.update_readbacks()
        elif isinstance(packet, ConfigReadback):
            channel.update_configuration(packet)
        else:
            channel.status = packet
        self.last_valid = now

    def record(self, sample):
        if self.csv_writer is None:
            return
        try:
            self.csv_writer.writerow((
                datetime.now().astimezone().isoformat(timespec="milliseconds"),
                sample.boot, sample.sensor, sample.sequence, sample.time_us, sample.sensor_tick,
                *sample.raw, *(f"{value:.6f}" for value in sample.axes_g),
                *(f"{value:.6f}" for value in sample.axes_ms2),
            ))
            self.csv_rows += 1
        except OSError as error:
            self.stop_record(f"CSV 写入失败：{error}")

    def poll(self):
        if self.port is not None:
            try:
                data = self.port.read(min(self.port.in_waiting, 4096))
                now = time.monotonic()
                for line in self.reader.feed(data):
                    self.handle_line(line, now)
            except OSError as error:
                self.disconnect(f"串口连接中断：{error}")
        self.root.after(20, self.poll)

    def render(self):
        now = time.monotonic()
        if self.port is not None:
            if self.previous_firmware:
                message = "检测到旧版通信实验固件，请烧录加速度采集固件"
            elif now - self.last_valid >= 3:
                message = "超过 3 秒无有效帧"
            elif self.boot is None:
                message = "等待加速度固件"
            else:
                message = "串口接收正常"
            self.connection.set(f"{self.port.port} · {message} · 异常帧 {self.invalid_frames}")
        if self.csv_file is not None and now >= self.csv_next_flush:
            self.csv_next_flush = now + 1
            try:
                self.csv_file.flush()
                self.record_state.set(f"正在记录 CSV · {self.csv_rows} 条")
            except OSError as error:
                self.stop_record(f"CSV 保存失败：{error}")
        chart_end = self.last_board_us + int(max(0, now - self.last_board_receive) * 1_000_000)
        for channel in self.channels.values():
            channel.render(now, chart_end, self.port is not None)
        self.root.after(100, self.render)

    def close(self):
        self.disconnect("程序已退出")
        self.root.destroy()


def main():
    # 与通信实验版采用相同的 Windows Tcl/Tk 路径修复。
    import os
    from pathlib import Path
    import sys

    tcl_root = Path(sys.base_prefix) / "tcl"
    for variable, directory, entry in (
        ("TCL_LIBRARY", f"tcl{tk.TclVersion}", "init.tcl"),
        ("TK_LIBRARY", f"tk{tk.TkVersion}", "tk.tcl"),
    ):
        library = tcl_root / directory
        if (library / entry).is_file():
            os.environ.setdefault(variable, str(library))
    root = tk.Tk()
    AccelApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
