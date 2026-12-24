"""Whether a circuit connects a part on I2C or SPI well enough to talk to it."""

import pytest
from forge_core.errors import ValidationFailed
from forge_core.schemas import Circuit
from forge_core.units import Quantity, q
from forge_electronics.bench import controls, keep_controls, operate, without_trials
from forge_electronics.circuit import add_component
from forge_electronics.devices import DEVICES, KNOBS, SEEN, Attached, Reading, attached, loud_pins, quiet_pins
from forge_electronics.netlist import Analysis, build_netlist
from forge_electronics.reference import wire
from forge_electronics.simulation import simulate
from forge_parts import get_part

PINS = {f"D{n}": n for n in range(14)} | {f"A{n}": 14 + n for n in range(6)}
OLED, SENSOR, MATRIX = "oled-ssd1306-128x64-generic", "adafruit-2652", "led-matrix-max7219-8x8-generic"
GOOD = {"5V": "U1.5V U2.VCC", "GND": "U1.GND U2.GND", "SDA": "U1.A4 U2.SDA", "SCL": "U1.A5 U2.SCL"}


def circuit(nets: dict[str, str], part: str = OLED, **others: str) -> Circuit:
    c = Circuit()
    add_component(c, "arduino-uno-r3", "U1")
    add_component(c, part, "U2")
    for ref, other in others.items():
        ohms = other.endswith("ohm")
        add_component(c, "resistor-generic" if ohms else other, ref, q(other) if ohms else None)
    wire(c, nets)
    return c


def found(c: Circuit) -> Attached:
    return next(a for a in attached(c, "U1", PINS) if a.ref == "U2")


def test_the_table_fits_the_library() -> None:
    for part_id, device in DEVICES.items():
        part = get_part(part_id)
        pins = {p.id for p in part.pins}
        named = (
            device.sda, device.scl, device.din, device.clk, device.cs, device.dout, device.ground,
            device.address_pin,
        )  # fmt: skip
        assert {
            *filter(None, named),
            *device.supplies,
            *device.up,
            *device.levels,
            *device.lines.values(),
            *(pin for pin, _ in device.inputs.values()),
        } <= pins
        assert {*device.outputs} <= {p.id for p in part.pins if p.kind == "output"}
        chip = part.spice and part.spice.name == "forge_chip"
        assert bool(device.outputs) == bool(chip)  # so that they are part of the circuit
        assert {*device.heard, *device.pulled, *(line for group in device.enough for line in group)} <= {
            *device.lines
        }
        assert {*device.settings} <= {*part.params}
        assert bool(device.sda) == ("i2c_address" in part.params)
        for r in device.readings:
            _fits(part.params[r.name], r)
    for part_id, readings in KNOBS.items():
        for r in readings:
            _fits(get_part(part_id).params[r.name], r)
    for part_id, seen in SEEN.items():
        part = get_part(part_id)
        assert {*seen.pins} <= {p.id for p in part.pins}


def _fits(value: object, r: Reading) -> None:
    if r.kind == "slider":
        assert isinstance(value, Quantity) == bool(r.unit)
        assert r.low <= (value.m_as(r.unit) if isinstance(value, Quantity) else float(str(value))) <= r.high
    else:
        assert value == ("" if r.kind == "keys" else False)


SHIFT = {
    "5V": "U1.5V U2.VCC", "GND": "U1.GND U2.GND", "SER": "U1.D11 U2.SER", "CLK": "U1.D13 U2.SRCLK",
    "LATCH": "U1.D10 U2.RCLK",
}  # fmt: skip


