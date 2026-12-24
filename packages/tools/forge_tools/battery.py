"""How long the battery of a circuit lasts. The numbers of the batteries are in `forge_physics.batteries`."""

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Annotated, Self

import numpy as np
from forge_core.errors import NotFound, ValidationFailed
from forge_core.event_types import SimStarted
from forge_core.schemas import Circuit, Component, ComponentInstance, Id, Model, Ref, SimKind
from forge_core.store import ProjectStore
from forge_core.units import Current, Duration, Quantity, Voltage
from forge_electronics.circuit import find_component, param, quantity
from forge_electronics.netlist import BOARD_REGULATOR_A
from forge_electronics.simulation import Waveforms, load_waveforms, time_mean
from forge_parts import get_part
from forge_parts.own import base_of
from forge_physics.batteries import (
    BATTERIES,
    BatteryLifeIn,
    BatteryPhase,
    PhaseCost,
    battery_life,
    life_in_words,
    milliamps,
)
from forge_physics.derivation import CalcResult
from forge_physics.engcalc import Charge, Fraction
from pydantic import Field, model_validator

from forge_tools.bench import current_bench, plan, simulate_play, since
from forge_tools.physics import Titled, record_calculation
from forge_tools.registry import ToolContext, tool

_LOOK_S = 0.1  # how long the draft is simulated
_SAG = 0.1  # share of its voltage that a battery may lose inside before it's worth saying
_PASSES = ("switch", "connector", "passive", "semiconductor")


class LifePhase(Model):
    name: Annotated[str, Field(min_length=1, max_length=60)] = "always"
    current: Current | None = Field(default=None, description="From the battery, with everything counted")
    draft: bool = Field(
        default=False, description="Take the current from the user's draft, with its controls as they are"
    )
    run_id: Id | None = Field(
        default=None, description="Take the average of a recorded run, from spice_run, bench_record or "
        "firmware_run"
    )  # fmt: skip
    duration: Duration | None = Field(default=None, description="Length of the phase in each round")
    share: Fraction | None = Field(default=None, description="Share of the time, instead of `duration`")

    @model_validator(mode="after")
    def _one_source(self) -> Self:
        if (self.current is not None) + self.draft + (self.run_id is not None) != 1:
            raise ValueError("give one of current, draft and run_id")
        return self


class BatteryLifeToolIn(Titled):
    ref: Ref | None = Field(default=None, description="The battery in the circuit, such as BT1")
    battery_id: Id | None = Field(default=None, description="Or a battery of the library")
    capacity: Charge | None = Field(
        default=None, description="Or what is printed on any other one, such as 1200 mAh"
    )
    parallel: Annotated[int, Field(ge=1, le=100)] = Field(
        default=1, description="Equal batteries side by side. Cells in a row don't add capacity"
    )
    phases: Annotated[list[LifePhase], Field(max_length=20)] = Field(
        default_factory=list,
        description="What the device does in turns, such as awake for 2 s at 45 mA and asleep for 58 s at "
        "6 mA. Leave out to ask how long it lasts as the draft is now",
    )
    stops_below: Voltage | None = Field(
        default=None, description="Voltage that the device needs. Found by itself where the library knows it"
    )

    @model_validator(mode="after")
    def _one_battery(self) -> Self:
        if sum(x is not None for x in (self.ref, self.battery_id, self.capacity)) != 1:
            raise ValueError("give one of ref, battery_id and capacity")
        if self.ref is None and (not self.phases or any(p.current is None for p in self.phases)):
            raise ValueError("without `ref`, give the current of every phase")
        return self


class BoardDraw(Model):
    ref: Ref
    name: str
    awake: Quantity = Field(description="What the board itself draws, with nothing connected")
    asleep: Quantity = Field(description="The same while its chip sleeps")


class BatteryLifeOut(Model):
    summary: str = Field(description="The life in words")
    shortest: Quantity | None = Field(description="Null if only the upper limit is known")
    longest: Quantity
    average_current: Quantity
    peak_current: Quantity
    charge_per_day: Quantity
    phases: list[PhaseCost]
    advice: list[str] = Field(description="What costs most and what would help")
    warnings: list[str]
    boards: list[BoardDraw] = Field(description="Boards that this battery feeds")
    run_id: Id | None = Field(description="Of the kept calculation. Null when a person asked")
    result: CalcResult


