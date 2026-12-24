"""The user's draft of the circuit. It can be edited and operated freely, and changes the design only through
`bench_apply`. Its runs prove nothing for a gate."""

import json
import uuid
from dataclasses import dataclass, replace
from typing import Annotated, Literal

import numpy as np
from forge_core.errors import Conflict, NotFound, SimFailed, ValidationFailed
from forge_core.event_types import ComponentRemoved, DraftChanged, SimFrameBatch, SimStarted
from forge_core.files import write_text_atomic
from forge_core.schemas import (
    Circuit,
    Id,
    Model,
    Params,
    ParamValue,
    PinRef,
    Ref,
    SchematicPosition,
    SimCheck,
    SimKind,
    SimRun,
    Stage,
    content_hash,
    utcnow,
)
from forge_core.store import ProjectStore
from forge_core.units import Duration, Quantity
from forge_electronics.bench import (
    Control,
    ControlValue,
    PinSetting,
    controls,
    keep_controls,
    operate,
    stimuli,
    without_trials,
)
from forge_electronics.checks import check_assumptions, run_checks, unchecked
from forge_electronics.circuit import (
    add_component,
    find_component,
    param,
    quantity,
    remove_component,
    update_component,
)
from forge_electronics.layout import arrange
from forge_electronics.netlist import MIN_GAP_S, Analysis, Steps, Stimulus, build_netlist
from forge_electronics.simulation import Waveforms, frame_batches, save_waveforms, simulate
from forge_electronics.sketch import cut, differences, ground, join, runnable
from forge_electronics.validation import validate_circuit
from forge_parts import get_part, search_parts
from pydantic import Field, FiniteFloat

from forge_tools.parts import PartSummary, summarize
from forge_tools.registry import ToolContext, tool

MAX_DURATION_S = 0.5  # longer runs with PWM would need averaged models
MAX_PLAY_S, MAX_PWM_S = 60.0, 0.8
CHANGE_AT = 0.1  # share of the run after which the controls move
WARM_UP_S = 0.1  # with PWM there is no steady state to begin from, so motors first run up out of sight
MAX_UNDO = 50
SHORT_FACTOR = 10  # a supply that gives this many times its limit is shorted
CHECK_FROM = 0.5  # share of the run after which things should have settled


class Bench(Model):
    """The saved state, in `electronics/bench.json`."""

    circuit: Circuit
    pins: dict[str, PinSetting] = Field(default_factory=dict)
    duration: Duration = Quantity(value=20, unit="ms")
    copied_from: str = Field(description="Design hash of the circuit that was copied")
    base: Circuit | None = Field(default=None, description="The copied circuit, arranged. Old files lack it")
    undo: list[Circuit] = Field(default_factory=list, description="Earlier versions, newest last")
    redo: list[Circuit] = Field(default_factory=list, description="Undone versions, newest last")


class BenchOut(Model):
    circuit: Circuit
    controls: list[Control]
    duration: Duration
    changes: list[str] = Field(description="How it differs from the project's circuit, in words")
    design_changed: bool = Field(description="The project's circuit has changed since it was copied")
    can_undo: bool
    can_redo: bool


class BenchOpenIn(Model):
    reset: bool = Field(default=False, description="Throw the copy away and copy the circuit again")


def _path(store: ProjectStore):
    return store.artifact_path("electronics", "bench.json")


def _load(store: ProjectStore) -> Bench | None:
    try:
        return Bench.model_validate(json.loads(_path(store).read_text()))
    except FileNotFoundError:
        return None
    except ValueError as exc:
        raise ValidationFailed(
            "the draft can't be read: it is damaged, or a newer version of Forge saved it"
        ) from exc


def _keep_unreadable(store: ProjectStore) -> None:
    """Starting over must not destroy a draft that this version can't read."""
    try:
        _load(store)
    except ValidationFailed:
        path = _path(store)
        number = 1
        while (backup := path.with_name(f"bench.unreadable-{number}.json")).exists():
            number += 1
        path.rename(backup)


def _save(store: ProjectStore, bench: Bench) -> None:
    write_text_atomic(_path(store), bench.model_dump_json(indent=2) + "\n")