def test_the_inputs_of_a_shift_register() -> None:
    a = found(circuit(SHIFT, "sn74hc595n"))
    assert a.problem and "OE isn't connected" in a.problem
    straight = {**SHIFT, "5V": SHIFT["5V"] + " U2.SRCLR", "GND": SHIFT["GND"] + " U2.OE"}
    a = found(circuit(straight, "sn74hc595n"))
    assert (a.problem, a.inputs) == (None, {"oe": (None, False), "mr": (None, True)})
    assert a.pins == {"din": 11, "clk": 13, "cs": 10}
    held = {**SHIFT, "5V": SHIFT["5V"] + " U2.SRCLR R1.1", "OE": "R1.2 U2.OE U1.D6"}
    a = found(circuit(held, "sn74hc595n", R1="10 kohm"))
    assert (a.problem, a.inputs) == (None, {"oe": (6, True), "mr": (None, True)})
    c = circuit(held, "sn74hc595n", R1="10 kohm")
    assert quiet_pins(c, "U1", PINS, attached(c, "U1", PINS)) == {6, 10, 11, 13}


def test_a_good_connection() -> None:
    a = found(circuit(GOOD))
    assert (a.problem, a.address, a.supply) == (None, 0x3C, ("5V", "GND", 3, 5))


@pytest.mark.parametrize(
    ("changed", "says"),
    [
        ({"SDA": "U1.A4 U2.SCL", "SCL": "U1.A5 U2.SDA"}, "swapped"),
        ({"SDA": "U1.D4 U2.SDA"}, "SDA leads to D4, but I2C needs A4"),
        ({"SDA": ""}, "SDA is not connected to U1"),
        ({"5V": ""}, "supply pin VCC isn't connected"),
        ({"GND": "U1.GND R1.1", "OTHER": "U2.GND R1.2"}, "isn't on the same ground"),
        ({"GND": "U1.GND R1.1"}, "GND isn't connected"),
    ],
)
def test_mistakes_are_named(changed: dict[str, str], says: str) -> None:
    nets = {k: v for k, v in {**GOOD, **changed}.items() if v}
    problem = found(circuit(nets, R1="10 kohm")).problem
    assert problem and says in problem


def test_pull_ups_can_be_in_the_circuit_or_in_another_module() -> None:
    nets = {"5V": "U1.5V U2.VDD5V", "GND": "U1.GND U2.GND", "SDA": "U1.A4 U2.SDA", "SCL": "U1.A5 U2.SCL"}
    problem = found(circuit(nets, "as5600")).problem
    assert problem and "SDA and SCL have no pull-up resistor" in problem

    def with_resistors(value: str) -> str | None:
        more = {
            "5V": nets["5V"] + " R1.1 R2.1",
            "SDA": nets["SDA"] + " R1.2",
            "SCL": nets["SCL"] + " R2.2",
        }
        return found(circuit({**nets, **more}, "as5600", R1=value, R2=value)).problem

    assert with_resistors("4.7 kohm") is None
    assert "no pull-up" in (with_resistors("100 kohm") or "")  # too weak
    more = {
        "5V": nets["5V"] + " DS1.VCC", "GND": nets["GND"] + " DS1.GND",
        "SDA": nets["SDA"] + " DS1.SDA", "SCL": nets["SCL"] + " DS1.SCL",
    }  # fmt: skip
    assert found(circuit({**nets, **more}, "as5600", DS1=OLED)).problem is None


def test_small_resistors_in_the_wires_do_no_harm() -> None:
    nets = {**GOOD, "SDA": "U1.A4 R1.1", "X": "R1.2 U2.SDA"}
    assert found(circuit(nets, R1="330 ohm")).problem is None
    assert found(circuit(nets, R1="100 kohm")).problem


def test_addresses() -> None:
    nets = {"5V": "U1.5V U2.VIN", "GND": "U1.GND U2.GND", "SDA": "U1.A4 U2.SDI", "SCL": "U1.A5 U2.SCK"}
    assert found(circuit(nets, SENSOR)).address == 0x77
    assert found(circuit({**nets, "GND": "U1.GND U2.GND U2.SDO"}, SENSOR)).address == 0x76
    assert "turns I2C off" in (found(circuit({**nets, "GND": "U1.GND U2.GND U2.CS"}, SENSOR)).problem or "")
    c = circuit(GOOD)
    c.components[1].params["i2c_address"] = "0x3D"
    assert found(c).address == 0x3D
    c.components[1].params["i2c_address"] = "sixty"
    with pytest.raises(ValidationFailed, match="i2c_address"):
        found(c)


