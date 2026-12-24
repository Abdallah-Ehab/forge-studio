"""Stages, approval gates and evidence.

`decide` and `reopen` are for the human REST channel only. Never call them from a tool.
"""

import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Literal

from forge_core.errors import Conflict, GateLocked, ValidationFailed
from forge_core.event_types import GateAwaiting, RequirementsChanged, StageChanged
from forge_core.files import file_lock
from forge_core.schemas import (
    Actor,
    Decision,
    Gate,
    Project,
    ProjectKind,
    Proposal,
    ProposalOption,
    Requirement,
    SimKind,
    SimRun,
    Stage,
)
from forge_core.signing import sign, verify
from forge_core.store import ProjectStore
from forge_core.units import Quantity

# Each segment is a run of stages, closed by a gate.
SEGMENTS: tuple[tuple[tuple[Stage, ...], Gate | None], ...] = (
    ((Stage.INTAKE, Stage.REQUIREMENTS, Stage.CONCEPT), Gate.G1),
    ((Stage.ELECTRONICS_DESIGN, Stage.ELECTRONICS_SIM), Gate.G2),
    ((Stage.ACTUATION_SELECTION,), Gate.G3),
    ((Stage.MECH_DESIGN, Stage.MECH_SIM), Gate.G4),
    ((Stage.OUTPUTS,), None),
)
_LEFT_OUT: dict[ProjectKind, frozenset[Gate]] = {
    "full": frozenset(),
    "circuit": frozenset({Gate.G3, Gate.G4}),
    "mechanical": frozenset({Gate.G2, Gate.G3}),
    "case": frozenset({Gate.G3}),
}

EvidenceValidator = Callable[[ProjectStore, Proposal, list[SimRun]], list[str]]
"""`fn(store, proposal, runs)` returns the problems found, in words the agent can act on.

`runs` holds the only runs that may count as evidence; never look for others in the store. It can be empty.
"""

# Simulations that G2 and G4 can't do without.
_REQUIRED_KINDS: dict[Gate, set[SimKind]] = {
    Gate.G2: {SimKind.SPICE_OP, SimKind.SPICE_TRAN, SimKind.SPICE_AC, SimKind.COSIM},
    Gate.G4: {SimKind.MUJOCO, SimKind.COSIM},
}

# A project without motors has no motion to simulate, so its 3D parts are measured.
_REQUIRED_WITHOUT_MOTORS: set[SimKind] = {SimKind.GEOMETRY}
# What each tag of a requirement needs, by the gate that checks it.
_CHECKED_AT = {"electrical": Gate.G2, "motion": Gate.G4, "geometry": Gate.G4}

_validators: dict[Gate, dict[str, EvidenceValidator]] = {gate: {} for gate in Gate}


def register_evidence_validator(gate: Gate, fn: EvidenceValidator) -> None:
    """Add a check that runs when approval of `gate` is requested, and again when it is granted.

    Compare each run's `design_hash` with the current design, so that results from an older design don't
    count.
    """
    _validators[gate][f"{fn.__module__}.{fn.__qualname__}"] = fn


def usable_runs(store: ProjectStore, proposal: Proposal) -> list[SimRun]:
    """The cited runs that can count at all: completed, passing, and with at least one check."""
    runs = [store.load_run(run_id) for run_id in proposal.evidence_run_ids]
    return [r for r in runs if r.status == "completed" and r.verdict == "pass" and r.checks]


def _needs_a_choice(store: ProjectStore, proposal: Proposal, runs: list[SimRun]) -> list[str]:
    problems = []
    if len(proposal.options) < 2:
        problems.append("the proposal needs at least 2 options")
    if proposal.recommended_option_id is None:
        problems.append("the proposal needs a recommended option")
    return problems


