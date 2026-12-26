"""Typed payload for every event type."""

import base64
import binascii
from typing import Annotated, Any, Literal, Self

from pydantic import Field, FiniteFloat, ValidationError, model_validator

from forge_core.errors import ValidationFailed
from forge_core.schemas import (
    Assembly,
    Circuit,
    ComponentInstance,
    Decision,
    Gate,
    Id,
    Model,
    Net,
    Part,
    PartVariants,
    PrintPlan,
    Project,
    Proposal,
    Question,
    Ref,
    Requirement,
    SimKind,
    SimRun,
    Spot,
    Stage,
)


class ErrorInfo(Model):
    """A serialised ForgeError."""

    code: str
    message: str
    details: dict[str, Any] = Field(default_factory=dict)
    call_id: str | None = None


class UserMessage(Model):
    text: Annotated[str, Field(min_length=1)]
    spot: Spot | None = Field(default=None, description="The place on a part that the message is about")


class AgentMessage(Model):
    """Append every chunk with the same `message_id`, the final one too."""

    text: str
    message_id: str | None = Field(default=None, description="Same id on every chunk of a streamed message")
    final: bool = Field(default=True, description="False while more chunks follow")


class AgentThinkingSummary(Model):
    text: str


class AgentToolCall(Model):
    call_id: str
    name: str
    title: str
    args: dict[str, Any] = Field(default_factory=dict)


class AgentToolResult(Model):
    call_id: str
    name: str
    title: str
    ok: bool
    duration_s: FiniteFloat
    result: dict[str, Any] | None = Field(default=None, description="None on failure or when truncated")
    truncated: bool = Field(default=False, description="The result was over 8 KiB and was left out")
    error: ErrorInfo | None = None


class AgentStatus(Model):
    """State of the built-in agent."""

    state: Literal["running", "idle", "stopped"]


class StageChanged(Model):
    from_stage: Stage
    to_stage: Stage
    reason: str = ""
    stale_stages: list[Stage] = Field(default_factory=list)


class RequirementsChanged(Model):
    requirements: list[Requirement]


class GateAwaiting(Model):
    gate: Gate
    proposal: Proposal


class ComponentRemoved(Model):
    ref: Ref


class DraftChanged(Model):
    """The agent changed the user's circuit draft. Changes by the user aren't announced."""

    refs: list[Ref] = Field(default_factory=list, description="Parts that are new or replaced")
    nets: list[str] = Field(default_factory=list, description="Wires that are new or connect other pins")


class BoardChanged(Model):
    """The circuit board was made, moved or routed. Dragging by the user isn't announced."""

    what: str = Field(description="What happened, in a few words")


class ProjectDescribed(Model):
    """The project got another name, or was put away or taken out again."""

    name: str
    description: str
    archived: bool


class BreadboardChanged(Model):
    """The breadboard plan was made again."""

    what: str = Field(description="What happened, in a few words")


class FirmwareChanged(Model):
    """The code of a microcontroller. The user's own changes are only announced when it begins or ends."""

    ref: Ref
    exists: bool = Field(description="False if the code was removed")


class SimStarted(Model):
    run_id: Id
    kind: SimKind
    title: str = ""
    circuit: Circuit | None = Field(default=None, description="What is simulated, if it isn't the design")
    floor: dict[str, Any] | None = Field(
        default=None,
        description="What a machine on wheels drives over, as machine_get gives it. `moves`: "
        "the boxes that somebody moved meanwhile",
    )
    things: list[dict[str, Any]] | None = Field(
        default=None, description="Loose things that a machine can push and lift, as machine_get gives them"
    )


class SimProgress(Model):
    fraction: Annotated[float, Field(ge=0, le=1)]
    message: str = ""
    run_id: Id | None = None
    call_id: str | None = Field(default=None, description="Tool call that reported it")


MAX_FRAME_BATCH_BYTES = 64 * 1024


class SimFrameBatch(Model):
    """Decimated playback frames. Units are fixed by channel name: V, A, rad|m, N*m|N."""

    run_id: Id
    kind: SimKind
    t0: FiniteFloat = Field(description="Time of the first frame, seconds")
    dt: Annotated[float, Field(gt=0, allow_inf_nan=False)] = Field(description="Frame spacing, seconds")
    channels: Annotated[list[str], Field(min_length=1)]
    frames: Annotated[str, Field(max_length=MAX_FRAME_BATCH_BYTES)] = Field(
        description="base64 float32 little-endian, row-major [n_frames, n_channels]"
    )

    @model_validator(mode="after")
    def _shape(self) -> Self:
        try:
            size = len(base64.b64decode(self.frames, validate=True))
        except binascii.Error as exc:
            raise ValueError("frames is not valid base64") from exc
        if size % (4 * len(self.channels)):
            raise ValueError("frames is not a whole number of float32 rows")
        if len(set(self.channels)) != len(self.channels):
            raise ValueError("duplicate channel name")
        return self


EVENT_PAYLOADS: dict[str, type[Model]] = {
    "project.created": Project,
    "project.described": ProjectDescribed,
    "requirements.changed": RequirementsChanged,
    "user.message": UserMessage,
    "agent.message": AgentMessage,
    "agent.thinking_summary": AgentThinkingSummary,
    "agent.status": AgentStatus,
    "agent.tool_call": AgentToolCall,
    "agent.tool_result": AgentToolResult,
    "workflow.stage_changed": StageChanged,
    "proposal.created": Proposal,
    "gate.awaiting": GateAwaiting,
    "gate.decided": Decision,
    "question.asked": Question,
    "question.answered": Question,
    "question.withdrawn": Question,
    "circuit.component_added": ComponentInstance,
    "circuit.component_removed": ComponentRemoved,
    "circuit.net_connected": Net,
    "draft.changed": DraftChanged,
    "firmware.changed": FirmwareChanged,
    "board.changed": BoardChanged,
    "breadboard.changed": BreadboardChanged,
    "sim.started": SimStarted,
    "sim.progress": SimProgress,
    "sim.frame_batch": SimFrameBatch,
    "sim.completed": SimRun,
    "cad.part_created": Part,
    "cad.part_updated": Part,
    "variants.changed": PartVariants,
    "assembly.changed": Assembly,
    "print.changed": PrintPlan,
    "calc.completed": SimRun,
    "error": ErrorInfo,
}


def validate_payload(event_type: str, data: Any) -> dict[str, Any]:
    """Check `data` (a model or dict) against the event type and return it as plain JSON data."""
    model = EVENT_PAYLOADS.get(event_type)
    if model is None:
        raise ValidationFailed(f"unknown event type {event_type!r}", {"known": sorted(EVENT_PAYLOADS)})
    raw = data.model_dump(mode="json") if isinstance(data, Model) else data
    try:
        return model.model_validate(raw).model_dump(mode="json")
    except ValidationError as exc:
        raise ValidationFailed(
            f"invalid data for event {event_type!r}",
            {"errors": exc.errors(include_url=False, include_context=False, include_input=False)},
        ) from exc
