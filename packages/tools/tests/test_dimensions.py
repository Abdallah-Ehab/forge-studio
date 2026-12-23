"""Changing a part's dimensions, through the real tools and gates."""

from pathlib import Path
from typing import Any

import pytest
from forge_core import workflow
from forge_core.errors import GateLocked, SandboxViolation, ValidationFailed
from forge_core.schemas import Gate, Proposal, Stage
from forge_core.store import ProjectStore, Workspace
from forge_mechanical.geometry import bounding_box
from forge_tools import ToolContext, call_tool
from forge_tools.dimensions import parts_lock
from forge_tools.mechanical import mechanical_design_hash, part_shape

OPTIONS = [{"id": "a", "title": "One"}, {"id": "b", "title": "Two"}]
SCRIPT = """
from build123d import Box
def build(width=30.0, height=10.0):
    if width < 5:
        raise ValueError("the wall would be too thin")
    return Box(width, 20, height)
"""


def mm(value: float) -> dict[str, Any]:
    return {"value": value, "unit": "mm"}


def approve(
    store: ProjectStore, gate: Gate, stage: Stage, monkeypatch: pytest.MonkeyPatch, **more: Any
) -> None:
    """The gate's evidence is not what these tests are about."""
    monkeypatch.setattr(workflow, "_check_evidence", lambda *_: None)
    made = Proposal.model_validate(
        {"id": f"p-{gate}", "gate": gate, "stage": stage, "title": "T", "options": OPTIONS, **more}
    )
    workflow.create_proposal(store, made, "agent")
    workflow.request_approval(store, made.id, "agent")
    workflow.decide(store, gate, "approve", made.id, "a")


@pytest.fixture
def fresh(tmp_path: Path) -> ProjectStore:
    return Workspace(tmp_path / "projects").create("Bracket")


@pytest.fixture
def store(fresh: ProjectStore, monkeypatch: pytest.MonkeyPatch) -> ProjectStore:
    """At the 3D design stage, with a plate in the assembly."""
    approve(fresh, Gate.G1, Stage.CONCEPT, monkeypatch)
    approve(fresh, Gate.G2, Stage.ELECTRONICS_SIM, monkeypatch)
    approve(fresh, Gate.G3, Stage.ACTUATION_SELECTION, monkeypatch)
    call(fresh, "cad_create_part", part_id="base", name="Base", generator="plate")
    call(fresh, "assembly_add_part", id="base", part_id="base")
    return fresh


def call(store: ProjectStore, name: str, /, **args: Any) -> dict[str, Any]:
    return call_tool(name, args, ToolContext(Workspace(store.root.parent), store.id, actor="user"))


def width(store: ProjectStore, part_id: str) -> float:
    box = bounding_box(part_shape(store, part_id))
    return box.max.m_as("mm")[0] - box.min.m_as("mm")[0]


def everything(store: ProjectStore) -> dict[str, bytes]:
    return {str(p): p.read_bytes() for p in (store.root / "mechanical").rglob("*") if p.is_file()}


def test_a_new_dimension_changes_the_part_and_makes_evidence_old(store: ProjectStore) -> None:
    call(store, "assembly_check_interference", sweep_steps=1)
    before = mechanical_design_hash(store)
    out = call(store, "cad_get_dimensions", part_id="base")
    assert (out["fixed"], out["locked"], out["used"]) == (None, None, 1)
    length = out["dimensions"][0]
    assert (length["name"], length["value"], length["minimum"]) == ("length", mm(80), 0)

    out = call(store, "cad_set_dimensions", part_id="base", values={"length": {"value": 12, "unit": "cm"}})
    assert out["dimensions"][0]["value"] == {"value": 12, "unit": "cm"}
    assert width(store, "base") == pytest.approx(120)
    assert mechanical_design_hash(store) != before
    event = [e for e in store.events.read() if e.type == "cad.part_updated"][-1]
    assert event.actor == "user" and event.data["bounding_box"]["max"]["value"][0] == pytest.approx(60)


@pytest.mark.parametrize(
    ("values", "message"),
    [
        ({"length": mm(-3)}, "length must be more than 0 mm"),
        ({"length": 5}, "needs a length with a unit"),
        ({"size": mm(5)}, "no dimension size"),
        ({"corner_radius": mm(40)}, "stays as it was. Reason: corner_radius must be below half"),
        ({"length": mm(3), "hole_spacing_x": mm(0.1), "hole_spacing_y": mm(20)}, "separate solids"),
        ({}, "invalid arguments"),
    ],
)
def test_bad_values_leave_the_part_as_it_was(
    store: ProjectStore, values: dict[str, Any], message: str
) -> None:
    before = everything(store)
    with pytest.raises(ValidationFailed, match=message):
        call(store, "cad_set_dimensions", part_id="base", values=values)
    assert everything(store) == before
    assert not [e for e in store.events.read() if e.type == "cad.part_updated"]


def test_a_script_with_parameters(store: ProjectStore) -> None:
    call(store, "cad_create_part", part_id="arm", name="Arm", script=SCRIPT)
    out = call(store, "cad_get_dimensions", part_id="arm")
    assert [d["name"] for d in out["dimensions"]] == ["width", "height"] and "mm" in out["notes"][0]
    call(store, "cad_set_dimensions", part_id="arm", values={"width": 45})
    assert width(store, "arm") == pytest.approx(45)
    before = everything(store)
    with pytest.raises((ValidationFailed, SandboxViolation), match="stays as it was.*wall would be too thin"):
        call(store, "cad_set_dimensions", part_id="arm", values={"width": 2})
    assert everything(store) == before


def test_parts_that_cant_be_changed_say_why(store: ProjectStore) -> None:
    plain = "from build123d import Box\ndef build():\n    return Box(10, 10, 10)"
    call(store, "cad_create_part", part_id="cube", name="Cube", script=plain)
    call(store, "cad_create_part", part_id="servo", name="Servo", generator="hobby_servo",
         component_id="towerpro-mg996r")  # fmt: skip
    for part_id, reason in (("cube", "no named dimensions"), ("servo", "bought part")):
        assert reason in call(store, "cad_get_dimensions", part_id=part_id)["fixed"]
        with pytest.raises(ValidationFailed, match=reason):
            call(store, "cad_set_dimensions", part_id=part_id, values={"length": mm(20)})


def test_locks_are_explained(store: ProjectStore, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    waiting = {"id": "p-last", "gate": "G4", "stage": "MECH_SIM", "title": "T", "options": OPTIONS}
    workflow.create_proposal(store, Proposal.model_validate(waiting), "agent")
    workflow.request_approval(store, "p-last", "agent")
    lock = parts_lock(store)
    assert lock and "waiting for your answer" in lock.reason and lock.reopen is None
    with pytest.raises(GateLocked):
        call(store, "cad_set_dimensions", part_id="base", values={"length": mm(90)})

    workflow.decide(store, Gate.G4, "approve", "p-last", "a")
    lock = parts_lock(store)
    assert lock and "Final design is approved" in lock.reason and lock.reopen is Gate.G4
    with pytest.raises(GateLocked):
        call(store, "cad_set_dimensions", part_id="base", values={"length": mm(90)})
    workflow.reopen(store, Gate.G4)
    assert parts_lock(store) is None

    early = Workspace(tmp_path / "projects").create("Early")
    lock = parts_lock(early)
    assert lock and "after Concept is approved" in lock.reason and lock.reopen is None
    approve(early, Gate.G1, Stage.CONCEPT, monkeypatch, kind="circuit")
    lock = parts_lock(early)
    assert lock and "without 3D parts" in lock.reason and lock.reopen is Gate.G1
