"""Electronics tools and the evidence check for gate G2."""

import uuid
from typing import Annotated, Any, Literal

import numpy as np
from forge_core.errors import Cancelled, ForgeError, ValidationFailed
from forge_core.event_types import ComponentRemoved, SimStarted
from forge_core.files import write_text_atomic
from forge_core.schemas import (
    Circuit,
    ComponentInstance,
    Gate,
    Id,
    Model,
    Net,
    NetName,
    Params,
    ParamValue,
    PinRef,
    PowerRail,
    Proposal,
    Ref,
    RelPath,
    Requirement,
    SchematicPosition,
    SimKind,
    SimRun,
    Stage,
    content_hash,
    utcnow,
)
from forge_core.store import ProjectStore
from forge_core.units import Current, Quantity, Voltage
from forge_core.workflow import register_evidence_validator
from forge_electronics import circuit as edit
from forge_electronics.checks import Measurement, check_assumptions, run_checks, unchecked, verdict
from forge_electronics.kicad import ErcReport, run_erc
from forge_electronics.layout import arrange
from forge_electronics.netlist import Analysis, build_netlist
from forge_electronics.simulation import (
    KINDS,
    frame_batches,
    load_waveforms,
    save_waveforms,
    simulate,
    thin,
    time_mean,
)
from forge_electronics.validation import CircuitIssue, ValidationReport, validate_circuit
from forge_parts import get_part
from forge_parts.own import is_own
from pydantic import Field

from forge_tools.boards import export_project
from forge_tools.registry import ToolContext, tool

RESULTS_FILE = "results.npz"
_SPICE = {SimKind.SPICE_OP, SimKind.SPICE_TRAN, SimKind.SPICE_AC}
# With these the netlist would be meaningless. Others, such as an overloaded supply, can be simulated.
_UNSIMULATABLE = {
    "empty_circuit",
    "missing_ground",
    "split_ground",
    "ground_pin_off_ground",
    "unconnected_component",
    "floating_pin",
    "dangling_net",
    "shorted_rail",
}


class NoArgs(Model):
    """No arguments."""


# --- Circuit --------------------------------------------------------------------------------------

PinName = Annotated[str, Field(pattern=r"^[^\s().]+\.[^\s()]+$", description="`<ref>.<pin id>`, e.g. U1.VIN")]


def _pins(names: list[str]) -> list[PinRef]:
    return [PinRef(ref=ref, pin=pin) for ref, pin in (n.split(".", 1) for n in names)]


class AddComponentIn(Model):
    part_id: Id = Field(description="Id from parts_search")
    ref: Ref | None = Field(default=None, description="Designator such as R1; assigned if left out")
    value: ParamValue | None = Field(default=None, description="Main value of a generic part, e.g. 10 kohm")
    params: Params = Field(
        default_factory=dict, description="Overrides of the part's parameters, e.g. current_limit of a driver"
    )
    position: SchematicPosition | None = Field(
        default=None, description="Place on the schematic; usually left out, see circuit_arrange"
    )


class ComponentOut(Model):
    component: ComponentInstance
    notes: list[str] = Field(description="Limits and assumptions of the library part")


def _component_out(component: ComponentInstance) -> ComponentOut:
    part = get_part(component.component_id)
    notes = list(part.notes)
    if part.verification == "unverified":
        notes.insert(0, "This part's data has not been checked against a datasheet.")
    used = {str(v).removeprefix("$") for v in part.spice.params.values()} if part.spice else set[str]()
    if unknown := sorted(set(component.params) - set(part.params) - used):
        notes.insert(0, f"Not parameters of this part, so probably without effect: {', '.join(unknown)}.")
    return ComponentOut(component=component, notes=notes)


@tool(
    name="circuit_add_component",
    title="Add component",
    read_only=False,
    destructive=False,
    stage=Stage.ELECTRONICS_DESIGN,
)
def circuit_add_component(ctx: ToolContext, inp: AddComponentIn) -> ComponentOut:
    """Place a part from the library in the circuit. Returns the component with its ref and pin ids, and the
    part's notes. It doesn't connect anything."""
    with ctx.project.edit_circuit() as circuit:
        component = edit.add_component(circuit, inp.part_id, inp.ref, inp.value, inp.params)
        component.position = inp.position
    ctx.emit("circuit.component_added", component)
    return _component_out(component)


class UpdateComponentIn(Model):
    ref: Ref
    value: ParamValue | None = Field(default=None, description="New main value; left out means unchanged")
    params: Params = Field(default_factory=dict, description="Overrides to add or change; others stay")
    position: SchematicPosition | None = None


