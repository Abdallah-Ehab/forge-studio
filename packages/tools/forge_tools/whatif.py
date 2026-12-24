"""What if a value were different? Many runs of the user's circuit draft, each with other values. Nothing is
kept: the draft stays as it is, and the results prove nothing for a gate."""

import os
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Annotated, Literal

import numpy as np
from forge_core.errors import NotFound, SimFailed, ValidationFailed
from forge_core.schemas import Circuit, ComponentInstance, Model, Ref
from forge_core.units import Quantity
from forge_electronics.bench import controls, operate
from forge_electronics.circuit import find_component, param, update_component
from forge_electronics.simulation import time_mean
from forge_parts import get_part
from pydantic import Field, FiniteFloat

from forge_tools.bench import CHECK_FROM, Bench, current_bench, describe_check, plan, simulate_play
from forge_tools.registry import ToolContext, tool

Side = Literal[-1, 1]

MAX_WATCHED = 4
MAX_VARIED = 12  # parts that are a bit off, each needs two runs


class Seen(Model):
    """One signal in the second half of a run, when things have settled."""

    channel: str
    average: float
    lowest: float
    highest: float
    unit: str


class Tried(Model):
    value: FiniteFloat
    error: str | None = Field(default=None, description="Why this run gave no result")
    seen: list[Seen] = Field(default_factory=list)
    problems: list[str] = Field(default_factory=list, description="Limits that this value breaks, in words")


class TryValuesIn(Model):
    vary: str = Field(
        description="A resistor, capacitor or inductor (R1), or a slider of bench_open (R1.position)"
    )
    low: FiniteFloat
    high: FiniteFloat
    unit: str = Field(default="", description="Of low and high, such as ohm. Leave out for a slider")
    count: Annotated[int, Field(ge=2, le=25)] = 9
    watch: Annotated[list[str], Field(max_length=MAX_WATCHED)] = Field(
        default_factory=list, description="Signals such as V(OUT) or I(D1). Leave out for the likely ones"
    )


class TryValuesOut(Model):
    vary: str
    unit: str
    now: FiniteFloat = Field(description="The value that the draft has, in `unit`")
    logarithmic: bool = Field(description="The values are spaced by ratio, not by difference")
    tried: list[Tried]
    fine: list[FiniteFloat] = Field(description="The values that break no limit")
    assumptions: list[str]


class SpreadIn(Model):
    resistors: Annotated[float, Field(ge=0, le=50)] = Field(default=5, description="Percent off, up or down")
    capacitors: Annotated[float, Field(ge=0, le=80)] = Field(default=20, description="Percent off")
    supplies: Annotated[float, Field(ge=0, le=50)] = Field(default=5, description="Percent off")
    watch: Annotated[list[str], Field(max_length=MAX_WATCHED)] = Field(
        default_factory=list, description="Signals such as V(OUT) or I(D1). Leave out for the likely ones"
    )


class Spread(Model):
    channel: str
    unit: str
    normal: float = Field(description="Average with the exact values")
    lowest: float = Field(description="Average when everything is off in the worst direction")
    highest: float
    most: Ref | None = Field(description="The part that moves this signal most")
    share: float = Field(description="How much of the movement comes from that part, 0 to 1")


class SpreadOut(Model):
    varied: list[str] = Field(description="What was changed, in words")
    runs: int
    signals: list[Spread]
    always: list[str] = Field(description="Problems that the exact values have already")
    sometimes: list[str] = Field(description="Problems that only appear when parts are off, with the parts")
    assumptions: list[str]


@dataclass
class _Run:
    seen: dict[str, Seen]
    problems: dict[str, str]
    """What failed, to its description. The numbers in a description differ from run to run."""
    assumptions: list[str]
    error: str | None = None


