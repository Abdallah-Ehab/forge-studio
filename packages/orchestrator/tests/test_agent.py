"""The agent loop, driven by event-log messages and decisions, with a scripted model."""

import asyncio
import json
import time
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from fastmcp import Client
from forge_core import questions, workflow
from forge_core.schemas import Circuit, Gate
from forge_core.store import ProjectStore, Workspace
from forge_core.units import q
from forge_electronics.circuit import add_component
from forge_electronics.reference import wire
from forge_mcp import build_server
from forge_orchestrator import AgentSession, Limits, serve, service
from forge_orchestrator.config import config_path
from forge_orchestrator.fake import ScriptedProvider, Step, say
from forge_orchestrator.llm import LLMProvider, ProviderError
from forge_tools import ToolContext, all_tools, call_tool
from forge_tools.assess import ASSESS_REQUEST

FAST = Limits(retry_delay_s=0)
PROPOSAL = {
    "title": "Concepts",
    "options": [{"id": "a", "title": "Servo"}, {"id": "b", "title": "Stepper"}],
    "recommended_option_id": "a",
}


@pytest.fixture
def workspace(tmp_path: Path) -> Workspace:
    return Workspace(tmp_path / "projects")


@pytest.fixture
def store(workspace: Workspace) -> ProjectStore:
    return workspace.create("Pan tilt")


@asynccontextmanager
async def running(
    workspace: Workspace, provider: LLMProvider | ProviderError, limits: Limits = FAST
) -> AsyncIterator[None]:
    def factory(role: str, choice: str | None) -> LLMProvider:
        if isinstance(provider, ProviderError):
            raise provider
        return provider

    all_tools()  # if a tool module is broken, fail here and not by waiting for an agent that never starts
    task = asyncio.create_task(serve(workspace, providers=factory, limits=limits))
    try:
        yield
        assert not task.done()
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


def events(store: ProjectStore, *types: str) -> list[dict[str, Any]]:
    return [e.data for e in store.events.read() if e.type in types]


def states(store: ProjectStore) -> list[str]:
    return [data["state"] for data in events(store, "agent.status")]


async def until(condition: Callable[[], Any]) -> None:
    async with asyncio.timeout(10):
        while not condition():
            await asyncio.sleep(0.02)


async def chat(store: ProjectStore, text: str) -> None:
    """Send a message and wait for the agent to finish with it."""
    await until(lambda: states(store))
    before = states(store).count("idle")
    store.events.append("user.message", {"text": text}, "user")
    await until(lambda: states(store).count("idle") > before)


def propose(workspace: Workspace, store: ProjectStore) -> str:
    """What an agent of the user's own does: submit a proposal."""
    made = call_tool("proposal_create", PROPOSAL, ToolContext(workspace, store.id))
    asked = {"proposal_id": made["proposal"]["id"]}
    call_tool("workflow_request_approval", asked, ToolContext(workspace, store.id))
    return asked["proposal_id"]


def request_approval(messages: Any) -> Any:
    proposal = json.loads(messages[-1].tool_results[0].text)["proposal"]
    return say("Please review.", ("workflow_request_approval", {"proposal_id": proposal["id"]}))


async def test_emits_agent_events_and_hides_project_id(workspace: Workspace, store: ProjectStore) -> None:
    model = ScriptedProvider([say("Looking.", ("project_get_status", {})), say("You have no requirements.")])
    async with running(workspace, model):
        await chat(store, "Where are we?")
    assert states(store) == ["idle", "running", "idle", "stopped"]
    assert [m["text"] for m in events(store, "agent.message")] == ["Looking.", "You have no requirements."]
    call, result = events(store, "agent.tool_call", "agent.tool_result")
    assert call["name"] == "project_get_status" and result["ok"]
    assert {e.actor for e in store.events.read() if e.type.startswith("agent.")} == {"agent"}

    names = {tool.name for tool in model.tools}
    assert "requirements_set" in names and not names & {"project_create", "decision_wait"}
    assert not [t.name for t in model.tools if "project_id" in t.input_schema["properties"]]
    assert "Forge process" in model.system
    assert "Where are we?" in model.seen[0][-1].text and "<playbook page='concept'>" in model.seen[0][-1].text


