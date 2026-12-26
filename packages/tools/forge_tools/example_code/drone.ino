// A flight controller for a drone with four propellers. 250 times a second it asks the motion sensor how the
// drone leans and turns, and gives each motor a little more or less, so that it stays level.
//
// Remote control: switch A on starts the motors. The left stick from the bottom up sets the height, 0 to 150 cm,
// and to the sides it turns. The right stick leans the drone, so that it flies that way.

#include <Wire.h>

// Pins. The four speed controllers are on D4 to D7, all in one port, so that their pulses begin together.
const byte RADIO = 2, ECHO = 3, TRIGGER = 8;
enum { FRONT_LEFT = 4, FRONT_RIGHT = 5, BACK_RIGHT = 6, BACK_LEFT = 7 };

// How it flies. Change one number at a time, and look at what it does.
const float LEVEL = 4.0;          // how fast it goes back to level: degrees a second for each degree
const float TURN_P = 1.3;         // how strongly it works against turning over, in us for each degree a second
const float TURN_I = 1.0;         // and against what stays, such as a battery that isn't in the middle
const float TURN_D = 0.045;       // and against what is just beginning
const float YAW_P = 4.0, YAW_I = 3.0;
const float HEIGHT_P = 220, HEIGHT_I = 90, HEIGHT_D = 190;    // us for each m, and each m a second
const float MOST_LEAN = 12;       // degrees with the stick at its end
const float MOST_TURN = 90;       // degrees a second
const float TOP = 1.5;            // m with the left stick at the top
const float CLIMB = 0.5;          // m a second
const int HOVER = 1470;           // about the pulse that carries it, in us; it finds the rest by itself
const float GRAVITY = 0.0005;     // how much each round believes the acceleration, which is wrong while it speeds up
const int IDLE = 1080;            // the motors just turn

const unsigned long EVERY = 4000; // us between two rounds
const float DT = EVERY / 1e6;

// ---- Remote control: one wire tells eight channels. The time between two rising edges is a channel. ----
volatile int channel[8] = {1500, 1500, 1000, 1500, 1000, 1000, 1500, 1500};
volatile unsigned long heard = 0;
void radio() {
  static unsigned long before = 0;
  static byte n = 8;
  unsigned long now = micros(), width = now - before;
  before = now;
  if (width > 3000) n = 0;                             // the long pause before the first one
  else if (n < 8) { channel[n++] = width; if (n == 5) heard = now; }
}
int stick(byte n) { noInterrupts(); int v = channel[n]; interrupts(); return v; }
float lean(byte n) { int v = stick(n) - 1500; return abs(v) < 15 ? 0 : constrain(v / 500.0, -1, 1); }

// ---- Height: the distance sensor looks down. ----
volatile unsigned long echoBegan = 0, echoTook = 0;
void echo() { if (PIND & 8) echoBegan = micros(); else echoTook = micros() - echoBegan; }

// ---- Motion sensor ----
float acc[3], gyro[3], zero[3];
void tell(byte where, byte what) { Wire.beginTransmission(0x68); Wire.write(where); Wire.write(what); Wire.endTransmission(); }
void feel() {
  Wire.beginTransmission(0x68); Wire.write(0x3B); Wire.endTransmission(false);
  Wire.requestFrom(0x68, 14);
  int raw[7];
  for (int& v : raw) { v = Wire.read() << 8; v |= Wire.read(); }
  for (byte n = 0; n < 3; n++) { acc[n] = raw[n] / 4096.0; gyro[n] = raw[n + 4] / 65.5 - zero[n]; }
}

int pulse[4] = {1000, 1000, 1000, 1000};               // for D4 to D7, in us
float roll = 0, pitch = 0;                             // degrees: to the right, and nose down
float sum[3] = {0, 0, 0}, last[2] = {0, 0};
float height = 0, climbs = 0, wanted = 0, sumHeight = 0, ground = 0;
bool flying = false, ready = false;
unsigned long next;

void stopMotors() {
  flying = false;
  for (int& p : pulse) p = 1000;
  sum[0] = sum[1] = sum[2] = sumHeight = wanted = 0;
}

void setup() {
  Serial.begin(115200);
  DDRD |= 0xF0;                                        // D4 to D7 are outputs
  pinMode(TRIGGER, OUTPUT);
  pinMode(RADIO, INPUT);
  pinMode(ECHO, INPUT);
  attachInterrupt(digitalPinToInterrupt(RADIO), radio, RISING);
  attachInterrupt(digitalPinToInterrupt(ECHO), echo, CHANGE);
  Wire.begin();
  Wire.setClock(400000);
  tell(0x6B, 0); tell(0x1A, 3); tell(0x1B, 0x08); tell(0x1C, 0x10);   // awake, filter, 500 deg/s, 8 g
  float all[3] = {0, 0, 0};
  // It must stand still for a moment. Meanwhile, the speed controllers wake up: they want to hear "stop" for a second.
  const int ROUNDS = 400;
  for (int k = 0; k < ROUNDS; k++) {
    feel();
    for (byte n = 0; n < 3; n++) all[n] += gyro[n] / ROUNDS;
    PORTD |= 0xF0; delayMicroseconds(1000); PORTD &= 0x0F;
    delay(2);
  }
  for (byte n = 0; n < 3; n++) zero[n] = all[n];
  Serial.println(F("ready"));
  delay(30);                                           // by now it has heard the remote control
  if (stick(4) > 1500) Serial.println(F("turn switch A off first"));   // or it would start in somebody's hands
  next = micros();
}

