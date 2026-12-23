"""Pointing at a part, and reading the user's messages."""

import threading
from pathlib import Path
from typing import Any

import pytest
from forge_core import workflow
from forge_core.errors import ForgeError, NotFound, ValidationFailed
from forge_core.schemas import Gate
from forge_core.store import ProjectStore, Workspace
from forge_tools import ToolContext, call_tool
from forge_tools.spots import SpotIn, find_spot

SOON = {"value": 20, "unit": "s"}


def mm(value: float) -> dict[str, Any]:
    return {"value": value, "unit": "mm"}


def at(*xyz: float) -> dict[str, Any]:
    return {"value": list(xyz), "unit": "mm"}


@pytest.fixture
def box(tmp_path: Path) -> ProjectStore:
    """A lid that lies on a block."""
    return Workspace(tmp_path / "projects").create("Box")


@pytest.fixture
def call(box: ProjectStore) -> Any:
    def run(name: str, /, **args: Any) -> dict[str, Any]:
        return call_tool(name, args, ToolContext(Workspace(box.root.parent), box.id, actor="agent"))

    need = {"id": "R1", "text": "At most 20 mm high", "category": "constraint", "tags": ["geometry"],
            "comparator": "le", "target": mm(20)}  # fmt: skip
    run("requirements_set", requirements=[need])
    options = [{"id": "a", "title": "One"}, {"id": "b", "title": "Two"}]
    concept = run("proposal_create", title="T", options=options, recommended_option_id="a", kind="mechanical")
    concept = concept["proposal"]["id"]
    run("workflow_request_approval", proposal_id=concept)
    workflow.decide(box, Gate.G1, "approve", concept, "a")
    for name, height, z in (("block", 10, 0), ("lid", 3, 10)):
        sizes = {"length": mm(30), "width": mm(20), "height": mm(height)}
        run("cad_create_part", part_id=name, name=name, generator="box", parameters=sizes, material="pla")
        run("assembly_add_part", id=name, part_id=name, transform={"translation": at(0, 0, z)})
    return run


def write(store: ProjectStore, text: str, **data: Any) -> int:
    return store.events.append("user.message", {"text": text, **data}, "user").seq


def test_messages_are_read_once_and_waited_for(tmp_path: Path) -> None:
    project = Workspace(tmp_path / "projects").create("Demo")

    def run(name: str, **args: Any) -> dict[str, Any]:
        return call_tool(name, args, ToolContext(Workspace(project.root.parent), project.id))

    assert run("message_list") == {"messages": [], "left_out": 0}
    assert run("project_get_status")["last_message_seq"] == 0
    # A tool call that only mentions the type is no message.
    first = write(project, 'say "type":"user.message"')
    second = write(project, "two")
    assert run("project_get_status")["last_message_seq"] == second
    assert [m["seq"] for m in run("message_list")["messages"]] == [first, second]
    assert run("message_list", limit=1)["left_out"] == 1
    assert [m["text"] for m in run("message_list", after=first)["messages"]] == ["two"]
    assert run("message_list", after=second, timeout={"value": 20, "unit": "ms"})["messages"] == []
    user = threading.Timer(0.2, lambda: write(project, "three"))
    user.start()
    assert [m["text"] for m in run("message_list", after=second, timeout=SOON)["messages"]] == ["three"]
    user.join()


def test_a_spot_names_the_part_and_the_joint(box: ProjectStore, call: Any) -> None:
    screws = {"id": "lid-screws", "method": "screw_in_plastic", "size": "M3", "length": mm(10)}
    call("fasten_parts", **screws, instances=["lid", "block"], points=[at(-8, 0, 13), at(8, 0, 13)])
    face = call("cad_describe_point", part_id="block", instance_id="block", point=at(15, 8, 5))["spot"]
    assert (face["kind"], face["thickness"]["value"], face["normal"]) == ("flat", 30, [1, 0, 0])
    hole = next(h for h in box.load_part("lid").holes)
    middle = [(a + b) / 2 for a, b in zip(hole.start.m_as("mm"), hole.end.m_as("mm"), strict=True)]
    wall = at(middle[0] + hole.diameter.m_as("mm") / 2, *middle[1:])
    spot = call("cad_describe_point", part_id="lid", point=wall)["spot"]
    assert (spot["kind"], spot["joint"]) == ("hole", "lid-screws")
    assert spot["description"].endswith("made for the joint lid-screws")

    seq = write(box, "Bigger", spot=spot)
    assert call("message_list", after=seq - 1)["messages"][0]["spot"] == spot
    assert "cad_describe_point" not in {
        e.data["name"] for e in box.events.read() if e.type == "agent.tool_call"
    }


@pytest.mark.parametrize(
    ("change", "error"),
    [
        ({"part_id": "nope"}, NotFound),
        ({"instance_id": "nope"}, NotFound),
        ({"instance_id": "lid"}, ValidationFailed),
        ({"point": at(0, 0, 90)}, ValidationFailed),
    ],
)
def test_bad_spots(box: ProjectStore, call: Any, change: dict[str, Any], error: type[ForgeError]) -> None:
    good = {"part_id": "block", "instance_id": "block", "point": at(15, 0, 5)}
    assert find_spot(box, SpotIn.model_validate(good)).part_name == "block"
    with pytest.raises(error):
        find_spot(box, SpotIn.model_validate(good | change))
