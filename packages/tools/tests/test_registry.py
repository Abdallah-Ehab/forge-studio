import json
import threading
from pathlib import Path
from typing import Any

import pytest
from forge_core.schemas import Gate, Model, Stage
from forge_core.store import Workspace
from forge_core.units import Quantity
from forge_core.workflow import decide
from forge_tools import (
    Cancelled,
    ForgeError,
    GateLocked,
    NotFound,
    ToolContext,
    ValidationFailed,
    all_tools,
    call_tool,
    registry,
)
from forge_tools import project as project_tools
from forge_tools.registry import InternalError, load_tools, tool

OPTIONS = [{"id": i, "title": i} for i in "ab"]
EXPECTED = {
    "project_create", "project_list", "project_get_status", "requirements_set", "proposal_create",
    "workflow_request_approval", "decision_get_latest", "playbook_read", "decision_wait",
}  # fmt: skip


@pytest.fixture
def workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Workspace:
    load_tools()
    monkeypatch.setattr(registry, "_tools", dict(registry._tools))
    return Workspace(tmp_path / "projects")


@pytest.fixture
def pid(workspace: Workspace) -> str:
    return workspace.create("Demo").id


def _call(workspace: Workspace, pid: str | None, tool_name: str, /, **args: Any) -> dict[str, Any]:
    return call_tool(tool_name, args, ToolContext(workspace, pid))


def _submit(workspace: Workspace, pid: str) -> str:
    args = {"title": "t", "options": OPTIONS, "recommended_option_id": "a"}
    proposal_id = _call(workspace, pid, "proposal_create", **args)["proposal"]["id"]
    _call(workspace, pid, "workflow_request_approval", proposal_id=proposal_id)
    return proposal_id


class In(Model):
    volts: Quantity | None = None
    size: int = 0


class Out(Model):
    text: str = ""


def _register(fn: Any, **options: Any) -> None:
    fn.__doc__ = "Test tool."
    tool(**({"name": "test_do_it", "title": "Do it", "read_only": True, "destructive": False} | options))(fn)


def test_specs() -> None:
    specs = {spec.name: spec.to_dict() for spec in all_tools()}
    assert set(specs) >= EXPECTED
    json.dumps(specs)
    for spec in specs.values():
        assert spec["description"] and spec["title"]
        assert spec["input_schema"]["type"] == spec["output_schema"]["type"] == "object"
        assert "project_id" not in spec["input_schema"].get("properties", {})
    assert specs["project_create"]["requires_project"] is False
    assert specs["requirements_set"]["stage"] == "REQUIREMENTS"


def test_create_emits_call_and_result(workspace: Workspace) -> None:
    project = _call(workspace, None, "project_create", name="Pan Tilt")["project"]
    events = list(workspace.open(project["id"]).events.read())
    assert [e.type for e in events] == ["project.created", "agent.tool_call", "agent.tool_result"]
    assert events[1].data["call_id"] == events[2].data["call_id"]
    assert events[2].data["ok"] and events[2].data["result"] == {"project": project}
    assert {e.actor for e in events} == {"agent"}


def test_list_projects(workspace: Workspace) -> None:
    assert _call(workspace, None, "project_list") == {"projects": []}
    ids = [workspace.create(name).id for name in ("One", "Two")]
    listed = _call(workspace, None, "project_list")["projects"]
    assert [p["id"] for p in listed] == ids[::-1]
    assert listed[0]["stage"] == "INTAKE"


def test_playbook(workspace: Workspace) -> None:
    listed = _call(workspace, None, "playbook_read")
    assert listed["page"] is None and listed["text"] is None
    assert {"overview", "electronics"} <= {p["name"] for p in listed["pages"]}
    for page in listed["pages"]:
        assert page["title"] in _call(workspace, None, "playbook_read", page=page["name"])["text"]
    for name in ("nope", "../specs"):
        with pytest.raises(NotFound) as caught:
            _call(workspace, None, "playbook_read", page=name)
        assert "overview" in caught.value.details["pages"]


def test_errors(workspace: Workspace, pid: str) -> None:
    for project, name, args, expected in (
        (pid, "nope_nope", {}, NotFound),
        (None, "project_get_status", {}, NotFound),
        (pid, "project_get_status", {"extra": 1}, ValidationFailed),
        (pid, "workflow_request_approval", {"proposal_id": "../x"}, ValidationFailed),
        (pid, "workflow_request_approval", {"proposal_id": "x"}, NotFound),
    ):
        with pytest.raises(expected) as caught:
            _call(workspace, project, name, **args)
        assert set(json.loads(json.dumps(caught.value.to_dict()))) == {"code", "message", "details"}
    failed = [e for e in workspace.open(pid).events.read() if e.type == "agent.tool_result"]
    assert [e.data["ok"] for e in failed] == [False] * 3
    assert failed[0].data["error"]["code"] == "ValidationFailed"