def _tell(ctx: ToolContext, before: Circuit | None, after: Circuit) -> None:
    """Let an open page follow what the agent does to the draft. The user's own page already knows."""
    if ctx.actor == "user":
        return
    parts = {c.ref: c.component_id for c in before.components} if before else {}
    nets = {n.name: n.pins for n in before.nets} if before else {}
    refs = [c.ref for c in after.components if parts.get(c.ref) != c.component_id]
    names = [n.name for n in after.nets if nets.get(n.name) != n.pins]
    ctx.emit("draft.changed", DraftChanged(refs=refs, nets=names))


def _arranged(circuit: Circuit) -> Circuit:
    out = circuit.model_copy(deep=True)
    arrange(out)
    return out


def _copy(design: Circuit) -> Bench:
    base = _arranged(design)
    return Bench(circuit=base.model_copy(deep=True), base=base, copied_from=design.design_hash())


def start_draft(ctx: ToolContext, circuit: Circuit) -> None:
    """Give a new project a draft that somebody has prepared."""
    store = ctx.project
    with store.lock("bench"):
        draft = _copy(store.load_circuit())
        draft.circuit = _arranged(circuit)
        _save(store, draft)
        _tell(ctx, None, draft.circuit)


def replace_draft(ctx: ToolContext, circuit: Circuit) -> None:
    """Put another circuit into the draft. Undo brings the old one back."""
    store = ctx.project
    with store.lock("bench"):
        bench = current_bench(store)
        bench.undo = [*bench.undo, bench.circuit][-MAX_UNDO:]
        bench.redo = []
        bench.circuit = _arranged(circuit)
        refs = {c.ref for c in bench.circuit.components}
        bench.pins = {key: s for key, s in bench.pins.items() if key.partition(".")[0] in refs}
        _save(store, bench)


def _changes(bench: Bench, design: Circuit) -> list[str]:
    return differences(design, without_trials(bench.circuit, design))


def _state(store: ProjectStore, bench: Bench) -> BenchOut:
    design = store.load_circuit()
    same = design.design_hash() == bench.copied_from
    return BenchOut(
        circuit=bench.circuit,
        controls=controls(bench.circuit, bench.pins),
        duration=bench.duration,
        changes=_changes(bench, bench.base if same and bench.base else _arranged(design)),
        design_changed=not same,
        can_undo=bool(bench.undo),
        can_redo=bool(bench.redo),
    )


def _refreshed(bench: Bench, design: Circuit) -> Bench:
    """Without changes by the user, the copy follows the design. With changes, it stays as it is."""
    base = _arranged(design)
    if bench.base is None and design.design_hash() == bench.copied_from:
        bench.base = base
    if base == bench.base or (_changes(bench, bench.base) if bench.base else bench.undo):
        return bench
    fresh = _copy(design)
    keep_controls(fresh.circuit, bench.circuit)
    refs = {c.ref for c in fresh.circuit.components}
    fresh.pins = {key: s for key, s in bench.pins.items() if key.partition(".")[0] in refs}
    fresh.duration = bench.duration
    return fresh


def shown_circuit(store: ProjectStore) -> Circuit:
    """The circuit as the user sees it: their draft, or the design if there is none."""
    design = store.load_circuit()
    try:
        bench = _load(store)
    except ValidationFailed:
        return design
    return _refreshed(bench, design).circuit if bench else design


@tool(name="bench_open", title="Open circuit draft", read_only=True, destructive=False, recorded=False)
def bench_open(ctx: ToolContext, inp: BenchOpenIn) -> BenchOut:
    """Open the user's draft: a copy of the project's circuit to try things on, with everything that can be
    operated, such as switches, knobs, supply voltages, motor loads and controller pins. `changes` lists how
    it differs from the design. Without changes it follows the design; it is empty if the project has no
    circuit yet. `reset` throws the user's changes away. The design itself never changes."""
    store = ctx.project
    with store.lock("bench"):
        if inp.reset:
            _keep_unreadable(store)
        old = None if inp.reset else _load(store)
        design = store.load_circuit()
        bench = _refreshed(old.model_copy(), design) if old else _copy(design)
        if arrange(bench.circuit) or bench != old:
            _save(store, bench)
        if inp.reset:
            _tell(ctx, None, bench.circuit)
    return _state(store, bench)


