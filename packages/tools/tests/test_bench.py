"""The live circuit, operated through its tools."""

import base64
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from forge_core.errors import NotFound, ValidationFailed
from forge_core.schemas import Circuit
from forge_core.store import ProjectStore, Workspace
from forge_core.units import q
from forge_electronics.circuit import add_component
from forge_electronics.reference import dc_motor, led_mosfet, wire
from forge_tools import ToolContext, call_tool
from forge_tools.registry import get_tool


@pytest.fixture
def store(tmp_path: Path) -> ProjectStore:
    return Workspace(tmp_path / "projects").create("Bench")


def fill(store: ProjectStore, circuit: Circuit) -> None:
    with store.edit_circuit() as target:
        target.components, target.nets, target.rails = circuit.components, circuit.nets, circuit.rails


def call(store: ProjectStore, name: str, **args: Any) -> dict[str, Any]:
    return call_tool(name, args, ToolContext(Workspace(store.root.parent), store.id, actor="user"))


def button_led() -> Circuit:
    """5 V, a button, 220 ohm and an LED, with a capacitor behind the button."""
    c = Circuit()
    add_component(c, "generic-dc-source", "PS1")
    add_component(c, "pushbutton-generic", "SW1")
    add_component(c, "resistor-generic", "R1", q("220 ohm"))
    add_component(c, "kingbright-wp7113id", "D1")
    wire(c, {"5V": "PS1.V+ SW1.1", "ON": "SW1.2 R1.1", "LED": "R1.2 D1.A", "GND": "PS1.V- D1.K"})
    return c


def level(out: dict[str, Any], channel: str) -> float:
    return next(x["final"]["value"] for x in out["levels"] if x["channel"] == channel)


def change(control: str, value: Any) -> dict[str, Any]:
    return {"control": control, "value": value}


def test_a_button_lights_the_led_and_nothing_else_changes(store: ProjectStore) -> None:
    fill(store, button_led())
    design, events = store.load_circuit(), list(store.events.read())
    opened = call(store, "bench_open")
    assert {c["id"]: c["kind"] for c in opened["controls"]} == {
        "PS1.output_voltage": "slider",
        "SW1.active": "button",
    }
    dark = call(store, "bench_simulate")
    assert abs(level(dark, "I(D1)")) < 1e-6 and dark["changed_at"] is None and dark["frames"] == []
    lit = call(store, "bench_simulate", changes=[change("SW1.active", True)], frames=True)
    assert level(lit, "I(D1)") == pytest.approx(0.0138, rel=0.03)  # (5 V - 1.95 V) / 220 ohm
    assert lit["error"] is None and lit["frames"][0]["channels"]
    assert call(store, "bench_open")["controls"][1]["value"] is True  # it stays pressed
    assert store.load_circuit() == design and list(store.events.read()) == events
    assert get_tool("bench_simulate").read_only


def test_the_change_happens_during_the_run(store: ProjectStore) -> None:
    fill(store, button_led())
    call(store, "bench_open")
    out = call(store, "bench_simulate", changes=[change("SW1.active", True)], frames=True)
    names = out["frames"][0]["channels"]
    data = np.concatenate([np.frombuffer(base64.b64decode(b["frames"]), "<f4") for b in out["frames"]])
    current = data.reshape(-1, len(names))[:, names.index("I(D1)")]
    tenth = len(current) // 10
    assert abs(current[: tenth - 2]).max() < 1e-6 and current[tenth + 5 :].min() > 0.01