def test_spi_parts_in_a_row_and_their_quiet_pins() -> None:
    nets = {
        "5V": "U1.5V U2.VCC U3.VCC", "GND": "U1.GND U2.GND U3.GND D1.K", "DIN": "U1.D11 U2.DIN",
        "CLK": "U1.D13 U2.CLK U3.CLK R1.1", "LED": "R1.2 D1.A", "CS": "U1.D10 U2.CS U3.CS",
        "NEXT": "U2.DOUT U3.DIN",
    }  # fmt: skip
    c = circuit(nets, MATRIX, U3=MATRIX, R1="220 ohm", D1="kingbright-wp7113id")
    first, second = attached(c, "U1", PINS)
    assert (first.pins, first.after, first.problem) == ({"din": 11, "clk": 13, "cs": 10}, None, None)
    assert (second.pins, second.after, second.problem) == ({"clk": 13, "cs": 10}, "U2", None)
    assert quiet_pins(c, "U1", PINS, [first, second]) == {10, 11}  # an LED hangs on the clock
    c.nets = [n for n in c.nets if n.name != "CS"]
    assert "CS leads to no pin of U1" in (found(c).problem or "")


def test_a_module_pulls_the_bus_up_and_takes_its_current() -> None:
    c = circuit(GOOD)
    waves = simulate(c, analysis := Analysis(stop_time=q("1 ms")), build_netlist(c, analysis))
    assert waves.channels["V(SDA)"][-1] == pytest.approx(5, abs=0.01)
    assert waves.channels["I(U2.VCC)"][-1] == pytest.approx(0.02, rel=0.01)


def test_sensors_have_a_control_for_each_thing_they_measure() -> None:
    nets = {"5V": "U1.5V U2.VIN", "GND": "U1.GND U2.GND"}
    design = circuit(nets, SENSOR)
    c = design.model_copy(deep=True)
    found = {x.id: x for x in controls(c, {})}
    assert {"U2.temperature", "U2.humidity", "U2.pressure"} <= found.keys()
    assert (found["U2.temperature"].value, found["U2.temperature"].unit) == (25, "degC")
    assert all(found[i].reading for i in ("U2.temperature", "U2.humidity", "U2.pressure"))
    operate(c, {}, "U2.temperature", -5.5)
    operate(c, {}, "U2.humidity", 80)
    with pytest.raises(ValidationFailed, match="from -40 to 85 degC"):
        operate(c, {}, "U2.temperature", 90)
    other = design.model_copy(deep=True)
    keep_controls(other, c)
    assert other.components[1].params == c.components[1].params
    assert without_trials(c, design) == design  # weather is no change of the design


# --- Signals of their own ---


def test_a_distance_sensor_and_its_mistakes() -> None:
    nets = {"5V": "U1.5V U2.VCC", "GND": "U1.GND U2.GND", "T": "U1.D9 U2.TRIG", "E": "U1.D10 U2.ECHO"}
    a = found(circuit(nets, "hc-sr04"))
    assert (a.problem, a.pins, a.held) == (None, {"trig": 9, "echo": 10}, set())
    assert quiet_pins(circuit(nets, "hc-sr04"), "U1", PINS, [a]) == {9, 10}
    problem = found(circuit({**nets, "E": "U2.ECHO"}, "hc-sr04")).problem
    assert problem == "Its ECHO leads to no pin of U1."
    assert "isn't connected" in (
        found(circuit({k: v for k, v in nets.items() if k != "5V"}, "hc-sr04")).problem or ""
    )