PinName = Annotated[str, Field(pattern=r"^[^.\s]+\.\S+$", examples=["R1.2"])]


class AddPart(Model):
    op: Literal["add"]
    part_id: Id = Field(description="Id from parts_search")
    x: FiniteFloat = Field(description="Centre, in schematic grid units")
    y: FiniteFloat
    value: Quantity | None = Field(default=None, description="For resistors, capacitors and the like")


class MovePart(Model):
    op: Literal["move"]
    ref: Ref
    x: FiniteFloat
    y: FiniteFloat


class RotatePart(Model):
    op: Literal["rotate"]
    ref: Ref


class SetValue(Model):
    op: Literal["set_value"]
    ref: Ref
    value: Quantity


class RemovePart(Model):
    op: Literal["remove"]
    ref: Ref


class ConnectPins(Model):
    op: Literal["connect"]
    a: PinName
    b: PinName


class GroundPin(Model):
    op: Literal["ground"]
    pin: PinName


class CutWire(Model):
    op: Literal["cut"]
    net: str
    pins: list[PinName] = Field(description="All pins on one side of the cut")


class History(Model):
    op: Literal["undo", "redo"]


Operation = Annotated[
    AddPart | MovePart | RotatePart | SetValue | RemovePart | ConnectPins | GroundPin | CutWire | History,
    Field(discriminator="op"),
]


class BenchEditIn(Model):
    operations: Annotated[list[Operation], Field(min_length=1, max_length=100)]


def _pin(name: str) -> PinRef:
    ref, _, pin = name.partition(".")
    return PinRef(ref=ref, pin=pin)


def _moved(circuit: Circuit, ref: Ref, **changes: float) -> None:
    instance = find_component(circuit, ref)
    at = instance.position or SchematicPosition(x=0, y=0)
    instance.position = SchematicPosition.model_validate({**at.model_dump(), **changes})
    for net in circuit.nets:
        if any(p.ref == ref for p in net.pins):
            net.route = []


def _edit(circuit: Circuit, op: Operation) -> None:
    match op:
        case AddPart():
            instance = add_component(circuit, op.part_id, value=op.value)
            instance.position = SchematicPosition(x=op.x, y=op.y)
        case MovePart():
            _moved(circuit, op.ref, x=op.x, y=op.y)
        case RotatePart():
            at = find_component(circuit, op.ref).position
            _moved(circuit, op.ref, rotation=((at.rotation if at else 0) + 90) % 360)
        case SetValue():
            if op.value.value <= 0:
                raise ValidationFailed("the value must be more than zero")
            update_component(circuit, op.ref, op.value)
        case RemovePart():
            remove_component(circuit, op.ref)
        case ConnectPins():
            join(circuit, _pin(op.a), _pin(op.b))
        case GroundPin():
            ground(circuit, _pin(op.pin))
        case CutWire():
            cut(circuit, op.net, [_pin(p) for p in op.pins])
        case History():
            raise AssertionError("handled by the caller")


@tool(name="bench_edit", title="Edit circuit draft", read_only=True, destructive=False, recorded=False)
def bench_edit(ctx: ToolContext, inp: BenchEditIn) -> BenchOut:
    """Change the user's circuit draft: add, move, rotate and remove parts, set values, connect two pins with
    a wire, put a pin on ground, cut a wire, undo and redo. Connecting pins of two nets joins the nets. All
    operations of a call succeed, or none does. The project's circuit stays as it is."""
    store = ctx.project
    with store.lock("bench"):
        bench = _load(store)
        if bench is None:
            raise NotFound("there is no draft; call bench_open first")
        start = bench.circuit.model_copy(deep=True)
        for op in inp.operations:
            before = bench.circuit.model_copy(deep=True)
            if isinstance(op, History):
                source, target = (bench.undo, bench.redo) if op.op == "undo" else (bench.redo, bench.undo)
                if not source:
                    raise ValidationFailed(f"there is nothing to {op.op}")
                bench.circuit = source.pop()
                keep_controls(bench.circuit, before)
                target.append(before)
                continue
            _edit(bench.circuit, op)
            bench.undo = [*bench.undo, before][-MAX_UNDO:]
            bench.redo = []
        refs = {c.ref for c in bench.circuit.components}
        bench.pins = {key: s for key, s in bench.pins.items() if key.partition(".")[0] in refs}
        _save(store, bench)
        _tell(ctx, start, bench.circuit)
    return _state(store, bench)