async def test_pauses_at_gate_then_resumes_on_reject_and_approve(
    workspace: Workspace, store: ProjectStore
) -> None:
    steps: list[Step] = [
        say("", ("proposal_create", PROPOSAL)),
        request_approval,
        say("I'll add a cheaper one.", ("proposal_create", PROPOSAL)),
        request_approval,
        say("On to the electronics."),
    ]
    model = ScriptedProvider(steps)

    async def decide(decision: Any, feedback: str | None = None) -> None:
        proposal = store.load_project().pending_proposal_id
        assert proposal
        before = states(store).count("idle")
        await asyncio.to_thread(workflow.decide, store, Gate.G1, decision, proposal, feedback=feedback)
        await until(lambda: states(store).count("idle") > before)

    async with running(workspace, model):
        await chat(store, "Design a pan-tilt mount")
        assert store.load_project().pending_gate == Gate.G1
        await asyncio.sleep(0.3)
        assert len(model.seen) == 2, "the model must not be called while the gate is pending"

        await decide("reject", "Too expensive")
        assert "Too expensive" in model.seen[2][-1].text
        assert model.seen[2][-1].tool_results[0].name == "workflow_request_approval"
        assert store.load_project().pending_gate == Gate.G1

        await decide("approve")
    assert store.load_project().approved_gates.keys() == {Gate.G1}
    last = model.seen[4][-1].text
    assert "approve" in last and "Chosen option: a" in last
    assert "<playbook page='electronics'>" in last and "<playbook page='debugging'>" in last


async def test_an_answer_to_a_question_wakes_the_agent(workspace: Workspace, store: ProjectStore) -> None:
    options = [{"id": "s", "title": "Small printer"}, {"id": "l", "title": "Large printer"}]
    ask = {"text": "Which printer?", "options": options}
    model = ScriptedProvider([say("", ("question_ask", ask)), say("Tell me."), say("Thanks.")])
    async with running(workspace, model):
        await chat(store, "Print it")
        before = states(store).count("idle")
        question = store.list_questions()[0]
        await asyncio.to_thread(questions.answer, store, question.id, "l", "The one at school")
        await until(lambda: states(store).count("idle") > before)
    text = model.seen[2][-1].text
    assert "Chosen option: l (Large printer)" in text and "The one at school" in text
    assert "question_wait" not in {tool.name for tool in model.tools}


async def test_a_message_about_a_spot_says_where_it_is(workspace: Workspace, store: ProjectStore) -> None:
    spot = {
        "part_id": "lid", "instance_id": "lid-1", "part_name": "Lid", "kind": "flat", "normal": [0, 0, 1],
        "description": "flat face, 3 mm of material behind it", "point": {"value": [1, 2, 3], "unit": "mm"},
    }  # fmt: skip
    model = ScriptedProvider([say("Done.")])
    async with running(workspace, model):
        await until(lambda: states(store))
        store.events.append("user.message", {"text": "Thicker here", "spot": spot}, "user")
        await until(lambda: states(store).count("idle") > 1)
    text = model.seen[0][-1].text
    assert "Thicker here" in text and "on Lid (part lid, instance lid-1): flat face, 3 mm" in text
    assert "message_list" not in {tool.name for tool in model.tools}


async def test_calls_after_an_approval_request_do_not_run(workspace: Workspace, store: ProjectStore) -> None:
    def both(messages: Any) -> Any:
        request = request_approval(messages).message.tool_calls[0]
        return say("", (request.name, request.arguments), ("project_get_status", {}))

    async with running(workspace, ScriptedProvider([say("", ("proposal_create", PROPOSAL)), both])):
        await chat(store, "go")
    names = [c["name"] for c in events(store, "agent.tool_call")]
    assert names == ["proposal_create", "workflow_request_approval"]