@dataclass
class _Board:
    instance: ComponentInstance
    part: Component
    net: str
    """What feeds it."""
    ratio: float
    """How much of its current the battery has to give: less than all behind a buck converter."""
    simulated: float
    """What the simulation already counts, in A."""

    def draws(self, name: str) -> float | None:
        return quantity(self.instance, self.part, name, "A")


@dataclass
class _Fed:
    """What a battery feeds, found by following the wires."""

    boards: list[_Board] = field(default_factory=list)
    needs: list[tuple[Ref, float]] = field(default_factory=list)
    """Parts that see the battery's own voltage, and the least they work with."""


def _minus(circuit: Circuit, ref: Ref) -> set[tuple[Ref, str]]:
    return {(ref, p.id) for p in find_component(circuit, ref).pins if p.kind == "ground"}


def _through(instance: ComponentInstance, part: Component, pin: str) -> list[str]:
    """The other pins that current from this one can reach: contacts and such, but not the coil of a relay,
    which is a circuit of its own, or what only controls a transistor."""
    coil = {"A1", "A2"} if "coil_voltage" in part.params else set[str]()
    ways = {p.id for p in instance.pins if p.kind == "passive"}
    if pin not in ways:
        return []
    return sorted((ways & coil if pin in coil else ways - coil) - {pin})


def _is_source(part: Component) -> bool:
    return part.params.get("supply_kind") == "source"


def _fed(circuit: Circuit, ref: Ref, volts_at: Callable[[str], float | None] = lambda net: None) -> _Fed:
    """Follow the plus wire through switches, fuses, diodes, regulators and other batteries in the same row.
    `volts_at` tells the voltage of a net if it is known from a run."""
    parts = {c.ref: get_part(c.component_id) for c in circuit.components}
    nets = {(p.ref, p.pin): n for n in circuit.nets for p in n.pins}
    minus = _minus(circuit, ref)
    grounds = {n.name for n in circuit.nets if n.kind == "ground" or minus & {(p.ref, p.pin) for p in n.pins}}
    battery = find_component(circuit, ref)
    volts = quantity(battery, parts[ref], "output_voltage", "V") or 0.0
    plus = next(
        (nets[ref, p.id] for p in battery.pins if p.kind == "power_out" and (ref, p.id) in nets), None
    )
    out = _Fed()
    # Others in the same row, below this one, add their voltage.
    row = [ref]
    while below := next(
        (
            p.ref
            for n in circuit.nets
            if any(q.ref == row[-1] and (q.ref, q.pin) in _minus(circuit, row[-1]) for q in n.pins)
            for p in n.pins
            if p.ref not in row and _is_source(parts[p.ref]) and (p.ref, p.pin) not in _minus(circuit, p.ref)
        ),
        None,
    ):
        row.append(below)
        volts += quantity(find_component(circuit, below), parts[below], "output_voltage", "V") or 0.0
    todo = [(plus, len(row) == 1, 1.0)] if plus else []
    seen: set[str] = set()
    while todo:
        net, direct, ratio = todo.pop(0)
        if net.name in seen or net.name in grounds:
            continue
        seen.add(net.name)
        for pin in net.pins:
            if pin.ref == ref:
                continue
            instance, part = find_component(circuit, pin.ref), parts[pin.ref]
            kind = next(p.kind for p in instance.pins if p.id == pin.pin)
            least = None
            if _is_source(part):
                if kind == "ground":  # the next one in the row
                    volts += quantity(instance, part, "output_voltage", "V") or 0.0
                    outputs = [p.id for p in instance.pins if p.kind == "power_out"]
                    todo += [(nets[pin.ref, o], False, ratio) for o in outputs if (pin.ref, o) in nets]
            elif part.category == "mcu":
                on_input = pin.pin == part.params.get("supply_input_pin")
                if not on_input and pin.pin != part.params.get("logic_rail_pin"):
                    continue
                if all(b.instance.ref != pin.ref for b in out.boards):
                    counted = BOARD_REGULATOR_A if on_input else 0.0
                    out.boards.append(_Board(instance, part, net.name, ratio, counted))
                least = quantity(
                    instance, part, "input_voltage_min" if on_input else "supply_voltage_min", "V"
                )
            elif part.params.get("regulator_type"):
                if kind != "power_in":
                    continue
                least = quantity(instance, part, "supply_voltage_min", "V")
                behind = ratio
                outputs = [p.id for p in instance.pins if p.kind == "power_out" and (pin.ref, p.id) in nets]
                made = quantity(instance, part, "output_voltage", "V") or next(
                    (v for o in outputs if (v := volts_at(nets[pin.ref, o].name))), None
                )
                if part.params["regulator_type"] == "buck" and made and volts:
                    behind *= made / volts / float(str(part.params.get("efficiency", 1)))
                todo += [(nets[pin.ref, o], False, behind) for o in outputs]
            elif param(instance, part, "regulator_jumper"):  # a motor driver that also makes 5 V for a board
                if pin.pin == part.params.get("motor_supply_pin") and (made := nets.get((pin.ref, "+5V"))):
                    todo.append((made, False, ratio))
            elif part.category in _PASSES:
                ways = _through(instance, part, pin.pin)
                todo += [(nets[pin.ref, w], direct, ratio) for w in ways if (pin.ref, w) in nets]
            if direct and least is not None:
                out.needs.append((pin.ref, least))
    return out


