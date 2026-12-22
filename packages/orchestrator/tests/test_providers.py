"""Each adapter against mocked HTTP streams. No test reaches the network or uses a real key."""

import json
from collections.abc import Callable
from typing import Any

import httpx2
import pytest
from forge_orchestrator.llm import (
    Done,
    Image,
    LLMProvider,
    Message,
    ProviderError,
    TextDelta,
    ThinkingDelta,
    ToolCall,
    ToolDef,
    ToolResult,
)
from forge_orchestrator.providers.anthropic import AnthropicProvider
from forge_orchestrator.providers.gemini import GeminiProvider
from forge_orchestrator.providers.openai import OpenAIProvider
from forge_orchestrator.providers.openai_compatible import OpenAICompatibleProvider

TOOL = ToolDef(
    "calc_torque",
    "Calculates torque.",
    {"type": "object", "properties": {"mass": {"type": "object"}}, "required": ["mass"]},
)
ARGS = {"mass": {"value": 0.3, "unit": "kg"}}
RAW = json.dumps(ARGS)
PROVIDERS: dict[str, Callable[..., LLMProvider]] = {
    "anthropic": lambda **kw: AnthropicProvider("claude-opus-5-6", "test-key", **kw),
    "openai": lambda **kw: OpenAIProvider("test-model", "test-key", **kw),
    "gemini": lambda **kw: GeminiProvider("test-model", "test-key", **kw),
    "openai_compatible": lambda **kw: OpenAICompatibleProvider("test-model", **{"vision": True, **kw}),
}


def sse(events: list[dict[str, Any]], key: str | None) -> bytes:
    lines = [(f"event: {e[key]}\n" if key else "") + f"data: {json.dumps(e)}\n\n" for e in events]
    return ("".join(lines) + ("" if key else "data: [DONE]\n\n")).encode()


def anthropic_stream(kind: str) -> bytes:
    usage = {"input_tokens": 10, "cache_read_input_tokens": 90, "output_tokens": 1}
    start = {
        "type": "message_start",
        "message": {
            "id": "msg_1",
            "type": "message",
            "role": "assistant",
            "model": "claude-opus-5-6",
            "content": [],
            "stop_reason": None,
            "stop_sequence": None,
            "usage": usage,
        },
    }

    def block(index: int, first: dict[str, Any], *deltas: dict[str, Any]) -> list[dict[str, Any]]:
        return [
            {"type": "content_block_start", "index": index, "content_block": first},
            *({"type": "content_block_delta", "index": index, "delta": d} for d in deltas),
            {"type": "content_block_stop", "index": index},
        ]

    events = [start]
    events += block(
        0,
        {"type": "thinking", "thinking": "", "signature": ""},
        {"type": "thinking_delta", "thinking": "Hmm."},
        {"type": "signature_delta", "signature": "SIG"},
    )
    events += block(
        1,
        {"type": "text", "text": ""},
        {"type": "text_delta", "text": "Sizing "},
        {"type": "text_delta", "text": "it."},
    )
    if kind != "text":
        events += block(
            2,
            {"type": "tool_use", "id": "c1", "name": "calc_torque", "input": {}},
            {"type": "input_json_delta", "partial_json": RAW[:9]},
            {"type": "input_json_delta", "partial_json": RAW[9:]},
        )
    stop = {"text": "end_turn", "tool": "tool_use", "cut": "max_tokens"}[kind]
    events.append(
        {
            "type": "message_delta",
            "delta": {"stop_reason": stop, "stop_sequence": None},
            "usage": {"output_tokens": 7},
        }
    )
    events.append({"type": "message_stop"})
    return sse(events, "type")


def openai_stream(kind: str) -> bytes:
    text = {"type": "output_text", "text": "Sizing it.", "annotations": []}
    output: list[dict[str, Any]] = [
        {"type": "reasoning", "id": "rs_1", "summary": [], "encrypted_content": "SIG"},
        {"type": "message", "id": "m1", "role": "assistant", "status": "completed", "content": [text]},
    ]
    if kind != "text":
        call = {"type": "function_call", "id": "fc1", "call_id": "c1", "name": "calc_torque"}
        output.append({**call, "arguments": RAW, "status": "completed"})
    cut = kind == "cut"
    response = {
        "id": "r1",
        "object": "response",
        "created_at": 0,
        "model": "test-model",
        "status": "incomplete" if cut else "completed",
        "incomplete_details": {"reason": "max_output_tokens"} if cut else None,
        "output": output,
        "parallel_tool_calls": True,
        "tool_choice": "auto",
        "tools": [],
        "usage": {
            "input_tokens": 100,
            "input_tokens_details": {"cached_tokens": 90},
            "output_tokens": 7,
            "output_tokens_details": {"reasoning_tokens": 3},
            "total_tokens": 107,
        },
    }
    events: list[dict[str, Any]] = [
        {
            "type": "response.reasoning_summary_text.delta",
            "delta": "Hmm.",
            "item_id": "rs_1",
            "output_index": 0,
            "summary_index": 0,
        }
    ]
    events += [
        {
            "type": "response.output_text.delta",
            "delta": d,
            "item_id": "m1",
            "output_index": 1,
            "content_index": 0,
            "logprobs": [],
        }
        for d in ("Sizing ", "it.")
    ]
    events.append({"type": "response.incomplete" if cut else "response.completed", "response": response})
    return sse([{**e, "sequence_number": i} for i, e in enumerate(events)], "type")


