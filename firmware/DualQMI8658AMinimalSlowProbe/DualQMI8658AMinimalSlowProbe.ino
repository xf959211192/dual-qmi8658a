#include <Arduino.h>
#include <esp_rom_crc.h>
#include <soc/gpio_struct.h>

#if !ARDUINO_USB_CDC_ON_BOOT || ARDUINO_USB_MODE != 1
#error 请启用 XIAO ESP32-S3 的硬件 USB CDC On Boot
#endif

namespace {
constexpr uint8_t kClock = D7;
constexpr uint8_t kMosi = D10;
constexpr uint8_t kId = 0x05;
constexpr uint8_t kCtrl1 = 0x02;
constexpr uint8_t kCtrl2 = 0x03;
constexpr uint8_t kCtrl3 = 0x04;
constexpr uint8_t kCtrl5 = 0x06;
constexpr uint8_t kCtrl7 = 0x08;
constexpr uint8_t kFifoCtrl = 0x14;
constexpr uint8_t kTimestamp = 0x30;
constexpr uint8_t kFullScaleAccel = 0x10;
constexpr uint8_t kFullScaleGyro = 0x40;
constexpr uint32_t kTickMask = 0xFFFFFF;
constexpr uint32_t kDurationUs = 12000000;
constexpr unsigned kAccelLsbPerG = 8192;
constexpr unsigned kGyroLsbPerDps = 128;

struct RateSetting {
  uint8_t odr;
  uint32_t centiHz;
  uint16_t periodUs;
};

// 数组下标对应串口档位，寄存器配置、标称频率和计时参数放在一起。
constexpr RateSetting kRates[] = {
    {7, 5605, 17842}, {6, 11210, 8921}, {5, 22420, 4460},
    {4, 44840, 2230}, {3, 89680, 1115}, {2, 179360, 557},
    {1, 358720, 278},
};
constexpr size_t kRateCount = sizeof(kRates) / sizeof(kRates[0]);
static_assert(kRateCount <= 10, "串口档位使用一位十进制数字");
constexpr uint8_t kHalfCycleUs = 8;
constexpr uint8_t kReadDelayUs = 3;
uint16_t slowGuardUs = 200;
constexpr uint8_t kFirstAxis = 0x35;
constexpr size_t kAxisBytes = 12;
constexpr uint32_t kClockMask = 1UL << (kClock - 32);
constexpr uint32_t kMosiMask = 1UL << kMosi;

struct Sensor {
  char name;
  uint8_t cs;
  uint8_t miso;
  bool initialized;
  uint8_t mode;
  uint8_t revision;
  uint32_t lastTick;
  uint32_t lastUs;
  uint32_t samples;
  uint32_t missed;
  uint32_t retries;
  uint32_t longestUs;
};

Sensor sensors[] = {{'A', D0, D1, false, 3}, {'B', D2, D3, false, 3}};
uint32_t halfCycleTicks = 0;
uint32_t halfUsTicks = 0;
uint32_t rejectedUsbBytes = 0;
uint32_t nextUsbSequence = 0;
uint32_t rejectedUsbPackets = 0;
uint32_t rejectedUsbSamples = 0;
volatile bool stopRequested = false;

struct __attribute__((packed)) Frame {
  uint8_t marker[2];
  char sensor;
  uint8_t reserved;
  uint32_t timeUs;
  uint32_t tick;
  uint8_t axes[12];
};
static_assert(sizeof(Frame) == 24, "数据帧长度");
struct __attribute__((packed)) Packet {
  uint8_t marker[4];
  uint32_t sequence;
  uint16_t payloadBytes;
  Frame frames[32];
  uint32_t crc;
};
static_assert(offsetof(Packet, frames) == 10, "数据包头长度");
Packet pending = {{0xFF, 0x5A, 0x51, 0x4D}};
size_t pendingCount = 0;
uint32_t lastFlushUs = 0;

uint8_t transferSoftware(uint8_t value, uint8_t miso, uint8_t mode) {
  uint8_t result = 0;
  for (int bit = 7; bit >= 0; --bit) {
    if (mode == 3) digitalWrite(kClock, LOW);
    digitalWrite(kMosi, (value >> bit) & 1);
    delayMicroseconds(kHalfCycleUs);
    digitalWrite(kClock, HIGH);
    // 在高电平内取样，时钟高半周期保留完整延时。
    delayMicroseconds(kReadDelayUs);
    result = (result << 1) | ((GPIO.in >> miso) & 1);
    delayMicroseconds(kHalfCycleUs - kReadDelayUs);
    if (mode == 0) digitalWrite(kClock, LOW);
  }
  return result;
}

inline __attribute__((always_inline)) uint32_t cycles() {
  uint32_t count;
  asm volatile("rsr.ccount %0" : "=a"(count));
  return count;
}

inline __attribute__((always_inline)) void waitCycles(uint32_t start, uint32_t duration) {
  while (uint32_t(cycles() - start) < duration) {}
}

// 保留 Mode 3/0 的上升沿采样，直接访问 GPIO，降低每个 SPI 位的开销。
uint8_t transferFast(uint8_t value, uint32_t misoMask, bool mode3) {
  uint8_t received = 0;
  for (uint8_t mask = 0x80; mask; mask >>= 1) {
    if (mode3) GPIO.out1_w1tc.val = kClockMask;
    if (value & mask) GPIO.out_w1ts = kMosiMask;
    else GPIO.out_w1tc = kMosiMask;
    waitCycles(cycles(), halfCycleTicks);
    GPIO.out1_w1ts.val = kClockMask;
    const uint32_t rising = cycles();
    waitCycles(rising, halfUsTicks / 2);
    received = (received << 1) | ((GPIO.in & misoMask) != 0);
    waitCycles(rising, halfCycleTicks);
    if (!mode3) GPIO.out1_w1tc.val = kClockMask;
  }
  return received;
}

void select(const Sensor& sensor) {
  if (halfCycleTicks == 0) {
    digitalWrite(kClock, sensor.mode == 3 ? HIGH : LOW);
    delayMicroseconds(kHalfCycleUs);
    digitalWrite(sensor.cs, LOW);
    delayMicroseconds(kHalfCycleUs);
    return;
  }
  if (sensor.mode == 3) GPIO.out1_w1ts.val = kClockMask;
  else GPIO.out1_w1tc.val = kClockMask;
  waitCycles(cycles(), halfCycleTicks);
  GPIO.out_w1tc = 1UL << sensor.cs;
  waitCycles(cycles(), halfCycleTicks);
}

void deselect(const Sensor& sensor) {
  if (halfCycleTicks == 0) {
    delayMicroseconds(kHalfCycleUs);
    digitalWrite(sensor.cs, HIGH);
    delayMicroseconds(slowGuardUs);
    return;
  }
  waitCycles(cycles(), halfCycleTicks);
  GPIO.out_w1ts = 1UL << sensor.cs;
  waitCycles(cycles(), halfCycleTicks);
}

uint8_t transfer(const Sensor& sensor, uint8_t value) {
  if (halfCycleTicks == 0) return transferSoftware(value, sensor.miso, sensor.mode);
  return transferFast(value, 1UL << sensor.miso, sensor.mode == 3);
}

uint8_t readRegister(const Sensor& sensor, uint8_t address) {
  select(sensor);
  transfer(sensor, address | 0x80);
  const uint8_t value = transfer(sensor, 0);
  deselect(sensor);
  return value;
}

void readAxesSingle(const Sensor& sensor, uint8_t* data) {
  for (size_t i = 0; i < kAxisBytes; ++i) data[i] = readRegister(sensor, kFirstAxis + i);
}

void writeRegister(const Sensor& sensor, uint8_t address, uint8_t value) {
  select(sensor);
  transfer(sensor, address & 0x7F);
  transfer(sensor, value);
  deselect(sensor);
}

bool readMatches(const Sensor& sensor, uint8_t address, uint8_t value, uint8_t mask = 0xFF) {
  // 多次确认固定寄存器，避免一次偶发读错影响初始化判断。
  unsigned matches = 0;
  for (unsigned attempt = 0; attempt < 5; ++attempt) {
    if ((readRegister(sensor, address) & mask) == (value & mask) && ++matches == 3) return true;
  }
  return false;
}

bool writeChecked(const Sensor& sensor, uint8_t address, uint8_t value, uint8_t mask = 0xFF) {
  if (readMatches(sensor, address, value, mask)) return true;
  for (int attempt = 0; attempt < 3; ++attempt) {
    writeRegister(sensor, address, value);
    delay(2);
    if (readMatches(sensor, address, value, mask)) return true;
    const unsigned actual = readRegister(sensor, address);
    Serial.printf("#WRITE %c reg=%02X expected=%02X actual=%02X\n",
                  sensor.name, address, value, actual);
  }
  return false;
}

bool initialize(Sensor& sensor, uint8_t rateCode) {
  if (!readMatches(sensor, 0x00, kId)) {
    const unsigned id = readRegister(sensor, 0x00);
    Serial.printf("#INIT %c FAIL ID=%02X\n", sensor.name, id);
    if (id == 0xFF) {
      // 用弱下拉判断回传线在片选有效时是否受到传感器驱动。
      pinMode(sensor.miso, INPUT_PULLDOWN);
      const unsigned pulledDownFirst = readRegister(sensor, 0x00);
      const unsigned pulledDownSecond = readRegister(sensor, 0x00);
      pinMode(sensor.miso, INPUT_PULLUP);
      const unsigned restored = readRegister(sensor, 0x00);
      Serial.printf("#MISO %c MODE=%u UP=%02X DOWN=%02X,%02X RESTORED=%02X\n",
                    sensor.name, sensor.mode, id, pulledDownFirst, pulledDownSecond, restored);
    }
    return false;
  }
  // 相同档位再次采集时，先验证现有配置，避免打断正在更新的数据。
  const unsigned revision = readRegister(sensor, 0x01);
  if (revision != 0 && revision != 0xFF &&
      readMatches(sensor, 0x01, revision) &&
      readMatches(sensor, kCtrl1, 0, 0x81) &&
      readMatches(sensor, kCtrl2, kFullScaleAccel | rateCode) &&
      readMatches(sensor, kCtrl3, kFullScaleGyro | rateCode) &&
      readMatches(sensor, kCtrl5, 0) &&
      readMatches(sensor, kFifoCtrl, 0, 0x83) &&
      readMatches(sensor, kCtrl7, 0x03, 0xB3) &&
      readMatches(sensor, 0x00, kId)) {
    sensor.revision = revision;
    Serial.printf("#INIT %c OK ID=%02X REV=%02X CTRL1=%02X CTRL2=%02X "
                  "CTRL3=%02X CTRL5=%02X CTRL7=%02X FIFO=%02X\n",
                  sensor.name, kId, sensor.revision,
                  readRegister(sensor, kCtrl1), readRegister(sensor, kCtrl2),
                  readRegister(sensor, kCtrl3), readRegister(sensor, kCtrl5),
                  readRegister(sensor, kCtrl7), readRegister(sensor, kFifoCtrl));
    Serial.printf("#CONFIG %c REUSED\n", sensor.name);
    return true;
  }
  writeRegister(sensor, 0x60, 0xB0);
  delay(25);
  bool resetOk = false;
  uint16_t lastDelayMs = 25;
  for (uint16_t delayMs : {25, 100, 200}) {
    if (delayMs != lastDelayMs) delay(delayMs - lastDelayMs);
    lastDelayMs = delayMs;
    const bool resultOk = readMatches(sensor, 0x4D, 0x80);
    const bool idOk = readMatches(sensor, 0x00, kId);
    resetOk = resultOk && idOk;
    if (!resetOk || delayMs > 25) {
      const unsigned result = readRegister(sensor, 0x4D);
      const unsigned id = readRegister(sensor, 0x00);
      Serial.printf("#RESETREAD %c MODE=%u WAIT_MS=%u RESULT=%02X ID=%02X RESULT_MATCH=%u ID_MATCH=%u\n",
                    sensor.name, sensor.mode, delayMs, result, id, resultOk, idOk);
    }
    if (resetOk) break;
  }
  Serial.printf("#RESET %c MODE=%u %s\n", sensor.name, sensor.mode, resetOk ? "OK" : "FAIL");
  if (!resetOk) {
    if (!readMatches(sensor, 0x00, kId)) return false;
    Serial.printf("#RESET %c MODE=%u TRY_DIRECT_CONFIG\n", sensor.name, sensor.mode);
  }
  for (int attempt = 0; attempt < 3; ++attempt) {
    sensor.revision = readRegister(sensor, 0x01);
    if (readMatches(sensor, 0x01, sensor.revision)) break;
    if (attempt == 2) {
      Serial.printf("#INIT %c FAIL REV=%02X\n", sensor.name, sensor.revision);
      return false;
    }
  }
  // 保留原固件的初始化时序、量程和字节序设置。
  const bool disabled = writeChecked(sensor, kCtrl7, 0, 0xB3);
  if (!resetOk && disabled) delay(40);
  const bool valid = disabled &&
                     writeChecked(sensor, kCtrl2, kFullScaleAccel | rateCode) &&
                     writeChecked(sensor, kCtrl3, kFullScaleGyro | rateCode) &&
                     writeChecked(sensor, kCtrl5, 0) &&
                     writeChecked(sensor, kFifoCtrl, 0, 0x83) &&
                     writeChecked(sensor, kCtrl7, 0x03, 0xB3) &&
                     readMatches(sensor, kCtrl2, kFullScaleAccel | rateCode) &&
                     readMatches(sensor, kCtrl3, kFullScaleGyro | rateCode);
  Serial.printf("#INIT %c %s ID=%02X REV=%02X CTRL1=%02X CTRL2=%02X "
                "CTRL3=%02X CTRL5=%02X CTRL7=%02X FIFO=%02X\n",
                sensor.name, valid ? "OK" : "FAIL", kId, sensor.revision,
                readRegister(sensor, kCtrl1), readRegister(sensor, kCtrl2),
                readRegister(sensor, kCtrl3), readRegister(sensor, kCtrl5),
                readRegister(sensor, kCtrl7), readRegister(sensor, kFifoCtrl));
  return valid;
}

void flushFrames() {
  if (pendingCount == 0) return;
  pending.sequence = nextUsbSequence++;
  pending.payloadBytes = pendingCount * sizeof(Frame);
  auto* raw = reinterpret_cast<uint8_t*>(&pending);
  const size_t crcOffset = offsetof(Packet, frames) + pending.payloadBytes;
  const uint32_t crc = esp_rom_crc32_le(0, raw + sizeof(pending.marker),
                                       crcOffset - sizeof(pending.marker));
  memcpy(raw + crcOffset, &crc, sizeof(crc));
  const size_t bytes = crcOffset + sizeof(crc);
  size_t written = 0;
  if (Serial.availableForWrite() >= static_cast<int>(bytes)) {
    written = Serial.write(raw, bytes);
  }
  if (written != bytes) {
    rejectedUsbBytes += bytes - written;
    ++rejectedUsbPackets;
    rejectedUsbSamples += pendingCount;
  }
  pendingCount = 0;
  lastFlushUs = micros();
}

void sample(Sensor& sensor, bool stream, uint32_t nominalPeriodUs) {
  const uint8_t tickLow = readRegister(sensor, kTimestamp);
  const uint8_t advanced = tickLow - uint8_t(sensor.lastTick);
  if (advanced == 0) return;
  const uint32_t timeUs = micros();
  const uint32_t elapsed = timeUs - sensor.lastUs;
  if (advanced > 2 * (elapsed / nominalPeriodUs) + 3) {
    ++sensor.retries;
    return;
  }

  uint8_t data[kAxisBytes];
  readAxesSingle(sensor, data);
  // 只复查一字节采样计数，避免读到两组样本拼接的数据。
  if (readRegister(sensor, kTimestamp) != tickLow) {
    ++sensor.retries;
    return;
  }
  const uint32_t tick = (sensor.lastTick + advanced) & kTickMask;
  if (sensor.samples != 0) {
    sensor.missed += advanced - 1;
    sensor.longestUs = max(sensor.longestUs, elapsed);
  }
  sensor.lastTick = tick;
  sensor.lastUs = timeUs;
  ++sensor.samples;

  if (stream) {
    Frame& frame = pending.frames[pendingCount++];
    frame = {{0xFF, 0xA5}, sensor.name, 0, timeUs, tick, {}};
    memcpy(frame.axes, data, sizeof(frame.axes));
    if (pendingCount == sizeof(pending.frames) / sizeof(pending.frames[0])) flushFrames();
  }
}

bool verifyFastRead(const Sensor& sensor, uint8_t rateCode, uint32_t ticks) {
  // 用已确认的配置检查快速读，避免用一次慢速读数当作基准。
  const uint8_t registers[][3] = {
    {0x00, kId, 0xFF}, {0x01, sensor.revision, 0xFF},
    {kCtrl2, uint8_t(kFullScaleAccel | rateCode), 0xFF},
    {kCtrl3, uint8_t(kFullScaleGyro | rateCode), 0xFF},
    {kCtrl7, 0x03, 0xB3},
  };
  halfCycleTicks = ticks;
  for (const auto& reg : registers) {
    if (!readMatches(sensor, reg[0], reg[1], reg[2])) {
      Serial.printf("#CHECK %c FAIL reg=%02X expected=%02X actual=%02X\n",
                    sensor.name, reg[0], reg[1], readRegister(sensor, reg[0]));
      return false;
    }
  }
  Serial.printf("#CHECK %c MATCH\n", sensor.name);
  return true;
}

void writeCapabilities() {
  Serial.print("#CAPS 1 rates=");
  for (size_t i = 0; i < kRateCount; ++i) {
    Serial.printf("%s%u:%lu", i == 0 ? "" : ",", static_cast<unsigned>(i),
                  static_cast<unsigned long>(kRates[i].centiHz));
  }
  Serial.printf(" round_ms=%lu accel_lsb_g=%u gyro_lsb_dps=%u\n",
                static_cast<unsigned long>(kDurationUs / 1000), kAccelLsbPerG, kGyroLsbPerDps);
}

void pollStopCommand() {
  while (Serial.available()) {
    if (Serial.read() == 'X') stopRequested = true;
  }
}

void run(char route, uint8_t rate, char bus, bool stream) {
  // 握手与配置读回留出额外片选间隔，采样阶段缩短空闲期。
  slowGuardUs = 200;
  const RateSetting& setting = kRates[rate];
  const bool forceMode0 = bus == 'P';
  const uint32_t ticks = bus == 'F' || forceMode0 ? halfUsTicks : bus == 'K' ? 2 * halfUsTicks : 0;
  for (Sensor& sensor : sensors) {
    sensor.initialized = false;
    if (route != 'D' && route != sensor.name) continue;
    halfCycleTicks = 0;
    sensor.samples = sensor.missed = sensor.retries = sensor.longestUs = 0;
    for (uint8_t mode : {3, 0}) {
      if (forceMode0 && mode != 0) continue;
      sensor.mode = mode;
      sensor.initialized = initialize(sensor, setting.odr);
      if (sensor.initialized && ticks != 0) {
        sensor.initialized = verifyFastRead(sensor, setting.odr, ticks);
      }
      if (sensor.initialized) break;
      halfCycleTicks = 0;
    }
    Serial.printf("#SPIPATH %c %s\n", sensor.name,
                  sensor.initialized ? "SINGLE" : "OFF");
  }
  halfCycleTicks = ticks;
  slowGuardUs = kHalfCycleUs;
  delay(500);
  bool any = false;
  for (Sensor& sensor : sensors) {
    if (!sensor.initialized) continue;
    any = true;
    sensor.lastTick = readRegister(sensor, kTimestamp);
    sensor.lastUs = micros();
  }
  Serial.printf("#START %c %u %c %c\n", route, rate, bus, stream ? 'Y' : 'N');
  const uint32_t started = micros();
  stopRequested = false;
  lastFlushUs = started;
  rejectedUsbBytes = 0;
  nextUsbSequence = rejectedUsbPackets = rejectedUsbSamples = 0;
  uint32_t quietWindow = started;
  const uint32_t nominalPeriodUs = setting.periodUs;
  while (any && uint32_t(micros() - started) < kDurationUs) {
    pollStopCommand();
    if (stopRequested) break;
    for (Sensor& sensor : sensors) {
      if (stopRequested) break;
      if (sensor.initialized) sample(sensor, stream, nominalPeriodUs);
    }
    if (stream && uint32_t(micros() - lastFlushUs) >= 3000) flushFrames();
    // 定时交回处理器，采样空档会计入结果。
    if (uint32_t(micros() - quietWindow) >= 100000) {
      delay(1);
      quietWindow = micros();
    }
  }

  const uint32_t elapsed = micros() - started;
  flushFrames();
  if (stopRequested) Serial.println("#STOP requested=1");
  for (const Sensor& sensor : sensors) {
    if (!sensor.initialized) continue;
    Serial.printf("#END %c elapsed_us=%lu samples=%lu missed=%lu retries=%lu max_us=%lu\n",
                  sensor.name, static_cast<unsigned long>(elapsed),
                  static_cast<unsigned long>(sensor.samples), static_cast<unsigned long>(sensor.missed),
                  static_cast<unsigned long>(sensor.retries), static_cast<unsigned long>(sensor.longestUs));
  }
  Serial.printf("#DONE usb_rejected_bytes=%lu packets=%lu rejected_packets=%lu rejected_samples=%lu\n",
                static_cast<unsigned long>(rejectedUsbBytes), static_cast<unsigned long>(nextUsbSequence),
                static_cast<unsigned long>(rejectedUsbPackets), static_cast<unsigned long>(rejectedUsbSamples));
  stopRequested = false;
}
}  // namespace