@dataclass
class _Drawn:
    mean: float
    heavy: float
    peak: float
    fed: _Fed


def _drawn(axis: np.ndarray, channels: dict[str, np.ndarray], ref: Ref, circuit: Circuit) -> _Drawn:
    """What the battery gives during a run, in A. The simulation leaves out what boards draw themselves, so
    that is added while they have power."""
    if f"I({ref})" not in channels:
        raise NotFound(f"{ref} isn't connected in this run")

    def made(net: str) -> float | None:
        volts = channels.get(f"V({net})")
        if volts is None or volts.max() <= 0:
            return None
        return float(np.median(volts[volts > volts.max() / 2]))  # while the regulator is on

    fed = _fed(circuit, ref, made)
    amps = -channels[f"I({ref})"].astype(float)
    for board in fed.boards:
        own = board.draws("awake_current")
        least = quantity(board.instance, board.part, "supply_voltage_min", "V") or 0.0
        if own is not None and f"V({board.net})" in channels:
            amps = amps + (channels[f"V({board.net})"] > least) * (own - board.simulated) * board.ratio
    amps = np.maximum(amps, 0.0)
    mean = time_mean(axis, amps)
    return _Drawn(mean, time_mean(axis, amps**2) / mean if mean > 0 else 0.0, float(amps.max()), fed)


def _circuit_of(store: ProjectStore, run_id: Id) -> Circuit:
    """Runs of the draft carry their circuit; the others are runs of the design."""
    for event in store.events.of_type("sim.started"):
        started = SimStarted.model_validate(event.data)
        if started.run_id == run_id and started.circuit:
            return started.circuit
    return store.load_circuit()


def _look(ctx: ToolContext, phases: list[LifePhase], ref: Ref) -> tuple[Circuit, dict[int, _Drawn]]:
    """The circuit that the question is about, and what the battery gives in the phases taken from runs."""
    circuits: list[Circuit] = []
    drawn: dict[int, _Drawn] = {}
    draft: _Drawn | None = None
    for n, phase in enumerate(phases):
        if phase.run_id:
            run = ctx.project.load_run(phase.run_id)
            if run.kind != SimKind.SPICE_TRAN or run.results_ref is None:
                raise ValidationFailed(f"{run.id} has no currents over time; use a transient run")
            circuit = _circuit_of(ctx.project, run.id)
            find_component(circuit, ref)
            axis, channels = load_waveforms(ctx.project.resolve(run.results_ref))
            drawn[n] = _drawn(axis, channels, ref, circuit)
            circuits.append(circuit)
        elif phase.draft:
            if draft is None:
                bench = current_bench(ctx.project)
                find_component(bench.circuit, ref)
                play = plan(bench, [], {}, [dict(bench.pins)], _LOOK_S)
                if play is None:
                    raise ValidationFailed("nothing is connected yet, so nothing draws current")
                waves: Waveforms = since(simulate_play(ctx, play)[0], play.hidden)
                draft = _drawn(waves.axis, waves.channels, ref, play.circuit)
                circuits.append(bench.circuit)
            drawn[n] = draft
    return circuits[0] if circuits else current_bench(ctx.project).circuit, drawn


