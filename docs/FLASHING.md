# XIAO ESP32S3 固件源码与烧录说明

适用版本 v1.0.0。固件持续读两颗 QMI8658A 的 WHO_AM_I 寄存器 0x00，期望返回 0x05，用于验证 SPI 通信稳定性。本实验不采集加速度或角速度。

## 最新接线

| 传感器信号 | A 路 | B 路 |
| --- | --- | --- |
| CS / 片选 | D0（GPIO1） | D2（GPIO3） |
| MISO / SDO | D1（GPIO2） | D3（GPIO4） |
| SCK / 时钟 | D7（GPIO44） | D7（GPIO44） |
| MOSI / SDI | D10（GPIO9） | D10（GPIO9） |
| 电源 | 3.3 V | 3.3 V |
| 地 | GND | GND |

D0 至 D3 按最新版接线连接。D7 用作 SPI 时钟，使用板载 USB 串口。两路传感器须支持四线 SPI。若 D2 上的模块影响启动，检查 GPIO3 的外部上拉或下拉。

## 方法一：直接烧录发行版镜像

下载 `DualQMI8658A-v1.0.0-XIAO-ESP32S3-full.bin`。镜像包含引导程序、分区表、启动数据和应用程序，烧录起始地址为 **0x0**。烧录会覆盖相应的闪存区域，如果板上原有程序或数据需要保留，先备份。

1. 用数据线连接开发板，在 Windows 设备管理器确认 COM 号。关闭正在占用此端口的上位机和串口监视器。
2. 在下载目录打开 PowerShell，安装烧录工具。将下方 `COM7` 换成实际端口。
3. 烧录完成后按一下 RESET。如端口号变化，在上位机刷新端口列表。

```powershell
py -m venv ".flash-tools"
& ".flash-tools/Scripts/python.exe" -m pip install "esptool==4.11.0"
& ".flash-tools/Scripts/python.exe" -m esptool --chip esp32s3 --port COM7 --baud 115200 write_flash 0x0 "DualQMI8658A-v1.0.0-XIAO-ESP32S3-full.bin"
```

如果烧录工具无法连接，按住 BOOT，按一下 RESET，再松开 BOOT，重新确认 COM 号并重试。

## 方法二：从源码编译和烧录

下载并解压 `DualQMI8658A-v1.0.0-firmware-source.zip`，或在仓库中打开 [DualQMI8658A.ino](../firmware/DualQMI8658A/DualQMI8658A.ino)。

### Arduino IDE

1. 安装 Espressif 的 esp32 开发板包。
2. 打开 `firmware/DualQMI8658A/DualQMI8658A.ino`，选择 **XIAO_ESP32S3**。
3. 选择开发板的 USB COM 端口，确认 **USB CDC On Boot** 为 **Enabled**。
4. 点击上传。修改片选或 MISO 时，请同步检查代码中的 `kSensorA`、`kSensorB`。

### PlatformIO

打开包含 `platformio.ini` 的 `DualQMI8658A` 目录。该配置锁定 Espressif 32 平台 6.10.0，目标为 `seeed_xiao_esp32s3`。

```powershell
pio run
pio run -t upload --upload-port COM7
```

将 `COM7` 换成实际端口。

## 上电后的检查

运行 Windows 上位机，刷新并选择 COM，点击连接。每轮依次显示：

1. Mode 3，两路各读 20 次。
2. Mode 0，两路各读 20 次。
3. 显示本轮成功数（每路分母为 40），暂停 1 秒后继续。

两颗芯片均正常响应时，应看到两路 `PASS  0x05`。串口使用 115200、8N1，打开串口监视器时可看到以 `$QMI1,` 开头的帧。请在上位机和串口监视器之间择一使用，避免端口占用。

固件已通过 PlatformIO 目标编译。此版本尚未进行实机烧录和双传感器测试。

参考 [Seeed Studio 开发板文档](https://wiki.seeedstudio.com/xiao_esp32s3_getting_started/) 和 [Espressif ESP32-S3 烧录文档](https://docs.espressif.com/projects/esptool/en/release-v4/esp32s3/esptool/basic-commands.html)。
