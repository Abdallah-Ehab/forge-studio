"""The live circuit, operated through its tools."""

import base64
import random
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from forge_core import workflow
from forge_core.errors import Conflict, ForgeError, GateLocked, NotFound, ValidationFailed
from forge_core.schemas import Actor, Circuit, Gate, Proposal, ProposalOption, Stage
from forge_core.store import ProjectStore, Workspace
from forge_core.units import q
from forge_electronics.circuit import add_component
from forge_electronics.reference import dc_motor, led_mosfet, wire
from forge_tools import ToolContext, call_tool
from forge_tools.bench import current_bench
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
    assert call(store, "bench_open")["circuit"]["components"] == []  # an empty bench to build on
    assert call(store, "bench_simulate")["unfinished"] == ["Nothing is connected yet."]
    fill(store, button_led())
    assert len(call(store, "bench_open")["circuit"]["components"]) == 4  # nothing of the user's to keep
    call(store, "bench_simulate", changes=[change("SW1.active", True)], duration={"value": 5, "unit": "ms"})
    with pytest.raises(ValidationFailed):
        call(store, "bench_simulate", duration={"value": 2, "unit": "s"})
    with store.edit_circuit() as circuit:
        circuit.nets = [n for n in circuit.nets if n.name != "GND"]
    edit(store, {"op": "rotate", "ref": "D1"})
    fresh = call(store, "bench_open", reset=True)
    assert not fresh["design_changed"] and fresh["controls"][1]["value"] is False
    out = call(store, "bench_simulate")
    assert out["error"] is None and any("no ground" in u for u in out["unfinished"])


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


def edit(store: ProjectStore, *operations: dict[str, Any]) -> dict[str, Any]:
    return call(store, "bench_edit", operations=list(operations))


def nets(out: dict[str, Any]) -> dict[str, set[str]]:
    return {n["name"]: {f"{p['ref']}.{p['pin']}" for p in n["pins"]} for n in out["circuit"]["nets"]}


def led(store: ProjectStore) -> float:
    out = call(store, "bench_simulate")
    assert out["error"] is None
    return level(out, "I(D1)")


def test_a_circuit_built_from_nothing(store: ProjectStore) -> None:
    call(store, "bench_open")
    ohms = {"value": 330, "unit": "ohm"}
    out = edit(
        store,
        {"op": "add", "part_id": "generic-dc-source", "x": 0, "y": 0},
        {"op": "add", "part_id": "resistor-generic", "x": 6, "y": 0, "value": ohms},
        {"op": "add", "part_id": "kingbright-wp7113id", "x": 12, "y": 0},
        {"op": "connect", "a": "PS1.V+", "b": "R1.1"},
        {"op": "connect", "a": "R1.2", "b": "D1.A"},
    )
    assert [c["ref"] for c in out["circuit"]["components"]] == ["PS1", "R1", "D1"]
    half = call(store, "bench_simulate")
    assert half["error"] is None and abs(level(half, "I(D1)")) < 1e-6 and half["unfinished"]
    out = edit(store, {"op": "connect", "a": "D1.K", "b": "PS1.V-"})
    assert nets(out) == {"N1": {"PS1.V+", "R1.1"}, "N2": {"R1.2", "D1.A"}, "GND": {"D1.K", "PS1.V-"}}
    done = call(store, "bench_simulate")
    assert level(done, "I(D1)") == pytest.approx((5 - 1.93) / 330, rel=0.03)
    assert done["problems"] == [] and done["unfinished"] == []
    assert store.load_circuit().components == []


def test_the_parts_list_leaves_no_trace(store: ProjectStore) -> None:
    events = list(store.events.read())
    parts = {p["id"]: p for p in call(store, "bench_parts")["parts"]}
    assert "resistor-generic" in parts and "skf-608" not in parts  # a bearing has no pins
    assert parts["resistor-generic"]["can_simulate"] and not parts["tmc2209-stepstick"]["can_simulate"]
    assert list(store.events.read()) == events


