"""Everyday parts beside an Arduino. The code comes from the playbook page `modules`, so that every piece
of it is tried."""

import re
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from forge_core.schemas import PinRef
from forge_core.store import ProjectStore, Workspace
from forge_core.units import q
from forge_electronics.circuit import add_component, connect
from forge_electronics.simulation import load_waveforms
from forge_tools import ToolContext, call_tool, playbook
from forge_tools.arduino import _folders
from forge_tools.coderuns import RUNNER

pytestmark = pytest.mark.skipif(
    not shutil.which("arduino-cli")
    or not (Path.home() / ".arduino15/packages/arduino/hardware/avr").is_dir()
    or not (RUNNER.parents[1] / "node_modules/avr8js").exists(),
    reason="arduino-cli with arduino:avr, or avr8js, isn't installed",
)
Run = Callable[..., dict[str, Any]]


def sketch(title: str, number: int = 0) -> str:
    section = playbook.read("modules").partition(f"\n## {title}")[2].partition("\n## ")[0]
    return re.findall(r"(?s)```arduino\n(.*?)```", section)[number]


@pytest.fixture
def run(tmp_path: Path) -> Run:
    def go(code: str, parts: dict[str, str], nets: dict[str, str], **args: Any) -> dict[str, Any]:
        workspace = Workspace(tmp_path / "projects")
        store = workspace.create("Run")
        with store.edit_circuit() as circuit:
            add_component(circuit, "arduino-uno-r3", "U1")
            for ref, part in parts.items():
                resistor = part.endswith("ohm")
                add_component(
                    circuit, "resistor-generic" if resistor else part, ref, q(part) if resistor else None
                )
            for name, pins in nets.items():
                split = (x.split(".", 1) for x in pins.split())
                connect(circuit, name, [PinRef(ref=r, pin=p) for r, p in split])
        ctx = ToolContext(workspace, store.id, actor="agent")
        call_tool("firmware_set", {"ref": "U1", "code": code}, ctx)
        out = call_tool("firmware_run", {"ref": "U1", **args}, ctx)
        assert out["settled"], out["notes"]
        return {
            **out,
            "ctx": ctx,
            "store": store,
            "lines": out["serial"].split("\r\n"),
            "said": {p["ref"]: p["message"] for p in out["parts"]},
        }

    return go


def s(value: float) -> dict[str, Any]:
    return {"value": value, "unit": "s"}


def at(seconds: float, **changes: Any) -> dict[str, Any]:
    return {"at": s(seconds), "changes": change(**changes)}


def change(**changes: Any) -> list[dict[str, Any]]:
    return [{"control": name.replace("__", "."), "value": value} for name, value in changes.items()]


def look(out: dict[str, Any], seconds: float, ref: str = "DS1") -> str:
    args = {"run_id": out["run"]["id"], "at": s(seconds), "as_text": True}
    return call_tool("firmware_get_display", args, out["ctx"])["texts"][ref]


def waves(out: dict[str, Any]) -> tuple[Any, dict[str, Any]]:
    store: ProjectStore = out["store"]
    return load_waveforms(store.resolve(out["run"]["results_ref"]))


SONAR = {"5V": "U1.5V U2.VCC", "GND": "U1.GND U2.GND", "T": "U1.D9 U2.TRIG", "E": "U1.D10 U2.ECHO"}


def test_distance(run: Run) -> None:
    out = run(
        sketch("Distance"),
        {"U2": "hc-sr04"},
        SONAR,
        length=s(1.2),
        before=change(U2__distance=20),
        moments=[at(0.35, U2__distance=123.4), at(0.7, U2__distance=430)],
    )
    found = [float(x) for x in out["lines"] if x]
    assert found[1] == pytest.approx(20, rel=0.01) and found[5] == pytest.approx(
        123.4, rel=0.01
    )  # pulseIn isn't exact
    assert found[-1] == -1  # beyond its range
    assert out["said"]["U2"].startswith("It works, at D9 and D10.") and "no echo" in out["said"]["U2"]
    assert out["notes"] == []


def test_a_distance_sensor_without_power_or_with_a_short_pulse(run: Run) -> None:
    off = run(
        sketch("Distance"),
        {"U2": "hc-sr04", "R1": "1 kohm"},
        {**SONAR, "5V": "U1.5V R1.1", "V": "R1.2 U2.VCC"},
        length=s(0.3),
    )
    assert set(off["lines"]) == {"-1.00", ""}
    assert not off["parts"][0]["answered"] and "no power" in off["said"]["U2"]
    short = sketch("Distance").replace("delayMicroseconds(10)", "delayMicroseconds(2)")
    out = run(short, {"U2": "hc-sr04"}, SONAR, length=s(0.3))
    assert "shorter than 10 us" in out["said"]["U2"]


@pytest.mark.parametrize("kind", ["dht22", "dht11"])
def test_temperature_and_humidity(run: Run, kind: str) -> None:
    code, nets = (
        sketch("Temperature and humidity"),
        {"5V": "U1.5V U2.VCC", "GND": "U1.GND U2.GND", "D": "U1.D2 U2.DATA"},
    )
    if kind == "dht22":
        parts = {"U2": "dht22-am2302", "R1": "4.7 kohm"}
        nets |= {"5V": nets["5V"] + " R1.1", "D": nets["D"] + " R1.2"}
        before, later = change(U2__temperature=21.7, U2__humidity=48.3), at(1, U2__temperature=-12.5)
        wanted = ["21.70 C, 48.30 %", "-12.50 C, 48.30 %"]
    else:
        parts, code = {"U2": "dht11-module-generic"}, code.replace("IS_DHT22 = true", "IS_DHT22 = false")
        before, later = change(U2__temperature=21.7, U2__humidity=48), at(1, U2__temperature=30)
        wanted = ["22.00 C, 48.00 %", "30.00 C, 48.00 %"]
    out = run(code, parts, nets, length=s(2.5), before=before, moments=[later])
    assert out["lines"][:2] == wanted
    assert out["said"]["U2"] == "It works, at D2."


