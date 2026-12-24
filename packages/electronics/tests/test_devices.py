"""Whether a circuit connects a part on I2C or SPI well enough to talk to it."""

import pytest
from forge_core.errors import ValidationFailed
from forge_core.schemas import Circuit
from forge_core.units import Quantity, q
from forge_electronics.bench import controls, keep_controls, operate, without_trials
from forge_electronics.circuit import add_component
from forge_electronics.devices import DEVICES, Attached, attached, quiet_pins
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
        named = (device.sda, device.scl, device.din, device.clk, device.cs, device.dout, device.ground)
        assert {*filter(None, named), *device.supplies, *filter(None, [device.address_pin])} <= pins
        assert bool(device.sda) == ("i2c_address" in part.params)
        for r in device.readings:
            value = part.params[r.name]
            assert isinstance(value, Quantity) and r.low <= value.m_as(r.unit) <= r.high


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
