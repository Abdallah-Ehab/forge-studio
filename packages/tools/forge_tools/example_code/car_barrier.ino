// A barrier for a small garage. The sensor sits at the back wall and looks at the road.
// The arm goes up for a car, and comes down when nothing is below it any more.
const int SERVO_PIN = 9;
const int TRIG = 7, ECHO = 8;       // the distance sensor
const int RED = 4, GREEN = 5;

const int SEEN = 30;                // cm: a car this close to the sensor wants to pass
const int PARKED = 7;               // cm: a car this close is in the garage, behind the arm
const unsigned long WAIT = 1000;    // ms: how long the way must be free before the arm comes down

const int DOWN = 1, UP = 88;        // degrees
const int STEP = 5;                 // degrees in each round of 20 ms
int arm = DOWN;                     // where the arm is told to be
unsigned long lastCar = 0;
bool carWasThere = false;

// A servo wants a short pulse about 50 times a second. Its length says the angle.
// This one is in its middle, with 1472 us, when the arm is at 45 degrees.
void turnArm(int degrees) {
  // "volatile" makes the chip work this out before the pulse begins. Otherwise the pulse gets too long.
  volatile int length = 1472 + (degrees - 45) * 10.31;
  digitalWrite(SERVO_PIN, HIGH);
  delayMicroseconds(length);
  digitalWrite(SERVO_PIN, LOW);
}

int distance() {                          // in cm
  digitalWrite(TRIG, HIGH);               // a short pulse makes the sensor call
  delayMicroseconds(10);
  digitalWrite(TRIG, LOW);
  long time = pulseIn(ECHO, HIGH, 8000);  // how long until the echo came back
  if (time == 0) return 999;              // no echo: nothing is near
  return time / 58;                       // sound needs 58 us for 1 cm and back
}

void setup() {
  pinMode(SERVO_PIN, OUTPUT);
  pinMode(TRIG, OUTPUT);
  pinMode(ECHO, INPUT);
  pinMode(RED, OUTPUT);
  pinMode(GREEN, OUTPUT);
  Serial.begin(115200);
  Serial.println("ready");
}

void loop() {
  static int counter = 0;
  if (++counter == 3) {                   // the sensor needs 60 ms between two calls
    counter = 0;
    int cm = distance();
    bool car = cm > PARKED && cm < SEEN;  // on its way, or below the arm
    if (car) lastCar = millis();
    if (car && !carWasThere) Serial.println("a car, open");
    if (car) carWasThere = true;
  }

  // Without a car the arm waits a moment. When one comes back meanwhile, it stays up.
  if (carWasThere && millis() - lastCar > WAIT) {
    carWasThere = false;
    Serial.println("the way is free, close");
  }
  if (carWasThere) arm = min(arm + STEP, UP);
  else arm = max(arm - STEP, DOWN);

  digitalWrite(GREEN, arm == UP);         // green only when the arm is really up
  digitalWrite(RED, arm != UP);

  turnArm(arm);
  delay(18);
}