class BenchApplyIn(Model):
    replace_newer: bool = Field(
        default=False, description="Go ahead although the design has changed since it was copied"
    )


@tool(
    name="bench_apply",
    title="Use draft as the design",
    read_only=False,
    destructive=True,
    stage=Stage.ELECTRONICS_DESIGN,
)
def bench_apply(ctx: ToolContext, inp: BenchApplyIn) -> BenchOut:
    """Replace the project's circuit by the user's draft. This is the user's decision, so only call it when
    they ask for it. Switches, knobs and loads keep the settings of the design, but a changed supply voltage
    is taken over. Earlier simulations then no longer count as evidence, so simulate again. It is refused if
    the design has changed since it was copied, unless `replace_newer` is set."""
    store = ctx.project
    with store.lock("bench"):
        bench = _load(store)
        if bench is None:
            raise NotFound("there is no draft; call bench_open first")
        with store.edit_circuit() as target:
            before = target.model_copy(deep=True)
            if before.design_hash() != bench.copied_from and not inp.replace_newer:
                raise Conflict("the design has changed since this draft was started")
            after = Circuit.model_validate(without_trials(bench.circuit, before).model_dump())
            for name in Circuit.model_fields:
                setattr(target, name, getattr(after, name))
        bench.base, bench.copied_from = after.model_copy(deep=True), after.design_hash()
        _save(store, bench)
        # Inside the lock, so that the events of two changes can't mix.
        _announce(ctx, before, after)
    return _state(store, bench)


def _announce(ctx: ToolContext, before: Circuit, after: Circuit) -> None:
    """The events that lead from one circuit to the other."""
    refs, parts = {c.ref for c in after.components}, {c.ref: c for c in before.components}
    for c in before.components:
        if c.ref not in refs:
            ctx.emit("circuit.component_removed", ComponentRemoved(ref=c.ref))
    for c in after.components:
        if c != parts.get(c.ref):
            ctx.emit("circuit.component_added", c)
    names, nets = {n.name for n in after.nets}, {n.name: n for n in before.nets}
    for net in before.nets:
        if net.name not in names:
            ctx.emit("circuit.net_connected", net.model_copy(update={"pins": [], "route": []}))
    for net in after.nets:
        if net != nets.get(net.name):
            ctx.emit("circuit.net_connected", net)


class NoArgs(Model):
    """No arguments."""


class BenchPartsOut(Model):
    parts: list[PartSummary]


@tool(name="bench_parts", title="List parts for a circuit", read_only=True, destructive=False, recorded=False)
def bench_parts(ctx: ToolContext, inp: NoArgs) -> BenchPartsOut:
    """List every library part that can go in a circuit, for a person to choose from. To look for a
    part with certain properties, use parts_search."""
    parts = [p for p in search_parts() if p.pins]
    return BenchPartsOut(parts=[summarize(p) for p in parts])


class BenchChange(Model):
    control: str = Field(description="Id of a control, from bench_open")
    value: ControlValue = Field(
        description="true or false for a switch or button, a number in the control's unit for a slider, "
        "a pin setting for a pin"
    )


def remember_controls(ctx: ToolContext, changes: list[BenchChange]) -> None:
    """Leave the switches and knobs of the draft as somebody left them elsewhere."""
    store = ctx.project
    with store.lock("bench"):
        bench = _load(store)
        if bench is None or not changes:
            return
        known = {c.id for c in controls(bench.circuit, bench.pins)}
        for change in changes:
            if change.control in known:
                operate(bench.circuit, bench.pins, change.control, change.value)
        _save(store, bench)


