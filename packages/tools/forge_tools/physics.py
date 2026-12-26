"""Engineering calculations, catalogs, mechanical simulation, and the evidence check for gate G4."""

import base64
import uuid
from collections.abc import Iterator
from math import pi
from typing import Annotated, Literal, Self

import mujoco
import numpy as np
from forge_core.errors import Cancelled, ForgeError, NotFound, ValidationFailed
from forge_core.event_types import SimFrameBatch, SimStarted
from forge_core.files import write_text_atomic
from forge_core.schemas import (
    Actuator,
    Assembly,
    Circuit,
    Component,
    Gate,
    Id,
    Joint,
    Model,
    Params,
    Proposal,
    RelPath,
    Requirement,
    SimCheck,
    SimKind,
    SimMarker,
    SimRun,
    Stage,
    TorqueSpeedPoint,
    content_hash,
    utcnow,
)
from forge_core.store import ProjectStore
from forge_core.units import Current, Duration, Quantity, Voltage, q
from forge_core.workflow import has_gate, register_evidence_validator
from forge_electronics.checks import compare
from forge_electronics.circuit import net_of, quantity
from forge_mechanical.assembly import check_interference, sweep_positions
from forge_mechanical.measure import SWEEP_STEPS
from forge_parts import get_part
from forge_physics import engcalc
from forge_physics.catalog import (
    ACTUATORS,
    SCORES_NOTE,
    ActuatorKind,
    ActuatorType,
    Mechanism,
    actuator_parts,
    mechanisms,
)
from forge_physics.derivation import CalcResult
from forge_physics.mjcf import MechModel, build_model
from forge_physics.motors import MotorCurve, available, curve_points, motor_curve
from forge_physics.scenario import Dynamics, JointQuantity, Scenario, ScenarioResult, run_scenario
from pydantic import Field, model_validator

from forge_tools.electronics import requirement_hash, requirement_key
from forge_tools.mechanical import assembly_parts, load_interference, mechanical_design_hash, part_shape
from forge_tools.registry import ToolContext, tool

RESULTS_FILE = "results.npz"
MODEL_FILE = "model.xml"
PLAYBACK_RATE = 60.0  # frames per second
_BATCH_BYTES = 45_000  # before base64, which adds a third; an event allows 64 KiB
_RUN_BYTES = 3_000_000  # likewise, for the 5 MB that a run may add to the event log


# --- Calculations ---------------------------------------------------------------------------------


class CalcOut(Model):
    run_id: Id = Field(description="Cite it as evidence in a proposal")
    result: CalcResult
    verdict: Literal["pass", "fail"] | None = Field(description="None if there was nothing to check")


class Titled(Model):
    title: Annotated[str, Field(max_length=120)] = Field(
        default="",
        description="Shown to the user in the evidence list, so say what it is for which joint or part, "
        "e.g. 'Pan load torque'",
    )


def record_calculation(
    ctx: ToolContext, kind: str, title: str, inp: Model, result: CalcResult, draft: bool = False
) -> CalcOut:
    """Keep a calculation as evidence. One with values of the user's `draft` proves nothing."""
    verdict = None
    if result.checks:
        verdict = "pass" if all(c.passed for c in result.checks) else "fail"
    given = {name: getattr(inp, name) for name in type(inp).model_fields if name != "title"}
    run = SimRun(
        id=f"calc-{uuid.uuid4().hex[:10]}",
        kind=SimKind.ENGCALC,
        title=title.strip() or kind,
        inputs_hash=content_hash([kind, inp.model_dump(mode="json", exclude={"title"})]),
        parameters={
            **{k: v for k, v in given.items() if isinstance(v, (Quantity, bool, int, float, str))},
            **({"draft": True} if draft else {}),
        },
        status="completed",
        verdict=verdict,
        checks=result.checks,
        derivation=result.derivation,
        assumptions=result.assumptions,
        completed_at=utcnow(),
    )
    ctx.project.save_run(run)
    ctx.emit("calc.completed", run)
    return CalcOut(run_id=run.id, result=result, verdict=verdict)


class LoadTorqueIn(Titled):
    load: Annotated[engcalc.RotaryLoadIn | engcalc.LinearLoadIn, Field(discriminator="kind")]


@tool(name="calc_load_torque", title="Calculate load torque", read_only=True, destructive=False)
def calc_load_torque(ctx: ToolContext, inp: LoadTorqueIn) -> CalcOut:
    """Calculate the peak torque of a rotary load, or the peak force of a linear one, from gravity, friction
    and acceleration, with the speed the move needs. Returns every step with its formula. The result is at
    the joint: gearing and motor choice are separate calculations."""
    return record_calculation(
        ctx, f"Load torque ({inp.load.kind})", inp.title, inp.load, engcalc.load_torque(inp.load)
    )


class DrivetrainIn(Titled):
    drive: Annotated[engcalc.GearDriveIn | engcalc.LeadScrewIn | engcalc.RackIn, Field(discriminator="kind")]