def _simulate(ctx: ToolContext, bench: Bench, change: Callable[[Bench], None]) -> _Run:
    bench = bench.model_copy(deep=True)
    change(bench)
    length = bench.duration.m_as("s")
    play = plan(bench, [], {}, [dict(bench.pins)], length)
    if play is None:
        raise ValidationFailed("nothing is connected yet, so there is nothing to try")
    try:
        waves, checks, assumptions = simulate_play(ctx, play)
    except (SimFailed, ValidationFailed) as exc:
        return _Run({}, {}, [], exc.message)
    late = waves.axis >= play.hidden + length * CHECK_FROM
    seen = {
        name: Seen(
            channel=name, average=time_mean(waves.axis[late], v[late]), lowest=float(np.min(v[late])),
            highest=float(np.max(v[late])), unit="V" if name.startswith("V") else "A",
        )
        for name, v in waves.channels.items()
    }  # fmt: skip
    problems = {c.name: describe_check(c) for c in checks if not c.passed}
    return _Run(seen, problems | {e: e for e in play.errors}, assumptions)


def _simulate_all(ctx: ToolContext, bench: Bench, changes: list[Callable[[Bench], None]]) -> list[_Run]:
    """Several at a time, because each run is a program of its own that mostly keeps one processor busy."""
    done = 0

    def one(change: Callable[[Bench], None]) -> _Run:
        nonlocal done
        run = _simulate(ctx, bench, change)
        done += 1
        ctx.progress(done / len(changes), f"Run {done} of {len(changes)}", record=False)
        return run

    with ThreadPoolExecutor(max(1, min(4, (os.cpu_count() or 2) // 2))) as pool:
        return list(pool.map(one, changes))


def _watched(circuit: Circuit, run: _Run, wanted: list[str]) -> list[str]:
    for name in wanted:
        if name not in run.seen:
            raise NotFound(f"no signal {name!r}", {"signals": sorted(run.seen)})
    if wanted:
        return list(dict.fromkeys(wanted))
    useful = [c.ref for c in circuit.components if _shines_or_turns(c)]
    supplied = {
        n.name for n in circuit.nets for p in n.pins if n.kind == "ground" or _is_supply(circuit, p.ref)
    }
    likely = [f"I({r})" for r in useful]
    likely += [f"V({n.name})" for n in circuit.nets if n.name not in supplied and n.kind != "power"]
    return [name for name in likely if name in run.seen][:MAX_WATCHED]


def _shines_or_turns(instance: ComponentInstance) -> bool:
    part = get_part(instance.component_id)
    led = "forward_voltage" in part.params and "max_voltage" not in part.params  # a diode has both
    return led or part.category == "motor"


def _is_supply(circuit: Circuit, ref: Ref) -> bool:
    return get_part(find_component(circuit, ref).component_id).params.get("supply_kind") == "source"


def _spaced(low: float, high: float, count: int, by_ratio: bool) -> list[float]:
    points = np.geomspace(low, high, count) if by_ratio else np.linspace(low, high, count)
    return [float(f"{v:.4g}") for v in points]


@tool(
    name="bench_try_values",
    title="Try other values",
    read_only=True,
    destructive=False,
    long_running=True,
    recorded=False,
)
def bench_try_values(ctx: ToolContext, inp: TryValuesIn) -> TryValuesOut:
    """Simulate the user's circuit draft with several values of one part or slider, to see how the circuit
    depends on it and which values break no limit. Everything else stays as it is, and so does the draft.
    Use it to choose a value instead of guessing. No evidence for a gate."""
    if not inp.low < inp.high:
        raise ValidationFailed("the first value must be smaller than the last one")
    bench = current_bench(ctx.project)
    slider = next((c for c in controls(bench.circuit, bench.pins) if c.id == inp.vary), None)
    if slider is not None:
        if slider.kind != "slider" or not isinstance(slider.value, (int, float)):
            raise ValidationFailed(f"{inp.vary} has no values in between, so there is nothing to try")
        if slider.reading:
            raise ValidationFailed(f"only code notices {inp.vary}, the circuit doesn't change with it")
        if inp.unit not in ("", slider.unit):
            raise ValidationFailed(f"{inp.vary} is measured in {slider.unit or 'plain numbers'}")
        unit, now, by_ratio = slider.unit, float(slider.value), slider.logarithmic and inp.low > 0

        def setter(value: float) -> Callable[[Bench], None]:
            return lambda b: _done(operate(b.circuit, b.pins, inp.vary, value))
    else:
        instance = find_component(bench.circuit, inp.vary)
        value = _value_of(instance)
        if value is None:
            raise ValidationFailed(f"{inp.vary} has no single value to try", {"sliders": _sliders(bench)})
        if inp.low <= 0:
            raise ValidationFailed("the values must be more than zero")
        unit = inp.unit or str(value.unit)
        if not value.is_compatible(unit):
            raise ValidationFailed(f"{inp.vary} is measured in {value.unit}, not in {unit}")
        now, by_ratio = value.m_as(unit), inp.high / inp.low > 5

        def setter(value: float) -> Callable[[Bench], None]:
            return lambda b: _done(update_component(b.circuit, inp.vary, Quantity(value=value, unit=unit)))

    values = _spaced(inp.low, inp.high, inp.count, by_ratio)
    runs = _simulate_all(ctx, bench, [setter(v) for v in values])
    good = next((r for r in runs if r.error is None), None)
    if good is None:
        raise SimFailed(runs[0].error or "no run gave a result")
    watch = _watched(bench.circuit, good, inp.watch)
    tried = [
        Tried(
            value=v, error=r.error, seen=[r.seen[w] for w in watch if w in r.seen],
            problems=list(r.problems.values()),
        )
        for v, r in zip(values, runs, strict=True)
    ]  # fmt: skip
    return TryValuesOut(
        vary=inp.vary, unit=unit, now=now, logarithmic=by_ratio, tried=tried,
        fine=[t.value for t in tried if not t.problems and t.error is None],
        assumptions=["Averages over the second half of each run", *good.assumptions],
    )  # fmt: skip


def _done(_: object) -> None:
    """For a change that also returns something."""


def _sliders(bench: Bench) -> list[str]:
    return [c.id for c in controls(bench.circuit, bench.pins) if c.kind == "slider" and not c.reading]


def _value_of(instance: ComponentInstance) -> Quantity | None:
    value = instance.value or get_part(instance.component_id).params.get("value")
    return value if isinstance(value, Quantity) else None


@dataclass
class _Varied:
    ref: Ref
    what: str
    percent: float

    def apply(self, bench: Bench, side: Side) -> None:
        instance = find_component(bench.circuit, self.ref)
        factor = 1 + side * self.percent / 100
        if self.what == "supplies":
            volts = param(instance, get_part(instance.component_id), "output_voltage")
            assert isinstance(volts, Quantity)
            changed = Quantity(value=volts.value * factor, unit=volts.unit)
            instance.params = {**instance.params, "output_voltage": changed}
        else:
            value = _value_of(instance)
            assert value is not None
            update_component(bench.circuit, self.ref, Quantity(value=value.value * factor, unit=value.unit))


def _varied(circuit: Circuit, inp: SpreadIn) -> list[_Varied]:
    percent = {"resistors": inp.resistors, "capacitors": inp.capacitors, "supplies": inp.supplies}
    found: list[_Varied] = []
    for c in circuit.components:
        value = _value_of(c)
        if _is_supply(circuit, c.ref):
            what = "supplies"
        elif value and value.is_compatible("ohm"):
            what = "resistors"
        elif value and value.is_compatible("F"):
            what = "capacitors"
        else:
            continue
        if not percent[what]:
            continue
        found.append(_Varied(c.ref, what, percent[what]))
    return found


@tool(
    name="bench_try_spread",
    title="Try with real parts",
    read_only=True,
    destructive=False,
    long_running=True,
    recorded=False,
)
def bench_try_spread(ctx: ToolContext, inp: SpreadIn) -> SpreadOut:
    """Simulate the user's circuit draft with parts that are a bit off, as real ones are: resistors,
    capacitors and supplies. Each is tried alone at both ends of its range, then all of them together in the
    directions that push each watched signal furthest down and up. Shows how far the signals can move, which
    part matters most, and problems that the exact values hide. The draft stays as it is. No evidence."""
    bench = current_bench(ctx.project)
    varied = _varied(bench.circuit, inp)
    if not varied:
        raise ValidationFailed("there is no resistor, capacitor or supply here that could be off")
    if len(varied) > MAX_VARIED:
        raise ValidationFailed(
            f"{len(varied)} parts would take too long, {MAX_VARIED} is the most. Set a group to 0 percent",
            {"parts": [v.ref for v in varied]},
        )
    sides: tuple[Side, ...] = (-1, 1)
    alone: list[tuple[_Varied, Side]] = [(v, side) for v in varied for side in sides]

    def together(directions: list[Side]) -> Callable[[Bench], None]:
        def change(b: Bench) -> None:
            for v, side in zip(varied, directions, strict=True):
                v.apply(b, side)

        return change

    first = _simulate_all(
        ctx, bench, [lambda b: None, *((lambda b, v=v, s=s: v.apply(b, s)) for v, s in alone)]
    )
    normal, single = first[0], first[1:]
    if normal.error:
        raise SimFailed(normal.error)
    watch = _watched(bench.circuit, normal, inp.watch)

    # Which way each part pushes each signal. Together, these ways give the worst case.
    def push(n: int, name: str) -> float:
        low, high = single[2 * n], single[2 * n + 1]
        if low.error or high.error:
            return 0.0
        return high.seen[name].average - low.seen[name].average

    pushes = {name: [push(n, name) for n in range(len(varied))] for name in watch}
    corners: dict[tuple[Side, ...], None] = {}
    for ways in pushes.values():
        up: list[Side] = [1 if p >= 0 else -1 for p in ways]
        down: list[Side] = [-1 if p >= 0 else 1 for p in ways]
        corners[tuple(up)] = corners[tuple(down)] = None
    worst = _simulate_all(ctx, bench, [together(list(c)) for c in corners])

    def words(directions: list[tuple[_Varied, Side]]) -> str:
        return ", ".join(f"{v.ref} {'+' if s > 0 else '-'}{v.percent:g} %" for v, s in directions)

    told: list[tuple[list[tuple[_Varied, Side]], _Run]] = [
        ([a], r) for a, r in zip(alone, single, strict=True)
    ]
    told += [(list(zip(varied, c, strict=True)), r) for c, r in zip(corners, worst, strict=True)]
    sometimes: dict[str, str] = {}
    for directions, run in told:
        found = {"no result": f"No result: {run.error}"} if run.error else run.problems
        for key, text in found.items():
            if key not in normal.problems:
                sometimes.setdefault(key, f"{text}. With {words(directions)}")

    signals: list[Spread] = []
    results = [r for r in (normal, *single, *worst) if not r.error]
    for name in watch:
        moves = [abs(p) for p in pushes[name]]
        top = int(np.argmax(moves))
        still = moves[top] <= max(1e-9, 1e-6 * abs(normal.seen[name].average))  # only rounding
        averages = [r.seen[name].average for r in results]
        signals.append(
            Spread(
                channel=name, unit=normal.seen[name].unit, normal=normal.seen[name].average,
                lowest=min(averages), highest=max(averages),
                most=None if still else varied[top].ref,
                share=0.0 if still else moves[top] / sum(moves),
            )
        )  # fmt: skip
    return SpreadOut(
        varied=[f"{v.ref}: {v.percent:g} % up and down" for v in varied], runs=len(first) + len(worst),
        signals=signals, always=list(normal.problems.values()), sometimes=list(sometimes.values()),
        assumptions=[
            "Averages over the second half of each run",
            "Only the ends of each range are tried. A worst case in between isn't noticed",
            "Chips, transistors, LEDs and motors differ from piece to piece too. That isn't included",
            *normal.assumptions,
        ],
    )  # fmt: skip