class BenchSimulateIn(Model):
    changes: list[BenchChange] = Field(default_factory=list, description="Controls to operate first")
    duration: Duration | None = Field(default=None, description="Length of the run, at most 500 ms")
    frames: bool = Field(default=False, description="Also return the animation, which is large")


class BenchMoment(Model):
    at: Duration = Field(description="Time since the start of the run")
    changes: Annotated[list[BenchChange], Field(min_length=1)]


class Performance(Model):
    """What somebody does with the controls, in order."""

    before: list[BenchChange] = Field(
        default_factory=list, description="Settings at the start, where they differ from the draft's"
    )
    power_on: Duration | None = Field(
        default=None, description="Keep every supply off until this time. Leave out to start settled"
    )
    moments: Annotated[list[BenchMoment], Field(max_length=400)] = Field(default_factory=list)
    length: Duration = Field(description="Length of the whole run, at most 60 s, or 800 ms with PWM")


class BenchPlayIn(Performance):
    start: Duration | None = Field(default=None, description="Return only what happens after this time")


class BenchRecordIn(Performance):
    title: Annotated[str, Field(min_length=1, max_length=80)]


class Level(Model):
    channel: str
    final: Quantity
    peak: Quantity = Field(description="Largest absolute value")


class BenchRunOut(Model):
    bench: BenchOut
    error: str | None = Field(description="Why there is no result; the controls have still changed")
    problems: list[str] = Field(description="Failed checks and design errors, in words")
    unfinished: list[str] = Field(description="What isn't connected or is left out, in words")
    checks: list[SimCheck]
    levels: list[Level] = Field(description="V(<net>), I(<ref>) and I(<ref>.<pin>)")
    assumptions: list[str]
    changed_at: Duration | None = Field(description="When the controls moved during the run")
    frames: list[SimFrameBatch]


def since(waves: Waveforms, start: float) -> Waveforms:
    """The run without everything before `start`, in seconds."""
    if start == 0:
        return waves
    keep = waves.axis >= start
    return replace(
        waves, axis=waves.axis[keep] - start, channels={n: v[keep] for n, v in waves.channels.items()}
    )


# The circuit isn't finished, which is normal here, or `runnable` says it better.
_UNFINISHED = {"floating_pin", "dangling_net", "split_ground"}
_TOLD = {"empty_circuit", "missing_ground", "unconnected_component"}


def _shorts(circuit: Circuit, waves: Waveforms, start: float) -> list[str]:
    """Supplies that give far more current than they ever could."""
    out: list[str] = []
    for instance in circuit.components:
        part = get_part(instance.component_id)
        if part.params.get("supply_kind") != "source":
            continue
        limit = quantity(instance, part, "max_current", "A") or 1.0
        peak = float(np.abs(waves.channels[f"I({instance.ref})"][waves.axis >= start]).max())
        if peak > SHORT_FACTOR * limit:
            out.append(f"Short circuit: {instance.ref} would have to give {peak:.0f} A")
    return out


def describe_check(check: SimCheck) -> str:
    limit = "but the design needs" if check.name.endswith(" rail") else "where the limit is"
    got = "couldn't be measured" if check.actual is None else f"{check.actual}, {limit} {check.expected}"
    return f"{check.name}: {got}" + (f" ({check.message})" if check.message else "")


def _levels(waves: Waveforms) -> list[Level]:
    def amount(value: float, unit: str) -> Quantity:
        return Quantity(value=float(f"{value:.6g}"), unit=unit)

    units = {name: "V" if name.startswith("V") else "A" for name in waves.channels}
    return [
        Level(channel=n, final=amount(v[-1], units[n]), peak=amount(np.abs(v).max(), units[n]))
        for n, v in waves.channels.items()
    ]


@dataclass
class Play:
    """A run of the draft, ready to simulate."""

    circuit: Circuit
    """With the final settings, and without parts that can't take part."""
    analysis: Analysis
    shown: Analysis
    """The visible part, without the time before it."""
    steps: Steps | None
    hidden: float
    unfinished: list[str]
    errors: list[str]


_Values = dict[tuple[Ref, str], list[ParamValue]]