def test_a_dht_that_is_asked_too_often(run: Run) -> None:
    code = (
        sketch("Temperature and humidity")
        .replace("IS_DHT22 = true", "IS_DHT22 = false")
        .replace("delay(2000)", "delay(300)")
    )
    nets = {"5V": "U1.5V U2.VCC", "GND": "U1.GND U2.GND", "D": "U1.D2 U2.DATA"}
    out = run(code, {"U2": "dht11-module-generic"}, nets, length=s(1), moments=[at(0.2, U2__temperature=40)])
    assert out["lines"][1].startswith("25.00")  # still the old number
    assert "more often than every 1 s" in out["said"]["U2"]


def test_one_wire_thermometer(run: Run) -> None:
    nets = {"5V": "U1.5V U2.VDD R1.1", "GND": "U1.GND U2.GND", "DQ": "U1.D2 U2.DQ R1.2"}
    parts = {"U2": "ds18b20", "R1": "4.7 kohm"}
    out = run(
        sketch("Exact temperature"),
        parts,
        nets,
        length=s(1.8),
        before=change(U2__temperature=21.0625),
        moments=[at(0.9, U2__temperature=-10.125)],
    )
    assert out["lines"][0] == "21.0625" and out["lines"][1] == "21.0625" or out["lines"][1] == "-10.1250"
    hasty = sketch("Exact temperature").replace("delay(750)", "delay(10)")
    out = run(hasty, parts, nets, length=s(0.2))
    assert out["lines"][0] == "85.0000" and "750 ms" in out["said"]["U2"]


def test_two_thermometers_on_one_pin(run: Run) -> None:
    """The search of 1-Wire finds the numbers of both, and each is asked by its number."""
    code = (
        sketch("Exact temperature").partition("void setup()")[0]
        + """
    byte rom[8], last = 0, found = 0; byte roms[2][8];
    bool one() { noInterrupts(); low(3); release(8); bool b = digitalRead(DQ); interrupts();
      delayMicroseconds(55); return b; }
    void put(bool b) { noInterrupts(); if (b) { low(6); release(64); } else { low(60); release(10); }
      interrupts(); }
    bool search() {
      byte zero = 0; if (!reset()) return false; send(0xF0);
      for (byte n = 1; n <= 64; n++) {
        bool a = one(), b = one(), way; byte& at = rom[(n - 1) / 8]; byte mask = 1 << (n - 1) % 8;
        if (a && b) return false;
        if (a != b) way = a; else { way = n < last ? at & mask : n == last; if (!way) zero = n; }
        if (way) at |= mask; else at &= ~mask;
        put(way);
      }
      last = zero; return true;
    }
    void setup() {
      Serial.begin(115200);
      do { if (!search()) { Serial.println("bad"); break; } memcpy(roms[found++], rom, 8); }
      while (last && found < 2);
      Serial.println(found);
      reset(); send(0xCC); send(0x44); delay(750);
      for (byte i = 0; i < found; i++) {
        reset(); send(0x55); for (byte b : roms[i]) send(b); send(0xBE);
        int raw = receive(); raw |= receive() << 8;
        Serial.print(roms[i][0], HEX); Serial.print(' '); Serial.println(raw / 16.0);
      }
    }
    void loop() {}"""
    )
    nets = {"5V": "U1.5V U2.VDD U3.VDD R1.1", "GND": "U1.GND U2.GND U3.GND", "DQ": "U1.D2 U2.DQ U3.DQ R1.2"}
    out = run(
        code,
        {"U2": "ds18b20", "U3": "ds18b20", "R1": "4.7 kohm"},
        nets,
        length=s(1),
        before=change(U2__temperature=10, U3__temperature=40),
    )
    assert out["lines"][0] == "2" and sorted(out["lines"][1:3]) == ["28 10.00", "28 40.00"]


def test_remote_control(run: Run) -> None:
    nets = {"5V": "U1.5V U2.VS", "GND": "U1.GND U2.GND", "O": "U1.D2 U2.OUT"}
    out = run(
        sketch("Remote control"),
        {"U2": "ir-receiver-tsop38238"},
        nets,
        length=s(1.2),
        moments=[at(0.1, U2__key="1"), at(0.2, U2__key=""), at(0.5, U2__key="Power"), at(0.85, U2__key="")],
    )
    assert out["lines"][:2] == ["FF30CF", "FFA25D"] and out["lines"][2:-1] == ["still held"] * 3


def test_rotary_encoder(run: Run) -> None:
    nets = {
        "5V": "U1.5V U2.+5V",
        "GND": "U1.GND U2.GND",
        "A": "U1.D2 U2.CLK",
        "B": "U1.D3 U2.DT",
        "S": "U1.D4 U2.SW",
    }
    out = run(
        sketch("Rotary encoder"),
        {"U2": "rotary-encoder-ky-040"},
        nets,
        length=s(1),
        moments=[
            at(0.1, U2__position=3),
            at(0.4, U2__position=1),
            at(0.7, U2__pressed=True),
            at(0.8, U2__pressed=False),
        ],
    )
    assert out["lines"][:-1] == ["1", "2", "3", "2", "1", "reset"]


