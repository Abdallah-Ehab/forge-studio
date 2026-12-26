"""Live code: the program of an Arduino and its circuit run side by side, for as long as somebody watches, and
they can press buttons, turn knobs and type meanwhile. `coderuns` calculates a whole run instead.

Both go forward together in short steps. The emulator runs the code for one step, with the voltages that the
circuit had at the end of the step before. Then ngspice goes over the same step, with what the pins did.
"""

import base64
import contextlib
import math
import threading
import time
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Annotated, Any

import numpy as np
from forge_core.errors import ForgeError, NotFound, ValidationFailed
from forge_core.schemas import Circuit, Id, Model, Ref, SimCheck, SimKind
from forge_core.units import Quantity
from forge_electronics.bench import Control, ControlValue, PinSetting, controls, operate
from forge_electronics.checks import run_checks
from forge_electronics.circuit import find_component, param
from forge_electronics.devices import Attached, attached, loud_pins, quiet_pins
from forge_electronics.live import MAX_S, SAMPLE_S, LiveCircuit
from forge_electronics.netlist import Analysis
from forge_electronics.simulation import Waveforms
from forge_electronics.sketch import runnable
from forge_parts import get_part
from pydantic import AwareDatetime, Field, NaiveDatetime

from forge_tools.arduino import program_of
from forge_tools.bench import Bench, BenchChange, current_bench, describe_check, remember_controls
from forge_tools.busparts import BusPart, Display, Picture, Shot, describe, look_at, seen, shown, strangers
from forge_tools.coderuns import (
    LEVELS,
    Board,
    Emulated,
    Emulator,
    Inputs,
    Typed,
    Values,
    connected_board,
    emulated_parts,
    linked_pins,
    plain,
)
from forge_tools.firmware import code_for, in_numbers
from forge_tools.registry import ToolContext, tool

STEP_S = 0.02
LEFT_ALONE_S = 8.0
"""A session ends by itself when nobody has asked for its samples for this long."""
_WAIT_S = 0.12
_ANSWER_S = 2e-6  # how long the circuit has to answer a pin that has changed
_MOST_PAUSES = 25  # in each step
_CHECK_S = 0.5  # how much of the past the limits are checked on
_LIGHT_SAMPLES = 8  # the eye sees the mean of fast signals
_MOST_SESSIONS = 3
_MOST_CHANGES = 100_000_000
_SHORTEST_PERIOD_S = 2e-4
_EVERY_TURN = -1
"""No real pin. The emulator pauses at each new input as soon as there is any pin to pause for."""


@dataclass
class Program:
    """The code of a board, compiled, with what it is connected to."""

    board: Board
    hex: str
    every: list[Attached]
    """The parts on I2C and SPI."""
    parts: list[Attached]
    """Those that can answer."""
    quiet: set[int]
    numbers: dict[str, int]
    """The pins of the board as in code."""
    clock: Any = None


def program_for(ctx: ToolContext, bench: Bench, ref: Ref, clock: Any = None) -> Program:
    """Compile the saved code of a board. Raises ValidationFailed if it has mistakes."""
    code = code_for(ctx.project, ref)
    numbers = {pin: in_numbers(name) for pin, name in code.pins.items()}
    every = attached(bench.circuit, ref, numbers)
    board = connected_board(bench.circuit, ref, code.pins, every)
    parts = [p for p in every if p.problem is None]
    quiet = quiet_pins(bench.circuit, ref, numbers, parts) & board.nets.keys()
    ctx.progress(0.2, "compiling", record=False)
    program = program_of(ref, code.text, code.board, lambda: ctx.cancelled)
    return Program(board, program, every, parts, quiet, numbers, clock)


