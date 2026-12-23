"""A small watch: a project that is only 3D parts, proven by measuring them."""

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from forge_core import workflow
from forge_core.errors import ForgeError, GateLocked, ValidationFailed
from forge_core.schemas import Gate, Stage
from forge_core.store import ProjectStore, Workspace
from forge_tools import ToolContext, call_tool

CASE = """
from build123d import Box, Cylinder, Pos

def build(diameter=38.0, height=8.0):
    body = Cylinder(diameter / 2, height) - Pos(0, 0, 1) * Cylinder(16, height)
    for x in (-11.5, 11.5):
        for y in (-19, 19):
            body += Pos(x, y, 0) * Box(3, 7, 4)
    return body
"""
CROWN = (
    "from build123d import Cylinder, Rot\ndef build(d=6.0):\n    return Rot(0, 90, 0) * Cylinder(d / 2, 3)\n"
)
HAND = """
from build123d import Box, Pos

def build(length=14.0):
    return Pos(length / 2, 0, 0) * Box(length, 1, 0.2)
"""
GLASS = "from build123d import Cylinder\ndef build(d=31.9):\n    return Cylinder(d / 2, 1)\n"
PLATE = """
from build123d import Box, Cylinder, Pos

def build():
    return Box(40, 20, 3) - Pos(-10, 0, 0) * Cylinder(2, 9) - Pos(10, 0, 0) * Cylinder(3, 9)
"""


def mm(value: float) -> dict[str, Any]:
    return {"value": value, "unit": "mm"}


def at(*xyz: float) -> dict[str, Any]:
    return {"value": list(xyz), "unit": "mm"}


def need(
    name: str, target: Any, comparator: str = "le", tags: tuple[str, ...] = ("geometry",)
) -> dict[str, Any]:
    return {
        "id": name, "text": name, "category": "constraint", "target": target, "comparator": comparator,
        "tolerance": mm(0.05), "tags": list(tags),
    }  # fmt: skip


NEEDS = [
    need("diameter", mm(38), "eq"), need("thickness", mm(9.5)), need("lugs", mm(20), "eq"),
    need("crown", mm(6), "eq"), need("clearance", mm(0.2), "ge"),
    need("sealed", {"value": 10, "unit": "bar"}, "ge", ()),
]  # fmt: skip
MEASURES = {
    "diameter": {"kind": "size", "axis": "x", "without": ["crown"]},
    "thickness": {"kind": "size", "axis": "z"},
    "lugs": {"kind": "face_distance", "instance_a": "case", "point_a": at(-10, 21, 0.5),
             "instance_b": "case", "point_b": at(10, 21, 0.5)},
    "crown": {"kind": "diameter", "instance": "crown", "surface": "outside"},
    "clearance": {"kind": "gap", "instance_a": "hand", "instance_b": "glass"},
}  # fmt: skip


@pytest.fixture
def store(tmp_path: Path) -> ProjectStore:
    return Workspace(tmp_path / "projects").create("Watch")


@pytest.fixture
def call(store: ProjectStore) -> Callable[..., dict[str, Any]]:
    def run(name: str, /, **args: Any) -> dict[str, Any]:
        return call_tool(name, args, ToolContext(Workspace(store.root.parent), store.id, actor="agent"))

    return run


def ask(call: Callable[..., dict[str, Any]], **proposal: Any) -> str:
    options = [{"id": "a", "title": "One"}, {"id": "b", "title": "Two"}]
    made = call("proposal_create", title="T", options=options, recommended_option_id="a", **proposal)
    call("workflow_request_approval", proposal_id=made["proposal"]["id"])
    return made["proposal"]["id"]


def problems(call: Callable[..., dict[str, Any]], **proposal: Any) -> str:
    with pytest.raises(ValidationFailed) as error:
        ask(call, **proposal)
    return " ".join(error.value.details["problems"])


def measure(call: Callable[..., dict[str, Any]], *names: str) -> dict[str, Any]:
    chosen = names or tuple(MEASURES)
    wanted = [{"requirement_id": n, "measure": MEASURES[n]} for n in chosen]
    return call("cad_check_requirements", measurements=wanted)


def build(call: Callable[..., dict[str, Any]], glass_z: float = 4.5) -> None:
    for name, script in (("case", CASE), ("crown", CROWN), ("hand", HAND), ("glass", GLASS)):
        call("cad_create_part", part_id=name, name=name, script=script, material="stainless_steel")
    for name, xyz in (
        ("case", (0, 0, 0)),
        ("crown", (20.6, 0, 0)),
        ("hand", (0, 0, 3.5)),
        ("glass", (0, 0, glass_z)),
    ):
        call("assembly_add_part", id=name, part_id=name, transform={"translation": at(*xyz)})
    call(
        "assembly_add_joint",
        id="turn",
        kind="revolute",
        parent="case",
        child="hand",
        origin=at(0, 0, 0),
        axis=[0, 0, 1],
    )


