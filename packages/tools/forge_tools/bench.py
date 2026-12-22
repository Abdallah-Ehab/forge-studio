"""A copy of the circuit to play with. It never changes the design, and its runs prove nothing for a gate."""

import json
from dataclasses import replace
from typing import Annotated, Literal

import numpy as np
from forge_core.errors import NotFound, SimFailed, ValidationFailed
from forge_core.event_types import SimFrameBatch
from forge_core.files import write_text_atomic
from forge_core.schemas import Circuit, Id, Model, Params, PinRef, Ref, SchematicPosition, SimCheck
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
)
from forge_electronics.checks import check_assumptions, run_checks, unchecked
from forge_electronics.circuit import (
    add_component,
    find_component,
    quantity,
    remove_component,
    update_component,
)
from forge_electronics.layout import arrange
from forge_electronics.netlist import Analysis, Step, build_netlist
from forge_electronics.simulation import Waveforms, frame_batches, simulate
from forge_electronics.sketch import cut, ground, join, runnable
from forge_electronics.validation import validate_circuit
from forge_parts import get_part, search_parts
from pydantic import Field, FiniteFloat

from forge_tools.parts import PartSummary, summarize
from forge_tools.registry import ToolContext, tool

MAX_DURATION_S = 0.5  # longer runs with PWM would need averaged models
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
    undo: list[Circuit] = Field(default_factory=list, description="Earlier versions, newest last")
    redo: list[Circuit] = Field(default_factory=list, description="Undone versions, newest last")


class BenchOut(Model):
    circuit: Circuit
    controls: list[Control]
    duration: Duration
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
        raise ValidationFailed("the bench file is damaged; open the bench with reset") from exc


def _save(store: ProjectStore, bench: Bench) -> None:
    write_text_atomic(_path(store), bench.model_dump_json(indent=2) + "\n")


def _state(store: ProjectStore, bench: Bench) -> BenchOut:
    return BenchOut(
        circuit=bench.circuit,
        controls=controls(bench.circuit, bench.pins),
        duration=bench.duration,
        design_changed=store.load_circuit().design_hash() != bench.copied_from,
        can_undo=bool(bench.undo),
        can_redo=bool(bench.redo),
    )


@tool(name="bench_open", title="Open live circuit", read_only=True, destructive=False, recorded=False)
def bench_open(ctx: ToolContext, inp: BenchOpenIn) -> BenchOut:
    """Open the user's live circuit: a copy of the project's circuit to try things on, with everything that
    can be operated, such as switches, knobs, supply voltages, motor loads and controller pins. The copy is
    made on first use, and is empty if the project has no circuit yet. `reset` starts over from the project's
    circuit. The design itself never changes."""
    store = ctx.project
    with store.lock("bench"):
        bench = None if inp.reset else _load(store)
        if bench is None:
            circuit = store.load_circuit()
            bench = Bench(circuit=circuit, copied_from=circuit.design_hash())
        if arrange(bench.circuit) or not _path(store).exists() or inp.reset:
            _save(store, bench)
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


@tool(name="bench_edit", title="Edit live circuit", read_only=True, destructive=False, recorded=False)
def bench_edit(ctx: ToolContext, inp: BenchEditIn) -> BenchOut:
    """Change the live circuit: add, move, rotate and remove parts, set values, connect two pins with a wire,
    put a pin on ground, cut a wire, undo and redo. Connecting pins of two nets joins the nets. All operations
    of a call succeed, or none does. This changes only the user's copy, never the project's circuit."""
    store = ctx.project
    with store.lock("bench"):
        bench = _load(store)
        if bench is None:
            raise NotFound("the live circuit isn't open; call bench_open first")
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
    return _state(store, bench)


class NoArgs(Model):
    """No arguments."""


class BenchPartsOut(Model):
    parts: list[PartSummary]


@tool(name="bench_parts", title="List parts for a circuit", read_only=True, destructive=False, recorded=False)
def bench_parts(ctx: ToolContext, inp: NoArgs) -> BenchPartsOut:
    """List every library part that can go in the live circuit, for a person to choose from. To look for a
    part with certain properties, use parts_search."""
    parts = [p for p in search_parts() if p.pins]
    return BenchPartsOut(parts=[summarize(p) for p in parts])


class BenchChange(Model):
    control: str = Field(description="Id of a control, from bench_open")
    value: ControlValue = Field(
        description="true or false for a switch or button, a number in the control's unit for a slider, "
        "a pin setting for a pin"
    )