def _library_battery(
    instance: ComponentInstance | None, part: Component
) -> tuple[Id | None, Quantity | None]:
    """The battery whose data hold for this one, or its printed capacity. Other cells of the same shape can
    have another chemistry, so the maker's data hold only for unchanged ones."""
    known = base_of(part.id)
    given = {
        name: param(instance, part, name) if instance else part.params.get(name)
        for name in ("capacity", "output_voltage")
    }
    if known in BATTERIES and given["capacity"] == get_part(known).params["capacity"]:
        volts, usual = given["output_voltage"], get_part(known).params["output_voltage"]
        if part.id == known or volts == usual:
            return known, None
    if isinstance(given["capacity"], Quantity):
        return None, given["capacity"]
    if part.params.get("supply_kind") == "source":
        raise ValidationFailed(
            f"{part.name} isn't a battery with a known capacity; give the capacity instead"
        )
    raise ValidationFailed(f"{part.name} isn't a battery")


def _warnings(ref: Ref, volts: float, ohms: float, peak: float, fed: _Fed, circuit: Circuit) -> list[str]:
    out: list[str] = []
    for part, least in fed.needs:
        if least > volts:
            out.append(f"{part} needs at least {least:g} V, but {ref} gives only {volts:g} V, even when new.")
    if volts and peak * ohms > _SAG * volts:
        out.append(
            f"At the peak of {milliamps(peak * 1000)} the battery loses {peak * ohms:.2g} V of its "
            f"{volts:g} V inside, and more as it gets empty. The device may stop early."
        )
    fed_refs = {b.instance.ref for b in fed.boards}
    for c in circuit.components:
        part = get_part(c.component_id)
        if part.category != "mcu":
            continue
        if c.ref not in fed_refs:
            out.append(f"{c.ref} isn't powered by {ref}, so what it draws isn't counted.")
        elif quantity(c, part, "supply_current", "A") is not None:
            out.append(
                f"{c.ref} is counted with its highest current all the time, as while sending by radio. "
                "On average it draws far less, so measure it and give the current yourself."
            )
        elif quantity(c, part, "awake_current", "A") is None:
            out.append(f"Nobody has told the library what {c.ref} itself draws, so it's missing here.")
    return out


def _advice(phases: list[PhaseCost], fed: _Fed, longest: float, sleeps: bool, counted: bool) -> list[str]:
    worst = max(phases, key=lambda p: p.share_of_charge)
    life = life_in_words(None, worst.longest_if_halved.m_as("h")).removeprefix("Up to ")
    out: list[str] = []
    if len(phases) > 1:
        out.append(f"“{worst.name}” uses {worst.share_of_charge:.0%} of the charge.")
    if worst.longest_if_halved.m_as("h") > 1.05 * longest:
        where = f" in “{worst.name}”" if len(phases) > 1 else ""
        out.append(f"With half the current{where} it would last up to {life}.")
    for b in fed.boards:
        awake, asleep = b.draws("awake_current"), b.draws("sleeping_current")
        if awake is None or asleep is None:
            continue
        name = b.instance.ref
        if counted:
            who = f"Awake, {name}" if sleeps else name
            out.append(
                f"{who} itself draws about {milliamps(awake * b.ratio * 1000)} of this. The simulation "
                "leaves that out, so it is added here."
            )
        out.append(
            f"{'While its chip sleeps' if sleeps else 'Even while its chip sleeps'}, {name} draws about "
            f"{milliamps(asleep * b.ratio * 1000)}, for its regulator, USB chip and power light. "
            "For long life, take a board made for batteries."
        )
    return out


