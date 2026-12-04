#include <Arduino.h>
#include <esp_system.h>
#include <esp_timer.h>

#if !ARDUINO_USB_CDC_ON_BOOT
#error Enable USB CDC On Boot so D7 is available for SPI
#endif

constexpr uint8_t kClock = D7;
constexpr uint8_t kMosi = D10;
constexpr unsigned kHalfPeriodUs = 5;
constexpr uint32_t kProbeMs = 1000;
constexpr uint32_t kStallMs = 300;
constexpr uint32_t kSettleMs = 64;
constexpr uint8_t kExpectedCtrl1Mask = 0xE1;
constexpr uint8_t kExpectedCtrl7Mask = 0xA3;
constexpr uint8_t kFifoModeMask = 0x83;

constexpr uint8_t kWhoAmI = 0x00;
constexpr uint8_t kExpectedId = 0x05;
constexpr uint8_t kRevision = 0x01;
constexpr uint8_t kResetResult = 0x4D;

constexpr uint8_t kCtrl1 = 0x02;
constexpr uint8_t kCtrl2 = 0x03;
constexpr uint8_t kCtrl5 = 0x06;
constexpr uint8_t kCtrl7 = 0x08;
constexpr uint8_t kFifoCtrl = 0x14;
constexpr uint8_t kStatus0 = 0x2E;
constexpr uint8_t kTimestamp = 0x30;

constexpr uint8_t kSerialConfig = 0x40;  // 四线 SPI、地址递增、小端。
constexpr uint8_t kAccelConfig = 0x17;   // ±4 g、加速度单独运行时为 62.5 Hz。
constexpr uint8_t kAccelEnable = 0x01;   // 普通采样，只启用加速度计。

struct Sensor {
  char name;
  uint8_t miso;
  uint8_t cs;
  uint8_t id = 0;
  uint8_t mode = 3;
  uint8_t revision = 0;
  uint8_t resetResult = 0xFF;
  uint8_t ctrl1 = 0;
  uint8_t ctrl2 = 0;
  uint8_t ctrl7 = 0;
  uint8_t fifo = 0;
  const char* state = "NO_DATA";
  bool configured = false;
  uint32_t nextProbe = 0;
  uint32_t lastDataMs = 0;
  uint32_t lastTick = UINT32_MAX;
  unsigned long long sequence = 0;

  Sensor(char label, uint8_t input, uint8_t select) : name(label), miso(input), cs(select) {}
};

void readRegisters(const Sensor& sensor, uint8_t address, uint8_t* bytes, size_t count);
uint8_t readRegister(const Sensor& sensor, uint8_t address);
void writeRegister(const Sensor& sensor, uint8_t address, uint8_t value);
bool configureSensor(Sensor& sensor);
void probeSensor(Sensor& sensor);
void reportConfiguration(const Sensor& sensor);
void reportIdentity(const Sensor& sensor, const uint8_t* ids);
void selectSensor(const Sensor& sensor);
void reportState(const Sensor& sensor);
void readAcceleration(Sensor& sensor, uint32_t now);
void serviceSensor(Sensor& sensor, uint32_t now);

Sensor sensors[] = {{'A', D1, D0}, {'B', D3, D2}};
uint32_t bootId;

uint8_t transferByte(uint8_t value, uint8_t miso, uint8_t mode) {
  uint8_t result = 0;
  for (int bit = 7; bit >= 0; --bit) {
    if (mode == 3) digitalWrite(kClock, LOW);
    digitalWrite(kMosi, (value >> bit) & 1);
    delayMicroseconds(kHalfPeriodUs);
    digitalWrite(kClock, HIGH);
    // 与已在实机通过的通信实验时序一致，上升沿后先采样再延时。
    result = (result << 1) | digitalRead(miso);
    delayMicroseconds(kHalfPeriodUs);
    if (mode == 0) digitalWrite(kClock, LOW);
  }
  return result;
}

void selectSensor(const Sensor& sensor) {
  // 在两颗芯片均未选中时切换共享时钟的空闲电平。
  digitalWrite(kClock, sensor.mode == 3 ? HIGH : LOW);
  delayMicroseconds(kHalfPeriodUs);
  digitalWrite(sensor.cs, LOW);
  delayMicroseconds(kHalfPeriodUs);
}

void readRegisters(const Sensor& sensor, uint8_t address, uint8_t* bytes, size_t count) {
  selectSensor(sensor);
  transferByte(address | 0x80, sensor.miso, sensor.mode);
  for (size_t index = 0; index < count; ++index) {
    bytes[index] = transferByte(0, sensor.miso, sensor.mode);
  }
  delayMicroseconds(kHalfPeriodUs);
  digitalWrite(sensor.cs, HIGH);
  delayMicroseconds(kHalfPeriodUs);
}

