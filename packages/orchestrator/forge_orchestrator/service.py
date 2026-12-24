"""Runs the built-in agent for every project, driven by the event log."""

import asyncio
import logging
from pathlib import Path
from typing import Any

from fastmcp import FastMCP
from forge_core.event_types import AgentStatus, ErrorInfo, UserMessage
from forge_core.schemas import Decision, Event, PartVariants, Question
from forge_core.store import PROJECT_FILE, ProjectStore, Workspace
from forge_mcp import build_server
from pydantic import BaseModel

from forge_orchestrator.agent import (
    AgentSession,
    Limits,
    ProviderFactory,
    describe_answer,
    describe_choice,
    describe_decision,
    describe_message,
)
from forge_orchestrator.config import create_provider, load_config
from forge_orchestrator.llm import LLMProvider, NoModelConfigured, ProviderError

log = logging.getLogger(__name__)

DISCOVERY_INTERVAL_S = 0.5


def configured_provider(role: str, project_choice: str | None) -> LLMProvider:
    """The user's models.yaml, read again for every step so that edits apply at once."""
    return create_provider(load_config().choose(role, project_choice))


class _Worker:
    """Follows one project and runs its agent when there is something to do."""

    def __init__(
        self, store: ProjectStore, server: FastMCP, providers: ProviderFactory, limits: Limits | None
    ) -> None:
        self.store = store
        self.providers = providers
        self.session = AgentSession(store, server, providers, limits)
        self.wake = asyncio.Event()
        self.status: str | None = None
        self.in_use = False  # the built-in agent has worked on this project
        self.since = 0

    async def set_status(self, state: Any) -> None:
        if state != self.status:
            self.status = state
            await self._emit("agent.status", AgentStatus(state=state))

    async def _emit(self, event_type: str, data: BaseModel) -> None:
        await asyncio.to_thread(self.store.events.append, event_type, data, "agent")

    def _scan(self) -> None:
        for event in self.store.events.read():
            self.since = event.seq
            if event.type == "agent.status":
                self.status = event.data["state"]
                self.in_use |= self.status == "running"

    def _available(self) -> bool:
        try:
            self.providers("design", None)
        except ProviderError:
            return False
        return True

    def _configured(self) -> bool:
        """Whether the user has set up a model at all. A broken setup counts, so that its error is shown."""
        try:
            self.providers("design", None)
        except NoModelConfigured:
            return False
        except ProviderError:
            pass
        return True

    async def run(self, is_new: bool) -> None:
        if not is_new:  # what happened before we started is history, not a request
            await asyncio.to_thread(self._scan)
        available = await asyncio.to_thread(self._available)
        if available:
            await self.set_status("idle")
        elif self.status is not None:
            await self.set_status("stopped")
        try:
            async with asyncio.TaskGroup() as group:
                group.create_task(self._follow())
                group.create_task(self._work())
        finally:
            if self.status is not None:
                self.store.events.append("agent.status", AgentStatus(state="stopped"), "agent")

    async def _follow(self) -> None:
        async for event in self.store.events.follow(self.since):
            await self._handle(event)

    async def _handle(self, event: Event) -> None:
        if event.type == "user.message":
            text = describe_message(UserMessage.model_validate(event.data))
        elif event.type == "gate.decided" and self.in_use:
            # Without in_use, an external agent is driving the project and this one stays out of its way.
            text = describe_decision(Decision.model_validate(event.data))
        elif event.type == "variants.changed" and event.data["status"] != "open" and self.in_use:
            text = describe_choice(PartVariants.model_validate(event.data))
        elif event.type == "question.answered" and self.in_use:
            text = describe_answer(Question.model_validate(event.data))
        else:
            return
        # Checked each time, so that a model can be added while Forge runs. Without one, say nothing: the UI
        # tells the user that no built-in agent is running.
        if not await asyncio.to_thread(self._configured):
            if self.status is not None:
                await self.set_status("stopped")
            return
        self.in_use = True
        self.session.post(text)
        self.wake.set()

    async def _work(self) -> None:
        while True:
            await self.wake.wait()
            self.wake.clear()
            while self.session.has_input:
                await self.set_status("running")
                try:
                    await self.session.run()
                except Exception as exc:
                    log.exception("the agent failed on %s", self.store.id)
                    message = f"The agent stopped: {type(exc).__name__}"
                    await self._emit("error", ErrorInfo(code="InternalError", message=message))
                await self.set_status("idle")


async def serve(
    workspace: Workspace, *, providers: ProviderFactory | None = None, limits: Limits | None = None
) -> None:
    """Run the built-in agent for every project in the workspace, until cancelled.

    It answers `user.message` events and continues after `gate.decided`. It never decides on a gate.
    """
    server = build_server(workspace)
    workers: dict[Path, asyncio.Task[None]] = {}
    first = True

    def find() -> list[ProjectStore]:
        # A folder without a project file is still being made.
        folders = [p.parent for p in workspace.root.glob(f"*/{PROJECT_FILE}") if p.parent not in workers]
        return [ProjectStore(folder) for folder in folders if (folder / "events.jsonl").exists()]

    async def guarded(store: ProjectStore, is_new: bool) -> None:
        try:
            await _Worker(store, server, providers or configured_provider, limits).run(is_new)
        except Exception:  # one broken project folder must not stop the others
            log.exception("the agent can't follow %s", store.id)

    async with asyncio.TaskGroup() as group:
        while True:
            for store in await asyncio.to_thread(find):
                workers[store.root] = group.create_task(guarded(store, not first))
            first = False
            await asyncio.sleep(DISCOVERY_INTERVAL_S)
