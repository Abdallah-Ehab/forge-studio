"""Versions of a part: offered by an agent, picked by the user, and never an approval."""

import threading
import time
from pathlib import Path
from typing import Any

import pytest
from forge_core import workflow
from forge_core.errors import Conflict, GateLocked, NotFound, ValidationFailed
from forge_core.schemas import Actor, Gate, Proposal, Stage
from forge_core.store import ProjectStore, Workspace
from forge_mechanical.geometry import bounding_box
from forge_tools import ToolContext, call_tool
from forge_tools.mechanical import mechanical_design_hash, part_shape

OPTIONS = [{"id": "a", "title": "One"}, {"id": "b", "title": "Two"}]
ROUND = "from build123d import Cylinder\ndef build(radius=20.0):\n    return Cylinder(radius, 4)"


def mm(value: float) -> dict[str, Any]:
    return {"value": value, "unit": "mm"}


THIN = {
    "id": "thin",
    "title": "Light",
    "pros": ["Prints fast"],
    "cons": ["Bends"],
    "parameters": {"thickness": mm(3)},
}
THICK = {"id": "thick", "title": "Stiff", "parameters": {"thickness": mm(9)}, "material": "petg"}
DISC = {"id": "disc", "title": "Round", "script": ROUND}


def call(store: ProjectStore, name: str, /, actor: Actor = "agent", **args: Any) -> dict[str, Any]:
    return call_tool(name, args, ToolContext(Workspace(store.root.parent), store.id, actor=actor))


@pytest.fixture
def store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> ProjectStore:
    """At the 3D design stage, with a plate in the assembly."""
    monkeypatch.setattr(workflow, "_check_evidence", lambda *_: None)
    store = Workspace(tmp_path / "projects").create("Bracket")
    for gate, stage in (
        (Gate.G1, Stage.CONCEPT),
        (Gate.G2, Stage.ELECTRONICS_SIM),
        (Gate.G3, Stage.ACTUATION_SELECTION),
    ):
        submit(store, gate, stage)
        workflow.decide(store, gate, "approve", f"p-{gate}", "a")
    call(store, "cad_create_part", part_id="base", name="Base", generator="plate")
    call(store, "assembly_add_part", id="base", part_id="base")
    return store


def submit(store: ProjectStore, gate: Gate, stage: Stage) -> None:
    made = {"id": f"p-{gate}", "gate": gate, "stage": stage, "title": "T", "options": OPTIONS}
    workflow.create_proposal(store, Proposal.model_validate(made), "agent")
    workflow.request_approval(store, f"p-{gate}", "agent")


def offer(store: ProjectStore, *variants: dict[str, Any]) -> dict[str, Any]:
    made = call(store, "cad_offer_variants", part_id="base", variants=list(variants or (THIN, THICK, DISC)),
                recommended_id="thick")  # fmt: skip
    return made["offer"]


def pick(store: ProjectStore, made: dict[str, Any], variant: str | None, **more: Any) -> dict[str, Any]:
    more = {"actor": "user", **more}
    args = {"part_id": "base", "offer_id": made["id"], "variant_id": variant}
    return call(store, "cad_pick_variant", **args, **more)["offer"]


def height(store: ProjectStore) -> float:
    box = bounding_box(part_shape(store, "base"))
    return box.max.m_as("mm")[2] - box.min.m_as("mm")[2]


def test_an_offer_changes_nothing_and_a_pick_changes_only_the_part(store: ProjectStore) -> None:
    before = mechanical_design_hash(store)
    made = offer(store)
    assert mechanical_design_hash(store) == before
    assert made["status"] == "open"
    thin, thick, disc = made["variants"]
    assert thin["mass"]["value"] < thick["mass"]["value"]
    assert thin["parameters"]["length"] == mm(80)  # complete, so that they compare
    assert disc["bounding_box"]["max"]["value"][0] == pytest.approx(20)
    assert all((store.root / v["glb"]).stat().st_size > 500 for v in made["variants"])

    decisions, project = store.list_decisions(), store.load_project()
    assert pick(store, made, "thick")["picked_id"] == "thick"
    assert height(store) == pytest.approx(9)
    part = store.load_part("base")
    assert (part.material, part.name, part.generator) == ("petg", "Base", "plate")
    assert mechanical_design_hash(store) != before
    assert store.list_decisions() == decisions
    assert store.load_project().approved_gates == project.approved_gates
    last = [e for e in store.events.read() if e.type == "variants.changed"][-1]
    assert (last.actor, last.data["status"]) == ("user", "picked")
    with pytest.raises(Conflict, match="already decided"):
        pick(store, made, "thin")


