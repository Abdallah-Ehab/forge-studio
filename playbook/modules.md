# Code for displays, sensors and other modules

Forge never downloads Arduino libraries, so this page talks to each part with what every installation has: `digitalWrite`, `pulseIn`,
`tone`, Wire and SPI. `Servo`, `LiquidCrystal` and `Stepper` don't come with the compiler either. If the user has installed a library, use
that instead. If a sketch needs one that is missing, `firmware_check` names it with the command that installs it, such as
`arduino-cli lib install "Servo"`. Tell the user that command, or offer the code from this page. Don't run it yourself. Every piece of code here is compiled and run by Forge's tests on an Arduino Uno. Copy it, change the pins, and check
the result with `firmware_run`.

Find the parts with `parts_search`; everyday words such as "light sensor" or "beeper" work. The controls in the table go in `before` and
`moments`, with the ref of the part in front: `U2.distance`.

| Part | Id | Wires | Controls |
|---|---|---|---|
| Distance, HC-SR04 | `hc-sr04` | TRIG, ECHO on any pins | distance, 2 to 450 cm (above 400: no echo) |
| Temperature and humidity | `dht11-module-generic`, `dht22-am2302` | DATA; the DHT22 needs 4.7 to 10 kohm to its supply | temperature, humidity |
| Exact thermometer | `ds18b20` | DQ with 4.7 kohm to the supply; several on one pin | temperature |
| Infrared receiver | `ir-receiver-tsop38238` | OUT | key, such as "Power" or "5"; "" lets it go |
| Rotary encoder | `rotary-encoder-ky-040` | CLK, DT, SW | position in clicks, pressed |
| Keypad 4x4 | `keypad-4x4` | R1 to R4, C1 to C4 | key, such as "5" or "#"; "" lets it go |
| Colour LEDs, WS2812 | `ws2812b-strip-8`, `ws2812b-ring-12` | DIN; DOUT to the next one | none; the parameter `pixels` sets how many |
| Digit, seven segments | `seven-segment-sc56-11ewa` | A to G and DP, each with 330 ohm; CC to ground | none |
| Four digits, TM1637 | `tm1637-4-digit` | CLK, DIO | none |
| Buzzer that plays notes | `buzzer-passive-cem-1203` | one leg at a pin with 100 ohm, or behind a transistor | none |
| Buzzer that only beeps | `buzzer-active-tmb12a05` | behind a transistor, because it takes 30 mA | none |
| Letters, LCD 16x2 | `lcd-1602-i2c` | I2C, 0x27 | none |
| Acceleration and rotation | `mpu6050-gy-521` | I2C, 0x68 | acceleration_x to _z in g, rotation_x to _z |
| 16 servos, PCA9685 | `adafruit-815` | I2C, 0x40 | none; the result names each pulse length |
| 8 more outputs, 74HC595 | `sn74hc595n` | SER, SRCLK, RCLK on any pins; OE to ground, SRCLR to 5 V | none |
| Memory, 24C32 | `at24c32` | I2C, 0x50; needs pull-ups | none |
| Light sensor | `photoresistor-gl5528` | analog, with 10 kohm | light in lux |
| Thermistor 10k | `thermistor-ntc-10k` | analog, with 10 kohm | temperature |
| Temperature as a voltage | `tmp36` | analog | temperature |
| Joystick | `joystick-ky-023` | VRX and VRY analog, SW digital | x and y from 0 to 1, pressed |
| Motion of people, PIR | `pir-hc-sr501` | OUT | active; OUT stays high for its parameter hold_time, 5 s |
| Soil moisture | `soil-moisture-v1.2` | AOUT analog; the wetter, the lower | moisture in percent, 0 in air and 100 in water |
| Line sensor, TCRT5000 | `tcrt5000-module` | AO analog, DO digital, high over black | darkness of the floor in percent, threshold (its screw) |
| Two motors, L298N | `l298n-module` | IN1 to IN4 for the direction, ENA and ENB for the speed; the motors get about 2 V less than its supply | none |
| Two motors, L9110S | `l9110s-module` | A-IA, A-IB, B-IA, B-IB; 0.8 A per motor | none |
| Pump or motor in one direction | `water-pump-mini-3-6v` behind a `mosfet-module-irf520` | SIG; on when HIGH. Diode 1N4007 from V- to V+ | none |
| Relay module | `relay-module-5v-1ch` | IN; on when LOW | none |