@tool(
    name="circuit_update_component",
    title="Change component",
    read_only=False,
    destructive=False,
    stage=Stage.ELECTRONICS_DESIGN,
)
def circuit_update_component(ctx: ToolContext, inp: UpdateComponentIn) -> ComponentOut:
    """Change the value, parameter overrides or schematic position of a component, keeping its connections.
    To use a different part, remove the component and add the other one."""
    with ctx.project.edit_circuit() as circuit:
        component = edit.update_component(circuit, inp.ref, inp.value, inp.params)
        component.position = inp.position or component.position
    ctx.emit("circuit.component_added", component)
    return _component_out(component)


class ConnectIn(Model):
    net: NetName = Field(description="Net name, e.g. 5V or PAN_STEP. GND is the ground net")
    pins: list[PinName] = Field(default_factory=list)
    kind: Literal["signal", "power", "ground"] | None = Field(
        default=None,
        description="Assigned if left out: ground for GND, power if voltage is given, else signal",
    )
    voltage: Voltage | None = Field(
        default=None, description="Makes the net a supply rail with this voltage, which runs then check"
    )
    max_current: Current | None = Field(default=None, description="Current budget of the rail")


class NetOut(Model):
    net: Net


@tool(
    name="circuit_connect",
    title="Connect pins",
    read_only=False,
    destructive=False,
    stage=Stage.ELECTRONICS_DESIGN,
)
def circuit_connect(ctx: ToolContext, inp: ConnectIn) -> NetOut:
    """Connect pins to a net, creating the net if needed, and optionally declare it a supply rail. Returns the
    whole net. A pin that is already on another net is refused; take it off with circuit_remove first."""
    if inp.max_current and not inp.voltage:
        raise ValidationFailed("max_current goes with voltage")
    rail = PowerRail(net=inp.net, voltage=inp.voltage, max_current=inp.max_current) if inp.voltage else None
    with ctx.project.edit_circuit() as circuit:
        if not inp.pins and edit.find_net(circuit, inp.net) is None:
            raise ValidationFailed(f"net {inp.net!r} doesn't exist yet, so give the pins to connect")
        net = edit.connect(circuit, inp.net, _pins(inp.pins), inp.kind, rail)
    ctx.emit("circuit.net_connected", net)
    return NetOut(net=net)


class RemoveIn(Model):
    refs: list[Ref] = Field(default_factory=list, description="Components to remove, with their connections")
    pins: list[PinName] = Field(default_factory=list, description="Pins to disconnect")


class RemoveOut(Model):
    removed: list[Ref]
    changed_nets: list[Net] = Field(description="Nets that lost pins; one without pins no longer exists")


@tool(
    name="circuit_remove",
    title="Remove from circuit",
    read_only=False,
    destructive=True,
    stage=Stage.ELECTRONICS_DESIGN,
)
def circuit_remove(ctx: ToolContext, inp: RemoveIn) -> RemoveOut:
    """Remove components, or disconnect single pins from their nets. Nets left without pins disappear too."""
    if not inp.refs and not inp.pins:
        raise ValidationFailed("give refs or pins to remove")
    changed: dict[str, Net] = {}
    with ctx.project.edit_circuit() as circuit:
        for net in edit.disconnect(circuit, _pins(inp.pins)):
            changed[net.name] = net
        for ref in inp.refs:
            for net in edit.remove_component(circuit, ref):
                changed[net.name] = net
    for ref in inp.refs:
        ctx.emit("circuit.component_removed", ComponentRemoved(ref=ref))
    for net in changed.values():
        ctx.emit("circuit.net_connected", net)
    return RemoveOut(removed=inp.refs, changed_nets=list(changed.values()))


class CircuitOut(Model):
    circuit: Circuit
    design_hash: str = Field(description="Runs with the same design_hash simulated this circuit")


@tool(name="circuit_get", title="Get circuit", read_only=True, destructive=False)
def circuit_get(ctx: ToolContext, inp: NoArgs) -> CircuitOut:
    """Return the whole circuit: components with their values and pins, nets, and supply rails."""
    circuit = ctx.project.load_circuit()
    return CircuitOut(circuit=circuit, design_hash=circuit.design_hash())


@tool(
    name="circuit_validate",
    title="Check circuit",
    read_only=True,
    destructive=False,
    stage=Stage.ELECTRONICS_DESIGN,
)
def circuit_validate(ctx: ToolContext, inp: NoArgs) -> ValidationReport:
    """Check the circuit without simulating it: floating pins, shorted rails, missing ground, supply ranges,
    logic levels, and the worst-case load on every supply. Returns errors, warnings and the power budget.
    It says nothing about behaviour over time."""
    return validate_circuit(ctx.project.load_circuit())