class BenchSimulateIn(Model):
    changes: list[BenchChange] = Field(default_factory=list, description="Controls to operate first")
    duration: Duration | None = Field(default=None, description="Length of the run, at most 500 ms")
    frames: bool = Field(default=False, description="Also return the animation, which is large")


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


def _from(waves: Waveforms, start: float) -> Waveforms:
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


def _describe(check: SimCheck) -> str:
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


@tool(
    name="bench_simulate",
    title="Operate live circuit",
    read_only=True,
    destructive=False,
    long_running=True,
    recorded=False,
)
def bench_simulate(ctx: ToolContext, inp: BenchSimulateIn) -> BenchRunOut:
    """Operate controls of the live circuit and simulate what happens. The run starts settled with the old
    settings, and the controls move after a tenth of it. Checks look at the second half. The controls keep
    their new settings for the next call. A circuit that can't be simulated gives an `error` instead of a
    result. This changes only the copy, is no evidence for a gate, and doesn't simulate heat or damage."""
    store = ctx.project
    with store.lock("bench"):
        bench = _load(store)
        if bench is None:
            raise NotFound("the live circuit isn't open; call bench_open first")
        old_pins, before = dict(bench.pins), dict[Ref, Params]()
        for change in inp.changes:
            ref, old = operate(bench.circuit, bench.pins, change.control, change.value)
            before[ref] = {**old, **before.get(ref, {})}
        if inp.duration is not None:
            if not 1e-4 <= inp.duration.m_as("s") <= MAX_DURATION_S:
                raise ValidationFailed("the run must last between 0.1 ms and 500 ms")
            bench.duration = inp.duration
        _save(store, bench)

    length = bench.duration.m_as("s")
    at = Quantity(value=length * CHANGE_AT, unit="s")
    out = BenchRunOut(
        bench=_state(store, bench), error=None, problems=[], unfinished=[], checks=[], levels=[],
        assumptions=[], changed_at=at if inp.changes else None, frames=[],
    )  # fmt: skip
    circuit, notes = runnable(bench.circuit)
    if not circuit.nets:
        return out.model_copy(update={"unfinished": ["Nothing is connected yet."]})
    report = [i for i in validate_circuit(bench.circuit).issues if i.severity == "error"]
    loose = [f"{i.message[0].upper()}{i.message[1:]}." for i in report if i.code in _UNFINISHED]
    errors = [i.message for i in report if i.code not in _UNFINISHED and i.code not in _TOLD]
    out = out.model_copy(update={"unfinished": list(dict.fromkeys(notes + loose)), "problems": errors})
    new, old = stimuli(circuit, bench.pins), stimuli(circuit, old_pins)
    warm_up = WARM_UP_S if inp.changes and any(p and p.kind == "pwm" for p in old.values()) else 0.0
    total = warm_up + length
    shown = Analysis(
        stop_time=bench.duration,
        settle_time=Quantity(value=length * CHECK_FROM, unit="s"),
        stimuli=[p for p in new.values() if p],
    )
    analysis = shown.model_copy(
        update={
            "stop_time": Quantity(value=total, unit="s"),
            "settle_time": Quantity(value=warm_up + length * CHECK_FROM, unit="s"),
            "max_step": Quantity(value=max(length / 1000, total / 10_000), unit="s"),
        }
    )
    changed_pins = {key: old[key] for key in new if new[key] != old[key]}
    step = Step(warm_up + at.m_as("s"), before, changed_pins) if inp.changes else None
    try:
        netlist = build_netlist(circuit, analysis, step, unfinished=True)
        waves = simulate(circuit, analysis, netlist, is_cancelled=lambda: ctx.cancelled)
    except (SimFailed, ValidationFailed) as exc:
        return out.model_copy(update={"error": exc.message})
    checks = run_checks(circuit, waves, analysis, [], [])
    visible = _from(waves, warm_up)
    failed = [_describe(c) for c in checks if not c.passed]
    shorts = _shorts(circuit, waves, warm_up)
    return out.model_copy(
        update={
            "checks": checks,
            "problems": list(dict.fromkeys(shorts + failed + errors)),
            "levels": _levels(visible),
            "assumptions": [
                *netlist.assumptions,
                *check_assumptions(analysis),
                *unchecked(circuit, waves, analysis),
            ],
            "frames": list(frame_batches("bench", visible, shown)) if inp.frames else [],
        }
    )
