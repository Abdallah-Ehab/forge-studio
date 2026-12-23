from pathlib import Path

import pytest
from forge_core import questions
from forge_core.errors import Conflict, NotFound, ValidationFailed
from forge_core.schemas import Question, QuestionOption
from forge_core.store import ProjectStore, Workspace

OPTIONS = [QuestionOption(id="split", title="Split it"), QuestionOption(id="keep", title="Keep it")]


@pytest.fixture
def store(tmp_path: Path) -> ProjectStore:
    return Workspace(tmp_path / "projects").create("Demo")


def _ask(store: ProjectStore, name: str = "q1") -> Question:
    question = Question(id=name, text="The arm is too long. What now?", options=OPTIONS)
    questions.ask(store, question, "agent")
    return question


def test_an_answer_is_recorded_once_and_touches_no_gate(store: ProjectStore) -> None:
    _ask(store)
    before = store.load_project()
    given = questions.answer(store, "q1", "keep", "  I'll borrow a larger printer ")
    assert given.answer and given.answer.option_id == "keep"
    assert given.answer.text == "I'll borrow a larger printer"
    assert store.load_question("q1") == given == store.list_questions()[0]
    assert store.load_project() == before and store.list_decisions() == []
    events = [(e.type, e.actor) for e in store.events.read()][-2:]
    assert events == [("question.asked", "agent"), ("question.answered", "user")]
    for again in (
        lambda: questions.answer(store, "q1", "split"),
        lambda: questions.withdraw(store, "q1", "agent"),
    ):
        with pytest.raises(Conflict, match="already answered"):
            again()


def test_bad_answers_are_refused(store: ProjectStore) -> None:
    _ask(store)
    for option, text in ((None, None), (None, "  "), ("other", None)):
        with pytest.raises(ValidationFailed):
            questions.answer(store, "q1", option, text)
    with pytest.raises(NotFound):
        questions.answer(store, "q2", "keep")
    assert store.load_question("q1").status == "open"
    assert questions.answer(store, "q1", text="Make it shorter").answer


def test_open_questions_are_limited_and_can_be_withdrawn(store: ProjectStore) -> None:
    for n in range(questions.MAX_OPEN):
        _ask(store, f"q{n}")
    with pytest.raises(Conflict) as caught:
        _ask(store, "more")
    assert len(caught.value.details["open"]) == questions.MAX_OPEN
    assert questions.withdraw(store, "q0", "agent").answer is None
    _ask(store, "more")
    with pytest.raises(Conflict, match="already withdrawn"):
        questions.answer(store, "q0", "keep")


def test_question_files_are_reserved(store: ProjectStore) -> None:
    with pytest.raises(ValidationFailed, match="reserved"):
        store.artifact_path("questions", "q1.json")
