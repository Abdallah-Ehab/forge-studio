"""Arduino code that talks to displays, sensors and clocks on I2C and SPI, and reads Serial."""

import json
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from forge_core.errors import NotFound, ValidationFailed
from forge_core.schemas import PinRef
from forge_core.store import ProjectStore, Workspace
from forge_core.units import q
from forge_electronics.circuit import add_component, connect
from forge_electronics.simulation import load_waveforms
from forge_tools import ToolContext, call_tool, examples
from forge_tools.coderuns import RUNNER

pytestmark = pytest.mark.skipif(
    not shutil.which("arduino-cli")
    or not (Path.home() / ".arduino15/packages/arduino/hardware/avr").is_dir()
    or not (RUNNER.parents[1] / "node_modules/avr8js").exists(),
    reason="arduino-cli with arduino:avr, or avr8js, isn't installed",
)
Run = Callable[..., dict[str, Any]]
OLED, SENSOR, MATRIX = "oled-ssd1306-128x64-generic", "adafruit-2652", "led-matrix-max7219-8x8-generic"
STATION = {"DS1": OLED, "U2": SENSOR}
STATION_NETS = {
    "5V": "U1.5V DS1.VCC U2.VIN", "GND": "U1.GND DS1.GND U2.GND",
    "SDA": "U1.A4 DS1.SDA U2.SDI", "SCL": "U1.A5 DS1.SCL U2.SCK",
}  # fmt: skip
SCAN = """#include <Wire.h>
void setup() { Serial.begin(115200); Wire.begin(); }
void loop() { Wire.beginTransmission(0x3C); Serial.print(Wire.endTransmission()); delay(100); }"""
MATRIX_NETS = {
    "5V": "U1.5V DS1.VCC", "GND": "U1.GND DS1.GND", "DIN": "U1.D11 DS1.DIN", "CLK": "U1.D13 DS1.CLK",
    "CS": "U1.D10 DS1.CS",
}  # fmt: skip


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
                split = (x.split(".") for x in pins.split())
                connect(circuit, name, [PinRef(ref=r, pin=p) for r, p in split])
        ctx = ToolContext(workspace, store.id, actor="agent")
        call_tool("firmware_set", {"ref": "U1", "code": code}, ctx)
        out = call_tool("firmware_run", {"ref": "U1", **args}, ctx)
        return {**out, "ctx": ctx, "store": store, "by_ref": {p["ref"]: p for p in out["parts"]}}

    return go


def s(value: float) -> dict[str, Any]:
    return {"value": value, "unit": "s"}


def look(out: dict[str, Any], at: float) -> str:
    args = {"run_id": out["run"]["id"], "at": s(at), "as_text": True}
    return call_tool("firmware_get_display", args, out["ctx"])["texts"]["DS1"]


def waves(out: dict[str, Any]) -> tuple[Any, dict[str, Any]]:
    store: ProjectStore = out["store"]
    return load_waveforms(store.resolve(out["run"]["results_ref"]))


def test_a_weather_station(run: Run) -> None:
    """Measures with a BME280, shows it on an SSD1306, and changes its unit when it gets a letter."""
    code = Path(examples.__file__).with_name("example_code").joinpath("weather_station.ino").read_text()
    out = run(
        code, STATION, STATION_NETS, length=s(2.5),
        moments=[{"at": s(0.9), "changes": [{"control": "U2.temperature", "value": -7.4}]}],
        serial_input=[{"at": s(1.7), "text": "f\n"}],
    )  # fmt: skip
    said = out["serial"].split("\r\n")
    assert out["settled"] and out["notes"] == [] and out["seconds"] == 2.5
    assert said[0] == "25.00 C" and "-7.40 C" in said and said[-2] == "18.68 F"
    assert [p["answered"] for p in out["parts"]] == [True, True]
    warm, cold = look(out, 0.8), look(out, 1.6)
    assert warm and cold and warm != cold
    assert (out["store"].root / out["images"][0]["path"]).read_bytes().startswith(b"\x89PNG")
    every = call_tool("firmware_get_display", {"run_id": out["run"]["id"], "frames": True}, out["ctx"])
    pictures = every["displays"][0]["pictures"]
    assert 4 < len(pictures) <= 2.5 / 0.04 + 2
    assert pictures[-1]["light"] == pytest.approx(0xD0 / 256)
    t, channels = waves(out)
    assert np.all(channels["V(SDA)"][t > 0.1] > 4.9)  # the pulses of the bus aren't in the circuit


def test_a_part_with_mistakes_does_not_answer(run: Run) -> None:
    nets = {"5V": "U1.5V DS1.VCC", "GND": "U1.GND DS1.GND", "SDA": "U1.A5 DS1.SDA", "SCL": "U1.A4 DS1.SCL"}
    out = run(SCAN, {"DS1": OLED}, nets, length=s(0.35))
    assert set(out["serial"]) == {"2"}  # nobody acknowledged the address
    assert not out["parts"][0]["answered"] and "swapped" in out["parts"][0]["message"]