def gemini_stream(kind: str) -> bytes:
    def step(index: int, first: dict[str, Any], *deltas: dict[str, Any]) -> list[dict[str, Any]]:
        return [
            {"event_type": "step.start", "index": index, "step": first},
            *({"event_type": "step.delta", "index": index, "delta": d} for d in deltas),
            {"event_type": "step.stop", "index": index},
        ]

    events = step(
        0,
        {"type": "thought"},
        {"type": "thought_summary", "content": {"type": "text", "text": "Hmm."}},
        {"type": "thought_signature", "signature": "U0lH"},
    )
    events += step(
        1, {"type": "model_output"}, {"type": "text", "text": "Sizing "}, {"type": "text", "text": "it."}
    )
    if kind != "text":
        events += step(
            2,
            {"type": "function_call", "id": "c1", "name": "calc_torque", "arguments": {}},
            {"type": "arguments_delta", "arguments": RAW[:9]},
            {"type": "arguments_delta", "arguments": RAW[9:]},
        )
    status = {"text": "completed", "tool": "requires_action", "cut": "incomplete"}[kind]
    usage = {
        "total_input_tokens": 100,
        "total_cached_tokens": 90,
        "total_output_tokens": 4,
        "total_thought_tokens": 3,
    }
    done = {"id": "i1", "status": status, "usage": usage}
    events.append({"event_type": "interaction.completed", "interaction": done})
    return sse(events, "event_type")


def chat_stream(kind: str) -> bytes:
    def chunk(delta: dict[str, Any], finish: str | None = None) -> dict[str, Any]:
        choice = {"index": 0, "delta": delta, "finish_reason": finish}
        return {**base, "choices": [choice]}

    base = {"id": "x", "object": "chat.completion.chunk", "created": 0, "model": "test-model"}
    events = [chunk({"reasoning": "Hmm."}), chunk({"content": "Sizing "}), chunk({"content": "it."})]
    if kind != "text":
        first = {"index": 0, "id": "c1", "type": "function"}
        events.append(
            chunk({"tool_calls": [{**first, "function": {"name": "calc_torque", "arguments": RAW[:9]}}]})
        )
        events.append(chunk({"tool_calls": [{"index": 0, "function": {"arguments": RAW[9:]}}]}))
    events.append(chunk({}, {"text": "stop", "tool": "stop", "cut": "length"}[kind]))
    usage = {
        "prompt_tokens": 100,
        "completion_tokens": 7,
        "total_tokens": 107,
        "prompt_tokens_details": {"cached_tokens": 90},
    }
    events.append({**base, "choices": [], "usage": usage})
    return sse(events, None)


STREAMS = {
    "anthropic": anthropic_stream,
    "openai": openai_stream,
    "gemini": gemini_stream,
    "openai_compatible": chat_stream,
}


