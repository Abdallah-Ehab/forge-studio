"""Arduino code that runs together with its circuit."""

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
from forge_electronics.simulation import load_waveforms, time_mean
from forge_tools import ToolContext, call_tool
from forge_tools.coderuns import RUNNER

pytestmark = pytest.mark.skipif(
    not shutil.which("arduino-cli")
    or not (Path.home() / ".arduino15/packages/arduino/hardware/avr").is_dir()
    or not (RUNNER.parents[1] / "node_modules/avr8js").exists(),
    reason="arduino-cli with arduino:avr, or avr8js, isn't installed",
)
Call = Callable[..., dict[str, Any]]


@pytest.fixture
def store(tmp_path: Path) -> ProjectStore:
    """An LED on D9, a button from D2 to ground without a resistor, a knob on A0, a filter from D5 to A1."""
    store = Workspace(tmp_path / "projects").create("Run")
    with store.edit_circuit() as circuit:
        add_component(circuit, "arduino-uno-r3", "U1")
        add_component(circuit, "resistor-generic", "R1", q("220 ohm"))
        add_component(circuit, "kingbright-wp7113id", "D1")
        add_component(circuit, "pushbutton-generic", "SW1")
        add_component(circuit, "potentiometer-generic", "RV1", q("10 kohm"))
        add_component(circuit, "resistor-generic", "R2", q("10 kohm"))
        add_component(circuit, "capacitor-ceramic-generic", "C1", q("10 uF"))
        nets = {
            "LED": "U1.D9 R1.1", "A": "R1.2 D1.A", "BTN": "U1.D2 SW1.1", "5V": "U1.5V RV1.1",
            "KNOB": "U1.A0 RV1.W", "OUT": "U1.D5 R2.1", "SLOW": "R2.2 C1.1 U1.A1",
            "GND": "U1.GND D1.K SW1.2 RV1.2 C1.2",
        }  # fmt: skip
        for name, pins in nets.items():
            connect(circuit, name, [PinRef(ref=r, pin=p) for r, p in (x.split(".") for x in pins.split())])
    return store


@pytest.fixture
def run(store: ProjectStore) -> Call:
    def go(code: str, **args: Any) -> dict[str, Any]:
        ctx = ToolContext(Workspace(store.root.parent), store.id, actor="agent")
        old = call_tool("firmware_get", {"ref": "U1"}, ctx)["boards"][0]["revision"]
        call_tool("firmware_set", {"ref": "U1", "code": code, "revision": old}, ctx)
        return call_tool("firmware_run", {"ref": "U1", **args}, ctx)

    return go


def s(value: float) -> dict[str, Any]:
    return {"value": value, "unit": "s"}


def press(at: float, on: bool) -> dict[str, Any]:
    return {"at": s(at), "changes": [{"control": "SW1.active", "value": on}]}


def test_blinking_reaches_the_light(store: ProjectStore, run: Call) -> None:
    code = """void setup() { pinMode(9, OUTPUT); Serial.begin(9600); Serial.println("hello"); }
    void loop() { digitalWrite(9, HIGH); delay(200); digitalWrite(9, LOW); delay(300); }"""
    out = run(code, length=s(1))
    assert out["settled"] and out["serial"] == "hello\r\n" and out["notes"] == []
    assert out["run"]["parameters"]["draft"] is True and out["run"]["design_hash"] is None
    t, waves = load_waveforms(store.resolve(out["run"]["results_ref"]))
    lit = [abs(float(np.interp(at, t, waves["I(D1)"]))) > 0.005 for at in (0.1, 0.35, 0.6, 0.85)]
    assert lit == [True, False, True, False]
    assert not (store.root / "electronics" / "bench.json").exists()  # it makes no draft


def test_a_button_with_the_pull_up_of_the_chip(store: ProjectStore, run: Call) -> None:
    code = """void setup() { pinMode(2, INPUT_PULLUP); pinMode(9, OUTPUT); }
    void loop() { digitalWrite(9, digitalRead(2) == LOW); }"""
    out = run(code, length=s(1), moments=[press(0.3, True), press(0.6, False)])
    assert out["settled"]
    t, waves = load_waveforms(store.resolve(out["run"]["results_ref"]))
    for at, button, light in ((0.2, 5, False), (0.45, 0, True), (0.8, 5, False)):
        assert float(np.interp(at, t, waves["V(BTN)"])) == pytest.approx(button, abs=0.1)
        assert (abs(float(np.interp(at, t, waves["I(D1)"]))) > 0.005) is light


def test_a_knob_is_read(run: Call) -> None:
    code = """void setup() { Serial.begin(115200); }
    void loop() { Serial.println(analogRead(A0)); delay(100); }"""
    turn = {"at": s(0.25), "changes": [{"control": "RV1.position", "value": 0.75}]}
    out = run(code, length=s(0.5), moments=[turn])
    said = [int(x) for x in out["serial"].split()]
    assert out["settled"] and len(said) == 5
    assert said[0] == pytest.approx(512, abs=8) and abs(said[-1] - 512) == pytest.approx(256, abs=8)