def test_keypad(run: Run) -> None:
    nets = {
        **{f"R{n}": f"U1.D{1 + n} KP1.R{n}" for n in range(1, 5)},
        **{f"C{n}": f"U1.D{5 + n} KP1.C{n}" for n in range(1, 5)},
        "GND": "U1.GND",
    }
    nets["GND"] += " R1.1"
    nets["5V"] = "U1.5V R1.2"
    presses = [("5", 0.1), ("", 0.2), ("#", 0.3), ("D", 0.4), ("", 0.5), ("1", 0.6)]
    out = run(
        sketch("Keypad"),
        {"KP1": "keypad-4x4", "R1": "10 kohm"},
        nets,
        length=s(0.8),
        moments=[at(t, KP1__key=key) for key, t in presses],
    )
    assert out["lines"][:-1] == ["5", "#", "D", "1"]
    assert out["seconds"] == 0.8 and out["notes"] == []


PIXELS = {"5V": "U1.5V DS1.5V", "GND": "U1.GND DS1.GND", "D": "U1.D6 R1.1", "D2": "R1.2 DS1.DIN"}


def test_colour_leds(run: Run) -> None:
    out = run(sketch("Colour LEDs"), {"DS1": "ws2812b-strip-8", "R1": "330 ohm"}, PIXELS, length=s(0.45))
    assert out["said"]["DS1"] == "It works, at D6."
    assert look(out, 0.05).split() == ["#000028", "#3C0000", *["#000000"] * 6]
    assert look(out, 0.25).split()[2:4] == ["#000028", "#3C0000"]
    assert (out["store"].root / out["images"][0]["path"]).read_bytes().startswith(b"\x89PNG")


def test_two_strips_in_a_row_and_a_ring(run: Run) -> None:
    parts = {"DS1": "ws2812b-ring-12", "DS2": "ws2812b-strip-8", "R1": "330 ohm"}
    nets = {
        **PIXELS,
        "5V": PIXELS["5V"] + " DS2.5V",
        "GND": PIXELS["GND"] + " DS2.GND",
        "N": "DS1.DOUT DS2.DIN",
    }
    code = sketch("Colour LEDs").replace("COUNT = 8", "COUNT = 20").replace("at = 0;", "at = 12;")
    out = run(code, parts, nets, length=s(0.08))
    assert set(look(out, 0.05).split()) == {"#000000"}
    assert look(out, 0.05, "DS2").split()[:3] == ["#000028", "#3C0000", "#000000"]


def test_slow_pulses_are_no_data(run: Run) -> None:
    code = "void setup() { pinMode(6, OUTPUT); } void loop() { shiftOut(6, 7, MSBFIRST, 0x0F); delay(5); }"
    out = run(code, {"DS1": "ws2812b-strip-8", "R1": "330 ohm"}, PIXELS, length=s(0.1))
    assert "wrong length" in out["said"]["DS1"]


def test_seven_segments_from_their_currents(run: Run) -> None:
    letters = "ABCDEFG"
    parts = {"DS1": "seven-segment-sc56-11ewa", **{f"R{x}": "330 ohm" for x in letters}}
    nets = {"GND": "U1.GND DS1.CC"}
    for n, x in enumerate(letters):
        nets |= {f"P{x}": f"U1.D{2 + n} R{x}.1", f"S{x}": f"R{x}.2 DS1.{x}"}
    out = run(sketch("Seven segments"), parts, nets, length=s(1))
    assert [look(out, 0.05 + 0.1 * n) for n in range(10)] == list("9876543210")


def test_four_digits(run: Run) -> None:
    nets = {"5V": "U1.5V DS1.VCC", "GND": "U1.GND DS1.GND", "C": "U1.D2 DS1.CLK", "D": "U1.D3 DS1.DIO"}
    out = run(sketch("Seven segments", 1), {"DS1": "tm1637-4-digit"}, nets, length=s(1.3))
    assert look(out, 0.49) == "0004" and look(out, 0.9) == "00:08" and look(out, 1.27) == "0012"
    assert out["said"]["DS1"] == "It works, at D2 and D3."


@pytest.mark.parametrize("transistor", [False, True])
def test_a_melody(run: Run, transistor: bool) -> None:
    if transistor:
        parts = {"BZ1": "buzzer-passive-cem-1203", "Q1": "pn2222a", "R1": "1 kohm", "D1": "1n4148"}
        nets = {
            "5V": "U1.5V BZ1.+ D1.K",
            "P": "U1.D8 R1.1",
            "B": "R1.2 Q1.B",
            "C": "Q1.C BZ1.- D1.A",
            "GND": "U1.GND Q1.E",
        }
    else:
        parts = {"BZ1": "buzzer-passive-cem-1203", "R1": "100 ohm"}
        nets = {"P": "U1.D8 R1.1", "B": "R1.2 BZ1.+", "GND": "U1.GND BZ1.-"}
    out = run(sketch("Buzzer"), parts, nets, length=s(0.9))
    tones = [look(out, t, "BZ1") for t in (0.1, 0.19, 0.3, 0.5, 0.7, 0.88)]
    heard = [float(x.split()[0]) if "Hz" in x else 0 for x in tones]
    assert heard == pytest.approx([262, 0, 330, 392, 523, 0], rel=0.01)
    assert out["said"]["BZ1"] == "It played, at D8." and out["images"] == []
    t, channels = waves(out)
    if not transistor:  # only the first pulses are in the circuit, which shows their current
        volts = channels["V(P)"]
        assert volts.max() > 3 and volts[t > 0.15].max() < 0.1
        assert np.abs(channels["I(BZ1)"]).max() == pytest.approx(5 / (45 + 100 + 42), rel=0.05)


