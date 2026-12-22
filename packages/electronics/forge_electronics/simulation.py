"""Simulate a circuit and package the waveforms: full results, playback frames and short traces."""

import base64
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
from forge_core.errors import ValidationFailed
from forge_core.event_types import SimFrameBatch
from forge_core.schemas import Circuit, Id, SimKind

from forge_electronics.netlist import Analysis, Netlist, build_netlist
from forge_electronics.ngspice import Array, run_ngspice

KINDS = {"op": SimKind.SPICE_OP, "tran": SimKind.SPICE_TRAN, "ac": SimKind.SPICE_AC}
MIN_FRAMES = 600  # 10 s of playback at 60 frames per second
MAX_FRAMES = 1800
FRAMES_PER_PWM_CYCLE = 12
_BATCH_BYTES = 47_000  # under 64 KiB once in base64
_RUN_BYTES = 3_500_000  # under 5 MB once in base64


@dataclass
class Waveforms:
    """Every channel of a run against time (s) or frequency (Hz). An operating point has one sample."""

    kind: SimKind
    axis: Array
    channels: dict[str, Array]
    """V or A. For AC these are complex, relative to a 1 V test signal."""
    netlist: Netlist

    def pin_current(self, ref: str, pin: str) -> Array:
        """Current into a connected pin."""
        channel, sign = self.netlist.pin_channels[ref, pin]
        return sign * self.channels[channel]

    def power(self, circuit: Circuit, ref: str) -> Array:
        """Power a component takes in. For parts that store no energy, this is heat (or light, or motion)."""
        nets = [(n.name, p.pin) for n in circuit.nets for p in n.pins if p.ref == ref]
        total = np.zeros(len(self.axis))
        for net, pin in nets:
            total = total + self.channels[f"V({net})"] * self.pin_current(ref, pin)
        return total


def simulate(
    circuit: Circuit,
    analysis: Analysis,
    netlist: Netlist | None = None,
    on_progress: Callable[[float], None] | None = None,
    is_cancelled: Callable[[], bool] | None = None,
) -> Waveforms:
    """Run ngspice. Raises ValidationFailed, SimFailed or Cancelled."""
    netlist = netlist or build_netlist(circuit, analysis)
    stop = analysis.stop_time.m_as("s") if analysis.kind == "tran" and analysis.stop_time else None
    raw = run_ngspice(netlist.text, stop_time=stop, on_progress=on_progress, is_cancelled=is_cancelled)
    size = len(next(iter(raw.values())))
    axis = np.zeros(1)
    if analysis.kind == "tran":
        axis = raw["time"]
    elif analysis.kind == "ac":
        axis = np.real(raw["frequency"])
    channels = {name: np.zeros(size) if v is None else raw[v] for name, v in netlist.channels.items()}
    return Waveforms(KINDS[analysis.kind], axis, channels, netlist)


def save_waveforms(waves: Waveforms, path: Path) -> None:
    """Full resolution. Channel names can't be archive member names, so they are stored as a list."""
    names = list(waves.channels)
    wide = np.complex64 if waves.kind is SimKind.SPICE_AC else np.float32
    data = np.stack([waves.channels[n] for n in names]).astype(wide)
    with open(path, "wb") as handle:
        np.savez_compressed(handle, axis=waves.axis, names=np.array(names), data=data)


def load_waveforms(path: Path) -> tuple[Array, dict[str, Array]]:
    """The axis and channels of a saved run."""
    with np.load(path, allow_pickle=False) as saved:
        return saved["axis"], dict(zip((str(n) for n in saved["names"]), saved["data"], strict=True))


def time_mean(t: Array, y: Array) -> float:
    """Mean over time, for unevenly spaced samples."""
    return float(np.trapezoid(y, t) / (t[-1] - t[0])) if len(t) > 1 and t[-1] > t[0] else float(y[-1])


def _frame_count(analysis: Analysis, channels: int) -> int:
    assert analysis.stop_time is not None
    wanted = MIN_FRAMES
    if not analysis.is_averaged:
        fastest = max((s.frequency.m_as("Hz") for s in analysis.stimuli if s.frequency), default=0.0)
        cycles = fastest * analysis.stop_time.m_as("s")
        if cycles * FRAMES_PER_PWM_CYCLE <= MAX_FRAMES:  # otherwise PWM can't be shown; frames average it
            wanted = max(wanted, int(cycles * FRAMES_PER_PWM_CYCLE))
    return max(2, min(wanted, _RUN_BYTES // (4 * channels)))


def frame_table(waves: Waveforms, analysis: Analysis) -> tuple[float, Array]:
    """Evenly spaced playback frames: (dt, [n_frames, n_channels] float32).

    Each frame is the mean over its own interval, so fast PWM shows its average instead of aliasing.
    """
    data = np.stack(list(waves.channels.values()))
    if waves.kind is SimKind.SPICE_OP:
        return 1.0, np.repeat(data.T, 2, axis=0).astype("<f4")
    if waves.kind is SimKind.SPICE_AC:
        raise ValidationFailed("a frequency sweep has no playback frames")
    count = _frame_count(analysis, len(data))
    t = waves.axis
    dt = float(t[-1] - t[0]) / (count - 1)
    centres = t[0] + dt * np.arange(count)
    edges = np.clip(np.append(centres - dt / 2, centres[-1] + dt / 2), t[0], t[-1])
    steps = np.diff(t)
    frames = np.empty((count, len(data)), dtype="<f4")
    slot = np.clip(np.searchsorted(t, edges, side="right") - 1, 0, len(t) - 2)
    into = edges - t[slot]
    for column, y in enumerate(data):
        area = np.concatenate(([0.0], np.cumsum(steps * (y[1:] + y[:-1]) / 2)))
        at_edge = np.interp(edges, t, y)
        total = area[slot] + into * (y[slot] + at_edge) / 2
        frames[:, column] = np.diff(total) / np.diff(edges)
    return dt, frames


def frame_batches(run_id: Id, waves: Waveforms, analysis: Analysis) -> Iterator[SimFrameBatch]:
    """The `sim.frame_batch` payloads of a run."""
    dt, frames = frame_table(waves, analysis)
    names = list(waves.channels)
    rows = max(1, _BATCH_BYTES // (4 * len(names)))
    for first in range(0, len(frames), rows):
        yield SimFrameBatch(
            run_id=run_id,
            kind=waves.kind,
            t0=first * dt,
            dt=dt,
            channels=names,
            frames=base64.b64encode(frames[first : first + rows].tobytes()).decode(),
        )


def thin(axis: Array, values: Array, points: int) -> tuple[Array, Array]:
    """At most `points` samples that keep every bucket's lowest and highest value."""
    if len(axis) <= points:
        return axis, values
    keep: set[Any] = {0, len(axis) - 1}
    buckets = max(1, (points - 2) // 2)
    for part in np.array_split(np.arange(len(axis)), buckets):
        section = values[part]
        keep |= {int(part[np.argmin(section)]), int(part[np.argmax(section)])}
    index = np.array(sorted(keep))
    return axis[index], values[index]