The outputs of the 74HC595 and the PCA9685 drive LEDs, transistors and servos in the circuit simulation, and in Motion sim > Live a
servo at a PCA9685 turns its joint. The last eleven are part of the circuit simulation, so `spice_run` and the live circuit know them too. The others live beside the emulated
Arduino. They answer only if the circuit gives them power and connects them well; the result says why if they don't. Their sensors have
no noise, and real contacts bounce while these don't. Tell the user which numbers are ideal. The pin order of cheap modules differs
between makers, so remind the user to compare the names.

## Distance

```arduino
const int TRIG = 9, ECHO = 10;

void setup() {
  pinMode(TRIG, OUTPUT);
  pinMode(ECHO, INPUT);
  Serial.begin(9600);
}

float distance() {                                  // in cm, or -1 without an echo
  digitalWrite(TRIG, HIGH);
  delayMicroseconds(10);
  digitalWrite(TRIG, LOW);
  unsigned long us = pulseIn(ECHO, HIGH, 30000);    // gives up after 30 ms
  return us == 0 ? -1 : us / 58.0;                  // sound needs 58 us for 1 cm and back
}

void loop() {
  Serial.println(distance());
  delay(100);                                       // at least 60 ms, or the old echo disturbs
}
```

## Temperature and humidity with a DHT

```arduino
const int DATA = 2;
const bool IS_DHT22 = true;                // false for a DHT11
byte raw[5];

bool readDht() {
  digitalWrite(DATA, LOW);                 // the start signal
  pinMode(DATA, OUTPUT);
  delay(IS_DHT22 ? 2 : 20);
  pinMode(DATA, INPUT_PULLUP);
  if (pulseIn(DATA, HIGH, 1000) == 0) return false;   // its answer, 80 us
  for (int i = 0; i < 40; i++) {
    unsigned long us = pulseIn(DATA, HIGH, 1000);     // 27 us is a 0 and 70 us a 1
    if (us == 0) return false;
    raw[i / 8] = raw[i / 8] << 1 | (us > 45);
  }
  return raw[4] == byte(raw[0] + raw[1] + raw[2] + raw[3]);
}

void setup() { Serial.begin(9600); }

void loop() {
  if (readDht()) {
    float humidity = IS_DHT22 ? (raw[0] << 8 | raw[1]) / 10.0 : raw[0];
    float celsius = IS_DHT22 ? ((raw[2] & 127) << 8 | raw[3]) / 10.0 : raw[2];
    if (IS_DHT22 && raw[2] & 128) celsius = -celsius;
    Serial.print(celsius); Serial.print(" C, "); Serial.print(humidity); Serial.println(" %");
  } else Serial.println("no answer");
  delay(2000);                             // a DHT11 needs 1 s, a DHT22 2 s
}
```

## Exact temperature with a DS18B20

```arduino
const int DQ = 2;                          // with 4.7 kohm to 5 V

void low(int us) { digitalWrite(DQ, LOW); pinMode(DQ, OUTPUT); delayMicroseconds(us); }
void release(int us) { pinMode(DQ, INPUT); delayMicroseconds(us); }

bool reset() {                             // true if a sensor is there
  low(480); release(70);
  bool there = digitalRead(DQ) == LOW;
  delayMicroseconds(410);
  return there;
}
void send(byte value) {
  for (int i = 0; i < 8; i++, value >>= 1) {
    noInterrupts();
    if (value & 1) { low(6); release(64); } else { low(60); release(10); }
    interrupts();
  }
}
byte receive() {
  byte value = 0;
  for (int i = 0; i < 8; i++) {
    noInterrupts();
    low(3); release(8);
    if (digitalRead(DQ)) value |= 1 << i;
    interrupts();
    delayMicroseconds(55);
  }
  return value;
}

void setup() { Serial.begin(9600); }

void loop() {
  if (!reset()) { Serial.println("no sensor"); delay(500); return; }
  send(0xCC); send(0x44);                  // all of them: measure
  delay(750);
  reset(); send(0xCC); send(0xBE);         // read. With several sensors, use 0x55 and the number of one instead of 0xCC
  int raw = receive();
  raw |= receive() << 8;
  Serial.println(raw / 16.0, 4);
}
```