def test_cut_and_reconnect(store: ProjectStore) -> None:
    fill(store, button_led())
    call(store, "bench_open")
    call(store, "bench_simulate", changes=[change("SW1.active", True)])
    assert led(store) > 0.01
    out = edit(store, {"op": "cut", "net": "LED", "pins": ["D1.A"]})
    assert "LED" not in nets(out)
    assert abs(led(store)) < 1e-6
    edit(store, {"op": "connect", "a": "R1.2", "b": "D1.A"})
    assert led(store) > 0.01
    # The supply's side keeps the name, whichever side is named in the cut.
    edit(store, {"op": "add", "part_id": "resistor-generic", "x": 0, "y": 9})
    out = edit(store, {"op": "connect", "a": "R2.1", "b": "PS1.V+"})
    out = edit(store, {"op": "cut", "net": "5V", "pins": ["PS1.V+"]})
    assert "5V" not in nets(out) and {"R2.1", "SW1.1"} in nets(out).values()
    assert store.load_circuit().design_hash() == button_led().design_hash()


def test_ground_goes_on_any_pin(store: ProjectStore) -> None:
    call(store, "bench_open")
    edit(store, *[{"op": "add", "part_id": p, "x": 9 * i, "y": 0} for i, p in enumerate(LOOP)])
    out = edit(store, {"op": "ground", "pin": "PS1.V-"})
    assert nets(out) == {"GND": {"PS1.V-"}}
    edit(store, {"op": "connect", "a": "PS1.V+", "b": "R1.1"}, {"op": "connect", "a": "R1.2", "b": "D1.A"})
    assert abs(led(store)) < 1e-6
    out = edit(store, {"op": "ground", "pin": "D1.K"})  # two symbols are one ground
    assert nets(out)["GND"] == {"PS1.V-", "D1.K"} and led(store) > 1e-5
    out = edit(store, {"op": "cut", "net": "GND", "pins": ["PS1.V-"]})
    assert nets(out)["GND"] == {"D1.K"} and abs(led(store)) < 1e-6
    out = edit(store, {"op": "cut", "net": "GND", "pins": ["D1.K"]})
    assert "GND" not in nets(out)
    # A wire between the two, grounded afterwards, is the same thing.
    out = edit(store, {"op": "ground", "pin": "R1.2"}, {"op": "ground", "pin": "PS1.V-"})
    assert nets(out)["GND"] == {"R1.2", "D1.A", "PS1.V-"}
    out = edit(store, {"op": "undo"}, {"op": "undo"})
    assert "GND" not in nets(out)


LOOP = ["generic-dc-source", "resistor-generic", "kingbright-wp7113id"]


def test_joining_nets_and_a_short_circuit(store: ProjectStore) -> None:
    fill(store, button_led())
    call(store, "bench_open")
    out = edit(store, {"op": "connect", "a": "SW1.2", "b": "PS1.V+"})
    assert nets(out)["5V"] == {"PS1.V+", "SW1.1", "SW1.2", "R1.1"}
    assert led(store) > 0.01  # a wire around the button
    edit(store, {"op": "connect", "a": "PS1.V+", "b": "PS1.V-"})
    short = call(store, "bench_simulate")
    assert short["problems"] and any("short" in p.lower() for p in short["problems"])
    edit(store, {"op": "undo"})
    assert led(store) > 0.01


def test_undo_redo_and_all_or_nothing(store: ProjectStore) -> None:
    fill(store, button_led())
    start = call(store, "bench_open")
    assert not start["can_undo"] and not start["can_redo"]
    assert all(c["position"] for c in start["circuit"]["components"])
    edit(store, {"op": "set_value", "ref": "R1", "value": {"value": 1, "unit": "kohm"}})
    edit(store, {"op": "remove", "ref": "D1"})
    call(store, "bench_simulate", changes=[change("SW1.active", True)])
    back = edit(store, {"op": "undo"})
    assert {c["ref"] for c in back["circuit"]["components"]} == {"PS1", "SW1", "R1", "D1"}
    assert back["controls"][1]["value"] is True  # undoing an edit doesn't move switches
    assert back["can_undo"] and back["can_redo"]
    assert led(store) == pytest.approx(0.0031, rel=0.05)
    first = edit(store, {"op": "undo"}, {"op": "redo"}, {"op": "redo"})
    assert "D1" not in {c["ref"] for c in first["circuit"]["components"]} and not first["can_redo"]
    before = call(store, "bench_open")
    for bad in (
        {"op": "connect", "a": "R1.1", "b": "R1.9"},
        {"op": "remove", "ref": "X9"},
        {"op": "set_value", "ref": "R1", "value": {"value": 0, "unit": "ohm"}},
        {"op": "set_value", "ref": "R1", "value": {"value": 1, "unit": "V"}},
        {"op": "cut", "net": "5V", "pins": ["R1.1"]},
        {"op": "redo"},
    ):
        with pytest.raises(ForgeError):
            edit(store, {"op": "rotate", "ref": "R1"}, bad)
    assert call(store, "bench_open") == before