@tool(name="calc_drivetrain", title="Calculate drivetrain", read_only=True, destructive=False)
def calc_drivetrain(ctx: ToolContext, inp: DrivetrainIn) -> CalcOut:
    """Calculate a gear, belt, lead screw or rack drive: torque and speed at the motor side, main dimensions,
    tooth or belt load, reflected inertia, and for screws the efficiency and whether they are self-locking.
    It doesn't check tooth strength, wear or shaft bending."""
    return record_calculation(
        ctx, f"Drivetrain ({inp.drive.kind})", inp.title, inp.drive, engcalc.drivetrain(inp.drive)
    )


class SizeMotorIn(engcalc.MotorSizingIn, Titled):
    """The motor is a library part, or any other motor by its curve."""

    torque_speed_curve: list[TorqueSpeedPoint] = Field(
        default_factory=list, description="At the motor shaft; leave out if component_id is given"
    )
    component_id: Id | None = Field(
        default=None, description="Library motor; its curve and rotor inertia are then looked up"
    )
    supply_voltage: Voltage | None = Field(
        default=None, description="With component_id; see calc_motor_curve"
    )
    current_limit: Current | None = Field(default=None, description="With component_id; see calc_motor_curve")

    @model_validator(mode="after")
    def _one_motor(self) -> Self:
        if (self.component_id is None) == (not self.torque_speed_curve):
            raise ValueError("give either component_id or torque_speed_curve")
        if self.component_id is None and (self.supply_voltage or self.current_limit):
            raise ValueError("supply_voltage and current_limit go with component_id")
        return self


@tool(name="calc_motor_sizing", title="Size motor", read_only=True, destructive=False)
def calc_motor_sizing(ctx: ToolContext, inp: SizeMotorIn) -> CalcOut:
    """Check a library motor, or a given torque-speed curve, through a gear ratio against a load's torque and
    speed with a safety factor. Returns the actual safety factor and the range of gear ratios that would work
    with this motor. It covers one operating point; it doesn't check heating."""
    if inp.component_id is None:
        return record_calculation(ctx, "Motor sizing", inp.title, inp, engcalc.motor_sizing(inp))
    curve = motor_curve(get_part(inp.component_id), inp.supply_voltage, inp.current_limit)
    found = {"torque_speed_curve": curve.points, "rotor_inertia": inp.rotor_inertia or curve.rotor_inertia}
    result = engcalc.motor_sizing(inp.model_copy(update=found))
    result.assumptions[:0] = curve.assumptions
    return record_calculation(ctx, f"Motor sizing ({inp.component_id})", inp.title, inp, result)


class PowerBudgetToolIn(engcalc.PowerBudgetIn, Titled):
    """The calculation's inputs and a title."""


@tool(name="calc_power_budget", title="Calculate power budget", read_only=True, destructive=False)
def calc_power_budget(ctx: ToolContext, inp: PowerBudgetToolIn) -> CalcOut:
    """Add up the power of all loads, including converter losses, and compare the peak current with the
    supply's rating and a margin."""
    return record_calculation(ctx, "Power budget", inp.title, inp, engcalc.power_budget(inp))


class WireGaugeIn(engcalc.WireIn, Titled):
    """The calculation's inputs and a title."""


@tool(name="calc_wire_gauge", title="Calculate wire gauge", read_only=True, destructive=False)
def calc_wire_gauge(ctx: ToolContext, inp: WireGaugeIn) -> CalcOut:
    """Find the thinnest AWG copper wire within a voltage drop and a current density, or check a given one.
    Returns its resistance, voltage drop and heat."""
    return record_calculation(ctx, "Wire gauge", inp.title, inp, engcalc.wire_gauge(inp))


class TemperatureIn(engcalc.HeatIn, Titled):
    """The calculation's inputs and a title."""


@tool(name="calc_heat", title="Calculate temperature", read_only=True, destructive=False)
def calc_heat(ctx: ToolContext, inp: TemperatureIn) -> CalcOut:
    """Calculate the steady temperature of a part from its power loss and thermal resistance, and compare it
    with a limit. It ignores warm-up time and nearby heat sources."""
    return record_calculation(ctx, "Heat dissipation", inp.title, inp, engcalc.heat(inp))


class MotorCurveIn(Model):
    component_id: Id = Field(description="Motor from parts_search or actuator_list_options")
    supply_voltage: Voltage | None = Field(
        default=None,
        description="Needed for steppers: the driver's supply. DC motors: default rated voltage. Servos and "
        "brushless motors: no effect, their curve is for the voltage of the published data",
    )
    current_limit: Current | None = Field(
        default=None, description="Steppers: peak phase current set on the driver; default is the rated one"
    )