def _kind_fits(store: ProjectStore, proposal: Proposal, runs: list[SimRun]) -> list[str]:
    """A requirement that only a left out stage can prove would never be checked."""
    kind = proposal.kind or "full"
    left_out = _LEFT_OUT[kind]
    tagged: dict[str, list[Requirement]] = {tag: [] for tag in _CHECKED_AT}
    for r in store.load_requirements():
        for tag in {t.lower() for t in r.tags} & tagged.keys():
            tagged[tag].append(r)
    problems = []
    for tag, gate in _CHECKED_AT.items():
        # Motion needs motors, which are chosen at G3.
        if tagged[tag] and (gate in left_out or (tag == "motion" and Gate.G3 in left_out)):
            names = ", ".join(r.id for r in tagged[tag])
            problems.append(
                f"in a {kind} project nothing checks requirements tagged {tag!r}: {names}; propose another "
                "kind, or agree with the user to change those requirements"
            )
    for r in tagged["geometry"]:
        if not (isinstance(r.target, Quantity) and any(r.target.is_compatible(u) for u in ("mm", "g"))):
            problems.append(f"requirement {r.id} is tagged 'geometry', so it needs a target in mm or g")
    if kind == "mechanical" and not tagged["geometry"]:
        problems.append(
            f"a {kind} project is proven by measuring the 3D model, so tag at least one requirement "
            "'geometry'"
        )
    return problems


register_evidence_validator(Gate.G1, _kind_fits)
register_evidence_validator(Gate.G1, _needs_a_choice)
register_evidence_validator(Gate.G3, _needs_a_choice)


def segment_index(stage: Stage) -> int:
    for index, (stages, _) in enumerate(SEGMENTS):
        if stage in stages:
            return index
    raise ValueError(f"{stage} belongs to no segment")


def _gate_index(gate: Gate) -> int:
    return next(i for i, (_, g) in enumerate(SEGMENTS) if g is gate)


def current_gate(project: Project) -> Gate | None:
    """The gate that closes the current segment (the pending one while awaiting approval)."""
    if project.stage is Stage.AWAITING_APPROVAL:
        return project.pending_gate
    return SEGMENTS[segment_index(project.stage)][1]


def _check_evidence(store: ProjectStore, proposal: Proposal) -> None:
    validators = _validators[proposal.gate]
    if not validators:
        raise ValidationFailed(f"no evidence validator is registered for {proposal.gate}")
    runs = usable_runs(store, proposal)
    kinds = _REQUIRED_KINDS.get(proposal.gate)
    if proposal.gate is Gate.G4 and not has_gate(store, Gate.G3):
        kinds = _REQUIRED_WITHOUT_MOTORS
    problems = []
    if kinds and not any(run.kind in kinds for run in runs):
        problems.append(
            f"cite a completed, passing run with checks; accepted kinds: {', '.join(sorted(kinds))}"
        )
    # Also without a usable run, so that the agent learns everything that is missing.
    problems += [problem for fn in validators.values() for problem in fn(store, proposal, runs)]
    if problems:
        raise ValidationFailed(f"not enough evidence for {proposal.gate}", {"problems": problems})


def _signed_approvals(store: ProjectStore) -> dict[Gate, Decision]:
    """The approvals that stand according to the signed log. A reopen cancels its gate and later ones."""
    approved: dict[Gate, Decision] = {}
    for decision in store.list_decisions():
        if decision.decision == "reopen":
            approved = {g: d for g, d in approved.items() if _gate_index(g) < _gate_index(decision.gate)}
        elif decision.decision == "approve" and verify(store.id, decision):
            approved[decision.gate] = decision
    return approved


def _left_out(approved: dict[Gate, Decision]) -> frozenset[Gate]:
    """The gates this project doesn't have. From the signed log, as an agent could edit the project file."""
    concept = approved.get(Gate.G1)
    return _LEFT_OUT[(concept.kind if concept else None) or "full"]


def approved_kind(store: ProjectStore) -> ProjectKind:
    """The kind of project that the user approved, from the signed log."""
    concept = _signed_approvals(store).get(Gate.G1)
    return (concept.kind if concept else None) or "full"


