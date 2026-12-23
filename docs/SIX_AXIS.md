# 双 QMI8658A 六轴采集 v1.2.1 开发说明

每颗 QMI8658A 输出独立时间戳、三轴加速度（g）和三轴角速度（°/s）。Windows 上位机支持双路或单路采集、选择固件上报的采样率、显示 USB 校验和缺包统计，并可保存 CSV。

接线、使用发行包烧录以及操作上位机见[项目 README](../README.md)。本页用于从源码重建和调试。

## 编译与烧录

- [Arduino 源码](../firmware/DualQMI8658AMinimalSlowProbe/DualQMI8658AMinimalSlowProbe.ino)。在 Arduino IDE 选择 XIAO ESP32-S3，启用 USB CDC On Boot，上传前关闭占用 COM 口的程序。
- [PlatformIO 配置](../firmware/DualQMI8658AMinimalSlowProbe/platformio.ini)固定 Espressif32 平台 6.10.0，使用 Arduino ESP32 2.0.17。发布时使用 PlatformIO Core 6.1.18。在仓库或源码包根目录执行以下命令。仅编译时执行到第一个 `run` 即可。上传端口请按实际 COM 号修改。

```powershell
py -m venv ".venv"
& ".venv/Scripts/python.exe" -m pip install "platformio==6.1.18" "esptool==4.5.1"
& ".venv/Scripts/pio.exe" run -d "firmware/DualQMI8658AMinimalSlowProbe"
& ".venv/Scripts/pio.exe" run -d "firmware/DualQMI8658AMinimalSlowProbe" -t upload --upload-port COM5
```

发布使用 DIO、80 MHz、8 MB。编译完成后可合并为同布局的镜像。若设置过自定义 `PLATFORMIO_CORE_DIR`，将下面 `$pioPackages` 改为该目录下的 `packages`。

```powershell
$buildDir = "firmware/DualQMI8658AMinimalSlowProbe/.pio/build/xiao_esp32s3"
$pioPackages = "$env:USERPROFILE/.platformio/packages"
$bootApp = "$pioPackages/framework-arduinoespressif32/tools/partitions/boot_app0.bin"
& ".venv/Scripts/python.exe" -m esptool --chip esp32s3 merge_bin -o "full-stop.bin" `
    --flash_mode dio --flash_freq 80m --flash_size 8MB `
    0x0 "$buildDir/bootloader.bin" 0x8000 "$buildDir/partitions.bin" `
    0xE000 "$bootApp" 0x10000 "$buildDir/firmware.bin"
```

Release 的 `full-stop.bin` 由 bootloader、分区表、boot_app0 和应用程序分别在 `0x0`、`0x8000`、`0xE000`、`0x10000` 合并而成。PlatformIO 生成的 `firmware.bin` 是应用程序镜像，写入地址为 `0x10000`。

## 从源码运行 Windows 上位机

需要 Windows x64 Python 3.10 或更新版本、Tkinter 和 pyserial。发布的 EXE 使用 Windows x64 Python 3.13 和 PyInstaller 6.15.0 构建。在仓库或源码包根目录运行以下命令。若前面已建 `.venv`，可跳过第一行。最后两行只在需要打包 EXE 时执行，产物位于 `dist/`。

```powershell
py -m venv ".venv"
& ".venv/Scripts/python.exe" -m pip install -r "host/requirements.txt"
& ".venv/Scripts/python.exe" -m host.minimal_crc_app
& ".venv/Scripts/python.exe" -m unittest discover -s "host" -p "test_*.py"
& ".venv/Scripts/python.exe" -m pip install "pyinstaller==6.15.0"
& ".venv/Scripts/python.exe" -m PyInstaller --onefile --windowed --name "DualQMI8658A-CRC-stop-fixed" --paths "." "host/minimal_crc_app.py"
```

## 固件兼容规则

USB CDC 串口使用 115200、8N1。命令为 ASCII，以 LF 结束。固件响应可用 LF 或 CRLF。

1. `?` 查询协议版本，返回 `#READY minimal-test 4`。不兼容的采集命令、统计或二进制布局需要更新这里的版本号。
2. `!` 查询采样率档位、轮时长和单位换算。频率按 0.01 Hz 表示，档位为唯一的单个 ASCII 数字。旧固件回复 `#ERROR command` 时，上位机使用旧固件的七个默认档位和换算系数。

   ```text
   #CAPS 1 rates=0:5605,1:11210,2:22420,3:44840,4:89680,5:179360,6:358720 round_ms=12000 accel_lsb_g=8192 gyro_lsb_dps=128
   ```

3. `D0LY` 表示双路、档位 0、标准逐寄存器 SPI 和启用输出。路数可用 `A`、`B`、`D`，SPI 可用 `L`（标准）或 `F`（快速），末位用 `Y` 启用样本输出。固件先输出初始化诊断，再以 `#START D 0 L Y` 确认。每轮以各有效传感器的 `#END` 和全轮的 `#DONE` 收尾。
4. 上位机发送 `X` 请求结束当前轮。停止版固件在采样循环中接收请求，随后输出 `#STOP requested=1`、各有效传感器的 `#END` 和全轮的 `#DONE`。旧固件继续采完本轮后停止。
5. 二进制包采用小端序，依次是 `FF 5A 51 4D`、32 位包序号、16 位载荷长度、载荷、32 位 CRC-32/ISO-HDLC。CRC 覆盖包序号、载荷长度和载荷。序号每轮从零开始。载荷由 1 至 32 个 24 字节样本组成，每个样本依次为 `FF A5`、传感器字母、保留字节 `00`、32 位板端微秒计时、32 位芯片计数（低 24 位有效）、6 个有符号 16 位原始值 `AX AY AZ GX GY GZ`。SPI 寄存器读取没有 CRC。

后续修改固件档位时，更新 `kRates` 中的芯片 ODR、标称频率和计时周期。调整轮时长或量程时，同步更新能力报文。保持协议兼容时，重新连接即可读取参数。

## 验证状态

Windows 上位机通过 COM5 实测。点击停止后，可在串口保持连接的情况下再次启动采集。清空日志按钮通过实测。两轮各收到 675 个 USB 包，CRC 错误、无效帧和序号缺口均为 0。另用故意损坏的数据包验证了上位机的拒收和计数逻辑。

COM5 当时使用板上已有固件，仍运行到约 12 秒自然结束。新发布的停止版固件已完成编译和镜像校验，实际中途停止待烧录复测。该次实测 B 路约 56.2 组/秒，A 路读到 `0x00` 或 `0x02` 且未初始化成功。双路采集、静置精度及高频振动仍待实机验收。
