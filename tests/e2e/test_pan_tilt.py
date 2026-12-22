"""The pan-tilt mount, driven by a scripted model through the built-in agent.

The model's tool calls go through MCP. The user acts through REST only: that is the only way past a gate.
"""

import asyncio
import json
from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
import pytest
from forge_api import create_app
from forge_core.store import ProjectStore, Workspace
from forge_orchestrator import Limits, serve
from forge_orchestrator.fake import ScriptedProvider, Step, say
from forge_orchestrator.llm import Message
from forge_tools import all_tools

PROMPT = "Design a pan-tilt mount for a 300 g camera, at least 60 deg/s, 12 V, with an ESP32."

REQUIREMENTS = [
    {
        "id": "pan-speed",
        "text": "Pan at 60 deg/s or faster",
        "category": "performance",
        "metric": "pan speed",
        "target": {"value": 60, "unit": "deg/s"},
        "comparator": "ge",
        "source": "user",
    },
    {
        "id": "rail-5v",
        "text": "The 5 V rail stays within 5 %",
        "category": "constraint",
        "metric": "5 V rail",
        "target": {"value": 5, "unit": "V"},
        "tolerance": {"value": 5, "unit": "%"},
        "tags": ["electrical"],
    },
]


def concept(title: str) -> dict[str, Any]:
    return {
        "title": title,
        "options": [
            {"id": "servo", "title": "Two servos", "pros": ["cheap"], "cons": ["pan range is limited"]},
            {"id": "mixed", "title": "Stepper pan, servo tilt", "pros": ["full pan"], "cons": ["heavier"]},
        ],
        "recommended_option_id": "mixed",
        "assumptions": ["The camera's centre of mass is within 10 mm of the tilt axis"],
    }


def submit(messages: Sequence[Message]) -> Any:
    """Ask for approval of the proposal that the previous call created."""
    proposal = json.loads(messages[-1].tool_results[0].text)["proposal"]
    return say("Ready for you to review.", ("workflow_request_approval", {"proposal_id": proposal["id"]}))


class User:
    """The person at the UI: chats and decides, over REST."""

    def __init__(self, http: httpx.AsyncClient, store: ProjectStore) -> None:
        self.http, self.store = http, store

    async def _until_idle(self, act: Callable[[], Any]) -> None:
        def idle() -> int:
            return [e.data["state"] for e in self.store.events.read() if e.type == "agent.status"].count(
                "idle"
            )

        async with asyncio.timeout(30):
            while not idle():
                await asyncio.sleep(0.02)
            before = idle()
            (await act()).raise_for_status()
            while idle() == before:
                await asyncio.sleep(0.02)

    async def say(self, text: str) -> None:
        url = f"/api/projects/{self.store.id}/messages"
        await self._until_idle(lambda: self.http.post(url, json={"text": text}))

    async def decide(self, gate: str, decision: str, **body: Any) -> None:
        project = (await self.http.get(f"/api/projects/{self.store.id}")).json()
        assert project["pending_gate"] == gate
        body |= {"decision": decision, "proposal_id": project["pending_proposal_id"]}
        url = f"/api/projects/{self.store.id}/gates/{gate}/decision"
        await self._until_idle(lambda: self.http.post(url, json=body))


@asynccontextmanager
async def studio(tmp_path: Path, model: ScriptedProvider) -> AsyncIterator[User]:
    workspace = Workspace(tmp_path / "projects")
    transport = httpx.ASGITransport(app=create_app(workspace))
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8765") as http:
        created = await http.post("/api/projects", json={"name": "Pan tilt", "description": PROMPT})
        store = workspace.open(created.json()["id"])
        agent = asyncio.create_task(serve(workspace, providers=lambda *_: model, limits=Limits(attempts=1)))
        try:
            yield User(http, store)
        finally:
            agent.cancel()
            await asyncio.gather(agent, return_exceptions=True)


async def test_concept_gate(tmp_path: Path) -> None:
    """G1: propose, get rejected with feedback, revise, get approved, and only then move on."""
    too_early = ("cad_create_part", {"part_id": "base", "name": "Base", "generator": "plate"})
    steps: list[Step] = [
        say("First the requirements.", ("requirements_set", {"requirements": REQUIREMENTS})),
        say("", too_early),
        say("", ("proposal_create", concept("Concepts"))),
        submit,
        say("I'll compare the noise too.", ("proposal_create", concept("Concepts, with noise"))),
        submit,
        say("Next, the circuit."),
    ]
    model = ScriptedProvider(steps)
    async with studio(tmp_path, model) as user:
        await user.say(PROMPT)
        locked = model.seen[2][-1].tool_results[0]
        assert locked.is_error and json.loads(locked.text)["code"] == "GateLocked"

        await user.decide("G1", "reject", feedback="Which one is quieter?")
        assert "Which one is quieter?" in model.seen[4][-1].text
        await user.decide("G1", "approve", option_id="servo")
        assert "Chosen option: servo" in model.seen[6][-1].text

        project = (await user.http.get(f"/api/projects/{user.store.id}")).json()
        assert project["stage"] == "ELECTRONICS_DESIGN" and list(project["approved_gates"]) == ["G1"]

        events = list(user.store.events.read())
        decided = [e for e in events if e.type == "gate.decided"]
        assert [(e.actor, e.data["decision"]) for e in decided] == [("user", "reject"), ("user", "approve")]
        assert {
            e.actor for e in events if e.type == "agent.tool_call" and e.data["name"] != "project_create"
        } == {"agent"}
        assert [e.data["code"] for e in events if e.type == "error"] == []


# What the rest of the run needs: G2 (circuit), G3 (actuation), G4 (a stall, a gearbox, a passing run).
STILL_NEEDED = {
    "circuit_add_component",
    "circuit_connect",
    "circuit_validate",
    "spice_run",
    "calc_load_torque",
    "calc_motor_sizing",
    "mjsim_build_model",
    "mjsim_run_scenario",
}


@pytest.mark.xfail(strict=True, reason="G2-G4 can't be driven before the tools of E8 and X7 exist")
def test_the_tools_for_the_remaining_gates_exist() -> None:
    """A reminder, not the A6 acceptance test: once this passes, script G2 to G4 here."""
    assert STILL_NEEDED <= {spec.name for spec in all_tools()}
