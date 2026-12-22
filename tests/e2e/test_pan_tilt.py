"""The pan-tilt mount, driven by a scripted model through the built-in agent.

The model's tool calls go through MCP. The user acts through REST only: that is the only way past a gate.
Each part of the run starts from a copy of the project that the part before it left, approvals included.
"""

import asyncio
import importlib.util
import json
import shutil
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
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
design = load(EXAMPLE / "mechanical" / "design.py")

PROMPT = "Design a pan-tilt mount for a 300 g camera, at least 60 deg/s, 12 V, with an ESP32."

qty = design.qty


def motion(id: str, text: str, target: dict[str, Any], comparator: str = "ge") -> dict[str, Any]:
    fixed = {"category": "performance", "source": "user", "tags": ["motion"]}
    return {"id": id, "text": text, "metric": id, "target": target, "comparator": comparator, **fixed}


REQUIREMENTS = [
    motion("pan-speed", "Pan at 60 deg/s or faster", qty(60, "deg/s")),
    motion("tilt-speed", "Tilt at 60 deg/s or faster", qty(60, "deg/s")),
    motion("pan-range", "Pan by +/-90 deg", qty(180, "deg")),
    motion("tilt-up", "Tilt up to 45 deg", qty(45, "deg")),
    motion("tilt-down", "Tilt down to -45 deg", qty(-45, "deg"), "le"),
    motion("payload", "Carry a 300 g camera", qty(300, "g")),
    *circuit_design.REQUIREMENTS,
]
MEASUREMENTS = [
    {"requirement_id": "pan-speed", "quantity": "speed", "joint_id": "pan"},
    {"requirement_id": "tilt-speed", "quantity": "speed", "joint_id": "tilt"},
    {"requirement_id": "pan-range", "quantity": "travel", "joint_id": "pan"},
    {"requirement_id": "tilt-up", "quantity": "highest_position", "joint_id": "tilt"},
    {"requirement_id": "tilt-down", "quantity": "lowest_position", "joint_id": "tilt"},
    {"requirement_id": "payload", "quantity": "payload", "instance_id": "camera"},
]
SWEEP = ("mjsim_run_scenario", {"scenario": design.SWEEP, "measurements": MEASUREMENTS})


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


def motors(options: list[str], run_ids: list[str]) -> dict[str, Any]:
    titles = {"direct": "Stepper and servo, direct drive", "geared": "Stepper, and a small gearmotor at 3:1"}
    return {
        "title": "Motors",
        "options": [{"id": name, "title": titles[name]} for name in options],
        "recommended_option_id": "direct",
        "evidence_run_ids": run_ids,
        "assumptions": ["The stepper's curve is an estimate"],
    }


def final_design(run_id: str) -> dict[str, Any]:
    return {
        "title": "Final design",
        "options": [{"id": "final", "title": "Printed pan-tilt mount"}],
        "recommended_option_id": "final",
        "evidence_run_ids": [run_id],
        "assumptions": ["Parts are rigid"],
    }


ToolCalls = list[tuple[str, dict[str, Any]]]
CURVE = "calc_motor_curve"


def calls_of(build: Callable[[Any], Any], curves: Iterable[dict[str, Any]] = ()) -> ToolCalls:
    """The tool calls an example design makes, for the model to make instead. The example goes on with the
    given motor curves, one for each time it asks for one."""
    calls: ToolCalls = []
    known = iter(curves)

    def call(name: str, /, **args: Any) -> dict[str, Any]:
        calls.append((name, args))
        return next(known, {"points": [], "rotor_inertia": None}) if name == CURVE else {}

    build(call)
    return calls


def fit(set_motors: Callable[[Any], Any], *then: tuple[str, dict[str, Any]]) -> list[Step]:
    """Two steps: get the motor curves, then put those motors on their joints."""

    def attach(messages: Sequence[Message]) -> Any:
        calls = calls_of(set_motors, results(messages))
        return say("", *[c for c in calls if c[0] != CURVE], *then)

    return [say("", *[c for c in calls_of(set_motors) if c[0] == CURVE]), attach]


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
        self._since = max((e.seq for e in store.events.read()), default=0)

    async def idle(self) -> None:
        """Wait until the agent has stopped working since the last call."""
        async with asyncio.timeout(120):
            async for event in self.store.events.follow(self._since):
                self._since = event.seq
                if event.type == "agent.status" and event.data["state"] == "idle":
                    return

    async def _until_idle(self, act: Callable[[], Any]) -> None:
        (await act()).raise_for_status()
        await self.idle()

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
async def studio(folder: Path, model: ScriptedProvider, project_id: str | None) -> AsyncIterator[User]:
    workspace = Workspace(folder / "projects")
    transport = httpx.ASGITransport(app=create_app(workspace))
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8765") as http:
        if project_id is None:
            created = await http.post("/api/projects", json={"name": "Pan tilt", "description": PROMPT})
            project_id = str(created.json()["id"])
        store = workspace.open(project_id)
        user = User(http, store)
        agent = asyncio.create_task(serve(workspace, providers=lambda *_: model, limits=Limits(attempts=1)))
        try:
            await user.idle()  # until then, the agent may take a message for history
            yield user
        finally:
            agent.cancel()
            await asyncio.gather(agent, return_exceptions=True)