def perform(
    bench: Bench, before: list[BenchChange], moments: list[tuple[float, list[BenchChange]]]
) -> tuple[_Values, list[dict[str, PinSetting]]]:
    """Operate the draft, in place. Returns every state of the changed parameters, and of all pins."""
    for change in before:
        operate(bench.circuit, bench.pins, change.control, change.value)
    values: _Values = {}
    pins = [dict(bench.pins)]
    for n, (_, changes) in enumerate(moments):
        for states in values.values():
            states.append(states[-1])
        for change in changes:
            ref, old = operate(bench.circuit, bench.pins, change.control, change.value)
            for name, value in old.items():
                states = values.setdefault((ref, name), [value] * (n + 2))
                states[-1] = find_component(bench.circuit, ref).params[name]
        pins.append(dict(bench.pins))
    return values, pins


def plan(
    bench: Bench,
    times: list[float],
    values: _Values,
    pins: list[dict[str, PinSetting]],
    length: float,
    start: float = 0.0,
    settled: bool = True,
    check_all: bool = False,
) -> Play | None:
    """None if there is nothing to simulate yet. Checks look at the time after the last change has settled, or
    with `check_all` at everything: code changes its pins all the time, so its last change means nothing."""
    circuit, notes = runnable(bench.circuit)
    if not circuit.nets:
        return None
    report = [i for i in validate_circuit(bench.circuit).issues if i.severity == "error"]
    loose = [f"{i.message[0].upper()}{i.message[1:]}." for i in report if i.code in _UNFINISHED]
    errors = [i.message for i in report if i.code not in _UNFINISHED and i.code not in _TOLD]
    known: dict[int, dict[tuple[Ref, str], Stimulus | None]] = {}
    for p in pins:  # code can change its pins thousands of times, between the same few states
        if id(p) not in known:
            known[id(p)] = stimuli(circuit, p)
    states = [known[id(p)] for p in pins]
    final = states[-1]
    warm_up = WARM_UP_S if settled and any(p and p.kind == "pwm" for p in states[0].values()) else 0.0
    total, hidden = warm_up + length, warm_up + start
    last = times[-1] if times else 0.0
    settle = (
        max(start, last + (length - last) * CHECK_FROM) if len(times) > 1 or start else length * CHECK_FROM
    )
    if check_all:
        settle = start
    shown = Analysis(
        stop_time=Quantity(value=length - start, unit="s"),
        settle_time=Quantity(value=settle - start, unit="s"),
        stimuli=[p for p in final.values() if p],
    )
    analysis = shown.model_copy(
        update={
            "stop_time": Quantity(value=total, unit="s"),
            "settle_time": Quantity(value=warm_up + settle, unit="s"),
            "max_step": Quantity(value=max((length - start) / 1000, total / 10_000), unit="s"),
        }
    )
    moving = {
        key: tuple(s[key] for s in states) for key in final if any(s[key] != final[key] for s in states)
    }
    steps = Steps(tuple(warm_up + t for t in times), {key: tuple(v) for key, v in values.items()}, moving)
    return Play(
        circuit, analysis, shown, steps if times else None, hidden, list(dict.fromkeys(notes + loose)), errors
    )


def simulate_play(ctx: ToolContext, play: Play) -> tuple[Waveforms, list[SimCheck], list[str]]:
    """The whole run, its checks and its assumptions. Raises SimFailed or ValidationFailed."""
    netlist = build_netlist(play.circuit, play.analysis, play.steps, unfinished=True)
    waves = simulate(play.circuit, play.analysis, netlist, is_cancelled=lambda: ctx.cancelled)
    checks = run_checks(play.circuit, waves, play.analysis, [], [])
    unknown = unchecked(play.circuit, waves, play.analysis)
    return waves, checks, [*netlist.assumptions, *check_assumptions(play.analysis), *unknown]


def problems_of(play: Play, waves: Waveforms, checks: list[SimCheck]) -> list[str]:
    """Shorts, limits that are exceeded, and mistakes in the circuit, in words."""
    failed = [describe_check(c) for c in checks if not c.passed]
    return list(dict.fromkeys(_shorts(play.circuit, waves, play.hidden) + failed + play.errors))


