"""Runs the code of an Arduino together with the circuit around it.

The code runs in an emulator of the board's chip (avr8js, by Node), the circuit in ngspice. Each needs the
other's result: the circuit needs the outputs of the code, and the code reads voltages of the circuit.

- Usually no output can change what the code reads: a light here, a button there. Then they take turns with
  the whole run, until the readings don't change any more.
- Where an output does lead to an input, as in a thermostat, that may never end. Then the emulator pauses at
  each change of such an output, and the circuit is calculated again before the code goes on.
"""

import contextlib
import itertools
import json
import queue
import shutil
import subprocess
import tempfile
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Annotated, Any, Self

import numpy as np
from forge_core.errors import Cancelled, NotFound, ValidationFailed
from forge_core.schemas import Circuit, Model, Net, ParamValue, Ref, SimRun
from forge_core.units import Duration, Quantity
from forge_electronics.bench import PinSetting
from forge_electronics.netlist import MIN_GAP_S
from forge_electronics.simulation import Waveforms
from pydantic import Field

from forge_tools.arduino import build_sketch
from forge_tools.bench import (
    Bench,
    BenchChange,
    BenchMoment,
    current_bench,
    keep_run,
    perform,
    plan,
    simulate_play,
    since,
)
from forge_tools.firmware import code_for
from forge_tools.registry import ToolContext, tool

RUNNER = Path(__file__).resolve().parents[3] / "apps" / "web" / "emulator" / "run.mjs"
MAX_RUN_S = 20.0
MAX_CHANGES = 4000  # of all pins together; more make the circuit slow to simulate
WALL_S = 90
ROUNDS = 5
MAX_STEPS, STEPS_WALL_S = 250, 60.0
_FIRST_LOOK_S = 0.05
_PIN_GAP_S = 1e-6
_SAME_V = 0.02
_LEVELS = ("low", "high", "off", "pullup")  # in the order of the runner's states

Change = tuple[float, int, int]
"""Time in seconds, pin number, state."""
Inputs = dict[int, list[tuple[float, float]]]
"""Points of the voltage on each pin: time in seconds, volts. Straight lines connect them."""


@dataclass
class Emulated:
    changes: list[Change] = field(default_factory=list)
    serial: str = ""
    seconds: float = 0.0


class Emulator:
    """A board that runs a compiled program, and can pause. Use it in a `with` block."""

    def __init__(
        self, program: str, watch: Iterable[int], pause: Iterable[int], cancelled: Callable[[], bool]
    ) -> None:
        node = shutil.which("node")
        if node is None or not (RUNNER.parents[1] / "node_modules" / "avr8js").exists():
            raise ValidationFailed(
                "running code needs Node.js and the packages of the web page; run pnpm install in apps/web",
                {"reason": "no_emulator"},
            )
        self.ran = Emulated()
        self._cancelled = cancelled
        self._log = tempfile.TemporaryFile()
        self._process = subprocess.Popen(
            [node, str(RUNNER)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=self._log
        )
        self._answers: queue.Queue[bytes] = queue.Queue()
        threading.Thread(target=self._listen, daemon=True).start()
        self._tell(
            {"hex": program, "watch": sorted(watch), "pause": sorted(pause), "max_changes": MAX_CHANGES}
        )

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_: object) -> None:
        self._process.kill()
        self._process.wait()
        for stream in (self._process.stdin, self._process.stdout, self._log):
            if stream:
                with contextlib.suppress(OSError):
                    stream.close()

    def _listen(self) -> None:
        assert self._process.stdout is not None
        with contextlib.suppress(ValueError):  # closed while reading
            for line in self._process.stdout:
                self._answers.put(line)
        self._answers.put(b"")

    def _tell(self, message: dict[str, Any]) -> None:
        assert self._process.stdin is not None
        with contextlib.suppress(BrokenPipeError):  # the missing answer says it
            self._process.stdin.write(json.dumps(message).encode() + b"\n")
            self._process.stdin.flush()

    @property
    def full(self) -> bool:
        return len(self.ran.changes) >= MAX_CHANGES

    def go(self, until: float, inputs: Inputs) -> Emulated:
        """Go on until this time, or until a change that it has to pause for. Returns everything so far."""
        self._tell({"until": until, "inputs": list(inputs.items())})
        start = time.monotonic()
        while True:
            try:
                line = self._answers.get(timeout=0.2)
                break
            except queue.Empty:
                if self._cancelled():
                    raise Cancelled("running the code was cancelled") from None
                if time.monotonic() - start > WALL_S:
                    raise ValidationFailed("the emulator took too long; choose a shorter run") from None
        if not line:
            self._log.seek(0)
            output = self._log.read()[-2000:].decode(errors="replace")
            raise ValidationFailed("the emulator stopped unexpectedly", {"output": output})
        said = json.loads(line)
        self.ran.changes += [(t, p, s) for t, p, s in said["changes"]]
        self.ran.serial += said["serial"]
        self.ran.seconds = said["now"]
        return self.ran