class Engine:
    """A circuit that goes on step by step, with the code of a board if there is a `program`. Without one,
    the pins of controllers do what the draft says. Call `close` in the end."""

    step_s = STEP_S
    edge_s = 1e-7
    """How long an output takes to change, if nobody has to know at once."""

    def __init__(self, bench: Bench, program: Program | None, cancelled: Callable[[], bool]) -> None:
        self.program = program
        self.circuit, self.unfinished = runnable(bench.circuit)
        self.t = 0.0
        self.operated: dict[str, BenchChange] = {}
        self.pins: dict[int, tuple[Ref, str]] = {}
        self._by_hand: dict[str, PinSetting] = {}
        self._now: dict[str, str] = {}
        self.library = {c.ref: get_part(c.component_id) for c in self.circuit.components}
        """The library's data of each part. To ask for it again at every step would take long."""
        changing, hand = {}, []
        for control in controls(self.circuit, bench.pins):
            name = control.id.removeprefix(f"{control.ref}.")
            if isinstance(control.value, PinSetting):
                if program is None:
                    hand.append((control.ref, name))
                    self._by_hand[control.id] = control.value
                continue
            if control.reading:
                continue
            instance = find_component(self.circuit, control.ref)
            value = param(instance, get_part(instance.component_id), name)
            if value is not None:
                changing[control.ref, name] = value
        self.linked: set[int] = set()
        if program:
            board = program.board
            there = {(p.ref, p.pin) for n in self.circuit.nets for p in n.pins}
            self.pins = {n: end for n, end in board.ends.items() if end in there}
            self.linked = linked_pins(self.circuit, board, program.every)
            hand = list(self.pins.values())
        self.live = self.open(changing, hand)
        self.emulator: Emulator | None = None
        try:
            if program:
                self.emulator = Emulator(
                    program.hex,
                    program.board.nets,
                    self.linked | {_EVERY_TURN},
                    cancelled,
                    emulated_parts(program.board, program.parts, program.clock),
                    program.quiet,
                    _MOST_CHANGES,
                    loud_pins(program.parts) & program.quiet,
                )
        except BaseException:
            self.live.close()
            raise

    def open(self, changing: dict[tuple[Ref, str], Any], pins: list[tuple[Ref, str]]) -> LiveCircuit:
        return LiveCircuit(self.circuit, changing, pins)

    def close(self) -> None:
        self.live.close()
        if self.emulator:
            self.emulator.__exit__()

    @property
    def said(self) -> Emulated:
        """What the code did. Whoever has read `serial` and `pictures` may empty them."""
        return self.emulator.ran if self.emulator else Emulated()

    def controls(self) -> list[Control]:
        """What a person can operate meanwhile."""
        found = controls(self.circuit, self._by_hand)
        return [c for c in found if c.kind != "pin" or c.id in self._by_hand]

    def refuse(self, change: BenchChange) -> None:
        """Raise ValidationFailed if this can't be operated now."""
        if change.control not in {c.id for c in self.controls()}:
            raise ValidationFailed(f"{change.control} can't be operated while the code runs")
        if isinstance(change.value, PinSetting) and change.value.level == "pwm":
            if change.value.frequency.m_as("Hz") * _SHORTEST_PERIOD_S > 1.001:
                most = 1 / _SHORTEST_PERIOD_S / 1000
                raise ValidationFailed(f"{change.control}: PWM can have at most {most:g} kHz here")
        operate(self.circuit.model_copy(deep=True), dict(self._by_hand), change.control, change.value)

    def forward(self, changes: list[BenchChange], typed: Typed) -> list[Any]:
        """Go one step on, with the changes that somebody made. Returns the new samples."""
        edges: list[list[Any]] = []
        for change in changes:
            self.operated[change.control] = change
            edges += self.operate(change.control, change.value)
        until = round(self.t + self.step_s, 9)
        if self.emulator:
            self.t, rows = self._together(self.emulator, until, edges, typed)
            return rows
        self.t, edges = until, edges + self._hands(self.live.t, until)
        return [self.on(until, edges)]

    def operate(self, control: str, value: ControlValue) -> list[list[Any]]:
        ref, old = operate(self.circuit, self._by_hand, control, value)
        edges: list[list[Any]] = []
        for name in old:
            if (ref, name) in self.live.changing:
                now = find_component(self.circuit, ref).params[name]
                edges += self.live.value_edges(self.live.t + self.soon, ref, name, now)
        return edges

    soon = 1e-6
    """How long after the present a change comes."""

    def on(self, until: float, edges: list[list[Any]]) -> Any:
        """The circuit goes on until this time. Returns its samples."""
        return self.live.step(until, edges)

    def _hands(self, start: float, until: float) -> list[list[Any]]:
        """What pins do that a person has set, also the pulses of those with PWM."""
        edges: list[list[Any]] = []
        for key, setting in self._by_hand.items():
            ref, _, pin = key.partition(".")
            if setting.level != "pwm":
                if self._now.get(key, "off") != setting.level:
                    edges += self.live.pin_edges(start + self.soon, ref, pin, setting.level)
                    self._now[key] = setting.level
                continue
            period = 1 / setting.frequency.m_as("Hz")
            for n in range(math.floor(start / period), math.ceil(until / period) + 1):
                for at, level in ((n * period, "high"), ((n + setting.duty) * period, "low")):
                    if start <= at < until:
                        edges += self.live.pin_edges(max(at, start + self.soon), ref, pin, level, self.edge_s)
            self._now[key] = "pwm"
        return edges

    def _readings(self, program: Program) -> Values:
        """What the sensors measure now."""
        out: Values = {}
        for p in program.parts:
            instance = find_component(self.circuit, p.ref)
            for r in p.device.readings:
                value = param(instance, self.library[p.ref], r.name)
                if value is not None:
                    out.setdefault(p.ref, {})[r.name] = [(self.live.t, plain(value, r.unit))]
        return out

    def _voltages(self, program: Program) -> Inputs:
        volts, now = self.live.last, self.live.t
        board = program.board
        out: Inputs = {pin: [(now, volts[f"V({board.nets[pin]})"])] for pin in board.own if pin in self.pins}
        for p in program.parts:
            if p.supply is None:
                continue
            out[p.ref] = [(now, volts[f"V({p.supply[0]})"] - volts[f"V({p.supply[1]})"])]
        return out

    def takes(self, t: float, pin: int, state: int) -> bool:
        """Whether a change of an output goes another way than through the circuit."""
        return False

    def _together(
        self, emulator: Emulator, until: float, edges: list[list[Any]], typed: Typed
    ) -> tuple[float, list[Any]]:
        """Returns the time in the end, and the new samples.

        The emulator pauses when a pin becomes an input, or when an output changes that leads to an input. The
        code may read the pin in the next microsecond, so the circuit has to answer first."""
        assert self.program is not None
        rows = []
        for _ in range(_MOST_PAUSES):
            ran = emulator.go(until, self._voltages(self.program), self._readings(self.program), typed)
            moved, ran.changes, typed = ran.changes, [], []
            for t, pin, state in moved:
                if pin in self.pins and not self.takes(t, pin, state):
                    at = min(max(t, self.live.t + 1e-7), until)
                    over = self.edge_s if pin not in self.linked and state < 2 else 1e-7
                    ref, name = self.pins[pin]
                    edges += self.live.pin_edges(at, ref, name, LEVELS[state], over)
            paused = ran.seconds < until - 2 * _ANSWER_S
            rows.append(self.on(ran.seconds + _ANSWER_S if paused else until, edges))
            edges = []
            if not paused:
                return until, rows
        return self.live.t, rows  # too many questions for one step; the next one goes on from here