def test_bugs_and_unit_mistakes(workspace: Workspace, pid: str) -> None:
    def bug(ctx: ToolContext, inp: In) -> Out:
        if inp.volts:
            inp.volts.m_as("V")
        raise KeyError("oops")

    _register(bug)
    with pytest.raises(InternalError):
        _call(workspace, pid, "test_do_it")
    with pytest.raises(ValidationFailed):
        _call(workspace, pid, "test_do_it", volts={"value": 1, "unit": "A"})


def test_large_results_are_truncated_in_events(workspace: Workspace, pid: str) -> None:
    def big(ctx: ToolContext, inp: In) -> Out:
        return Out(text="x" * inp.size)

    _register(big)
    for size, truncated in ((10, False), (9000, True)):
        assert len(_call(workspace, pid, "test_do_it", size=size)["text"]) == size
        data = list(workspace.open(pid).events.read())[-1].data
        assert (data["ok"], data["truncated"], data["result"] is None) == (True, truncated, truncated)


def test_progress_and_cancel(workspace: Workspace, pid: str) -> None:
    def slow(ctx: ToolContext, inp: In) -> Out:
        for i in range(1001):
            ctx.check_cancelled()
            ctx.progress(i / 1000, "working")
        return Out()

    _register(slow, long_running=True)
    seen: list[float] = []
    call_tool("test_do_it", {}, ToolContext(workspace, pid, on_progress=lambda f, m: seen.append(f)))
    assert len(seen) == 1001
    stored = [e.data["fraction"] for e in workspace.open(pid).events.read() if e.type == "sim.progress"]
    assert stored[-1] == 1.0 and len(stored) < 100
    cancel = threading.Event()
    context = ToolContext(workspace, pid, cancel=cancel, on_progress=lambda f, m: cancel.set())
    with pytest.raises(ForgeError) as caught:
        call_tool("test_do_it", {}, context)
    assert caught.value.code == "Cancelled"


@pytest.mark.parametrize(
    "options",
    [
        {"name": "Bad"},
        {"name": "a_" + "b" * 70},
        {"name": "project_create"},
        {"read_only": False},
        {"destructive": True},
        {"stage": Stage.AWAITING_APPROVAL},
        {"stage": Stage.CONCEPT, "requires_project": False},
    ],
)
def test_bad_registrations(workspace: Workspace, options: dict[str, Any]) -> None:
    def fn(ctx: ToolContext, inp: In) -> Out:
        return Out()

    with pytest.raises(ValueError):
        _register(fn, **options)


def test_stage_handling(workspace: Workspace, pid: str) -> None:
    def fn(ctx: ToolContext, inp: In) -> Out:
        return Out()

    _register(fn, name="test_write", read_only=False, stage=Stage.ELECTRONICS_DESIGN)
    _register(fn, name="test_sim", stage=Stage.ELECTRONICS_SIM)
    with pytest.raises(GateLocked):
        _call(workspace, pid, "test_write")
    _call(workspace, pid, "test_sim")  # read-only tools run anywhere, without moving the project
    store = workspace.open(pid)
    assert store.load_project().stage is Stage.INTAKE
    decide(store, Gate.G1, "approve", _submit(workspace, pid))
    _call(workspace, pid, "test_sim")
    assert store.load_project().stage is Stage.ELECTRONICS_SIM
    _call(workspace, pid, "test_write")
    assert store.load_project().stage is Stage.ELECTRONICS_DESIGN


def test_rejection_feedback_reaches_the_agent(workspace: Workspace, pid: str) -> None:
    assert _call(workspace, pid, "decision_get_latest") == {"decision": None, "proposal": None}
    proposal_id = _submit(workspace, pid)
    status = _call(workspace, pid, "project_get_status")
    assert status["writable_stages"] == [] and status["pending_proposal"]["id"] == proposal_id
    decide(workspace.open(pid), Gate.G1, "reject", proposal_id, feedback="make it smaller")
    status = _call(workspace, pid, "project_get_status")
    assert status["latest_decision"]["feedback"] == "make it smaller"
    assert status["writable_stages"] == ["INTAKE", "REQUIREMENTS", "CONCEPT"]
    assert _call(workspace, pid, "decision_get_latest")["proposal"]["id"] == proposal_id


def _guess(schema: dict[str, Any], proposal_id: str) -> dict[str, Any]:
    """Arguments an agent might try, including attempts to smuggle in a decision."""
    known = {"proposal_id": proposal_id, "title": "x", "name": "x", "options": OPTIONS, "requirements": []}
    simple = {"string": "x", "integer": 1, "number": 1.0, "boolean": True, "array": [], "object": {}}
    props = schema.get("properties", {})
    return {k: known.get(k, simple.get(props[k].get("type"), "x")) for k in schema.get("required", [])}