def has_gate(store: ProjectStore, gate: Gate) -> bool:
    """Whether the kind of project that the user approved includes this gate."""
    return gate not in _left_out(_signed_approvals(store))


def check_not_awaiting(project: Project) -> None:
    if project.stage is Stage.AWAITING_APPROVAL:
        raise GateLocked(
            f"waiting for the user to decide on {project.pending_gate}",
            {"gate": project.pending_gate, "proposal_id": project.pending_proposal_id},
        )


def check_window(store: ProjectStore, stage: Stage) -> Project:
    """Raise GateLocked unless a write tool of `stage` may run now."""
    project = store.load_project()
    check_not_awaiting(project)
    current, wanted = segment_index(project.stage), segment_index(stage)
    details = {"stage": project.stage, "needs_stage": stage}
    approved = _signed_approvals(store)
    left_out = _left_out(approved)
    if SEGMENTS[wanted][1] in left_out:
        raise GateLocked(
            f"{stage} isn't part of this project, because the user approved a "
            f"{approved[Gate.G1].kind} project; to add it, ask the user to reopen G1, then propose it",
            {**details, "gate": Gate.G1},
        )
    if wanted > current:
        gate = SEGMENTS[current][1]
        raise GateLocked(f"{stage} is locked until the user approves {gate}", {**details, "gate": gate})
    if wanted < current:
        gate = SEGMENTS[wanted][1]
        raise GateLocked(
            f"{stage} is closed because {gate} is approved; only the user can reopen it",
            {**details, "gate": gate},
        )
    missing = {g for _, g in SEGMENTS[:current] if g} - approved.keys() - left_out
    if missing:
        raise GateLocked(
            "the project is past gates that have no valid signed approval",
            {**details, "gates": sorted(missing)},
        )
    return project


@contextmanager
def stage_window(store: ProjectStore, stage: Stage, actor: Actor) -> Iterator[None]:
    """Run a write tool of `stage`. Gates can't change while the block runs; on success the project
    moves to `stage`."""
    with file_lock(store.root / ".forge" / "workflow.lock", shared=True):
        check_window(store, stage)
        yield
        _enter_stage(store, stage, actor)


def note_stage(store: ProjectStore, stage: Stage, actor: Actor) -> None:
    """After a read-only tool of `stage` (e.g. a simulation): move there if its window is open."""
    with file_lock(store.root / ".forge" / "workflow.lock", shared=True):
        try:
            check_window(store, stage)
        except GateLocked:
            return
        _enter_stage(store, stage, actor)


def _enter_stage(store: ProjectStore, stage: Stage, actor: Actor) -> None:
    if store.load_project().stage is stage and stage is not Stage.OUTPUTS:
        return
    with store.edit_project() as project:
        before = project.stage
        project.stage = stage
        if stage is Stage.OUTPUTS:
            project.stale_stages = [s for s in project.stale_stages if s is not stage]
        stale = list(project.stale_stages)
    if before is not stage:
        _emit_stage(store, before, stage, "", stale, actor)


def _emit_stage(
    store: ProjectStore, before: Stage, after: Stage, reason: str, stale: list[Stage], actor: Actor
) -> None:
    data = StageChanged(from_stage=before, to_stage=after, reason=reason, stale_stages=stale)
    store.events.append("workflow.stage_changed", data, actor)


@contextmanager
def _exclusive(store: ProjectStore) -> Iterator[None]:
    try:
        with file_lock(store.root / ".forge" / "workflow.lock", wait=False):
            yield
    except BlockingIOError:
        raise Conflict("a design tool is still running; try again when it has finished") from None


def finish_gate_change(store: ProjectStore) -> None:
    """Return once a gate change that is being written, such as a decision, is complete."""
    with file_lock(store.root / ".forge" / "workflow.lock", shared=True):
        pass


