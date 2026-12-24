#include <Wire.h>                  // I2C: SDA is A4 and SCL is A5

const int SENSOR = 2;              // DATA of the DHT22
const byte LCD = 0x27;             // the display's address. Some have 0x3F

float celsius, humidity;

void setup() {
  Wire.begin();
  startDisplay();
}

void loop() {
  char line[17];
  if (measure()) {
    int tenths = round(celsius * 10);
    snprintf(line, sizeof line, "%s%d.%d \xDF" "C  %d %%  ", tenths < 0 ? "-" : "", abs(tenths) / 10, abs(tenths) % 10, (int)round(humidity));
    print(0, line);
    print(1, humidity < 30 ? "Air is too dry  " : humidity > 65 ? "Open the window " : "Feels good      ");
  } else {
    print(0, "No answer       ");
  }
  delay(2000);                     // the sensor needs that long
}

// --- The sensor: 40 bits on one wire. A long pulse is a 1, a short one a 0.

bool measure() {
  byte raw[5];
  digitalWrite(SENSOR, LOW);       // wake it up
  pinMode(SENSOR, OUTPUT);
  delay(2);
  pinMode(SENSOR, INPUT_PULLUP);
  if (pulseIn(SENSOR, HIGH, 1000) == 0) return false;
  for (int i = 0; i < 40; i++) {
    unsigned long time = pulseIn(SENSOR, HIGH, 1000);
    if (time == 0) return false;
    raw[i / 8] = raw[i / 8] << 1 | (time > 45);
  }
  if (raw[4] != byte(raw[0] + raw[1] + raw[2] + raw[3])) return false;   // something got lost
  humidity = (raw[0] << 8 | raw[1]) / 10.0;
  celsius = ((raw[2] & 127) << 8 | raw[3]) / 10.0;
  if (raw[2] & 128) celsius = -celsius;
  return true;
}

// --- The display takes each letter in two halves of four bits.

void half(byte bits, bool letter) {
  byte value = (bits & 0xF0) | 8 | letter;    // the 8 is its light
  Wire.beginTransmission(LCD);
  Wire.write(value | 4);           // it reads them when this bit goes back to 0
  Wire.write(value);
  Wire.endTransmission();
}

void send(byte value, bool letter) {
  half(value, letter);
  half(value << 4, letter);
}

void print(int line, const char* text) {
  send(line == 0 ? 0x80 : 0xC0, false);       // to the beginning of the line
  while (*text) send(*text++, true);
}

void startDisplay() {
  delay(50);
  for (int i = 0; i < 3; i++) {
    half(0x30, false);
    delay(5);
  }
  half(0x20, false);               // four wires
  send(0x28, false);               // two lines
  send(0x0C, false);               // on
  send(0x01, false);               // clear
  delay(2);
}
