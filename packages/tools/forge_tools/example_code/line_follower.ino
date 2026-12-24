// A robot car that follows a black line. The line runs between its two sensors. When one of them sees the
// line, the car has gone off to the other side, so the motor on the side of that sensor stops.

const int LEFT_FORWARD = 5, LEFT_BACK = 6;     // to the motor driver U2
const int RIGHT_FORWARD = 9, RIGHT_BACK = 10;
const int LEFT_EYE = A0, RIGHT_EYE = A1;       // the line sensors U3 and U4

const int DARK = 500;          // analogRead gives about 50 over white and 930 over black

// 1 for forwards, 0 to stop.
void drive(int left, int right) {
  digitalWrite(LEFT_FORWARD, left);
  digitalWrite(RIGHT_FORWARD, right);
}

void setup() {
  Serial.begin(115200);
  pinMode(LEFT_FORWARD, OUTPUT);
  pinMode(LEFT_BACK, OUTPUT);                  // stays low: this car never drives back
  pinMode(RIGHT_FORWARD, OUTPUT);
  pinMode(RIGHT_BACK, OUTPUT);
  Serial.println("ready, following the line");
}

void loop() {
  bool left = analogRead(LEFT_EYE) > DARK;
  bool right = analogRead(RIGHT_EYE) > DARK;

  if (left && !right) {
    drive(0, 1);               // turn left, back to the line
  } else if (right && !left) {
    drive(1, 0);               // turn right
  } else {
    drive(1, 1);               // straight on
  }

  // Tell what it sees when that changes.
  static bool oldLeft = false, oldRight = false;
  if (left != oldLeft || right != oldRight) {
    Serial.println(left ? (right ? "both" : "left") : (right ? "right" : "middle"));
    oldLeft = left;
    oldRight = right;
  }
}