def test_a_watch_from_idea_to_files(store: ProjectStore, call: Callable[..., dict[str, Any]]) -> None:
    call("requirements_set", requirements=NEEDS)
    workflow.decide(store, Gate.G1, "approve", ask(call, kind="mechanical"))
    assert store.load_project().stage is Stage.MECH_DESIGN
    with pytest.raises(GateLocked, match="isn't part of this project"):
        call("circuit_connect", net="GND", pins=[])

    build(call)
    out = measure(call)
    assert out["failed"] == []
    values = {c["requirement_ids"][0]: c["actual"]["value"] for c in out["run"]["checks"]}
    assert values == pytest.approx(
        {"diameter": 38, "thickness": 9, "lugs": 20, "crown": 6, "clearance": 0.4}, abs=1e-3
    )
    assert "without crown" in out["run"]["checks"][0]["name"]
    run = out["run"]["id"]
    assert "run assembly_check_interference" in problems(call, evidence_run_ids=[run])
    call("assembly_check_interference", sweep_steps=1)
    assert "at least 19 sweep_steps" in problems(call, evidence_run_ids=[run])
    assert call("assembly_check_interference")["report"]["ok"]
    partial = measure(call, "diameter")["run"]["id"]
    assert "requirement clearance" in problems(call, evidence_run_ids=[partial])
    assert "cite a completed" in problems(call)

    workflow.decide(store, Gate.G4, "approve", ask(call, evidence_run_ids=[run]))
    assert store.load_project().stage is Stage.OUTPUTS
    assert call("outputs_export")["files"]


def test_what_a_watch_is_refused_for(store: ProjectStore, call: Callable[..., dict[str, Any]]) -> None:
    call("requirements_set", requirements=NEEDS)
    workflow.decide(store, Gate.G1, "approve", ask(call, kind="mechanical"))
    build(call, glass_z=5.6)  # too thick
    out = measure(call)
    assert out["run"]["verdict"] == "fail" and out["failed"][0].startswith("thickness")
    call("assembly_check_interference")
    assert "cite a completed" in problems(call, evidence_run_ids=[out["run"]["id"]])

    call("assembly_move_part", instance_id="glass", transform={"translation": at(0, 0, 4.0)})
    assert measure(call, "clearance")["run"]["checks"][0]["actual"]["value"] == 0  # they overlap
    assert not call("assembly_check_interference")["report"]["ok"]
    assert "parts overlap" in problems(call, evidence_run_ids=[measure(call, "thickness")["run"]["id"]])
    call("assembly_check_interference", ignore_pairs=[["hand", "glass"]])
    told = {"evidence_run_ids": [measure(call, "thickness")["run"]["id"]]}
    assert "was ignored" in problems(call, **told)
    assert "was ignored" not in problems(call, **told, assumptions=["hand and glass overlap on purpose"])

    good = measure(call, "thickness")["run"]["id"]
    call("cad_update_part", part_id="case", parameters={"diameter": mm(39)})
    assert "older design" in problems(call, evidence_run_ids=[good])


def test_a_hand_is_turned_all_the_way(store: ProjectStore, call: Callable[..., dict[str, Any]]) -> None:
    call("requirements_set", requirements=NEEDS)
    workflow.decide(store, Gate.G1, "approve", ask(call, kind="mechanical"))
    build(call)
    call(
        "cad_create_part",
        part_id="post",
        name="post",
        script="from build123d import Box\ndef build():\n    return Box(0.5, 0.5, 2)\n",
    )
    call("assembly_add_part", id="post", part_id="post", transform={"translation": at(-7.07, 7.07, 3)})
    hits = call("assembly_check_interference")["report"]["interferences"]
    assert [{h["a"], h["b"]} for h in hits] == [{"hand", "post"}]


def test_measuring_the_wrong_thing_is_explained(
    store: ProjectStore, call: Callable[..., dict[str, Any]]
) -> None:
    call("requirements_set", requirements=NEEDS)
    workflow.decide(store, Gate.G1, "approve", ask(call, kind="mechanical"))
    build(call)

    def fails(requirement: str, **m: Any) -> str:
        with pytest.raises(ForgeError) as error:
            call("cad_check_requirements", measurements=[{"requirement_id": requirement, "measure": m}])
        return error.value.message

    call("cad_create_part", part_id="plate", name="plate", script=PLATE)
    call("assembly_add_part", id="plate", part_id="plate", transform={"translation": at(0, 0, 30)})
    hole = {"kind": "diameter", "instance": "plate", "surface": "hole"}
    assert "several" in fails("crown", **hole)
    for which in ({"near": at(10, 0, 30)}, {"roughly": mm(5.5)}):
        found = [{"requirement_id": "crown", "measure": {**hole, **which}}]
        assert call("cad_check_requirements", measurements=found)["run"]["checks"][0]["actual"] == mm(6)
    assert "no hole" in fails("crown", kind="diameter", instance="crown", surface="hole")
    faces = {"kind": "face_distance", "instance_a": "case", "instance_b": "case"}
    assert "nearest is" in fails("lugs", **faces, point_a=at(0, 0, 60), point_b=at(10, 21, 0.5))
    assert "on an edge" in fails("lugs", **faces, point_a=at(-10, 21, 2), point_b=at(10, 21, 0.5))
    assert "parallel" in fails("lugs", **faces, point_a=at(-11.5, 21, 2), point_b=at(10, 21, 0.5))
    assert "can't compare" in fails("sealed", kind="size", axis="x")


@pytest.mark.parametrize(
    ("needs", "kind", "why"),
    [
        (
            [need("a", mm(1), tags=("motion",))],
            "mechanical",
            "nothing checks requirements tagged 'motion': a",
        ),
        ([need("a", mm(1), tags=("electrical",))], "mechanical", "tagged 'electrical': a"),
        ([need("a", mm(1))], "circuit", "tagged 'geometry': a"),
        ([need("a", "round")], "mechanical", "needs a target in mm or g"),
        ([need("a", mm(1), tags=())], "mechanical", "at least one requirement 'geometry'"),
    ],
)
def test_a_concept_cannot_promise_what_nothing_checks(
    call: Callable[..., dict[str, Any]], needs: list[Any], kind: str, why: str
) -> None:
    call("requirements_set", requirements=needs)
    assert why in problems(call, kind=kind)
