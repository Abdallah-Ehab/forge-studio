"""Reading what the user wrote in Forge. There is deliberately no tool that writes as the user."""

import time

from forge_core.event_types import UserMessage
from forge_core.schemas import Model, Spot
from forge_core.store import ProjectStore
from pydantic import AwareDatetime, Field

from forge_tools.project import DecisionWaitIn
from forge_tools.registry import ToolContext, tool

_POLL_S = 0.5
_PROGRESS_S = 5.0


class Message(Model):
    seq: int = Field(description="Its number. Later messages have higher ones")
    ts: AwareDatetime
    text: str
    spot: Spot | None = Field(description="The place on a part that the user pointed at, if any")


def messages_after(store: ProjectStore, after: int) -> list[Message]:
    found = store.events.of_type("user.message", after)
    return [
        Message(seq=e.seq, ts=e.ts, **UserMessage.model_validate(e.data).model_dump(mode="json"))
        for e in found
    ]


class MessageListIn(DecisionWaitIn):
    after: int = Field(default=0, ge=0, description="Only messages with a higher `seq`, so only new ones")
    limit: int = Field(default=20, ge=1, le=100, description="The newest ones, if there are more")


class MessageListOut(Model):
    messages: list[Message] = Field(description="Oldest first")
    left_out: int = Field(description="Older messages that `limit` left out")


@tool(
    name="message_list",
    title="Read messages",
    read_only=True,
    destructive=False,
    long_running=True,
)
def message_list(ctx: ToolContext, inp: MessageListIn) -> MessageListOut:
    """Read what the user wrote to you in Forge. A message with a `spot` is about that place on a 3D part:
    "make this thicker" means the face at `spot`. Pass the last `seq` that you have read as `after` to get
    only new messages, and a `timeout` to wait until one arrives. A message approves no gate."""
    store = ctx.project
    limit = 0.0 if inp.timeout is None else inp.timeout.m_as("s")
    start = time.monotonic()
    next_report = 0.0
    while not (found := messages_after(store, inp.after)):
        elapsed = time.monotonic() - start
        if elapsed >= limit:
            break
        if elapsed >= next_report:
            ctx.progress(elapsed / limit, "waiting for a message", record=False)
            next_report = elapsed + _PROGRESS_S
        ctx.sleep(min(_POLL_S, limit - elapsed))
    return MessageListOut(messages=found[-inp.limit :], left_out=max(0, len(found) - inp.limit))