PRESS_S = 0.06
"""A button stays pressed for at least this long, as with a quick finger."""


def _slides(value: ControlValue) -> bool:
    """Whether this comes from something that moves without steps, so that only its last place counts."""
    if isinstance(value, PinSetting):
        return value.level == "pwm"
    return isinstance(value, int | float) and not isinstance(value, bool)


Factory = Callable[[Bench, Program | None, Callable[[], bool]], Engine]


class Session(threading.Thread):
    """An engine that keeps running, not faster than real time, while somebody watches."""

    def __init__(self, project: str, bench: Bench, program: Program | None, engine: Factory) -> None:
        super().__init__(daemon=True, name=f"live-{project}")
        self.id = f"live-{uuid.uuid4().hex[:10]}"
        self.project, self.program = project, program
        self.first = 0
        self.lock = threading.Condition()
        self.waiting: list[BenchChange] = []
        self.queue: list[BenchChange] = []
        self.operated_at: dict[str, float] = {}
        self.typed: list[bytes] = []
        self.t = self.sent_to = 0.0
        self.rows: list[Any] = []
        self.recent = np.zeros((0, 0), dtype="<f4")
        self.serial = b""
        self.pictures: list[Shot] = []
        self.seen: dict[Ref, Shot] = {}
        self.report: dict[str, Any] = {}
        self.checks: list[SimCheck] = []
        self.speed = 1.0
        self.ended: str | None = None
        self.asked = time.monotonic()
        self.stopping = False
        self.engine = engine(bench, program, lambda: self.stopping)
        self.circuit, self.live = self.engine.circuit, self.engine.live

    def _due(self, changes: list[BenchChange]) -> list[BenchChange]:
        """What to operate now. A short click can come as a press and a release at once, and code that looks
        at a button now and then would never see it. So what isn't a slider stays for a moment."""
        for change in changes:
            of_same = [n for n, c in enumerate(self.queue) if c.control == change.control]
            if of_same and _slides(change.value) and _slides(self.queue[of_same[-1]].value):
                self.queue[of_same[-1]] = change  # only where a slider is now counts
            else:
                self.queue.append(change)
        due, later = {}, []
        waits: set[str] = set()
        for change in self.queue:
            since = self.engine.t - self.operated_at.get(change.control, -1.0)
            early = not _slides(change.value) and since < PRESS_S - 1e-9
            if change.control in waits or change.control in due or early:
                waits.add(change.control)
                later.append(change)
            else:
                due[change.control] = change
                self.operated_at[change.control] = self.engine.t
        self.queue = later
        return list(due.values())

    def left(self) -> list[BenchChange]:
        """How somebody left the controls, for the time after this run."""
        return [*self.engine.operated.values(), *self.queue, *self.waiting]

    def end(self, why: str | None = None) -> None:
        with self.lock:
            self.stopping = True
            self.ended = self.ended or why
            self.lock.notify_all()

    def run(self) -> None:
        try:
            self._go()
        except ForgeError as exc:
            if not self.stopping:
                self.end(exc.message)
        except Exception as exc:
            self.end(f"{type(exc).__name__}: {exc}")
        finally:
            self.end("stopped")
            self.engine.close()

    def _go(self) -> None:
        begun, slowest = time.monotonic(), time.monotonic()
        window = [(0.0, begun)]
        while not self.stopping:
            if self.t >= MAX_S - 1:
                self.end(f"Live mode stops after {MAX_S / 60:.0f} minutes. Start it again to go on.")
                return
            if time.monotonic() - self.asked > LEFT_ALONE_S:
                self.end("Nobody was watching any more.")
                return
            with self.lock:
                changes, self.waiting = self.waiting, []
                typed, self.typed = self.typed, []
            rows = self.engine.forward(self._due(changes), [(self.t, text) for text in typed])
            until, ran = self.engine.t, self.engine.said
            with self.lock:
                self.t = until
                self.rows += rows
                keep = round(_CHECK_S / SAMPLE_S)
                self.recent = np.concatenate([self.recent, *rows] if len(self.recent) else rows)[-keep:]
                self.serial += ran.serial
                self.pictures += ran.pictures + self._lights()
                self.report = ran.report
                self.lock.notify_all()
            ran.serial, ran.pictures = b"", []
            now = time.monotonic()
            if len(window) == 1 and window[0][0] == 0:  # the first step also starts everything
                begun, window = now - until, [(until, now)]
            window = [w for w in window if now - w[1] < 1.5] + [(until, now)]
            if now - window[0][1] > 0.2:
                self.speed = (until - window[0][0]) / (now - window[0][1])
            if now - slowest > _CHECK_S:
                slowest = now
                self._check()
            # Not faster than real time. After a slow part, time doesn't hurry to catch up.
            ahead = until - (now - begun)
            if ahead > 0:
                time.sleep(ahead)
            else:
                begun = now - until

    def _lights(self) -> list[Shot]:
        """What parts show by their current alone, if that has changed."""
        last = self.recent[-_LIGHT_SAMPLES:]
        if not len(last):
            return []
        channels = {name: last[:, n] for n, name in enumerate(self.live.channels)}
        dark: Shot = ("", 0.0, 0.0, "", {})
        shots = look_at(self.circuit, {name: float(v.mean()) for name, v in channels.items()}, self.t)
        out = [s for s in shots if s[2:] != self.seen.get(s[0], dark)[2:]]
        self.seen |= {s[0]: s for s in out}
        return out

    def last_waves(self) -> Waveforms:
        recent = self.recent if len(self.recent) else np.zeros((1, len(self.live.channels)))
        return waves_of(self.live, recent)

    def _check(self) -> None:
        """The limits of the parts, on the last moments."""
        self.checks = limits_of(self.circuit, self.last_waves()) or self.checks


