// A small robot car. It drives until something is in its way, backs off, turns until the way is free
// again, and drives on. The button starts and stops it.

const int LEFT_FORWARD = 5, LEFT_BACK = 6;     // to the motor driver U2
const int RIGHT_FORWARD = 9, RIGHT_BACK = 10;
const int TRIG = 7, ECHO = 8;                  // the distance sensor U3
const int BUTTON = 2;                          // to ground when pressed

const int TOO_NEAR = 25;       // cm: it stops and turns away
const int FREE = 45;           // cm: enough room to drive on
const int BACK_TIME = 500;     // milliseconds
const int REST_TIME = 200;     // before the motors turn the other way, or the wheels slip

bool driving = false;

// Each number is 1 for forwards, -1 for backwards, and 0 to stop.
void drive(int left, int right) {
  digitalWrite(LEFT_FORWARD, left > 0);
  digitalWrite(LEFT_BACK, left < 0);
  digitalWrite(RIGHT_FORWARD, right > 0);
  digitalWrite(RIGHT_BACK, right < 0);
}

// How far away is the next thing? Sound flies 1 cm there and back in 58 microseconds.
int distance() {
  digitalWrite(TRIG, HIGH);
  delayMicroseconds(10);
  digitalWrite(TRIG, LOW);
  long time = pulseIn(ECHO, HIGH, 25000);
  if (time == 0) return 400;   // no echo: nothing is near
  return time / 58;
}

// Waits, but not when somebody presses the button.
void wait(int ms) {
  unsigned long start = millis();
  while (millis() - start < ms && digitalRead(BUTTON) == HIGH) {}
}

void setup() {
  Serial.begin(115200);
  pinMode(LEFT_FORWARD, OUTPUT);
  pinMode(LEFT_BACK, OUTPUT);
  pinMode(RIGHT_FORWARD, OUTPUT);
  pinMode(RIGHT_BACK, OUTPUT);
  pinMode(TRIG, OUTPUT);
  pinMode(ECHO, INPUT);
  pinMode(BUTTON, INPUT_PULLUP);
  Serial.println("ready, press the button");
}

void loop() {
  static bool wasPressed = false;
  bool pressed = digitalRead(BUTTON) == LOW;
  if (pressed && !wasPressed) {
    driving = !driving;
    Serial.println(driving ? "go" : "stop");
  }
  wasPressed = pressed;

  if (!driving) {
    drive(0, 0);
    delay(20);
    return;
  }

  int way = distance();
  if (way > TOO_NEAR) {
    drive(1, 1);
  } else {
    Serial.print(way);
    Serial.println(" cm, turn away");
    drive(0, 0);
    wait(REST_TIME);
    drive(-1, -1);
    wait(BACK_TIME);
    drive(0, 0);
    wait(REST_TIME);
    drive(-1, 1);              // turn left on the spot
    while (distance() < FREE && digitalRead(BUTTON) == HIGH) wait(60);
    wait(150);                 // a little more, so that the corners of the car get past
    drive(0, 0);
    wait(REST_TIME);
  }
  wait(60);                    // let the old sound fade away
}
