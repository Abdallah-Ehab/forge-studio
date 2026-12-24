"""Short lessons in which the user builds a circuit step by step. Forge measures the circuit after each step,
so any circuit that does what the step asks is right, not only the one in `lessons.yaml`. Lessons in 3D
measure the user's parts instead (`lessons3d.py`)."""

import functools
import json
import shutil
from pathlib import Path
from typing import Annotated, Literal

import numpy as np
import yaml
from forge_core.errors import ForgeError, NotFound, SimFailed, ValidationFailed
from forge_core.event_types import FirmwareChanged
from forge_core.files import write_text_atomic
from forge_core.schemas import Circuit, ComponentInstance, Id, Model, Project, Ref
from forge_core.store import ProjectStore
from forge_core.units import Quantity, q
from forge_electronics.bench import controls
from forge_electronics.ngspice import Array
from forge_electronics.simulation import load_waveforms, time_mean
from forge_parts import get_part
from pydantic import Field

from forge_tools.bench import (
    BenchChange,
    BenchMoment,
    current_bench,
    perform,
    plan,
    problems_of,
    replace_draft,
    simulate_play,
    since,
    start_draft,
)
from forge_tools.busparts import load_displays
from forge_tools.coderuns import FirmwareRunIn, firmware_run
from forge_tools.examples import PartAt, build
from forge_tools.firmware import code_path
from forge_tools.lessons3d import CHECKS
from forge_tools.registry import ToolContext, tool

_FILE = Path(__file__).with_name("lessons.yaml")
_SEEN_S = 0.03  # a shorter flash or pause is hard to see
Thing = Literal["supply", "led", "resistor", "button", "transistor", "board", "buzzer", "node"]
_NAMES = {
    "supply": "supply", "led": "LED", "resistor": "resistor", "button": "button", "transistor": "transistor",
    "board": "Arduino", "buzzer": "passive buzzer",
}  # fmt: skip


class _State(Model):
    parts: dict[Ref, PartAt] = Field(default_factory=dict)
    nets: dict[str, str] = Field(default_factory=dict)
    code: str | None = None


class _Want(Model):
    """What must be true for at least one of these things. Currents are averages between two times."""

    of: Thing
    low: str | None = None
    high: str | None = None
    start: float = Field(default=0.0, alias="from")
    end: float | None = Field(default=None, alias="to")
    flashes: int | None = None
    at_most: int = 1000
    tones: int | None = None
    otherwise: str = Field(alias="else")


class _Wired(Model):
    """One of these things has its pins connected to these places, directly or through resistors."""

    of: Thing
    pins: list[str]
    to: list[str]
    either: bool = Field(default=False, description="The other way round is right as well")
    otherwise: str = Field(alias="else")


class _Check(Model):
    parts: dict[Thing, int] = Field(default_factory=dict)
    wired: list[_Wired] = Field(default_factory=list)
    code: bool = False
    press: list[tuple[float, bool]] = Field(default_factory=list, description="All buttons, at these times")
    seconds: float = 0.02
    want: list[_Want] = Field(default_factory=list)
    solid: Literal["box", "walls", "lid", "hinge", "word"] | None = None


class _Step(Model):
    say: str
    hint: str
    check: _Check
    show: _State = Field(default_factory=_State, description="Not for steps in 3D")


class _Lesson(Model):
    id: Id
    title: str
    teaches: str
    learned: str
    start: _State = Field(default_factory=_State)
    steps: Annotated[list[_Step], Field(min_length=1)]

    @property
    def in_3d(self) -> bool:
        return self.steps[0].check.solid is not None


@functools.cache
def lessons() -> dict[str, _Lesson]:
    raw = yaml.safe_load(_FILE.read_text(encoding="utf-8"))
    return {found.id: found for found in (_Lesson.model_validate(entry) for entry in raw)}


# --- Measuring ------------------------------------------------------------------------------------


def _is(instance: ComponentInstance, thing: Thing) -> bool:
    part = get_part(instance.component_id)
    value = instance.value or part.params.get("value")
    match thing:
        case "supply":
            return part.params.get("supply_kind") == "source"
        case "led":  # a plain diode also has a highest voltage
            return "forward_voltage" in part.params and "max_voltage" not in part.params
        case "resistor":
            return part.category == "passive" and isinstance(value, Quantity) and value.is_compatible("ohm")
        case "button":
            return part.category == "switch" and part.id.startswith("pushbutton")
        case "transistor":
            return {"B", "C", "E"} <= {p.id for p in part.pins} or {"G", "D", "S"} <= {
                p.id for p in part.pins
            }
        case "board":
            return part.category == "mcu"
        case "buzzer":
            return part.id.startswith("buzzer-passive")
        case "node":
            return False


