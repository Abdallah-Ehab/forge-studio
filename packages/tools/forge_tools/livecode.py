"""Live code: the program of an Arduino and its circuit run side by side, for as long as somebody watches, and
they can press buttons, turn knobs and type meanwhile. `coderuns` calculates a whole run instead.

Both go forward together in short steps. The emulator runs the code for one step, with the voltages that the
circuit had at the end of the step before. Then ngspice goes over the same step, with what the pins did.
"""

import base64
import contextlib
import threading
import time
import uuid
from typing import Annotated, Any

import numpy as np
from forge_core.errors import ForgeError, NotFound, ValidationFailed
from forge_core.schemas import Id, Model, Ref, SimCheck, SimKind
from forge_core.units import Quantity
from forge_electronics.bench import controls, operate
from forge_electronics.checks import run_checks
from forge_electronics.circuit import find_component, param
from forge_electronics.devices import Attached, attached, quiet_pins
from forge_electronics.live import MAX_S, SAMPLE_S, LiveCircuit
from forge_electronics.netlist import Analysis
from forge_electronics.simulation import Waveforms
from forge_electronics.sketch import runnable
from forge_parts import get_part
from pydantic import AwareDatetime, Field, NaiveDatetime

from forge_tools.arduino import build_sketch
from forge_tools.bench import Bench, BenchChange, current_bench, describe_check, remember_controls
from forge_tools.busparts import BusPart, Display, Picture, describe, shown, strangers
from forge_tools.coderuns import (
    LEVELS,
    Board,
    Emulator,
    Inputs,
    Typed,
    Values,
    connected_board,
    emulated_parts,
    linked_pins,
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
_MOST_SESSIONS = 3
_MOST_CHANGES = 100_000_000
_EVERY_TURN = -1
"""No real pin. The emulator pauses at each new input as soon as there is any pin to pause for."""


class _Session(threading.Thread):
    def __init__(
        self,
        project: str,
        bench: Bench,
        board: Board,
        program: str,
        parts: list[Attached],
        quiet: set[int],
        start: Any,
        every: list[Attached],
        numbers: dict[str, int],
    ) -> None:
        super().__init__(daemon=True, name=f"live-code-{project}")
        self.id = f"live-{uuid.uuid4().hex[:10]}"
        self.project, self.bench, self.board, self.parts = project, bench, board, parts
        self.every, self.numbers = every, numbers  # also parts that can't answer, and the pins in code
        self.first = 0
        self.circuit, self.unfinished = runnable(bench.circuit)
        self.lock = threading.Condition()
        self.waiting: list[BenchChange] = []
        self.operated: dict[str, BenchChange] = {}
        self.typed: list[bytes] = []
        self.t = self.sent_to = 0.0
        self.rows: list[Any] = []
        self.recent = np.zeros((0, 0), dtype="<f4")
        self.serial = b""
        self.pictures: list[tuple[Ref, float, float, str]] = []
        self.report: dict[str, Any] = {}
        self.checks: list[SimCheck] = []
        self.speed = 1.0
        self.ended: str | None = None
        self.asked = time.monotonic()
        self.stopping = False
        changing = {}
        for control in controls(self.circuit, {}):
            if control.kind == "pin" or control.reading:
                continue
            name = control.id.removeprefix(f"{control.ref}.")
            instance = find_component(self.circuit, control.ref)
            value = param(instance, get_part(instance.component_id), name)
            if value is not None:
                changing[control.ref, name] = value
        there = {(p.ref, p.pin) for n in self.circuit.nets for p in n.pins}
        self.pins = {n: name for n, name in board.names.items() if (board.ref, name) in there}
        linked = linked_pins(self.circuit, board, every)
        self.live = LiveCircuit(self.circuit, changing, [(board.ref, name) for name in self.pins.values()])
        try:
            self.emulator = Emulator(
                program,
                board.nets,
                linked | {_EVERY_TURN},
                lambda: self.stopping,
                emulated_parts(parts, start),
                quiet,
                _MOST_CHANGES,
            )
        except BaseException:
            self.live.close()
            raise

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
            self.live.close()
            self.emulator.__exit__()

    def _readings(self) -> Values:
        """What the sensors measure now."""
        out: Values = {}
        for p in self.parts:
            instance = find_component(self.circuit, p.ref)
            for r in p.device.readings:
                value = param(instance, get_part(instance.component_id), r.name)
                if isinstance(value, Quantity):
                    out.setdefault(p.ref, {})[r.name] = [(self.live.t, value.m_as(r.unit))]
        return out

    def _voltages(self) -> Inputs:
        volts, now = self.live.last, self.live.t
        out: Inputs = {pin: [(now, volts[f"V({self.board.nets[pin]})"])] for pin in self.pins}
        for p in self.parts:
            assert p.supply is not None
            out[p.ref] = [(now, volts[f"V({p.supply[0]})"] - volts[f"V({p.supply[1]})"])]
        return out

    def _together(self, edges: list[list[Any]], typed: Typed) -> tuple[float, list[Any]]:
        """Go one step on, with the changes that the user made. Returns the time then, and the new samples.

        The emulator pauses when a pin becomes an input, or when an output changes that leads to an input. The
        code may read the pin in the next microsecond, so the circuit has to answer first."""
        until, rows = round(self.t + STEP_S, 9), []
        for _ in range(_MOST_PAUSES):
            ran = self.emulator.go(until, self._voltages(), self._readings(), typed)
            moved, ran.changes, typed = ran.changes, [], []
            for t, pin, state in moved:
                if pin in self.pins:
                    at = min(max(t, self.live.t + 1e-7), until)
                    edges += self.live.pin_edges(at, self.board.ref, self.pins[pin], LEVELS[state])
            paused = ran.seconds < until - 2 * _ANSWER_S
            rows.append(self.live.step(ran.seconds + _ANSWER_S if paused else until, edges))
            edges = []
            if not paused:
                return until, rows
        return self.live.t, rows  # too many questions for one step; the next one goes on from here

    def _go(self) -> None:
        begun, slowest = time.monotonic(), time.monotonic()
        window = [(0.0, begun)]
        while not self.stopping:
            if self.t >= MAX_S - 1:
                self.end(f"Live code stops after {MAX_S / 60:.0f} minutes. Start it again to go on.")
                return
            if time.monotonic() - self.asked > LEFT_ALONE_S:
                self.end("Nobody was watching any more.")
                return
            with self.lock:
                changes, self.waiting = self.waiting, []
                typed, self.typed = self.typed, []
            edges: list[list[Any]] = []
            for change in changes:
                ref, old = operate(self.circuit, {}, change.control, change.value)
                self.operated[change.control] = change
                for name in old:
                    if (ref, name) in self.live.changing:
                        value = find_component(self.circuit, ref).params[name]
                        edges += self.live.value_edges(self.t + 1e-6, ref, name, value)
            until, rows = self._together(edges, [(self.t, text) for text in typed])
            ran = self.emulator.ran
            with self.lock:
                self.t = until
                self.rows += rows
                keep = round(_CHECK_S / SAMPLE_S)
                self.recent = np.concatenate([self.recent, *rows] if len(self.recent) else rows)[-keep:]
                self.serial += ran.serial
                self.pictures += ran.pictures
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

    def last_waves(self) -> Waveforms:
        recent = self.recent if len(self.recent) else np.zeros((1, len(self.live.channels)))
        axis = np.arange(len(recent)) * SAMPLE_S
        channels = {name: recent[:, n] for n, name in enumerate(self.live.channels)}
        return Waveforms(SimKind.SPICE_TRAN, axis, channels, self.live.netlist)

    def _check(self) -> None:
        """The limits of the parts, on the last moments."""
        waves = self.last_waves()
        if len(waves.axis) < 10:
            return
        length = Quantity(value=float(waves.axis[-1]), unit="s")
        with contextlib.suppress(ForgeError):
            self.checks = run_checks(self.circuit, waves, Analysis(stop_time=length))


_sessions: dict[str, _Session] = {}
_guard = threading.Lock()


def _find(ctx: ToolContext, session_id: str) -> _Session:
    session = _sessions.get(session_id)
    if session is None or session.project != ctx.project.id:
        raise NotFound("this live run has ended; start it again")
    return session


def _drop(session: _Session) -> None:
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
    code, bench = code_for(store, inp.ref), current_bench(store)
    board = connected_board(bench.circuit, inp.ref, code.pins)
    numbers = {pin: in_numbers(name) for pin, name in code.pins.items()}
    every = attached(bench.circuit, inp.ref, numbers)
    parts = [p for p in every if p.problem is None]
    quiet = quiet_pins(bench.circuit, inp.ref, numbers, parts) & board.nets.keys()
    ctx.progress(0.2, "compiling", record=False)
    check, program = build_sketch(inp.ref, code.text, code.board, lambda: ctx.cancelled)
    if program is None:
        raise ValidationFailed(
            "the code has mistakes, so it can't run; firmware_check lists them",
            {"problems": [p.model_dump() for p in check.problems]},
        )
    for old in [s for s in _sessions.values() if s.project == store.id or not s.is_alive()]:
        _drop(old)
    if len(_sessions) >= _MOST_SESSIONS:
        raise ValidationFailed("live code is already running in other projects; stop it there first")
    session = _Session(store.id, bench, board, program, parts, quiet, inp.clock, every, numbers)
    with _guard:
        _sessions[session.id] = session
    session.start()
    return LiveStartOut(
        session_id=session.id,
        channels=session.live.channels,
        dt=SAMPLE_S,
        displays=shown(every, [], 0),
        unfinished=session.unfinished,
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
    session = _find(ctx, inp.session_id)
    known = {c.id: c for c in controls(session.circuit, {})}
    for change in inp.changes:
        control = known.get(change.control)
        if control is None or control.kind == "pin":
            raise ValidationFailed(f"{change.control} can't be operated while the code runs")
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
    waves = session.last_waves()
    parts = (
        describe(session.every, report, waves, {n: p for p, n in session.numbers.items()}) if report else []
    )
    if session.ended:
        _drop(session)
    failed = [describe_check(c) for c in checks if not c.passed]
    return LiveStepOut(
        first=first,
        samples=base64.b64encode(joined.tobytes()).decode(),
        serial=serial.decode(errors="replace"),
        pictures=[
            LivePicture(ref=r, at=Quantity(value=round(t, 4), unit="s"), light=light, rows=rows_)
            for r, t, light, rows_ in pictures
        ],
        speed=round(session.speed, 3),
        problems=list(
            dict.fromkeys([*failed, *(strangers(session.circuit, session.every, report) if report else [])])
        ),
        checks=checks,
        parts=parts,
        ended=session.ended,
    )


class LiveStopIn(Model):
    session_id: Id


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
    try:
        session = _find(ctx, inp.session_id)
    except NotFound:
        return LiveStopOut(stopped=False)
    _drop(session)
    remember_controls(ctx, list(session.operated.values()))
    return LiveStopOut(stopped=True)
