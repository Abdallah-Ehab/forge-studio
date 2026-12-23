import threading
from pathlib import Path
from typing import Any

import pytest
from forge_core import questions, workflow
from forge_core.errors import ForgeError, ValidationFailed
from forge_core.schemas import Gate, Stage
from forge_core.store import ProjectStore, Workspace
from forge_tools import Cancelled, ToolContext, all_tools, call_tool
from forge_tools import project as project_tools

ASK = {
    "text": "Which printer do you have?",
    "options": [
        {"id": "small", "title": "A small one", "pros": ["cheap"], "cons": ["the arm must be split"]},
        {"id": "large", "title": "A large one"},
    ],
    "recommended_option_id": "small",
    "recommendation": "The rest of the design fits it.",
}


@pytest.fixture
def store(tmp_path: Path) -> ProjectStore:
    return Workspace(tmp_path / "projects").create("Demo")


def _call(store: ProjectStore, name: str, /, **args: Any) -> dict[str, Any]:
    return call_tool(name, args, ToolContext(Workspace(store.root.parent), store.id))


def test_ask_wait_and_read_the_answer(store: ProjectStore) -> None:
    question = _call(store, "question_ask", **ASK)["question"]
    assert question["status"] == "open" and question["options"][0]["cons"] == ["the arm must be split"]
    early = _call(store, "question_wait", question_id=question["id"], timeout={"value": 20, "unit": "ms"})
    assert early["waiting"] and early["question"]["answer"] is None
    user = threading.Timer(0.2, lambda: questions.answer(store, question["id"], "large", "It's on order"))
    user.start()
    done = _call(store, "question_wait", question_id=question["id"], timeout={"value": 20, "unit": "s"})
    user.join()
    assert not done["waiting"]
    answer = done["question"]["answer"]
    assert (answer["option_id"], answer["text"]) == ("large", "It's on order")
    assert _call(store, "question_list", status="answered")["questions"] == [done["question"]]
    assert _call(store, "question_list", status="open")["questions"] == []
    assert "sim.progress" not in {e.type for e in store.events.read()}


def test_bad_questions(store: ProjectStore) -> None:
    for change in (
        {"options": ASK["options"][:1]},
        {"options": [ASK["options"][0]] * 2},
        {"recommended_option_id": "none"},
        {"text": ""},
        {"answer": {"option_id": "small"}},
        {"status": "answered"},
    ):
        with pytest.raises(ValidationFailed):
            _call(store, "question_ask", **(ASK | change))
    assert store.list_questions() == []


def test_waiting_can_be_cancelled(store: ProjectStore) -> None:
    question = _call(store, "question_ask", **ASK)["question"]
    cancel = threading.Event()
    context = ToolContext(
        Workspace(store.root.parent), store.id, cancel=cancel, on_progress=lambda f, m: cancel.set()
    )
    with pytest.raises(Cancelled):
        call_tool("question_wait", {"question_id": question["id"]}, context)


def test_no_tool_answers_a_question(store: ProjectStore, monkeypatch: pytest.MonkeyPatch) -> None:
    """Every tool is tried with arguments that try to slip in an answer."""
    monkeypatch.setattr(project_tools, "DECISION_WAIT_S", 0.01)
    question = _call(store, "question_ask", **ASK)["question"]
    qid = question["id"]
    tricks: list[dict[str, Any]] = [
        {"question_id": qid},
        {"question_id": qid, "option_id": "large", "text": "yes"},
        {"question_id": qid, "answer": {"option_id": "large"}, "status": "answered"},
        {**ASK, "id": qid, "answer": {"option_id": "large"}, "status": "answered"},
        {**ASK, "id": qid},
    ]
    for spec in all_tools():
        if spec.name == "question_withdraw":
            continue
        for trick in tricks:
            for actor in ("agent", "user"):  # the page calls tools as the user
                try:
                    context = ToolContext(Workspace(store.root.parent), store.id, actor=actor)
                    call_tool(spec.name, trick, context)
                except ForgeError:
                    pass
        assert store.load_question(qid).model_dump(mode="json") == question, spec.name
    assert "question.answered" not in {e.type for e in store.events.read()}
    assert not [s.name for s in all_tools() if "answer" in s.name]
    assert _call(store, "question_withdraw", question_id=qid)["question"]["answer"] is None


def test_an_answer_leaves_a_waiting_gate_alone(store: ProjectStore) -> None:
    proposal = {"title": "T", "options": [{"id": i, "title": i} for i in "ab"], "recommended_option_id": "a"}
    made = _call(store, "proposal_create", **proposal)["proposal"]
    _call(store, "workflow_request_approval", proposal_id=made["id"])
    question = _call(store, "question_ask", **ASK)["question"]
    questions.answer(store, question["id"], "small")
    project = store.load_project()
    assert project.stage is Stage.AWAITING_APPROVAL and project.pending_gate is Gate.G1
    assert store.list_decisions() == []
    workflow.decide(store, Gate.G1, "approve", made["id"])
