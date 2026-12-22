"""Any server with an OpenAI-style Chat Completions API: Ollama, LM Studio, vLLM, OpenRouter."""

import json
from collections.abc import AsyncIterator, Sequence
from typing import Any

import openai

from forge_orchestrator.llm import (
    Done,
    Image,
    LLMEvent,
    Message,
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

OLLAMA_URL = "http://localhost:11434/v1"


def _user(text: str, images: Sequence[Image]) -> dict[str, Any]:
    if not images:
        return {"role": "user", "content": text}
    parts: list[dict[str, Any]] = [{"type": "text", "text": text}] if text else []
    for image in images:
        url = f"data:{image.mime_type};base64,{image.data}"
        parts.append({"type": "image_url", "image_url": {"url": url}})
    return {"role": "user", "content": parts}


def to_messages(messages: Sequence[Message], system: str) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = [{"role": "system", "content": system}]
    for message in messages:
        if message.role == "assistant":
            entry: dict[str, Any] = {"role": "assistant", "content": message.text}
            if message.tool_calls:
                entry["tool_calls"] = [
                    {
                        "id": c.id,
                        "type": "function",
                        "function": {"name": c.name, "arguments": json.dumps(c.arguments)},
                    }
                    for c in message.tool_calls
                ]
            out.append(entry)
            continue
        for r in message.tool_results:
            text = f"Error: {r.text}" if r.is_error else r.text
            out.append({"role": "tool", "tool_call_id": r.call_id, "content": text})
        # Tool messages carry text only, so their images follow in a user message.
        if images := [image for r in message.tool_results for image in r.images]:
            out.append(_user("Images returned by the tools above:", images))
        if message.text or message.images:
            out.append(_user(message.text, message.images))
    return out


class OpenAICompatibleProvider:
    def __init__(
        self,
        model: str,
        api_key: str | None = None,
        *,
        base_url: str = OLLAMA_URL,
        effort: str | None = None,
        vision: bool = False,
        max_context: int | None = None,
        max_output_tokens: int | None = None,
        thinking: bool = False,
        http_client: Any = None,
    ) -> None:
        self.model = model
        self.effort = effort
        self.base_url = base_url
        self.max_output_tokens = max_output_tokens
        self._caps = ProviderCaps(vision=vision, thinking=thinking, max_context=max_context)
        # The SDK insists on a key; local servers ignore it. Passing one also stops the SDK from
        # picking up OPENAI_API_KEY and sending it to this server.
        self._client = openai.AsyncOpenAI(
            api_key=api_key or "not-needed",
            base_url=base_url,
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
            "messages": to_messages(messages, system),
            "stream": True,
            "stream_options": {"include_usage": True},
        }
        if tools:
            request["tools"] = [
                {
                    "type": "function",
                    "function": {"name": t.name, "description": t.description, "parameters": t.input_schema},
                }
                for t in tools
            ]
        if effort := opts.get("effort", self.effort):
            request["reasoning_effort"] = effort
        if limit := opts.get("max_output_tokens", self.max_output_tokens):
            request["max_tokens"] = limit

        text, finish, usage, answered = "", None, Usage(), None
        calls: dict[int, dict[str, str]] = {}
        try:
            async for chunk in await self._client.chat.completions.create(**request):
                answered = chunk.model or answered
                if chunk.usage:
                    details = chunk.usage.prompt_tokens_details
                    cached = (details and details.cached_tokens) or 0
                    usage = Usage(chunk.usage.prompt_tokens, chunk.usage.completion_tokens, cached)
                if not chunk.choices:
                    continue
                choice = chunk.choices[0]
                finish = choice.finish_reason or finish
                delta = choice.delta
                extra = delta.model_extra or {}
                if thought := extra.get("reasoning") or extra.get("reasoning_content"):
                    yield ThinkingDelta(str(thought))
                if delta.content:
                    text += delta.content
                    yield TextDelta(delta.content)
                for part in delta.tool_calls or []:
                    call = calls.setdefault(part.index, {"id": "", "name": "", "arguments": ""})
                    call["id"] = part.id or call["id"]
                    if part.function:
                        call["name"] = part.function.name or call["name"]
                        call["arguments"] += part.function.arguments or ""
        except openai.APIStatusError as exc:
            wait = retry_after(exc.response)
            raise status_error(self.base_url, exc.status_code, exc.message, wait) from exc
        except openai.APIConnectionError as exc:
            raise ProviderError("connection", f"Can't reach {self.base_url}. Is the server running?") from exc
        except openai.APIError as exc:
            raise status_error(self.base_url, None, exc.message) from exc
        if finish is None:
            raise ProviderError("connection", f"{self.base_url}: the stream ended early")

        tool_calls = tuple(
            make_tool_call(c["id"] or f"call_{i}", c["name"], c["arguments"])
            for i, c in sorted(calls.items())
        )
        stop: StopReason = "tool_use" if tool_calls else "end"  # some servers say "stop" with tool calls
        if finish == "length":
            stop = "max_tokens"
        elif finish == "content_filter":
            stop = "refusal"
        yield Done(Message("assistant", text, tool_calls=tool_calls), stop, usage, model=answered)
