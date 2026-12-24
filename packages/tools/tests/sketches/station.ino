// A small weather station: a BME280 measures, an SSD1306 display shows the temperature.
// Both are on I2C: SDA on A4, SCL on A5. Send "f" or "c" over Serial to choose the unit.
#include <Wire.h>

const byte DISPLAY_ADDRESS = 0x3C;
const byte SENSOR_ADDRESS = 0x77;

// Digits of 5x7 dots, column by column, the lowest bit at the top. Then "-", ".", "C", "F" and a space.
const byte FONT[][5] PROGMEM = {
  {0x3E, 0x51, 0x49, 0x45, 0x3E}, {0x00, 0x42, 0x7F, 0x40, 0x00}, {0x42, 0x61, 0x51, 0x49, 0x46}, {0x21, 0x41, 0x45, 0x4B, 0x31},
  {0x18, 0x14, 0x12, 0x7F, 0x10}, {0x27, 0x45, 0x45, 0x45, 0x39}, {0x3C, 0x4A, 0x49, 0x49, 0x30}, {0x01, 0x71, 0x09, 0x05, 0x03},
  {0x36, 0x49, 0x49, 0x49, 0x36}, {0x06, 0x49, 0x49, 0x29, 0x1E}, {0x08, 0x08, 0x08, 0x08, 0x08}, {0x00, 0x60, 0x60, 0x00, 0x00},
  {0x3E, 0x41, 0x41, 0x41, 0x22}, {0x7F, 0x09, 0x09, 0x09, 0x01}, {0x00, 0x00, 0x00, 0x00, 0x00},
};

// Commands that prepare a 128x64 display.
const byte SETUP[] PROGMEM = {
  0xAE,        // off while we change things
  0x20, 0x00,  // go on to the next line by itself
  0xA1, 0xC8,  // upright
  0xDA, 0x12,  // how the glass is wired
  0x81, 0xCF,  // contrast
  0x8D, 0x14,  // start the charge pump, or it stays dark
  0xAF,        // on
};

unsigned int T1;  // the sensor's own calibration
int T2, T3;
bool fahrenheit = false;

void command(byte c) {
  Wire.beginTransmission(DISPLAY_ADDRESS);
  Wire.write(0x00);  // a command follows
  Wire.write(c);
  Wire.endTransmission();
}

// The part of the display that the next bytes fill: columns, and pages of 8 rows.
void window(byte x0, byte x1, byte page0, byte page1) {
  command(0x21); command(x0); command(x1);
  command(0x22); command(page0); command(page1);
}

void clearDisplay() {
  window(0, 127, 0, 7);
  for (int i = 0; i < 1024; i += 16) {
    Wire.beginTransmission(DISPLAY_ADDRESS);
    Wire.write(0x40);  // pixels follow
    for (byte k = 0; k < 16; k++) Wire.write(0);
    Wire.endTransmission();
  }
}

// One character, four times as large: 20x28 dots, on pages 2 to 5.
void bigCharacter(byte x, byte which) {
  window(x, x + 19, 2, 5);
  for (byte page = 0; page < 4; page++) {
    Wire.beginTransmission(DISPLAY_ADDRESS);
    Wire.write(0x40);
    for (byte column = 0; column < 20; column++) {
      byte dots = pgm_read_byte(&FONT[which][column / 4]);
      byte out = 0;
      for (byte bit = 0; bit < 8; bit++)
        if (dots & (1 << ((page * 8 + bit) / 4))) out |= 1 << bit;
      Wire.write(out);
    }
    Wire.endTransmission();
  }
}

unsigned int word16(byte reg) {
  Wire.beginTransmission(SENSOR_ADDRESS);
  Wire.write(reg);
  Wire.endTransmission(false);
  Wire.requestFrom(SENSOR_ADDRESS, (byte)2);
  byte low = Wire.read();
  return low | (Wire.read() << 8);
}

// Hundredths of a degree Celsius. The formula is in the datasheet of the BME280.
long temperature() {
  Wire.beginTransmission(SENSOR_ADDRESS);
  Wire.write(0xFA);
  Wire.endTransmission(false);
  Wire.requestFrom(SENSOR_ADDRESS, (byte)3);
  long raw = (long)Wire.read() << 12;
  raw |= (long)Wire.read() << 4;
  raw |= Wire.read() >> 4;
  long a = (((raw >> 3) - ((long)T1 << 1)) * T2) >> 11;
  long b = ((((raw >> 4) - (long)T1) * ((raw >> 4) - (long)T1) >> 12) * T3) >> 14;
  return ((a + b) * 5 + 128) >> 8;
}

void setup() {
  Serial.begin(9600);
  Wire.begin();
  Wire.setClock(400000);
  for (byte i = 0; i < sizeof(SETUP); i++) command(pgm_read_byte(&SETUP[i]));
  clearDisplay();
  T1 = word16(0x88);
  T2 = word16(0x8A);
  T3 = word16(0x8C);
  Wire.beginTransmission(SENSOR_ADDRESS);
  Wire.write(0xF4);
  Wire.write(0x23);  // measure the temperature again and again
  Wire.endTransmission();
  delay(20);
}

void loop() {
  if (Serial.available()) {
    char c = Serial.read();
    if (c == 'f') fahrenheit = true;
    if (c == 'c') fahrenheit = false;
  }
  long t = temperature();
  if (fahrenheit) t = t * 9 / 5 + 3200;
  Serial.print(t / 100.0);
  Serial.println(fahrenheit ? " F" : " C");
  int tenths = (t + (t < 0 ? -5 : 5)) / 10;
  byte x = 0;
  bigCharacter(x, tenths < 0 ? 10 : tenths >= 1000 ? tenths / 1000 : 14);
  tenths = abs(tenths) % 1000;
  bigCharacter(x + 24, tenths / 100);
  bigCharacter(x + 48, tenths / 10 % 10);
  bigCharacter(x + 64, 11);
  bigCharacter(x + 80, tenths % 10);
  bigCharacter(x + 104, fahrenheit ? 13 : 12);
  delay(500);
}
