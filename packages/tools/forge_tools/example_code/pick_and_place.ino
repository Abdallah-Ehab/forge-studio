// A small robot arm that carries a block to the side when you press the button, and back the next time.
#include <Wire.h>                 // I2C, to talk to the servo driver: SDA is A4 and SCL is A5

const int BUTTON = 2;             // to ground when pressed
const byte DRIVER = 0x40;         // address of the PCA9685

// Places of the arm in degrees. At 0 every servo is in its middle.
const float HERE = 0, THERE = 50;       // where it turns to
const float BESIDE = -35;               // so far to the side it goes down, or it knocks the block over
const float DOWN = 58, UP = 28;         // of the shoulder
const float BACK = 21, OUT = 16;        // of the elbow: a little pulled back, and reached out to the block
const float OPEN = 46, CLOSED = 4;      // the block stops the finger at about 11: the rest is how hard it presses

const float FASTEST = 2;                // degrees in each round of 20 ms
const float SOFT = 0.4;                 // the same for the closing gripper: slammed shut, it would throw the block away

// With power, the servos jump to the first position at full speed. Keep your fingers away.
float now[] = {HERE, UP, BACK, OPEN};  // turn, shoulder, elbow, gripper
const int WAY[] = {1, -1, -1, 1};       // -1: the servo sits the other way round

void tell(byte reg, byte value) {
  Wire.beginTransmission(DRIVER);
  Wire.write(reg);
  Wire.write(value);
  Wire.endTransmission();
}

// The length of the pulse says the angle: 1472 us is the middle, and 10.31 us more are 1 degree.
void turnServo(byte servo, float degrees) {
  int ticks = (1472 + degrees * 10.31) * 4096 / 20000;  // the driver counts to 4096 in 20 ms
  Wire.beginTransmission(DRIVER);
  Wire.write(6 + 4 * servo);
  Wire.write(0); Wire.write(0);                         // the pulse begins at 0
  Wire.write(ticks & 255); Wire.write(ticks >> 8);      // and ends here
  Wire.endTransmission();
}

void show() {
  for (int j = 0; j < 4; j++) turnServo(j, WAY[j] * now[j]);
  delay(18);
}

// Moves one joint to a place, starting and stopping softly, and waits a moment.
void go(int joint, float goal, float fastest = FASTEST) {
  float speed = 0;
  while (abs(goal - now[joint]) > 0.05) {
    float left = abs(goal - now[joint]);
    speed = min(min(speed + 0.1, fastest), max(left / 8, 0.05));
    now[joint] += goal > now[joint] ? min(speed, left) : -min(speed, left);
    show();
  }
  for (int n = 0; n < 8; n++) show();
}

void carry(float from, float to) {
  go(0, from + BESIDE);
  go(1, DOWN);
  go(0, from);         // now the open fingers are around the block
  go(2, OUT);
  go(3, CLOSED, SOFT);
  Serial.println("got it");
  go(1, UP);
  go(0, to);
  go(1, DOWN);
  go(3, OPEN);
  go(2, BACK);
  go(0, to + BESIDE);
  go(1, UP);
  Serial.println("put down");
}

void setup() {
  Serial.begin(115200);
  pinMode(BUTTON, INPUT_PULLUP);
  Wire.begin();
  tell(0, 0x10);       // the driver sleeps, because only then it takes a frequency
  tell(0xFE, 121);     // 25 MHz / 4096 / 50 Hz - 1
  tell(0, 0x20);       // wake up, and take several numbers in a row
  Serial.println("ready, press the button");
}

void loop() {
  static bool away = false;
  show();
  if (digitalRead(BUTTON) == LOW) {
    if (away) carry(THERE, HERE); else carry(HERE, THERE);
    away = !away;
  }
}