## Remote control

```arduino
const int IR = 2;                          // OUT of the receiver, low while there is light

unsigned long during(bool level, unsigned long most) {   // how many us it stays like this
  unsigned long start = micros();
  while (digitalRead(IR) == level && micros() - start < most) {}
  return micros() - start;
}

void setup() { pinMode(IR, INPUT); Serial.begin(9600); }

void loop() {
  if (digitalRead(IR) == HIGH || during(LOW, 12000) < 8000) return;   // wait for the long flash at the start, 9 ms
  if (during(HIGH, 6000) < 3500) { Serial.println("still held"); return; }
  unsigned long code = 0;
  for (int i = 0; i < 32; i++) {
    during(LOW, 1500);
    code = code << 1 | (during(HIGH, 3000) > 1000);                   // 0.56 ms is a 0, 1.7 ms a 1
  }
  if (byte(code >> 8) == byte(~code)) Serial.println(code, HEX);      // FF30CF for the key 1
}
```

## Rotary encoder

```arduino
const int CLK = 2, DT = 3, SW = 4;
int count = 0;
bool before = HIGH;

void setup() {
  pinMode(CLK, INPUT); pinMode(DT, INPUT); pinMode(SW, INPUT_PULLUP);
  Serial.begin(9600);
}

void loop() {
  bool now = digitalRead(CLK);
  if (before == HIGH && now == LOW) {      // one click
    count += digitalRead(DT) == HIGH ? 1 : -1;
    Serial.println(count);
  }
  before = now;
  if (digitalRead(SW) == LOW && count != 0) { count = 0; Serial.println("reset"); }
  delay(1);                                // a real contact bounces, so this also helps there
}
```

## Keypad

```arduino
const byte ROWS[] = {2, 3, 4, 5}, COLUMNS[] = {6, 7, 8, 9};
const char KEYS[] = "123A456B789C*0#D";

char pressed() {                           // 0 if nobody presses
  char found = 0;
  for (int r = 0; r < 4; r++) {
    pinMode(ROWS[r], OUTPUT);              // this row is LOW, the others are open
    digitalWrite(ROWS[r], LOW);
    delayMicroseconds(5);
    for (int c = 0; c < 4; c++) if (digitalRead(COLUMNS[c]) == LOW) found = KEYS[4 * r + c];
    pinMode(ROWS[r], INPUT);
  }
  return found;
}

void setup() {
  for (byte pin : COLUMNS) pinMode(pin, INPUT_PULLUP);
  Serial.begin(9600);
}

void loop() {
  static char before = 0;
  char now = pressed();
  if (now && now != before) Serial.println(now);
  before = now;
  delay(20);
}
```

## Colour LEDs (WS2812)

A 0 is high for 0.4 us and a 1 for 0.8 us. Only direct access to the port is fast enough. This code is for 16 MHz and the pins D0 to
D7: change only the bit in `MASK`.

```arduino
const byte MASK = 1 << 6;                  // D6. All pins D0 to D7 are in PORTD
const int COUNT = 8;
byte leds[3 * COUNT];                      // green, red, blue of each LED

void set(int i, byte r, byte g, byte b) { leds[3 * i] = g; leds[3 * i + 1] = r; leds[3 * i + 2] = b; }

void show() {
  byte high = PORTD | MASK, low = PORTD & ~MASK;
  noInterrupts();                          // nothing may come between
  for (int i = 0; i < 3 * COUNT; i++) {
    byte value = leds[i], bits = 8;
    asm volatile(
      "1: st %a[port], %[high] \n"         // high, 2 clocks
      "   nop \n nop \n nop \n nop \n"
      "   sbrs %[value], 7 \n"             // a 0 goes low here, after 0.44 us
      "   st %a[port], %[low] \n"
      "   lsl %[value] \n"
      "   nop \n nop \n nop \n nop \n"
      "   st %a[port], %[low] \n"          // a 1 goes low here, after 0.81 us
      "   nop \n nop \n"
      "   dec %[bits] \n"
      "   brne 1b \n"
      : [value] "+r"(value), [bits] "+r"(bits)
      : [port] "e"(&PORTD), [high] "r"(high), [low] "r"(low));
  }
  interrupts();
  delayMicroseconds(300);                  // now they show it
}

void setup() { pinMode(6, OUTPUT); }

void loop() {
  static int at = 0;
  for (int i = 0; i < COUNT; i++) set(i, 0, 0, i == at ? 40 : 0);
  set((at + 1) % COUNT, 60, 0, 0);
  show();
  at = (at + 1) % COUNT;
  delay(100);
}
```