@tool(
    name="calc_motor_curve",
    title="Get motor torque-speed curve",
    read_only=True,
    destructive=False,
    requires_project=False,
)
def calc_motor_curve(ctx: ToolContext, inp: MotorCurveIn) -> MotorCurve:
    """Derive the torque-speed curve and rotor inertia of a library motor from its datasheet values, in the
    form that calc_motor_sizing and assembly_set_actuator take. The curve is at the part's output shaft, with
    any built-in gearbox included. Stepper curves are estimates, not measured pull-out curves."""
    return motor_curve(get_part(inp.component_id), inp.supply_voltage, inp.current_limit)


# --- Catalogs -------------------------------------------------------------------------------------


class MechanismListIn(Model):
    conversion: Literal["rotary_to_linear", "rotary_to_rotary"] | None = None


class MechanismListOut(Model):
    mechanisms: list[Mechanism]
    note: str = SCORES_NOTE


@tool(
    name="mechanism_list_options",
    title="List mechanisms",
    read_only=True,
    destructive=False,
    requires_project=False,
)
def mechanism_list_options(ctx: ToolContext, inp: MechanismListIn) -> MechanismListOut:
    """List ways to turn rotation into linear motion, or to trade speed for torque, each with a trade-off
    profile, pros and cons, and the calculator and CAD generators that go with it. Profile scores are
    judgements for comparison; the profile can be used as a proposal option's scores."""
    return MechanismListOut(mechanisms=mechanisms(inp.conversion))


class ActuatorPart(Model):
    id: Id
    name: str
    verification: Literal["verified", "unverified"]
    params: Params


class ActuatorOption(Model):
    type: ActuatorType
    parts: list[ActuatorPart] = Field(description="Library parts of this type, verified ones first")


class ActuatorListIn(Model):
    kind: ActuatorKind | None = None


class ActuatorListOut(Model):
    actuators: list[ActuatorOption]
    note: str = SCORES_NOTE


@tool(
    name="actuator_list_options",
    title="List actuators",
    read_only=True,
    destructive=False,
    requires_project=False,
)
def actuator_list_options(ctx: ToolContext, inp: ActuatorListIn) -> ActuatorListOut:
    """List actuator types with a trade-off profile, what each needs to run, and the real parts of that type
    in the library. Profile scores are judgements for comparison, not measurements."""
    options = []
    for item in ACTUATORS:
        if inp.kind in (None, item.id):
            parts = [
                ActuatorPart(id=p.id, name=p.name, verification=p.verification, params=p.params)
                for p in actuator_parts(item.id)
            ]
            options.append(ActuatorOption(type=item, parts=parts))
    return ActuatorListOut(actuators=options)


# --- Mechanical simulation ------------------------------------------------------------------------


def _model(store: ProjectStore) -> tuple[Assembly, MechModel]:
    assembly = store.load_assembly()
    if not assembly.instances:
        raise ValidationFailed("the assembly is empty")
    components: dict[str, Component] = {
        a.component_id: get_part(a.component_id) for a in assembly.actuators if a.component_id
    }
    return assembly, build_model(assembly, assembly_parts(store, assembly), components)


class NoArgs(Model):
    """No arguments."""


class JointInfo(Model):
    joint_id: Id
    actuator_id: Id | None
    inertia: Quantity = Field(description="Seen by this joint at home, rotor and coupled joints included")
    holding_torque: Quantity = Field(description="To hold the home pose against gravity and loads")


class BuildModelOut(Model):
    path: RelPath
    design_hash: str
    joints: list[JointInfo] = Field(description="Joints that move by themselves; coupled ones follow")
    assumptions: list[str]


@tool(
    name="mjsim_build_model",
    title="Build physics model",
    read_only=True,
    destructive=False,
    stage=Stage.MECH_SIM,
)
def mjsim_build_model(ctx: ToolContext, inp: NoArgs) -> BuildModelOut:
    """Translate the assembly into a MuJoCo model file and report the inertia and holding torque of every
    independent joint at home. It checks that the assembly can be simulated, but runs nothing.
    mjsim_run_scenario builds its own model, so this call is optional."""
    store = ctx.project
    assembly, mech = _model(store)
    dynamics = Dynamics(assembly, mech)
    zero = np.zeros(len(mech.independent))
    mass, load = dynamics.at(zero, zero)
    path = store.artifact_path("mechanical", "sim", MODEL_FILE)
    write_text_atomic(path, mech.xml)
    kinds = {j.id: j.kind for j in mech.joints}
    actuators = {d.joint: d.id for d in mech.drives}
    joints = []
    for n, name in enumerate(mech.independent):
        turning = kinds[name] == "revolute"
        joints.append(
            JointInfo(
                joint_id=name,
                actuator_id=actuators.get(name),
                inertia=q(float(mass[n, n]), "kg*m^2" if turning else "kg"),
                holding_torque=q(float(load[n]), "N*m" if turning else "N"),
            )
        )
    return BuildModelOut(
        path=store.relative(path),
        design_hash=mechanical_design_hash(store),
        joints=joints,
        assumptions=mech.assumptions,
    )


