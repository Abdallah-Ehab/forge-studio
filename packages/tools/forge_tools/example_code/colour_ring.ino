const int CLK = 2, DT = 3, SW = 4;         // the knob
const byte MASK = 1 << 6;                  // the lights hang on pin 6
const int COUNT = 12;

const byte COLOURS[][3] = {{255, 60, 0}, {0, 200, 60}, {0, 80, 255}, {200, 0, 160}};   // red, green, blue
int place = 0, colour = 0;
byte lights[3 * COUNT];

void setup() {
  pinMode(6, OUTPUT);
  pinMode(CLK, INPUT);
  pinMode(DT, INPUT);
  pinMode(SW, INPUT_PULLUP);               // connected to 0 V while it's pressed
  draw();
}

void loop() {
  static bool clkBefore = HIGH, swBefore = HIGH;
  bool clk = digitalRead(CLK), sw = digitalRead(SW);
  if (clkBefore == HIGH && clk == LOW) {   // one click: DT tells which way
    place = (place + (digitalRead(DT) == HIGH ? 1 : COUNT - 1)) % COUNT;
    draw();
  }
  if (swBefore == HIGH && sw == LOW) {
    colour = (colour + 1) % 4;
    draw();
  }
  clkBefore = clk;
  swBefore = sw;
  delay(1);
}

void draw() {                              // a bright light with a tail behind it
  for (int i = 0; i < COUNT; i++) {
    int behind = (place - i + COUNT) % COUNT;
    unsigned int strength = behind == 0 ? 255 : behind < 5 ? 80 >> behind : 0;
    lights[3 * i] = COLOURS[colour][1] * strength / 255;       // they want green first
    lights[3 * i + 1] = COLOURS[colour][0] * strength / 255;
    lights[3 * i + 2] = COLOURS[colour][2] * strength / 255;
  }
  show();
}

// Sends all colours. A 0 is high for 0.4 millionths of a second and a 1 for 0.8, so every single step of the
// processor counts here. "asm" is its own language.
void show() {
  byte high = PORTD | MASK, low = PORTD & ~MASK;
  noInterrupts();                          // nothing may come between
  for (int i = 0; i < 3 * COUNT; i++) {
    byte value = lights[i], bits = 8;
    asm volatile(
      "1: st %a[port], %[high] \n"
      "   nop \n nop \n nop \n nop \n"
      "   sbrs %[value], 7 \n"
      "   st %a[port], %[low] \n"          // a 0 ends here
      "   lsl %[value] \n"
      "   nop \n nop \n nop \n nop \n"
      "   st %a[port], %[low] \n"          // and a 1 here
      "   nop \n nop \n"
      "   dec %[bits] \n"
      "   brne 1b \n"
      : [value] "+r"(value), [bits] "+r"(bits)
      : [port] "e"(&PORTD), [high] "r"(high), [low] "r"(low));
  }
  interrupts();
  delayMicroseconds(300);                  // now they show it
}