async def test_leaves_projects_of_external_agents_alone(workspace: Workspace, store: ProjectStore) -> None:
    model = ScriptedProvider([])
    async with running(workspace, model):
        await until(lambda: states(store))
        proposal_id = await asyncio.to_thread(propose, workspace, store)
        await asyncio.to_thread(workflow.decide, store, Gate.G1, "approve", proposal_id)
        await asyncio.sleep(0.5)
    assert model.seen == [] and "running" not in states(store)


async def test_retries_then_reports_provider_errors(workspace: Workspace, store: ProjectStore) -> None:
    busy = ProviderError("server", "overloaded")
    denied = ProviderError("auth", "bad key")
    async with running(workspace, ScriptedProvider([busy, busy, say("Hi."), denied, say("Back.")])):
        await chat(store, "hello")
        assert not events(store, "error")
        await chat(store, "again")
        assert events(store, "error") == [
            {"code": "Provider.auth", "message": "bad key", "details": {}, "call_id": None}
        ]
        await chat(store, "and now?")
    assert events(store, "agent.message")[-1]["text"] == "Back."


async def test_cut_off_calls_and_bad_calls_are_answered_not_run(
    workspace: Workspace, store: ProjectStore
) -> None:
    model = ScriptedProvider(
        [
            say("", ("requirements_set", {"requirements": []}), stop="max_tokens"),
            say("", ("made_up_tool", {}), ("requirements_set", {"requirements": 3})),
            say("Sorry."),
        ]
    )
    async with running(workspace, model):
        await chat(store, "go")
    assert "cut off" in model.seen[1][-1].tool_results[0].text
    unknown, invalid = model.seen[2][-1].tool_results
    assert unknown.is_error and "made_up_tool" in unknown.text
    assert invalid.is_error and "ValidationFailed" in invalid.text
    assert len(events(store, "agent.tool_call")) == 1


async def test_output_limit_gives_up_but_the_conversation_stays_valid(
    workspace: Workspace, store: ProjectStore
) -> None:
    cut = say("", ("project_get_status", {}), stop="max_tokens")
    model = ScriptedProvider([cut, cut, say("Better.")])
    async with running(workspace, model, Limits(max_continues=1)):
        await chat(store, "go")
        assert "output limit" in events(store, "error")[0]["message"]
        await chat(store, "continue")
    assert model.seen[2][-1].tool_results, "every tool call needs an answer"


async def test_context_overflow_starts_a_fresh_conversation(
    workspace: Workspace, store: ProjectStore
) -> None:
    overflow = ProviderError("context_overflow", "too long")
    model = ScriptedProvider([say("One."), overflow, say("Two.")])
    async with running(workspace, model):
        await chat(store, "first")
        await chat(store, "second")
    assert len(model.seen[1]) == 3 and len(model.seen[2]) == 1
    assert "has been dropped" in model.seen[2][0].text and "second" in model.seen[2][0].text
    assert "<playbook" in model.seen[2][0].text


async def test_step_limit_and_refusal(workspace: Workspace, store: ProjectStore) -> None:
    status = ("project_get_status", {})
    model = ScriptedProvider([say("", status), say("", status), say("No.", stop="refusal"), say("Fine.")])
    async with running(workspace, model, Limits(max_steps=2)):
        await chat(store, "loop")
        await chat(store, "refuse")
        await chat(store, "ok?")
    assert [e["code"] for e in events(store, "error")] == ["StepLimit", "Provider.refusal"]
    assert not any(m.text == "No." for m in model.seen[-1])
    for earlier, later in zip(model.seen, model.seen[1:], strict=False):
        assert later[: len(earlier)] == earlier, "history must only grow"