class MotionMeasurement(Model):
    """One measured value, compared with a requirement's own target, comparator and tolerance."""

    requirement_id: Id
    quantity: JointQuantity | Literal["payload"] = Field(
        description="speed: for a minimum, kept for 0.1 s while following the command. travel, "
        "highest_position, lowest_position: positions that were held. settling_time: after a move ends. "
        "torque_safety_factor: available over required torque. payload: mass of an instance that is moved"
    )
    joint_id: Id | None = Field(default=None, description="Actuated joint; for everything but payload")
    instance_id: Id | None = Field(default=None, description="The part instance carried; for payload only")

    @model_validator(mode="after")
    def _subject(self) -> Self:
        payload = self.quantity == "payload"
        if (self.instance_id is not None) != payload or (self.joint_id is None) != payload:
            raise ValueError("payload needs instance_id; every other quantity needs joint_id")
        return self


class RunScenarioIn(Model):
    title: Annotated[str, Field(max_length=120)] = Field(default="", description="What this run shows")
    scenario: Scenario
    collision_poses: Annotated[int, Field(ge=2, le=40)] = Field(
        default=9, description="Poses along the motion at which parts are checked for overlap"
    )
    ignore_pairs: list[Annotated[list[Id], Field(min_length=2, max_length=2)]] = Field(
        default_factory=list, description="Instance pairs that overlap on purpose, e.g. a press fit"
    )
    measurements: list[MotionMeasurement] = Field(
        default_factory=list, description="Requirements that this run measures"
    )


def _derating(assembly: Assembly) -> list[str]:
    """Steppers have less torque than their data sheet's headline, because the driver limits the current."""
    notes = []
    for a in assembly.actuators:
        rated = get_part(a.component_id).params.get("holding_torque") if a.component_id else None
        if a.kind == "stepper" and isinstance(rated, Quantity) and a.torque_speed_curve:
            top = max(p.torque.m_as("N*m") for p in a.torque_speed_curve)
            notes.append(
                f"{a.id}: simulated with at most {top:.3g} N*m, not the {rated.m_as('N*m'):.3g} N*m holding "
                "torque of the data sheet, which needs rated current in both phases. This run doesn't check "
                "the curve against the driver in the circuit; gate G4 does."
            )
    return notes


class RunScenarioOut(Model):
    run: SimRun
    failed: list[str] = Field(description="Failed checks and warnings in words")


def _requirements(store: ProjectStore, inp: RunScenarioIn) -> dict[str, Requirement]:
    """The requirements to measure. Refuses, before anything is simulated, those without a number to meet."""
    known = {r.id: r for r in store.load_requirements()}
    wanted = {m.requirement_id for m in inp.measurements}
    if unknown := sorted(wanted - set(known)):
        raise ValidationFailed(f"unknown requirements: {', '.join(unknown)}", {"known": sorted(known)})
    for name in sorted(wanted):
        target = known[name].target
        if target is None or isinstance(target, (bool, str)):
            raise ValidationFailed(
                f"requirement {name!r} has no numeric target, so a motion run can't prove it"
            )
    return {name: known[name] for name in sorted(wanted)}


def _payload(store: ProjectStore, assembly: Assembly, result: ScenarioResult, instance_id: str) -> Quantity:
    """Mass of an instance and the payload loads on it, if the scenario moves it."""
    parts = {i.id: i.part_id for i in assembly.instances}
    if instance_id not in parts:
        raise NotFound(f"no instance {instance_id!r}", {"known": sorted(parts)})
    carriers = {j.child: j for j in assembly.joints if j.child is not None}
    joint, moved = carriers.get(instance_id), False
    while joint is not None:
        path = result.channels.get(f"q({joint.id})")
        moved = moved or (path is not None and float(np.ptp(path)) > 1e-3)
        joint = carriers.get(joint.parent or "")
    if not moved:
        raise ValidationFailed(f"the scenario doesn't move {instance_id!r}, so it isn't a payload")
    mass = store.load_part(parts[instance_id]).mass
    total = mass.m_as("g") if mass else 0.0
    for load in assembly.loads:
        if load.kind == "payload" and load.instance_id == instance_id:
            total += load.magnitude.m_as("g")
    return q(float(f"{total:.6g}"), "g")


def _measure(
    store: ProjectStore,
    assembly: Assembly,
    result: ScenarioResult,
    measurements: list[MotionMeasurement],
    requirements: dict[str, Requirement],
) -> list[SimCheck]:
    """One check per measurement, by the same rules as in circuit simulations."""
    checks = []
    for m in measurements:
        requirement = requirements[m.requirement_id]
        target = requirement.target
        assert target is not None
        if m.quantity == "payload":
            subject = m.instance_id or ""
            actual, how = _payload(store, assembly, result, subject), "mass of the instance that was moved"
        else:
            subject = m.joint_id or ""
            actual, how = result.measure(m.quantity, subject, requirement.comparator)
        if actual is None:
            passed, rule = False, f"{target}, but it could not be measured"
        else:
            passed, rule = compare(actual, target, requirement.comparator, requirement.tolerance)
        checks.append(
            SimCheck(
                name=f"{requirement.id}: {m.quantity} of {subject}",
                expected=target,
                actual=actual,
                passed=passed,
                severity="error" if requirement.priority == "must" else "warning",
                message=f"{how[0].upper()}{how[1:]}; must be {rule}.",
                requirement_ids=[requirement.id],
                joint_id=m.joint_id,
                refs=[m.instance_id] if m.instance_id else [],
            )
        )
    return checks


