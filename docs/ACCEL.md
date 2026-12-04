# 双 QMI8658A 三轴加速度采集与烧录

加速度采集版 v1.1.2 读取两颗传感器各自的 X、Y、Z 三轴加速度。每路设为 **±4 g、标称 62.5 Hz**，沿用 WHO_AM_I 通信实验版的 SPI 时序，默认先试 Mode 3，验证失败时尝试 Mode 0。两颗芯片独立采样，两路读数可以通过板端时间戳对齐到近似时间，相同序号不代表同一时刻。

## 接线

| 信号 | 传感器 A | 传感器 B |
| --- | --- | --- |
| CS | D0 / GPIO1 | D2 / GPIO3 |
| MISO / SDO | D1 / GPIO2 | D3 / GPIO4 |
| SCK | D7 / GPIO44 | D7 / GPIO44 |
| MOSI / SDI | D10 / GPIO9 | D10 / GPIO9 |
| 电源 | 3.3 V | 3.3 V |
| 地 | GND | GND |

这是已通过 WHO_AM_I 检查的接线。D7 用作 SPI 时钟，打开 USB CDC 后仍通过板载 USB 与 Windows 通信。若外接模块影响开机，请检查 D2 对应 GPIO3 的引脚负载。

## 烧录加速度采集固件

### 直接写入完整镜像

