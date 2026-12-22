"""A scripted stand-in for a model, for tests and offline demos."""

from collections.abc import AsyncIterator, Callable, Iterable, Sequence
from typing import Any

from forge_orchestrator.llm import (
    Done,
    LLMEvent,
    Message,
    ProviderCaps,
    StopReason,
    TextDelta,
    ToolCall,
    ToolDef,
)

Turn = Done | Exception
Step = Turn | Callable[[Sequence[Message]], Turn]


def say(text: str = "", *calls: tuple[str, dict[str, Any]], stop: StopReason | None = None) -> Done:
    """One scripted answer: some text and any number of (tool name, arguments)."""
    made = tuple(ToolCall(f"call_{i}", name, args) for i, (name, args) in enumerate(calls))
    return Done(Message("assistant", text, tool_calls=made), stop or ("tool_use" if made else "end"))


class ScriptedProvider:
    """Plays its steps in order. A step can be a function of the conversation so far."""

    def __init__(self, steps: Iterable[Step], vision: bool = True) -> None:
        self.model = "scripted"
        self._steps = iter(steps)
        self._caps = ProviderCaps(vision=vision)
        self.seen: list[list[Message]] = []
        self.tools: Sequence[ToolDef] = ()
        self.system = ""

    def capabilities(self) -> ProviderCaps:
        return self._caps

    async def stream(
        self, messages: Sequence[Message], tools: Sequence[ToolDef], system: str, **opts: Any
    ) -> AsyncIterator[LLMEvent]:
        self.seen.append(list(messages))
        self.tools, self.system = tools, system
        step = next(self._steps, None)
        if step is None:
            raise AssertionError("the script has no more steps")
        turn = step(messages) if callable(step) else step
        if isinstance(turn, Exception):
            raise turn
        if turn.message.text:
            yield TextDelta(turn.message.text)
        yield turn
