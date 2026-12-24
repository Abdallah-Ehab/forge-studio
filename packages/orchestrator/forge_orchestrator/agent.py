"""The built-in agent: one conversation about one project.

It reaches Forge only through an in-process MCP client, exactly as an external agent would.
"""

import asyncio
import json
import logging
import time
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field

import mcp.types as mt
from fastmcp import Client, FastMCP
from forge_core.event_types import AgentMessage, AgentThinkingSummary, ErrorInfo, UserMessage
from forge_core.schemas import Decision, PartVariants, Question, Stage
from forge_core.store import ProjectStore
from pydantic import BaseModel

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
    same_model,
)

log = logging.getLogger(__name__)

ProviderFactory = Callable[[str, str | None], LLMProvider]
"""(role, the project's own choice of model) -> provider. Raises NoModelConfigured when the user has set up
none, and another ProviderError when their setup is broken."""

APPROVAL_TOOL = "workflow_request_approval"
_USELESS = {
    "circuit": ("cad_", "assembly_", "mjsim_", "print_", "fasten_", "case_", "actuator_", "mechanism_"),
    "mechanical": (
        "circuit_",
        "spice_",
        "bench_",
        "firmware_",
        "board_",
        "kicad_",
        "actuator_",
        "mechanism_",
    ),
}  # fmt: skip
"""Tools that a small kind of project has no use for. Each one that is left out makes every step cheaper."""
HIDDEN_TOOLS = {
    "project_create",  # this agent works on one existing project
    "project_list",
    "decision_wait",  # the service wakes it after a decision
    "question_wait",  # and after an answer
    "message_list",  # messages are its input already
}
MAX_RESULT_CHARS = 60_000
CHUNK_INTERVAL_S = 0.15
MAX_RETRY_AFTER_S = 60.0

# Playbook pages for each stage. AWAITING_APPROVAL has none: the agent is paused.
STAGE_PAGES: dict[str, tuple[str, ...]] = {
    Stage.INTAKE: ("concept",),
    Stage.REQUIREMENTS: ("concept",),
    Stage.CONCEPT: ("concept",),
    Stage.ELECTRONICS_DESIGN: ("electronics", "debugging"),
    Stage.ELECTRONICS_SIM: ("electronics", "debugging"),
    Stage.ACTUATION_SELECTION: ("actuation",),
    Stage.MECH_DESIGN: ("mechanical", "debugging"),
    Stage.MECH_SIM: ("mechanical", "debugging"),
    Stage.OUTPUTS: ("outputs",),
}

BUILT_IN_NOTES = """
## Working inside Forge

You are the built-in agent of the Forge app, working on one project. Tools already know the project, so they
take no project_id. The user sees your messages, every tool call and the live design next to this chat.
Write to them briefly and in plain language. To ask a question, ask it and end your turn; the answer arrives
as the next message. For a choice between options, ask with question_ask, then also end your turn. Your turn
ends by itself once an approval request succeeds, and the decision arrives as the next message. So skip the
steps for waiting above: you have no decision_wait or question_wait tool.
"""


@dataclass(frozen=True)
class Limits:
    max_steps: int = 150  # model calls per user message or decision
    max_continues: int = 3  # consecutive answers cut off by the output limit
    attempts: int = 3
    retry_delay_s: float = 2.0


@dataclass
class _Pending:
    """The next user turn, collected until the model is called."""

    results: list[ToolResult] = field(default_factory=list)
    texts: list[str] = field(default_factory=list)

    def take(self) -> Message:
        message = Message("user", "\n\n".join(self.texts), tool_results=tuple(self.results))
        self.results, self.texts = [], []
        return message

    def __bool__(self) -> bool:
        return bool(self.results or self.texts)


class _Speaker:
    """Streams one message to the event log in chunks, so a long answer isn't one event per token."""

    def __init__(self, session: "AgentSession") -> None:
        self._session = session
        self._id = uuid.uuid4().hex
        self._buffer = ""
        self._said_something = False
        self._last = time.monotonic()

    async def add(self, text: str) -> None:
        self._buffer += text
        if time.monotonic() - self._last >= CHUNK_INTERVAL_S:
            await self._flush(final=False)

    async def finish(self) -> None:
        if self._buffer or self._said_something:
            await self._flush(final=True)

    async def _flush(self, final: bool) -> None:
        text, self._buffer = self._buffer, ""
        self._said_something, self._last = True, time.monotonic()
        await self._session.emit("agent.message", AgentMessage(text=text, message_id=self._id, final=final))


def describe_decision(decision: Decision) -> str:
    text = f"The user's decision on gate {decision.gate}: {decision.decision}."
    if decision.option_id:
        text += f" Chosen option: {decision.option_id}."
    if decision.feedback:
        text += f"\nTheir feedback: {decision.feedback}"
    if decision.decision == "reject":
        text += "\nThe same stages are open again. Revise the design and submit a new proposal."
    return text


