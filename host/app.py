"""双 QMI8658A WHO_AM_I 通信稳定性实验上位机。"""

from datetime import datetime
import os
from pathlib import Path
import sys
import time
import tkinter as tk
from tkinter import ttk
import serial
from serial.tools import list_ports

from protocol import LineReader, parse

TITLE = "双 QMI8658A · WHO_AM_I 通信稳定性实验"


class ExperimentApp:
    def __init__(self, root):
        self.root = root
        self.port = None
        self.monitoring = True
        self.last_sample = None
        self.last_valid = 0.0
        self.bad_lines = 0
        self.reader = LineReader()
        self.status = tk.StringVar(value="未连接")
        self.mode = tk.StringVar(value="等待数据")
        self.cards = [tk.StringVar(value="等待数据") for _ in range(2)]
        self.port_name = tk.StringVar()
        self.log_lines = 0

        root.title(TITLE)
        root.geometry("920x590")
        root.minsize(720, 470)
        root.protocol("WM_DELETE_WINDOW", self.close)
        panel = ttk.Frame(root, padding=16)
        panel.pack(fill="both", expand=True)
        ttk.Label(panel, text=TITLE, font=("Microsoft YaHei UI", 17, "bold")).pack(anchor="w")
        ttk.Label(panel, text="寄存器 0x00 · 期望 0x05 · 仅验证 SPI 通信").pack(anchor="w", pady=(3, 12))
        bar = ttk.Frame(panel)
        bar.pack(fill="x")
        ttk.Label(bar, text="COM 端口").pack(side="left")
        self.ports = ttk.Combobox(bar, textvariable=self.port_name, width=12, state="readonly")
        self.ports.pack(side="left", padx=6)
        ttk.Button(bar, text="刷新", command=self.refresh_ports).pack(side="left")
        self.connect_button = ttk.Button(bar, text="连接", command=self.toggle_connection)
        self.connect_button.pack(side="left", padx=6)
        self.monitor_button = ttk.Button(bar, text="停止监视", command=self.toggle_monitor, state="disabled")
        self.monitor_button.pack(side="left")
        ttk.Label(panel, textvariable=self.status).pack(anchor="w", pady=(8, 2))
        ttk.Label(panel, textvariable=self.mode).pack(anchor="w", pady=(0, 8))

        cards = ttk.Frame(panel)
        cards.pack(fill="x", pady=(0, 10))
        for index, label in enumerate(("传感器 A", "传感器 B")):
            card = ttk.LabelFrame(cards, text=label, padding=10)
            card.pack(side="left", fill="both", expand=True, padx=(0, 8))
            ttk.Label(card, textvariable=self.cards[index], width=30).pack(anchor="w")
        ttk.Label(panel, text="实时日志（电脑本地时间，最近 2000 条）").pack(anchor="w")
        log_panel = ttk.Frame(panel)
        log_panel.pack(fill="both", expand=True)
        self.log_view = tk.Text(log_panel, height=10, state="disabled", wrap="none")
        scroll = ttk.Scrollbar(log_panel, command=self.log_view.yview)
        self.log_view.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.log_view.pack(side="left", fill="both", expand=True)
        self.refresh_ports()
        root.after(30, self.poll)

    def log(self, message):
        timestamp = datetime.now().isoformat(sep=" ", timespec="milliseconds")
        self.log_view.configure(state="normal")
        at_bottom = self.log_view.yview()[1] >= 0.999
        self.log_view.insert("end", f"[{timestamp}] {message}\n")
        self.log_lines += 1
        if self.log_lines > 2000:
            self.log_view.delete("1.0", "2.0")
            self.log_lines -= 1
        if at_bottom:
            self.log_view.see("end")
        self.log_view.configure(state="disabled")

    def refresh_ports(self):
        try:
            names = sorted(port.device for port in list_ports.comports())
        except OSError as error:
            self.log(f"枚举串口失败：{error}")
            return
        self.ports["values"] = names
        if self.port is None and self.port_name.get() not in names:
            self.port_name.set(names[0] if names else "")
        if not names:
            self.log("未发现 COM 端口")

    def toggle_connection(self):
        if self.port is not None:
            self.disconnect("已断开")
            return
        name = self.port_name.get()
        if not name:
            self.log("请连接开发板，刷新并选择 COM 端口")
            return
        try:
            self.port = serial.Serial(name, baudrate=115200, timeout=0)
        except (OSError, serial.SerialException) as error:
            self.status.set("连接失败")
            self.log(f"无法打开 {name}：{error}")
            return
        self.reader = LineReader()
        self.last_sample = None
        self.last_valid = time.monotonic()
        self.bad_lines = 0
        self.monitoring = True
        self.ports.configure(state="disabled")
        self.connect_button.configure(text="断开")
        self.monitor_button.configure(text="停止监视", state="normal")
        self.status.set(f"{name} 已打开 · 等待有效数据")
        self.mode.set("等待数据")
        self.log(f"已打开 {name}，115200 8N1")

    def disconnect(self, reason):
        port, self.port = self.port, None
        if port is not None:
            try:
                port.close()
            except OSError as error:
                self.log(f"关闭串口时发生错误：{error}")
        self.ports.configure(state="readonly")
        self.connect_button.configure(text="连接")
        self.monitor_button.configure(state="disabled")
        self.status.set(reason)
        self.mode.set("等待数据")
        for card in self.cards:
            card.set("等待数据")
        self.log(reason)

    def toggle_monitor(self):
        self.monitoring = not self.monitoring
        self.monitor_button.configure(text="停止监视" if self.monitoring else "开始监视")
        self.mode.set("等待新读数" if self.monitoring else "监视已暂停 · 保留最后显示值")
        if self.monitoring:
            for card in self.cards:
                card.set("等待新读数")
        self.log("已开始监视" if self.monitoring else "已停止监视，开发板仍在测试")

    def poll(self):
        if self.port is not None:
            try:
                data = self.port.read(min(self.port.in_waiting, 4096))
                for line in self.reader.feed(data):
                    self.on_line(line)
                stale = time.monotonic() - self.last_valid >= 4
                traffic = "超过 4 秒无有效帧" if stale else (
                    "接收正常" if self.last_sample else "等待有效数据")
                paused = "" if self.monitoring else " · 监视已暂停"
                self.status.set(f"{self.port.port} 已打开 · {traffic}{paused} · 异常帧 {self.bad_lines}")
                if stale and self.monitoring:
                    self.mode.set("等待有效数据")
                    for card in self.cards:
                        card.set("读数已过期")
            except (OSError, serial.SerialException) as error:
                self.disconnect(f"串口连接中断：{error}")
        self.root.after(30, self.poll)

    def on_line(self, line):
        try:
            if line is None:
                raise ValueError("超长帧")
            sample = parse(line)
            previous = self.last_sample
            if previous and sample.boot == previous.boot and sample.total <= previous.total:
                raise ValueError("重复或逆序帧")
        except ValueError as error:
            self.bad_lines += 1
            if self.monitoring and (self.bad_lines <= 3 or self.bad_lines % 100 == 0):
                self.log(f"已忽略异常帧（第 {self.bad_lines} 条）：{error}")
            return
        self.last_valid = time.monotonic()
        self.last_sample = sample
        if not self.monitoring:
            return

        if previous and sample.boot != previous.boot:
            self.log("检测到开发板重新启动，累计计数已进入新会话")
        elif previous and sample.total > previous.total + 1:
            self.log(f"跳过 {sample.total - previous.total - 1} 条读数，已采用板端累计计数")

        phase = " · 本轮结束，暂停 1 秒" if sample.round_total == 40 else ""
        self.mode.set(f"第 {sample.round_number} 轮 · SPI Mode {sample.mode} · "
                      f"第 {sample.index}/20 次{phase}")
        results = []
        for card, device_id, mode_ok, round_ok, all_ok in zip(
            self.cards, (sample.id_a, sample.id_b), (sample.mode_a, sample.mode_b),
            (sample.round_a, sample.round_b), (sample.passed_a, sample.passed_b),
        ):
            result = f"{'PASS' if device_id == 5 else 'FAIL'}  0x{device_id:02X}"
            results.append(result)
            card.set(f"{result}\n当前模式 {mode_ok}/{sample.index}\n"
                     f"本轮 {round_ok}/{sample.round_total}\n"
                     f"累计 {all_ok}/{sample.total}（{all_ok / sample.total:.2%}）")
        self.log(f"第 {sample.round_number} 轮 Mode {sample.mode} {sample.index:02}/20"
                 f"  A {results[0]}  B {results[1]}")
        if sample.round_total == 40:
            self.log(f"本轮完成  A {sample.round_a}/40  B {sample.round_b}/40")

    def close(self):
        if self.port is not None:
            self.disconnect("退出时关闭串口")
        self.root.destroy()


if __name__ == "__main__":
    # 某些 Windows 虚拟环境无法自动找到基础 Python 的 Tcl/Tk 脚本。
    tcl_root = Path(sys.base_prefix) / "tcl"
    for variable, directory, entry in (
        ("TCL_LIBRARY", f"tcl{tk.TclVersion}", "init.tcl"),
        ("TK_LIBRARY", f"tk{tk.TkVersion}", "tk.tcl"),
    ):
        library = tcl_root / directory
        if (library / entry).is_file():
            os.environ.setdefault(variable, str(library))
    window = tk.Tk()
    ExperimentApp(window)
    window.mainloop()