class ArrangeIn(Model):
    keep_positions: bool = Field(default=True, description="Leave components that already have a place alone")


class ArrangeOut(Model):
    moved: list[Ref]


@tool(
    name="circuit_arrange",
    title="Arrange schematic",
    read_only=False,
    destructive=False,
    stage=Stage.ELECTRONICS_DESIGN,
)
def circuit_arrange(ctx: ToolContext, inp: ArrangeIn) -> ArrangeOut:
    """Place the components on the schematic: supplies on the left, motors on the right, small parts next to
    what they belong to. Changes only the drawing, so earlier simulation runs stay valid."""
    with ctx.project.edit_circuit() as circuit:
        moved = arrange(circuit, keep=inp.keep_positions)
    for component in moved:
        ctx.emit("circuit.component_added", component)
    return ArrangeOut(moved=[c.ref for c in moved])


# --- Simulation -----------------------------------------------------------------------------------


class SpiceRunIn(Model):
    title: Annotated[str, Field(max_length=120)] = Field(default="", description="What this run shows")
    analysis: Analysis
    measurements: list[Measurement] = Field(
        default_factory=list, description="What to measure and compare, on top of the automatic checks"
    )


class SpiceRunOut(Model):
    run: SimRun
    failed: list[str] = Field(description="Failed checks in words")


def _describe(analysis: Analysis) -> Params:
    fields = analysis.model_dump(exclude={"stimuli"}, exclude_none=True, exclude_unset=True)
    settings: Params = {name: getattr(analysis, name) for name in fields}
    settings["kind"] = analysis.kind
    settings["averaged"] = analysis.is_averaged
    for s in analysis.stimuli:
        words = [s.kind]
        if s.frequency and s.duty is not None:
            words.append(f"{s.frequency} at {s.duty:.4g} duty")
        words += [f"{word} {t}" for word, t in (("from", s.start), ("to", s.stop)) if t]
        settings[f"{s.ref}.{s.pin}"] = " ".join(words)
    return settings


OWN_PARTS = "own_parts"
"""Where a run records the state of the user's own parts."""


def requirement_key(id: str) -> str:
    """Where a run records the requirement it checked. Shared with the G4 evidence."""
    return f"requirement({id})"


def requirement_hash(r: Requirement) -> str:
    """Changes with anything that affects what counts as meeting the requirement. The text is included because
    it is all that defines a requirement without a numeric target."""
    return content_hash([r.text, r.metric, r.comparator, r.target, r.tolerance, r.priority])


def own_parts_hash(circuit: Circuit) -> str | None:
    """Changes with the user's own parts in the circuit, whose numbers can change while the circuit stays the
    same. None if there are none."""
    own = sorted({c.component_id for c in circuit.components if is_own(c.component_id)})
    return content_hash([get_part(i) for i in own]) if own else None


def is_current(run: SimRun, circuit: Circuit) -> bool:
    """Whether a run shows what this circuit does now, with the parts as they are now."""
    return run.design_hash == circuit.design_hash() and run.parameters.get(OWN_PARTS) == own_parts_hash(
        circuit
    )


def structural_problems(issues: list[CircuitIssue]) -> list[str]:
    return [i.message for i in issues if i.severity == "error" and i.code in _UNSIMULATABLE]


