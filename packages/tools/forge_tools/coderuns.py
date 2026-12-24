"""Runs the code of an Arduino together with the circuit around it.

The code runs in an emulator of the board's chip (avr8js, by Node), the circuit in ngspice. Each needs the
other's result: the circuit needs the outputs of the code, and the code reads voltages of the circuit.

- Usually no output can change what the code reads: a light here, a button there. Then they take turns with
  the whole run, until the readings don't change any more.
- Where an output does lead to an input, as in a thermostat, that may never end. Then the emulator pauses at
  each change of such an output, and the circuit is calculated again before the code goes on.

Parts on I2C and SPI, and those with fast signals of their own such as a distance sensor, are emulated beside
the chip (`forge_electronics.devices` and `devices.mjs`). The circuit decides whether they are connected and
have power, but it doesn't see their signals: thousands of pulses in each second would take ngspice hours.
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
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any, Self

import numpy as np
from forge_core.errors import Cancelled, NotFound, ValidationFailed
from forge_core.schemas import Circuit, ImageRef, Model, Net, ParamValue, PinId, Ref, SimRun
from forge_core.units import Duration, Quantity
from forge_electronics.bench import PinSetting
from forge_electronics.circuit import find_component, param
from forge_electronics.devices import SEEN, Attached, attached, loud_pins, quiet_pins
from forge_electronics.netlist import MIN_GAP_S
from forge_electronics.simulation import Waveforms
from forge_parts import get_part
from forge_parts.own import base_of
from pydantic import AwareDatetime, Field, NaiveDatetime

from forge_tools.arduino import program_of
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
from forge_tools.busparts import (
    BusPart,
    Shot,
    describe,
    images,
    limits,
    seen,
    shown,
    strangers,
    to_file,
    volts_across,
)
from forge_tools.firmware import code_for, in_numbers
from forge_tools.registry import ToolContext, tool

RUNNER = Path(__file__).resolve().parents[3] / "apps" / "web" / "emulator" / "run.mjs"
MAX_RUN_S = 20.0
MAX_CHANGES = 4000  # of all pins together; more make the circuit slow to simulate
WALL_S = 90
ROUNDS = 5
MAX_TYPED = 2000  # bytes in one run
MAX_STEPS, STEPS_WALL_S = 250, 60.0
_FIRST_LOOK_S = 0.05
_CHIPS_FROM = 100
_PIN_GAP_S = 1e-6
_SAME_V = 0.02
LEVELS = ("low", "high", "off", "pullup")  # in the order of the runner's states

Change = tuple[float, int, int]
"""Time in seconds, pin number, state."""
Points = list[tuple[float, float]]
Inputs = dict[int | str, Points]
"""Points of the voltage on each pin, by its number, and across the supply of each part on a bus, by its ref:
time in seconds, volts. Straight lines connect them."""
Values = dict[Ref, dict[str, list[tuple[float, float | bool | str]]]]
"""What sensors measure: time in seconds, value. Each one holds until the next."""
Typed = list[tuple[float, bytes]]
"""Text that arrives over USB: time in seconds, bytes."""


@dataclass
class Emulated:
    changes: list[Change] = field(default_factory=list)
    serial: bytes = b""
    seconds: float = 0.0
    unheard: int = 0
    """Bytes that arrived before the code began Serial."""
    pictures: list[Shot] = field(default_factory=list)
    report: dict[str, Any] = field(default_factory=dict)
    """How the parts on the buses got on, from `buses.mjs`."""


class Emulator:
    """A board that runs a compiled program, and can pause. Use it in a `with` block."""

    def __init__(
        self,
        program: str,
        watch: Iterable[int],
        pause: Iterable[int],
        cancelled: Callable[[], bool],
        parts: list[dict[str, Any]] | None = None,
        quiet: Iterable[int] = (),
        max_changes: int = MAX_CHANGES,
        loud: Iterable[int] = (),
    ) -> None:
        node = shutil.which("node")
        if node is None or not (RUNNER.parents[1] / "node_modules" / "avr8js").exists():
            raise ValidationFailed(
                "running code needs Node.js and the packages of the web page; run pnpm install in apps/web",
                {"reason": "no_emulator"},
            )
        self.ran = Emulated()
        self._most = max_changes
        self._cancelled = cancelled
        self._log = tempfile.TemporaryFile()
        self._process = subprocess.Popen(
            [node, str(RUNNER)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=self._log
        )
        self._answers: queue.Queue[bytes] = queue.Queue()
        threading.Thread(target=self._listen, daemon=True).start()
        still = set(quiet)
        self._tell(
            {
                "hex": program,
                "watch": sorted(set(watch) - still),
                "pause": sorted(set(pause) - still),
                "quiet": sorted(still),
                "loud": sorted(set(loud)),
                "parts": parts or [],
                "max_changes": max_changes,
            }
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
        return len(self.ran.changes) >= self._most

    def go(
        self, until: float, inputs: Inputs, values: Values | None = None, typed: Typed | None = None
    ) -> Emulated:
        """Go on until this time, or until a change that it has to pause for. Returns everything so far. The
        inputs and values count from now on; `typed` comes on top of what is still on its way."""
        self._tell(
            {
                "until": until,
                "inputs": [(k, v) for k, v in inputs.items() if isinstance(k, int)],
                "supplies": [(k, v) for k, v in inputs.items() if isinstance(k, str)],
                "values": list((values or {}).items()),
                "typed": [(t, list(text)) for t, text in typed or []],
            }
        )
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
        self.ran.changes.sort(key=lambda c: c[0])  # those of quiet pins come late
        self.ran.serial += said["serial"].encode("latin-1")
        self.ran.unheard += said["unheard"]
        self.ran.seconds = said["now"]
        self.ran.report = said["parts"]
        self.ran.pictures += [
            (r, t, light, rows, more) for r, t, light, rows, more in said["parts"]["pictures"]
        ]
        return self.ran


@dataclass
class Board:
    ref: Ref
    nets: dict[int, str]
    """The net of each connected pin, by its number. Also of the outputs of chips that the code commands, such
    as a shift register, with numbers from `_CHIPS_FROM`."""
    ends: dict[int, tuple[Ref, PinId]]
    """Where the pin is in the circuit, such as ("U1", "D9")."""

    @property
    def own(self) -> list[int]:
        """The pins of the board itself, which its code can read."""
        return [n for n in self.nets if n < _CHIPS_FROM]


def _timeline(
    bench: Bench,
    board: Board,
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
            own = {".".join(board.ends[p]): PinSetting(level=LEVELS[s]) for p, s in now.items()}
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


def _states(board: Board, ran: Emulated) -> dict[int, int]:
    """What each pin does at the end."""
    return {pin: 2 for pin in board.nets} | {p: s for _, p, s in ran.changes}


def _listening(board: Board, ran: Emulated) -> set[int]:
    """The pins that the code uses as inputs, for more than a moment."""
    total, since_t, state = dict.fromkeys(board.nets, 0.0), dict.fromkeys(board.nets, 0.0), {}
    for t, p, s in [*ran.changes, *((ran.seconds, p, 0) for p in board.own)]:
        total[p] += (t - since_t[p]) * (state.get(p, 2) >= 2)
        since_t[p], state[p] = t, s
    return {p for p in board.own if total[p] > 1e-3}


def _points(waves: Waveforms, volts: Any) -> Points:
    """A curve without the points that say nothing new."""
    points = list(zip(waves.axis.tolist(), volts.tolist(), strict=True))
    kept = points[:1]
    for before, now in itertools.pairwise(points):
        if abs(now[1] - kept[-1][1]) > 0.005:
            if before != kept[-1]:
                kept.append(before)  # where the change begins
            kept.append(now)
    return [(max(t, 0.0), round(v, 4)) for t, v in kept]


def _reads(board: Board, pins: Iterable[int], parts: list[Attached], waves: Waveforms) -> Inputs:
    """The voltages on these pins and across these parts."""
    out: Inputs = {pin: _points(waves, waves.channels[f"V({board.nets[pin]})"]) for pin in pins}
    return out | {p.ref: _points(waves, volts_across(p, waves)) for p in parts if p.supply}


def _measured(bench: Bench, parts: list[Attached], moments: list[tuple[float, list[BenchChange]]]) -> Values:
    """What the sensors measure during the run, as the draft and the moments say."""
    circuit = bench.circuit
    states, _ = perform(bench.model_copy(deep=True), [], moments)
    out: Values = {}
    for p in parts:
        instance = find_component(circuit, p.ref)
        for reading in p.device.readings:
            always = [param(instance, get_part(instance.component_id), reading.name)] * (len(moments) + 1)
            values = states.get((p.ref, reading.name), always)
            out.setdefault(p.ref, {})[reading.name] = [
                (t, plain(v, reading.unit))
                for t, v in zip([0.0, *(t for t, _ in moments)], values, strict=True)
                if v is not None
            ]
    return out


def plain(value: ParamValue, unit: str) -> float | bool | str:
    """A setting as the emulator gets it."""
    return value.m_as(unit) if isinstance(value, Quantity) else value


def emulated_parts(board: Board, parts: list[Attached], clock: datetime | None) -> list[dict[str, Any]]:
    """For `buses.mjs`."""
    numbers = {end: n for n, end in board.ends.items()}
    start = clock.replace(tzinfo=UTC).timestamp() * 1000 if clock else None  # as the clock shows it, no zone
    return [
        {
            "ref": p.ref, "chip": p.device.chip, "address": p.address,
            "supply": limits(p) if p.supply else None,
            "pins": p.pins if p.device.on_spi else None, "from": p.after, "settings": p.settings,
            "lines": {n: (pin, n in p.held) for n, pin in p.pins.items()} if p.device.lines else None,
            "clock": start if p.device.clock else None, "inputs": p.inputs,
            "outputs": {o: numbers[p.ref, o] for o in p.device.outputs if (p.ref, o) in numbers},
        }
        for p in parts
    ]  # fmt: skip


def _alike(a: Inputs, b: Inputs, seconds: float) -> bool:
    """Whether the code reads the same. A step may come a moment earlier or later."""
    grid = np.linspace(0, seconds, 5000)

    def on_grid(points: Points | None):
        if not points:
            return np.zeros(len(grid))
        t, v = np.array(points).T
        return np.interp(grid, t, v)

    pins = a.keys() | b.keys()
    return all(np.mean(np.abs(on_grid(a.get(p)) - on_grid(b.get(p))) > _SAME_V) < 0.003 for p in pins)


def linked_pins(circuit: Circuit, board: Board, parts: list[Attached]) -> set[int]:
    """The pins that lead to another pin of the board through parts, and those that they lead to, not counting
    ground and the supplies. A signal never leaves a part through an input. The emulator itself connects the
    pins of parts on a bus."""
    left_out = {board.ref, *(p.ref for p in parts)}
    kinds = {(c.ref, p.id): p.kind for c in circuit.components for p in c.pins}
    fixed = {n.name for n in circuit.nets if n.kind in ("ground", "power") or _is_supply(circuit, n)}
    # Each light in one of these is on its own when the leg they share is at ground or a supply.
    lights = {c.ref for c in circuit.components if base_of(c.component_id) in SEEN}
    left_out |= {p.ref for n in circuit.nets if n.name in fixed for p in n.pins if p.ref in lights}
    into: dict[str, set[Ref]] = {}
    out_of: dict[Ref, set[str]] = {}
    for net in circuit.nets:
        if net.name in fixed:
            continue
        for p in net.pins:
            if p.ref in left_out:
                continue
            if kinds.get((p.ref, p.pin)) != "output":
                into.setdefault(net.name, set()).add(p.ref)
            if kinds.get((p.ref, p.pin)) != "input":
                out_of.setdefault(p.ref, set()).add(net.name)

    def reached(start: str) -> set[str]:
        found, todo = {start}, [start]
        while todo:
            for ref in into.get(todo.pop(), ()):
                new = out_of.get(ref, set()) - found
                found |= new
                todo += new
        return found

    linked: set[int] = set()
    for pin, net in board.nets.items():
        nets = reached(net)
        others = {other for other in board.own if other != pin and board.nets[other] in nets}
        linked |= others | ({pin} if others else set())
    return linked


def _is_supply(circuit: Circuit, net: Net) -> bool:
    parts = {c.ref: c for c in circuit.components}
    kinds = {k.kind for p in net.pins for k in parts[p.ref].pins if k.id == p.pin}
    return bool(kinds & {"ground", "power_in", "power_out"})


class TypedText(Model):
    """Text sent to the board, as with the Serial Monitor of the Arduino IDE."""

    at: Duration = Field(description="Time since the start of the run. Send it after Serial.begin")
    text: Annotated[str, Field(min_length=1, max_length=1000)] = Field(
        description="Exactly what is sent. The Serial Monitor adds a line end, so usually end with one too"
    )


class FirmwareRunIn(Model):
    ref: Ref = Field(description="The board, such as U1")
    length: Duration = Field(
        default=Quantity(value=5, unit="s"), description="In the time of the board, at most 20 s"
    )
    before: list[BenchChange] = Field(
        default_factory=list,
        description="Settings at the start, where they differ from the draft's, such as U2.temperature",
    )
    moments: Annotated[list[BenchMoment], Field(max_length=100)] = Field(
        default_factory=list,
        description="What somebody does with the switches and knobs meanwhile, such as pressing a button at "
        "1 s and letting go at 1.2 s. Also what sensors measure from then on, such as U2.temperature",
    )
    serial_input: Annotated[list[TypedText], Field(max_length=100)] = Field(
        default_factory=list, description="Text for Serial.read, in order"
    )
    clock: AwareDatetime | NaiveDatetime | None = Field(
        default=None,
        description="What clock parts (DS3231) show at the start, such as 2025-06-30T12:00:00; a time zone "
        "is ignored. Without it they are like new: never set, at 2000-01-01 00:00:00",
    )
    title: Annotated[str, Field(min_length=1, max_length=80)] | None = None


class FirmwareRunOut(Model):
    run: SimRun
    serial: str = Field(description="What the code printed with Serial")
    seconds: float = Field(description="How long it ran; shorter than asked if the pins changed too often")
    settled: bool = Field(description="False if code and circuit didn't agree in the end; don't trust it")
    parts: list[BusPart] = Field(description="Displays, sensors and other modules: did they answer?")
    images: list[ImageRef] = Field(description="What each display shows at the end")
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
    and turn knobs. The user can watch the result under Recordings. Displays, sensors, buzzers, colour LEDs
    and keypads answer the code if they are connected well; the electronics page of the playbook lists them,
    with how to talk to each one without a library. Their controls, such as U2.temperature or U2.distance, set
    what they measure. `serial_input` is text for Serial.read. It's a run of the draft, so it is no evidence
    for a gate."""
    seconds = inp.length.m_as("s")
    if not 0.01 <= seconds <= MAX_RUN_S:
        raise ValidationFailed(f"a run must last between 10 ms and {MAX_RUN_S:g} s")
    moments = [(m.at.m_as("s"), m.changes) for m in inp.moments]
    order = [0.0, *(t for t, _ in moments), seconds]
    if any(b - a < MIN_GAP_S for a, b in zip(order, order[1:], strict=False)):
        raise ValidationFailed("the moments must be in order, inside the run, and at least 20 us apart")
    code = code_for(ctx.project, inp.ref)
    bench = current_bench(ctx.project)
    numbers = {pin: in_numbers(name) for pin, name in code.pins.items()}
    every = attached(bench.circuit, inp.ref, numbers)
    board = connected_board(bench.circuit, inp.ref, code.pins, every)
    decided = {".".join(end): end[0] for end in board.ends.values()}
    for change in itertools.chain(inp.before, *(m for _, m in moments)):
        own = inp.ref if change.control.startswith(f"{inp.ref}.") else None
        if ref := decided.get(change.control, own):
            raise ValidationFailed(f"the code decides what the pins of {ref} do, so moments can't set them")
    perform(bench, inp.before, [])
    typed = [(t.at.m_as("s"), t.text.encode()) for t in inp.serial_input]
    at = [t for t, _ in typed]
    if at != sorted(at) or any(not 0 <= t < seconds for t in at):
        raise ValidationFailed("the texts for Serial must be in order and inside the run")
    if sum(len(text) for _, text in typed) > MAX_TYPED:
        raise ValidationFailed(f"the texts for Serial can have {MAX_TYPED} bytes together")
    parts = [p for p in every if p.problem is None]  # the others can't answer, whatever the code does
    quiet = quiet_pins(bench.circuit, inp.ref, numbers, parts) & board.nets.keys()
    loud = loud_pins(parts) & quiet
    values = _measured(bench, parts, moments)
    emulated = emulated_parts(board, parts, inp.clock)

    ctx.progress(0.05, "compiling")
    program = program_of(inp.ref, code.text, code.board, lambda: ctx.cancelled)

    def circuit(ran: Emulated, length: float):
        copy = bench.model_copy(deep=True)
        used = [m for m in moments if m[0] < length - MIN_GAP_S]
        play = plan(copy, *_timeline(copy, board, ran, used, length), length, check_all=True)
        if play is None:
            raise ValidationFailed("nothing is connected yet, so there is nothing to run")
        return copy, play, *simulate_play(ctx, play)

    def stop() -> bool:
        return ctx.cancelled

    linked = linked_pins(bench.circuit, board, every)
    settled, hurried = True, False
    if linked:
        # An output may lead to an input, so the circuit answers after every change of such a pin.
        begun = time.monotonic()
        with Emulator(program, board.nets, linked, stop, emulated, quiet, loud=loud) as emulator:
            ran, steps, sending = emulator.ran, 0, typed
            while True:
                ctx.check_cancelled()
                ctx.progress(0.1 + 0.8 * ran.seconds / seconds, "running the code and the circuit")
                final, play, waves, checks, assumptions = circuit(ran, seconds)
                if ran.seconds >= seconds or emulator.full or hurried:
                    break
                now = _states(board, ran)
                used = [p for p in board.own if p in linked or now[p] >= 2]
                reads = _reads(board, used, parts, since(waves, play.hidden))
                ran, steps, sending = emulator.go(seconds, reads, values, sending), steps + 1, []
                hurried = steps >= MAX_STEPS or time.monotonic() - begun > STEPS_WALL_S
        if ran.seconds < seconds:
            seconds = ran.seconds
            final, play, waves, checks, assumptions = circuit(ran, seconds)
    else:
        # A first look shows which pins are inputs, so that the circuit can tell what they read.
        with Emulator(program, board.nets, (), stop, emulated, quiet, loud=loud) as emulator:
            ran = emulator.go(min(_FIRST_LOOK_S, seconds), {})
        _, play, waves, _, _ = circuit(ran, seconds)
        inputs, turn = _reads(board, _listening(board, ran), parts, since(waves, play.hidden)), 0
        while True:
            ctx.check_cancelled()
            ctx.progress(0.1 + 0.8 * turn / ROUNDS, "running the code and the circuit")
            with Emulator(program, board.nets, (), stop, emulated, quiet, loud=loud) as emulator:
                ran = emulator.go(seconds, inputs, values, typed)
            seconds = ran.seconds
            final, play, waves, checks, assumptions = circuit(ran, seconds)
            reads = _reads(board, _listening(board, ran), parts, since(waves, play.hidden))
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
    if ran.unheard:
        notes.append(
            f"{ran.unheard} characters came before the code had called Serial.begin, so the board missed "
            "them. Send them later."
        )
    notes += strangers(bench.circuit, every, ran.report)
    displays = shown(every, ran.pictures, seconds) + seen(final.circuit, since(waves, play.hidden), seconds)
    kept = keep_run(
        ctx, final.circuit, play, waves, checks,
        [
            *notes,
            "The code ran in an emulator of the ATmega328P chip (avr8js)",
            *(["Displays, sensors and other modules were emulated by their datasheets, without noise or "
               "errors. The graphs don't show the pulses on their wires"] if every else []),
            *assumptions,
        ],
        inp.title or f"Code of {inp.ref}", seconds,
        {"code": code.revision, **({"displays": ", ".join(d.ref for d in displays)} if displays else {})},
        to_file(displays),
    )  # fmt: skip
    return FirmwareRunOut(
        run=kept,
        serial=ran.serial.decode(errors="replace"),
        seconds=seconds,
        settled=settled,
        parts=describe(every, ran.report, since(waves, play.hidden), {n: pin for pin, n in numbers.items()}),
        images=images(ctx.project, kept.id, displays, seconds),
        notes=notes,
    )


def connected_board(circuit: Circuit, ref: Ref, pins: dict[str, str], parts: list[Attached]) -> Board:
    """`parts` are those that the code can command. Outputs of one with a mistake in its wires stay open."""
    nets = {(p.ref, p.pin): n for n in circuit.nets for p in n.pins if len(n.pins) > 1}
    found = {in_numbers(code): (pin, nets[ref, pin].name) for pin, code in pins.items() if (ref, pin) in nets}
    if not found:
        raise NotFound(f"no pin of {ref} is connected yet, so nobody could see what the code does")
    ends = {n: (ref, pin) for n, (pin, _) in found.items()}
    outputs = [(p.ref, o) for p in parts for o in p.device.outputs if (p.ref, o) in nets]
    ends |= dict(enumerate(outputs, _CHIPS_FROM))
    return Board(ref, {n: nets[end].name for n, end in ends.items()}, ends)
