import pytest
from forge_core.errors import Conflict, NotFound, ValidationFailed
from forge_core.schemas import Circuit, PinRef
from forge_core.units import q
from forge_electronics.circuit import add_component, bridge_of, connect, disconnect, net_of, remove_component
from forge_electronics.reference import rc


def test_the_other_input_and_the_outputs_of_a_bridge() -> None:
    for pin, partner, outputs in (
        ("IN1", "IN2", ("OUT1", "OUT2")), ("IN4", "IN3", ("OUT3", "OUT4")),
        ("AIN2", "AIN1", ("AOUT1", "AOUT2")), ("B-IA", "B-IB", ("B-OA", "B-OB")),
    ):  # fmt: skip
        assert bridge_of(pin) == (partner, outputs)
    assert bridge_of("ENA") is bridge_of("SLP") is None


def test_refs_are_assigned_by_kind() -> None:
    c = Circuit()
    parts = ["resistor-generic", "resistor-generic", "capacitor-ceramic-generic", "1n4007", "irlz44n"]
    parts += ["esp32-devkitc-32e", "ams1117-3.3", "pololu-1101", "meanwell-gst60a12"]
    assert [add_component(c, p).ref for p in parts] == ["R1", "R2", "C1", "D1", "Q1", "U1", "U2", "M1", "PS1"]


def test_add_rejects_bad_input() -> None:
    c = rc()
    with pytest.raises(Conflict):
        add_component(c, "resistor-generic", "r1")
    with pytest.raises(NotFound):
        add_component(c, "no-such-part")
    with pytest.raises(ValidationFailed):
        add_component(c, "resistor-generic", value=q("1 V"))
    with pytest.raises(ValidationFailed):
        add_component(c, "resistor-generic", value=4700)
    with pytest.raises(ValidationFailed):
        add_component(c, "irlz44n", value=q("1 ohm"))
    with pytest.raises(ValidationFailed):
        add_component(c, "resistor-generic", "R.9")
    with pytest.raises(ValidationFailed, match="no electrical pins"):
        add_component(c, "skf-608")


def test_connect_never_moves_a_pin_silently() -> None:
    c = rc()
    with pytest.raises(Conflict):
        connect(c, "GND", [PinRef(ref="R1", pin="2")])
    with pytest.raises(NotFound):
        connect(c, "OUT", [PinRef(ref="R1", pin="9")])
    with pytest.raises(Conflict):
        connect(c, "out", [])
    connect(c, "OUT", [PinRef(ref="R1", pin="2")])
    assert len(next(n for n in c.nets if n.name == "OUT").pins) == 2


def test_disconnect_and_remove_clean_up() -> None:
    c = rc()
    disconnect(c, [PinRef(ref="R1", pin="1")])
    assert net_of(c, "R1", "1") is None
    remove_component(c, "PS1")
    assert "IN" not in {n.name for n in c.nets}
    assert c.rails == []
    Circuit.model_validate(c.model_dump())


@pytest.mark.parametrize(
    ("part_id", "ref"),
    [
        ("buzzer-passive-cem-1203", "BZ1"), ("relay-songle-srd-05vdc", "K1"), ("battery-9v-block", "BT1"),
        ("photoresistor-gl5528", "R1"), ("kingbright-wp154a4", "D1"), ("lcd-1602-i2c", "DS1"),
        ("kingbright-wp7113id", "D1"), ("ams1117-5.0", "U1"),
    ],
)  # fmt: skip
def test_new_parts_get_the_letters_that_people_know(part_id: str, ref: str) -> None:
    assert add_component(Circuit(), part_id).ref == ref