def _refs(circuit: Circuit, thing: Thing) -> list[Ref]:
    return [c.ref for c in circuit.components if _is(c, thing)]


def _signals(circuit: Circuit, thing: Thing) -> list[str]:
    if thing != "node":
        return [f"I({ref})" for ref in _refs(circuit, thing)]
    plus = {(c.ref, p.id) for c in circuit.components for p in c.pins if p.kind == "power_out"}
    return [
        f"V({n.name})"
        for n in circuit.nets
        if n.kind != "ground" and len(n.pins) > 1 and not any((p.ref, p.pin) in plus for p in n.pins)
    ]


def _flashes(axis: Array, values: Array) -> int:
    """How often a light goes on, as somebody sees it. It must clearly go off in between."""
    lit: list[list[float]] = []
    on = False
    for at, v in zip(axis, values, strict=True):
        if not on and v > 2e-3:
            on = True
            if lit and at - lit[-1][1] < _SEEN_S:  # the eye sees fast pulses, as of analogWrite, as one light
                lit[-1][1] = float(axis[-1])
            else:
                lit.append([float(at), float(axis[-1])])
        elif on and v < 0.2e-3:
            on, lit[-1][1] = False, float(at)
    return sum(end - start >= _SEEN_S for start, end in lit)


def _in_words(value: float, volts: bool) -> str:
    return f"{value:.3g} V" if volts else f"{value * 1000:.3g} mA"


def _judge(
    want: _Want, circuit: Circuit, axis: Array, channels: dict[str, Array], tones: dict[Ref, set[int]]
) -> str | None:
    """Why this isn't so yet, or None if it is."""
    if want.tones is not None:
        most = max((len(tones.get(ref, ())) for ref in _refs(circuit, want.of)), default=0)
        return None if most >= want.tones else f"{want.otherwise} It plays {most} now."
    names = [n for n in _signals(circuit, want.of) if n in channels]
    if want.flashes is not None:
        counts = [_flashes(axis, np.abs(channels[n])) for n in names]
        if any(want.flashes <= n <= want.at_most for n in counts):
            return None
        return f"{want.otherwise} It goes on {max(counts, default=0)} times now."
    end = float(axis[-1]) if want.end is None else want.end
    late = (axis >= (want.start if want.start or want.end else end / 2)) & (axis <= end)
    volts = want.of == "node"
    low = q(want.low).m_as("V" if volts else "A") if want.low else -np.inf
    high = q(want.high).m_as("V" if volts else "A") if want.high else np.inf
    means = [abs(time_mean(axis[late], channels[n][late])) if late.sum() > 1 else 0.0 for n in names]
    # A lower limit is enough for one of them. An upper one holds for all, except for points of a circuit.
    fits = [low <= m <= high for m in means]
    if any(fits) if want.low or volts else all(fits):
        return None
    if not means:
        return want.otherwise
    found = ", ".join(f"{n[2:-1]} has {_in_words(m, volts)}" for n, m in zip(names[:3], means, strict=False))
    return f"{want.otherwise} Now {found}."


def _reached(circuit: Circuit, ref: Ref, pin: str) -> set[str]:
    """What this pin is connected to, also through resistors: pins such as "board.D9", and "ground" or
    "power", where the way ends."""
    net_of = {(p.ref, p.pin): n for n in circuit.nets for p in n.pins}
    instances = {c.ref: c for c in circuit.components}
    resistors = set(_refs(circuit, "resistor"))
    names = {r: thing for thing in ("board", "led", "transistor") for r in _refs(circuit, thing)}
    found: set[str] = set()
    todo, seen = [net_of.get((ref, pin))], set()
    while todo:
        net = todo.pop()
        if net is None or net.name in seen:
            continue
        seen.add(net.name)
        found |= {f"{names[p.ref]}.{p.pin}" for p in net.pins if p.ref in names}
        kinds = {k.kind for p in net.pins for k in instances[p.ref].pins if k.id == p.pin}
        if net.kind == "ground" or "power_out" in kinds:
            found.add("ground" if net.kind == "ground" else "power")
            continue
        for p in net.pins:
            if p.ref in resistors:
                todo += [
                    net_of.get((p.ref, other.id)) for other in instances[p.ref].pins if other.id != p.pin
                ]
    return found