void loop() {
  while ((long)(micros() - next) < 0) {}
  next += EVERY;
  // All four pulses begin now. The shortest lasts 1 ms, which is enough time to ask the motion sensor.
  unsigned long began = micros();
  PORTD |= 0xF0;
  feel();
  for (byte left = 0xF0; left;) {
    unsigned int since = micros() - began;
    for (byte n = 0; n < 4; n++) if (left & (0x10 << n) && since >= (unsigned)pulse[n]) { PORTD &= ~(0x10 << n); left &= ~(0x10 << n); }
  }

  // Where is up? Turning, added up, is quick but slowly goes wrong. Gravity is right in the long run.
  roll += gyro[0] * DT;
  pitch += gyro[1] * DT;
  if (acc[2] > 0.5) {
    roll += GRAVITY * (atan2(acc[1], acc[2]) * 57.3 - roll);
    pitch += GRAVITY * (atan2(-acc[0], acc[2]) * 57.3 - pitch);
  }

  // Height: the acceleration tells the quick part, and the distance sensor the rest.
  climbs += (acc[2] * cos(roll / 57.3) * cos(pitch / 57.3) - 1) * 9.81 * DT;
  height += climbs * DT;
  static byte round60 = 0;
  if (++round60 >= 15) {                               // every 60 ms
    round60 = 0;
    noInterrupts(); unsigned long took = echoTook; echoTook = 0; interrupts();
    if (took > 100 && took < 23000) {
      float far = took / 5800.0 * cos(roll / 57.3) * cos(pitch / 57.3);
      if (!flying) ground = far;                       // it measures this much while it stands
      float off = far - ground - height;
      height += 0.4 * off;
      climbs += 1.2 * off;
    }
    digitalWrite(TRIGGER, HIGH); delayMicroseconds(10); digitalWrite(TRIGGER, LOW);
  }

  // Start and stop.
  bool on = stick(4) > 1500 && micros() - heard < 500000;
  float lever = constrain((stick(2) - 1000) / 1000.0, 0, 1);
  if (!on) { if (flying) Serial.println(F("off")); stopMotors(); ready = lever < 0.05; climbs = height = 0; return; }
  if (!flying) {
    if (!ready) return;                                // the left stick must be at the bottom first
    flying = true; ready = false; roll = pitch = height = climbs = 0;
    Serial.println(F("motors on"));
  }
  if (abs(roll) > 60 || abs(pitch) > 60) { Serial.println(F("fell over")); stopMotors(); return; }

  // The height that the stick asks for, not faster than CLIMB.
  float goal = lever * TOP;
  float climb = constrain((goal - wanted) / DT, -CLIMB, CLIMB);
  wanted += climb * DT;
  if (goal < 0.03 && wanted < 0.03 && height < 0.05) {  // it stands
    for (int& p : pulse) p = IDLE;
    sum[0] = sum[1] = sum[2] = sumHeight = 0;
    return;
  }
  float low = wanted - height;
  sumHeight = constrain(sumHeight + HEIGHT_I * low * DT, -200, 300);
  float lift = HOVER + HEIGHT_P * low + HEIGHT_D * (climb - climbs) + sumHeight;
  lift = constrain(lift, 1150, 1750);

  // How fast it should turn over, and how strongly the motors have to work for that.
  float goals[2] = {LEVEL * (lean(0) * MOST_LEAN - roll), LEVEL * (lean(1) * MOST_LEAN - pitch)};
  float push[3];
  for (byte n = 0; n < 2; n++) {
    float off = goals[n] - gyro[n];
    sum[n] = constrain(sum[n] + TURN_I * off * DT, -100, 100);
    push[n] = TURN_P * off + sum[n] - TURN_D * (gyro[n] - last[n]) / DT;
    last[n] = gyro[n];
  }
  float off = -lean(3) * MOST_TURN - gyro[2];
  sum[2] = constrain(sum[2] + YAW_I * off * DT, -100, 100);
  push[2] = constrain(YAW_P * off + sum[2], -150, 150);

  // Each motor lifts its own corner, and its propeller turns the drone the other way round.
  pulse[0] = lift + push[0] - push[1] + push[2];       // front left
  pulse[1] = lift - push[0] - push[1] - push[2];       // front right
  pulse[2] = lift - push[0] + push[1] + push[2];       // back right
  pulse[3] = lift + push[0] + push[1] - push[2];       // back left
  for (int& p : pulse) p = constrain(p, IDLE, 1900);

  static byte tells = 0;
  if (++tells >= 250) { tells = 0; Serial.print(height * 100, 0); Serial.println(F(" cm")); }
}