def test_parts_without_a_model_are_left_out(store: ProjectStore) -> None:
    fill(store, button_led())
    call(store, "bench_open")
    edit(
        store,
        {"op": "add", "part_id": "tmc2209-stepstick", "x": 0, "y": 20},
        {"op": "connect", "a": "U1.GND", "b": "PS1.V-"},
    )
    out = call(store, "bench_simulate", changes=[change("SW1.active", True)])
    assert out["error"] is None and level(out, "I(D1)") > 0.01
    assert any("U1 is left out" in u for u in out["unfinished"])


@pytest.mark.parametrize("seed", range(6))
def test_random_edits_never_break_the_bench(store: ProjectStore, seed: int) -> None:
    """Whatever a person clicks together, there is an answer: a result or a reason in words."""
    rng = random.Random(seed)
    fill(store, rng.choice([button_led, led_mosfet, dc_motor])())
    out = call(store, "bench_open")
    parts = ["resistor-generic", "capacitor-ceramic-generic", "generic-dc-source", "inductor-generic",
             "irlz44n", "pushbutton-generic", "potentiometer-generic", "arduino-uno-r3"]  # fmt: skip
    for _ in range(8):
        pins = [f"{c['ref']}.{p['id']}" for c in out["circuit"]["components"] for p in c["pins"]]
        wires = [n for n in out["circuit"]["nets"] if len(n["pins"]) > 1]
        kind = rng.choice(["add", "connect", "connect", "cut", "remove"])
        if kind == "add":
            op = {
                "op": "add",
                "part_id": rng.choice(parts),
                "x": rng.randint(-20, 20),
                "y": rng.randint(-20, 20),
            }
        elif kind == "connect":
            a, b = rng.sample(pins, 2)
            op = {"op": "connect", "a": a, "b": b}
        elif kind == "cut" and wires:
            net = rng.choice(wires)
            op = {
                "op": "cut",
                "net": net["name"],
                "pins": [f"{net['pins'][0]['ref']}.{net['pins'][0]['pin']}"],
            }
        else:
            op = {"op": "remove", "ref": rng.choice(out["circuit"]["components"])["ref"]}
            if len(out["circuit"]["components"]) < 3:
                continue
        out = edit(store, op)
        result = call(store, "bench_simulate", duration={"value": 5, "unit": "ms"}, frames=True)
        print(op, result["error"])
        assert result["levels"] or result["error"] or result["unfinished"]


def approve_concept(store: ProjectStore) -> None:
    options = [ProposalOption(id=i, title=i) for i in "ab"]
    title = {"id": "p1", "title": "Concept", "gate": Gate.G1, "stage": Stage.CONCEPT}
    p = Proposal(**title, options=options, recommended_option_id="a")  # type: ignore[arg-type]
    workflow.create_proposal(store, p, "agent")
    workflow.request_approval(store, p.id, "agent")
    workflow.decide(store, Gate.G1, "approve", p.id)


def replayed(store: ProjectStore, start: Circuit) -> tuple[dict[str, Any], dict[str, Any]]:
    """The circuit as the browser knows it: `start`, and then only the events."""
    old = start.model_dump(mode="json")
    parts = {c["ref"]: c for c in old["components"]}
    wires = {n["name"]: n for n in old["nets"]}
    for e in store.events.read():
        data = e.data if isinstance(e.data, dict) else e.data.model_dump(mode="json")
        if e.type == "circuit.component_added":
            parts[data["ref"]] = data
        elif e.type == "circuit.component_removed":
            del parts[data["ref"]]
        elif e.type == "circuit.net_connected":
            wires[data["name"]] = data
    return parts, {name: n for name, n in wires.items() if n["pins"]}