def _collisions(
    ctx: ToolContext, assembly: Assembly, mech: MechModel, result: ScenarioResult, inp: RunScenarioIn
) -> None:
    """Check the CAD shapes for overlap along the simulated path, and add the outcome to `result`."""
    units = {j.id: "rad" if j.kind == "revolute" else "m" for j in mech.joints}
    samples = np.linspace(0, len(result.time) - 1, inp.collision_poses).round().astype(int)
    poses = [{n: q(x, units[n]) for n, x in result.positions(int(k)).items()} for k in samples]

    def on_pose(done: int, total: int) -> None:
        ctx.check_cancelled()
        ctx.progress(0.8 + 0.15 * done / total, f"checking collisions, pose {done} of {total}")

    shapes = {p: part_shape(ctx.project, p) for p in {i.part_id for i in assembly.instances}}
    ignore = [(a, b) for a, b in inp.ignore_pairs]
    report = check_interference(assembly, shapes, poses=poses, ignore=ignore, on_pose=on_pose)
    for hit in report.interferences:
        when = float(result.time[samples[poses.index(hit.joint_positions)]])
        text = (
            f"{hit.a} and {hit.b} overlap by {hit.volume.value:.1f} mm^3 (the largest of the poses checked)."
        )
        result.markers.append(SimMarker(t=q(when, "s"), kind="collision", message=text, ref=hit.a))
    result.checks.append(
        SimCheck(
            name="no collisions along the path",
            expected=0,
            actual=len(report.interferences),
            passed=report.ok,
            message=f"Pairs of parts that overlap, at {len(poses)} poses of the motion.",
            refs=sorted({i for hit in report.interferences for i in (hit.a, hit.b)}),
        )
    )
    result.assumptions.append(f"Collisions were checked at {len(poses)} poses, not continuously.")
    if ignore:
        pairs = ", ".join(f"{a} and {b}" for a, b in report.ignored_pairs)
        result.assumptions.append(f"Overlap was ignored between: {pairs}.")


def _frames(run_id: str, result: ScenarioResult) -> Iterator[SimFrameBatch]:
    """Playback frames within the size limits of an event."""
    names = list(result.channels)
    row = 4 * len(names)
    end = float(result.time[-1])
    rate = min(PLAYBACK_RATE, _RUN_BYTES / row / end)
    count = int(end * rate) + 1
    times = np.arange(count) / rate
    frames = np.stack([np.interp(times, result.time, result.channels[n]) for n in names], axis=1)
    size = _BATCH_BYTES // row
    for first in range(0, count, size):
        chunk = frames[first : first + size].astype("<f4")
        yield SimFrameBatch(
            run_id=run_id,
            kind=SimKind.MUJOCO,
            t0=first / rate,
            dt=1 / rate,
            channels=names,
            frames=base64.b64encode(chunk.tobytes()).decode(),
        )


@tool(
    name="mjsim_run_scenario",
    title="Run motion simulation",
    read_only=True,
    destructive=False,
    stage=Stage.MECH_SIM,
    long_running=True,
)
def mjsim_run_scenario(ctx: ToolContext, inp: RunScenarioIn) -> RunScenarioOut:
    """Simulate the current assembly with MuJoCo while its actuators follow the given moves, limited by their
    torque-speed curves. For every actuated joint it checks that targets are reached and held, tracking
    error, stall, required against available torque, and servo travel; it also checks the CAD shapes for
    collisions along the path, joints moving together. A requirement counts as proven only through
    `measurements`, which compare a measured value with its target; a claim that this run can't measure is
    refused. Keep the torque safety factor at 1.5 or more, and at about 2 for steppers, whose curves are
    estimates. The air slows moving parts; give `wind` for something that stands outside. Joints without
    friction get an estimate. The run also estimates how warm each motor gets. Returns the run with checks,
    markers, verdict and assumptions. Parts are rigid; backlash and contact forces are not simulated."""
    store = ctx.project
    requirements = _requirements(store, inp)
    assembly, mech = _model(store)
    design_hash = mechanical_design_hash(store)
    run = SimRun(
        id=f"mjsim-{uuid.uuid4().hex[:10]}",
        kind=SimKind.MUJOCO,
        title=inp.title or inp.scenario.name,
        inputs_hash=content_hash(
            [mech.xml, design_hash, inp, list(requirements.values()), mujoco.__version__]
        ),
        design_hash=design_hash,
        status="running",
    )
    store.save_run(run)
    write_text_atomic(store.run_path(run.id, run.kind, MODEL_FILE), mech.xml)
    ctx.emit("sim.started", SimStarted(run_id=run.id, kind=run.kind, title=run.title))

    def on_progress(fraction: float) -> None:
        ctx.check_cancelled()
        ctx.progress(0.8 * fraction, "simulating the motion")

    try:
        result = run_scenario(assembly, mech, inp.scenario, on_progress, assembly_parts(store, assembly))
        # First, because a claim that can't be measured is refused.
        measured = _measure(store, assembly, result, inp.measurements, requirements)
        _collisions(ctx, assembly, mech, result, inp)
        result.checks[:0] = measured
        path = store.run_path(run.id, run.kind, RESULTS_FILE)
        columns = np.stack(list(result.channels.values()))
        np.savez_compressed(path, time=result.time, names=list(result.channels), values=columns)
        run.results_ref = store.relative(path)
        run.parameters = result.parameters | {
            requirement_key(r.id): requirement_hash(r) for r in requirements.values()
        }
        run.checks, run.markers = result.checks, sorted(result.markers, key=lambda m: m.t.m_as("s"))
        run.assumptions = [*_derating(assembly), *result.assumptions]
        for batch in _frames(run.id, result):
            ctx.check_cancelled()
            ctx.emit("sim.frame_batch", batch)
        run.status, run.verdict = "completed", result.verdict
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
        f"{c.name}: measured {c.actual}, limit or target {c.expected}. {c.message}"
        for c in run.checks
        if not c.passed
    ]
    return RunScenarioOut(run=run, failed=failed)


