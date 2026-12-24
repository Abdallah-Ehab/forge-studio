"""A lamp in a printed case: a circuit and 3D parts, without motors."""

import copy
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from forge_core import workflow
from forge_core.errors import ValidationFailed
from forge_core.schemas import Circuit, Gate, Stage
from forge_core.store import ProjectStore, Workspace
from forge_core.units import q
from forge_electronics.circuit import add_component
from forge_electronics.reference import wire
from forge_mechanical.enclosure import CaseContents, CaseStyle, plan_case
from forge_tools import ToolContext, call_tool

Call = Callable[..., dict[str, Any]]


def mm(value: float) -> dict[str, Any]:
    return {"value": value, "unit": "mm"}


def item(
    name: str, x: float, y: float, size: tuple[float, float, float], opening: str, **more: Any
) -> dict[str, Any]:
    dims = dict(zip(("size_x", "size_y", "height"), map(mm, size), strict=True))
    return {"name": name, "refs": [name], "x": mm(x), "y": mm(y), **dims, "opening": opening, **more}


CONTENTS: dict[str, Any] = {
    "boards": [
        {
            "id": "board", "source": "measured by the user", "size_x": mm(60), "size_y": mm(40),
            "holes": [{"x": mm(x), "y": mm(y)} for x in (-26, 26) for y in (-16, 16)],
            "items": [
                item("J1", -26, 0, (9, 9, 7), "left"),
                item("SW1", 0, -17, (6, 6, 5), "front"),
                item("D1", 15, 5, (5, 5, 9), "top"),
            ],
        }
    ],
    "outside": {"PS1": "a phone charger"},
}  # fmt: skip


def lamp() -> Circuit:
    circuit = Circuit()
    add_component(circuit, "generic-dc-source", "PS1")
    add_component(circuit, "screw-terminal-2-generic", "J1")
    add_component(circuit, "pushbutton-generic", "SW1")
    add_component(circuit, "resistor-generic", "R1", q("220 ohm"))
    add_component(circuit, "kingbright-wp7113id", "D1")
    one, two = (p.id for p in circuit.components[1].pins)
    nets = {
        "5V": f"PS1.V+ J1.{one} SW1.1",
        "ON": "SW1.2 R1.1",
        "LED": "R1.2 D1.A",
        "GND": f"PS1.V- J1.{two} D1.K",
    }
    wire(circuit, nets)
    return circuit


@pytest.fixture
def store(tmp_path: Path) -> ProjectStore:
    return Workspace(tmp_path / "projects").create("Lamp in a case")


@pytest.fixture
def call(store: ProjectStore) -> Call:
    def run(name: str, /, **args: Any) -> dict[str, Any]:
        return call_tool(name, args, ToolContext(Workspace(store.root.parent), store.id, actor="agent"))

    return run


def ask(call: Call, **proposal: Any) -> str:
    options = [{"id": "a", "title": "One"}, {"id": "b", "title": "Two"}]
    made = call("proposal_create", title="T", options=options, recommended_option_id="a", **proposal)
    call("workflow_request_approval", proposal_id=made["proposal"]["id"])
    return made["proposal"]["id"]


def problems(call: Call, **proposal: Any) -> str:
    with pytest.raises(ValidationFailed) as error:
        ask(call, **proposal)
    return " ".join(error.value.details["problems"])


def start(store: ProjectStore, call: Call) -> None:
    """Up to the 3D design, through the real gates."""
    need = {"id": "R1", "text": "The LED gets at most 20 mA", "category": "performance",
            "tags": ["electrical"],            "metric": "peak I(D1)", "comparator": "le",
            "target": {"value": 20, "unit": "mA"}}  # fmt: skip
    call("requirements_set", requirements=[need])
    workflow.decide(store, Gate.G1, "approve", ask(call, kind="case"))
    circuit = lamp()
    with store.edit_circuit() as design:
        design.components, design.nets, design.rails = circuit.components, circuit.nets, circuit.rails
    run = call("spice_run", title="On", analysis={"kind": "op"})["run"]
    workflow.decide(store, Gate.G2, "approve", ask(call, evidence_run_ids=[run["id"]]))
    assert store.load_project().stage is Stage.MECH_DESIGN


def test_a_lamp_in_a_case_from_idea_to_files(store: ProjectStore, call: Call) -> None:
    start(store, call)
    made = call("case_create", contents=CONTENTS)
    checked = call("case_check")
    assert checked["failed"] == []
    assert any("measured by the user" in a for a in checked["run"]["assumptions"])
    assert any("PS1 is outside the case" in a for a in checked["run"]["assumptions"])
    size = call("assembly_get")
    assert {i["id"] for i in size["assembly"]["instances"]} == {"case-base", "case-lid", "board"}
    box = store.load_part("case-base").bounding_box
    assert box is not None
    assert box.max.value[0] - box.min.value[0] == pytest.approx(made["outside_size"]["value"][0], abs=0.01)

    run = checked["run"]["id"]
    assert "assembly_check_interference" in problems(call, evidence_run_ids=[run])
    assert call("assembly_check_interference")["report"]["ok"]
    assert "case_check" in problems(call)
    workflow.decide(store, Gate.G4, "approve", ask(call, evidence_run_ids=[run]))
    assert store.load_project().stage is Stage.OUTPUTS
    printed = {
        Path(f).stem for f in call("outputs_export", contents=["print"])["files"] if f.endswith(".stl")
    }
    assert printed == {"case-base", "case-lid"}