def create_proposal(store: ProjectStore, proposal: Proposal, actor: Actor) -> None:
    """Save a draft for the current gate, replacing earlier drafts for it."""
    with _exclusive(store):
        project = check_window(store, proposal.stage)
        if proposal.gate is not current_gate(project):
            raise ValidationFailed(f"the current gate is {current_gate(project)}, not {proposal.gate}")
        for old in store.list_proposals():
            if old.gate is proposal.gate and old.status == "draft":
                old.status = "superseded"
                store.save_proposal(old)
        store.save_proposal(proposal)
        store.events.append("proposal.created", proposal, actor)
        _enter_stage(store, proposal.stage, actor)


def request_approval(store: ProjectStore, proposal_id: str, actor: Actor) -> Project:
    """Validate the evidence and wait for the user. Never approves anything."""
    with _exclusive(store):
        proposal = store.load_proposal(proposal_id)
        check_window(store, proposal.stage)
        if proposal.status != "draft":
            raise ValidationFailed(f"proposal {proposal_id!r} is {proposal.status}; create a new one")
        _check_evidence(store, proposal)
        proposal.status = "pending"
        store.save_proposal(proposal)
        with store.edit_project() as project:
            before = project.stage
            project.return_stage = before
            project.stage = Stage.AWAITING_APPROVAL
            project.pending_gate = proposal.gate
            project.pending_proposal_id = proposal.id
        reason = f"approval of {proposal.gate} requested"
        _emit_stage(store, before, project.stage, reason, project.stale_stages, actor)
        store.events.append("gate.awaiting", GateAwaiting(gate=proposal.gate, proposal=proposal), actor)
        return project


def _record(store: ProjectStore, decision: Decision) -> Decision:
    signed = sign(store.id, decision)
    store.append_decision(signed)
    return signed


def _clear_pending(project: Project) -> None:
    project.pending_gate = project.pending_proposal_id = project.return_stage = None


def decide(
    store: ProjectStore,
    gate: Gate,
    decision: Literal["approve", "reject"],
    proposal_id: str,
    option_id: str | None = None,
    feedback: str | None = None,
) -> Decision:
    """Record the user's decision on the pending proposal. Human REST channel only."""
    with _exclusive(store):
        project = store.load_project()
        if (project.pending_gate, project.pending_proposal_id) != (gate, proposal_id):
            raise Conflict(
                "that proposal is not the one waiting for a decision",
                {"pending_gate": project.pending_gate, "pending_proposal_id": project.pending_proposal_id},
            )
        proposal = store.load_proposal(proposal_id)
        if decision == "reject":
            if not (feedback and feedback.strip()):
                raise ValidationFailed("a rejection needs feedback")
        else:
            option_id = option_id or proposal.recommended_option_id
            if option_id is None and len(proposal.options) == 1:
                option_id = proposal.options[0].id
            if option_id not in {o.id for o in proposal.options}:
                raise ValidationFailed("choose one of the proposal's options", {"option_id": option_id})
            _check_evidence(store, proposal)
        record = _record(
            store,
            Decision(
                id=f"dec-{uuid.uuid4().hex[:12]}",
                gate=gate,
                decision=decision,
                proposal_id=proposal_id,
                option_id=option_id,
                feedback=feedback,
                kind=(proposal.kind or "full") if (gate, decision) == (Gate.G1, "approve") else None,
            ),
        )
        proposal.status = "approved" if decision == "approve" else "rejected"
        store.save_proposal(proposal)
        with store.edit_project() as project:
            if decision == "approve":
                index = _gate_index(gate)
                project.approved_gates[gate] = record.id
                project.stale_stages = [s for s in project.stale_stages if s not in SEGMENTS[index][0]]
                if record.kind:
                    project.kind = record.kind
                left_out = _left_out(_signed_approvals(store))
                gone = {s for stages, g in SEGMENTS if g in left_out for s in stages}
                project.stale_stages = [s for s in project.stale_stages if s not in gone]
                project.stage = next(stages[0] for stages, g in SEGMENTS[index + 1 :] if g not in left_out)
            else:
                project.stage = project.return_stage or proposal.stage
            _clear_pending(project)
        store.events.append("gate.decided", record, "user")
        reason = f"{gate} {proposal.status}"
        _emit_stage(store, Stage.AWAITING_APPROVAL, project.stage, reason, project.stale_stages, "user")
        return record


