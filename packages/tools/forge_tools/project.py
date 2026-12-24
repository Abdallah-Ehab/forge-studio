"""Project and workflow tools. There is deliberately no tool that approves a gate."""

import time
import uuid
from typing import Annotated

from forge_core.errors import ValidationFailed
from forge_core.event_types import ProjectDescribed
from forge_core.schemas import (
    Decision,
    Gate,
    Id,
    Model,
    Project,
    ProjectKind,
    Proposal,
    ProposalOption,
    Requirement,
    Stage,
)
from forge_core.store import ProjectStore
from forge_core.units import Duration
from forge_core.workflow import (
    SEGMENTS,
    check_not_awaiting,
    create_proposal,
    current_gate,
    finish_gate_change,
    request_approval,
    segment_index,
)
from pydantic import AwareDatetime, Field, field_validator

from forge_tools.registry import ToolContext, tool

# Under the 60 s after which some MCP clients give up on a call.
DECISION_WAIT_S = 50.0
MAX_DECISION_WAIT_S = 300.0
_DECISION_POLL_S = 0.5
_DECISION_PROGRESS_S = 5.0


class Empty(Model):
    """No arguments."""


class ProjectCreateIn(Model):
    name: Annotated[str, Field(min_length=1, max_length=100)]
    description: str = Field(default="", description="What the user wants to build, in their own words")


class ProjectOut(Model):
    project: Project


@tool(
    name="project_create",
    title="Create project",
    read_only=False,
    destructive=False,
    requires_project=False,
)
def project_create(ctx: ToolContext, inp: ProjectCreateIn) -> ProjectOut:
    """Create a new hardware project folder and return the project, including the id that other tools need.
    An existing project with the same name is left alone; the new one gets a different id."""
    store = ctx.workspace.create(inp.name, inp.description, ctx.actor)
    ctx.bind_project(store)
    return ProjectOut(project=store.load_project())


class DescribeIn(Model):
    name: Annotated[str, Field(min_length=1, max_length=100)] | None = Field(
        default=None, description="Left out: unchanged"
    )
    description: Annotated[str, Field(max_length=4000)] | None = Field(
        default=None, description="What it is about, for the user to read. Left out: unchanged"
    )
    archived: bool | None = Field(
        default=None, description="Only the user can put a project away or take it out again"
    )


@tool(
    name="project_describe",
    title="Rename or describe the project",
    read_only=False,
    destructive=False,
    any_stage=True,
)
def project_describe(ctx: ToolContext, inp: DescribeIn) -> ProjectOut:
    """Change the name or the description of the project. The user reads the description beside their work, so
    use it to say what the project is and what they can try. Its id and folder stay the same."""
    if inp.archived is not None and ctx.actor != "user":
        raise ValidationFailed("only the user can put a project away, in the Forge UI")
    if inp.name is None and inp.description is None and inp.archived is None:
        raise ValidationFailed("give something to change")
    with ctx.project.edit_project() as project:
        project.name = project.name if inp.name is None else inp.name.strip() or project.name
        project.description = project.description if inp.description is None else inp.description
        project.archived = project.archived if inp.archived is None else inp.archived
        fields = {name: getattr(project, name) for name in ProjectDescribed.model_fields}
    ctx.emit("project.described", ProjectDescribed(**fields))
    return ProjectOut(project=ctx.project.load_project())


class ProjectSummary(Model):
    id: Id
    name: str
    description: str
    stage: Stage
    updated_at: AwareDatetime


class ProjectListOut(Model):
    projects: list[ProjectSummary]


@tool(name="project_list", title="List projects", read_only=True, destructive=False, requires_project=False)
def project_list(ctx: ToolContext, inp: Empty) -> ProjectListOut:
    """List the projects in this workspace, newest first, with the id that other tools need, the current
    stage and the time of the last change. Those that the user has put away are left out."""
    fields = set(ProjectSummary.model_fields)
    found = [ProjectSummary(**p.model_dump(include=fields)) for p in ctx.workspace.list() if not p.archived]
    return ProjectListOut(projects=found)