async def test_message_during_a_run_is_seen_at_the_next_step(
    workspace: Workspace, store: ProjectStore
) -> None:
    def interrupt(messages: Any) -> Any:
        store.events.append("user.message", {"text": "Actually, 12 V."}, "user")
        return say("Working.")

    # The first answer ends the turn, but the new message arrives before or just after it does.
    model = ScriptedProvider([interrupt, say("12 V it is.")])
    async with running(workspace, model):
        await until(lambda: states(store))
        store.events.append("user.message", {"text": "go"}, "user")
        await until(lambda: len(model.seen) == 2)
        await until(lambda: states(store)[-1] == "idle")
    assert "Actually, 12 V." in model.seen[1][-1].text


async def test_stays_out_of_the_way_without_a_model(workspace: Workspace, monkeypatch: Any) -> None:
    """The user's own agent designs over MCP. The New project form sends the description as a message."""
    model = ScriptedProvider([say("Hello.")])

    def provider(config: Any) -> LLMProvider:
        return model

    monkeypatch.setattr(service, "create_provider", provider)
    path = config_path()
    assert not path.exists()

    task = asyncio.create_task(serve(workspace, limits=FAST))
    try:
        store = await asyncio.to_thread(workspace.create, "Slider")
        store.events.append("user.message", {"text": "A camera slider"}, "user")
        async with Client(build_server(workspace)) as agent:
            own = {"project_id": store.id}
            made = await agent.call_tool("proposal_create", own | PROPOSAL)
            proposal_id = (made.structured_content or {})["proposal"]["id"]
            await agent.call_tool("workflow_request_approval", own | {"proposal_id": proposal_id})
            waiting = asyncio.create_task(agent.call_tool("decision_wait", own))
            await asyncio.sleep(0.3)
            assert not waiting.done()
            await asyncio.to_thread(workflow.decide, store, Gate.G1, "approve", proposal_id, "a")
            answer = (await waiting).structured_content or {}
            assert not answer["waiting"] and answer["decision"]["option_id"] == "a"
            part = {"ref": "R1", "part_id": "resistor-generic", "value": {"value": 1, "unit": "kohm"}}
            await agent.call_tool("circuit_add_component", own | part)  # the next stage is open
        await asyncio.sleep(1.2)  # longer than it takes to discover a project and follow its events
        assert [e.type for e in store.events.read() if e.type in ("agent.status", "error")] == []

        # A model added later works from the next message on, without a restart.
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("default: x\nmodels: {x: {provider: openai_compatible, model: m}}")
        store.events.append("user.message", {"text": "hi"}, "user")
        await until(lambda: states(store)[-1:] == ["idle"])
        assert [m["text"] for m in events(store, "agent.message")] == ["Hello."]
        assert "camera slider" not in model.seen[0][-1].text

        path.unlink()
        store.events.append("user.message", {"text": "still there?"}, "user")
        await until(lambda: states(store)[-1] == "stopped")
        assert events(store, "error") == []
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def test_a_broken_model_setup_shows_its_error(workspace: Workspace, store: ProjectStore) -> None:
    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("default: missing\nmodels: {}")
    task = asyncio.create_task(serve(workspace, limits=FAST))
    try:
        await asyncio.sleep(0.3)
        store.events.append("user.message", {"text": "hi"}, "user")
        await until(lambda: events(store, "error"))
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    assert "no model named 'missing'" in events(store, "error")[0]["message"]


async def test_leaves_an_external_agents_project_alone_after_a_restart(
    workspace: Workspace, store: ProjectStore
) -> None:
    """A message that no built-in agent answered doesn't make the project its own."""
    store.events.append("user.message", {"text": "A camera slider"}, "user")
    model = ScriptedProvider([])
    async with running(workspace, model):
        await until(lambda: states(store))
        proposal = await asyncio.to_thread(propose, workspace, store)
        await asyncio.to_thread(workflow.decide, store, Gate.G1, "approve", proposal, "a")
        await asyncio.sleep(0.5)
    assert model.seen == [] and "running" not in states(store)