def test_a_beep(run: Run) -> None:
    parts = {"BZ1": "buzzer-active-tmb12a05", "Q1": "pn2222a", "R1": "1 kohm"}
    nets = {"5V": "U1.5V BZ1.+", "P": "U1.D8 R1.1", "B": "R1.2 Q1.B", "C": "Q1.C BZ1.-", "GND": "U1.GND Q1.E"}
    code = """void setup() { pinMode(8, OUTPUT); }
    void loop() { digitalWrite(8, HIGH); delay(100); digitalWrite(8, LOW); delay(200); }"""
    out = run(code, parts, nets, length=s(0.5))
    assert [look(out, t, "BZ1") for t in (0.05, 0.2, 0.35)] == ["2400 Hz", "silent", "2400 Hz"]


def test_an_rgb_led_mixes_colours(run: Run) -> None:
    parts = {"D1": "kingbright-wp154a4", "R1": "150 ohm", "R2": "82 ohm", "R3": "82 ohm"}
    nets = {
        "P1": "U1.D9 R1.1",
        "P2": "U1.D10 R2.1",
        "P3": "U1.D11 R3.1",
        "R": "R1.2 D1.R",
        "G": "R2.2 D1.G",
        "B": "R3.2 D1.B",
        "GND": "U1.GND D1.K",
    }
    code = """void setup() { pinMode(9, OUTPUT); pinMode(10, OUTPUT); pinMode(11, OUTPUT);
      digitalWrite(9, HIGH); }
    void loop() { delay(200); digitalWrite(11, HIGH); delay(100); digitalWrite(9, LOW);
      analogWrite(11, 40); while (true); }"""
    out = run(code, parts, nets, length=s(0.6))
    rgb = lambda t: [int(look(out, t, "D1")[k : k + 2], 16) for k in (1, 3, 5)]  # noqa: E731
    assert rgb(0.1)[0] > 200 and rgb(0.1)[1:] == [0, 0]
    assert rgb(0.25)[0] > 200 and rgb(0.25)[2] > 200
    assert rgb(0.5)[0] == 0 and 70 < rgb(0.5)[2] < 150  # weaker, but the eye sees more than a sixth
    assert not any("stops" in n for n in out["notes"])  # its legs don't count as connected to each other


I2C = {"5V": "U1.5V X1.VCC", "GND": "U1.GND X1.GND", "SDA": "U1.A4 X1.SDA", "SCL": "U1.A5 X1.SCL"}


def test_letters_on_an_lcd(run: Run) -> None:
    out = run(sketch("Letters on the LCD"), {"X1": "lcd-1602-i2c"}, I2C, length=s(1.3))
    assert out["said"]["X1"] == "It answered at 0x27."
    assert (
        look(out, 0.5, "X1") == "Hello!\n    0 seconds °"
        and look(out, 1.29, "X1") == "Hello!\n    1 seconds °"
    )
    lost = sketch("Letters on the LCD").replace("delay(value < 4 ? 2 : 0);", "")
    out = run(lost, {"X1": "lcd-1602-i2c"}, I2C, length=s(0.3))
    assert "while it was busy" in out["said"]["X1"]


def test_an_lcd_as_its_library_writes(run: Run) -> None:
    """LiquidCrystal_I2C sends each half of a byte three times, in a message of its own, and starts by
    asking for eight bits three times. This is code of our own with the same signals."""
    code = """
    #include <Wire.h>
    void send(byte b) { Wire.beginTransmission(0x27); Wire.write(b | 8); Wire.endTransmission(); }
    void half(byte b) { send(b); send(b | 4); delayMicroseconds(1); send(b & ~4); delayMicroseconds(50); }
    void full(byte b, byte mode) { half((b & 0xF0) | mode); half((b << 4) | mode); }
    void setup() {
      Wire.begin(); delay(50); send(0); delay(1000);
      half(0x30); delayMicroseconds(4500); half(0x30); delayMicroseconds(4500); half(0x30);
      delayMicroseconds(150); half(0x20);
      full(0x28, 0); full(0x0C, 0); full(0x01, 0); delayMicroseconds(2000); full(0x06, 0);
      full(0x02, 0); delayMicroseconds(2000); full(0x80 | 0x43, 0);
      for (const char *c = "It works"; *c; c++) full(*c, 1);
    }
    void loop() {}"""
    out = run(code, {"X1": "lcd-1602-i2c"}, I2C, length=s(1.2))
    assert look(out, 1.2, "X1").split("\n")[1] == "   It works"
    assert out["said"]["X1"] == "It answered at 0x27."