class SimResultsIn(Model):
    run_id: Id
    channels: list[str] = Field(
        default_factory=list,
        description="Channels to return as traces, e.g. tau(<actuator>); none: statistics",
    )
    start: Duration | None = None
    stop: Duration | None = None
    max_points: Annotated[int, Field(ge=10, le=1000)] = 100


class MotionStats(Model):
    channel: str
    minimum: Quantity
    maximum: Quantity
    final: Quantity


class MotionTrace(Model):
    channel: str
    unit: str
    time_s: list[float] = Field(description="Seconds")
    values: list[float]


class SimResultsOut(Model):
    run: SimRun
    stale: bool = Field(description="The design has changed since, so the run is no evidence for it")
    statistics: list[MotionStats]
    traces: list[MotionTrace] = Field(description="Evenly thinned out; statistics use every sample")


@tool(name="mjsim_get_results", title="Get motion results", read_only=True, destructive=False)
def mjsim_get_results(ctx: ToolContext, inp: SimResultsIn) -> SimResultsOut:
    """Return a motion simulation run with its checks, the range and final value of every channel, and traces
    of the channels asked for. Channels are q and qd per joint (position and speed), and tau, tau_req and
    tau_avail per actuator: actual, required and available torque, all at the joint after gearing."""
    store = ctx.project
    run = store.load_run(inp.run_id)
    if run.kind is not SimKind.MUJOCO:
        raise ValidationFailed(f"{run.id} is a {run.kind} run, not a motion simulation")
    out = SimResultsOut(
        run=run, stale=run.design_hash != mechanical_design_hash(store), statistics=[], traces=[]
    )
    if run.results_ref is None:
        return out
    with np.load(store.resolve(run.results_ref)) as saved:
        time, names, values = saved["time"], [str(n) for n in saved["names"]], saved["values"]
    if missing := sorted(set(inp.channels) - set(names)):
        raise ValidationFailed(f"no such channels: {', '.join(missing)}", {"known": names})
    units = _channel_units(run, store, names)
    first = inp.start.m_as("s") if inp.start else 0.0
    last = inp.stop.m_as("s") if inp.stop else float(time[-1])
    inside = np.flatnonzero((time >= first - 1e-9) & (time <= last + 1e-9))
    if not len(inside):
        raise ValidationFailed(f"the run lasts {time[-1]:g} s; nothing lies between start and stop")
    pick = np.unique(np.linspace(inside[0], inside[-1], min(inp.max_points, len(inside))).round().astype(int))
    for name, row in zip(names, values, strict=True):
        unit = units[name]
        part = row[inside]
        out.statistics.append(
            MotionStats(
                channel=name,
                minimum=q(float(part.min()), unit),
                maximum=q(float(part.max()), unit),
                final=q(float(part[-1]), unit),
            )
        )
        if name in inp.channels:
            shown = [float(f"{v:.6g}") for v in row[pick]]
            out.traces.append(
                MotionTrace(channel=name, unit=unit, time_s=time[pick].round(4).tolist(), values=shown)
            )
    return out