class ProjectStatusOut(Model):
    project: Project
    writable_stages: list[Stage] = Field(description="Stages whose write tools can run now")
    next_gate: Gate | None = Field(description="The gate that closes the current stages")
    pending_proposal: Proposal | None = Field(description="Proposal waiting for the user, if any")
    latest_decision: Decision | None = Field(description="Includes the user's feedback on a rejection")
    requirement_count: int
    last_message_seq: int = Field(
        description="Number of the user's latest message in Forge, or 0. Read it with message_list"
    )


@tool(name="project_get_status", title="Get project status", read_only=True, destructive=False)
def project_get_status(ctx: ToolContext, inp: Empty) -> ProjectStatusOut:
    """Return the project's stage, which stages are writable now, the next approval gate, any proposal
    waiting for the user, and the user's latest decision with their feedback."""
    store = ctx.project
    project = store.load_project()
    awaiting = project.stage is Stage.AWAITING_APPROVAL
    decisions = store.list_decisions()
    pending = project.pending_proposal_id
    return ProjectStatusOut(
        project=project,
        writable_stages=[] if awaiting else list(SEGMENTS[segment_index(project.stage)][0]),
        next_gate=current_gate(project),
        pending_proposal=store.load_proposal(pending) if pending else None,
        latest_decision=decisions[-1] if decisions else None,
        requirement_count=len(store.load_requirements()),
        last_message_seq=max((e.seq for e in store.events.of_type("user.message")), default=0),
    )


class Requirements(Model):
    requirements: list[Requirement]


@tool(
    name="requirements_set",
    title="Set requirements",
    read_only=False,
    destructive=True,
    stage=Stage.REQUIREMENTS,
)
def requirements_set(ctx: ToolContext, inp: Requirements) -> Requirements:
    """Replace the project's whole requirements list and return it. Requirements that are not in the new
    list are removed. Each requirement's `tags` decide whether gates G2 and G4 check it."""
    ctx.project.save_requirements(inp.requirements)
    ctx.emit("requirements.changed", {"requirements": [r.model_dump(mode="json") for r in inp.requirements]})
    return inp


class ProposalCreateIn(Model):
    title: str
    summary: str = ""
    options: Annotated[list[ProposalOption], Field(min_length=1)]
    recommended_option_id: Id | None = None
    evidence_run_ids: list[Id] = Field(
        default_factory=list, description="Ids of the calculation and simulation runs that support it"
    )
    assumptions: list[str] = Field(default_factory=list)
    kind: ProjectKind | None = Field(
        default=None,
        description="Only at G1. 'circuit': only electronics, without gates G3 and G4. 'case': a circuit in "
        "a printed case, without motors, so without G3. 'mechanical': only 3D parts, without electronics or "
        "motors, so without G2 and G3. Default 'full': circuit, mechanism and 3D parts",
    )


class ProposalOut(Model):
    proposal: Proposal


@tool(name="proposal_create", title="Create proposal", read_only=False, destructive=False, any_stage=True)
def proposal_create(ctx: ToolContext, inp: ProposalCreateIn) -> ProposalOut:
    """Save a draft proposal for the current approval gate and return it with its id. It replaces an
    earlier draft for the same gate. It does not ask the user for approval."""
    store = ctx.project
    project = store.load_project()
    check_not_awaiting(project)
    stages, gate = SEGMENTS[segment_index(project.stage)]
    if gate is None:
        raise ValidationFailed("every gate is already approved, so there is nothing to propose")
    if inp.kind and gate is not Gate.G1:
        raise ValidationFailed("the kind of project is decided at G1; ask the user to reopen it")
    for run_id in inp.evidence_run_ids:
        store.load_run(run_id)
    proposal = Proposal(
        id=f"prop-{uuid.uuid4().hex[:12]}",
        gate=gate,
        stage=stages[-1],
        title=inp.title,
        summary=inp.summary,
        options=inp.options,
        recommended_option_id=inp.recommended_option_id,
        evidence_run_ids=inp.evidence_run_ids,
        assumptions=inp.assumptions,
        kind=(inp.kind or "full") if gate is Gate.G1 else None,
    )
    create_proposal(store, proposal, ctx.actor)
    return ProposalOut(proposal=proposal)