def test_acceleration(run: Run) -> None:
    out = run(
        sketch("Acceleration"),
        {"X1": "mpu6050-gy-521"},
        I2C,
        length=s(0.6),
        moments=[
            at(0.25, X1__acceleration_y=0.5, X1__acceleration_z=0.866, X1__rotation_x=-45, X1__temperature=31)
        ],
    )
    assert out["lines"][1] == "0.00 deg, 0.00 g, 0.00 deg/s, 25.00"
    angle, _, turn, celsius = out["lines"][-2].split(", ")
    assert (
        float(angle.split()[0]) == pytest.approx(30, abs=0.1)
        and turn == "-45.00 deg/s"
        and celsius == "31.00"
    )
    asleep = sketch("Acceleration").replace(
        "Wire.write(0x6B); Wire.write(0);", "Wire.write(0x6B); Wire.write(0x40);"
    )
    out = run(asleep, {"X1": "mpu6050-gy-521"}, I2C, length=s(0.2))
    assert "It sleeps" in out["said"]["X1"]


def test_servo_driver(run: Run) -> None:
    out = run(sketch("Servos with the PCA9685"), {"X1": "adafruit-815"}, I2C, length=s(0.1))
    said = re.fullmatch(
        r"It answered at 0x40\. At the end its pulses were: PWM0 (\d+) us, PWM3 (\d+) us, at 50 Hz\.",
        out["said"]["X1"],
    )
    assert said and [int(x) for x in said.groups()] == pytest.approx([1500, 1000], abs=8)


def pulses(out: dict[str, Any], net: str) -> list[tuple[float, float]]:
    """When each complete pulse on a net began, and how long it was, in ms."""
    t, channels = waves(out)
    high = np.concatenate([[False], channels[f"V({net})"] > 2.5, [False]])
    edges = np.flatnonzero(np.diff(high.astype(int)))
    found = [(t[a] * 1e3, (t[b - 1] - t[a]) * 1e3) for a, b in zip(edges[::2], edges[1::2], strict=True)]
    return [
        p
        for p, (a, b) in zip(found, zip(edges[::2], edges[1::2], strict=True), strict=True)
        if a and b < len(t)
    ]


SERVO = {
    "5V": "U1.5V X1.VCC", "6V": "PS1.V+ X1.V+ M1.VCC M2.VCC", "GND": "U1.GND X1.GND PS1.V- M1.GND M2.GND",
    "SDA": "U1.A4 X1.SDA", "SCL": "U1.A5 X1.SCL", "P0": "X1.PWM0 M1.SIG", "P3": "X1.PWM3 M2.SIG",
}  # fmt: skip


def test_the_servo_driver_gives_pulses_in_the_circuit(run: Run) -> None:
    parts = {"X1": "adafruit-815", "M1": "towerpro-mg996r", "M2": "towerpro-mg996r", "PS1": "battery-4xaa"}
    out = run(sketch("Servos with the PCA9685"), parts, SERVO, length=s(0.2))
    for net, length in (("P0", 1.5), ("P3", 1.0)):
        found = pulses(out, net)
        assert len(found) >= 8 and [n for _, n in found] == pytest.approx([length] * len(found), abs=0.02)
        assert np.diff([t for t, _ in found]) == pytest.approx(20, abs=0.05)
    # OE at the supply turns the outputs off.
    nets = {**SERVO, "5V": SERVO["5V"] + " X1.OE"}
    out = run(sketch("Servos with the PCA9685"), parts, nets, length=s(0.1))
    assert pulses(out, "P0") == [] and "OE is high" in out["said"]["X1"]


def test_a_servo_moves_on_and_sleeps(run: Run) -> None:
    code = sketch("Servos with the PCA9685").replace(
        "void loop() {}",
        """void loop() {
      delay(60); angle(0, 0);                            // a new angle
      delay(60); set(0, 0x10); delay(40); set(0, 0x20);  // asleep, and awake again
      delay(40); set(0, 0xA0);                           // and only now it goes on
      while (true);
    }""",
    )
    out = run(code, {"X1": "adafruit-815", "M1": "towerpro-mg996r"}, {
        **I2C, "S": "X1.PWM0 M1.SIG", "5V": "U1.5V X1.VCC M1.VCC", "GND": "U1.GND X1.GND M1.GND"
    }, length=s(0.3))  # fmt: skip
    found = pulses(out, "S")
    assert [n for t, n in found if t < 60] == pytest.approx([1.5] * 3, abs=0.02)
    assert [n for t, n in found if 82 < t < 119] == pytest.approx([1.0] * 2, abs=0.02)
    assert not [t for t, _ in found if 125 < t < 202] and len([t for t, _ in found if t > 202]) >= 4


