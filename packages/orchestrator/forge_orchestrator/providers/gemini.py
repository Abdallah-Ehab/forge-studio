"""Google Gemini, through the Interactions API in stateless mode."""

import json
from collections.abc import AsyncIterator, Sequence
from typing import Any

from google import genai
from google.genai import types

from forge_orchestrator.llm import (
    Done,
    Image,
    LLMEvent,
    Message,
    Native,
    ProviderCaps,
    ProviderError,
    StopReason,
    TextDelta,
    ThinkingDelta,
    ToolCall,
    ToolDef,
    Usage,
    without_images,
)
from forge_orchestrator.providers._common import make_tool_call, retry_after, status_error

NAME = "gemini"


def _content(text: str, images: Sequence[Image]) -> list[dict[str, Any]]:
    parts: list[dict[str, Any]] = [{"type": "text", "text": text}] if text else []
    return parts + [{"type": "image", "data": i.data, "mime_type": i.mime_type} for i in images]


def to_steps(messages: Sequence[Message], model: str) -> list[dict[str, Any]]:
    steps: list[dict[str, Any]] = []
    for message in messages:
        if message.role == "assistant":
            if (items := message.native_items(NAME, model)) is not None:
                steps += items
                continue
            if message.text:
                steps.append({"type": "model_output", "content": _content(message.text, ())})
            steps += [
                {"type": "function_call", "id": c.id, "name": c.name, "arguments": c.arguments}
                for c in message.tool_calls
            ]
            continue
        steps += [
            {
                "type": "function_result",
                "call_id": r.call_id,
                "name": r.name,
                "result": _content(r.text, r.images),
                "is_error": r.is_error,
            }
            for r in message.tool_results
        ]
        if content := _content(message.text, message.images):
            steps.append({"type": "user_input", "content": content})
    return steps


class _Steps:
    """Rebuilds the model's steps from the stream, so they can be sent back next turn."""

    def __init__(self) -> None:
        self._steps: dict[int, dict[str, Any]] = {}
        self._arguments: dict[int, str] = {}

    def start(self, index: int, step: dict[str, Any]) -> None:
        self._steps[index] = step

    def delta(self, index: int, delta: dict[str, Any]) -> LLMEvent | None:
        step = self._steps[index]
        match delta.get("type"):
            case "text":
                content = step.setdefault("content", [])
                if not content or content[-1].get("type") != "text":
                    content.append({"type": "text", "text": ""})
                content[-1]["text"] += delta["text"]
                return TextDelta(delta["text"])
            case "arguments_delta":
                self._arguments[index] = self._arguments.get(index, "") + (delta.get("arguments") or "")
            case "thought_signature":
                step["signature"] = delta.get("signature")
            case "thought_summary":
                if content := delta.get("content"):
                    step.setdefault("summary", []).append(content)
                    return ThinkingDelta(content.get("text", ""))
        return None

    def finish(self) -> tuple[list[dict[str, Any]], list[ToolCall], str]:
        items, calls, text = [], [], ""
        for index, step in sorted(self._steps.items()):
            if step["type"] == "function_call":
                raw = self._arguments.get(index) or json.dumps(step.get("arguments") or {})
                call = make_tool_call(step["id"], step["name"], raw)
                calls.append(call)
                step = {**step, "arguments": call.arguments}
            elif step["type"] == "model_output":
                text += "".join(c.get("text", "") for c in step.get("content") or [])
            items.append(step)
        return items, calls, text


class GeminiProvider:
    def __init__(
        self,
        model: str,
        api_key: str,
        *,
        effort: str | None = None,
        vision: bool = True,
        max_context: int | None = None,
        max_output_tokens: int | None = None,
        thinking: bool = True,
        http_client: Any = None,
    ) -> None:
        self.model = model
        self.effort = effort
        self.max_output_tokens = max_output_tokens
        self._caps = ProviderCaps(vision=vision, thinking=thinking, max_context=max_context)
        options = types.HttpOptions(
            httpx_async_client=http_client,
            retry_options=types.HttpRetryOptions(attempts=1),  # the agent loop retries
        )
        self._client = genai.Client(api_key=api_key, http_options=options)

    def capabilities(self) -> ProviderCaps:
        return self._caps

    async def stream(
        self, messages: Sequence[Message], tools: Sequence[ToolDef], system: str, **opts: Any
    ) -> AsyncIterator[LLMEvent]:
        if not self._caps.vision:
            messages = without_images(messages)
        config = {
            "thinking_level": opts.get("effort", self.effort),
            "thinking_summaries": "auto" if self._caps.thinking else None,
            "max_output_tokens": opts.get("max_output_tokens", self.max_output_tokens),
        }
        request: dict[str, Any] = {
            "model": self.model,
            "input": to_steps(messages, self.model),
            "system_instruction": system,
            "tools": [
                {
                    "type": "function",
                    "name": t.name,
                    "description": t.description,
                    "parameters": t.input_schema,
                }
                for t in tools
            ],
            "generation_config": {k: v for k, v in config.items() if v},
            "store": False,
            "stream": True,
        }
        steps, final = _Steps(), None
        try:
            events: Any = await self._client.aio.interactions.create(**request)
            async for event in events:
                match event.event_type:
                    case "step.start":
                        steps.start(event.index, event.step.model_dump(mode="json", exclude_none=True))
                    case "step.delta":
                        delta = event.delta.model_dump(mode="json", exclude_none=True)
                        if (out := steps.delta(event.index, delta)) is not None:
                            yield out
                    case "interaction.completed":
                        final = event.interaction
                    case "error":
                        raise status_error("Gemini", None, (event.error and event.error.message) or "failed")
        except ProviderError:
            raise
        except Exception as exc:
            # The Interactions error classes are private to the SDK, so go by their documented fields.
            status = getattr(exc, "status_code", None)
            if isinstance(status, int):
                wait = retry_after(getattr(exc, "response", None))
                raise status_error("Gemini", status, str(exc), wait) from exc
            if type(exc).__name__ in ("APIConnectionError", "APITimeoutError", "ConnectError", "ReadTimeout"):
                raise ProviderError("connection", f"Can't reach Gemini: {exc}") from exc
            raise
        if final is None:
            raise ProviderError("connection", "Gemini: the stream ended early")
        if final.status in ("failed", "cancelled"):
            raise ProviderError("server", f"Gemini: the interaction {final.status}")
        items, calls, text = steps.finish()
        stop: StopReason = "tool_use" if calls else "end"
        if final.status in ("incomplete", "budget_exceeded"):
            stop = "max_tokens"
        used = final.usage
        usage = Usage(
            (used and used.total_input_tokens) or 0,
            ((used and used.total_output_tokens) or 0) + ((used and used.total_thought_tokens) or 0),
            (used and used.total_cached_tokens) or 0,
        )
        native = Native(NAME, self.model, items)
        message = Message("assistant", text, tool_calls=tuple(calls), native=native)
        yield Done(message, stop, usage, model=final.model)