def _is_wired(circuit: Circuit, wired: _Wired) -> bool:
    for c in (c for c in circuit.components if c.ref in _refs(circuit, wired.of)):
        ids = {p.id for p in c.pins}
        pins = [next((p for p in names.split("|") if p in ids), "") for names in wired.pins]
        ends = [_reached(circuit, c.ref, p) for p in pins]
        orders = [wired.to, wired.to[::-1]] if wired.either else [wired.to]
        if any(all(t in e for t, e in zip(to, ends, strict=True)) for to in orders):
            return True
    return False


def _measure(ctx: ToolContext, check: _Check) -> str | None:
    """What is still missing, in words, or None if the step is done."""
    if check.solid:
        return CHECKS[check.solid](ctx.project)
    bench = current_bench(ctx.project).model_copy(deep=True)
    circuit = bench.circuit
    for thing, count in check.parts.items():
        if (there := len(_refs(circuit, thing))) < count:
            more = "another" if there else "an" if thing == "led" else "a"
            return f"There is no {_NAMES[thing]} yet." if not there else f"It needs {more} {_NAMES[thing]}."
    if wrong := next((w.otherwise for w in check.wired if not _is_wired(circuit, w)), None):
        return wrong
    if not check.want:
        return None
    buttons = [c.id for c in controls(circuit, bench.pins) if c.kind == "button"]
    if check.press and not buttons:
        return "There is no button yet."

    def pressed(down: bool) -> list[BenchChange]:
        return [BenchChange(control=b, value=down) for b in buttons]

    before = pressed(check.press[0][1]) if check.press else []
    moments = [(t, pressed(down)) for t, down in check.press[1:]]
    tones: dict[Ref, set[int]] = {}
    if check.code:
        boards = _refs(circuit, "board")
        if not boards:
            return "There is no Arduino yet."
        ran = firmware_run(
            ctx,
            FirmwareRunIn(
                ref=boards[0],
                length=Quantity(value=check.seconds, unit="s"),
                before=before,
                moments=[BenchMoment(at=Quantity(value=t, unit="s"), changes=c) for t, c in moments],
                title="Check of the lesson",
            ),
        )
        assert ran.run.results_ref is not None
        axis, channels = load_waveforms(ctx.project.resolve(ran.run.results_ref))
        for display in load_displays(ctx.project, ran.run):
            tones[display.ref] = {round(p.hertz) for p in display.pictures if p.hertz and p.light}
        problems = [c.name for c in ran.run.checks if not c.passed]
    else:
        values, pins = perform(bench, before, moments)
        play = plan(bench, [t for t, _ in moments], values, pins, check.seconds)
        if play is None:
            return check.want[0].otherwise
        waves, checks, _ = simulate_play(ctx, play)
        problems = problems_of(play, waves, checks)
        waves = since(waves, play.hidden)
        axis, channels = waves.axis, waves.channels
    if problems:
        return f"Something would break: {problems[0]}"
    return next((said for w in check.want if (said := _judge(w, circuit, axis, channels, tones))), None)


# --- The tools of the app -------------------------------------------------------------------------


class _Progress(Model):
    """In `electronics/lesson.json`."""

    lesson: Id
    done: int = 0


def _path(store: ProjectStore) -> Path:
    return store.artifact_path("electronics", "lesson.json")


def _progress(store: ProjectStore) -> tuple[_Lesson, _Progress] | None:
    try:
        saved = _Progress.model_validate(json.loads(_path(store).read_text(encoding="utf-8")))
    except (FileNotFoundError, ValueError):
        return None
    lesson = lessons().get(saved.lesson)
    return (lesson, saved) if lesson else None


class NoArgs(Model):
    """No arguments."""


class LessonOut(Model):
    id: Id
    title: str
    teaches: str
    steps: int
    has_code: bool
    in_3d: bool = Field(default=False, description="It is about 3D parts, not about a circuit")


class LessonListOut(Model):
    lessons: list[LessonOut]


@tool(
    name="lesson_list",
    title="List lessons",
    read_only=True,
    destructive=False,
    requires_project=False,
    recorded=False,
    for_app=True,
)
def lesson_list(ctx: ToolContext, inp: NoArgs) -> LessonListOut:
    """For the app: the lessons, in their order."""
    return LessonListOut(
        lessons=[
            LessonOut(
                id=x.id, title=x.title, teaches=x.teaches, steps=len(x.steps),
                has_code=any(s.check.code for s in x.steps), in_3d=x.in_3d,
            )
            for x in lessons().values()
        ]
    )  # fmt: skip


class LessonStartIn(Model):
    lesson_id: Id


class LessonProjectOut(Model):
    project: Project