async def test_restart_corrects_a_stale_status_and_ignores_old_messages(
    workspace: Workspace, store: ProjectStore
) -> None:
    store.events.append("user.message", {"text": "old"}, "user")
    store.events.append("agent.status", {"state": "running"}, "agent")
    model = ScriptedProvider([])
    async with running(workspace, model):
        await until(lambda: states(store)[-1] == "idle")
        await asyncio.sleep(0.2)
    assert model.seen == []
    assert states(store) == ["running", "idle", "stopped"]


async def test_new_project_is_picked_up_while_running(workspace: Workspace) -> None:
    async with running(workspace, ScriptedProvider([say("Hello.")])):
        await asyncio.sleep(0.1)
        store = await asyncio.to_thread(workspace.create, "Later")
        store.events.append("user.message", {"text": "hi"}, "user")
        await until(lambda: events(store, "agent.message"))


async def test_a_project_is_left_alone_until_it_is_made(workspace: Workspace) -> None:
    import threading

    halfway, go_on = threading.Event(), threading.Event()

    def fill(store: ProjectStore, project: Any) -> list[Any]:
        store.events.append("project.created", project, "user")
        halfway.set()
        assert go_on.wait(10)
        return []

    async with running(workspace, ScriptedProvider([])):
        making = asyncio.create_task(asyncio.to_thread(workspace.create, "Copy", fill=fill))
        await until(halfway.is_set)
        await asyncio.sleep(0.8)  # longer than it takes to discover a project
        half = ProjectStore(workspace.root / "copy")
        early = states(half)
        go_on.set()
        store = await making
        await until(lambda: states(store))
    assert early == []