从 [v1.1.2 Release](https://github.com/xf959211192/dual-qmi8658a/releases/tag/v1.1.2) 下载 `DualQMI8658AAccel-v1.1.2-XIAO-ESP32S3-full.bin`。完整镜像包含引导程序、分区表、启动数据和应用程序，烧录起始地址为 **0x0**，会覆盖相应的闪存区域。

关闭上位机和串口监视器。用 USB 数据线连接 XIAO ESP32S3，确认设备管理器中的 COM 号。进入下载目录，在 PowerShell 执行以下命令，将 `COM7` 换成实际端口。

```powershell
py -m venv ".flash-tools"
& ".flash-tools/Scripts/python.exe" -m pip install "esptool==4.11.0"
& ".flash-tools/Scripts/python.exe" -m esptool --chip esp32s3 --port COM7 --baud 115200 write_flash 0x0 "DualQMI8658AAccel-v1.1.2-XIAO-ESP32S3-full.bin"
```

如果无法连接，按住 BOOT，按一下 RESET，再松开 BOOT，确认 COM 号后重试。烧录结束后按一下 RESET 启动新程序。Windows 可能会重新分配 COM 端口。

### 从 Arduino 或 PlatformIO 源码烧录

1. 下载源码 ZIP，或在仓库打开 [DualQMI8658AAccel.ino](../firmware/DualQMI8658AAccel/DualQMI8658AAccel.ino)。
2. 使用 Arduino IDE 时，安装 Espressif 的 esp32 开发板包，打开 `firmware/DualQMI8658AAccel/DualQMI8658AAccel.ino`，板型选择 **XIAO_ESP32S3**。核对 **USB CDC On Boot** 为 **Enabled**，选择 COM 后上传。
3. 使用 PlatformIO 时，在 `firmware/DualQMI8658AAccel` 中运行 `pio run`，再运行 `pio run -t upload --upload-port COM7`。配置锁定 Espressif 32 平台 6.10.0。

## 运行 Windows 上位机

从 Release 下载 Windows x64 ZIP，完整解压后运行 `DualQMI8658AAccel.exe`。选择 COM 并连接即可查看两块芯片的三轴实时数值和最近 5 秒的曲线。点 **开始记录 CSV** 选择文件，点 **停止记录 CSV** 保存。断线时会结束记录，重新连接后可以开启新的文件。

从源码运行时，在 `host` 目录执行 `py -m pip install -r "requirements.txt"`，然后双击 `start-accel.cmd`，或者运行 `py -B accel_app.py`。Windows 需要带 Tcl/Tk 的 Python 3.10 或更高版本。

### 寄存器配置失败时

串口显示接收正常且芯片 ID 为 0x05，表示开发板与上位机能够通信，固件也能读出传感器的身份寄存器。加速度读数仍要求配置能写入并回读。

新版固件上电后不主动发送软复位，先等待芯片初始化。每种模式连续三次读到 0x05 后，才写入并逐项回读配置。主界面会显示每种模式的 ID 或配置值。若仍显示“芯片 ID 异常”或“寄存器配置失败”，点击 **复制诊断**，将两路内容一并发回。

正常配置要求 CTRL1 的 `0xE1` 位掩码结果为 `0x40`，CTRL2 为 `0x17`，CTRL7 的 `0xA3` 位掩码结果为 `0x01`，FIFO 控制寄存器的 `0x83` 位掩码结果为 `0x00`。诊断中的 REV 是芯片版本，RESET 是配置前读到的 0x4D 寄存器值，芯片上电复位后通常为 0x80，后续配置可能覆盖它。

### 怎么判断读数正常

1. 把两块传感器静置在桌上。每块芯片的三轴合成值应接近 1 g，因为加速度计静置时仍会响应重力。水平安装时，与重力方向平行的轴通常接近 ±1 g。
2. 单独翻转 A，再单独翻转 B，观察相应通道的读数随方向变化。两块芯片的轴方向取决于各自的安装朝向。
3. 记录几秒 CSV。确认同一文件中有独立的 A、B 样本，且每块芯片的序号递增。数据保留安装方向、芯片偏置和重力分量，未做零偏或姿态补偿。

## 固件如何读取加速度

- 上电后等待 100 毫秒，连续检查 `WHO_AM_I`（0x00）读回 0x05，再写入配置。向 `CTRL1`（0x02）写入 0x40，保持四线 SPI、启用地址递增并选用小端。向 `CTRL2`（0x03）写入 0x17，选用 ±4 g、62.5 Hz。向 `CTRL7`（0x08）写入 0x01，只启用加速度计。
- 等待 `STATUS0`（0x2E）的加速度新数据位。一次 SPI 突发读取包含芯片样本计数器及 0x35 至 0x3A 的 XYZ 字节。再次读取样本计数器，若两次不一致就丢弃该读数，以避免样本正在更新时混入相邻数据。
- XYZ 各由两个字节组成，按小端 16 位有符号数解码。**g = 原始值 / 8192**，**m/s² = g × 9.80665**。例如 +8192 对应约 +1 g，−8192 对应约 −1 g。
- `board_time_us` 是 ESP32S3 自启动以来的微秒数，记录在读取三轴数据后。`sensor_tick` 是每颗 QMI8658A 自己的 24 位输出计数器，可回绕。
- 固件读取最新寄存器快照，采样速率为标称设置。没有 FIFO 缓冲或重传保证。CSV 的 `sequence` 是板端每路取样序号，用于观察串口传输缺口。`sensor_tick` 可辅助判断芯片数据是否有跳号。

寄存器、符号和灵敏度参考 [QST QMI8658A 数据手册 Rev D](https://www.qstcorp.com/upload/pdf/202512/13-52-25%20QMI8658A%20Datasheet%20Rev%20D.pdf)。

## 串口协议 QMA1

115200、8N1，ASCII 单向输出，LF 结尾。上位机接受 CRLF。校验沿用 QMI1 的 CRC-16/CCITT-FALSE，覆盖从 QMA1 到星号前的内容，初值 0xFFFF，多项式 0x1021。损坏、超长、重复或倒序帧会被丢弃。每路状态通常每秒发送一次，初次出数和数据停滞时会提前报告。

```text
$QMA1,boot,D,sensor,sequence,board_time_us,sensor_tick,x_raw,y_raw,z_raw*CRC
$QMA1,boot,S,sensor,state,id*CRC
$QMA1,boot,I,sensor,mode,id1,id2,id3,revision*CRC
$QMA1,boot,C,sensor,mode,revision,reset,ctrl1,ctrl2,ctrl7,fifo*CRC
```

- `boot` 是 8 位大写十六进制开机会话号。`sensor` 是 A 或 B。`sequence` 自每次开发板启动后按路从 1 递增。三个原始轴的十进制范围是 −32768 至 32767。
- `state` 为 `OK`、`BAD_ID`、`CONFIG` 或 `NO_DATA`。`id` 为 2 位大写十六进制。
- `I` 是写入前的身份诊断，记录当前模式三次 ID 及芯片版本。ID 和版本均为大写十六进制；即使所有读数都异常，也会发送相应的记录。
- `C` 是配置回读诊断，`mode` 为十进制的 0 或 3，后六项均为 2 位大写十六进制。每次配置尝试后发送。已配置的通道也会周期性重发成功配置时的读回值。
- CSV 保留电脑接收时间、会话、传感器、两个计数、板端时间、XYZ 原始值和两套物理单位。电脑接收时间用于参考。计算相邻数据时间差请使用同一会话的 `board_time_us`。

加速度版使用 QMA1 帧。旧版 WHO_AM_I 通信实验固件和上位机仍可从 [v1.0.0 Release](https://github.com/xf959211192/dual-qmi8658a/releases/tag/v1.0.0) 获取。