def _run(ctx: ToolContext, play: Play | None, out: BenchRunOut, frames: bool) -> BenchRunOut:
    if play is None:
        return out.model_copy(update={"unfinished": ["Nothing is connected yet."]})
    out = out.model_copy(update={"unfinished": play.unfinished, "problems": play.errors})
    try:
        waves, checks, assumptions = simulate_play(ctx, play)
    except (SimFailed, ValidationFailed) as exc:
        return out.model_copy(update={"error": exc.message})
    visible = since(waves, play.hidden)
    return out.model_copy(
        update={
            "checks": checks,
            "problems": problems_of(play, waves, checks),
            "levels": _levels(visible),
            "assumptions": assumptions,
            "frames": list(frame_batches("bench", visible, play.shown)) if frames else [],
        }
    )


def _empty(store: ProjectStore, bench: Bench, changed_at: Quantity | None) -> BenchRunOut:
    return BenchRunOut(
        bench=_state(store, bench), error=None, problems=[], unfinished=[], checks=[], levels=[],
        assumptions=[], changed_at=changed_at, frames=[],
    )  # fmt: skip


@tool(
    name="bench_simulate",
    title="Operate circuit draft",
    read_only=True,
    destructive=False,
    long_running=True,
    recorded=False,
)
def benchsimulate_play(ctx: ToolContext, inp: BenchSimulateIn) -> BenchRunOut:
    """Operate controls of the user's circuit draft and simulate what happens. The run starts settled with the
    old settings, and the controls move after a tenth of it. Checks look at the second half. The controls keep
    their new settings for the next call. A circuit that can't be simulated gives an `error` instead of a
    result. This changes only the copy, is no evidence for a gate, and doesn't simulate heat or damage."""
    store = ctx.project
    with store.lock("bench"):
        bench = _load(store)
        if bench is None:
            raise NotFound("there is no draft; call bench_open first")
        length = (inp.duration or bench.duration).m_as("s")
        if not 1e-4 <= length <= MAX_DURATION_S:
            raise ValidationFailed("the run must last between 0.1 ms and 500 ms")
        times = [length * CHANGE_AT] if inp.changes else []
        values, pins = perform(bench, [], [(t, inp.changes) for t in times])
        bench.duration = inp.duration or bench.duration
        _save(store, bench)
        if inp.changes or inp.duration is not None:
            _tell(ctx, bench.circuit, bench.circuit)
    changed_at = Quantity(value=times[0], unit="s") if times else None
    return _run(ctx, plan(bench, times, values, pins, length), _empty(store, bench, changed_at), inp.frames)


def _switched_on(circuit: Circuit, values: _Values, moments: int) -> _Values:
    """The same with one more moment, at the start, before which the supplies give nothing."""
    out = {key: [states[0], *states] for key, states in values.items()}
    for instance in circuit.components:
        part = get_part(instance.component_id)
        volts = param(instance, part, "output_voltage")
        if part.params.get("supply_kind") == "source" and volts is not None:
            key = instance.ref, "output_voltage"
            out[key] = [Quantity(value=0, unit="V"), *values.get(key, [volts] * (moments + 1))]
    return out


def _performed(ctx: ToolContext, inp: Performance, start: float) -> tuple[Bench, Play | None]:
    """Do what `inp` says with the draft, which keeps the final settings."""
    store, length = ctx.project, inp.length.m_as("s")
    times = [m.at.m_as("s") for m in inp.moments]
    on = inp.power_on.m_as("s") if inp.power_on else None
    order = times if on is None else [on, *times]
    if not 1e-4 <= length - start or length > MAX_PLAY_S or start < 0:
        raise ValidationFailed(f"a run must last between 0.1 ms and {MAX_PLAY_S:g} s")
    if any(b - a < MIN_GAP_S for a, b in zip([0.0, *order], [*order, length], strict=True)):
        raise ValidationFailed("the moments must be in order, inside the run, and at least 20 us apart")
    with store.lock("bench"):
        bench = _load(store)
        if bench is None:
            raise NotFound("there is no draft; call bench_open first")
        was = bench.model_copy(deep=True)
        changes = [(t, m.changes) for t, m in zip(times, inp.moments, strict=True)]
        values, pins = perform(bench, inp.before, changes)
        if length > MAX_PWM_S and any(s.level == "pwm" for p in pins for s in p.values()):
            raise ValidationFailed(f"with PWM, a run can last at most {MAX_PWM_S * 1000:g} ms")
        if bench != was:
            _save(store, bench)
            _tell(ctx, bench.circuit, bench.circuit)
        if on is not None:
            values, pins = _switched_on(bench.circuit, values, len(times)), [pins[0], *pins]
    return bench, plan(bench, order, values, pins, length, start, settled=on is None)