class RequestApprovalIn(Model):
    proposal_id: Id


@tool(
    name="workflow_request_approval",
    title="Request approval",
    read_only=False,
    destructive=False,
    any_stage=True,
)
def workflow_request_approval(ctx: ToolContext, inp: RequestApprovalIn) -> ProjectOut:
    """Check a draft proposal's evidence and submit it to the user. Design tools stay locked until the user
    decides in the Forge UI. Fails with the list of problems if the evidence is not sufficient. It does not
    approve anything."""
    return ProjectOut(project=request_approval(ctx.project, inp.proposal_id, ctx.actor))


class LatestDecisionOut(Model):
    decision: Decision | None
    proposal: Proposal | None = Field(description="The proposal that was decided on")


@tool(name="decision_get_latest", title="Get latest decision", read_only=True, destructive=False)
def decision_get_latest(ctx: ToolContext, inp: Empty) -> LatestDecisionOut:
    """Return the user's latest approval, rejection or reopening of a gate, with their feedback, the chosen
    option id and the proposal concerned. Both fields are null if nothing has been decided yet."""
    return _latest_decision(ctx.project)


def _latest_decision(store: ProjectStore) -> LatestDecisionOut:
    decisions = store.list_decisions()
    if not decisions:
        return LatestDecisionOut(decision=None, proposal=None)
    latest = decisions[-1]
    proposal = store.load_proposal(latest.proposal_id) if latest.proposal_id else None
    return LatestDecisionOut(decision=latest, proposal=proposal)


class DecisionWaitIn(Model):
    timeout: Duration | None = Field(
        default=None, description="How long this call may wait, at most 5 min. Default: 50 s"
    )

    @field_validator("timeout")
    @classmethod
    def _range(cls, value: Duration | None) -> Duration | None:
        if value is not None and not 0 <= value.m_as("s") <= MAX_DECISION_WAIT_S:
            raise ValueError("timeout must be between 0 and 5 min")
        return value


class DecisionWaitOut(Model):
    waiting: bool = Field(description="True if the time ran out and the user still has to decide")
    decision: Decision | None = Field(description="The latest decision; null while waiting")
    proposal: Proposal | None = Field(description="The proposal that was decided on; null while waiting")


@tool(
    name="decision_wait",
    title="Wait for decision",
    read_only=True,
    destructive=False,
    long_running=True,
)
def decision_wait(ctx: ToolContext, inp: DecisionWaitIn) -> DecisionWaitOut:
    """Wait until the user decides on the pending gate, then return the same as decision_get_latest. Returns
    at once if no gate is pending. If the user hasn't decided when the timeout ends, returns with `waiting`
    true, and can be called again. It can't make or change a decision."""
    store = ctx.project
    limit = DECISION_WAIT_S if inp.timeout is None else inp.timeout.m_as("s")
    start = time.monotonic()
    pending = store.load_project().pending_proposal_id
    next_report = 0.0
    while pending and store.load_project().pending_proposal_id == pending:
        elapsed = time.monotonic() - start
        if elapsed >= limit:
            return DecisionWaitOut(waiting=True, decision=None, proposal=None)
        if elapsed >= next_report:
            ctx.progress(elapsed / limit, "waiting for the user's decision", record=False)
            next_report = elapsed + _DECISION_PROGRESS_S
        ctx.sleep(min(_DECISION_POLL_S, limit - elapsed))
    finish_gate_change(store)  # so that the agent's next call doesn't collide with it
    latest = _latest_decision(store)
    return DecisionWaitOut(waiting=False, decision=latest.decision, proposal=latest.proposal)
