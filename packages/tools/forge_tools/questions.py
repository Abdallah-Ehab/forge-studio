"""Tools with which the agent asks the user something. There is deliberately no tool that answers."""

import time
import uuid
from typing import Annotated, Literal

from forge_core import questions
from forge_core.schemas import Id, Model, Question, QuestionOption
from pydantic import Field

from forge_tools import project
from forge_tools.project import DecisionWaitIn
from forge_tools.registry import ToolContext, tool

_POLL_S = 0.5
_PROGRESS_S = 5.0


class QuestionAskIn(Model):
    text: Annotated[str, Field(min_length=1, max_length=300)] = Field(
        description="One question, in plain language"
    )
    context: str = Field(default="", description="Why it matters, in one or two sentences")
    options: Annotated[list[QuestionOption], Field(min_length=2, max_length=6)] = Field(
        description="The possible answers, each with its honest `pros` and `cons`"
    )
    recommended_option_id: Id | None = Field(default=None, description="The option you would choose, if any")
    recommendation: str = Field(default="", description="Why you would choose it")


class QuestionOut(Model):
    question: Question


@tool(name="question_ask", title="Ask the user", read_only=False, destructive=False, any_stage=True)
def question_ask(ctx: ToolContext, inp: QuestionAskIn) -> QuestionOut:
    """Show the user a card with a question, its options and their trade-offs. Use it instead of assuming
    something that only they can know or decide, such as which printer they have or whether to split a part.
    They choose an option or answer in their own words. Returns at once; read the answer with question_wait.
    An answer never approves a gate: use workflow_request_approval for that."""
    question = Question(
        id=f"ask-{uuid.uuid4().hex[:12]}", **{n: getattr(inp, n) for n in type(inp).model_fields}
    )
    questions.ask(ctx.project, question, ctx.actor)
    return QuestionOut(question=question)


class QuestionRef(Model):
    question_id: Id


@tool(name="question_withdraw", title="Withdraw question", read_only=False, destructive=False, any_stage=True)
def question_withdraw(ctx: ToolContext, inp: QuestionRef) -> QuestionOut:
    """Remove the card of a question that is still open, because it no longer matters or the user answered it
    in the chat. It can't record an answer."""
    return QuestionOut(question=questions.withdraw(ctx.project, inp.question_id, ctx.actor))


class QuestionListIn(Model):
    status: Literal["open", "answered", "withdrawn"] | None = Field(default=None, description="Default: all")


class QuestionListOut(Model):
    questions: list[Question]


@tool(name="question_list", title="List questions", read_only=True, destructive=False)
def question_list(ctx: ToolContext, inp: QuestionListIn) -> QuestionListOut:
    """List the questions that were asked in this project, oldest first, with the user's answers. Read it
    before you ask something, so that you never ask twice."""
    found = ctx.project.list_questions()
    return QuestionListOut(questions=[x for x in found if inp.status in (None, x.status)])


class QuestionWaitIn(DecisionWaitIn):
    question_id: Id


class QuestionWaitOut(Model):
    waiting: bool = Field(description="True if the time ran out and the user still has to answer")
    question: Question = Field(description="With the user's `answer`, once there is one")


@tool(name="question_wait", title="Wait for answer", read_only=True, destructive=False, long_running=True)
def question_wait(ctx: ToolContext, inp: QuestionWaitIn) -> QuestionWaitOut:
    """Wait until the user answers a question, then return it with the answer: an option id, their own words,
    or both. Their own words count for more than the option. If they haven't answered when the timeout ends,
    returns with `waiting` true, and can be called again. It can't make an answer."""
    store = ctx.project
    limit = project.DECISION_WAIT_S if inp.timeout is None else inp.timeout.m_as("s")
    start = time.monotonic()
    next_report = 0.0
    while (question := store.load_question(inp.question_id)).status == "open":
        elapsed = time.monotonic() - start
        if elapsed >= limit:
            return QuestionWaitOut(waiting=True, question=question)
        if elapsed >= next_report:
            ctx.progress(elapsed / limit, "waiting for the user's answer", record=False)
            next_report = elapsed + _PROGRESS_S
        ctx.sleep(min(_POLL_S, limit - elapsed))
    return QuestionWaitOut(waiting=False, question=question)