def test_another_address(run: Run) -> None:
    nets = {"5V": "U1.5V DS1.VCC", "GND": "U1.GND DS1.GND", "SDA": "U1.A4 DS1.SDA", "SCL": "U1.A5 DS1.SCL"}
    out = run(SCAN.replace("0x3C", "0x3D"), {"DS1": OLED}, nets, length=s(0.35))
    assert set(out["serial"]) == {"2"}
    assert out["parts"][0]["message"] == "The code calls 0x3D, but this part has the address 0x3C."


def test_power_from_a_pin_comes_and_goes(run: Run) -> None:
    code = SCAN.replace("Wire.begin();", "Wire.begin(); pinMode(7, OUTPUT);").replace(
        "loop() {", "loop() { digitalWrite(7, millis() > 250 && millis() < 550);"
    )
    nets = {"P": "U1.D7 DS1.VCC", "GND": "U1.GND DS1.GND", "SDA": "U1.A4 DS1.SDA", "SCL": "U1.A5 DS1.SCL"}
    out = run(code, {"DS1": OLED}, nets, length=s(0.85))
    assert out["settled"] and out["serial"] == "222000222"
    assert "missed 6 of 9 calls" in out["parts"][0]["message"]
    off = run(SCAN, {"DS1": OLED}, nets, length=s(0.25))
    assert "no power" in off["parts"][0]["message"] and "needs 3 to 5 V" in off["parts"][0]["message"]


def test_a_button_that_shorts_the_bus(run: Run) -> None:
    nets = {
        "5V": "U1.5V DS1.VCC", "GND": "U1.GND DS1.GND SW1.2", "SDA": "U1.A4 DS1.SDA SW1.1",
        "SCL": "U1.A5 DS1.SCL",
    }  # fmt: skip
    press = {"at": s(0.25), "changes": [{"control": "SW1.active", "value": True}]}
    out = run(SCAN, {"DS1": OLED, "SW1": "pushbutton-generic"}, nets, length=s(0.55), moments=[press])
    assert out["serial"] == "000222"


def test_a_clock_and_an_angle(run: Run) -> None:
    code = """#include <Wire.h>
    byte get(byte address, byte reg) {
      Wire.beginTransmission(address); Wire.write(reg); Wire.endTransmission(false);
      Wire.requestFrom(address, (byte)1); return Wire.read(); }
    void setup() { Serial.begin(115200); Wire.begin(); }
    void loop() {
      Serial.print(get(0x68, 2), HEX); Serial.print(':'); Serial.print(get(0x68, 1), HEX); Serial.print(':');
      Serial.print(get(0x68, 0), HEX); Serial.print(' ');
      Serial.println((get(0x36, 0x0C) << 8 | get(0x36, 0x0D)) * 360.0 / 4096); delay(500); }"""
    parts = {"U2": "adafruit-3013", "U3": "as5600"}  # the clock's board has the pull-ups
    nets = {
        "5V": "U1.5V U2.VIN U3.VDD5V", "GND": "U1.GND U2.GND U3.GND", "SDA": "U1.A4 U2.SDA U3.SDA",
        "SCL": "U1.A5 U2.SCL U3.SCL",
    }  # fmt: skip
    turn = {"at": s(0.75), "changes": [{"control": "U3.angle", "value": 270}]}
    out = run(code, parts, nets, length=s(1.2), clock="2026-03-01T12:59:59", moments=[turn],
              before=[{"control": "U3.angle", "value": 45}])  # fmt: skip
    assert out["serial"].split("\r\n")[:3] == ["12:59:59 45.00", "12:59:59 45.00", "13:0:0 270.00"]


@pytest.mark.parametrize("hardware", [True, False])
def test_a_matrix_on_spi(run: Run, hardware: bool) -> None:
    """With SPI.h, or on other pins with shiftOut. Thousands of pulses don't end the run."""
    send = "SPI.transfer(a); SPI.transfer(d);" if hardware else "shiftOut(4, 5, 1, a); shiftOut(4, 5, 1, d);"
    code = f"""#include <SPI.h>
    const int CS_PIN = {10 if hardware else 6};
    void send(byte a, byte d) {{ digitalWrite(CS_PIN, LOW); {send} digitalWrite(CS_PIN, HIGH); }}
    void setup() {{ {"SPI.begin();" if hardware else "pinMode(4, OUTPUT); pinMode(5, OUTPUT);"}
      pinMode(CS_PIN, OUTPUT); digitalWrite(CS_PIN, HIGH);
      send(0x0F, 0); send(9, 0); send(0x0B, 7); send(0x0A, 15);
      for (byte i = 1; i < 9; i++) send(i, 0); send(0x0C, 1); }}
    void loop() {{ for (byte i = 0; i < 8; i++) send(i + 1, millis() < 500 ? 0x80 >> i : 1 << i);
      delay(5); }}"""
    nets = MATRIX_NETS if hardware else {
        **MATRIX_NETS, "DIN": "U1.D4 DS1.DIN", "CLK": "U1.D5 DS1.CLK", "CS": "U1.D6 DS1.CS"
    }  # fmt: skip
    out = run(code, {"DS1": MATRIX}, nets, length=s(1))
    assert out["seconds"] == 1 and out["notes"] == []
    assert out["parts"][0]["message"] == "It answered on SPI."
    assert look(out, 0.4).split("\n") == ["▀▄", "  ▀▄", "    ▀▄", "      ▀▄"]
    assert look(out, 0.9).split("\n") == ["      ▄▀", "    ▄▀", "  ▄▀", "▄▀"]


