# 双 QMI8658A 六轴采集

用一块 **Seeed XIAO ESP32-S3** 读取两颗 QMI8658A。每颗传感器输出三轴加速度（g）、三轴角速度（°/s）和各自的板端时间戳。Windows 上位机可以选择 A 路、B 路或双路，查看读数、采集速率和 USB 缺包统计，并将数据保存为 CSV。

**当前配套版本为 v1.2.1（预发行）。** 第一次使用请从 56.05 Hz、标准逐读开始。双路稳定性、停止版固件的中途停止和高频振动仍待实板验收。

## 1. 下载

推荐下载 [Windows + XIAO 完整包](https://github.com/xf959211192/dual-qmi8658a/releases/download/v1.2.1/DualQMI8658A-v1.2.1-Windows-XIAO.zip) 并解压。包内包含上位机、烧录镜像、编译产物、源码和本 README。也可从 [v1.2.1 预发行页](https://github.com/xf959211192/dual-qmi8658a/releases/tag/v1.2.1) 单独下载。

| 需要做什么 | 使用的文件 |
| --- | --- |
| 在 Windows x64 运行上位机 | [DualQMI8658A-CRC-stop-fixed.exe](https://github.com/xf959211192/dual-qmi8658a/releases/download/v1.2.1/DualQMI8658A-CRC-stop-fixed.exe)（完整包内位于 `Windows/`，双击运行，无需另装 Python） |
| 给 XIAO 烧录 | [full-stop.bin](https://github.com/xf959211192/dual-qmi8658a/releases/download/v1.2.1/full-stop.bin)（完整包内位于 `flash/`，写入地址 `0x0`） |
| 检查下载完整性 | [SHA256SUMS.txt](https://github.com/xf959211192/dual-qmi8658a/releases/download/v1.2.1/SHA256SUMS.txt) |
| 从源码编译或二次开发 | 完整包内的 `firmware/`、`host/`、`measurements/` 和 `docs/` |

## 2. 接线

准备 XIAO ESP32-S3、两块支持四线 SPI 的 QMI8658A 模块、跳线和一条支持数据传输的 USB-C 线。先断电接线，两个模块的 3.3 V 和 GND 分别并接开发板，SCK 与 MOSI 共用，CS 与 MISO 各自独立。以下 D 编号对应 XIAO 板上丝印。

| 传感器引脚 | 传感器 A 接 XIAO | 传感器 B 接 XIAO |
| --- | --- | --- |
| CS / CSB（片选） | D0 / GPIO1 | D2 / GPIO3 |
| MISO / SDO（回传） | D1 / GPIO2 | D3 / GPIO4 |
| SCK（时钟） | D7 / GPIO44 | D7 / GPIO44 |
| MOSI / SDI（发送） | D10 / GPIO9 | D10 / GPIO9 |
| VCC | 3.3 V | 3.3 V |
| GND | GND | GND |

不同模块的丝印可能不同，请按模块资料确认 SPI 引脚。使用板载 USB 与电脑通信。 [Seeed XIAO ESP32-S3 官方资料](https://wiki.seeedstudio.com/xiao_esp32s3_getting_started/)

## 3. 烧录开发板

1. 关闭上位机、Arduino 串口监视器等会占用串口的程序。通过 USB-C 将 XIAO 连到 Windows，在设备管理器的「端口（COM 和 LPT）」中找到它的 COM 号。
2. 安装 Windows 版 Python 3.10 或更新版本。在解压包根目录打开 PowerShell。下面使用独立 Python 环境安装烧录工具，并以 `COM5` 为示例，请替换为设备管理器中显示的端口。如果只下载了镜像，把命令中的 `flash/full-stop.bin` 改为实际文件路径。

   ```powershell
   py -m venv ".venv"
   & ".venv/Scripts/python.exe" -m pip install "esptool==4.5.1"
   & ".venv/Scripts/python.exe" -m esptool --chip esp32s3 --port COM5 --baud 460800 write_flash 0x0 "flash/full-stop.bin"
   ```

3. 等待工具报告写入校验成功。如果一直显示 `Connecting`，按住 XIAO 的 **BOOT**，短按并松开 **RESET**，再松开 **BOOT**。此时重新确认 COM 号后重试。烧录成功后，松开 BOOT 并短按 RESET 正常启动。运行和烧录时的 COM 号可能不同。 [Seeed 下载模式操作](https://wiki.seeedstudio.com/xiao_esp32s3_microblocks/) · [Espressif esptool 4.x 烧录说明](https://docs.espressif.com/projects/esptool/en/release-v4/esp32s3/esptool/basic-commands.html)

`flash/full-stop.bin` 是从 `0x0` 写入的完整镜像。`build/XIAO-ESP32S3/firmware.bin` 是应用分段，写入地址为 `0x10000`。如需验证完整镜像，运行 `Get-FileHash -Algorithm SHA256 -LiteralPath "flash/full-stop.bin"`，与 Release 校验文件中同名项比对。

## 4. 开始采集

1. 双击 `Windows/DualQMI8658A-CRC-stop-fixed.exe`，点击「刷新」，选实际 COM 号并点击「连接」。日志应出现 `#READY minimal-test 4`，新版固件会报告采样率档位。
2. 选择「双路 A+B」「56.05 Hz」「标准逐读」。需要保存时先点「选择 CSV」，选一个新文件名。然后点「开始采集」。
3. 检查 A、B 是否都显示初始化成功和 ID `05`，以及两路实收组数是否都在增加。每组是一个传感器的六轴数据。CSV 包含传感器、板端微秒时间、芯片计数、USB 包序号、物理量和原始整数。
4. 点击「停止采集」，等按钮恢复为「开始采集」后，可以保持串口连接直接再开始。新版固件收到中途停止请求时会报告 `#STOP requested=1` 和 `#DONE`。旧固件会等待本轮约 12 秒自然结束。
5. 「清空日志」清掉串口日志，保留本轮统计。「清除 CSV」取消当前选定的保存路径。已保存的 CSV 可从其原路径打开。

采样率下拉框显示芯片标称值，每路「组/秒」显示实际收数。USB 包用 CRC-32 检查完整性，用包序号统计缺包。芯片缺口反映板端读取到的芯片计数跳变，SPI 读数没有 CRC。

## 5. 常见问题

| 表现 | 检查方法 |
| --- | --- |
| 找不到 COM | 换用可传数据的 USB 线。在设备管理器观察插拔时出现的端口，再到软件点「刷新」。 |
| 串口被占用 | 关闭其他采集窗口、串口监视器和烧录工具，再连接。 |
| 已连接但 A 或 B 无数据，ID 显示 00、02、3E 或 FF | 正常 ID 为 05。记录日志中的 `#INIT`。断电后检查该路片选、MISO、供电和地，再用「标准逐读」单独测试该路。 |
| CRC 错误或 USB 序号缺口增加 | 先切回 56.05 Hz，区分 USB 包统计和芯片缺口，再复测连接。 |
| 标称频率高，实收速率低 | 以两路实收速率、芯片缺口和 USB 缺包判断该档是否可用。要验证 500 Hz，请用已知频率的振动源实测频率和幅值。 |

## 源码、编译产物和历史版本

- [Arduino 固件](firmware/DualQMI8658AMinimalSlowProbe/DualQMI8658AMinimalSlowProbe.ino) · [PlatformIO 配置](firmware/DualQMI8658AMinimalSlowProbe/platformio.ini)
- [Windows 上位机源码](host/minimal_crc_app.py) · [串口包解析与命令行采集源码](measurements/capture_split.py)
- [编译命令、固件兼容规则和实测记录](docs/SIX_AXIS.md)
- 完整包中的 `build/XIAO-ESP32S3/` 提供 `bootloader.bin`、`partitions.bin`、`boot_app0.bin`、`firmware.bin`、`firmware.elf` 和 `firmware.map`，供分段烧录或调试。日常烧录用 `flash/full-stop.bin`。
- 历史用途可下载 [v1.1.2 三轴加速度采集](https://github.com/xf959211192/dual-qmi8658a/releases/tag/v1.1.2) 或 [v1.0.0 WHO_AM_I 通信稳定性实验](https://github.com/xf959211192/dual-qmi8658a/releases/tag/v1.0.0)。
