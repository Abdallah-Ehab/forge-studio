"""Which Arduino library a sketch lacks, and the command that installs it. Forge itself downloads nothing."""

import re
from pathlib import Path

from forge_core.schemas import Model
from pydantic import Field

_BY_HEADER = {
    "Servo.h": "Servo",
    "LiquidCrystal.h": "LiquidCrystal",
    "LiquidCrystal_I2C.h": "LiquidCrystal I2C",
    "LiquidCrystal_PCF8574.h": "LiquidCrystal_PCF8574",
    "hd44780.h": "hd44780",
    "Stepper.h": "Stepper",
    "AccelStepper.h": "AccelStepper",
    "AFMotor.h": "Adafruit Motor Shield library",
    "Adafruit_MotorShield.h": "Adafruit Motor Shield V2 Library",
    "Adafruit_PWMServoDriver.h": "Adafruit PWM Servo Driver Library",
    "Adafruit_NeoPixel.h": "Adafruit NeoPixel",
    "FastLED.h": "FastLED",
    "DHT.h": "DHT sensor library",
    "OneWire.h": "OneWire",
    "DallasTemperature.h": "DallasTemperature",
    "Adafruit_Sensor.h": "Adafruit Unified Sensor",
    "Adafruit_GFX.h": "Adafruit GFX Library",
    "Adafruit_SSD1306.h": "Adafruit SSD1306",
    "U8g2lib.h": "U8g2",
    "U8x8lib.h": "U8g2",
    "Adafruit_BME280.h": "Adafruit BME280 Library",
    "Adafruit_MPU6050.h": "Adafruit MPU6050",
    "MPU6050.h": "MPU6050",
    "MPU6050_light.h": "MPU6050_light",
    "AS5600.h": "AS5600",
    "RTClib.h": "RTClib",
    "DS3231.h": "DS3231",
    "Keypad.h": "Keypad",
    "IRremote.h": "IRremote",
    "IRremote.hpp": "IRremote",
    "TM1637Display.h": "TM1637",
    "LedControl.h": "LedControl",
    "MD_MAX72xx.h": "MD_MAX72XX",
    "MD_Parola.h": "MD_Parola",
    "ShiftRegister74HC595.h": "ShiftRegister74HC595",
    "SevSeg.h": "SevSeg",
    "NewPing.h": "NewPing",
    "Encoder.h": "Encoder",
    "Bounce2.h": "Bounce2",
    "ezButton.h": "ezButton",
    "PID_v1.h": "PID",
    "TimerOne.h": "TimerOne",
    "SD.h": "SD",
}
"""The library with each header that beginners' sketches use, by its name in the Arduino library index."""
_OTHER_BOARDS = {
    "WiFi.h", "WebServer.h", "ESP32Servo.h", "BluetoothSerial.h", "ESP8266WiFi.h", "ESP8266WebServer.h",
}  # fmt: skip
_HEADER = re.compile(r"([\w./-]{1,80}\.h(?:pp)?): No such file or directory")
_INCLUDE = re.compile(r'(?m)^[ \t]*#[ \t]*include[ \t]*[<"]([\w./-]{1,80})[>"]')


class MissingLibrary(Model):
    header: str = Field(description="What the sketch includes, such as Servo.h")
    library: str | None = Field(description="The library that has it, or None if Forge doesn't know")
    command: str | None = Field(description="What the user types in a terminal, once, to get it")
    help: str = Field(description="The same in words")


def missing_libraries(message: str, code: str, installed: Path) -> list[MissingLibrary]:
    """What to do about the compiler's `message`. It only names the first header that it can't find, so the
    others in the `code` that aren't `installed` are added."""
    found = _HEADER.search(message)
    if found is None:
        return []
    others = [
        h
        for h in dict.fromkeys(_INCLUDE.findall(code))
        if h in _BY_HEADER and h != found[1] and not _there(installed, h)
    ]
    out = [_missing(h) for h in (found[1], *others)]
    return list({m.library or m.header: m for m in reversed(out)}.values())[::-1]


def _there(libraries: Path, header: str) -> bool:
    return any(next(libraries.glob(p), None) for p in (f"*/{header}", f"*/src/{header}"))


def _missing(header: str) -> MissingLibrary:
    if header in _OTHER_BOARDS:
        return MissingLibrary(
            header=header, library=None, command=None,
            help=f"{header} is for boards with an ESP32 or ESP8266 chip. An Uno or Nano can't use it.",
        )  # fmt: skip
    if name := _BY_HEADER.get(header):
        command = f'arduino-cli lib install "{name}"'
        words = (
            f"The code needs the library {name}, which isn't on this computer. Forge doesn't download "
            f"anything by itself. Type this in a terminal, once: {command}"
        )
        return MissingLibrary(header=header, library=name, command=command, help=words)
    word = Path(header).stem
    command = f"arduino-cli lib search {word}"
    return MissingLibrary(
        header=header, library=None, command=command,
        help=f"The code needs {header}, which isn't on this computer. Forge doesn't know which library has "
        f'it, and doesn\'t download anything by itself. Look for it with: {command} Then install it with '
        'arduino-cli lib install and its name in quotes. If it is a file of your own, put its text into the '
        "sketch.",
    )  # fmt: skip