def _channel_units(run: SimRun, store: ProjectStore, names: list[str]) -> dict[str, str]:
    """Units from the model that was simulated, because the assembly may have changed since."""
    text = store.run_path(run.id, run.kind, MODEL_FILE).read_text()
    model = mujoco.MjModel.from_xml_string(text)  # pyright: ignore[reportAttributeAccessIssue]
    slide = int(mujoco.mjtJoint.mjJNT_SLIDE)  # pyright: ignore[reportAttributeAccessIssue]
    linear = {model.joint(n).name for n in range(model.njnt) if model.jnt_type[n] == slide}
    linear_drives = {
        model.actuator(n).name for n in range(model.nu) if model.jnt_type[model.actuator_trnid[n, 0]] == slide
    }
    out = {}
    for name in names:
        kind, item = name[:-1].split("(", 1)
        if kind in ("q", "qd"):
            out[name] = ("m" if item in linear else "rad") + ("/s" if kind == "qd" else "")
        else:
            out[name] = "N" if item in linear_drives else "N*m"
    return out


# --- Gate G4 --------------------------------------------------------------------------------------


def _range_problem(joint: Joint, runs: list[SimRun]) -> str | None:
    """The motion that was simulated must cover the joint's whole range."""
    ends = [
        (low, high)
        for run in runs
        if isinstance(low := run.parameters.get(f"min({joint.id})"), Quantity)
        and isinstance(high := run.parameters.get(f"max({joint.id})"), Quantity)
    ]
    unit, slack = ("deg", 2.0) if joint.kind == "revolute" else ("mm", 1.0)
    if not ends:
        return f"no run simulates joint {joint.id!r}"
    low, high = min(a.m_as(unit) for a, _ in ends), max(b.m_as(unit) for _, b in ends)
    if joint.limits is None:
        return None if high - low > slack else f"joint {joint.id!r} doesn't move in any cited run"
    lower, upper = joint.limits.lower.m_as(unit), joint.limits.upper.m_as(unit)
    if low > lower + slack or high < upper - slack:
        return (
            f"the cited runs move joint {joint.id!r} from {low:.1f} to {high:.1f} {unit}, but its limits are "
            f"{lower:.1f} to {upper:.1f} {unit}; simulate the whole range"
        )
    return None


def _requirement_problems(store: ProjectStore, runs: list[SimRun], tag: str) -> list[str]:
    """Requirements with this tag need a measurement, and any that a run claims must not have changed
    since."""
    problems = []
    again = "measure" if tag == "geometry" else "simulate"
    current = {r.id: r for r in store.load_requirements()}
    claimed = {i for run in runs for c in run.checks for i in c.requirement_ids}
    tagged = {r.id for r in current.values() if tag in {t.lower() for t in r.tags}}
    for name in sorted(claimed | tagged):
        found = [r for r in runs if any(c.passed and name in c.requirement_ids for c in r.checks)]
        requirement = current.get(name)
        if requirement is None:
            problems.append(f"requirement {name} no longer exists; {again} again without it")
        elif not found:
            problems.append(f"no cited run measures requirement {name} ({requirement.text})")
        elif all(r.parameters.get(requirement_key(name)) != requirement_hash(requirement) for r in found):
            names = ", ".join(r.id for r in found)
            problems.append(f"requirement {name} has changed since {names}; {again} again")
    return problems


def stepper_problem(actuator: Actuator, circuit: Circuit) -> str | None:
    """Why a stepper's curve doesn't fit its driver in the circuit. None if it does, or if the motor
    is no stepper."""
    motor = get_part(actuator.component_id or "")
    is_stepper = str(motor.params.get("motor_type", "")).startswith("stepper")
    if not (is_stepper or actuator.kind == "stepper"):
        return None
    ref, start = actuator.circuit_ref, f"stepper {actuator.id!r} ({actuator.circuit_ref})"
    instances = {c.ref: c for c in circuit.components}
    drivers = {}
    for net in circuit.nets:
        if not any(p.ref == ref for p in net.pins):
            continue
        for pin in net.pins:
            instance = instances.get(pin.ref)
            part = get_part(instance.component_id) if instance else None
            if instance and part and part.category == "driver":
                if any(p.id == pin.pin and p.kind == "output" for p in instance.pins):
                    drivers[pin.ref] = (instance, part)
    if not drivers:
        return f"{start} has no driver on its coils in the circuit, so its torque can't be checked"
    limits, supplies = [], []
    for name, (instance, part) in sorted(drivers.items()):
        limit = quantity(instance, part, "current_limit", "A")
        if limit is None:
            return f"driver {name} of {start} has no current_limit, so the motor's torque can't be checked"
        limits.append(limit)
        supply = net_of(circuit, name, str(part.params.get("motor_supply_pin")))
        supplies += [r.voltage.m_as("V") for r in circuit.rails if supply and r.net == supply.name]
    amps = min(limits)
    try:
        # Without a declared supply voltage only the current can limit the torque, so any speed gets as much
        # as standstill does.
        real = motor_curve(motor, q(min(supplies) if supplies else 12, "V"), q(amps, "A"))
        allowed, claimed = curve_points(real.points), curve_points(actuator.torque_speed_curve)
    except ForgeError as exc:
        return f"the torque curve of {start} can't be checked: {exc.message}"
    for speed in sorted({w for w, _ in allowed + claimed}):
        wanted = available(claimed, speed)
        most = available(allowed, speed) if supplies else allowed[0][1]
        # The two curves have their points at different speeds, so interpolation differs a little.
        if wanted > 1.02 * most + 0.01 * allowed[0][1]:
            setting = f"{', '.join(sorted(drivers))} set to {amps:g} A"
            setting += f" from {min(supplies):g} V" if supplies else ""
            return (
                f"the curve of {start} promises {wanted:.3g} N*m at {speed * 30 / pi:.0f} rpm, but with "
                f"{setting} the motor gives {most:.3g} N*m; get the curve from calc_motor_curve with these "
                "values, and simulate again"
            )
    return None