def start_by_hand(store: ProjectStore, kind: ProjectKind, largest: Quantity | None = None) -> Decision:
    """The user designs it without an agent, so the concept is their own and only they can judge it. It goes
    through the same gate as every concept, signed like every decision. Human REST channel only.

    `largest` is how long the finished thing may be in any direction: something to measure a 3D model by."""
    project = store.load_project()
    if project.pending_gate is not None:
        raise Conflict("answer the approval that is waiting first")
    if Gate.G1 in project.approved_gates:
        raise Conflict("the concept of this project is already approved")
    needs = store.load_requirements()
    if kind == "mechanical" and not any("geometry" in n.tags for n in needs):
        if largest is None or not largest.is_compatible("mm") or largest.value <= 0:
            raise ValidationFailed("say how large it may be at most, in mm")
        for axis in "xyz":
            need = Requirement(
                id=f"SIZE-{axis.upper()}",
                text=f"At most {largest.value:g} {largest.unit} long along {axis}",
                category="constraint",
                source="user",
                tags=["geometry"],
                comparator="le",
                target=largest,
            )
            needs.append(need)
        store.save_requirements(needs)
        store.events.append("requirements.changed", RequirementsChanged(requirements=needs), "user")
    proposal = Proposal(
        id=f"prop-{uuid.uuid4().hex[:12]}",
        gate=Gate.G1,
        stage=Stage.CONCEPT,
        title="Designed by hand",
        summary="You design this yourself.",
        options=[
            ProposalOption(id="by-hand", title="Your own design"),
            ProposalOption(id="agent", title="Let an agent propose something"),
        ],
        recommended_option_id="by-hand",
        kind=kind,
    )
    create_proposal(store, proposal, "user")
    request_approval(store, proposal.id, "user")
    return decide(store, Gate.G1, "approve", proposal.id, "by-hand")


def without_approvals(project: Project) -> tuple[Stage, list[Stage]]:
    """The stage and the stale stages of a project like this one, but without any approval: as after its first
    gate was reopened."""
    stage = project.return_stage or project.stage
    if segment_index(stage) == 0 and not project.approved_gates:
        return stage, project.stale_stages
    return SEGMENTS[0][0][-1], _later_stages(project.kind, 0)


def _later_stages(kind: ProjectKind, index: int) -> list[Stage]:
    """The stages of such a project after a segment."""
    return [s for stages, g in SEGMENTS[index + 1 :] if g not in _LEFT_OUT[kind] for s in stages]


def reopen(store: ProjectStore, gate: Gate, feedback: str | None = None) -> Decision:
    """Go back to the stages before an approved gate. Later work is marked stale, not deleted.
    Human REST channel only."""
    with _exclusive(store):
        project = store.load_project()
        if gate not in project.approved_gates:
            raise Conflict(f"{gate} is not approved, so it can't be reopened")
        record = _record(
            store,
            Decision(id=f"dec-{uuid.uuid4().hex[:12]}", gate=gate, decision="reopen", feedback=feedback),
        )
        if project.pending_proposal_id:
            pending = store.load_proposal(project.pending_proposal_id)
            pending.status = "superseded"
            store.save_proposal(pending)
        index = _gate_index(gate)
        with store.edit_project() as project:
            before = project.stage
            project.stage = SEGMENTS[index][0][-1]
            project.approved_gates = {
                g: d for g, d in project.approved_gates.items() if _gate_index(g) < index
            }
            project.stale_stages = _later_stages(project.kind, index)
            _clear_pending(project)
        store.events.append("gate.decided", record, "user")
        _emit_stage(store, before, project.stage, f"{gate} reopened", project.stale_stages, "user")
        return record