## Seven segments

```arduino
const byte SEGMENTS[] = {2, 3, 4, 5, 6, 7, 8};       // A to G
const byte DIGITS[] = {0x3F, 0x06, 0x5B, 0x4F, 0x66, 0x6D, 0x7D, 0x07, 0x7F, 0x6F};   // 0 to 9, A is the lowest bit

void show(int digit) {
  for (int i = 0; i < 7; i++) digitalWrite(SEGMENTS[i], DIGITS[digit] >> i & 1);
}

void setup() { for (byte pin : SEGMENTS) pinMode(pin, OUTPUT); }

void loop() {
  for (int i = 9; i >= 0; i--) { show(i); delay(100); }
}
```

The same patterns are used by the display with four digits. It takes bytes with the lowest bit first:

```arduino
const int CLK = 2, DIO = 3;
const byte DIGITS[] = {0x3F, 0x06, 0x5B, 0x4F, 0x66, 0x6D, 0x7D, 0x07, 0x7F, 0x6F};

void set(int pin, bool high) { digitalWrite(pin, LOW); pinMode(pin, high ? INPUT_PULLUP : OUTPUT); delayMicroseconds(5); }
void start() { set(CLK, 1); set(DIO, 1); set(DIO, 0); set(CLK, 0); }
void stop() { set(DIO, 0); set(CLK, 1); set(DIO, 1); }
void send(byte value) {
  for (int i = 0; i < 8; i++, value >>= 1) { set(DIO, value & 1); set(CLK, 1); set(CLK, 0); }
  set(DIO, 1); set(CLK, 1); set(CLK, 0);             // it confirms the byte
}

void show(int number, bool colon) {
  start(); send(0x40); stop();
  start(); send(0xC0);
  for (int place = 1000; place > 0; place /= 10) send(DIGITS[number / place % 10] | (colon && place == 100 ? 0x80 : 0));
  stop();
  start(); send(0x8F); stop();                       // on, full brightness; 0x88 is the lowest
}

void setup() {}
void loop() { show(millis() / 100, millis() / 500 % 2); delay(50); }
```

## Buzzer

```arduino
const int BUZZER = 8;

void setup() {
  int notes[] = {262, 330, 392, 523};                // C, E, G, C
  for (int note : notes) { tone(BUZZER, note, 150); delay(200); }
}
void loop() {}
```

## Letters on the LCD

```arduino
#include <Wire.h>
const byte LCD = 0x27;                               // some have 0x3F

void half(byte bits, bool letter) {                  // the upper four bits of a byte
  byte value = (bits & 0xF0) | 8 | letter;           // 8 is the light
  Wire.beginTransmission(LCD);
  Wire.write(value | 4);                             // it reads them when this bit goes back to 0
  Wire.write(value);
  Wire.endTransmission();
}
void send(byte value, bool letter) { half(value, letter); half(value << 4, letter); }
void command(byte value) { send(value, false); delay(value < 4 ? 2 : 0); }
void print(int column, int line, const char* text) {
  command(0x80 | (line ? 0x40 : 0) | column);
  while (*text) send(*text++, true);
}

void setup() {
  Wire.begin();
  delay(50);
  for (int i = 0; i < 3; i++) { half(0x30, false); delay(5); }
  half(0x20, false);                                 // four wires
  command(0x28); command(0x0C); command(0x06); command(0x01);   // two lines, on, to the right, clear
  print(0, 0, "Hello!");
}

void loop() {
  char text[17];
  snprintf(text, sizeof text, "%3d seconds \xDF", int(millis() / 1000));   // 0xDF is the degree sign
  print(2, 1, text);
  delay(200);
}
```

## Acceleration and rotation