def _geometry_problems(store: ProjectStore, runs: list[SimRun], current: str) -> list[str]:
    """Requirements tagged `geometry` must be measured on the current 3D model."""
    measured = [r for r in runs if r.kind is SimKind.GEOMETRY]
    old = [
        f"{r.id} measured an older design; run cad_check_requirements again"
        for r in measured
        if r.design_hash != current
    ]
    return old + _requirement_problems(store, [r for r in measured if r.design_hash == current], "geometry")


def _interference_problems(store: ProjectStore, current: str) -> list[str]:
    report = load_interference(store)
    if report is None or report.design_hash != current:
        return ["run assembly_check_interference on the current design"]
    if not report.report.ok:
        pairs = ", ".join(f"{i.a} and {i.b}" for i in report.report.interferences)
        return [f"parts overlap: {pairs}"]
    return []


def _hand_moved_problems(store: ProjectStore, proposal: Proposal, assembly: Assembly) -> list[str]:
    """Without a motion simulation, the interference check is all that proves the joints. So it has to move
    them, and the user has to be told about every overlap that it was asked to ignore."""
    problems = [
        f"joint {j.id!r} slides but has no limits, so its movement can't be checked; set them"
        for j in assembly.joints
        if j.kind == "prismatic" and j.limits is None
    ]
    if (saved := load_interference(store)) is None:
        return problems
    if saved.report.poses_checked < len(sweep_positions(assembly, SWEEP_STEPS)):
        problems.append(f"repeat assembly_check_interference with at least {SWEEP_STEPS} sweep_steps")
    for a, b in saved.report.ignored_pairs:
        if not any(a in text and b in text for text in proposal.assumptions):
            problems.append(f"the overlap of {a} and {b} was ignored; name both in an assumption and say why")
    return problems


def check_g4_evidence(store: ProjectStore, proposal: Proposal, runs: list[SimRun]) -> list[str]:
    """Every actuated joint needs a passing motion simulation of the current design, through its whole range.
    Requirements tagged `motion` must be measured as they stand now, no parts may overlap, and every motor
    must be the one in the circuit, with a torque curve that its driver can deliver."""
    assembly = store.load_assembly()
    current = mechanical_design_hash(store)
    if not has_gate(store, Gate.G3):
        if not assembly.instances:
            return ["the assembly is empty"]
        problems = [
            f"this project has no motors, so nothing checks actuator {a.id!r}; remove it"
            for a in assembly.actuators
        ]
        problems += _geometry_problems(store, runs, current) + _interference_problems(store, current)
        return problems + _hand_moved_problems(store, proposal, assembly)
    if not assembly.actuators:
        return ["the assembly has no actuators, so no motion can be verified"]
    problems = _geometry_problems(store, runs, current)
    motion = [r for r in runs if r.kind in (SimKind.MUJOCO, SimKind.COSIM)]
    for run in motion:
        if run.design_hash != current:
            problems.append(f"{run.id} simulated an older design; run the scenario again")
    fresh = [r for r in motion if r.design_hash == current]
    joints = {j.id: j for j in assembly.joints}
    for joint_id in dict.fromkeys(a.joint_id for a in assembly.actuators):
        covering = [r for r in fresh if any(c.joint_id == joint_id for c in r.checks)]
        if problem := _range_problem(joints[joint_id], covering):
            problems.append(problem)
    problems += _requirement_problems(store, fresh, "motion")
    problems += _interference_problems(store, current)
    design = store.load_circuit()
    circuit = {c.ref: c.component_id for c in design.components}
    for a in assembly.actuators:
        if a.circuit_ref is None or a.component_id is None:
            missing = "circuit_ref" if a.circuit_ref is None else "component_id"
            problems.append(
                f"actuator {a.id!r} has no {missing}, so it can't be compared with the circuit; set it with "
                "assembly_set_actuator"
            )
        elif circuit.get(a.circuit_ref) != a.component_id:
            problems.append(
                f"actuator {a.id!r} is {a.component_id}, but {a.circuit_ref} in the circuit is "
                f"{circuit.get(a.circuit_ref) or 'missing'}"
            )
        elif problem := stepper_problem(a, design):
            problems.append(problem)
    return problems


register_evidence_validator(Gate.G4, check_g4_evidence)