@tool(
    name="spice_run",
    title="Run circuit simulation",
    read_only=True,
    destructive=False,
    stage=Stage.ELECTRONICS_SIM,
    long_running=True,
)
def spice_run(ctx: ToolContext, inp: SpiceRunIn) -> SpiceRunOut:
    """Simulate the current circuit with ngspice: operating point (op), transient (tran) or frequency sweep
    (ac). `stimuli` set what the controller's pins do; other pins are inputs. Every op and tran run
    checks rails, part ratings, supply ranges and logic levels. `measurements` add checks and link them to
    requirements; a requirement whose metric is a channel, such as `max I(PS1)`, is measured by itself.
    Returns the run with its checks, verdict and assumptions. It doesn't run firmware, and doesn't simulate
    heat or electrical noise."""
    store = ctx.project
    circuit = store.load_circuit()
    if problems := structural_problems(validate_circuit(circuit).issues):
        raise ValidationFailed("fix the circuit before simulating it", {"problems": problems})
    analysis = inp.analysis
    requirements = store.load_requirements()
    netlist = build_netlist(circuit, analysis)
    run = SimRun(
        id=f"spice-{uuid.uuid4().hex[:10]}",
        kind=KINDS[analysis.kind],
        title=inp.title,
        inputs_hash=content_hash([netlist.text, analysis, inp.measurements, requirements]),
        design_hash=circuit.design_hash(),
        parameters=_describe(analysis) | ({OWN_PARTS: own} if (own := own_parts_hash(circuit)) else {}),
        status="running",
        assumptions=[*netlist.assumptions, *check_assumptions(analysis)],
    )
    store.save_run(run)
    write_text_atomic(store.run_path(run.id, run.kind, "circuit.cir"), netlist.text)
    write_text_atomic(store.artifact_path("electronics", "circuit.cir"), netlist.text)
    ctx.emit("sim.started", SimStarted(run_id=run.id, kind=run.kind, title=run.title))
    try:
        waves = simulate(
            circuit,
            analysis,
            netlist,
            on_progress=lambda f: ctx.progress(0.95 * f, "simulating the circuit"),
            is_cancelled=lambda: ctx.cancelled,
        )
        results = store.run_path(run.id, run.kind, RESULTS_FILE)
        save_waveforms(waves, results)
        run.results_ref = store.relative(results)
        run.checks = run_checks(circuit, waves, analysis, inp.measurements, requirements)
        run.assumptions += unchecked(circuit, waves, analysis)
        checked = {id for c in run.checks for id in c.requirement_ids}
        for requirement in requirements:
            if requirement.id in checked:
                run.parameters[requirement_key(requirement.id)] = requirement_hash(requirement)
        if run.kind is not SimKind.SPICE_AC:
            for batch in frame_batches(run.id, waves, analysis):
                ctx.check_cancelled()
                ctx.emit("sim.frame_batch", batch)
        run.status, run.verdict = "completed", verdict(run.checks)
        ctx.progress(1.0, "done")
    except BaseException as exc:
        run.status = "cancelled" if isinstance(exc, Cancelled) else "failed"
        run.error = exc.message if isinstance(exc, ForgeError) else f"{type(exc).__name__}: {exc}"
        raise
    finally:
        run.completed_at = utcnow()
        store.save_run(run)
        ctx.emit("sim.completed", run)
    failed = [
        f"{c.name}: got {c.actual}, wanted {c.expected} ({c.message})" for c in run.checks if not c.passed
    ]
    return SpiceRunOut(run=run, failed=failed)


class SpiceResultsIn(Model):
    run_id: Id
    channels: list[str] = Field(
        default_factory=list,
        description="Channels to look at, e.g. V(5V): their statistics and traces. "
        "Leave out for the whole run with its checks, and statistics of every channel",
    )
    start: Quantity | None = Field(
        default=None, description="Start of the part to look at: time or frequency"
    )
    stop: Quantity | None = None
    max_points: Annotated[int, Field(ge=10, le=1000)] = 100


class ChannelStats(Model):
    channel: str
    minimum: ParamValue
    maximum: ParamValue
    mean: ParamValue | None = Field(default=None, description="Over time; not given for a frequency sweep")
    final: ParamValue


class Trace(Model):
    channel: str
    unit: str = Field(description="Empty for a gain")
    axis_unit: Literal["s", "Hz"]
    axis: list[float]
    values: list[float]


class SpiceResultsOut(Model):
    run: SimRun | None = Field(description="With its checks; left out when channels are given")
    stale: bool = Field(description="The circuit has changed since, so the run is no evidence for it")
    statistics: list[ChannelStats]
    traces: list[Trace] = Field(description="Thinned out, keeping every peak")


