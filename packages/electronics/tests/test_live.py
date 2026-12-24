import json
import signal
import subprocess
import sys
import time
from typing import Any

import forge_electronics.live as live_module
import numpy as np
import pytest
from forge_core.errors import SimFailed
from forge_core.schemas import Circuit, Net, PinRef
from forge_core.units import q
from forge_electronics import _ngspice_live
from forge_electronics.circuit import add_component
from forge_electronics.live import SAMPLE_S, LiveCircuit
from forge_electronics.netlist import Analysis, Stimulus
from forge_electronics.simulation import simulate


def circuit() -> Circuit:
    """A pin charges a capacitor through a resistor, and a button connects another resistor."""
    c = Circuit()
    add_component(c, "arduino-uno-r3", "U1")
    add_component(c, "resistor-generic", "R1", q("10 kohm"))
    add_component(c, "capacitor-ceramic-generic", "C1", q("10 uF"))
    add_component(c, "pushbutton-generic", "SW1")
    add_component(c, "resistor-generic", "R2", q("1 kohm"))
    for name, pins in {
        "PIN": "U1.D9 R1.1", "OUT": "R1.2 C1.1 SW1.1", "DOWN": "SW1.2 R2.1", "GND": "U1.GND C1.2 R2.2",
    }.items():  # fmt: skip
        ends = [PinRef(ref=p.split(".")[0], pin=p.split(".")[1]) for p in pins.split()]
        c.nets.append(Net(name=name, pins=ends, kind="ground" if name == "GND" else "signal"))
    return c


def test_it_agrees_with_an_ordinary_run() -> None:
    with LiveCircuit(circuit(), {}, [("U1", "D9")]) as live:
        rows = [live.step(0.02, live.pin_edges(0.01, "U1", "D9", "high"))]
        while live.t < 0.3:
            rows.append(live.step(round(live.t + 0.02, 6), []))
        out = np.concatenate(rows)[:, live.channels.index("V(OUT)")]
    high = Stimulus(ref="U1", pin="D9", kind="high", start=q("10 ms"))
    waves = simulate(circuit(), Analysis(stop_time=q("0.3 s"), stimuli=[high]))
    times = np.arange(len(out)) * SAMPLE_S
    exact = np.interp(times, waves.axis, waves.channels["V(OUT)"])
    assert len(out) == round(0.3 / SAMPLE_S)
    assert np.abs(out - exact)[4:].max() < 0.03 and out[-1] > 4.5


def test_changes_while_it_runs() -> None:
    with LiveCircuit(circuit(), {("SW1", "active"): False}, [("U1", "D9")]) as live:
        live.step(1.0, live.pin_edges(0.0, "U1", "D9", "high"))
        assert live.last["V(OUT)"] == pytest.approx(5, abs=0.02)
        live.step(1.5, live.value_edges(1.1, "SW1", "active", True))
        assert live.last["V(OUT)"] == pytest.approx(5 / 11, rel=0.02)  # 1 of 11 kohm
        live.step(2.0, live.pin_edges(1.5, "U1", "D9", "off"))
        assert live.last["V(OUT)"] == pytest.approx(0, abs=0.01)
        live.step(
            3.0, [*live.value_edges(2.0, "SW1", "active", False), *live.pin_edges(2.0, "U1", "D9", "pullup")]
        )
        assert live.last["V(OUT)"] == pytest.approx(5 * (1 - np.exp(-1 / 0.46)), rel=0.03)  # 46 kohm, 10 uF


def test_a_knob_and_a_supply_start_where_they_are() -> None:
    c = Circuit()
    add_component(c, "generic-dc-source", "PS1")
    add_component(c, "potentiometer-generic", "RV1", q("10 kohm"))
    for name, pins in {"IN": "PS1.V+ RV1.2", "W": "RV1.W", "GND": "PS1.V- RV1.1"}.items():
        ends = [PinRef(ref=p.split(".")[0], pin=p.split(".")[1]) for p in pins.split()]
        c.nets.append(Net(name=name, pins=ends, kind="ground" if name == "GND" else "signal"))
    with LiveCircuit(c, {("RV1", "position"): 0.25, ("PS1", "output_voltage"): q("4 V")}, []) as live:
        assert live.last["V(IN)"] == pytest.approx(4, abs=0.01)
        assert live.last["V(W)"] == pytest.approx(1, abs=0.01)
        live.step(0.1, live.value_edges(0.05, "PS1", "output_voltage", q("8 V")))
        live.step(0.2, live.value_edges(0.15, "RV1", "position", 0.75))
        assert live.last["V(W)"] == pytest.approx(6, abs=0.01)


