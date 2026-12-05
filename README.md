# 双 QMI8658A 传感器采集

## 双路六轴采集 v1.2.0 预发行版

Windows 上位机支持三轴加速度、三轴角速度、采样率选择、CSV 记录、停止采集和清空日志。板端 USB 数据包使用 CRC-32 和包序号。硬件验证状态、源代码入口、烧录步骤及固件兼容规则见[六轴采集说明](docs/SIX_AXIS.md)。

- [下载六轴上位机和完整固件](https://github.com/xf959211192/dual-qmi8658a/releases/tag/v1.2.0)

## 三轴加速度采集 v1.1.2

同一块 XIAO ESP32S3 通过独立片选和 MISO 读取两颗 QMI8658A。v1.1.2 提供加速度固件和 Windows 上位机，分别显示每颗芯片的 XYZ 和最近 5 秒的曲线，可记录 CSV。两路均采用 ±4 g 量程，标称采样率 62.5 Hz。

- [下载 v1.1.2](https://github.com/xf959211192/dual-qmi8658a/releases/tag/v1.1.2)
- [接线、加速度读取原理和烧录步骤](docs/ACCEL.md)
- [加速度 Arduino 源码](firmware/DualQMI8658AAccel/DualQMI8658AAccel.ino)
- 上位机源码入口为 [accel_app.py](host/accel_app.py)，运行方法见烧录文档。

## WHO_AM_I 通信稳定性实验

v1.0.0 读取两颗 QMI8658A 的 WHO_AM_I（寄存器 0x00）。返回 0x05 记为 PASS，其余值记为 FAIL。用于观察 SPI 通信稳定性。下面的说明对应 [v1.0.0 发行版](https://github.com/xf959211192/dual-qmi8658a/releases/tag/v1.0.0)。


## v1.0.0 发行包

- Windows x64 上位机 ZIP 解压后双击 `DualQMI8658A.exe`，无需单独安装 Python。
- [固件源码和烧录说明](docs/FLASHING.md)包含从 Arduino IDE、PlatformIO 编译上传及写入完整镜像的步骤。
- 发行包提供 SHA-256 校验文件。


## 接线

| 信号 | A 路 | B 路 |
| --- | --- | --- |
| CS（片选） | D0 / GPIO1 | D2 / GPIO3 |
| MISO（SDO/SA0） | D1 / GPIO2 | D3 / GPIO4 |
| SCK | D7 / GPIO44 | D7 / GPIO44 |
| MOSI（SDA/SDI） | D10 / GPIO9 | D10 / GPIO9 |
| 电源 | 3.3 V | 3.3 V |
| 地 | GND | GND |

使用 XIAO ESP32S3 的板上 D 序号接线。两路 MISO 和 CS 各自独立。使用支持四线 SPI 的模块，裸芯片外围电路以芯片数据手册为准。D2 对应 GPIO3，属于 ESP32-S3 启动配置引脚，外接模块如有强上拉或下拉，排查启动问题时应检查该负载。D7 用作 SPI 时钟，通过板载原生 USB CDC 通信。

参考 [Seeed 开发板资料](https://wiki.seeedstudio.com/xiao_esp32s3_getting_started/) 与 [QST QMI8658A 数据手册](https://www.qstcorp.com/upload/pdf/202512/13-52-25%20QMI8658A%20Datasheet%20Rev%20D.pdf)。

## 编译与烧录

- Arduino IDE 安装 Espressif 的 esp32 开发板包，打开 `firmware/DualQMI8658A/DualQMI8658A.ino`，选择 **XIAO_ESP32S3**，确认 **USB CDC On Boot** 为 **Enabled**，选择 USB COM 端口后编译上传。
- 也可以使用 PlatformIO 打开 `firmware/DualQMI8658A`。在该目录执行 `pio run` 编译，执行 `pio run -t upload` 上传。多端口时可以附加 `--upload-port COMx`。
- 使用支持数据传输的 USB 线。烧录后 Windows 可能重新分配 COM 号。先关闭 Arduino 串口监视器，再打开上位机。

## 安装与运行上位机

使用 Windows 版 Python 3.10 或更高版本，需要 Tcl/Tk（标准安装器默认包含）。在 PowerShell 执行：

```powershell
Set-Location "E:/project/DualQMI8658A/host"
py -m venv ".venv"
& ".venv/Scripts/python.exe" -m pip install -r "requirements.txt"
& ".venv/Scripts/python.exe" -B "app.py"
```

以后可双击 `host/start.cmd`。刷新并选择 COM，点击连接后自动开始监视。停止监视会冻结界面和读数日志，开发板继续测试。开始监视后显示新到达的读数。累计成功率使用板端自开机以来的计数，重连后继续显示该会话的计数。拔线后重新插入，刷新 COM 列表并重新连接。日志显示电脑本地时间，保留最近 2000 条。

每轮先在 Mode 3 对 A、B 各读 20 次，再在 Mode 0 各读 20 次，随后暂停 1 秒。每组读数间隔约 15 毫秒，加上读寄存器和输出的耗时。每颗传感器每轮共 40 次。PASS 表示该次读到了期望字节。

## 串口协议 QMI1

115200、8N1，无硬件流控。开发板单向发送 ASCII，使用 LF 结尾，上位机也接受 CRLF。每次 A/B 配对读取发送一行，格式如下。

```text
$QMI1,boot,round,mode,index,idA,idB,modeA,modeB,roundA,roundB,total,passA,passB*CRC
```

- `boot` 是每次启动生成的 8 位大写十六进制会话号。两个 ID 均为 2 位大写十六进制。其他字段为无符号十进制。
- `round` 从 1 开始。`mode` 按 3、0 顺序运行。`index` 在每种模式中从 1 到 20。
- `modeA/modeB` 为当前模式成功次数，`roundA/roundB` 为本轮累计成功次数。`total` 为每颗传感器的开机累计尝试数，`passA/passB` 为开机累计成功数。每个计数都包含当前帧对应的读数。
- `CRC` 为 4 位大写十六进制的 CRC-16/IBM-3740（也称 CRC-16/CCITT-FALSE）。计算范围为 `QMI1` 到最后一个数字，初值 0xFFFF，多项式 0x1021，无反射，末尾异或 0。标准向量 `123456789` 的校验值为 `29B1`。
- 上位机校验版本、格式、长度、CRC 和字段范围，丢弃超长、损坏、重复或逆序帧。跳号后的有效帧可直接恢复板端计数。超过 4 秒没有有效帧时标注读数过期。

## 验证

可在 `host` 目录执行 `py -B -m unittest -v` 验证协议。实机验收时观察第 20 次 Mode 3 后进入 Mode 0，第 20 次 Mode 0 后本轮分母为 40，下一轮约 1 秒后开始。确认两路 ID、PASS/FAIL 和计数与接线一致，并测试拔插 USB 后的状态提示和恢复。
