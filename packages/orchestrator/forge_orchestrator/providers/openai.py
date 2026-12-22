"""OpenAI, through the Responses API in stateless mode."""

import json
from collections.abc import AsyncIterator, Sequence
from typing import Any

import openai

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
    ToolDef,
    Usage,
    without_images,
)
from forge_orchestrator.providers._common import make_tool_call, retry_after, status_error

NAME = "openai"


def _parts(text: str, images: Sequence[Image]) -> list[dict[str, Any]]:
    parts: list[dict[str, Any]] = [{"type": "input_text", "text": text}] if text else []
    for image in images:
        url = f"data:{image.mime_type};base64,{image.data}"
        parts.append({"type": "input_image", "image_url": url, "detail": "auto"})
    return parts


def to_input(messages: Sequence[Message], model: str) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for message in messages:
        if message.role == "assistant":
            if (items := message.native_items(NAME, model)) is not None:
                out += items
                continue
            if message.text:
                out.append({"role": "assistant", "content": message.text})
            out += [
                {
                    "type": "function_call",
                    "call_id": c.id,
                    "name": c.name,
                    "arguments": json.dumps(c.arguments),
                }
                for c in message.tool_calls
            ]
            continue
        for r in message.tool_results:
            output = _parts(r.text, r.images) if r.images else r.text
            out.append({"type": "function_call_output", "call_id": r.call_id, "output": output})
        if parts := _parts(message.text, message.images):
            out.append({"role": "user", "content": parts})
    return out


class OpenAIProvider:
    def __init__(
        self,
        model: str,
        api_key: str,
        *,
        effort: str | None = None,
        vision: bool = True,
        max_context: int | None = None,
        max_output_tokens: int | None = None,
        thinking: bool = False,
        http_client: Any = None,
    ) -> None:
        """`thinking` asks for reasoning summaries, which may need a verified OpenAI organization."""
        self.model = model
        self.effort = effort
        self.max_output_tokens = max_output_tokens
        self._caps = ProviderCaps(vision=vision, thinking=thinking, max_context=max_context)
        self._client = openai.AsyncOpenAI(
            api_key=api_key,
            http_client=http_client,
            max_retries=0,  # the agent loop retries
        )

    def capabilities(self) -> ProviderCaps:
        return self._caps

    async def stream(
        self, messages: Sequence[Message], tools: Sequence[ToolDef], system: str, **opts: Any
    ) -> AsyncIterator[LLMEvent]:
        if not self._caps.vision:
            messages = without_images(messages)
        request: dict[str, Any] = {
            "model": self.model,
            "instructions": system,
            "input": to_input(messages, self.model),
            # Registry schemas have optional fields, which strict mode doesn't allow.
            "tools": [
                {
                    "type": "function",
                    "name": t.name,
                    "description": t.description,
                    "parameters": t.input_schema,
                    "strict": False,
                }
                for t in tools
            ],
            "store": False,
            "stream": True,
        }
        reasoning = {
            "effort": opts.get("effort", self.effort),
            "summary": "auto" if self._caps.thinking else None,
        }
        if reasoning := {k: v for k, v in reasoning.items() if v}:
            request["reasoning"] = reasoning
        if limit := opts.get("max_output_tokens", self.max_output_tokens):
            request["max_output_tokens"] = limit

        final: Any = None
        try:
            async for event in await self._client.responses.create(**request):
                match event.type:
                    case "response.output_text.delta" | "response.refusal.delta":
                        yield TextDelta(event.delta)
                    case "response.reasoning_summary_text.delta":
                        yield ThinkingDelta(event.delta)
                    case "response.completed" | "response.incomplete":
                        final = event.response
                    case "response.failed":
                        error = event.response.error
                        raise status_error("OpenAI", None, error.message if error else "the response failed")
                    case "error":
                        raise status_error("OpenAI", None, event.message)
        except openai.APIStatusError as exc:
            raise status_error("OpenAI", exc.status_code, exc.message, retry_after(exc.response)) from exc
        except openai.APIConnectionError as exc:
            raise ProviderError("connection", f"Can't reach OpenAI: {exc}") from exc
        except openai.APIError as exc:
            raise status_error("OpenAI", None, exc.message) from exc
        if final is None:
            raise ProviderError("connection", "OpenAI: the stream ended early")
        yield self._done(final)

    def _done(self, final: Any) -> Done:
        text, refused = "", False
        calls = []
        for item in final.output:
            if item.type == "message":
                for part in item.content:
                    refused |= part.type == "refusal"
                    text += part.refusal if part.type == "refusal" else part.text
            elif item.type == "function_call":
                calls.append(make_tool_call(item.call_id, item.name, item.arguments))
        stop: StopReason = "tool_use" if calls else "end"
        if refused:
            stop = "refusal"
        elif final.status == "incomplete":
            reason = final.incomplete_details.reason if final.incomplete_details else None
            stop = "refusal" if reason == "content_filter" else "max_tokens"
        usage = Usage()
        if final.usage:
            details = final.usage.input_tokens_details
            cached = details.cached_tokens if details else 0
            usage = Usage(final.usage.input_tokens, final.usage.output_tokens, cached or 0)
        items = [item.to_dict(exclude_unset=True, exclude_none=True) for item in final.output]
        native = Native(NAME, self.model, items)
        message = Message("assistant", text, tool_calls=tuple(calls), native=native)
        return Done(message, stop, usage, model=final.model)