void setup() {
  for (const Sensor& sensor : sensors) {
    pinMode(sensor.cs, OUTPUT);
    digitalWrite(sensor.cs, HIGH);
    pinMode(sensor.miso, INPUT_PULLUP);
  }
  pinMode(kClock, OUTPUT);
  digitalWrite(kClock, HIGH);
  pinMode(kMosi, OUTPUT);
  digitalWrite(kMosi, LOW);
  halfUsTicks = getCpuFrequencyMhz() / 2;
  Serial.setTxBufferSize(8192);
  Serial.begin(115200);
  Serial.setTxTimeoutMs(2);
  delay(100);
}

void loop() {
  static char command[4];
  static size_t length = 0;
  while (Serial.available()) {
    const int byte = Serial.read();
    if (byte == '\r') continue;
    if (byte != '\n') {
      if (length < sizeof(command)) command[length++] = byte;
      else length = sizeof(command) + 1;
      continue;
    }
    if (length == 1 && command[0] == '?') {
      Serial.println("#READY minimal-test 4");
    } else if (length == 1 && command[0] == '!') {
      writeCapabilities();
    } else if (length == sizeof(command) &&
               (command[0] == 'A' || command[0] == 'B' || command[0] == 'D') &&
               command[1] >= '0' && command[1] < '0' + kRateCount &&
               (command[2] == 'L' || command[2] == 'K' || command[2] == 'F' || command[2] == 'P') &&
               (command[3] == 'Y' || command[3] == 'N')) {
      run(command[0], command[1] - '0', command[2], command[3] == 'Y');
    } else {
      Serial.println("#ERROR command");
    }
    length = 0;
  }
  delay(1);
}
