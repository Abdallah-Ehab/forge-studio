"""Project and workflow tools. There is deliberately no tool that approves a gate."""

import uuid
from typing import Annotated

from forge_core.errors import ValidationFailed
from forge_core.schemas import (
    Decision,
    Gate,
    Id,
    Model,
    Project,
    Proposal,
    ProposalOption,
    Requirement,
    Stage,
)
from forge_core.workflow import (
    SEGMENTS,
    check_not_awaiting,
    create_proposal,
    current_gate,
    request_approval,
    segment_index,
)
from pydantic import AwareDatetime, Field

from forge_tools.registry import ToolContext, tool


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
    stage and the time of the last change."""
    fields = set(ProjectSummary.model_fields)
    found = [ProjectSummary(**p.model_dump(include=fields)) for p in ctx.workspace.list()]
    return ProjectListOut(projects=found)


class ProjectStatusOut(Model):
    project: Project
    writable_stages: list[Stage] = Field(description="Stages whose write tools can run now")
    next_gate: Gate | None = Field(description="The gate that closes the current stages")
    pending_proposal: Proposal | None = Field(description="Proposal waiting for the user, if any")
    latest_decision: Decision | None = Field(description="Includes the user's feedback on a rejection")
    requirement_count: int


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
    list are removed. Tag a requirement `electrical` if a circuit simulation has to prove it."""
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
    decisions = ctx.project.list_decisions()
    if not decisions:
        return LatestDecisionOut(decision=None, proposal=None)
    latest = decisions[-1]
    proposal = ctx.project.load_proposal(latest.proposal_id) if latest.proposal_id else None
    return LatestDecisionOut(decision=latest, proposal=proposal)