def test_a_fast_signal_shows_its_mean() -> None:
    with LiveCircuit(circuit(), {}, [("U1", "D9")]) as live:
        rows = []
        for _ in range(50):
            edges = []
            for k in range(20):
                edges += live.pin_edges(live.t + k * 1e-3, "U1", "D9", "high")
                edges += live.pin_edges(live.t + k * 1e-3 + 3e-4, "U1", "D9", "low")
            rows.append(live.step(round(live.t + 0.02, 6), edges))
        table = np.concatenate(rows)
    assert table[20:, live.channels.index("V(PIN)")] == pytest.approx(1.5, abs=0.02)
    assert table[-1, live.channels.index("V(OUT)")] == pytest.approx(1.5, abs=0.02)


def test_a_closed_circuit_says_so() -> None:
    live = LiveCircuit(circuit(), {}, [])
    live.close()
    with pytest.raises(SimFailed):
        live.step(0.1, [])


def test_a_late_first_question_is_answered(monkeypatch: pytest.MonkeyPatch) -> None:
    """ngspice may already wait for the first step when somebody asks for it, on a busy computer."""
    ask = LiveCircuit._go

    def late(self: LiveCircuit, *args: Any, **more: Any) -> Any:
        time.sleep(0.5)
        return ask(self, *args, **more)

    monkeypatch.setattr(live_module, "_ANSWER_S", 5)
    monkeypatch.setattr(LiveCircuit, "_go", late)
    with LiveCircuit(circuit(), {}, [("U1", "D9")]) as live:
        assert live.last["V(OUT)"] == pytest.approx(0, abs=1e-3)


def test_the_helper_ends_with_forge_and_not_by_itself() -> None:
    """Even when it's waiting for ngspice, as it does here: this step takes minutes."""
    netlist = "test\nv1 a 0 dc 0 external\nr1 a 0 1k\n.save v(a)\n.tran 1e-4 1000 0 1e-4\n.end"
    job = {"netlist": netlist, "vectors": ["a"], "sources": {"v1": 1.0}, "dt": 1e-4}
    helper = subprocess.Popen(
        [sys.executable, "-I", str(live_module._WORKER)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )
    assert helper.stdin and helper.stdout
    try:
        for message in (job, {"until": 0.01, "edges": []}):
            helper.stdin.write(json.dumps(message).encode() + b"\n")
        helper.stdin.flush()
        assert "samples" in json.loads(helper.stdout.readline())
        helper.send_signal(signal.SIGINT)  # Ctrl+C reaches it too, but Forge decides
        helper.stdin.write(json.dumps({"until": 900, "edges": []}).encode() + b"\n")
        helper.stdin.flush()
        with pytest.raises(subprocess.TimeoutExpired):
            helper.wait(timeout=0.5)
        helper.stdin.close()  # as when Forge is killed
        helper.wait(timeout=3)
    finally:
        helper.kill()
        helper.wait()


def test_a_wait_does_not_shorten_the_step_after_it() -> None:
    live = _ngspice_live.Live({"vectors": [], "sources": {}, "dt": 1e-3})
    delta = [4e-4]
    live.until = 1.0
    live.limit(1.0, delta, 0, 0, 0, 1, None)  # a step ended where it has to wait
    assert delta == [4e-4]
    live.until = 1.0025
    live.limit(1.0, delta, 0, 0, 0, 0, None)  # before the next step
    assert delta == [4e-4]
    live.corners = [1.0003]  # something changes
    live.limit(1.0, delta, 0, 0, 0, 0, None)
    assert delta == [pytest.approx(3e-4)]