async def test_shutdown_cancels_a_running_tool(
    workspace: Workspace, store: ProjectStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    import threading

    from forge_mcp import RegistryBackend

    started, stopped = threading.Event(), threading.Event()

    def slow(self: Any, name: str, args: Any, *, cancel: threading.Event, **_: Any) -> dict[str, Any]:
        started.set()
        if cancel.wait(5):
            stopped.set()
        return {}

    monkeypatch.setattr(RegistryBackend, "call_tool", slow)
    async with running(workspace, ScriptedProvider([say("", ("project_get_status", {}))])):
        await until(lambda: states(store))
        store.events.append("user.message", {"text": "hi"}, "user")
        await until(started.is_set)
    assert await asyncio.to_thread(stopped.wait, 2)
    assert states(store)[-1] == "stopped"


async def test_says_when_another_model_answers(workspace: Workspace, store: ProjectStore) -> None:
    def by(model: str, text: str) -> Any:
        return replace(say(text), model=model)

    steps = [by("other", "A"), by("other", "B"), by("scripted-2026-01-31", "C"), by("other", "D")]
    async with running(workspace, ScriptedProvider(steps)):
        for text in "abcd":
            await chat(store, text)
    note = "[Forge] other is answering instead of the configured model, scripted."
    # Once per change, not once per answer.
    assert [m["text"] for m in events(store, "agent.message")] == ["A", note, "B", "C", "D", note]


@pytest.mark.parametrize("crash_at", ["report", "first tool", "second tool"])
async def test_crash_halfway_leaves_every_call_answered(
    workspace: Workspace, store: ProjectStore, monkeypatch: pytest.MonkeyPatch, crash_at: str
) -> None:
    status = ("project_get_status", {})
    model = ScriptedProvider([replace(say("", status, status), model="other"), say("Recovered.")])
    real_call, real_emit = AgentSession._call, AgentSession.emit
    calls = 0

    async def call(self: AgentSession, *args: Any) -> Any:
        nonlocal calls
        calls += 1
        if crash_at == ("first tool", "second tool")[min(calls, 2) - 1]:
            raise OSError("disk full")
        return await real_call(self, *args)

    async def emit(self: AgentSession, event_type: str, data: Any) -> None:
        if crash_at == "report" and "[Forge]" in getattr(data, "text", ""):
            raise OSError("disk full")
        await real_emit(self, event_type, data)

    monkeypatch.setattr(AgentSession, "_call", call)
    monkeypatch.setattr(AgentSession, "emit", emit)
    async with running(workspace, model):
        await chat(store, "go")
        assert events(store, "error")[0]["code"] == "InternalError"
        await chat(store, "continue")
    asked, answered = model.seen[1][-2:]
    assert [r.call_id for r in answered.tool_results] == [c.id for c in asked.tool_calls]
    interrupted = [r.is_error and "interrupted" in r.text for r in answered.tool_results]
    assert interrupted == [crash_at != "second tool", True]
    assert "continue" in answered.text


async def test_waits_as_long_as_the_provider_asks(workspace: Workspace, store: ProjectStore) -> None:
    busy = ProviderError("rate_limit", "slow down", retry_after_s=0.3)
    async with running(workspace, ScriptedProvider([busy, say("Hi.")])):
        start = time.monotonic()
        await chat(store, "hello")
    assert time.monotonic() - start >= 0.3


# --- Assessing the circuit draft ---


def lamp() -> Circuit:
    circuit = Circuit()
    add_component(circuit, "generic-dc-source", "PS1")
    add_component(circuit, "pushbutton-generic", "SW1")
    add_component(circuit, "resistor-generic", "R1", q("220 ohm"))
    add_component(circuit, "kingbright-wp7113id", "D1")
    wire(circuit, {"5V": "PS1.V+ SW1.1", "ON": "SW1.2 R1.1", "LED": "R1.2 D1.A", "GND": "PS1.V- D1.K"})
    return circuit


async def test_assesses_a_draft_from_tool_results_without_touching_it(tmp_path: Path) -> None:
    workspace = Workspace(tmp_path / "projects")
    store = workspace.create("Lamp")
    with store.edit_circuit() as design:
        made = lamp()
        design.components, design.nets = made.components, made.nets

    def user(name: str, **args: Any) -> dict[str, Any]:
        return call_tool(name, args, ToolContext(workspace, store.id, actor="user"))

    user("bench_open")
    user("bench_edit", operations=[{"op": "set_value", "ref": "R1", "value": {"value": 22, "unit": "ohm"}}])
    before, design_before = user("bench_open"), store.load_circuit()

    def result(messages: Any, at: int = 0) -> dict[str, Any]:
        answer = messages[-1].tool_results[at]
        assert not answer.is_error, answer.text
        return json.loads(answer.text)

    seen: dict[str, Any] = {}

    def operate(messages: Any) -> Any:
        seen["changes"] = result(messages, 1)["changes"]
        button = next(c for c in result(messages, 0)["controls"] if c["ref"] == "SW1")
        seen["button"] = button
        return say("", ("bench_simulate", {"changes": [{"control": button["id"], "value": True}]}))

    def put_back(messages: Any) -> Any:
        seen["problems"] = result(messages)["problems"]
        old = {"control": seen["button"]["id"], "value": seen["button"]["value"]}
        return say("", ("bench_simulate", {"changes": [old]}))

    def answer(messages: Any) -> Any:
        result(messages)
        led = next(p for p in seen["problems"] if p.startswith("D1"))
        return say(f"Wrong: {led}\nYou changed: {seen['changes'][0]}")

    model = ScriptedProvider(
        [
            say("", ("playbook_read", {"page": "assessment"})),
            say("", ("bench_open", {}), ("bench_compare", {})),
            operate,
            put_back,
            answer,
        ]
    )
    async with running(workspace, model):
        await chat(store, ASSESS_REQUEST.format(where=""))

    assert events(store, "error") == []
    text = events(store, "agent.message")[-1]["text"]
    assert "D1" in text and "limit" in text and "R1" in text
    assert "It's their draft" in model.seen[1][-1].tool_results[0].text
    after = user("bench_open")
    assert (after["changes"], after["controls"]) == (before["changes"], before["controls"])
    assert store.load_circuit() == design_before


def test_compare(tmp_path: Path) -> None:
    workspace = Workspace(tmp_path / "projects")
    store = workspace.create("Empty")

    def call(name: str, **args: Any) -> dict[str, Any]:
        return call_tool(name, args, ToolContext(workspace, store.id, actor="agent"))

    empty = {"changes": [], "design_changed": False, "design_is_empty": True, "draft_is_empty": True}
    assert call("bench_compare") == empty
    call("bench_edit", operations=[{"op": "add", "part_id": "resistor-generic", "x": 0, "y": 0}])
    out = call("bench_compare")
    assert "R1" in out["changes"][0]
    assert out["design_is_empty"] and not out["draft_is_empty"]


# --- Versions of a part ---


async def test_hears_what_the_user_picked_only_in_its_own_project(
    workspace: Workspace, store: ProjectStore
) -> None:
    box = {"min": {"value": [0, 0, 0], "unit": "mm"}, "max": {"value": [1, 1, 1], "unit": "mm"}}
    made = {"mass": {"value": 5, "unit": "g"}, "bounding_box": box, "glb": "mechanical/a.glb"}
    versions = [{"id": "a", "title": "Light", **made}, {"id": "b", "title": "Stiff", **made}]
    offer = {"id": "o", "part_id": "arm", "variants": versions}
    picked = {**offer, "status": "picked", "picked_id": "b", "comment": "Sturdy, please"}
    model = ScriptedProvider([say("Which one?"), say("Stiff it is."), say("I'll think again.")])
    async with running(workspace, model):
        await until(lambda: states(store))
        store.events.append("variants.changed", picked, "user")
        await asyncio.sleep(0.4)
        assert model.seen == []  # another agent works on this project

        await chat(store, "Offer me two arms")
        store.events.append("variants.changed", offer, "agent")
        store.events.append("variants.changed", picked, "user")
        await until(lambda: len(events(store, "agent.message")) == 2)
        await until(lambda: states(store)[-1] == "idle")
        store.events.append("variants.changed", {**offer, "status": "declined"}, "user")
        await until(lambda: len(events(store, "agent.message")) == 3)
    told = model.seen[1][-1].text
    assert "picked version b (Stiff) of part arm" in told and "Sturdy, please" in told
    assert "no gate approval" in told
    assert "none of the versions" in model.seen[2][-1].text


async def test_a_small_project_gets_only_the_tools_it_needs(
    workspace: Workspace, store: ProjectStore
) -> None:
    async def offered() -> set[str]:
        model = ScriptedProvider([say("Hello.")])
        session = AgentSession(store, build_server(workspace), lambda role, choice: model, FAST)
        session.post("hi")
        async with session._client as client:
            return {t.name for t in (await session._tools(client))[0]}

    full = await offered()
    assert {"cad_create_part", "spice_run"} <= full
    assert not any(name.startswith("firmware_live") for name in full)
    with store.edit_project() as project:
        project.kind = "circuit"
    small = await offered()
    assert "spice_run" in small and "cad_create_part" not in small and len(small) < 0.7 * len(full)


async def test_stopping_while_a_turn_ends_is_not_lost(
    workspace: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Closing the client swallows a cancellation, and then Forge could never be closed."""
    store = workspace.create("Demo")
    closing = asyncio.Event()
    original = AgentSession._loop

    async def loop(self: AgentSession, client: Any) -> None:
        await original(self, client)
        asyncio.get_running_loop().call_soon(closing.set)

    monkeypatch.setattr(AgentSession, "_loop", loop)
    task = asyncio.create_task(serve(workspace, providers=lambda *_: ScriptedProvider([say("Hello.")])))
    await until(lambda: states(store))
    store.events.append("user.message", {"text": "hi"}, "user")
    await closing.wait()
    task.cancel()
    done, _ = await asyncio.wait([task], timeout=5)
    if not done:
        task.cancel()
    assert done, "the agent goes on although it was stopped"