```arduino
#include <Wire.h>
const byte MPU = 0x68;

int word16() { int high = Wire.read(); return high << 8 | Wire.read(); }

void setup() {
  Serial.begin(115200);
  Wire.begin();
  Wire.beginTransmission(MPU); Wire.write(0x6B); Wire.write(0); Wire.endTransmission();   // wake up
}

void loop() {
  Wire.beginTransmission(MPU); Wire.write(0x3B); Wire.endTransmission(false);
  Wire.requestFrom(MPU, (byte)14);
  float x = word16() / 16384.0, y = word16() / 16384.0, z = word16() / 16384.0;           // in g
  float celsius = word16() / 340.0 + 36.53;
  float turn = word16() / 131.0;                     // about x, in degrees per second
  Serial.print(atan2(y, z) * 57.3); Serial.print(" deg, "); Serial.print(x);
  Serial.print(" g, "); Serial.print(turn); Serial.print(" deg/s, "); Serial.println(celsius);
  delay(100);
}
```

## Servos without a library

A servo wants a pulse of 1 to 2 ms every 20 ms. Timer 1 can make them by itself, on D9 and D10, while the code does something else:

```arduino
void angle(int degrees) { OCR1A = map(degrees, 0, 180, 2000, 4000); }        // in half microseconds

void setup() {
  pinMode(9, OUTPUT);                                // the signal wire, on D9. OCR1B and COM1B1 are for D10
  TCCR1A = _BV(COM1A1) | _BV(WGM11);
  TCCR1B = _BV(WGM13) | _BV(WGM12) | _BV(CS11);
  ICR1 = 39999;                                      // 20 ms
}

void loop() {
  angle(45); delay(500);
  angle(135); delay(500);
}
```

`analogWrite` on D9 and D10 doesn't work next to this. With the library Servo, `servo.attach(9)` and `servo.write(45)` do the same on any pin.

## Servos with the PCA9685

```arduino
#include <Wire.h>
const byte DRIVER = 0x40;

void set(byte reg, byte value) { Wire.beginTransmission(DRIVER); Wire.write(reg); Wire.write(value); Wire.endTransmission(); }

void angle(byte servo, int degrees) {
  unsigned long us = map(degrees, 0, 180, 1000, 2000);
  int ticks = us * 4096 / 20000;                     // 4096 for the 20 ms between two pulses
  set(6 + 4 * servo, 0); set(7 + 4 * servo, 0); set(8 + 4 * servo, ticks & 255); set(9 + 4 * servo, ticks >> 8);
}

void setup() {
  Wire.begin();
  set(0, 0x10);                                      // sleep, because only then it takes a frequency
  set(0xFE, 121);                                    // 25 MHz / 4096 / 50 Hz - 1
  set(0, 0x20);                                      // wake up
  angle(0, 90);
  angle(3, 0);
}
void loop() {}
```

## More outputs with the 74HC595

Each LED needs its own resistor. All outputs together may give 70 mA, so use 470 ohm for eight LEDs.

```arduino
const int DATA = 11, CLOCK = 13, LATCH = 10;         // SER, SRCLK, RCLK

void show(byte lights) {                             // the lowest bit is QA
  digitalWrite(LATCH, LOW);
  shiftOut(DATA, CLOCK, MSBFIRST, lights);
  digitalWrite(LATCH, HIGH);                         // now all eight change at once
}

void setup() { pinMode(DATA, OUTPUT); pinMode(CLOCK, OUTPUT); pinMode(LATCH, OUTPUT); show(0); }

void loop() {
  for (int i = 0; i < 8; i++) { show(1 << i); delay(100); }
}
```

SPI is faster. It needs SER at D11 and SRCLK at D13. For 16 outputs, lead QH' of the first chip to SER of the second one, and connect SRCLK
and RCLK of both. The byte sent first ends up in the last chip:

```arduino
#include <SPI.h>
const int LATCH = 10;

void show(unsigned int lights) {
  digitalWrite(LATCH, LOW);
  SPI.transfer(highByte(lights));                    // for the second chip
  SPI.transfer(lowByte(lights));
  digitalWrite(LATCH, HIGH);
}

void setup() { pinMode(LATCH, OUTPUT); SPI.begin(); show(0); }

void loop() {
  for (int i = 0; i < 16; i++) { show(1U << i); delay(50); }
}
```

## Memory