@dataclass
class Played:
    """One finished part of the run."""

    folder: Path
    project: dict[str, Any]  # as REST shows it
    seen: list[list[Message]]  # what the model was sent, per step
    events: list[Any]

    def refusal(self, step: int) -> str:
        """The error that the model got from its only call in the step before."""
        (result,) = self.seen[step][-1].tool_results
        assert result.is_error
        return result.text

    def decisions(self) -> list[tuple[str, str, str]]:
        found = [e for e in self.events if e.type == "gate.decided"]
        return [(e.actor, e.data["gate"], e.data["decision"]) for e in found]


def play(
    folder: Path, steps: list[Step], act: Callable[[User], Awaitable[None]], after: Played | None = None
) -> Played:
    """Let the user act while the model plays its steps, in a new project or in a copy of an earlier one."""
    if after:
        shutil.copytree(after.folder, folder, dirs_exist_ok=True)  # with the key that signed the approvals
    model = ScriptedProvider(steps)

    async def run() -> Played:
        async with studio(folder, model, after and after.project["id"]) as user:
            await act(user)
            project = (await user.http.get(f"/api/projects/{user.store.id}")).json()
            return Played(folder, project, model.seen, list(user.store.events.read()))

    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("FORGE_CONFIG_DIR", str(folder / "config"))
        patch.setenv("XDG_CONFIG_HOME", str(folder / "config"))
        patch.setenv("FORGE_PROJECTS_DIR", str(folder / "projects"))
        played = asyncio.run(run())
    assert len(model.seen) == len(steps)
    assert [e.data for e in played.events if e.type == "error"] == []
    return played


@pytest.fixture(scope="module")
def circuit_approved(tmp_path_factory: pytest.TempPathFactory) -> Played:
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

    async def act(user: User) -> None:
        await user.say(PROMPT)
        await user.decide("G1", "reject", feedback="Which one is quieter?")
        await user.decide("G1", "approve", option_id="mixed")  # not the recommended one
        await user.decide("G2", "approve")

    return play(tmp_path_factory.mktemp("circuit"), steps, act)


@pytest.fixture(scope="module")
def motors_approved(circuit_approved: Played, tmp_path_factory: pytest.TempPathFactory) -> Played:
    move = {"move_angle": qty(90, "deg"), "move_time": qty(1.5, "s"), "mass": design.grams(300)}
    loads = [
        {"kind": "rotary", "com_distance": design.mm(50), "vertical_axis": True, **move},
        {"kind": "rotary", "com_distance": design.mm(10), **move},
    ]
    evidence: list[str] = []

    def set_both(call: Any) -> None:
        design.set_pan_motor(call)
        design.set_tilt_motor(call)

    curves = [c for c in calls_of(set_both) if c[0] == CURVE]

    def size(messages: Sequence[Message]) -> Any:
        found = results(messages)
        calls: ToolCalls = []
        for load, curve in zip(found[:2], found[2:], strict=True):
            evidence.append(load["run_id"])
            args = {
                "load_torque": load["result"]["outputs"]["peak_torque"],
                "load_speed": qty(60, "deg/s"),
                "torque_speed_curve": curve["points"],
                "safety_factor": 2,
            }
            calls.append(("calc_motor_sizing", args))
        return say("", *calls)

    def propose_one(messages: Sequence[Message]) -> Any:
        sized = results(messages)
        assert [s["verdict"] for s in sized] == ["pass", "pass"]
        evidence.extend(s["run_id"] for s in sized)
        return say("", ("proposal_create", motors(["direct"], evidence)))

    steps: list[Step] = [
        say("", *[("calc_load_torque", {"load": load}) for load in loads], *curves),
        size,
        propose_one,
        submit,
        lambda _: say(
            "I'll add another option.", ("proposal_create", motors(["direct", "geared"], evidence))
        ),
        submit,
        say("Next, the parts."),
    ]

    async def act(user: User) -> None:
        await user.say("Go on with the motors.")
        await user.decide("G3", "approve", option_id="direct")

    return play(tmp_path_factory.mktemp("motors"), steps, act, after=circuit_approved)