def number(in_code: str) -> int:
    """9 for "9", and 14 for "A0"."""
    return 14 + int(in_code[1:]) if in_code.startswith("A") else int(in_code)


@dataclass
class _Board:
    ref: Ref
    nets: dict[int, str]
    """The net of each connected pin, by its number."""
    names: dict[int, str]
    """The pin in the circuit, such as D9."""


def _timeline(
    bench: Bench,
    board: _Board,
    ran: Emulated,
    moments: list[tuple[float, list[BenchChange]]],
    length: float,
) -> tuple[list[float], dict[tuple[Ref, str], list[ParamValue]], list[dict[str, PinSetting]]]:
    """The pins of the code and the hands of the user, in one order. For `plan`."""
    values, by_hand = perform(bench, [], moments)
    now = {pin: 2 for pin in board.nets}
    events: list[tuple[float, int, dict[int, int]]] = [(t, 1, {}) for t, _ in moments]
    last = 0.0
    for t, pin, state in ran.changes:
        t = max(t, _PIN_GAP_S)
        if t > length - _PIN_GAP_S:
            break
        near = next((m for m, _ in moments if abs(m - t) < _PIN_GAP_S), None)
        if near is not None:
            t = near
        if events and events[-1][1] == 0 and t - last < _PIN_GAP_S:
            events[-1][2][pin] = state
            continue
        events.append((t, 0, {pin: state}))
        last = t
    events.sort(key=lambda e: (e[0], e[1]))

    known: dict[tuple[int, tuple[int, ...]], dict[str, PinSetting]] = {}

    def pins(hand: int) -> dict[str, PinSetting]:
        key = hand, tuple(now.values())
        if key not in known:
            own = {f"{board.ref}.{board.names[p]}": PinSetting(level=_LEVELS[s]) for p, s in now.items()}
            known[key] = {**by_hand[hand], **own}
        return known[key]

    times: list[float] = []
    hands, states = [0], [pins(0)]
    for t, by_user, changed in events:
        now.update(changed)
        hand = hands[-1] + by_user
        if times and t - times[-1] < _PIN_GAP_S:
            hands[-1], states[-1] = hand, pins(hand)
            continue
        times.append(t)
        hands.append(hand)
        states.append(pins(hand))
    return times, {key: [v[h] for h in hands] for key, v in values.items()}, states


def _states(board: _Board, ran: Emulated) -> dict[int, int]:
    """What each pin does at the end."""
    return {pin: 2 for pin in board.nets} | {p: s for _, p, s in ran.changes}


def _listening(board: _Board, ran: Emulated) -> set[int]:
    """The pins that the code uses as inputs, for more than a moment."""
    total, since_t, state = dict.fromkeys(board.nets, 0.0), dict.fromkeys(board.nets, 0.0), {}
    for t, p, s in [*ran.changes, *((ran.seconds, p, 0) for p in board.nets)]:
        total[p] += (t - since_t[p]) * (state.get(p, 2) >= 2)
        since_t[p], state[p] = t, s
    return {p for p, t in total.items() if t > 1e-3}


def _reads(board: _Board, pins: Iterable[int], waves: Waveforms) -> Inputs:
    """The voltages on these pins, without the points that say nothing new."""
    out: Inputs = {}
    for pin in pins:
        points = list(zip(waves.axis.tolist(), waves.channels[f"V({board.nets[pin]})"].tolist(), strict=True))
        kept = points[:1]
        for before, now in itertools.pairwise(points):
            if abs(now[1] - kept[-1][1]) > 0.005:
                if before != kept[-1]:
                    kept.append(before)  # where the change begins
                kept.append(now)
        out[pin] = [(max(t, 0.0), round(v, 4)) for t, v in kept]
    return out


