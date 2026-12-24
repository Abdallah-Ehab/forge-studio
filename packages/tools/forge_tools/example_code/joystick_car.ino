// A car that you steer with a joystick, or with the arrow keys of your computer.
// Stick up: forwards. Down: backwards. Left and right: it turns. Press the stick, and the car only listens again
// after you let go of it: a quick way to stop.

const int LEFT_FORWARD = 5, LEFT_BACK = 6;     // to the motor driver U2
const int RIGHT_FORWARD = 9, RIGHT_BACK = 10;
const int STICK_X = A0, STICK_Y = A1;          // the joystick U3
const int STICK_BUTTON = 2;                    // to ground when pressed

const int MIDDLE = 512;        // what analogRead gives when nobody touches the stick
const int FAR = 200;           // how far the stick has to move before it counts

// Each number is 1 for forwards, -1 for backwards, and 0 to stop.
void drive(int left, int right) {
  digitalWrite(LEFT_FORWARD, left > 0);
  digitalWrite(LEFT_BACK, left < 0);
  digitalWrite(RIGHT_FORWARD, right > 0);
  digitalWrite(RIGHT_BACK, right < 0);
}

// Makes -1, 0 or 1 of a direction of the stick.
int way(int pin) {
  int away = analogRead(pin) - MIDDLE;
  if (away > FAR) return 1;
  if (away < -FAR) return -1;
  return 0;
}

void setup() {
  Serial.begin(115200);
  pinMode(LEFT_FORWARD, OUTPUT);
  pinMode(LEFT_BACK, OUTPUT);
  pinMode(RIGHT_FORWARD, OUTPUT);
  pinMode(RIGHT_BACK, OUTPUT);
  pinMode(STICK_BUTTON, INPUT_PULLUP);
  Serial.println("ready, move the stick");
}

void loop() {
  static bool stopped = false;
  static int oldAhead = 0, oldSide = 0;
  int ahead = way(STICK_Y), side = way(STICK_X);

  if (digitalRead(STICK_BUTTON) == LOW) {
    if (!stopped) Serial.println("stop");
    stopped = true;
  } else if (ahead == 0 && side == 0) {
    stopped = false;
  }
  if (stopped) ahead = side = 0;

  if (ahead == 0) {
    drive(side, -side);                        // turn on the spot
  } else {
    // In a bend, the wheel on the inside stands still.
    drive(side < 0 ? 0 : ahead, side > 0 ? 0 : ahead);
  }

  if (ahead != oldAhead || side != oldSide) {
    Serial.print(ahead > 0 ? "forwards" : ahead < 0 ? "backwards" : side ? "turn" : "stand still");
    Serial.println(side > 0 ? " right" : side < 0 ? " left" : "");
    oldAhead = ahead;
    oldSide = side;
  }
}