@pytest.mark.parametrize("pin", [9, 6])
def test_a_servo_library_would_work(run: Run, pin: int) -> None:
    """What the library Servo does: an interrupt of timer 1 begins and ends each pulse with digitalWrite, on
    any pin. This is code of our own, because the library isn't on every computer."""
    code = f"""
    const int PINS[] = {{{pin}, 5}}; volatile unsigned int ticks[] = {{3000, 2000}}; volatile int now = -1;
    ISR(TIMER1_COMPA_vect) {{
      if (now < 0) TCNT1 = 0; else digitalWrite(PINS[now], LOW);
      if (++now < 2) {{ OCR1A = TCNT1 + ticks[now]; digitalWrite(PINS[now], HIGH); }}
      else {{ OCR1A = 40000; now = -1; }}
    }}
    void setup() {{
      pinMode(PINS[0], OUTPUT); pinMode(PINS[1], OUTPUT);
      TCCR1A = 0; TCCR1B = _BV(CS11); TCNT1 = 0; TIFR1 |= _BV(OCF1A); TIMSK1 |= _BV(OCIE1A);
    }}
    void loop() {{ delay(100); noInterrupts(); ticks[0] = 4000; interrupts(); while (true); }}"""
    nets = {
        "A": f"U1.D{pin} M1.SIG",
        "B": "U1.D5 M2.SIG",
        "5V": "U1.5V M1.VCC M2.VCC",
        "GND": "U1.GND M1.GND M2.GND",
    }
    out = run(code, {"M1": "towerpro-mg996r", "M2": "towerpro-mg996r"}, nets, length=s(0.25))
    found = pulses(out, "A")
    assert [n for t, n in found if t < 95] == pytest.approx([1.5] * 4, abs=0.02)
    assert [n for t, n in found if t > 125] == pytest.approx([2.0] * 6, abs=0.02)
    assert np.diff([t for t, _ in found]) == pytest.approx(20, abs=0.05)
    assert [n for _, n in pulses(out, "B")] == pytest.approx([1.0] * 11, abs=0.02)


def has_library(*names: str) -> bool:
    user = _folders(shutil.which("arduino-cli") or "")[1]
    return all((user / "libraries" / n).is_dir() for n in names)


def test_the_real_servo_and_lcd_libraries(run: Run) -> None:
    if not has_library("Servo", "LiquidCrystal_I2C"):
        pytest.skip("the Arduino libraries Servo and LiquidCrystal I2C aren't installed")
    code = """
    #include <Servo.h>
    #include <LiquidCrystal_I2C.h>
    Servo arm; LiquidCrystal_I2C lcd(0x27, 16, 2);
    void turn(int angle) { arm.write(angle); lcd.setCursor(0, 1); lcd.print("Angle "); lcd.print(angle); }
    void setup() { arm.attach(9); lcd.init(); lcd.backlight(); lcd.print("Hello servo"); turn(90); }
    void loop() { delay(300); turn(180); while (true); }"""
    nets = {
        **I2C,
        "S": "U1.D9 M1.SIG",
        "5V": I2C["5V"] + " M1.VCC",
        "GND": I2C["GND"] + " M1.GND",
    }
    out = run(code, {"X1": "lcd-1602-i2c", "M1": "towerpro-mg996r"}, nets, length=s(2))
    assert look(out, 1.99, "X1") == "Hello servo\nAngle 180"
    # 1.5 ms until the first angle, after the LCD's start; 0 to 180 degrees are 0.544 to 2.4 ms.
    found = [n for _, n in pulses(out, "S")]
    nearest = [min((1.5, 1.472, 2.4), key=lambda x: abs(x - n)) for n in found]
    assert found == pytest.approx(nearest, abs=0.012)
    assert list(dict.fromkeys(nearest)) == [1.5, 1.472, 2.4] and nearest == sorted(
        nearest, key=[1.5, 1.472, 2.4].index
    )


def test_servo_pulses_without_a_library(run: Run) -> None:
    nets = {"S": "U1.D9 M1.SIG", "5V": "U1.5V M1.VCC", "GND": "U1.GND M1.GND"}
    out = run(sketch("Servos without a library"), {"M1": "towerpro-mg996r"}, nets, length=s(0.7))
    found = pulses(out, "S")
    assert found[5][1] == pytest.approx(1.25, abs=0.02) and found[-2][1] == pytest.approx(1.75, abs=0.02)


def lights(chips: str, ohms: str = "470 ohm") -> tuple[dict[str, str], dict[str, str]]:
    """Eight LEDs at each of these chips."""
    parts, nets = {}, {"GND": "U1.GND", "5V": "U1.5V"}
    for n, chip in enumerate(chips.split()):
        parts[chip] = "sn74hc595n"
        nets["GND"] += f" {chip}.GND {chip}.OE"
        nets["5V"] += f" {chip}.VCC {chip}.SRCLR"
        for k, x in enumerate("ABCDEFGH", 1 + 8 * n):
            parts |= {f"R{k}": ohms, f"D{k}": "kingbright-wp7113id"}
            nets |= {f"O{k}": f"{chip}.Q{x} R{k}.1", f"L{k}": f"R{k}.2 D{k}.A"}
            nets["GND"] += f" D{k}.K"
    return parts, nets


def lit(out: dict[str, Any], seconds: float, count: int) -> list[int]:
    t, channels = waves(out)
    at = int(np.searchsorted(t, seconds))
    return [k for k in range(1, count + 1) if channels[f"I(D{k})"][at] > 2e-3]


def test_a_running_light(run: Run) -> None:
    parts, nets = lights("U2")
    nets |= {"SER": "U1.D11 U2.SER", "CLK": "U1.D13 U2.SRCLK", "LATCH": "U1.D10 U2.RCLK"}
    out = run(sketch("More outputs"), parts, nets, length=s(0.85))
    assert [lit(out, 0.05 + 0.1 * n, 8) for n in range(8)] == [[n + 1] for n in range(8)]
    assert out["said"]["U2"] == "It works, at D11, D13 and D10. At the end QA was high."
    assert not [c for c in out["run"]["checks"] if not c["passed"]] and out["seconds"] == 0.85
    # The other way round, and on other pins.
    nets |= {"SER": "U1.D2 U2.SER", "CLK": "U1.D3 U2.SRCLK", "LATCH": "U1.D4 U2.RCLK"}
    code = sketch("More outputs").replace("11, CLOCK = 13, LATCH = 10", "2, CLOCK = 3, LATCH = 4")
    out = run(code.replace("MSBFIRST", "LSBFIRST"), parts, nets, length=s(0.15))
    assert lit(out, 0.05, 8) == [8]