def test_the_draft_becomes_the_design(store: ProjectStore) -> None:
    fill(store, button_led())
    call(store, "bench_open")
    call(store, "bench_simulate", changes=[change("SW1.active", True)])
    assert call(store, "bench_open")["changes"] == []  # pressing a button is no redesign
    out = edit(
        store,
        {"op": "remove", "ref": "R1"},
        {"op": "add", "part_id": "resistor-generic", "x": 0, "y": -20, "value": {"value": 1, "unit": "kohm"}},
        {"op": "add", "part_id": "capacitor-ceramic-generic", "x": 9, "y": -20},
        {"op": "connect", "a": "R1.1", "b": "SW1.2"},
        {"op": "connect", "a": "R1.2", "b": "D1.A"},
    )
    changes = out["changes"]
    assert any(c.startswith("R1: value 220") for c in changes) and any("Added C1" in c for c in changes)
    out = call(store, "bench_simulate", changes=[change("PS1.output_voltage", 9)])["bench"]
    assert any(c.startswith("PS1: output voltage") for c in out["changes"])

    design = store.load_circuit()
    with pytest.raises(GateLocked):
        call(store, "bench_apply")
    assert store.load_circuit() == design
    approve_concept(store)
    applied = call(store, "bench_apply")
    assert applied["changes"] == [] and not applied["design_changed"]
    now = store.load_circuit()
    params = {c.ref: c.params for c in now.components}
    assert params["PS1"]["output_voltage"] == q("9 V") and "active" not in params["SW1"]
    assert {c["id"]: c["value"] for c in applied["controls"]}["SW1.active"] is True  # still pressed here
    parts, wires = replayed(store, design)
    seen = now.model_dump(mode="json")
    assert parts == {c["ref"]: c for c in seen["components"]}
    assert wires == {n["name"]: n for n in seen["nets"]}
    assert store.load_project().stage is Stage.ELECTRONICS_DESIGN
    assert "Removed C1" in " ".join(edit(store, {"op": "remove", "ref": "C1"})["changes"])


def test_the_copy_follows_the_design_until_it_is_edited(store: ProjectStore) -> None:
    assert call(store, "bench_open")["circuit"]["components"] == []
    fill(store, button_led())
    out = call(store, "bench_open")
    assert len(out["circuit"]["components"]) == 4 and out["changes"] == [] and not out["design_changed"]
    call(store, "bench_simulate", changes=[change("SW1.active", True)])
    with store.edit_circuit() as c:
        add_component(c, "resistor-generic", "R2")
    out = call(store, "bench_open")
    assert len(out["circuit"]["components"]) == 5 and out["changes"] == []
    assert {c["id"]: c["value"] for c in out["controls"]}["SW1.active"] is True
    with store.edit_circuit() as c:
        add_component(c, "resistor-generic", "R9")
    now = current_bench(store).circuit  # what code and machines run with, also before somebody opens the tab
    assert "R9" in {c.ref for c in now.components}
    with store.edit_circuit() as c:
        c.components = [x for x in c.components if x.ref != "R9"]

    edit(store, {"op": "remove", "ref": "D1"})
    with store.edit_circuit() as c:
        add_component(c, "resistor-generic", "R3")
    out = call(store, "bench_open")
    assert out["design_changed"] and any("Removed R3" in c for c in out["changes"])
    approve_concept(store)
    with pytest.raises(Conflict):
        call(store, "bench_apply")
    assert call(store, "bench_apply", replace_newer=True)["changes"] == []
    assert {c.ref for c in store.load_circuit().components} == {"PS1", "SW1", "R1", "R2"}


def test_a_moved_part_is_a_change(store: ProjectStore) -> None:
    fill(store, button_led())
    call(store, "bench_open")
    assert edit(store, {"op": "move", "ref": "D1", "x": 40, "y": 3})["changes"] == [
        "Moved on the drawing: D1"
    ]
    assert edit(store, {"op": "undo"})["changes"] == []


def test_an_unreadable_draft_is_kept(store: ProjectStore) -> None:
    call(store, "bench_open")
    path = store.root / "electronics" / "bench.json"
    path.write_text(newer := '{"from": "a newer version"}')
    with pytest.raises(ValidationFailed, match="newer version"):
        call(store, "bench_open")
    assert path.read_text() == newer
    call(store, "bench_open", reset=True)
    call(store, "bench_open", reset=True)
    assert [p.read_text() for p in path.parent.glob("bench.unreadable-*.json")] == [newer]


