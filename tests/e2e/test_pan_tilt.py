"""The pan-tilt mount, driven by a scripted model through the built-in agent.

The model's tool calls go through MCP. The user acts through REST only: that is the only way past a gate.
"""

import asyncio
import importlib.util
import json
from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import asynccontextmanager
from pathlib import Path
from types import ModuleType
from typing import Any

import httpx
import pytest
from forge_api import create_app
from forge_core.store import ProjectStore, Workspace
from forge_orchestrator import Limits, serve
from forge_orchestrator.fake import ScriptedProvider, Step, say
from forge_orchestrator.llm import Message

EXAMPLE = Path(__file__).resolve().parents[2] / "examples" / "pan-tilt"


def load(path: Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location(path.stem, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


circuit_design = load(EXAMPLE / "electronics" / "circuit_design.py")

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
    *circuit_design.REQUIREMENTS,
]


def concept(title: str) -> dict[str, Any]:
    return {
        "title": title,
        "options": [
            {"id": "servo", "title": "Two servos", "pros": ["cheap"], "cons": ["pan range is limited"]},
            {"id": "mixed", "title": "Stepper pan, servo tilt", "pros": ["full pan"], "cons": ["heavier"]},
        ],
        "recommended_option_id": "servo",
        "assumptions": ["The camera's centre of mass is within 10 mm of the tilt axis"],
    }


def circuit(run_ids: list[str]) -> dict[str, Any]:
    return {
        "title": "Circuit",
        "options": [{"id": "circuit", "title": "12 V supply, DRV8825 for pan, MG996R for tilt"}],
        "recommended_option_id": "circuit",
        "evidence_run_ids": run_ids,
        "assumptions": ["Heat and electrical noise aren't simulated"],
    }


def calls_of(build: Callable[[Any], Any]) -> list[tuple[str, dict[str, Any]]]:
    """The tool calls an example design makes, for the model to make instead."""
    calls: list[tuple[str, dict[str, Any]]] = []
    build(lambda name, /, **args: calls.append((name, args)) or {})
    return calls


def results(messages: Sequence[Message]) -> list[dict[str, Any]]:
    assert not [r.text for r in messages[-1].tool_results if r.is_error]
    return [json.loads(r.text) for r in messages[-1].tool_results]


def propose_with_run(messages: Sequence[Message]) -> Any:
    run = results(messages)[-1]["run"]
    assert run["verdict"] == "pass"
    return say("Every check passes.", ("proposal_create", circuit([run["id"]])))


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

        async with asyncio.timeout(60):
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


async def test_concept_and_circuit_gates(tmp_path: Path) -> None:
    """G1: propose, get rejected with feedback, revise. G2: refused without evidence, then simulate."""
    too_early = ("cad_create_part", {"part_id": "base", "name": "Base", "generator": "plate"})
    steps: list[Step] = [
        say("First the requirements.", ("requirements_set", {"requirements": REQUIREMENTS})),
        say("", too_early),
        say("", ("proposal_create", concept("Concepts"))),
        submit,
        say("I'll compare the noise too.", ("proposal_create", concept("Concepts, with noise"))),
        submit,
        say("Next, the circuit.", *calls_of(circuit_design.build), ("circuit_validate", {})),
        say("", ("proposal_create", circuit([]))),
        submit,
        say("It needs a simulation.", *calls_of(circuit_design.simulate)),
        propose_with_run,
        submit,
        say("Next, the motors."),
    ]
    model = ScriptedProvider(steps)
    async with studio(tmp_path, model) as user:
        await user.say(PROMPT)
        locked = model.seen[2][-1].tool_results[0]
        assert locked.is_error and json.loads(locked.text)["code"] == "GateLocked"

        await user.decide("G1", "reject", feedback="Which one is quieter?")
        assert "Which one is quieter?" in model.seen[4][-1].text
        await user.decide("G1", "approve", option_id="mixed")  # not the recommended one
        assert "Chosen option: mixed" in model.seen[6][-1].text

        built = results(model.seen[7])
        assert built[-1]["ok"], built[-1]["issues"]
        refused = model.seen[9][-1].tool_results[0]
        assert refused.is_error and "not enough evidence for G2" in refused.text

        await user.decide("G2", "approve")
        assert len(model.seen) == len(steps)
        project = (await user.http.get(f"/api/projects/{user.store.id}")).json()
        assert project["stage"] == "ACTUATION_SELECTION"
        assert set(project["approved_gates"]) == {"G1", "G2"}

        events = list(user.store.events.read())
        decided = [(e.actor, e.data["gate"], e.data["decision"]) for e in events if e.type == "gate.decided"]
        assert decided == [("user", "G1", "reject"), ("user", "G1", "approve"), ("user", "G2", "approve")]
        by_agent = [e for e in events if e.type == "agent.tool_call" and e.data["name"] != "project_create"]
        assert {e.actor for e in by_agent} == {"agent"}
        assert [e.data["code"] for e in events if e.type == "error"] == []


@pytest.mark.xfail(strict=True, reason="G3 and G4 aren't scripted: they wait for X7")
def test_all_four_gates() -> None:
    """Replace this with the rest of the run: motor choice, a stall, a gearbox, a passing simulation."""
    pytest.fail("not written yet")