def live(store: ProjectStore, control: str, value: Any, channel: str) -> tuple[float, float]:
    """The channel just before the control moves, and at the end."""
    out = call(store, "bench_simulate", changes=[change(control, value)], frames=True)
    assert out["error"] is None
    names = out["frames"][0]["channels"]
    data = np.concatenate([np.frombuffer(base64.b64decode(b["frames"]), "<f4") for b in out["frames"]])
    samples = data.reshape(-1, len(names))[:, names.index(channel)]
    return float(samples[len(samples) // 20]), float(samples[-1])


@pytest.mark.parametrize(
    ("part", "wires", "control", "low", "high", "at_low", "at_high"),
    [
        ("pushbutton-generic", "X1.1|X1.2", "X1.active", False, True, 0, 5),
        ("omron-ss-5gl", "X1.COM|X1.NO", "X1.active", False, True, 0, 5),
        ("omron-ss-5gl", "X1.COM|X1.NC", "X1.active", False, True, 5, 0),
        ("potentiometer-generic", "X1.2|X1.W", "X1.position", 0.2, 0.8, 1.0, 4.0),
        ("drv5023bi", "", "X1.active", False, True, 5, 0),
        ("", "", "PS1.output_voltage", 1.0, 5.0, 1.0, 5.0),
    ],
)
def test_every_control_works_in_both_directions(
    store: ProjectStore,
    part: str,
    wires: str,
    control: str,
    low: Any,
    high: Any,
    at_low: float,
    at_high: float,
) -> None:
    c = Circuit()
    add_component(c, "generic-dc-source", "PS1")
    add_component(c, "resistor-generic", "R1", q("1 Mohm"))
    if part:
        add_component(c, part, "X1")
    if part == "potentiometer-generic":  # position 0 is at pin 1
        wire(c, {"5V": "PS1.V+ X1.2", "OUT": "X1.W R1.1", "GND": "PS1.V- X1.1 R1.2"})
    elif part == "drv5023bi":  # pulls its output down
        c.components[1].value = q("10 kohm")
        wire(c, {"5V": "PS1.V+ X1.VCC R1.1", "OUT": "X1.OUT R1.2", "GND": "PS1.V- X1.GND"})
    elif part:
        c.components[1].value = q("1 kohm")
        source, out = wires.split("|")
        wire(c, {"5V": f"PS1.V+ {source}", "OUT": f"{out} R1.1", "GND": "PS1.V- R1.2"})
    else:
        wire(c, {"OUT": "PS1.V+ R1.1", "GND": "PS1.V- R1.2"})
    fill(store, c)
    call(store, "bench_open")
    live(store, control, high, "V(OUT)")
    for value, before, after in ((low, at_high, at_low), (high, at_low, at_high), (low, at_high, at_low)):
        assert live(store, control, value, "V(OUT)") == pytest.approx((before, after), abs=0.06)


def test_too_much_voltage_is_named(store: ProjectStore) -> None:
    fill(store, button_led())
    call(store, "bench_open")
    fine = call(store, "bench_simulate", changes=[change("SW1.active", True)])
    assert not any("D1" in p for p in fine["problems"])
    out = call(store, "bench_simulate", changes=[change("PS1.output_voltage", 12)])
    assert level(out, "V(5V)") == pytest.approx(12, rel=0.01)
    assert any("D1 current" in p and "where the limit is" in p for p in out["problems"])


def test_potentiometer_and_limits(store: ProjectStore) -> None:
    c = Circuit()
    add_component(c, "generic-dc-source", "PS1")
    add_component(c, "potentiometer-generic", "RV1")
    add_component(c, "resistor-generic", "R1", q("1 Mohm"))
    wire(c, {"5V": "PS1.V+ RV1.1", "OUT": "RV1.W R1.1", "GND": "PS1.V- RV1.2 R1.2"})
    fill(store, c)
    call(store, "bench_open")
    for position, volts in ((0.25, 3.75), (0.8, 1.0)):
        out = call(store, "bench_simulate", changes=[change("RV1.position", position)])
        assert level(out, "V(OUT)") == pytest.approx(volts, rel=0.01)
    for bad in (change("RV1.position", 2), change("RV1.position", True), change("PS1.output_voltage", -1)):
        with pytest.raises(ValidationFailed):
            call(store, "bench_simulate", changes=[bad])
    with pytest.raises(NotFound, match="no control"):
        call(store, "bench_simulate", changes=[change("X1.active", True)])


def test_pins_and_motor(store: ProjectStore) -> None:
    fill(store, led_mosfet())
    call(store, "bench_open")
    assert abs(level(call(store, "bench_simulate"), "I(D1)")) < 1e-5
    for setting, lit in (("high", True), ("low", False), ("pwm", True)):
        out = call(store, "bench_simulate", changes=[change("U1.IO25", {"level": setting})])
        peak = next(x["peak"]["value"] for x in out["levels"] if x["channel"] == "I(D1)")
        assert out["error"] is None and (peak > 0.005) is (lit or setting == "low")
        if setting == "low":  # on until the change, off after it
            assert abs(level(out, "I(D1)")) < 1e-5

    call(store, "bench_open", reset=True)
    late = call(store, "bench_simulate", changes=[change("U1.IO25", {"level": "pwm"})], frames=True)
    names = late["frames"][0]["channels"]
    data = np.concatenate([np.frombuffer(base64.b64decode(b["frames"]), "<f4") for b in late["frames"]])
    current = data.reshape(-1, len(names))[:, names.index("I(D1)")]
    assert abs(current[: len(current) // 10 - 2]).max() < 1e-5  # an input until the change

    fill(store, dc_motor())
    ids = {c["id"] for c in call(store, "bench_open", reset=True)["controls"]}
    assert any(i.endswith(".friction_torque") for i in ids)


def test_reset_stale_and_unfinished(store: ProjectStore) -> None:
    with pytest.raises(NotFound):
        call(store, "bench_simulate")
    with pytest.raises(ValidationFailed, match="no circuit"):
        call(store, "bench_open")
    fill(store, button_led())
    call(store, "bench_open")
    call(store, "bench_simulate", changes=[change("SW1.active", True)], duration={"value": 5, "unit": "ms"})
    with pytest.raises(ValidationFailed):
        call(store, "bench_simulate", duration={"value": 2, "unit": "s"})
    with store.edit_circuit() as circuit:
        circuit.nets = [n for n in circuit.nets if n.name != "GND"]
    assert call(store, "bench_open")["design_changed"]
    fresh = call(store, "bench_open", reset=True)
    assert not fresh["design_changed"] and fresh["controls"][1]["value"] is False
    out = call(store, "bench_simulate")
    assert out["error"] and out["problems"] and out["levels"] == []


@pytest.mark.parametrize("old", ["off", "low", "high", "pwm"])
@pytest.mark.parametrize("new", ["off", "low", "high", "pwm"])
def test_a_motor_goes_from_its_old_state_to_the_new_one(store: ProjectStore, old: str, new: str) -> None:
    if old == new:
        return
    fill(store, dc_motor())
    call(store, "bench_open")
    pin, running = "U1.IO25", {"off": 0.0, "low": 0.0, "high": 0.1, "pwm": 0.1}
    if old != "off":
        call(store, "bench_simulate", changes=[change(pin, {"level": old})])
    length = {"value": 200, "unit": "ms"}
    out = call(store, "bench_simulate", changes=[change(pin, {"level": new})], duration=length, frames=True)
    assert out["error"] is None
    names = out["frames"][0]["channels"]
    data = np.concatenate([np.frombuffer(base64.b64decode(b["frames"]), "<f4") for b in out["frames"]])
    current = data.reshape(-1, len(names))[:, names.index("I(M1)")]
    tenth = len(current) // 10
    # Before the change the motor runs steadily or not at all: no starting current of 0.2 A and more.
    assert current[: tenth - 2].mean() == pytest.approx(running[old], abs=0.03)
    assert current[-tenth:].mean() == pytest.approx(running[new], abs=0.03)
    assert len(out["frames"]) and out["frames"][0]["t0"] == 0


def test_a_low_supply_is_not_called_a_limit(store: ProjectStore) -> None:
    fill(store, dc_motor())
    call(store, "bench_open")
    out = call(store, "bench_simulate", changes=[change("PS1.output_voltage", 3)])
    rail = next(p for p in out["problems"] if p.startswith("VM rail"))
    assert "but the design needs 6 V" in rail and "limit" not in rail