def waves_of(live: LiveCircuit, rows: Any) -> Waveforms:
    channels = {name: rows[:, n] for n, name in enumerate(live.channels)}
    return Waveforms(SimKind.SPICE_TRAN, np.arange(len(rows)) * SAMPLE_S, channels, live.netlist)


def limits_of(circuit: Circuit, waves: Waveforms) -> list[SimCheck]:
    """Whether every part stays inside its limits. Nothing if that can't be said."""
    if len(waves.axis) < 10:
        return []
    length = Quantity(value=float(waves.axis[-1]), unit="s")
    with contextlib.suppress(ForgeError):
        return run_checks(circuit, waves, Analysis(stop_time=length))
    return []


_sessions: dict[str, Session] = {}
"""Also those of the whole machine, from `machine.py`."""
_guard = threading.Lock()
_starting = threading.Lock()
"""Held while a session starts, so that two at once can't both find room."""


def find_session(ctx: ToolContext, session_id: str) -> Session:
    session = _sessions.get(session_id)
    if session is None or session.project != ctx.project.id:
        raise NotFound("this live run has ended; start it again")
    return session


def begin(project: str, bench: Bench, program: Program | None, engine: Factory) -> Session:
    """Start a session in place of the one that the project may have."""
    with _starting:
        for old in [s for s in _all() if s.project == project or not s.is_alive()]:
            _drop(old)
        if len(_all()) >= _MOST_SESSIONS:
            raise ValidationFailed("live runs are already going on in other projects; stop one there first")
        session = Session(project, bench, program, engine)
        with _guard:
            _sessions[session.id] = session
        session.start()
    return session