def _alike(a: Inputs, b: Inputs, seconds: float) -> bool:
    """Whether the code reads the same. A step may come a moment earlier or later."""
    grid = np.linspace(0, seconds, 5000)

    def on_grid(points: list[tuple[float, float]] | None):
        if not points:
            return np.zeros(len(grid))
        t, v = np.array(points).T
        return np.interp(grid, t, v)

    pins = a.keys() | b.keys()
    return all(np.mean(np.abs(on_grid(a.get(p)) - on_grid(b.get(p))) > _SAME_V) < 0.003 for p in pins)


def _linked(circuit: Circuit, board: _Board) -> set[int]:
    """The pins that lead to another pin of the board through parts, not counting ground and the supplies."""
    kinds = {n.name: n.kind for n in circuit.nets}
    touching: dict[str, set[str]] = {}
    for net in circuit.nets:
        if net.kind not in ("ground", "power") and not _is_supply(circuit, net):
            for p in net.pins:
                if p.ref != board.ref:
                    touching.setdefault(p.ref, set()).add(net.name)
    group = {name: name for name in kinds}

    def root(name: str) -> str:
        while group[name] != name:
            name = group[name]
        return name

    for nets in touching.values():
        first, *others = sorted(nets)
        for other in others:
            group[root(other)] = root(first)
    roots = {pin: root(net) for pin, net in board.nets.items()}
    return {pin for pin, r in roots.items() if list(roots.values()).count(r) > 1}


def _is_supply(circuit: Circuit, net: Net) -> bool:
    parts = {c.ref: c for c in circuit.components}
    kinds = {k.kind for p in net.pins for k in parts[p.ref].pins if k.id == p.pin}
    return bool(kinds & {"ground", "power_in", "power_out"})


class FirmwareRunIn(Model):
    ref: Ref = Field(description="The board, such as U1")
    length: Duration = Field(
        default=Quantity(value=5, unit="s"), description="In the time of the board, at most 20 s"
    )
    moments: Annotated[list[BenchMoment], Field(max_length=100)] = Field(
        default_factory=list,
        description="What somebody does with the switches and knobs meanwhile, such as pressing a button at "
        "1 s and letting go at 1.2 s",
    )
    title: Annotated[str, Field(min_length=1, max_length=80)] | None = None


class FirmwareRunOut(Model):
    run: SimRun
    serial: str = Field(description="What the code printed with Serial")
    seconds: float = Field(description="How long it ran; shorter than asked if the pins changed too often")
    settled: bool = Field(description="False if code and circuit didn't agree in the end; don't trust it")
    notes: list[str]


