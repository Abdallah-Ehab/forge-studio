import pytest
from forge_core.schemas import Circuit, PinRef
from forge_core.units import q
from forge_electronics.circuit import add_component, disconnect
from forge_electronics.reference import dc_motor, led_mosfet, pan_tilt, rail, rc, wire
from forge_electronics.validation import validate_circuit


def codes(circuit: Circuit, severity: str = "error") -> set[str]:
    return {i.code for i in validate_circuit(circuit).issues if i.severity == severity}


@pytest.mark.parametrize("build", [rc, led_mosfet, dc_motor, pan_tilt])
def test_good_circuits_have_no_errors(build) -> None:
    report = validate_circuit(build())
    assert [i.message for i in report.issues if i.severity == "error"] == []
    assert report.ok


def test_empty() -> None:
    assert codes(Circuit()) == {"empty_circuit"}


def test_floating_pin() -> None:
    c = led_mosfet()
    disconnect(c, [PinRef(ref="Q1", pin="G")])
    issue = next(i for i in validate_circuit(c).issues if i.code == "floating_pin")
    assert issue.refs == ["Q1"] and issue.severity == "error"


def test_dangling_net() -> None:
    c = rc()
    disconnect(c, [PinRef(ref="C1", pin="1")])
    assert codes(c) == {"dangling_net", "floating_pin"}


def test_missing_ground() -> None:
    c = Circuit()
    add_component(c, "generic-dc-source", "PS1")
    add_component(c, "resistor-generic", "R1")
    wire(c, {"A": "PS1.V+ R1.1", "B": "PS1.V- R1.2"})
    assert codes(c) == {"missing_ground", "ground_pin_off_ground"}


def test_shorted_rail_two_supplies() -> None:
    c = rc()
    add_component(c, "meanwell-gst60a12", "PS2")
    wire(c, {"IN": "PS2.V+", "GND": "PS2.V-"})
    assert "shorted_rail" in codes(c)


def test_shorted_rail_to_ground() -> None:
    c = Circuit()
    add_component(c, "generic-dc-source", "PS1")
    add_component(c, "resistor-generic", "R1")
    wire(c, {"GND": "PS1.V+ PS1.V- R1.1 R1.2"})
    assert codes(c) == {"shorted_rail", "shorted_component"}


def test_inductor_across_a_rail_is_a_short() -> None:
    c = rc()
    add_component(c, "inductor-generic", "L1")
    wire(c, {"IN": "L1.1", "GND": "L1.2"})
    assert codes(c) == {"shorted_rail"}


def test_power_over_budget_through_the_buck() -> None:
    c = pan_tilt()
    ok = {b.source: b for b in validate_circuit(c).power_budget}
    assert ok["U1"].net == "5V"
    stalled = 0.379 + 2.5  # ESP32 plus the servo at stall
    assert ok["U1"].load.m_as("A") == pytest.approx(stalled)
    # The stepper driver at sqrt(2) x 1 A plus 5 mA, and the buck's share referred to 12 V.
    buck_input = stalled * 5 / (12 * 0.8) + 0.005
    assert ok["PS1"].load.m_as("A") == pytest.approx(2**0.5 + 0.005 + buck_input, rel=1e-3)
    next(x for x in c.components if x.ref == "M2").params["stall_current"] = q("3 A")
    issue = next(i for i in validate_circuit(c).issues if i.code == "power_over_budget")
    assert issue.refs == ["U1"]


def test_unknown_loads_are_reported_not_ignored() -> None:
    c = rc()
    add_component(c, "joystick-ky-023", "U2")
    add_component(c, "esp32-devkitc-32e", "U1")
    wire(c, {"IN": "U2.+5V U1.5V", "GND": "U2.GND U1.GND", "SIG": "U1.IO25 U2.SW"})
    assert {"unknown_load", "unverified_part"} <= codes(c, "warning")


def test_smart_servo_counts_its_stall_current_and_supply_range() -> None:
    def powered(volts: str) -> Circuit:
        c = Circuit()
        add_component(
            c, "generic-dc-source", "PS1", params={"output_voltage": q(volts), "max_current": q("3 A")}
        )
        add_component(c, "robotis-xl430-w250-t", "M1")
        wire(c, {"VM": "PS1.V+ M1.VDD", "GND": "PS1.V- M1.GND"})
        return c

    report = validate_circuit(powered("12 V"))
    assert report.ok and report.power_budget[0].load.m_as("A") == pytest.approx(1.4)
    assert "supply_out_of_range" in codes(powered("5 V"))


def test_buck_needs_its_catch_diode() -> None:
    c = pan_tilt()
    disconnect(c, [PinRef(ref="D1", pin="K")])
    assert "missing_catch_diode" in codes(c)


def test_supply_out_of_range_and_rail_mismatch() -> None:
    c = pan_tilt()
    rail(c, "12V", "48 V")
    assert {"supply_out_of_range", "rail_mismatch"} <= codes(c)


def test_logic_level_too_low() -> None:
    c = pan_tilt()
    add_component(c, "pololu-a4988-carrier", "U9")
    wire(c, {"12V": "U9.VMOT", "5V": "U9.VDD", "GND": "U9.GND", "PAN_STEP": "U9.STEP"})
    issue = next(i for i in validate_circuit(c).issues if i.code == "logic_level")
    assert "U9.STEP" in issue.message


def test_split_ground_and_output_conflict() -> None:
    c = dc_motor()
    add_component(c, "drv8871", "U5")
    wire(c, {"VM": "U5.VM", "PGND": "U5.GND U5.PGND", "MA": "U5.OUT1"})
    assert {"split_ground", "output_conflict"} <= codes(c)
