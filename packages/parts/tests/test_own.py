import math
from pathlib import Path

import pytest
from forge_core.errors import Conflict, NotFound, ValidationFailed
from forge_core.schemas import ComponentCategory, Pin
from forge_core.units import q
from forge_parts import get_part, search_parts
from forge_parts.footprints import footprint_choices, get_footprint
from forge_parts.own import base_of, like, module, remove_own, save_own


@pytest.fixture(autouse=True)
def _settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FORGE_CONFIG_DIR", str(tmp_path))


def test_another_led_has_its_own_voltage() -> None:
    blue = like(get_part("kingbright-wp7113id"), "Blue LED", {"forward_voltage": q("3.1 V")})
    assert blue.id == "kingbright-wp7113id--blue-led" and base_of(blue.id) == "kingbright-wp7113id"
    assert blue.spice and blue.spice.text and blue.spice.name == "FORGE_OWN_BLUE_LED"
    current, slope = (float(x.split("=")[1]) for x in blue.spice.text.split("(")[1].split()[:2])
    volts = slope * 0.025852 * math.log(0.01 / current + 1) + 0.01 * 5
    assert volts == pytest.approx(3.1, abs=0.01)
    save_own(blue, replace=False)
    assert get_part(blue.id).name == "Blue LED"
    assert search_parts("blue led")[0].id == blue.id
    assert footprint_choices(blue.id) == footprint_choices("kingbright-wp7113id") != []
    with pytest.raises(Conflict):
        save_own(blue, replace=False)
    remove_own(blue.id)
    with pytest.raises(NotFound, match="settings of this computer"):
        get_part(blue.id)


def test_numbers_must_be_of_the_right_kind() -> None:
    motor = get_part("pololu-1101")
    with pytest.raises(ValidationFailed, match="has no colour"):
        like(motor, "M", {"colour": "red"})
    with pytest.raises(ValidationFailed, match="stall_torque needs"):
        like(motor, "M", {"stall_torque": q("3 V")})
    with pytest.raises(ValidationFailed, match="diode"):
        like(get_part("kingbright-wp7113id"), "Odd", {"forward_voltage": q("40 V")})
    with pytest.raises(ValidationFailed, match="letters"):
        like(motor, "!!!", {})


def test_what_the_simulation_ignores_is_said() -> None:
    led = like(get_part("kingbright-wp7113id"), "Other", {"max_current": q("20 mA")})
    assert any("max_current only count for the checks" in n for n in led.notes)


def test_a_module_gets_a_labelled_header() -> None:
    pins = [Pin(id="VCC", kind="power_in"), Pin(id="TRIG", kind="input"), Pin(id="GND", kind="ground")]
    numbers = {"supply_current": q("15 mA"), "supply_voltage_max": q("5.5 V")}
    part = save_own(module("Echo 1", ComponentCategory.SENSOR, pins, dict(numbers), ""), replace=False)
    assert part.id == "own--echo-1" and part.spice and part.spice.pin_order == ["VCC", "GND"]
    assert footprint_choices(part.id) == ["header-3", "terminal-3"]
    header = get_footprint(part.id, "header-3")
    assert header and {p.pin for p in header.pads} == {"VCC", "TRIG", "GND"}
    with pytest.raises(ValidationFailed, match="ground"):
        module("X", ComponentCategory.SENSOR, pins[:2], {}, "")