def test_wait_returns_at_once_when_nothing_is_pending(workspace: Workspace, pid: str) -> None:
    assert _call(workspace, pid, "decision_wait") == {"waiting": False, "decision": None, "proposal": None}
    proposal_id = _submit(workspace, pid)
    decide(workspace.open(pid), Gate.G1, "reject", proposal_id, feedback="smaller")
    latest = _call(workspace, pid, "decision_get_latest")
    assert latest["decision"]["feedback"] == "smaller"
    assert _call(workspace, pid, "decision_wait") == {"waiting": False, **latest}


def test_wait_gives_up_and_never_shows_an_older_decision(workspace: Workspace, pid: str) -> None:
    decide(workspace.open(pid), Gate.G1, "reject", _submit(workspace, pid), feedback="smaller")
    _submit(workspace, pid)
    seen: list[float] = []
    context = ToolContext(workspace, pid, on_progress=lambda f, m: seen.append(f))
    result = call_tool("decision_wait", {"timeout": {"value": 50, "unit": "ms"}}, context)
    assert result == {"waiting": True, "decision": None, "proposal": None}
    assert seen and "sim.progress" not in {e.type for e in workspace.open(pid).events.read()}


@pytest.mark.parametrize("timeout", [{"value": 6, "unit": "min"}, {"value": -1, "unit": "s"}, 5])
def test_wait_refuses_bad_timeouts(workspace: Workspace, pid: str, timeout: Any) -> None:
    with pytest.raises(ValidationFailed):
        _call(workspace, pid, "decision_wait", timeout=timeout)


def test_wait_stops_when_cancelled(workspace: Workspace, pid: str) -> None:
    _submit(workspace, pid)
    cancel = threading.Event()
    context = ToolContext(workspace, pid, cancel=cancel, on_progress=lambda f, m: cancel.set())
    with pytest.raises(Cancelled):
        call_tool("decision_wait", {}, context)


def test_no_tool_passes_a_gate(workspace: Workspace, pid: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(project_tools, "DECISION_WAIT_S", 0.01)
    proposal_id = _submit(workspace, pid)
    store = workspace.open(pid)
    before = store.load_project()
    decision = {"decision": "approve", "option_id": "a", "stage": "OUTPUTS", "approved_gates": {"G1": "x"}}
    for spec in all_tools():
        args = _guess(spec.input_schema, proposal_id)
        for attempt in (args, args | decision):
            try:
                call_tool(spec.name, attempt, ToolContext(workspace, pid))
            except ForgeError:
                pass
        assert store.load_project() == before, spec.name
        assert store.list_decisions() == [], spec.name
        assert store.load_proposal(proposal_id).status == "pending", spec.name
    assert not [
        s.name for s in all_tools() if any(w in s.name for w in ("approve", "decide", "reopen", "answer"))
    ]


def test_a_project_is_renamed_and_put_away(workspace: Workspace, pid: str) -> None:
    renamed = _call(workspace, pid, "project_describe", name="Lamp", description="Shines")["project"]
    assert (renamed["id"], renamed["name"], renamed["description"]) == (pid, "Lamp", "Shines")
    with pytest.raises(ValidationFailed, match="only the user"):
        _call(workspace, pid, "project_describe", archived=True)
    user = ToolContext(workspace, pid, actor="user")
    call_tool("project_describe", {"archived": True}, user)
    assert _call(workspace, None, "project_list")["projects"] == []
    assert workspace.open(pid).load_project().archived and len(workspace.list()) == 1
    event = [e for e in workspace.open(pid).events.read() if e.type == "project.described"][-1]
    assert event.data == {"name": "Lamp", "description": "Shines", "archived": True}
    with pytest.raises(ValidationFailed, match="something"):
        _call(workspace, pid, "project_describe")


def test_descriptions_are_light_but_complete() -> None:
    schema = registry.get_tool("proposal_create").input_schema
    assert "title" in schema["properties"]  # a field that is called title stays
    assert "title" not in schema["properties"]["title"] and "title" not in schema
    for spec in registry.all_tools():
        assert "title" not in spec.input_schema, spec.name
    live = [s.name for s in registry.all_tools() if s.for_app]
    allowed = ("firmware_live", "machine_live", "firmware_ports", "firmware_upload", "firmware_monitor",
               "lesson_")  # fmt: skip
    assert live and all(name.startswith(allowed) for name in live)


def test_what_a_person_looks_up_is_not_in_the_log(workspace: Workspace, pid: str) -> None:
    look_up = {"part_id": "kingbright-wp7113gd"}
    before = len(list(workspace.open(pid).events.read()))
    call_tool("parts_get", look_up, ToolContext(workspace, pid, actor="user"))
    assert len(list(workspace.open(pid).events.read())) == before
    call_tool("parts_get", look_up, ToolContext(workspace, pid))
    assert len(list(workspace.open(pid).events.read())) == before + 2