@tool(
    name="calc_battery_life",
    title="Calculate battery life",
    read_only=True,
    destructive=False,
    long_running=True,
    recorded=False,
)
def calc_battery_life(ctx: ToolContext, inp: BatteryLifeToolIn) -> BatteryLifeOut:
    """How long a battery lasts: a battery of the user's circuit draft, of the library, or any other by its
    capacity. Say what the device does in `phases`, with currents given by hand or taken from the draft or a
    recorded run. Returns a range or an upper limit, what costs most and what would help. Tell the user the
    assumptions and warnings too. Simulated currents also get what an Arduino itself draws; currents by hand
    must include everything. With the draft or one of its runs it is no evidence for a gate."""
    phases = inp.phases or [LifePhase(name="as it is now", draft=True)]
    fed, circuit, drawn = _Fed(), Circuit(), dict[int, _Drawn]()
    instance = None
    if inp.ref:
        circuit, drawn = _look(ctx, phases, inp.ref)
        instance = find_component(circuit, inp.ref)
        fed = next((d.fed for d in drawn.values()), None) or _fed(circuit, inp.ref)
    part_id = instance.component_id if instance else inp.battery_id
    part = get_part(part_id) if part_id else None
    known, capacity = _library_battery(instance, part) if part else (None, inp.capacity)
    limit = part.params.get("max_current") if part else None

    given: list[BatteryPhase] = []
    for n, p in enumerate(phases):
        d = drawn.get(n)
        current = Quantity(value=d.mean * 1000, unit="mA") if d else p.current
        assert current is not None
        given.append(
            BatteryPhase(
                name=p.name,
                current=current,
                heavy_current=Quantity(value=d.heavy * 1000, unit="mA") if d else None,
                peak_current=Quantity(value=d.peak * 1000, unit="mA") if d else None,
                duration=p.duration,
                share=p.share,
            )
        )
    needs = max((v for _, v in fed.needs), default=None)
    life = battery_life(
        BatteryLifeIn(
            battery_id=known,
            capacity=capacity,
            parallel=inp.parallel,
            phases=given,
            stops_below=inp.stops_below or (Quantity(value=needs, unit="V") if needs else None),
            max_current=limit if isinstance(limit, Quantity) else None,
        )
    )
    result, out = life.result, life.result.outputs
    peak = out["peak_current"]
    assert isinstance(peak, Quantity)
    warnings = life.warnings
    if part:
        volts = param(instance, part, "output_voltage") if instance else part.params.get("output_voltage")
        ohms = part.params.get("internal_resistance")
        warnings = _warnings(
            inp.ref or part.name,
            volts.m_as("V") if isinstance(volts, Quantity) else 0.0,
            ohms.m_as("ohm") / inp.parallel if isinstance(ohms, Quantity) else 0.0,
            peak.m_as("A"), fed, circuit,
        ) + warnings  # fmt: skip
    for ref, least in fed.needs:
        if least == needs and not inp.stops_below:
            result.assumptions.insert(
                0, f"It ends when the battery falls below the {least:g} V that {ref} needs."
            )
            break
    if drawn and fed.boards:
        if any(p.draft for p in phases):
            result.assumptions.append(
                "In the draft, the pins do what the controls say, not what the code does. For that, use a "
                "recording of the code."
            )
        if any(b.draws("awake_current") for b in fed.boards):
            result.assumptions.append(
                "What the Arduino itself draws is a published value, and it differs from board to board."
            )
    if known and part and instance and "output_voltage" in instance.params:
        if instance.params["output_voltage"] != part.params["output_voltage"]:
            result.assumptions.append(f"Its voltage was changed, but it still counts as a new {part.name}.")
    if life.keeps_no_longer:
        warnings.append("The battery gets too old before it is empty.")
    shortest, longest = life.shortest, life.longest
    uses_draft = any(p.draft for p in phases) or any(
        ctx.project.load_run(p.run_id).parameters.get("draft") for p in phases if p.run_id
    )
    run_id = None
    if ctx.actor != "user":
        if uses_draft:
            result.assumptions.append("It uses the draft, so it proves nothing about the design")
        run_id = record_calculation(ctx, "Battery life", inp.title, inp, result, uses_draft).run_id

    def of(name: str) -> Quantity:
        value = out[name]
        assert isinstance(value, Quantity)
        return value

    boards = [(b.instance.ref, b.part.name, b.draws("awake_current"), b.draws("sleeping_current"), b.ratio)
              for b in fed.boards]  # fmt: skip
    return BatteryLifeOut(
        summary=life_in_words(shortest.m_as("h") if shortest else None, longest.m_as("h")),
        shortest=shortest,
        longest=longest,
        average_current=of("average_current"),
        peak_current=peak,
        charge_per_day=of("charge_per_day"),
        phases=life.phases,
        advice=_advice(life.phases, fed, longest.m_as("h"), len(phases) > 1, bool(drawn)),
        warnings=warnings,
        boards=[
            BoardDraw(
                ref=ref, name=name,
                awake=Quantity(value=awake * ratio * 1000, unit="mA"),
                asleep=Quantity(value=asleep * ratio * 1000, unit="mA"),
            )
            for ref, name, awake, asleep, ratio in boards
            if awake is not None and asleep is not None
        ],
        run_id=run_id,
        result=result,
    )  # fmt: skip