def _all() -> list[Session]:
    with _guard:
        return list(_sessions.values())


def leave_running(ctx: ToolContext) -> None:
    """End the live run that this project may have, before another one reads the draft: that one begins with
    the switches and knobs as they were left."""
    for old in _all():
        if old.project == ctx.project.id and old.is_alive():
            _drop(old)
            remember_controls(ctx, old.left())


def _drop(session: Session) -> None:
    session.end()
    session.join(timeout=5)
    with _guard:
        _sessions.pop(session.id, None)


class LiveStartIn(Model):
    ref: Ref = Field(description="The board, such as U1")
    clock: AwareDatetime | NaiveDatetime | None = Field(
        default=None, description="What clock parts show at the start, as for firmware_run"
    )


class LiveStartOut(Model):
    session_id: Id
    channels: list[str]
    dt: float = Field(description="Seconds between two samples")
    displays: list[Display]
    unfinished: list[str]


@tool(
    name="firmware_live_start",
    title="Start live code",
    read_only=True,
    destructive=False,
    long_running=True,
    recorded=False,
    for_app=True,
)
def firmware_live_start(ctx: ToolContext, inp: LiveStartIn) -> LiveStartOut:
    """Start the saved program of an Arduino Uno or Nano together with the user's circuit draft, and keep both
    running. For the app, where a person presses buttons and watches; it stops by itself when nobody asks for
    samples. To find out what code does, use firmware_run: it is exact, can be repeated, and is kept."""
    store = ctx.project
    leave_running(ctx)
    bench = current_bench(store)
    program = program_for(ctx, bench, inp.ref, inp.clock)
    session = begin(store.id, bench, program, Engine)
    return LiveStartOut(
        session_id=session.id,
        channels=session.live.channels,
        dt=SAMPLE_S,
        displays=shown(program.every, [], 0) + seen(session.circuit, None, 0),
        unfinished=session.engine.unfinished,
    )