@tool(name="spice_get_results", title="Get simulation results", read_only=True, destructive=False)
def spice_get_results(ctx: ToolContext, inp: SpiceResultsIn) -> SpiceResultsOut:
    """Look at a circuit simulation run. Without `channels`: its checks, verdict and assumptions, and the
    minimum, maximum, mean and final value of every channel. With `channels`: only those, with traces.
    Channels are V(<net>), I(<ref>) and I(<ref>.<pin>); current is positive into the pin. Sweeps give
    magnitudes for a 1 V input. These are the raw waveforms: converters and averaged PWM lack their
    switching ripple, and a buck's catch diode its current. Only the checks estimate those."""
    store = ctx.project
    run = store.load_run(inp.run_id)
    if run.kind not in _SPICE:
        raise ValidationFailed(f"{run.id} is a {run.kind} run, not a circuit simulation")
    stale = not is_current(run, store.load_circuit())
    if run.results_ref is None:
        return SpiceResultsOut(run=run, stale=stale, statistics=[], traces=[])
    axis, channels = load_waveforms(store.resolve(run.results_ref))
    if missing := [c for c in inp.channels if c not in channels]:
        raise ValidationFailed(f"the run has no channels {missing}", {"channels": list(channels)})
    sweep = run.kind is SimKind.SPICE_AC
    axis_unit = "Hz" if sweep else "s"
    keep = np.ones(len(axis), dtype=bool)
    if inp.start:
        keep &= axis >= inp.start.m_as(axis_unit)
    if inp.stop:
        keep &= axis <= inp.stop.m_as(axis_unit)
    if not keep.any():
        raise ValidationFailed("the run has no samples in that range")
    axis = axis[keep]
    statistics, traces = [], []
    for name, raw in channels.items():
        values = (np.abs(raw) if sweep else raw)[keep]
        unit = "A" if name.startswith("I") else "" if sweep else "V"

        def amount(value: Any, unit: str = unit) -> ParamValue:
            rounded = float(f"{float(value):.6g}")
            return Quantity(value=rounded, unit=unit) if unit else rounded

        if inp.channels and name not in inp.channels:
            continue
        statistics.append(
            ChannelStats(
                channel=name,
                minimum=amount(values.min()),
                maximum=amount(values.max()),
                mean=None if sweep else amount(time_mean(axis, values)),
                final=amount(values[-1]),
            )
        )
        if name in inp.channels:
            x, y = thin(axis, values, inp.max_points)
            traces.append(
                Trace(
                    channel=name,
                    unit=unit,
                    axis_unit=axis_unit,
                    axis=[float(f"{v:.7g}") for v in x],
                    values=[float(f"{v:.6g}") for v in y],
                )
            )
    return SpiceResultsOut(
        run=None if inp.channels else run, stale=stale, statistics=statistics, traces=traces
    )


# --- Export ---------------------------------------------------------------------------------------


class KicadExportOut(Model):
    files: list[RelPath] = Field(description="The schematic comes first")
    erc: ErcReport
    notes: list[str] = Field(description="What is missing, and why")


@tool(name="kicad_export", title="Export KiCad project", read_only=True, destructive=False, long_running=True)
def kicad_export(ctx: ToolContext, inp: NoArgs) -> KicadExportOut:
    """Write the circuit as a KiCad 9 project (schematic and its own symbol library) to `electronics/kicad`,
    replacing an earlier export, and run KiCad's electrical rules check on it if KiCad is installed. Nets
    appear as labels. The circuit board is in it too, if there is one for exactly this circuit."""
    circuit = ctx.project.load_circuit()
    if not circuit.components:
        raise ValidationFailed("the circuit is empty")
    folder = ctx.artifact_path("electronics", "kicad", "x").parent
    files, missing = export_project(ctx.project, circuit, folder)
    ctx.progress(0.5, "running KiCad's rules check")
    ctx.check_cancelled()
    return KicadExportOut(
        files=[ctx.project.relative(f) for f in files],
        erc=run_erc(files[0]),
        notes=[missing] if missing else [],
    )


# --- Gate G2 --------------------------------------------------------------------------------------


def circuit_evidence(store: ProjectStore, proposal: Proposal, runs: list[SimRun]) -> list[str]:
    """G2: the circuit has no design errors, and passing runs of this very circuit cover every requirement
    tagged `electrical`, as that requirement stands now."""
    circuit = store.load_circuit()
    if not circuit.components:
        return ["the circuit is empty"]
    problems = [i.message for i in validate_circuit(circuit).issues if i.severity == "error"]
    spice = [r for r in runs if r.kind in _SPICE]
    current = [r for r in spice if is_current(r, circuit)]
    if stale := [r.id for r in spice if r not in current]:
        problems.append(
            f"the circuit or one of its parts has changed since {', '.join(stale)}; simulate it again"
        )
    if current and all(r.kind is SimKind.SPICE_AC for r in current):
        problems.append("a frequency sweep checks no ratings; add an operating point or transient run")
    for requirement in store.load_requirements():
        if "electrical" not in {t.lower() for t in requirement.tags}:
            continue
        id, now = requirement.id, requirement_hash(requirement)
        found = [r for r in current if any(c.passed and id in c.requirement_ids for c in r.checks)]
        if not found:
            problems.append(f"no cited run checks requirement {id} ({requirement.text})")
        elif all(r.parameters.get(requirement_key(id)) != now for r in found):
            runs_named = ", ".join(r.id for r in found)
            problems.append(f"requirement {id} has changed since {runs_named}; simulate again")
    return problems


register_evidence_validator(Gate.G2, circuit_evidence)
