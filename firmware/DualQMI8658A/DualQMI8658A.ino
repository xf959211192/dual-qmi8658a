#include <Arduino.h>
#include <esp_system.h>

#if !ARDUINO_USB_CDC_ON_BOOT
#error Enable USB CDC On Boot to keep D7 available for SPI
#endif

constexpr uint8_t kClock = D7;
constexpr uint8_t kMosi = D10;
constexpr uint8_t kAttempts = 20;
constexpr uint8_t kExpectedId = 0x05;
constexpr unsigned kHalfPeriodUs = 5;

struct Sensor {
  uint8_t miso;
  uint8_t cs;
};

uint8_t readId(const Sensor& sensor, uint8_t mode);

constexpr Sensor kSensorA{D1, D0};
constexpr Sensor kSensorB{D3, D2};
uint32_t bootId;
unsigned long long roundNumber = 0;
unsigned long long total = 0;
unsigned long long passedA = 0;
unsigned long long passedB = 0;

uint8_t transferByte(uint8_t value, uint8_t miso, uint8_t mode) {
  uint8_t result = 0;
  for (int bit = 7; bit >= 0; --bit) {
    // Mode 3 先产生下降沿。两种模式均在上升沿后采样。
    if (mode == 3) digitalWrite(kClock, LOW);
    digitalWrite(kMosi, (value >> bit) & 1);
    delayMicroseconds(kHalfPeriodUs);
    digitalWrite(kClock, HIGH);
    result = (result << 1) | digitalRead(miso);
    delayMicroseconds(kHalfPeriodUs);
    if (mode == 0) digitalWrite(kClock, LOW);
  }
  return result;
}

uint8_t readId(const Sensor& sensor, uint8_t mode) {
  // 此时两路 CS 均为高电平，允许切换时钟空闲状态。
  digitalWrite(kClock, mode == 3 ? HIGH : LOW);
  delayMicroseconds(5);
  digitalWrite(sensor.cs, LOW);
  delayMicroseconds(5);
  transferByte(0x80 | 0x00, sensor.miso, mode);
  const uint8_t id = transferByte(0, sensor.miso, mode);
  delayMicroseconds(5);
  digitalWrite(sensor.cs, HIGH);
  return id;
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

void setup() {
  pinMode(kSensorA.cs, OUTPUT);
  digitalWrite(kSensorA.cs, HIGH);
  pinMode(kSensorB.cs, OUTPUT);
  digitalWrite(kSensorB.cs, HIGH);
  pinMode(kSensorA.miso, INPUT_PULLUP);
  pinMode(kSensorB.miso, INPUT_PULLUP);
  pinMode(kClock, OUTPUT);
  pinMode(kMosi, OUTPUT);
  Serial.begin(115200);
  bootId = esp_random();
  delay(100);
}

void loop() {
  ++roundNumber;
  unsigned roundA = 0, roundB = 0;
  const uint8_t modes[] = {3, 0};
  for (uint8_t mode : modes) {
    unsigned modeA = 0, modeB = 0;
    for (unsigned index = 1; index <= kAttempts; ++index) {
      const uint8_t idA = readId(kSensorA, mode);
      const uint8_t idB = readId(kSensorB, mode);
      const bool okA = idA == kExpectedId;
      const bool okB = idB == kExpectedId;
      modeA += okA;
      modeB += okB;
      roundA += okA;
      roundB += okB;
      passedA += okA;
      passedB += okB;
      ++total;
      if (Serial) {
        char payload[160];
        snprintf(payload, sizeof(payload),
                 "QMI1,%08lX,%llu,%u,%u,%02X,%02X,%u,%u,%u,%u,%llu,%llu,%llu",
                 static_cast<unsigned long>(bootId), roundNumber,
                 static_cast<unsigned>(mode), index,
                 static_cast<unsigned>(idA), static_cast<unsigned>(idB),
                 modeA, modeB, roundA, roundB, total, passedA, passedB);
        Serial.printf("$%s*%04X\n", payload, static_cast<unsigned>(crc16(payload)));
      }
      delay(15);
    }
  }
  delay(1000);
}