def test_another_shape_can_be_picked(store: ProjectStore) -> None:
    pick(store, offer(store), "disc")
    part = store.load_part("base")
    assert part.generator is None and part.script_path and part.parameters == {}
    assert height(store) == pytest.approx(4)


def test_only_the_user_picks(store: ProjectStore) -> None:
    made = offer(store)
    for actor in ("agent", "system"):
        with pytest.raises(ValidationFailed, match="only the user"):
            pick(store, made, "thin", actor=actor)
        with pytest.raises(ValidationFailed, match="only the user"):
            pick(store, made, None, actor=actor)
    assert call(store, "cad_get_variants", part_id="base")["offer"]["status"] == "open"
    assert height(store) == pytest.approx(5)


def test_none_of_them_with_a_comment(store: ProjectStore) -> None:
    out = pick(store, offer(store), None, comment=" Make it smaller ")
    assert (out["status"], out["comment"], out["picked_id"]) == ("declined", "Make it smaller", None)
    assert height(store) == pytest.approx(5)


def test_newer_changes_arent_undone_by_accident(store: ProjectStore) -> None:
    made = offer(store)
    call(store, "cad_set_dimensions", actor="user", part_id="base", values={"length": mm(100)})
    with pytest.raises(Conflict, match="has changed since") as info:
        pick(store, made, "thin")
    assert info.value.details["part_changed"]
    assert height(store) == pytest.approx(5)
    pick(store, made, "thin", replace_newer=True)
    assert height(store) == pytest.approx(3)
    assert call(store, "cad_get_dimensions", part_id="base")["dimensions"][0]["value"] == mm(80)


def test_a_newer_offer_replaces_the_older(store: ProjectStore) -> None:
    old, new = offer(store), offer(store, THIN, THICK)
    with pytest.raises(Conflict):
        pick(store, old, "thin")
    assert pick(store, new, "thin")["status"] == "picked"


@pytest.mark.parametrize(
    ("variants", "message"),
    [
        ([THIN], "invalid arguments"),
        ([THIN, {**THIN, "title": "Again"}], "its own id"),
        ([THIN, {**THIN, "id": "b"}, THICK], "same as an earlier one"),
        ([THICK, {"id": "bad", "title": "Bad", "parameters": {"thickness": mm(-1)}}], "'bad' can't be made"),
    ],
)
def test_bad_offers(store: ProjectStore, variants: list[dict[str, Any]], message: str) -> None:
    with pytest.raises(ValidationFailed, match=message):
        offer(store, *variants)
    assert call(store, "cad_get_variants", part_id="base")["offer"] is None


def test_picking_is_locked_while_an_approval_waits(store: ProjectStore) -> None:
    made = offer(store)
    submit(store, Gate.G4, Stage.MECH_SIM)
    with pytest.raises(GateLocked, match="waiting for your answer"):
        pick(store, made, "thin")
    assert height(store) == pytest.approx(5)
    assert store.load_project().pending_gate is Gate.G4
    assert pick(store, made, None)["status"] == "declined"  # this changes nothing in the design


def test_waiting_ends_with_the_pick(store: ProjectStore) -> None:
    made = offer(store)
    assert call(store, "cad_get_variants", part_id="base", timeout={"value": 0.1, "unit": "s"})["offer"][
        "status"
    ] == "open"  # fmt: skip
    timer = threading.Timer(0.5, lambda: pick(store, made, "thin"))
    timer.start()
    start = time.monotonic()
    out = call(store, "cad_get_variants", part_id="base", timeout={"value": 30, "unit": "s"})
    timer.join()
    assert out["offer"]["picked_id"] == "thin" and time.monotonic() - start < 20
    with pytest.raises(NotFound):
        call(store, "cad_get_variants", part_id="nothing")
