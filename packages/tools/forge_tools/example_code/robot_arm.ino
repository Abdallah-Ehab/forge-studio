// A small robot arm. Four knobs move it, one button remembers where it is, and another button
// plays all remembered positions, one after the other.
#include <Wire.h>                 // I2C, to talk to the servo driver: SDA is A4 and SCL is A5

const int KNOBS[] = {A0, A1, A2, A3};   // turn, shoulder, elbow, gripper
const int REMEMBER = 2, PLAY = 3;       // buttons, to ground when pressed
const byte DRIVER = 0x40;               // address of the PCA9685

// For each joint, in degrees. At 0 the servo is in its middle.
//                        turn  shoulder  elbow  gripper
const float LOWEST[]  = {  -80,     -30,    -80,      0 };
const float HIGHEST[] = {   80,      65,     45,     45 };
const int   WAY[]     = {    1,      -1,     -1,      1 };  // -1: the servo sits the other way round
const float FOLD = 75;   // most of shoulder and elbow together, or the gripper hits the table

const float FASTEST = 1.5;              // degrees in each round of 20 ms
const int MOST = 20;                    // so many positions fit
float saved[MOST][4];
int count = 0;

// With power, the servos jump to the first position at full speed. Keep your fingers away.
float now[] = {0, 0, 0, 20};            // where the arm is told to be
float goal[] = {0, 0, 0, 20};           // where it should go
float speed = 0;
int playing = -1;                       // number of the position it goes to, or -1
bool knobsSteer = true;                 // false after playing, until somebody turns a knob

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

// One small step towards the goal. All joints arrive at the same time. Returns true when they are there.
bool step() {
  float longest = 0;
  for (int j = 0; j < 4; j++) longest = max(longest, abs(goal[j] - now[j]));
  if (longest < 0.3) { speed = 0; return true; }
  speed = min(speed + 0.1, min(FASTEST, 0.2 + longest / 10));  // start and stop softly
  float part = min(1.0, speed / longest);
  for (int j = 0; j < 4; j++) now[j] += (goal[j] - now[j]) * part;
  return false;
}

void readKnobs() {
  static int before[4];
  for (int j = 0; j < 4; j++) {
    int value = analogRead(KNOBS[j]);
    if (abs(value - before[j]) > 8) { before[j] = value; knobsSteer = true; }  // somebody turns it
    if (knobsSteer) goal[j] = LOWEST[j] + (HIGHEST[j] - LOWEST[j]) * before[j] / 1023;
  }
  goal[2] = min(goal[2], FOLD - goal[1]);
}

void setup() {
  Serial.begin(115200);
  pinMode(REMEMBER, INPUT_PULLUP);
  pinMode(PLAY, INPUT_PULLUP);
  Wire.begin();
  tell(0, 0x10);       // the driver sleeps, because only then it takes a frequency
  tell(0xFE, 121);     // 25 MHz / 4096 / 50 Hz - 1
  tell(0, 0x20);       // wake up, and take several numbers in a row
  Serial.println("ready");
}

void loop() {
  static bool rememberWas, playWas;
  bool remember = digitalRead(REMEMBER) == LOW, play = digitalRead(PLAY) == LOW;

  if (remember && !rememberWas && playing < 0 && count < MOST) {
    for (int j = 0; j < 4; j++) saved[count][j] = now[j];
    count++;
    Serial.print("position "); Serial.print(count); Serial.println(" remembered");
  }
  if (play && !playWas && count > 0) {
    playing = playing < 0 ? 0 : -1;     // the same button stops it
    knobsSteer = false;
    for (int j = 0; j < 4; j++) goal[j] = now[j];
    Serial.println(playing < 0 ? "stopped" : "playing");
  }
  rememberWas = remember;
  playWas = play;

  if (playing < 0) {
    readKnobs();
    step();
  } else {
    for (int j = 0; j < 4; j++) goal[j] = saved[playing][j];
    if (step() && ++playing == count) { playing = -1; Serial.println("done"); }
  }
  for (int j = 0; j < 4; j++) turnServo(j, WAY[j] * now[j]);
  delay(15);                            // with the rest, about 20 ms for one round
}