@tool(
    name="bench_play",
    title="Play circuit draft",
    read_only=True,
    destructive=False,
    long_running=True,
    recorded=False,
)
def bench_play(ctx: ToolContext, inp: BenchPlayIn) -> BenchRunOut:
    """Operate the user's circuit draft several times during one run, such as pressing a button and letting
    go 0.3 s later. It is one story: a capacitor that is half full goes on from there. The run starts settled.
    The app's live mode uses this; to try one change, bench_simulate is simpler. It is no evidence for a
    gate."""
    start = inp.start.m_as("s") if inp.start else 0.0
    bench, play = _performed(ctx, inp, start)
    first = inp.moments[0].at if inp.moments else None
    return _run(ctx, play, _empty(ctx.project, bench, first), frames=True)


def current_bench(store: ProjectStore) -> Bench:
    """The user's draft, or a new copy of the design. Changes to it aren't kept."""
    old, design = _load(store), store.load_circuit()
    return _refreshed(old, design) if old else _copy(design)


def keep_run(
    ctx: ToolContext,
    circuit: Circuit,
    play: Play,
    waves: Waveforms,
    checks: list[SimCheck],
    assumptions: list[str],
    title: str,
    length: float,
    parameters: Params | None = None,
    files: dict[str, str] | None = None,
) -> SimRun:
    """Keep a run of the draft in the recordings, with other `files` beside its results. It proves nothing
    about the design."""
    store, kind = ctx.project, SimKind.SPICE_TRAN
    visible = since(waves, play.hidden)
    run = SimRun(
        id=f"spice-{uuid.uuid4().hex[:10]}",
        kind=kind,
        title=title,
        inputs_hash=content_hash([waves.netlist.text, play.analysis]),
        parameters={"draft": True, "stop_time": Quantity(value=length, unit="s"), **(parameters or {})},
        status="completed",
        checks=[c.model_copy(update={"requirement_ids": []}) for c in checks],
        assumptions=["This is a run of the draft, so it proves nothing about the design", *assumptions],
        completed_at=utcnow(),
    )
    results = store.run_path(run.id, kind, "results.npz")
    results.parent.mkdir(parents=True, exist_ok=True)
    save_waveforms(visible, results)
    for name, text in (files or {}).items():
        write_text_atomic(results.with_name(name), text)
    run.results_ref = store.relative(results)
    store.save_run(run)
    ctx.emit("sim.started", SimStarted(run_id=run.id, kind=kind, title=run.title, circuit=circuit))
    for batch in frame_batches(run.id, visible, play.shown):
        ctx.emit("sim.frame_batch", batch)
    ctx.emit("sim.completed", run)
    return run


class BenchRecordOut(Model):
    run: SimRun


@tool(
    name="bench_record",
    title="Record circuit draft",
    read_only=True,
    destructive=False,
    long_running=True,
    recorded=False,
)
def bench_record(ctx: ToolContext, inp: BenchRecordIn) -> BenchRecordOut:
    """Simulate the user's circuit draft like bench_play and keep the result in the project's recordings,
    where the user can replay it. It is marked as a draft run and is no evidence for a gate; use spice_run for
    that."""
    bench, play = _performed(ctx, inp, 0.0)
    if play is None:
        raise ValidationFailed("nothing is connected yet, so there is nothing to record")
    waves, checks, assumptions = simulate_play(ctx, play)  # nothing is kept if this fails
    run = keep_run(ctx, bench.circuit, play, waves, checks, assumptions, inp.title, inp.length.m_as("s"))
    return BenchRecordOut(run=run)