@tool(
    name="lesson_start",
    title="Start a lesson",
    read_only=False,
    destructive=False,
    requires_project=False,
    for_app=True,
)
def lesson_start(ctx: ToolContext, inp: LessonStartIn) -> LessonProjectOut:
    """For the app: a new project for a lesson, with what the lesson begins with in the draft.
    A lesson in 3D also needs the user's approval of the concept, which the app gives when they start it."""
    lesson = lessons().get(inp.lesson_id)
    if lesson is None:
        raise NotFound(f"no lesson {inp.lesson_id!r}", {"known": list(lessons())})
    store = ctx.workspace.create(f"Lesson: {lesson.title}", lesson.teaches, ctx.actor)
    ctx.bind_project(store)
    try:
        circuit = build(lesson.start.parts, lesson.start.nets)
        if not lesson.in_3d:
            start_draft(ctx, circuit)
        if lesson.start.code is not None:
            ref = _refs(circuit, "board")[0]
            store.artifact_path("firmware", ref, "x")  # makes the folder
            write_text_atomic(code_path(store, ref), lesson.start.code)
            ctx.emit("firmware.changed", FirmwareChanged(ref=ref, exists=True))
        write_text_atomic(_path(store), _Progress(lesson=lesson.id).model_dump_json())
    except BaseException:
        ctx.release_project()
        shutil.rmtree(store.root, ignore_errors=True)  # made a moment ago, and useless without its circuit
        raise
    return LessonProjectOut(project=store.load_project())


class LessonStep(Model):
    say: str
    hint: str
    runs_code: bool = Field(description="Checking it runs the user's program, which takes a while")


class LessonState(Model):
    lesson: LessonOut | None = Field(description="Null if this project is no lesson")
    steps: list[LessonStep] = Field(default_factory=list)
    done: int = Field(default=0, description="How many steps are done")
    missing: str | None = Field(default=None, description="What the check of the present step found")
    code: str | None = Field(default=None, description="A right program, if somebody asked for the answer")
    learned: str | None = Field(default=None, description="After the last step")
    next: LessonOut | None = Field(default=None, description="The lesson after this one")


class LessonCheckIn(Model):
    check: bool = Field(default=False, description="Measure the present step. Otherwise only tell")


def _state(ctx: ToolContext, missing: str | None = None) -> LessonState:
    found = _progress(ctx.project)
    if found is None:
        return LessonState(lesson=None)
    lesson, saved = found
    every = lesson_list(ctx, NoArgs()).lessons
    at = next(n for n, x in enumerate(every) if x.id == lesson.id)
    over = saved.done >= len(lesson.steps)
    return LessonState(
        lesson=every[at],
        steps=[LessonStep(say=s.say, hint=s.hint, runs_code=s.check.code) for s in lesson.steps],
        done=min(saved.done, len(lesson.steps)),
        missing=missing,
        learned=lesson.learned if over else None,
        next=every[at + 1] if over and at + 1 < len(every) else None,
    )


@tool(
    name="lesson_check",
    title="Check a lesson",
    read_only=True,
    destructive=False,
    long_running=True,
    recorded=False,
    for_app=True,
)
def lesson_check(ctx: ToolContext, inp: LessonCheckIn) -> LessonState:
    """For the app: how far the lesson of this project is, and whether the present step is done now."""
    found = _progress(ctx.project)
    if found is None or not inp.check or found[1].done >= len(found[0].steps):
        return _state(ctx)
    lesson, saved = found
    try:
        missing = _measure(ctx, lesson.steps[saved.done].check)
    except (SimFailed, ValidationFailed) as exc:
        missing = exc.message
    except ForgeError as exc:
        if exc.code == "Cancelled":
            raise
        missing = exc.message
    if missing is None:
        saved.done += 1
        write_text_atomic(_path(ctx.project), saved.model_dump_json())
    return _state(ctx, missing)


@tool(
    name="lesson_show",
    title="Show the answer",
    read_only=True,
    destructive=False,
    recorded=False,
    for_app=True,
)
def lesson_show(ctx: ToolContext, inp: NoArgs) -> LessonState:
    """For the app: put a right circuit for the present step into the draft; undo brings the old one back. If
    the step is about the program, only return one, because the user's own has no undo."""
    found = _progress(ctx.project)
    if found is None or found[1].done >= len(found[0].steps):
        raise ValidationFailed("there is no step to show")
    step = found[0].steps[found[1].done]
    if step.check.solid:
        raise ValidationFailed("a step in 3D has no answer to show, only a hint")
    if step.check.code:
        return _state(ctx).model_copy(update={"code": step.show.code})
    replace_draft(ctx, build(step.show.parts, step.show.nets))
    return _state(ctx)