def test_spi_pins_that_the_hardware_does_not_use(run: Run) -> None:
    code = """#include <SPI.h>
    void setup() { SPI.begin(); } void loop() { SPI.transfer(1); delay(10); }"""
    out = run(code, {"DS1": MATRIX}, {**MATRIX_NETS, "CLK": "U1.D5 DS1.CLK"}, length=s(0.1))
    assert "clock on D13" in out["parts"][0]["message"] and "CLK at D5" in out["parts"][0]["message"]


def test_a_display_beside_a_thermostat(run: Run) -> None:
    """Code whose outputs lead to its own inputs runs step by step, and the bus goes on meanwhile."""
    code = SCAN.replace("Wire.begin();", "Wire.begin(); pinMode(5, OUTPUT);").replace(
        "loop() {",
        "loop() { static bool on = true; int v = analogRead(A1); if (v > 614) on = false;"
        "if (v < 512) on = true; digitalWrite(5, on); static int n; if (n++ % 50) { delay(2); return; }",
    ).replace("delay(100);", "")  # fmt: skip
    nets = {
        "5V": "U1.5V DS1.VCC", "SDA": "U1.A4 DS1.SDA", "SCL": "U1.A5 DS1.SCL", "OUT": "U1.D5 R1.1",
        "SLOW": "R1.2 C1.1 U1.A1", "GND": "U1.GND DS1.GND C1.2",
    }  # fmt: skip
    parts = {"DS1": OLED, "R1": "470 kohm", "C1": "capacitor-ceramic-generic"}
    out = run(code, parts, nets, length=s(0.6), serial_input=[{"at": s(0.3), "text": "x"}])
    assert out["seconds"] == 0.6 and set(out["serial"]) == {"0"}


def test_serial_input(run: Run) -> None:
    code = """void setup() { pinMode(9, OUTPUT); delay(100); Serial.begin(9600); Serial.setTimeout(20); }
    void loop() { if (Serial.available()) {
      String t = Serial.readStringUntil('\\n'); Serial.println("got " + t);
      digitalWrite(9, t == "on"); } }"""
    nets = {"LED": "U1.D9 R1.1", "A": "R1.2 D1.A", "GND": "U1.GND D1.K"}
    parts = {"R1": "220 ohm", "D1": "kingbright-wp7113id"}
    texts = [(0.05, "early"), (0.2, "on\n"), (0.5, "off\n"), (0.6, "25 °C\n")]
    out = run(code, parts, nets, length=s(0.8), serial_input=[{"at": s(t), "text": x} for t, x in texts])
    assert out["serial"] == "got on\r\ngot off\r\ngot 25 °C\r\n"
    assert "5 characters came before" in out["notes"][0]
    t, channels = waves(out)
    lit = [abs(float(np.interp(at, t, channels["I(D1)"]))) > 0.005 for at in (0.15, 0.4, 0.7)]
    assert lit == [False, True, False]
    with pytest.raises(NotFound, match="shows no display"):
        call_tool("firmware_get_display", {"run_id": out["run"]["id"]}, out["ctx"])
    for wrong in ([{"at": s(5), "text": "x"}], [{"at": s(0.1), "text": "x" * 900}] * 3):
        with pytest.raises(ValidationFailed, match="Serial"):
            call_tool("firmware_run", {"ref": "U1", "length": s(1), "serial_input": wrong}, out["ctx"])


def test_eeprom_and_an_unknown_part(run: Run) -> None:
    code = """#include <EEPROM.h>
    #include <Wire.h>
    void setup() { Serial.begin(9600); EEPROM.write(3, 42); Serial.println(EEPROM.read(3)); Wire.begin();
      Wire.beginTransmission(0x40); Serial.println(Wire.endTransmission()); } void loop() {}"""
    nets = {"5V": "U1.5V U2.VS", "GND": "U1.GND U2.GND", "SDA": "U1.A4 U2.SDA", "SCL": "U1.A5 U2.SCL"}
    out = run(code, {"U2": "ina219"}, nets, length=s(0.1))
    assert out["serial"].split() == ["42", "2"]
    assert any("can't imitate U2" in n for n in out["notes"])
    assert any("calls 0x40" in n for n in out["notes"])
    assert json.dumps(out["parts"]) == "[]"