class LiveStepIn(Model):
    session_id: Id
    changes: list[BenchChange] = Field(default_factory=list, description="Controls to operate now")
    text: Annotated[str, Field(max_length=1000)] | None = Field(default=None, description="For Serial.read")


class LivePicture(Picture):
    ref: Ref


class LiveStepOut(Model):
    first: int = Field(description="Number of the first sample")
    samples: str = Field(description="Base64 of 32-bit floats: a row per sample, a column per channel")
    serial: str = Field(description="What the code printed since the last call")
    pictures: list[LivePicture] = Field(description="New pictures of the displays")
    speed: float = Field(description="1 is real time")
    problems: list[str]
    checks: list[SimCheck]
    parts: list[BusPart]
    ended: str | None = Field(description="Why it has stopped, if it has")


@tool(
    name="firmware_live_step",
    title="Follow live code",
    read_only=True,
    destructive=False,
    recorded=False,
    for_app=True,
)
def firmware_live_step(ctx: ToolContext, inp: LiveStepIn) -> LiveStepOut:
    """For the app: operate controls of a live run, and get what happened since the last call. It waits a
    moment for new samples."""
    session = find_session(ctx, inp.session_id)
    return follow(ctx, session, inp)


def follow(ctx: ToolContext, session: Session, inp: LiveStepIn) -> LiveStepOut:
    """Operate the controls, wait for new samples, and hand out what happened since the last time."""
    for change in inp.changes:
        session.engine.refuse(change)
    with session.lock:
        session.asked = time.monotonic()
        session.waiting += inp.changes
        if inp.text:
            session.typed.append(inp.text.encode())
        session.lock.wait_for(lambda: session.t - session.sent_to >= 0.04 or session.ended, timeout=_WAIT_S)
        rows, session.rows = session.rows, []
        serial, session.serial = session.serial, b""
        pictures, session.pictures = session.pictures, []
        first = session.first
        session.first += sum(len(r) for r in rows)
        session.sent_to = session.t
        checks, report = session.checks, session.report
    joined = np.concatenate(rows) if rows else np.zeros((0, 0), dtype="<f4")
    parts, strange, program = [], [], session.program
    if report and program:
        names = {n: p for p, n in program.numbers.items()}
        parts = describe(program.every, report, session.last_waves(), names)
        strange = strangers(session.circuit, program.every, report)
    if session.ended:
        _drop(session)
        remember_controls(ctx, session.left())
    failed = [describe_check(c) for c in checks if not c.passed]
    return LiveStepOut(
        first=first,
        samples=base64.b64encode(joined.tobytes()).decode(),
        serial=serial.decode(errors="replace"),
        pictures=[
            LivePicture(ref=r, at=Quantity(value=round(t, 4), unit="s"), light=light, rows=rows_, **more)
            for r, t, light, rows_, more in pictures
        ],
        speed=round(session.speed, 3),
        problems=list(dict.fromkeys([*failed, *strange])),
        checks=checks,
        parts=parts,
        ended=session.ended,
    )


class LiveStopIn(Model):
    session_id: Id
    changes: list[BenchChange] = Field(default_factory=list, description="Controls operated just before")


class LiveStopOut(Model):
    stopped: bool


@tool(
    name="firmware_live_stop",
    title="Stop live code",
    read_only=True,
    destructive=False,
    recorded=False,
    for_app=True,
)
def firmware_live_stop(ctx: ToolContext, inp: LiveStopIn) -> LiveStopOut:
    """For the app: end a live run. The draft keeps the switches and knobs as they were left."""
    return LiveStopOut(stopped=stop_session(ctx, inp.session_id, inp.changes))


def stop_session(ctx: ToolContext, session_id: str, changes: Sequence[BenchChange] = ()) -> bool:
    """End a session, and leave the controls of the draft as they are now."""
    try:
        session = find_session(ctx, session_id)
    except NotFound:
        return False
    _drop(session)
    remember_controls(ctx, [*session.left(), *changes])
    return True