def test_dimming(store: ProjectStore, run: Call) -> None:
    out = run("void setup() { analogWrite(9, 64); }\nvoid loop() {}", length=s(0.5))
    t, waves = load_waveforms(store.resolve(out["run"]["results_ref"]))
    late = t > 0.1
    on = (waves["V(LED)"][late] > 2.5).astype(float)
    assert time_mean(t[late], on) == pytest.approx(64 / 255, rel=0.03)


def test_code_that_waits_for_its_own_signal(run: Call) -> None:
    """The capacitor charges through D5, and the code waits for it: what it reads depends on what it does."""
    code = """void setup() { pinMode(5, OUTPUT); Serial.begin(115200); digitalWrite(5, HIGH);
      unsigned long from = millis(); while (analogRead(A1) < 647) {} Serial.print(millis() - from); }
    void loop() {}"""
    out = run(code, length=s(0.5))
    assert out["settled"] and int(out["serial"]) == pytest.approx(100, abs=4)  # 63 % after R times C


def test_a_thermostat(store: ProjectStore, run: Call) -> None:
    """Switching off at 3 V and on at 2.5 V: each reaction changes what the code reads next."""
    code = """bool on = true; int switched = 0; bool said = false;
    void setup() { pinMode(5, OUTPUT); Serial.begin(115200); }
    void loop() {
      int v = analogRead(A1);
      if (on && v > 614) { on = false; switched++; }
      if (!on && v < 512) { on = true; switched++; }
      digitalWrite(5, on);
      if (!said && millis() >= 368) { said = true; Serial.print(switched); }
    }"""
    out = run(code, length=s(0.4))
    assert out["settled"] and out["notes"] == []
    # With R times C = 100 ms and readings of 1/1024: 91.8 ms up to 3 V, then 18.3 ms down and 22.5 ms up.
    # So switch 14 comes at 355 ms and switch 15 at 377 ms, or up to 3 ms later because reading takes time.
    assert int(out["serial"]) == 14
    t, waves = load_waveforms(store.resolve(out["run"]["results_ref"]))
    slow = waves["V(SLOW)"][t > 0.1]
    assert slow.min() == pytest.approx(2.5, abs=0.03) and slow.max() == pytest.approx(3, abs=0.03)


def test_very_fast_code_gets_a_shorter_run(run: Call) -> None:
    out = run("void setup() { pinMode(9, OUTPUT); }\nvoid loop() { digitalWrite(9, !digitalRead(9)); }")
    assert out["seconds"] < 0.1 and "stops there" in out["notes"][0]


def test_what_cant_run_is_explained(run: Call, store: ProjectStore) -> None:
    empty = "void setup() {}\nvoid loop() {}"
    with pytest.raises(ValidationFailed, match="mistakes"):
        run("void setup() { nothing(); }\nvoid loop() {}")
    own = {"at": s(0.1), "changes": [{"control": "U1.D9", "value": {"level": "high"}}]}
    with pytest.raises(ValidationFailed, match="the code decides"):
        run(empty, moments=[own])
    with pytest.raises(ValidationFailed, match="at most|between"):
        run(empty, length=s(100))
    with store.edit_circuit() as circuit:
        circuit.nets = []
    with pytest.raises(NotFound, match="no pin of U1 is connected"):
        run(empty)


def test_a_pull_up_set_by_hand(store: ProjectStore) -> None:
    ctx = ToolContext(Workspace(store.root.parent), store.id, actor="user")
    call_tool("bench_open", {}, ctx)
    change = {"control": "U1.D2", "value": {"level": "pullup"}}
    for changes in ([change], []):  # while it changes, and in the run after that
        out = call_tool("bench_simulate", {"changes": changes}, ctx)
        level = next(x for x in out["levels"] if x["channel"] == "V(BTN)")
        assert out["error"] is None and level["final"]["value"] == pytest.approx(5, abs=0.05)


def test_checks_look_at_the_whole_run(store: ProjectStore, run: Call) -> None:
    def current(out: dict[str, Any]) -> dict[str, Any]:
        return next(c for c in out["run"]["checks"] if c["name"] == "U1.D9 current sourced")

    on, dim = (
        current(run(f"void setup() {{ analogWrite(9, {v}); }} void loop() {{}}", length=s(0.1)))
        for v in (255, 26)
    )
    assert dim["actual"]["value"] == pytest.approx(on["actual"]["value"] * (26 / 255) ** 0.5, rel=0.05)
    with store.edit_circuit() as circuit:
        next(c for c in circuit.components if c.ref == "R1").value = q("33 ohm")
    # Too much at first, and nothing at the end.
    code = "digitalWrite(9, 1); pinMode(9, OUTPUT); delay(50); digitalWrite(9, 0);"
    out = run(f"void setup() {{ {code} }} void loop() {{}}", length=s(0.2))
    assert not current(out)["passed"]