```arduino
#include <Wire.h>
const byte MEMORY = 0x50;

void at(int address) { Wire.beginTransmission(MEMORY); Wire.write(address >> 8); Wire.write(address & 255); }

void setup() {
  Serial.begin(9600);
  Wire.begin();
  at(100); Wire.write("kept"); Wire.endTransmission();
  do Wire.beginTransmission(MEMORY); while (Wire.endTransmission() != 0);    // busy for up to 10 ms
  at(100); Wire.endTransmission(false);
  Wire.requestFrom(MEMORY, (byte)4);
  while (Wire.available()) Serial.write(Wire.read());
}
void loop() {}
```

## Two motors

For the L298N. Take the jumpers off ENA and ENB, join the grounds of the motors' battery and the Arduino, and don't take the motors'
current from the Arduino. Speeds go from -255 to 255. If a motor turns the wrong way, swap its two wires.

```arduino
const int ENA = 5, IN1 = 7, IN2 = 8;                // left motor; ENA and ENB need pins with a ~
const int ENB = 6, IN3 = 9, IN4 = 10;               // right motor

void motor(int enable, int a, int b, int speed) {
  digitalWrite(a, speed > 0);
  digitalWrite(b, speed < 0);
  analogWrite(enable, abs(speed));
}

void drive(int left, int right) { motor(ENA, IN1, IN2, left); motor(ENB, IN3, IN4, right); }

void setup() {
  for (int pin = 5; pin <= 10; pin++) pinMode(pin, OUTPUT);
  drive(255, 255); delay(300);                      // forwards
  drive(-200, 200); delay(300);                     // turns on the spot
  drive(0, 0);
}

void loop() {}
```

The L9110S has no enable pins: one input gets the speed and the other one LOW. All four pins need a ~.

```arduino
const int A_IA = 5, A_IB = 6, B_IA = 9, B_IB = 10;

void motor(int a, int b, int speed) {
  analogWrite(a, speed > 0 ? speed : 0);
  analogWrite(b, speed < 0 ? -speed : 0);
}

void drive(int left, int right) { motor(A_IA, A_IB, left); motor(B_IA, B_IB, right); }

void setup() { drive(255, 255); delay(300); drive(-200, 200); delay(300); drive(0, 0); }

void loop() {}
```

## Soil moisture

Measure AIR and WATER with the user's own sensor first, in dry air and in a glass of water.

```arduino
const int SOIL = A0;
const int AIR = 614, WATER = 307;

int moisture() {                                    // in percent
  long sum = 0;
  for (int i = 0; i < 10; i++) sum += analogRead(SOIL);
  return constrain(map(sum / 10, AIR, WATER, 0, 100), 0, 100);
}

void setup() { Serial.begin(9600); }

void loop() { Serial.println(moisture()); delay(200); }
```

## Line sensor

It keeps the line under the edge of one sensor: over black it turns away, over white it turns back. Read your own floor and tape
first, and set EDGE to the middle of the two numbers.

```arduino
const int LINE = A0, LEFT = 5, RIGHT = 6;           // LEFT and RIGHT are the speeds of the two motors
const int EDGE = 490, SPEED = 180;                  // about 50 over white and 930 over black

void setup() { pinMode(LEFT, OUTPUT); pinMode(RIGHT, OUTPUT); Serial.begin(9600); }

void loop() {
  int floorValue = analogRead(LINE);
  bool black = floorValue > EDGE;
  analogWrite(LEFT, black ? SPEED : 0);
  analogWrite(RIGHT, black ? 0 : SPEED);
  Serial.print(floorValue); Serial.println(black ? " black" : " white");
  delay(20);
}
```

## Analog sensors

```arduino
const int LIGHT = A0, WARM = A1, TMP = A2;           // light sensor and thermistor from the pin to ground, 10 kohm to 5 V

float ohms(int pin) { float share = analogRead(pin) / 1023.0; return 10000 * share / (1 - share); }

void setup() { Serial.begin(9600); }

void loop() {
  float kelvin = 1 / (1 / 298.15 + log(ohms(WARM) / 10000) / 3950);
  float celsius = (analogRead(TMP) * 5.0 / 1024 - 0.5) * 100;
  Serial.print(ohms(LIGHT)); Serial.print(" ohm, "); Serial.print(kelvin - 273.15); Serial.print(" C, ");
  Serial.print(celsius); Serial.println(" C");
  delay(200);
}
```