def describe_choice(offer: PartVariants) -> str:
    picked = next((v for v in offer.variants if v.id == offer.picked_id), None)
    if picked:
        text = f"The user picked version {picked.id} ({picked.title}) of part {offer.part_id}. "
        text += "The part is already changed to it, so check it again and go on. This is no gate approval."
    else:
        text = f"The user wants none of the versions of part {offer.part_id} that you offered."
    return f"{text}\nTheir comment: {offer.comment}" if offer.comment else text


def describe_message(message: UserMessage) -> str:
    if not (spot := message.spot):
        return message.text
    which = f", instance {spot.instance_id}" if spot.instance_id else ""
    return (
        f"{message.text}\n\nThe user points at this place on {spot.part_name} (part {spot.part_id}{which}): "
        f"{spot.description}.\n{spot.model_dump_json(exclude_none=True)}"
    )


def describe_answer(question: Question) -> str:
    text = f"The user answered your question {question.id}, {question.text!r}."
    if answer := question.answer:
        if answer.option_id:
            title = next(o.title for o in question.options if o.id == answer.option_id)
            text += f" Chosen option: {answer.option_id} ({title})."
        if answer.text:
            text += f"\nTheir own words: {answer.text}"
    return text + "\nThis approves no gate."


class AgentSession:
    """Call `post` with new input at any time, and `run` to work until the agent has to wait."""

    def __init__(
        self,
        store: ProjectStore,
        server: FastMCP,
        providers: ProviderFactory,
        limits: Limits | None = None,
    ) -> None:
        self.store = store
        self.limits = limits or Limits()
        self._client: Client = Client(server)
        self._providers = providers
        self._history: list[Message] = []
        self._pending = _Pending()
        self._inbox: list[str] = []
        self._latest: list[str] = []  # the input being worked on, kept if the conversation is dropped
        self._pages_given: set[str] = set()
        self._stand_in: str | None = None  # the model answering in place of the configured one

    def post(self, text: str) -> None:
        """Queue input from the user. A running agent sees it before its next step."""
        self._inbox.append(text)

    @property
    def has_input(self) -> bool:
        return bool(self._inbox)

    async def emit(self, event_type: str, data: BaseModel) -> None:
        await asyncio.to_thread(self.store.events.append, event_type, data, "agent")

    async def _fail(self, code: str, message: str) -> None:
        await self.emit("error", ErrorInfo(code=code, message=message))

    async def run(self) -> None:
        """Work until the model ends its turn, a gate is waiting, or something fails.

        Failures are reported as `error` events. The conversation is kept, so the user can say "continue".
        """
        # Closing the client on cancellation also cancels a tool that is still running.
        async with self._client as client:
            try:
                await self._loop(client)
            except ProviderError as exc:
                await self._fail(f"Provider.{exc.kind}", exc.message)
        # The client swallows a cancellation that comes while it's closing.
        if (task := asyncio.current_task()) and task.cancelling():
            raise asyncio.CancelledError

    async def _loop(self, client: Client) -> None:
        tools, bound = await self._tools(client)
        system = await self._read(client, "forge://playbook/overview") + BUILT_IN_NOTES
        continues = 0
        overflowed = False
        for _ in range(self.limits.max_steps):
            project = json.loads(await self._read(client, f"forge://projects/{self.store.id}"))
            await self._add_playbook(client, project["stage"])
            if self._inbox:
                self._latest, self._inbox = self._inbox, []
                self._pending.texts += self._latest
            if self._pending:
                self._history.append(self._pending.take())
            role = "routine" if project["stage"] == Stage.OUTPUTS else "design"
            provider = self._providers(role, project.get("llm_config"))
            if not provider.capabilities().tool_use:
                raise ProviderError("config", "This model can't call tools, so it can't drive Forge")
            try:
                done = await self._ask(provider, tools, system)
            except ProviderError as exc:
                if exc.kind != "context_overflow" or overflowed:
                    raise
                overflowed = True
                self._start_over()
                continue
            overflowed = False

            if done.stop == "refusal":
                # Leave the refused turn out, or every later request would carry it.
                await self._fail("Provider.refusal", "The model declined to continue with this request.")
                return
            calls = done.message.tool_calls
            # Every call needs an answer or the provider rejects all later requests. So answer them first, and
            # replace each answer when its call has run: a crash anywhere below leaves a valid conversation.
            reason = "No result: Forge was interrupted. The call may or may not have run."
            results = [ToolResult(c.id, c.name, reason, is_error=True) for c in calls]
            self._history.append(done.message)
            self._pending.results = results
            await self._report_model(provider.model, done.model)
            if done.stop == "max_tokens":
                # Arguments may be cut off, so none of these calls may run. Each still needs an answer.
                reason = "Not run: your output was cut off at the token limit. Use smaller steps."
                results[:] = [ToolResult(c.id, c.name, reason, is_error=True) for c in calls]
                if not calls:
                    self._pending.texts.append("Your message was cut off at the token limit. Continue.")
                continues += 1
                if continues > self.limits.max_continues:
                    raise ProviderError("bad_request", "The model keeps hitting its output limit")
                continue
            continues = 0
            if not calls:
                if self._inbox:
                    continue  # the user wrote something in the meantime
                return
            waiting = False
            for i, call in enumerate(calls):  # in order: later calls often depend on earlier ones
                if waiting:
                    text = "Not run: the project is waiting for the user's decision."
                    results[i] = ToolResult(call.id, call.name, text, is_error=True)
                    continue
                results[i] = await self._call(client, call, bound)
                waiting = call.name == APPROVAL_TOOL and not results[i].is_error
            if waiting and not self._inbox:
                return  # the decision arrives through `post`
        await self._fail(
            "StepLimit", f"Paused after {self.limits.max_steps} steps. Send a message to continue."
        )

    async def _ask(self, provider: LLMProvider, tools: Sequence[ToolDef], system: str) -> Done:
        for attempt in range(1, self.limits.attempts + 1):
            speaker, thinking, delay = _Speaker(self), "", 0.0
            try:
                async for event in provider.stream(self._history, tools, system):
                    if isinstance(event, ThinkingDelta):
                        thinking += event.text
                        continue
                    if thinking.strip():
                        await self.emit("agent.thinking_summary", AgentThinkingSummary(text=thinking))
                    thinking = ""
                    if isinstance(event, TextDelta):
                        await speaker.add(event.text)
                    else:
                        return event
                raise ProviderError("connection", "The model's answer ended early")
            except ProviderError as exc:
                if not exc.retryable or attempt == self.limits.attempts:
                    raise
                log.warning("model call failed (%s), retrying", exc.kind)
                asked = min(exc.retry_after_s or 0, MAX_RETRY_AFTER_S)
                delay = max(asked, self.limits.retry_delay_s * 2 ** (attempt - 1))
            finally:
                await speaker.finish()
            await asyncio.sleep(delay)
        raise AssertionError("unreachable")

    async def _report_model(self, configured: str, answered: str | None) -> None:
        """Say so in the activity feed when another model answers than the configured one."""
        stand_in = answered if answered and not same_model(configured, answered) else None
        if stand_in and stand_in != self._stand_in:
            text = f"[Forge] {stand_in} is answering instead of the configured model, {configured}."
            await self.emit("agent.message", AgentMessage(text=text, message_id=uuid.uuid4().hex))
        self._stand_in = stand_in

    def _start_over(self) -> None:
        """The conversation no longer fits. The design is on disk, so a fresh one can pick it up."""
        self._history.clear()
        self._pages_given.clear()
        self._pending = _Pending(
            texts=[
                "The earlier conversation was too long and has been dropped. Everything designed so far is "
                "saved in the project. Read the project status, requirements and current design with the "
                "tools, then continue from where the project stands. The latest input was:",
                *self._latest,
            ]
        )

    # --- MCP ---

    async def _tools(self, client: Client) -> tuple[list[ToolDef], set[str]]:
        """Tool definitions without project_id, and the names of the tools that need it added back."""
        definitions, bound = [], set()
        useless = _USELESS.get(self.store.load_project().kind, ())
        for tool in await client.list_tools():
            if tool.name in HIDDEN_TOOLS or tool.name.startswith(useless):
                continue
            schema = dict(tool.inputSchema)
            if "project_id" in schema.get("properties", {}):
                bound.add(tool.name)
                schema["properties"] = {k: v for k, v in schema["properties"].items() if k != "project_id"}
                schema["required"] = [name for name in schema.get("required", []) if name != "project_id"]
            definitions.append(ToolDef(tool.name, tool.description or "", schema))
        return definitions, bound

    async def _read(self, client: Client, uri: str) -> str:
        content = (await client.read_resource(uri))[0]
        assert isinstance(content, mt.TextResourceContents)
        return content.text

    async def _add_playbook(self, client: Client, stage: str) -> None:
        """Give the agent the pages for the stage it has reached, once."""
        for page in STAGE_PAGES.get(stage, ()):
            if page not in self._pages_given:
                text = await self._read(client, f"forge://playbook/{page}")
                self._pages_given.add(page)
                self._pending.texts.insert(0, f"<playbook page={page!r}>\n{text}\n</playbook>")

    async def _call(self, client: Client, call: ToolCall, bound: set[str]) -> ToolResult:
        if call.error:
            return ToolResult(call.id, call.name, f"Not run: {call.error}", is_error=True)
        args = {**call.arguments, "project_id": self.store.id} if call.name in bound else call.arguments
        if call.name in HIDDEN_TOOLS:
            return ToolResult(call.id, call.name, "Not run: this tool is not available here.", is_error=True)
        try:
            result = await client.call_tool(call.name, args, raise_on_error=False)
        except Exception as exc:  # a protocol error, such as a tool name the model made up
            return ToolResult(call.id, call.name, f"Not run: {exc}", is_error=True)
        texts, images = [], []
        for block in result.content:
            if isinstance(block, mt.TextContent):
                texts.append(block.text)
            elif isinstance(block, mt.ImageContent):
                images.append(Image(block.data, block.mimeType, texts[-1] if len(texts) > 1 else ""))
        text = "\n".join(texts)
        if len(text) > MAX_RESULT_CHARS:
            text = f"{text[:MAX_RESULT_CHARS]}\n[Cut off: the full result has {len(text)} characters.]"
        return ToolResult(call.id, call.name, text, tuple(images), result.is_error)