def test_only_the_agents_changes_are_announced(store: ProjectStore) -> None:
    fill(store, button_led())

    def told(actor: Actor, name: str, **args: Any) -> list[dict[str, Any]]:
        since = list(store.events.read())[-1].seq
        call_tool(name, args, ToolContext(Workspace(store.root.parent), store.id, actor=actor))
        return [e.data for e in store.events.read() if e.seq > since and e.type == "draft.changed"]

    add = [
        {"op": "add", "part_id": "resistor-generic", "x": 9, "y": 9, "value": {"value": 1, "unit": "kohm"}},
        {"op": "connect", "a": "R2.1", "b": "SW1.2"},
    ]
    assert told("agent", "bench_open") == []  # only looked at
    assert told("agent", "bench_simulate") == []
    assert told("agent", "bench_edit", operations=add) == [{"refs": ["R2"], "nets": ["ON"]}]
    assert told("agent", "bench_simulate", changes=[change("SW1.active", True)]) == [{"refs": [], "nets": []}]
    assert told("user", "bench_edit", operations=add[:1]) == []
    assert len(told("agent", "bench_open", reset=True)) == 1


@pytest.mark.parametrize("board", ["arduino-uno-r3", "arduino-nano"])
def test_a_first_led_on_a_board_with_its_own_regulator(store: ProjectStore, board: str) -> None:
    c = Circuit()
    add_component(c, "generic-dc-source", "PS1", params={"output_voltage": q("9 V")})
    add_component(c, board, "U1")
    add_component(c, "resistor-generic", "R1", q("220 ohm"))
    add_component(c, "kingbright-wp7113id", "D1")
    wire(c, {"9V": "PS1.V+ U1.VIN", "PIN": "U1.D9 R1.1", "LED": "R1.2 D1.A", "GND": "PS1.V- U1.GND D1.K"})
    fill(store, c)
    call(store, "bench_open")
    for value, amps in (("high", 0.0116), ("off", 0.0), ("high", 0.0116), ("low", 0.0)):
        out = call(store, "bench_simulate", changes=[change("U1.D9", {"level": value})])
        assert out["error"] is None and out["problems"] == []
        assert level(out, "I(D1)") == pytest.approx(amps, abs=2e-4)


def ms(value: float) -> dict[str, Any]:
    return {"value": value, "unit": "ms"}


def samples(out: dict[str, Any], channel: str) -> np.ndarray:
    names = out["frames"][0]["channels"]
    data = np.concatenate([np.frombuffer(base64.b64decode(b["frames"]), "<f4") for b in out["frames"]])
    return data.reshape(-1, len(names))[:, names.index(channel)]


def fading_led(store: ProjectStore) -> None:
    """The LED circuit with 1000 uF behind the button: it fades with 220 ohm."""
    fill(store, button_led())
    call(store, "bench_open")
    edit(
        store,
        {
            "op": "add",
            "part_id": "capacitor-electrolytic-generic",
            "x": 400,
            "y": 300,
            "value": q_(1000, "uF"),
        },
    )
    edit(store, {"op": "connect", "a": "C1.+", "b": "R1.1"}, {"op": "ground", "pin": "C1.-"})


def q_(value: float, unit: str) -> dict[str, Any]:
    return {"value": value, "unit": unit}


def test_playing_several_presses_is_one_story(store: ProjectStore) -> None:
    fading_led(store)
    moments = [
        {"at": ms(100), "changes": [change("SW1.active", True)]},
        {"at": ms(200), "changes": [change("SW1.active", False)]},
        {"at": ms(300), "changes": [change("SW1.active", True)]},
    ]
    out = call(store, "bench_play", moments=moments, length=ms(400))
    volts = samples(out, "V(ON)")
    at = lambda t: volts[int(t / 400 * (len(volts) - 1))]  # noqa: E731
    assert out["error"] is None and at(50) < 1.5 and at(190) == pytest.approx(5, abs=0.1)
    # 95 ms after letting go the capacitor is neither full nor empty: 1.9 + 3.1 * exp(-95 / 220) = 3.9 V.
    assert at(295) == pytest.approx(3.9, abs=0.15) and at(390) == pytest.approx(5, abs=0.1)
    assert next(c for c in out["bench"]["controls"] if c["id"] == "SW1.active")["value"] is True
    # The app asks for the end only, and starts again from the settings of the start.
    before = [change("SW1.active", False)]
    end = call(store, "bench_play", before=before, moments=moments[:2], length=ms(300), start=ms(250))
    part = samples(end, "V(ON)")
    assert part[0] == pytest.approx(at(250), abs=0.03) and part[-1] == pytest.approx(at(299), abs=0.05)
    assert end["frames"][0]["t0"] == 0


