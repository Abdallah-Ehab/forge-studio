// A sliding gate. The button opens it, or closes it when it is open.
// Pressing the button while it moves stops it.
const int OPEN_PIN = 9;       // driver input AIN1: the gate opens
const int CLOSE_PIN = 10;     // driver input AIN2: the gate closes
const int BUTTON_PIN = 2;     // to ground when pressed
const int IS_OPEN_PIN = 3;    // end switch, to ground when the gate is open
const int IS_CLOSED_PIN = 4;  // end switch, to ground when the gate is closed

const int SPEED = 200;                 // of 255
const unsigned long TOO_LONG = 5000;   // ms; then something is wrong

enum { STANDING, OPENING, CLOSING } state = STANDING;
bool nextOpens = true;
bool wasPressed = false;
unsigned long since = 0;

bool pressed(int pin) { return digitalRead(pin) == LOW; }

void halt(const char *why) {
  digitalWrite(OPEN_PIN, HIGH);  // both high: the motor brakes
  digitalWrite(CLOSE_PIN, HIGH);
  state = STANDING;
  Serial.println(why);
}

void go(bool opens) {
  digitalWrite(opens ? CLOSE_PIN : OPEN_PIN, LOW);
  analogWrite(opens ? OPEN_PIN : CLOSE_PIN, SPEED);
  state = opens ? OPENING : CLOSING;
  nextOpens = !opens;
  since = millis();
  Serial.println(opens ? "opening" : "closing");
}

void setup() {
  Serial.begin(115200);
  pinMode(OPEN_PIN, OUTPUT);
  pinMode(CLOSE_PIN, OUTPUT);
  pinMode(BUTTON_PIN, INPUT_PULLUP);
  pinMode(IS_OPEN_PIN, INPUT_PULLUP);
  pinMode(IS_CLOSED_PIN, INPUT_PULLUP);
  Serial.println("ready");
}

void loop() {
  bool now = pressed(BUTTON_PIN);
  if (now && !wasPressed) {
    if (state != STANDING) halt("stopped");
    else if (pressed(IS_OPEN_PIN)) go(false);
    else if (pressed(IS_CLOSED_PIN)) go(true);
    else go(nextOpens);
  }
  wasPressed = now;

  if (state == OPENING && pressed(IS_OPEN_PIN)) halt("open");
  if (state == CLOSING && pressed(IS_CLOSED_PIN)) halt("closed");
  if (state != STANDING && millis() - since > TOO_LONG) halt("took too long");
  delay(2);
}