uint8_t readRegister(const Sensor& sensor, uint8_t address) {
  uint8_t value = 0;
  readRegisters(sensor, address, &value, 1);
  return value;
}

void writeRegister(const Sensor& sensor, uint8_t address, uint8_t value) {
  selectSensor(sensor);
  transferByte(address & 0x7F, sensor.miso, sensor.mode);
  transferByte(value, sensor.miso, sensor.mode);
  delayMicroseconds(kHalfPeriodUs);
  digitalWrite(sensor.cs, HIGH);
  delayMicroseconds(kHalfPeriodUs);
}

bool configureSensor(Sensor& sensor) {
  sensor.resetResult = readRegister(sensor, kResetResult);
  writeRegister(sensor, kCtrl7, 0);
  delay(1);
  writeRegister(sensor, kCtrl1, kSerialConfig);
  writeRegister(sensor, kCtrl2, kAccelConfig);
  writeRegister(sensor, kCtrl5, 0);      // 保持芯片默认滤波路径。
  writeRegister(sensor, kFifoCtrl, 0);  // 旁路 FIFO，读取输出寄存器。
  writeRegister(sensor, kCtrl7, kAccelEnable);
  delay(2);
  // 逐项回读，失败时也报告全部实测值。
  sensor.ctrl1 = readRegister(sensor, kCtrl1);
  sensor.ctrl2 = readRegister(sensor, kCtrl2);
  sensor.ctrl7 = readRegister(sensor, kCtrl7);
  sensor.fifo = readRegister(sensor, kFifoCtrl);
  return (sensor.ctrl1 & kExpectedCtrl1Mask) == kSerialConfig &&
         sensor.ctrl2 == kAccelConfig &&
         (sensor.ctrl7 & kExpectedCtrl7Mask) == kAccelEnable &&
         (sensor.fifo & kFifoModeMask) == 0;
}

void probeSensor(Sensor& sensor) {
  const uint8_t modes[] = {sensor.mode, static_cast<uint8_t>(sensor.mode == 0 ? 3 : 0)};
  bool identified = false;
  for (uint8_t mode : modes) {
    sensor.mode = mode;
    uint8_t ids[3];
    for (uint8_t& id : ids) {
      id = readRegister(sensor, kWhoAmI);
      delayMicroseconds(200);
    }
    sensor.revision = readRegister(sensor, kRevision);
    reportIdentity(sensor, ids);
    sensor.id = ids[2];
    if (ids[0] != kExpectedId || ids[1] != kExpectedId || ids[2] != kExpectedId) {
      for (uint8_t id : ids) {
        if (id != kExpectedId) sensor.id = id;
      }
      continue;
    }
    identified = true;
    const bool valid = configureSensor(sensor);
    reportConfiguration(sensor);
    if (valid) {
      sensor.configured = true;
      sensor.lastTick = UINT32_MAX;
      sensor.lastDataMs = millis();
      sensor.state = "NO_DATA";
      return;
    }
  }
  sensor.state = identified ? "CONFIG" : "BAD_ID";
  if (identified) sensor.id = kExpectedId;

}

uint16_t crc16(const char* text) {
  uint16_t crc = 0xFFFF;
  for (; *text; ++text) {
    crc ^= static_cast<uint16_t>(*text) << 8;
    for (int bit = 0; bit < 8; ++bit) {
      crc = (crc << 1) ^ ((crc & 0x8000) ? 0x1021 : 0);
    }
  }
  return crc;
}

void sendFrame(const char* payload) {
  if (Serial) {
    char frame[112];
    const int length = snprintf(frame, sizeof(frame), "$%s*%04X\n", payload,
                                static_cast<unsigned>(crc16(payload)));
    if (length > 0 && static_cast<size_t>(length) < sizeof(frame)) {
      Serial.write(reinterpret_cast<const uint8_t*>(frame), static_cast<size_t>(length));
    }
  }
}

void reportState(const Sensor& sensor) {
  char payload[40];
  snprintf(payload, sizeof(payload), "QMA1,%08lX,S,%c,%s,%02X",
           static_cast<unsigned long>(bootId), sensor.name, sensor.state,
           static_cast<unsigned>(sensor.id));
  sendFrame(payload);
}

