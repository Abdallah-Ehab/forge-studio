"""Measuring the 3D model against requirements: evidence for gate G4 that needs no motion."""

import uuid
from typing import Annotated

from forge_core.errors import Cancelled, ForgeError, NotFound, ValidationFailed
from forge_core.event_types import SimStarted
from forge_core.schemas import Id, Model, SimCheck, SimKind, SimRun, Stage, content_hash, utcnow
from forge_core.units import Quantity
from forge_electronics.checks import compare
from forge_mechanical.measure import SWEEP_STEPS, Measure, Measurer
from pydantic import Field

from forge_tools.electronics import requirement_hash, requirement_key
from forge_tools.mechanical import assembly_parts, mechanical_design_hash, part_shape
from forge_tools.registry import ToolContext, tool


class RequirementMeasurement(Model):
    requirement_id: Id
    measure: Measure


class CheckRequirementsIn(Model):
    title: str = "Measurements of the 3D model"
    measurements: Annotated[list[RequirementMeasurement], Field(min_length=1, max_length=60)]


class CheckRequirementsOut(Model):
    run: SimRun
    failed: list[str]


@tool(
    name="cad_check_requirements",
    title="Measure against requirements",
    read_only=True,
    destructive=False,
    stage=Stage.MECH_SIM,
    long_running=True,
)
def cad_check_requirements(ctx: ToolContext, inp: CheckRequirementsIn) -> CheckRequirementsOut:
    """Measure the assembled 3D model and compare each value with the target of its requirement: outside size,
    diameter, distance between flat faces, gap between two parts, or mass. Points are in assembly coordinates
    with every joint at home. Measure what the requirement says, and repeat it for every pair or hole that it
    covers. The result is evidence for the final design gate. These are the nominal dimensions: tolerances,
    strength, sealing, heat and wear are not checked."""
    store = ctx.project
    known = {r.id: r for r in store.load_requirements()}
    if missing := sorted({m.requirement_id for m in inp.measurements} - known.keys()):
        raise NotFound(f"no requirement {', '.join(missing)}", {"known": sorted(known)})
    used = {m.requirement_id: known[m.requirement_id] for m in inp.measurements}
    if vague := sorted(r.id for r in used.values() if not isinstance(r.target, Quantity)):
        raise ValidationFailed(f"no target in mm or g, so it can't be measured: {', '.join(vague)}")
    assembly = store.load_assembly()
    if not assembly.instances:
        raise ValidationFailed("the assembly is empty")
    design_hash = mechanical_design_hash(store)
    run = SimRun(
        id=f"geometry-{uuid.uuid4().hex[:10]}",
        kind=SimKind.GEOMETRY,
        title=inp.title,
        inputs_hash=content_hash([design_hash, inp, list(used.values())]),
        design_hash=design_hash,
        status="running",
        parameters={requirement_key(r.id): requirement_hash(r) for r in used.values()},
    )
    store.save_run(run)
    ctx.emit("sim.started", SimStarted(run_id=run.id, kind=run.kind, title=run.title))
    try:
        shapes = {p: part_shape(store, p) for p in {i.part_id for i in assembly.instances}}
        measurer = Measurer(assembly, assembly_parts(store, assembly), shapes)
        for n, m in enumerate(inp.measurements):
            ctx.check_cancelled()
            ctx.progress(n / len(inp.measurements), f"measuring for {m.requirement_id}")
            requirement = used[m.requirement_id]
            assert requirement.target is not None
            actual, what, refs = measurer.measure(m.measure)
            passed, rule = compare(actual, requirement.target, requirement.comparator, requirement.tolerance)
            run.checks.append(
                SimCheck(
                    name=f"{requirement.id}: {what}",
                    expected=requirement.target,
                    actual=actual,
                    passed=passed,
                    severity="error" if requirement.priority == "must" else "warning",
                    message=f"Must be {rule}.",
                    requirement_ids=[requirement.id],
                    refs=refs,
                )
            )
        run.assumptions = [
            "Nominal dimensions of the 3D model. Real parts differ by their making tolerances."
        ]
        if any(m.measure.kind == "gap" for m in inp.measurements) and assembly.joints:
            run.assumptions.append(
                f"Gaps were measured with one joint moved at a time, in {SWEEP_STEPS} or more steps."
            )
        if any(m.measure.kind == "mass" for m in inp.measurements):
            run.assumptions.append(
                "Masses use nominal densities and solid parts, unless a part's mass is known."
            )
        bad = [c for c in run.checks if not c.passed]
        run.status = "completed"
        run.verdict = "fail" if any(c.severity == "error" for c in bad) else "warn" if bad else "pass"
        ctx.progress(1.0, "done")
    except BaseException as exc:
        run.status = "cancelled" if isinstance(exc, Cancelled) else "failed"
        run.error = exc.message if isinstance(exc, ForgeError) else f"{type(exc).__name__}: {exc}"
        raise
    finally:
        run.completed_at = utcnow()
        store.save_run(run)
        ctx.emit("sim.completed", run)
    return CheckRequirementsOut(
        run=run, failed=[f"{c.name}: {c.actual}. {c.message}" for c in run.checks if not c.passed]
    )