def test_one_wire_needs_a_resistor() -> None:
    nets = {"5V": "U1.5V U2.VDD R1.1", "GND": "U1.GND U2.GND", "D": "U1.D2 U2.DQ R1.2"}
    a = found(circuit(nets, "ds18b20", R1="4.7 kohm"))
    assert (a.problem, a.held) == (None, {"dq"})
    assert "no pull-up" in (
        found(circuit({**nets, "D": "U1.D2 U2.DQ"}, "ds18b20", R1="4.7 kohm")).problem or ""
    )
    module = {"5V": "U1.5V U2.VCC", "GND": "U1.GND U2.GND", "D": "U1.D2 U2.DATA"}
    assert found(circuit(module, "dht11-module-generic")).problem is None  # it has its own
    assert "DATA has no pull-up" in (found(circuit(module, "dht22-am2302")).problem or "")


def test_keypad_and_encoder_may_have_open_wires() -> None:
    few = {"A": "U1.D2 U2.R1", "B": "U1.D3 U2.C1", "C": "U1.D4 U2.C2", "GND": "U1.GND"}
    assert found(circuit(few, "keypad-4x4")).problem is None
    assert "C1 leads to no pin" in (
        found(circuit({"A": "U1.D2 U2.R1", "GND": "U1.GND"}, "keypad-4x4")).problem or ""
    )
    a = found(
        circuit({"5V": "U1.5V U2.+5V", "GND": "U1.GND U2.GND", "S": "U1.D4 U2.SW"}, "rotary-encoder-ky-040")
    )
    assert (a.problem, a.pins) == (None, {"sw": 4})


def test_strips_in_a_row() -> None:
    strip = "ws2812b-strip-8"
    nets = {
        "5V": "U1.5V U2.5V U3.5V", "GND": "U1.GND U2.GND U3.GND", "D": "U1.D6 R1.1", "D2": "R1.2 U2.DIN",
        "NEXT": "U2.DOUT U3.DIN",
    }  # fmt: skip
    c = circuit(nets, strip, U3=strip, R1="330 ohm")
    c.components[2].params["pixels"] = 4
    first, second = attached(c, "U1", PINS)
    assert (first.pins, first.after, first.settings) == ({"din": 6}, None, {"pixels": 8})
    assert (second.pins, second.after, second.problem, second.settings) == ({}, "U2", None, {"pixels": 4})


def test_a_buzzer_at_a_pin_or_behind_a_transistor() -> None:
    buzzer = "buzzer-passive-cem-1203"
    direct = circuit({"A": "U1.D8 R1.1", "B": "R1.2 U2.+", "GND": "U1.GND U2.-"}, buzzer, R1="100 ohm")
    a = found(direct)
    assert (a.problem, a.pins, loud_pins([a])) == (None, {"in": 8}, {8})
    assert quiet_pins(direct, "U1", PINS, [a]) == {8}
    nets = {
        "5V": "U1.5V U2.+", "A": "U1.D8 R1.1", "B": "R1.2 Q1.B", "C": "Q1.C U2.-", "GND": "U1.GND Q1.E",
    }  # fmt: skip
    loud = circuit(nets, buzzer, R1="1 kohm", Q1="pn2222a")
    a = found(loud)
    assert (a.problem, a.pins) == (None, {"in": 8}) and quiet_pins(loud, "U1", PINS, [a]) == set()
    assert "No pin of U1" in (
        found(circuit({"5V": "U1.5V U2.+", "GND": "U1.GND U2.-"}, buzzer)).problem or ""
    )


def test_address_pins_that_raise_it() -> None:
    nets = {
        "5V": "U1.5V U2.VCC U2.A0 U2.A2 U2.WP R1.1 R2.1", "GND": "U1.GND U2.GND U2.A1",
        "SDA": "U1.A4 U2.SDA R1.2",
        "SCL": "U1.A5 U2.SCL R2.2",
    }  # fmt: skip
    a = found(circuit(nets, "at24c32", R1="4.7 kohm", R2="4.7 kohm"))
    assert (a.address, a.problem, a.settings) == (0x55, None, {"WP": True})