@tool(
    name="firmware_run",
    title="Run code",
    read_only=True,
    destructive=False,
    long_running=True,
)
def firmware_run(ctx: ToolContext, inp: FirmwareRunIn) -> FirmwareRunOut:
    """Run the saved program of an Arduino Uno or Nano in an emulator, together with the user's circuit draft,
    or the design if there is no draft. The code sees the voltages of the circuit, and `moments` press buttons
    and turn knobs. The user can watch the result under Recordings. Parts that talk over I2C, SPI or serial
    don't answer. It's a run of the draft, so it is no evidence for a gate."""
    seconds = inp.length.m_as("s")
    if not 0.01 <= seconds <= MAX_RUN_S:
        raise ValidationFailed(f"a run must last between 10 ms and {MAX_RUN_S:g} s")
    moments = [(m.at.m_as("s"), m.changes) for m in inp.moments]
    order = [0.0, *(t for t, _ in moments), seconds]
    if any(b - a < MIN_GAP_S for a, b in zip(order, order[1:], strict=False)):
        raise ValidationFailed("the moments must be in order, inside the run, and at least 20 us apart")
    code = code_for(ctx.project, inp.ref)
    bench = current_bench(ctx.project)
    board = _connected(bench.circuit, inp.ref, code.pins)
    if any(c.control.startswith(f"{inp.ref}.") for _, changes in moments for c in changes):
        raise ValidationFailed(f"the code decides what the pins of {inp.ref} do, so moments can't set them")

    ctx.progress(0.05, "compiling")
    check, program = build_sketch(inp.ref, code.text, code.board, lambda: ctx.cancelled)
    if program is None:
        raise ValidationFailed(
            "the code has mistakes, so it can't run; firmware_check lists them",
            {"problems": [p.model_dump() for p in check.problems]},
        )

    def circuit(ran: Emulated, length: float):
        copy = bench.model_copy(deep=True)
        used = [m for m in moments if m[0] < length - MIN_GAP_S]
        play = plan(copy, *_timeline(copy, board, ran, used, length), length)
        if play is None:
            raise ValidationFailed("nothing is connected yet, so there is nothing to run")
        return copy, play, *simulate_play(ctx, play)

    def stop() -> bool:
        return ctx.cancelled

    linked = _linked(bench.circuit, board)
    settled, hurried = True, False
    if linked:
        # An output may lead to an input, so the circuit answers after every change of such a pin.
        begun = time.monotonic()
        with Emulator(program, board.nets, linked, stop) as emulator:
            ran, steps = emulator.ran, 0
            while True:
                ctx.check_cancelled()
                ctx.progress(0.1 + 0.8 * ran.seconds / seconds, "running the code and the circuit")
                final, play, waves, checks, assumptions = circuit(ran, seconds)
                if ran.seconds >= seconds or emulator.full or hurried:
                    break
                now = _states(board, ran)
                used = [p for p in board.nets if p in linked or now[p] >= 2]
                ran, steps = emulator.go(seconds, _reads(board, used, since(waves, play.hidden))), steps + 1
                hurried = steps >= MAX_STEPS or time.monotonic() - begun > STEPS_WALL_S
        if ran.seconds < seconds:
            seconds = ran.seconds
            final, play, waves, checks, assumptions = circuit(ran, seconds)
    else:
        # A first look shows which pins are inputs, so that the circuit can tell what they read.
        with Emulator(program, board.nets, (), stop) as emulator:
            ran = emulator.go(min(_FIRST_LOOK_S, seconds), {})
        _, play, waves, _, _ = circuit(ran, seconds)
        inputs, turn = _reads(board, _listening(board, ran), since(waves, play.hidden)), 0
        while True:
            ctx.check_cancelled()
            ctx.progress(0.1 + 0.8 * turn / ROUNDS, "running the code and the circuit")
            with Emulator(program, board.nets, (), stop) as emulator:
                ran = emulator.go(seconds, inputs)
            seconds = ran.seconds
            final, play, waves, checks, assumptions = circuit(ran, seconds)
            reads = _reads(board, _listening(board, ran), since(waves, play.hidden))
            settled, turn = _alike(reads, inputs, seconds), turn + 1
            if settled or turn == ROUNDS:
                break
            inputs = reads

    notes: list[str] = []
    if hurried and seconds < inp.length.m_as("s"):
        notes.append(
            f"The code reacts to its own signals very often, so the run stops after {seconds:.3g} s."
        )
    elif seconds < inp.length.m_as("s"):
        notes.append(
            f"The pins changed {MAX_CHANGES} times in {seconds:.3g} s, so the run stops there. Fast signals "
            "such as analogWrite only allow short runs."
        )
    if not settled:
        notes.append(
            "The code and the circuit kept changing each other's result, so the signals may be wrong. "
            "A shorter run can help."
        )
    kept = keep_run(
        ctx, final.circuit, play, waves, checks,
        [
            *notes,
            "The code ran in an emulator of the ATmega328P chip (avr8js). Parts that talk over I2C, SPI or "
            "serial don't answer in it",
            *assumptions,
        ],
        inp.title or f"Code of {inp.ref}", seconds, {"code": code.revision},
    )  # fmt: skip
    return FirmwareRunOut(run=kept, serial=ran.serial, seconds=seconds, settled=settled, notes=notes)


def _connected(circuit: Circuit, ref: Ref, pins: dict[str, str]) -> _Board:
    nets = {(p.ref, p.pin): n for n in circuit.nets for p in n.pins if len(n.pins) > 1}
    found = {number(code): (pin, nets[ref, pin].name) for pin, code in pins.items() if (ref, pin) in nets}
    if not found:
        raise NotFound(f"no pin of {ref} is connected yet, so nobody could see what the code does")
    return _Board(ref, {n: net for n, (_, net) in found.items()}, {n: pin for n, (pin, _) in found.items()})
