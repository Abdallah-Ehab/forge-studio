"""Questions from the agent to the user, outside the approval gates.

`answer` is for the human REST channel only. Never call it from a tool.
"""

from forge_core.errors import Conflict, ValidationFailed
from forge_core.schemas import Actor, Answer, Question
from forge_core.store import ProjectStore

MAX_OPEN = 5


def ask(store: ProjectStore, question: Question, actor: Actor) -> None:
    with store.lock("questions"):
        if question.status != "open":
            raise ValidationFailed("a new question can't have an answer yet")
        waiting = [x.id for x in store.list_questions() if x.status == "open"]
        if len(waiting) >= MAX_OPEN:
            raise Conflict(
                f"{MAX_OPEN} questions are already waiting for the user; wait for answers, or withdraw the "
                "ones that don't matter any more",
                {"open": waiting},
            )
        store.save_question(question)
        store.events.append("question.asked", question, actor)


def _close(store: ProjectStore, question_id: str) -> Question:
    question = store.load_question(question_id)
    if question.status != "open":
        raise Conflict(f"this question is already {question.status}", {"question_id": question_id})
    return question


def withdraw(store: ProjectStore, question_id: str, actor: Actor) -> Question:
    """Take back an open question, for example because the user answered it in the chat."""
    with store.lock("questions"):
        question = _close(store, question_id)
        question.status = "withdrawn"
        store.save_question(question)
        store.events.append("question.withdrawn", question, actor)
        return question


def answer(
    store: ProjectStore, question_id: str, option_id: str | None = None, text: str | None = None
) -> Question:
    """Record the user's answer. Human REST channel only. It has no effect on any gate."""
    text = text.strip() if text else None
    with store.lock("questions"):
        question = _close(store, question_id)
        if option_id is None and not text:
            raise ValidationFailed("choose an option or write an answer")
        if option_id is not None and option_id not in {o.id for o in question.options}:
            raise ValidationFailed("choose one of the question's options", {"option_id": option_id})
        question.answer = Answer(option_id=option_id, text=text)
        question.status = "answered"
        store.save_question(question)
        store.events.append("question.answered", question, "user")
        return question
