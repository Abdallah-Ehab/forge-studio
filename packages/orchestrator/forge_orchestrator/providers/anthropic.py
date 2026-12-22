"""Claude, through the Messages API."""

import json
from collections.abc import AsyncIterator, Sequence
from typing import Any

import anthropic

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
from forge_orchestrator.providers._common import retry_after, status_error

NAME = "anthropic"
FALLBACK_BETA = "server-side-fallback-2026-07-01"
# Models whose safety classifiers can decline a request and that accept server-side fallbacks.
FALLBACK_MODELS = {
    "claude-fable-5-2",
    "claude-fable-5-1",
    "claude-opus-5-6",
    "claude-opus-5-5",
    "claude-opus-5",
    "claude-sonnet-5-6",
    "claude-sonnet-5-5",
}


def _image(image: Image) -> dict[str, Any]:
    source = {"type": "base64", "media_type": image.mime_type, "data": image.data}
    return {"type": "image", "source": source}


def _content(text: str, images: Sequence[Image]) -> list[dict[str, Any]]:
    blocks = [_image(image) for image in images]
    return [*blocks, {"type": "text", "text": text}] if text else blocks


def to_messages(messages: Sequence[Message], model: str) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for message in messages:
        if message.role == "assistant":
            content = message.native_items(NAME, model)
            if content is None:
                content = [{"type": "text", "text": message.text}] if message.text else []
                content += [
                    {"type": "tool_use", "id": c.id, "name": c.name, "input": c.arguments}
                    for c in message.tool_calls
                ]
        else:
            # Every result of a parallel call goes in one user message, before any text.
            content = [
                {
                    "type": "tool_result",
                    "tool_use_id": r.call_id,
                    "content": _content(r.text, r.images),
                    "is_error": r.is_error,
                }
                for r in message.tool_results
            ]
            content += _content(message.text, message.images)
        if content:
            out.append({"role": message.role, "content": content})
    return out


class AnthropicProvider:
    def __init__(
        self,
        model: str,
        api_key: str,
        *,
        effort: str | None = None,
        vision: bool = True,
        max_context: int | None = 1_000_000,
        max_output_tokens: int = 64_000,
        thinking: bool = True,
        fallbacks: bool = True,
        http_client: Any = None,
    ) -> None:
        self.model = model
        self.effort = effort
        self.max_output_tokens = max_output_tokens
        self.fallbacks = fallbacks and model in FALLBACK_MODELS
        self._caps = ProviderCaps(vision=vision, thinking=thinking, max_context=max_context)
        self._client = anthropic.AsyncAnthropic(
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
            "max_tokens": opts.get("max_output_tokens", self.max_output_tokens),
            "system": system,
            "messages": to_messages(messages, self.model),
            "tools": [
                {"name": t.name, "description": t.description, "input_schema": t.input_schema} for t in tools
            ],
            "cache_control": {"type": "ephemeral"},
        }
        if self._caps.thinking:
            request["thinking"] = {"type": "adaptive", "display": "summarized"}
        if effort := opts.get("effort", self.effort):
            request["output_config"] = {"effort": effort}
        if self.fallbacks:
            request |= {"betas": [FALLBACK_BETA], "fallbacks": "default"}
        try:
            async with self._client.beta.messages.stream(**request) as stream:
                async for event in stream:
                    if event.type == "content_block_delta":
                        if event.delta.type == "text_delta":
                            yield TextDelta(event.delta.text)
                        elif event.delta.type == "thinking_delta" and event.delta.thinking:
                            yield ThinkingDelta(event.delta.thinking)
                final = await stream.get_final_message()
        except anthropic.APIStatusError as exc:
            raise status_error("Anthropic", exc.status_code, exc.message, retry_after(exc.response)) from exc
        except anthropic.APIConnectionError as exc:
            raise ProviderError("connection", f"Can't reach Anthropic: {exc}") from exc
        except anthropic.APIError as exc:  # an error event in the middle of the stream
            raise status_error("Anthropic", None, exc.message) from exc
        yield self._done(final)

    def _done(self, final: Any) -> Done:
        if final.stop_reason == "schema_enforcement_failed":
            raise ProviderError("server", "Anthropic: the output didn't match a tool schema")
        items = [json.loads(block.to_json(exclude_unset=True, exclude_none=True)) for block in final.content]
        for item in items:
            item.pop("parsed_output", None)
        # If a model declined halfway and a fallback finished the turn, the first model's reasoning and tool
        # calls are void: they must not run or be sent back. Its text and the boundary marker stay.
        last = max((i for i, block in enumerate(final.content) if block.type == "fallback"), default=0)
        items = [x for i, x in enumerate(items) if i >= last or x["type"] in ("text", "fallback")]
        stop: StopReason = "end"
        if final.stop_reason == "tool_use":
            stop = "tool_use"
        elif final.stop_reason in ("max_tokens", "model_context_window_exceeded"):
            stop = "max_tokens"
        elif final.stop_reason == "refusal":
            stop = "refusal"
        usage = final.usage
        cached = usage.cache_read_input_tokens or 0
        return Done(
            Message(
                "assistant",
                text="".join(block.text for block in final.content if block.type == "text"),
                tool_calls=tuple(
                    ToolCall(block.id, block.name, dict(block.input))
                    for block in final.content[last:]
                    if block.type == "tool_use"
                ),
                native=Native(NAME, self.model, items),
            ),
            stop,
            Usage(
                usage.input_tokens + cached + (usage.cache_creation_input_tokens or 0),
                usage.output_tokens,
                cached,
            ),
            model=final.model,
        )
