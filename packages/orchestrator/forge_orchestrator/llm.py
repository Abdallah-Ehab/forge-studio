"""Provider-neutral messages, events and the LLMProvider protocol."""

import re
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass, field, replace
from typing import Any, Literal, Protocol

StopReason = Literal["end", "tool_use", "max_tokens", "refusal"]
ErrorKind = Literal["auth", "rate_limit", "context_overflow", "bad_request", "server", "connection", "config"]


@dataclass(frozen=True)
class Image:
    data: str  # base64
    mime_type: str
    caption: str = ""


@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any]
    error: str | None = None  # set when the model produced arguments that aren't a JSON object


@dataclass(frozen=True)
class ToolResult:
    call_id: str
    name: str
    text: str
    images: tuple[Image, ...] = ()
    is_error: bool = False


@dataclass(frozen=True)
class Native:
    """A provider's own form of an assistant turn.

    Reasoning signatures only survive if the turn is sent back unchanged. `model` is the one the request asked
    for, even if a fallback answered: the next request asks for it again and has to carry the same turn.
    """

    provider: str
    model: str
    items: list[dict[str, Any]]


@dataclass(frozen=True)
class Message:
    """A user turn (text, images, tool results) or an assistant turn (text, tool calls)."""

    role: Literal["user", "assistant"]
    text: str = ""
    images: tuple[Image, ...] = ()
    tool_results: tuple[ToolResult, ...] = ()
    tool_calls: tuple[ToolCall, ...] = ()
    native: Native | None = None

    def native_items(self, provider: str, model: str) -> list[dict[str, Any]] | None:
        native = self.native
        return native.items if native and (native.provider, native.model) == (provider, model) else None


@dataclass(frozen=True)
class ToolDef:
    name: str
    description: str
    input_schema: dict[str, Any]


@dataclass(frozen=True)
class Usage:
    input_tokens: int = 0  # all prompt tokens, cached ones included
    output_tokens: int = 0
    cached_tokens: int = 0


@dataclass(frozen=True)
class TextDelta:
    text: str


@dataclass(frozen=True)
class ThinkingDelta:
    """Part of a reasoning summary the provider chose to share."""

    text: str


@dataclass(frozen=True)
class Done:
    """Always the last event. Tool calls may run only when `stop` is "tool_use"."""

    message: Message
    stop: StopReason
    usage: Usage = field(default_factory=Usage)
    model: str | None = None  # the model that actually answered, if the provider says


LLMEvent = TextDelta | ThinkingDelta | Done


@dataclass(frozen=True)
class ProviderCaps:
    tool_use: bool = True
    vision: bool = True
    streaming: bool = True
    thinking: bool = True
    max_context: int | None = None


class LLMProvider(Protocol):
    model: str  # as configured

    def capabilities(self) -> ProviderCaps: ...

    def stream(
        self, messages: Sequence[Message], tools: Sequence[ToolDef], system: str, **opts: Any
    ) -> AsyncIterator[LLMEvent]: ...


class ProviderError(Exception):
    """A failed model call, with a message that is safe to show the user."""

    def __init__(self, kind: ErrorKind, message: str, retry_after_s: float | None = None) -> None:
        super().__init__(message)
        self.kind = kind
        self.message = message
        self.retry_after_s = retry_after_s  # how long the provider asked us to wait

    @property
    def retryable(self) -> bool:
        return self.kind in ("rate_limit", "server", "connection")


class NoModelConfigured(ProviderError):
    """The user hasn't set up a model. That's a choice, not a fault: they may use an agent of their own."""

    def __init__(self, message: str) -> None:
        super().__init__("config", message)


def same_model(configured: str, answered: str) -> bool:
    """Whether both names mean one model. Providers add a date or tag: `gpt-x` is also `gpt-x-2026-01-31`."""
    configured, answered = (name.lower().removeprefix("models/") for name in (configured, answered))
    snapshot = r"(-(\d{3,4}|\d{8}|\d{4}-\d{2}-\d{2})|:latest)?"
    return re.fullmatch(re.escape(configured) + snapshot, answered) is not None


def without_images(messages: Sequence[Message]) -> list[Message]:
    """Replace images with a note, for models that can't see them.

    Render tools also return a structured geometric report in their JSON, which stays.
    """

    def note(images: tuple[Image, ...]) -> str:
        lines = [f"[Image not shown, this model has no vision: {i.caption or i.mime_type}]" for i in images]
        return "\n".join(lines)

    def join(text: str, images: tuple[Image, ...]) -> str:
        return "\n".join(part for part in (text, note(images)) if part)

    return [
        replace(
            message,
            text=join(message.text, message.images),
            images=(),
            tool_results=tuple(
                replace(result, text=join(result.text, result.images), images=())
                for result in message.tool_results
            ),
        )
        for message in messages
    ]