def test_concept_and_circuit_gates(circuit_approved: Played) -> None:
    """G1: propose, get rejected with feedback, revise. G2: refused without evidence, then simulate."""
    seen = circuit_approved.seen
    assert json.loads(circuit_approved.refusal(2))["code"] == "GateLocked"
    assert "Which one is quieter?" in seen[4][-1].text
    assert "Chosen option: mixed" in seen[6][-1].text
    built = results(seen[7])
    assert built[-1]["ok"], built[-1]["issues"]
    assert "not enough evidence for G2" in circuit_approved.refusal(9)

    assert circuit_approved.project["stage"] == "ACTUATION_SELECTION"
    assert set(circuit_approved.project["approved_gates"]) == {"G1", "G2"}
    assert circuit_approved.decisions() == [
        ("user", "G1", "reject"),
        ("user", "G1", "approve"),
        ("user", "G2", "approve"),
    ]
    by_agent = [
        e
        for e in circuit_approved.events
        if e.type == "agent.tool_call" and e.data["name"] != "project_create"
    ]
    assert {e.actor for e in by_agent} == {"agent"}


def test_motor_gate(motors_approved: Played) -> None:
    """G3: refused with a single option, then approved with two."""
    assert "not enough evidence for G3" in motors_approved.refusal(4)
    assert "Chosen option: direct" in motors_approved.seen[6][-1].text
    assert motors_approved.project["stage"] == "MECH_DESIGN"
    assert set(motors_approved.project["approved_gates"]) == {"G1", "G2", "G3"}
    assert motors_approved.decisions()[-1] == ("user", "G3", "approve")


def test_design_gate(motors_approved: Played, tmp_path: Path) -> None:
    """G4: a motor stalls, a gearbox fixes it, but it isn't the approved motor. That one passes."""
    runs: list[dict[str, Any]] = []

    def small(call: Any) -> None:
        design.set_pan_motor(call)
        design.set_tilt_motor(call, design.UNDERSIZED)

    def geared(call: Any) -> None:
        design.set_tilt_motor(call, design.UNDERSIZED, gear_ratio=3)

    def note_run(messages: Sequence[Message]) -> dict[str, Any]:
        runs.extend(r["run"] for r in results(messages) if "run" in r)
        return runs[-1]

    fit_small, fit_geared, fit_servo = (
        fit(small, SWEEP),
        fit(geared, SWEEP),
        fit(design.set_tilt_motor, SWEEP, ("assembly_check_interference", {"sweep_steps": 3})),
    )

    def add_gears(messages: Sequence[Message]) -> Any:
        note_run(messages)
        return fit_geared[0]

    def propose(messages: Sequence[Message]) -> Any:
        return say("", ("proposal_create", final_design(note_run(messages)["id"])))

    steps: list[Step] = [
        say("First the parts.", *calls_of(design.build)),
        *fit_small,
        add_gears,
        fit_geared[1],
        propose,
        submit,
        *fit_servo,
        propose,
        submit,
        say("The design is done."),
    ]

    async def act(user: User) -> None:
        await user.say("Go on with the parts.")
        await user.decide("G4", "approve")

    played = play(tmp_path, steps, act, after=motors_approved)
    results(played.seen[1])  # every part was built
    stalled, with_gears, final = runs
    assert stalled["verdict"] == "fail"
    assert [(m["kind"], m["ref"]) for m in stalled["markers"]] == [("stall", "tilt_motor")]
    assert with_gears["verdict"] == "pass"

    refused = played.refusal(7)
    assert "not enough evidence for G4" in refused
    assert "'tilt_motor' has no circuit_ref" in refused
    assert "assembly_check_interference" in refused

    assert final["verdict"] == "pass"
    measured = {i for c in final["checks"] for i in c["requirement_ids"]}
    assert measured == {m["requirement_id"] for m in MEASUREMENTS}
    assert played.project["stage"] == "OUTPUTS"
    assert set(played.project["approved_gates"]) == {"G1", "G2", "G3", "G4"}
    assert played.decisions()[-1] == ("user", "G4", "approve")