void reportIdentity(const Sensor& sensor, const uint8_t* ids) {
  char payload[55];
  snprintf(payload, sizeof(payload), "QMA1,%08lX,I,%c,%u,%02X,%02X,%02X,%02X",
           static_cast<unsigned long>(bootId), sensor.name, static_cast<unsigned>(sensor.mode),
           static_cast<unsigned>(ids[0]), static_cast<unsigned>(ids[1]),
           static_cast<unsigned>(ids[2]), static_cast<unsigned>(sensor.revision));
  sendFrame(payload);
}

void reportConfiguration(const Sensor& sensor) {
  char payload[70];
  snprintf(payload, sizeof(payload), "QMA1,%08lX,C,%c,%u,%02X,%02X,%02X,%02X,%02X,%02X",
           static_cast<unsigned long>(bootId), sensor.name, static_cast<unsigned>(sensor.mode),
           static_cast<unsigned>(sensor.revision), static_cast<unsigned>(sensor.resetResult),
           static_cast<unsigned>(sensor.ctrl1), static_cast<unsigned>(sensor.ctrl2),
           static_cast<unsigned>(sensor.ctrl7), static_cast<unsigned>(sensor.fifo));
  sendFrame(payload);
}

uint32_t decodeTimestamp(const uint8_t* bytes) {
  return static_cast<uint32_t>(bytes[0]) |
         (static_cast<uint32_t>(bytes[1]) << 8) |
         (static_cast<uint32_t>(bytes[2]) << 16);
}

int decodeAxis(const uint8_t* bytes) {
  const int value = bytes[0] | (static_cast<int>(bytes[1]) << 8);
  return value >= 32768 ? value - 65536 : value;
}

void readAcceleration(Sensor& sensor, uint32_t now) {
  const uint8_t status = readRegister(sensor, kStatus0);
  // 保留位全部置位通常是 MISO 未被驱动，不把这种读数当成加速度。
  if ((status & 0xFC) != 0 || (status & 0x01) == 0) return;

  // 一次连续读取 0x30–0x3A。字节 3、4 是温度，跳过。
  uint8_t block[11];
  uint8_t timestampCheck[3];
  readRegisters(sensor, kTimestamp, block, sizeof(block));
  const unsigned long long timeUs = static_cast<unsigned long long>(esp_timer_get_time());
  readRegisters(sensor, kTimestamp, timestampCheck, sizeof(timestampCheck));
  const uint32_t tick = decodeTimestamp(block);
  // 若读取过程中发生样本更新，舍弃这次可能混有前后两帧的读数。
  if (tick == sensor.lastTick || tick != decodeTimestamp(timestampCheck)) return;

  const bool firstSample = sensor.lastTick == UINT32_MAX;
  sensor.lastTick = tick;
  sensor.lastDataMs = now;
  sensor.state = "OK";
  ++sensor.sequence;
  if (firstSample) reportState(sensor);
  char payload[100];
  snprintf(payload, sizeof(payload), "QMA1,%08lX,D,%c,%llu,%llu,%lu,%d,%d,%d",
           static_cast<unsigned long>(bootId), sensor.name, sensor.sequence, timeUs,
           static_cast<unsigned long>(tick), decodeAxis(block + 5),
           decodeAxis(block + 7), decodeAxis(block + 9));
  sendFrame(payload);
}

void serviceSensor(Sensor& sensor, uint32_t now) {
  if (static_cast<int32_t>(now - sensor.nextProbe) >= 0) {
    sensor.nextProbe = now + kProbeMs;
    if (sensor.configured) {
      sensor.id = readRegister(sensor, kWhoAmI);
      sensor.configured = sensor.id == kExpectedId;
      if (sensor.configured) reportConfiguration(sensor);
    }
    if (!sensor.configured) probeSensor(sensor);
    reportState(sensor);
    now = millis();
  }
  if (!sensor.configured) return;
  if (sensor.lastTick == UINT32_MAX && now - sensor.lastDataMs < kSettleMs) return;
  readAcceleration(sensor, now);
  if (now - sensor.lastDataMs >= kStallMs) {
    sensor.configured = false;
    sensor.state = "NO_DATA";
    reportState(sensor);
  }
}

void setup() {
  for (const Sensor& sensor : sensors) {
    pinMode(sensor.cs, OUTPUT);
    digitalWrite(sensor.cs, HIGH);
    pinMode(sensor.miso, INPUT_PULLUP);
  }
  pinMode(kClock, OUTPUT);
  pinMode(kMosi, OUTPUT);
  Serial.begin(115200);
  Serial.setTxTimeoutMs(2);  // 限制主机接收停顿对采样的影响。
  bootId = esp_random();
  // 等待芯片上电初始化，身份确认前只读寄存器。
  delay(100);
}

void loop() {
  for (Sensor& sensor : sensors) {
    serviceSensor(sensor, millis());
  }
  delay(1);
}