def test_two_shift_registers_on_spi(run: Run) -> None:
    parts, nets = lights("U2 U3")
    nets |= {
        "SER": "U1.D11 U2.SER", "NEXT": "U2.QH' U3.SER", "CLK": "U1.D13 U2.SRCLK U3.SRCLK",
        "LATCH": "U1.D10 U2.RCLK U3.RCLK",
    }  # fmt: skip
    out = run(sketch("More outputs", 1), parts, nets, length=s(0.82))
    assert [lit(out, 0.025 + 0.05 * n, 16) for n in range(16)] == [[n + 1] for n in range(16)]
    assert out["said"]["U3"].startswith("It works")


def test_all_lights_at_once_are_too_much(run: Run) -> None:
    parts, nets = lights("U2", "150 ohm")
    nets |= {"SER": "U1.D11 U2.SER", "CLK": "U1.D13 U2.SRCLK", "LATCH": "U1.D10 U2.RCLK"}
    code = sketch("More outputs").replace("show(1 << i)", "show(255)")
    out = run(code, parts, nets, length=s(0.1))
    failed = {c["name"] for c in out["run"]["checks"] if not c["passed"]}
    assert {"U2.VCC current"} == failed  # 8 x 15 mA, but each output alone may give that
    amps = waves(out)[1]["I(D1)"].max()
    assert amps == pytest.approx((5 - 1.95) / (150 + 33), rel=0.1)


def test_output_enable_and_clear(run: Run) -> None:
    parts, nets = lights("U2")
    nets |= {"SER": "U1.D11 U2.SER", "CLK": "U1.D13 U2.SRCLK", "LATCH": "U1.D10 U2.RCLK"}
    nets["GND"] = nets["GND"].replace(" U2.OE", "")
    nets["5V"] = nets["5V"].replace(" U2.SRCLR", "")
    out = run(sketch("More outputs"), parts, nets, length=s(0.05))
    assert "OE isn't connected" in out["said"]["U2"] and lit(out, 0.04, 8) == []
    # A resistor holds OE high until the code says otherwise.
    nets |= {"OE": "U1.D6 U2.OE R9.1", "MR": "U1.D7 U2.SRCLR"}
    nets["5V"] += " R9.2"
    code = """void setup() { pinMode(7, OUTPUT); digitalWrite(7, HIGH);
      pinMode(10, OUTPUT); pinMode(11, OUTPUT); pinMode(13, OUTPUT);
      shiftOut(11, 13, MSBFIRST, 0x0F); digitalWrite(10, HIGH); delay(50);
      digitalWrite(6, LOW); pinMode(6, OUTPUT); delay(50);            // now it shows them
      digitalWrite(7, LOW); digitalWrite(7, HIGH); delay(50);         // the outputs keep what they had
      digitalWrite(10, LOW); digitalWrite(10, HIGH); }                // until now
    void loop() {}"""
    out = run(code, {**parts, "R9": "10 kohm"}, nets, length=s(0.2))
    assert [lit(out, t, 8) for t in (0.03, 0.08, 0.13, 0.18)] == [[], [1, 2, 3, 4], [1, 2, 3, 4], []]


def test_memory(run: Run) -> None:
    parts = {"X1": "at24c32", "R1": "4.7 kohm", "R2": "4.7 kohm"}
    nets = {**I2C, "5V": I2C["5V"] + " R1.1 R2.1", "SDA": I2C["SDA"] + " R1.2", "SCL": I2C["SCL"] + " R2.2"}
    assert run(sketch("Memory"), parts, nets, length=s(0.1))["serial"] == "kept"
    split = sketch("Memory").replace("at(100)", "at(30)")
    out = run(split, parts, nets, length=s(0.1))
    assert out["serial"][:2] == "ke" and "beginning of that block" in out["said"]["X1"]


def test_analog_sensors(run: Run) -> None:
    parts = {
        "X1": "photoresistor-gl5528",
        "X2": "thermistor-ntc-10k",
        "X3": "tmp36",
        "R1": "10 kohm",
        "R2": "10 kohm",
    }
    nets = {
        "5V": "U1.5V R1.1 R2.1 X3.VS",
        "L": "U1.A0 R1.2 X1.1",
        "W": "U1.A1 R2.2 X2.1",
        "T": "U1.A2 X3.OUT",
        "GND": "U1.GND X1.2 X2.2 X3.GND",
    }
    out = run(
        sketch("Analog sensors"),
        parts,
        nets,
        length=s(0.7),
        moments=[at(0.3, X1__light=1000, X2__temperature=60, X3__temperature=-5)],
    )
    first, later = ([float(x.split()[0]) for x in out["lines"][n].split(", ")] for n in (0, -2))
    assert first == pytest.approx([3470, 25, 25], rel=0.03)
    assert later == pytest.approx([880, 60, -5], rel=0.05)


