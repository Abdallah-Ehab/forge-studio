"""Shared helpers for simulations in tests."""

from collections.abc import Callable

import numpy as np
import pytest
from forge_core.schemas import Circuit
from forge_core.units import q
from forge_electronics.netlist import Analysis, Stimulus
from forge_electronics.simulation import Waveforms, simulate


def kcl_residual(circuit: Circuit, waves: Waveforms) -> float:
    """Largest net current sum. Zero when every pin current is right."""
    sums = [
        np.abs(np.sum([waves.pin_current(p.ref, p.pin) for p in net.pins], axis=0)).max()
        for net in circuit.nets
    ]
    return float(max(sums))


@pytest.fixture
def run() -> Callable[..., Waveforms]:
    """`run(circuit, stop="5 ms", pins={"U1.IO25": "high"})`. A pin is high, low or (frequency, duty)."""

    def go(
        circuit: Circuit,
        stop: str | None = None,
        pins: dict[str, str | tuple[str, float]] | None = None,
        **options: object,
    ) -> Waveforms:
        stimuli = []
        for name, what in (pins or {}).items():
            ref, pin = name.split(".", 1)
            if isinstance(what, tuple):
                stimuli.append(Stimulus(ref=ref, pin=pin, kind="pwm", frequency=q(what[0]), duty=what[1]))
            else:
                stimuli.append(Stimulus.model_validate({"ref": ref, "pin": pin, "kind": what}))
        kind = options.pop("kind", "tran" if stop else "op")
        settings = {"kind": kind, "stop_time": q(stop) if stop else None, "stimuli": stimuli, **options}
        waves = simulate(circuit, Analysis.model_validate(settings))
        if waves.kind != "spice_ac":
            assert kcl_residual(circuit, waves) < 1e-5
        return waves

    return go
