import base64
import time
from pathlib import Path

import numpy as np
import pytest
from forge_core.errors import Cancelled, SimFailed
from forge_core.event_types import MAX_FRAME_BATCH_BYTES
from forge_core.units import q
from forge_electronics.circuit import add_component
from forge_electronics.netlist import Analysis, Stimulus, build_netlist
from forge_electronics.ngspice import run_ngspice
from forge_electronics.reference import dc_motor, pan_tilt, rc, wire
from forge_electronics.simulation import (
    Waveforms,
    frame_batches,
    frame_table,
    load_waveforms,
    save_waveforms,
    simulate,
    thin,
)

STEP = Analysis(stop_time=q("5 ms"), supply_rise_time=q("1 us"))


def test_rc_step_matches_theory() -> None:
    waves = simulate(rc(), STEP)
    t = waves.axis
    late = t > 1e-5
    theory = 5 * (1 - np.exp(-(t[late] - 0.5e-6) / 1e-3))
    assert np.abs(waves.channels["V(OUT)"][late] - theory).max() < 0.005
    assert np.abs(waves.channels["I(R1)"][late] - (5 - theory) / 1e3).max() < 5e-6
    # Positive into the first pin, so a source that delivers power reads negative.
    assert waves.channels["I(PS1)"].min() == pytest.approx(-5e-3, rel=0.01)


def test_rc_sweep_matches_theory() -> None:
    sweep = Analysis(kind="ac", start_frequency=q("1 Hz"), stop_frequency=q("100 kHz"), ac_source="PS1")
    waves = simulate(rc(), sweep)
    theory = 1 / np.sqrt(1 + (2 * np.pi * waves.axis * 1e-3) ** 2)
    assert np.abs(np.abs(waves.channels["V(OUT)"]) - theory).max() < 1e-3


def test_channels_follow_the_contract() -> None:
    circuit = pan_tilt()
    names = set(simulate(circuit, Analysis(kind="op")).channels)
    assert {f"V({n.name})" for n in circuit.nets} <= names
    assert {f"I({c.ref})" for c in circuit.components} <= names
    big = {c.ref for c in circuit.components if len(c.pins) > 2}
    assert {f"I({p.ref}.{p.pin})" for n in circuit.nets for p in n.pins if p.ref in big} <= names


def table(waves: Waveforms, analysis: Analysis) -> tuple[list[str], float, np.ndarray]:
    """Decode the batches the way a client would."""
    batches = list(frame_batches("run-1", waves, analysis))
    rows = []
    for batch in batches:
        assert len(batch.model_dump_json()) < MAX_FRAME_BATCH_BYTES
        assert batch.t0 == pytest.approx(sum(len(r) for r in rows) * batch.dt)
        rows.append(np.frombuffer(base64.b64decode(batch.frames), "<f4").reshape(-1, len(batch.channels)))
    return batches[0].channels, batches[0].dt, np.concatenate(rows)


def test_frames_cover_the_run() -> None:
    waves = simulate(rc(), STEP)
    names, dt, frames = table(waves, STEP)
    assert len(frames) == 600 and dt * (len(frames) - 1) == pytest.approx(5e-3)
    t = np.arange(len(frames)) * dt
    expected = np.interp(t[1:-1], waves.axis, waves.channels["V(OUT)"])
    assert np.abs(frames[1:-1, names.index("V(OUT)")] - expected).max() < 0.01


def test_frames_show_slow_pwm_and_average_fast_pwm() -> None:
    def frames(stop: str) -> np.ndarray:
        stimuli = [Stimulus(ref="U1", pin="IO25", kind="pwm", frequency=q("20 kHz"), duty=0.25)]
        analysis = Analysis(stop_time=q(stop), stimuli=stimuli)
        waves = simulate(dc_motor(), analysis)
        _, data = frame_table(waves, analysis)
        return data[:, list(waves.channels).index("V(IN1)")]

    slow = frames("2 ms")
    assert slow.min() < 0.05 and slow.max() > 3.2
    fast = frames("10 ms")
    assert np.mean(fast) == pytest.approx(0.25 * 3.3, rel=0.02)


def test_operating_point_has_two_equal_frames() -> None:
    analysis = Analysis(kind="op")
    _, _, frames = table(simulate(rc(), analysis), analysis)
    assert len(frames) == 2 and (frames[0] == frames[1]).all()


def test_save_and_load(tmp_path: Path) -> None:
    waves = simulate(rc(), STEP)
    save_waveforms(waves, tmp_path / "r.npz")
    axis, channels = load_waveforms(tmp_path / "r.npz")
    assert (axis == waves.axis).all() and list(channels) == list(waves.channels)
    assert channels["V(OUT)"] == pytest.approx(waves.channels["V(OUT)"], rel=1e-6)


def test_same_inputs_give_identical_results() -> None:
    first, second = simulate(rc(), STEP), simulate(rc(), STEP)
    assert all((first.channels[k] == second.channels[k]).all() for k in first.channels)


def test_thin_keeps_extremes() -> None:
    t = np.linspace(0, 1, 10_000)
    y = np.zeros_like(t)
    y[4321] = 7
    x, z = thin(t, y, 100)
    assert len(x) <= 100 and z.max() == 7 and x[-1] == 1


def test_progress_cancel_and_timeout() -> None:
    stimuli = [Stimulus(ref="U1", pin="IO25", kind="pwm", frequency=q("20 kHz"), duty=0.5)]
    analysis = Analysis(stop_time=q("900 ms"), stimuli=stimuli)  # far too long to finish
    seen: list[float] = []
    with pytest.raises(Cancelled):
        simulate(dc_motor(), analysis, on_progress=seen.append, is_cancelled=lambda: len(seen) > 5)
    assert seen == sorted(seen) and 0 < seen[-1] < 1
    started = time.monotonic()
    with pytest.raises(SimFailed, match="stopped after"):
        run_ngspice(build_netlist(dc_motor(), analysis).text, stop_time=0.9, timeout=0.5)
    assert time.monotonic() - started < 3


def test_pan_tilt_transient_is_quick() -> None:
    """A small transient takes under 5 s."""
    stimuli = [Stimulus(ref="U2", pin="IO25", kind="pwm", frequency=q("1 kHz"), duty=0.5)]
    started = time.monotonic()
    waves = simulate(pan_tilt(), Analysis(stop_time=q("20 ms"), supply_rise_time=q("2 ms"), stimuli=stimuli))
    assert time.monotonic() - started < 5
    assert waves.channels["V(5V)"][-1] == pytest.approx(5, rel=0.03)


@pytest.mark.parametrize("rise", ["1 ms", "5 ms", "20 ms"])
def test_supplies_can_ramp_up(rise: str) -> None:
    """Regulators pass through dropout on the way up, which used to stop the solver."""
    c = pan_tilt()
    add_component(c, "capacitor-electrolytic-generic", "C6", q("1000 uF"))
    wire(c, {"5V": "C6.+", "GND": "C6.-"})
    waves = simulate(c, Analysis(stop_time=q("60 ms"), supply_rise_time=q(rise)))
    assert waves.channels["V(3V3)"][-1] == pytest.approx(3.3, rel=0.01)