@pytest.mark.parametrize("number", [0, 1])
def test_two_motors(run: Run, number: int) -> None:
    """Forwards, then on the spot, then stop. The L298N leaves a TT motor 4.4 V of 6 V."""
    parts = {"PS1": "battery-4xaa", "M1": "tt-motor-1-48", "M2": "tt-motor-1-48"}
    if number == 0:
        parts["U2"] = "l298n-module"
        nets = {
            "VM": "PS1.V+ U2.+12V", "GND": "PS1.V- U2.GND U1.GND",
            "ENA": "U1.D5 U2.ENA", "IN1": "U1.D7 U2.IN1", "IN2": "U1.D8 U2.IN2",
            "ENB": "U1.D6 U2.ENB", "IN3": "U1.D9 U2.IN3", "IN4": "U1.D10 U2.IN4",
            "LA": "U2.OUT1 M1.M1", "LB": "U2.OUT2 M1.M2", "RA": "U2.OUT3 M2.M1", "RB": "U2.OUT4 M2.M2",
        }  # fmt: skip
    else:
        parts["U2"] = "l9110s-module"
        nets = {
            "VM": "PS1.V+ U2.VCC", "GND": "PS1.V- U2.GND U1.GND",
            "I1": "U1.D5 U2.A-IA", "I2": "U1.D6 U2.A-IB", "I3": "U1.D9 U2.B-IA", "I4": "U1.D10 U2.B-IB",
            "LA": "U2.A-OA M1.M1", "LB": "U2.A-OB M1.M2", "RA": "U2.B-OA M2.M1", "RB": "U2.B-OB M2.M2",
        }  # fmt: skip
    t, channels = waves(run(sketch("Two motors", number), parts, nets, length=s(0.8)))

    def mean(a: str, b: str, start: float, stop: float) -> float:
        k = (t > start) & (t < stop)
        return float(np.trapezoid((channels[f"V({a})"] - channels[f"V({b})"])[k], t[k]) / (stop - start))

    left, right = mean("LA", "LB", 0.15, 0.29), mean("RA", "RB", 0.15, 0.29)
    assert left == pytest.approx(right, abs=0.05)
    assert left == pytest.approx(4.1, abs=0.3) if number == 0 else 4.5 < left < 5.3
    assert mean("LA", "LB", 0.45, 0.59) < -2 and mean("RA", "RB", 0.45, 0.59) > 2
    assert abs(mean("LA", "LB", 0.75, 0.79)) < 0.5


def test_soil_moisture(run: Run) -> None:
    nets = {"5V": "U1.5V X1.VCC", "GND": "U1.GND X1.GND", "A": "U1.A0 X1.AOUT"}
    parts, moments = {"X1": "soil-moisture-v1.2"}, [at(0.5, X1__moisture=10)]
    out = run(sketch("Soil moisture"), parts, nets, length=s(1), moments=moments)
    assert [int(out["lines"][n]) for n in (1, -2)] == pytest.approx([50, 10], abs=1)


def test_a_line_sensor(run: Run) -> None:
    nets = {"5V": "U1.5V X1.VCC", "GND": "U1.GND X1.GND", "A": "U1.A0 X1.AO", "D": "U1.D7 X1.DO"}
    code = sketch("Line sensor").replace("Serial.println(", "Serial.print(digitalRead(7)); Serial.println(")
    out = run(code, {"X1": "tcrt5000-module"}, nets, length=s(0.4), moments=[at(0.2, X1__darkness=100)])
    first, later = out["lines"][1], out["lines"][-2]
    assert first.endswith("0 white") and int(first.split()[0][:-1]) == pytest.approx(51, abs=8)
    assert later.endswith("1 black") and int(later.split()[0][:-1]) == pytest.approx(931, abs=8)


def test_a_joystick_a_motion_sensor_and_a_relay(run: Run) -> None:
    parts = {
        "X1": "joystick-ky-023",
        "X2": "pir-hc-sr501",
        "K1": "relay-module-5v-1ch",
        "R1": "220 ohm",
        "D1": "kingbright-wp7113qbc-d",
    }
    nets = {
        "5V": "U1.5V X1.+5V X2.VCC K1.VCC K1.COM",
        "GND": "U1.GND X1.GND X2.GND K1.GND D1.K",
        "VX": "U1.A0 X1.VRX",
        "VY": "U1.A1 X1.VRY",
        "SW": "U1.D2 X1.SW",
        "M": "U1.D3 X2.OUT",
        "IN": "U1.D4 K1.IN",
        "NO": "K1.NO R1.1",
        "A": "R1.2 D1.A",
    }
    code = """void setup() { digitalWrite(4, HIGH); pinMode(4, OUTPUT); pinMode(2, INPUT_PULLUP);
      Serial.begin(115200); }
    void loop() { bool moves = digitalRead(3); digitalWrite(4, !moves);
      Serial.print(analogRead(A0)); Serial.print(' '); Serial.print(analogRead(A1)); Serial.print(' ');
      Serial.print(digitalRead(2)); Serial.print(' '); Serial.println(moves); delay(50); }"""
    out = run(
        code,
        parts,
        nets,
        length=s(0.6),
        moments=[at(0.2, X1__x=0.1, X1__pressed=True), at(0.4, X2__active=True)],
    )
    assert out["lines"][1] == "512 512 1 0" or out["lines"][1] == "511 511 1 0"
    x, y, pressed, moves = out["lines"][-2].split()
    assert (int(x), pressed, moves) == (pytest.approx(102, abs=3), "0", "1") and 505 < int(y) < 517
    t, channels = waves(out)
    light = lambda when: float(np.interp(when, t, channels["I(D1)"]))  # noqa: E731
    assert abs(light(0.3)) < 1e-4 and light(0.59) > 0.005
