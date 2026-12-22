"""Helpers shared by the adapters."""

import json
from typing import Any

from forge_orchestrator.llm import ErrorKind, ProviderError, ToolCall

OVERFLOW_HINTS = (
    "context length",
    "context_length",
    "context window",
    "prompt is too long",
    "too many tokens",
)


def make_tool_call(call_id: str, name: str, raw: str) -> ToolCall:
    """Parse arguments strictly: a bad call is reported to the model, never run."""
    try:
        arguments = json.loads(raw or "{}")
    except json.JSONDecodeError as exc:
        return ToolCall(call_id, name, {}, error=f"arguments are not valid JSON: {exc}")
    if not isinstance(arguments, dict):
        return ToolCall(call_id, name, {}, error="arguments must be a JSON object")
    return ToolCall(call_id, name, arguments)


def retry_after(response: Any) -> float | None:
    """Seconds from a Retry-After header. The HTTP-date form is rare, and our own backoff covers it."""
    try:
        return max(0.0, float(response.headers["retry-after"]))
    except (AttributeError, KeyError, TypeError, ValueError):
        return None


def status_error(
    provider: str, status: int | None, message: str, retry_after_s: float | None = None
) -> ProviderError:
    kind: ErrorKind
    if any(hint in message.lower() for hint in OVERFLOW_HINTS) or status == 413:
        kind = "context_overflow"
    elif status in (401, 403):
        kind = "auth"
    elif status == 429:
        kind = "rate_limit"
    elif status is not None and 400 <= status < 500 and status != 408:
        kind = "bad_request"
    else:
        kind = "server"
    label = f"HTTP {status}" if status else "error"
    return ProviderError(kind, f"{provider} {label}: {message}", retry_after_s)