class Server:
    """Records request bodies and answers with a canned response."""

    def __init__(self, status: int = 200, body: bytes = b"", content_type: str = "text/event-stream") -> None:
        self.status, self.body, self.content_type = status, body, content_type
        self.requests: list[dict[str, Any]] = []
        self.client = httpx2.AsyncClient(transport=httpx2.MockTransport(self._handle))

    def _handle(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(json.loads(request.content))
        return httpx2.Response(
            self.status,
            content=self.body,
            headers={"content-type": self.content_type, "x-should-retry": "false"},
        )


async def run(provider: LLMProvider, messages: list[Message]) -> tuple[str, str, Done]:
    text = thinking = ""
    done = None
    async for event in provider.stream(messages, [TOOL], "Be careful."):
        assert done is None, "Done must be the last event"
        match event:
            case TextDelta():
                text += event.text
            case ThinkingDelta():
                thinking += event.text
            case Done():
                done = event
    assert done is not None
    return text, thinking, done


HELLO = [Message("user", "Size the tilt motor.")]


@pytest.fixture(params=list(PROVIDERS))
def name(request: pytest.FixtureRequest) -> str:
    return request.param


async def test_text(name: str) -> None:
    server = Server(body=STREAMS[name]("text"))
    text, thinking, done = await run(PROVIDERS[name](http_client=server.client), HELLO)
    assert text == done.message.text == "Sizing it."
    assert thinking == "Hmm."
    assert (done.stop, done.message.tool_calls) == ("end", ())
    assert (done.usage.input_tokens, done.usage.cached_tokens, done.usage.output_tokens) == (100, 90, 7)
    sent = json.dumps(server.requests[0])
    assert "Size the tilt motor." in sent and "Be careful." in sent and "Calculates torque." in sent


async def test_tool_call_then_result_with_image(name: str) -> None:
    server = Server(body=STREAMS[name]("tool"))
    provider = PROVIDERS[name](http_client=server.client)
    _, _, done = await run(provider, HELLO)
    assert done.stop == "tool_use"
    assert done.message.tool_calls == (ToolCall("c1", "calc_torque", ARGS),)

    result = ToolResult("c1", "calc_torque", '{"ok": true}', (Image("aW1n", "image/png", "Iso"),))
    await run(provider, [*HELLO, done.message, Message("user", tool_results=(result,))])
    sent = json.dumps(server.requests[1])
    assert "aW1n" in sent and "image/png" in sent and "c1" in sent
    if name != "openai_compatible":  # reasoning must go back unchanged
        assert ("U0lH" if name == "gemini" else "SIG") in sent


async def test_truncated_tool_call_must_not_run(name: str) -> None:
    server = Server(body=STREAMS[name]("cut"))
    _, _, done = await run(PROVIDERS[name](http_client=server.client), HELLO)
    assert done.stop == "max_tokens"


async def test_history_from_another_provider(name: str) -> None:
    """Switching model mid-project rebuilds the turn without the other provider's native items."""
    other = next(n for n in STREAMS if n != name)
    _, _, done = await run(PROVIDERS[other](http_client=Server(body=STREAMS[other]("tool")).client), HELLO)
    server = Server(body=STREAMS[name]("text"))
    history = [
        *HELLO,
        done.message,
        Message("user", tool_results=(ToolResult("c1", "calc_torque", "4 N*m"),)),
    ]
    await run(PROVIDERS[name](http_client=server.client), history)
    sent = json.dumps(server.requests[0])
    assert "calc_torque" in sent and "4 N*m" in sent and "SIG" not in sent


async def test_vision_fallback(name: str) -> None:
    server = Server(body=STREAMS[name]("text"))
    provider = PROVIDERS[name](http_client=server.client, vision=False)
    assert not provider.capabilities().vision
    result = ToolResult("c1", "calc_torque", '{"bbox": 1}', (Image("aW1n", "image/png", "Iso view"),))
    call = Message("assistant", tool_calls=(ToolCall("c1", "calc_torque", ARGS),))
    await run(provider, [*HELLO, call, Message("user", tool_results=(result,))])
    sent = json.dumps(server.requests[0])
    assert "aW1n" not in sent and "Iso view" in sent and "bbox" in sent


@pytest.mark.parametrize(
    ("status", "message", "kind"),
    [
        (401, "bad key", "auth"),
        (400, "nope", "bad_request"),
        (400, "prompt is too long", "context_overflow"),
        (429, "slow down", "rate_limit"),
        (500, "oops", "server"),
    ],
)
async def test_http_errors(name: str, status: int, message: str, kind: str) -> None:
    body = {"error": {"type": "x", "message": message, "code": "x", "status": "X"}}
    server = Server(status, json.dumps(body).encode(), "application/json")
    with pytest.raises(ProviderError) as caught:
        await run(PROVIDERS[name](http_client=server.client), HELLO)
    assert caught.value.kind == kind
    assert message in caught.value.message
    assert "test-key" not in caught.value.message


async def test_connection_error_and_early_end(name: str) -> None:
    def refuse(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("refused", request=request)

    client = httpx2.AsyncClient(transport=httpx2.MockTransport(refuse))
    with pytest.raises(ProviderError) as caught:
        await run(PROVIDERS[name](http_client=client), HELLO)
    assert caught.value.kind == "connection"

    if name != "anthropic":
        half = STREAMS[name]("text")[: len(STREAMS[name]("text")) // 3].rsplit(b"\n\n", 1)[0] + b"\n\n"
        with pytest.raises(ProviderError, match="ended early"):
            await run(PROVIDERS[name](http_client=Server(body=half).client), HELLO)