def test_switching_the_power_on(store: ProjectStore) -> None:
    fading_led(store)
    call(store, "bench_simulate", changes=[change("SW1.active", True)])
    out = call(store, "bench_play", power_on=ms(10), length=ms(100))
    rail, light = samples(out, "V(5V)"), samples(out, "I(D1)")
    tenth = len(rail) // 10
    assert abs(rail[: tenth - 2]).max() < 0.01 and rail[-1] == pytest.approx(5, abs=0.05)
    assert abs(light[: tenth - 2]).max() < 1e-6 and light[-1] > 0.01
    assert out["bench"]["controls"][0]["value"] == 5  # the draft keeps its voltage


@pytest.mark.parametrize("level_", ["high", "pwm"])
def test_a_motor_starts_with_the_power(store: ProjectStore, level_: str) -> None:
    fill(store, dc_motor())
    call(store, "bench_open")
    pin = [change("U1.IO25", {"level": level_})]
    out = call(store, "bench_play", before=pin, power_on=ms(10), length=ms(100))
    current = samples(out, "I(M1)")
    assert out["error"] is None and abs(current[: len(current) // 10 - 2]).max() < 1e-3
    assert current.max() > 1.5 * current[-len(current) // 10 :].mean() > 0  # it draws more while it starts


def test_a_motor_load_changes_when_it_should(store: ProjectStore) -> None:
    fill(store, dc_motor())
    opened = call(store, "bench_open")
    load = next(c for c in opened["controls"] if c["id"] == "M1.friction_torque")
    high = [change("U1.IO25", {"level": "high"})]
    more = change(load["id"], load["value"] + (load["maximum"] - load["value"]) / 4)
    moments = [{"at": ms(100), "changes": [more]}]
    current = samples(call(store, "bench_play", before=high, moments=moments, length=ms(200)), "I(M1)")
    half = len(current) // 2
    assert np.ptp(current[10 : half - 3]) < 0.01 and current[-1] > current[half - 3] * 1.3


@pytest.mark.parametrize(
    "args",
    [
        {"length": ms(70_000)},
        {"length": ms(10), "start": ms(10)},
        {"length": ms(10), "moments": [{"at": ms(20), "changes": [change("U1.IO25", {"level": "high"})]}]},
        {"length": ms(900), "before": [change("U1.IO25", {"level": "pwm"})]},
        {"length": ms(10), "before": [change("nothing", True)]},
    ],
)
def test_a_play_that_makes_no_sense_changes_nothing(store: ProjectStore, args: dict[str, Any]) -> None:
    fill(store, dc_motor())
    opened = call(store, "bench_open")
    with pytest.raises((ValidationFailed, NotFound)):
        call(store, "bench_play", **args)
    assert call(store, "bench_open") == opened


def test_a_saved_recording_is_kept_but_proves_nothing(store: ProjectStore) -> None:
    fading_led(store)
    moments = [{"at": ms(10), "changes": [change("SW1.active", True)]}]
    run = call(store, "bench_record", title="My try", moments=moments, length=ms(100))["run"]
    saved = store.load_run(run["id"])
    assert saved.title == "My try" and saved.parameters["draft"] is True and saved.status == "completed"
    assert saved.verdict is None and saved.design_hash is None
    events = [e for e in store.events.read() if e.type.startswith("sim.")]
    assert [e.type for e in events][0] == "sim.started" and events[-1].type == "sim.completed"
    # It carries its own circuit, because the draft has a capacitor that the design lacks.
    assert "C1" in [c["ref"] for c in events[0].data["circuit"]["components"]]
    assert not store.load_circuit().components or "C1" not in [c.ref for c in store.load_circuit().components]
    assert call(store, "spice_get_results", run_id=run["id"])["stale"] is True
    proposal = Proposal(
        id="p",
        gate=Gate.G2,
        stage=Stage.ELECTRONICS_SIM,
        title="t",
        summary="s",
        options=[ProposalOption(id="a", title="a")],
        evidence_run_ids=[run["id"]],
    )
    assert workflow.usable_runs(store, proposal) == []


def test_nothing_is_kept_of_a_recording_that_fails(store: ProjectStore) -> None:
    call(store, "bench_open")
    with pytest.raises(ValidationFailed, match="nothing is connected"):
        call(store, "bench_record", title="Empty", length=ms(10))
    assert store.list_runs() == []
