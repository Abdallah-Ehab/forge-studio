// A camera head on two servos. It looks where the joystick points.
// Press the stick to centre it. It stays there until the stick moves again.
const int PAN_PIN = 9;        // the servo that turns left and right
const int TILT_PIN = 10;      // the servo that looks up and down
const int STICK_BUTTON = 2;   // to ground when pressed

const int PAN_REACH = 55;     // degrees to each side
const int TILT_REACH = 40;    // degrees up and down
const float QUICKNESS = 0.2;  // 1 jumps at once, 0.05 is slow and soft

const int MIDDLE = 1472;      // length of the pulse for the middle, in us
const float PER_DEGREE = 10.31;

float pan = 0, tilt = 0;      // where the head looks now, in degrees
bool centred = false;
int stickX, stickY;           // where the stick was when it was pressed

// A servo wants a short pulse about 50 times a second. Its length says the angle.
void turn(int pin, float degrees) {
  // "volatile" makes the chip work this out before the pulse begins. Otherwise the pulse gets too long.
  volatile int length = MIDDLE + degrees * PER_DEGREE;
  digitalWrite(pin, HIGH);
  delayMicroseconds(length);
  digitalWrite(pin, LOW);
}

// Makes degrees of what analogRead gives. A stick is never exactly in the middle, so a little is left out.
float wish(int value, int reach) {
  int away = value - 512;
  if (abs(away) < 15) return 0;
  return away * (float)reach / 512;
}

void setup() {
  pinMode(PAN_PIN, OUTPUT);
  pinMode(TILT_PIN, OUTPUT);
  pinMode(STICK_BUTTON, INPUT_PULLUP);
  Serial.begin(115200);
  Serial.println("ready");
}

void loop() {
  int x = analogRead(A0), y = analogRead(A1);

  if (digitalRead(STICK_BUTTON) == LOW) {
    if (!centred) Serial.println("centre");
    centred = true;
    stickX = x;
    stickY = y;
  } else if (centred && (abs(x - stickX) > 15 || abs(y - stickY) > 15)) {
    centred = false;
    Serial.println("follow the stick");
  }

  // Stick to the right: the head turns right. If yours turns the other way, change the sign.
  float panGoal = centred ? 0 : -wish(x, PAN_REACH);
  float tiltGoal = centred ? 0 : wish(y, TILT_REACH);
  pan += (panGoal - pan) * QUICKNESS;     // only a part of the way each time,
  tilt += (tiltGoal - tilt) * QUICKNESS;  // so the head starts and stops softly

  turn(PAN_PIN, pan);
  turn(TILT_PIN, tilt);
  delay(17);  // with the two pulses, about 20 ms for one round
}