def test_a_changed_case_is_checked_as_it_is(store: ProjectStore, call: Call) -> None:
    start(store, call)
    call("case_create", contents=CONTENTS)
    good = call("case_check")["run"]["id"]
    script = store.resolve(store.load_part("case-base").script_path or "").read_text()
    cuts = next(line for line in script.splitlines() if line.startswith("CUTS"))
    call("cad_update_part", part_id="case-base", script=script.replace(cuts, "CUTS = []"))
    failed = " ".join(call("case_check")["failed"])
    assert "J1 can be reached from the left" in failed and "SW1 can be reached from the front" in failed
    assert "D1 can be reached" not in failed
    call("assembly_check_interference")
    assert "current design" in problems(call, evidence_run_ids=[good])

    call("case_create", contents=CONTENTS)
    call(
        "assembly_move_part",
        instance_id="case-lid",
        transform={"translation": {"value": [0, 0, 60], "unit": "mm"}},
    )
    assert "the lid closes" in " ".join(call("case_check")["failed"])
    for at, wrong in (([0, 0, 8], "board rests"), ([2, 0, 6.4], "board fits")):
        call(
            "assembly_move_part", instance_id="board", transform={"translation": {"value": at, "unit": "mm"}}
        )
        failed = " ".join(call("case_check")["failed"])
        assert wrong in failed and "board can be screwed down" in failed


def test_what_the_user_has_to_reach_cannot_be_forgotten(store: ProjectStore, call: Call) -> None:
    with store.edit_circuit() as design:
        circuit = lamp()
        design.components, design.nets, design.rails = circuit.components, circuit.nets, circuit.rails
    from forge_tools.cases import listing_problems

    def told(change: Callable[[dict[str, Any]], None]) -> tuple[str, str]:
        contents = copy.deepcopy(CONTENTS)
        change(contents)
        found, remarks = listing_problems(store, CaseContents.model_validate(contents))
        return " ".join(found), " ".join(remarks)

    items = lambda c: c["boards"][0]["items"]  # noqa: E731
    assert told(lambda c: None)[0] == ""
    assert "SW1 is a switch" in told(lambda c: items(c).pop(1))[0]
    assert "D1 is a LED" in told(lambda c: items(c)[2].update(opening="inside"))[0]
    assert (
        "only for testing"
        in told(lambda c: items(c)[2].update(opening="inside", reason="only for testing"))[1]
    )
    assert "not in the circuit: X9" in told(lambda c: c["outside"].update(X9="?"))[0]


def test_an_opening_at_a_corner_screw_is_explained() -> None:
    contents = copy.deepcopy(CONTENTS)
    contents["boards"][0]["items"][0]["y"] = mm(-15)
    with pytest.raises(ValidationFailed, match="too close to a corner screw"):
        plan_case(CaseContents.model_validate(contents), CaseStyle())


def test_a_lid_that_snaps_on(store: ProjectStore, call: Call, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FORGE_CONFIG_DIR", str(store.root.parent.parent / "config"))
    start(store, call)
    snaps = {"closing": "snaps"}
    with pytest.raises(ValidationFailed, match=r"too low .* Raise the standoff by 0.2 mm"):
        call("case_create", contents=CONTENTS, style=snaps)
    assert store.list_parts() == []

    made = call("case_create", contents=CONTENTS, style={**snaps, "standoff": mm(9)})
    notes = " ".join(made["notes"])
    assert "4 hooks" in notes and "which is less" in notes  # long enough to be printed standing up
    assert call("case_check")["failed"] == [] and call("fasten_check")["failed"] == []
    assert call("assembly_check_interference")["report"]["ok"]
    for n in ("case-base", "case-lid"):
        box = store.load_part(n).bounding_box
        assert box is not None
        size = [round(b - a, 3) for a, b in zip(box.min.value, box.max.value, strict=True)]
        assert size[:2] == made["outside_size"]["value"][:2]
        assert "ear" not in store.load_part(n).parameters
    assert "case_check" in problems(call)

    call("case_create", contents=CONTENTS)  # back to screws
    assert store.load_part("case-lid").snaps == [] and call("case_check")["failed"] == []


def test_hooks_keep_away_from_openings() -> None:
    contents = copy.deepcopy(CONTENTS)
    style = CaseStyle(closing="snaps")
    plan = plan_case(CaseContents.model_validate(contents), style)
    assert plan.lid_joint is not None and plan.lid_joint.snap is not None
    front = [
        p.value[0]
        for p, way in zip(plan.lid_joint.points, plan.lid_joint.snap.toward, strict=True)
        if way[1] == -1
    ]
    assert front and all(abs(x) > 3 + 4 for x in front)  # SW1 is 6 mm wide, in the middle
    for x, side in ((0, "front"), (0, "left")):
        wide = item("X", x, 0, (58, 38, 5), side)
        contents["boards"][0]["items"].append(wide)
    with pytest.raises(ValidationFailed, match="no two opposite walls"):
        plan_case(CaseContents.model_validate(contents), style)
