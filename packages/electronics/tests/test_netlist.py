"""Golden netlists. After an intended change, run pytest with FORGE_UPDATE_GOLDEN=1."""

import os
from pathlib import Path

import pytest
from forge_core.errors import SimFailed, ValidationFailed
from forge_core.schemas import Circuit
from forge_core.units import q
from forge_electronics.circuit import add_component
from forge_electronics.netlist import Analysis, Stimulus, build_netlist
from forge_electronics.ngspice import run_ngspice
from forge_electronics.reference import dc_motor, led_mosfet, pan_tilt, rc, wire

GOLDEN = Path(__file__).parent / "golden"


def pwm(ref: str, pin: str, frequency: str, duty: float) -> Stimulus:
    return Stimulus(ref=ref, pin=pin, kind="pwm", frequency=q(frequency), duty=duty)


def high(ref: str, pin: str) -> Stimulus:
    return Stimulus(ref=ref, pin=pin, kind="high")


CASES = {
    "rc_ac": (
        rc(),
        Analysis(kind="ac", start_frequency=q("1 Hz"), stop_frequency=q("1 MHz"), ac_source="PS1"),
    ),
    "led_mosfet_tran": (
        led_mosfet(),
        Analysis(stop_time=q("2 ms"), stimuli=[pwm("U1", "IO25", "1 kHz", 0.5)]),
    ),
    "dc_motor_averaged": (
        dc_motor(),
        Analysis(stop_time=q("1 s"), stimuli=[high("U1", "IO25"), pwm("U1", "IO26", "20 kHz", 0.4)]),
    ),
    "pan_tilt_op": (pan_tilt(), Analysis(kind="op")),
    "pan_tilt_tran": (
        pan_tilt(),
        Analysis(
            stop_time=q("10 ms"),
            supply_rise_time=q("1 ms"),
            stimuli=[pwm("U2", "IO25", "1 kHz", 0.5), high("U2", "IO26")],
        ),
    ),
}


@pytest.mark.parametrize("name", CASES)
def test_golden_netlist_is_unchanged_and_runs(name: str) -> None:
    circuit, analysis = CASES[name]
    text = build_netlist(circuit, analysis).text
    path = GOLDEN / f"{name}.cir"
    if os.environ.get("FORGE_UPDATE_GOLDEN"):
        path.parent.mkdir(exist_ok=True)
        path.write_text(text)
    assert text == path.read_text()
    stop = analysis.stop_time.m_as("s") if analysis.stop_time else None
    assert run_ngspice(text, stop_time=stop)


def test_similar_names_stay_apart() -> None:
    c = Circuit()
    add_component(c, "generic-dc-source", "PS1")
    for ref in ("R+1", "Rp1"):
        add_component(c, "resistor-generic", ref)
    wire(c, {"N+": "PS1.V+ R+1.1", "Np": "R+1.2 Rp1.1", "GND": "PS1.V- Rp1.2"})
    netlist = build_netlist(c, Analysis(kind="op"))
    result = run_ngspice(netlist.text)
    volts = [float(result[str(netlist.channels[f"V({n})"])][0]) for n in ("N+", "Np")]
    assert volts == pytest.approx([5, 2.5], rel=0.01)


def test_circuit_name_cannot_fail_a_run() -> None:
    c = rc()
    c.name = "error: unknown singular matrix"
    assert run_ngspice(build_netlist(c, Analysis(kind="op")).text)


@pytest.mark.parametrize(
    "bad",
    [
        {"stop_time": None},
        {"stop_time": q("0 s")},
        {"stop_time": q("1 ms"), "max_step": q("2 ms")},
        {"stop_time": q("2 s"), "averaged": False},
        {"stop_time": q("1 ms"), "settle_time": q("1 ms")},
        {"stop_time": q("1 ms"), "stimuli": [high("U1", "IO25"), high("U1", "IO25")]},
        {"kind": "ac"},
    ],
)
def test_bad_analysis_is_refused(bad: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        Analysis.model_validate(bad)


def test_unusable_stimulus_and_circuit_are_refused() -> None:
    def build(circuit: Circuit, stimulus: Stimulus) -> None:
        build_netlist(circuit, Analysis(stop_time=q("1 ms"), stimuli=[stimulus]))

    with pytest.raises(ValidationFailed, match="isn't a microcontroller"):
        build(led_mosfet(), high("Q1", "G"))
    with pytest.raises(ValidationFailed, match="output-capable"):
        build(led_mosfet(), high("U1", "IO34"))
    with pytest.raises(ValidationFailed, match="isn't connected"):
        build(led_mosfet(), high("U1", "IO33"))
    floating = rc()
    floating.nets[-1].kind = "signal"
    with pytest.raises(ValidationFailed, match="ground net"):
        build_netlist(floating, Analysis(kind="op"))


@pytest.mark.parametrize(
    "netlist",
    [
        "* syntax\nv1 a 0 1\nr1 a 0 what\n.op\n.end",
        "* no model\nv1 a 0 1\nd1 a 0 nothere\n.op\n.end",
        "* loop\nv1 a 0 1\nv2 a 0 2\n.op\n.end",
        "* floating\nv1 a 0 1\nc1 a b 1n\nc2 b 0 1n\ni1 0 b 1\n.op\n.end",
        "* empty\n.end",
    ],
)
def test_failed_runs_are_never_reported_as_results(netlist: str) -> None:
    with pytest.raises(SimFailed):
        run_ngspice(netlist)
