"""Temporary projects for the assessment, dimension and version tests. All of it goes through the real tools."""

import os
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).parent))

from forge_core import workflow  # noqa: E402
from forge_core.schemas import Gate, Proposal  # noqa: E402
from forge_core.store import Workspace  # noqa: E402
from forge_tools import ToolContext, call_tool  # noqa: E402
from seed import add_design, button_led  # noqa: E402


def main() -> None:
    assert "FORGE_PROJECTS_DIR" in os.environ and "FORGE_CONFIG_DIR" in os.environ, "use temporary folders"
    workspace = Workspace()
    lamp = workspace.create("Lamp draft")
    add_design(lamp, button_led())
    change = {"op": "set_value", "ref": "R1", "value": {"value": 22, "unit": "ohm"}}
    for name, args in (("bench_open", {}), ("bench_edit", {"operations": [change]})):
        call_tool(name, args, ToolContext(workspace, lamp.id, actor="user"))
    for name in sys.argv[1:]:
        parts(workspace, name)


def parts(workspace: Workspace, name: str) -> None:
    """At the 3D design stage: a plate that is used twice, a script without parameters and a bought servo."""
    store = workspace.create(name)

    def call(tool: str, /, **args: Any) -> None:
        call_tool(tool, args, ToolContext(workspace, store.id))

    options = [{"id": "a", "title": "One"}, {"id": "b", "title": "Two"}]
    workflow._check_evidence = lambda *_: None  # the evidence of a gate isn't the subject

    def approve(gate: str, stage: str) -> None:
        proposal = {"id": f"prop-{gate}", "gate": gate, "stage": stage, "title": gate, "options": options}
        workflow.create_proposal(store, Proposal.model_validate(proposal), "agent")
        workflow.request_approval(store, f"prop-{gate}", "agent")
        workflow.decide(store, Gate(gate), "approve", f"prop-{gate}", "a")

    for gate, stage in (("G1", "CONCEPT"), ("G2", "ELECTRONICS_SIM"), ("G3", "ACTUATION_SELECTION")):
        approve(gate, stage)

    if name == "Strength":
        arm = "from build123d import Box\ndef build(thickness=6):\n    return Box(100, 24, thickness)"
        call("cad_create_part", part_id="arm", name="Arm", script=arm, parameters={"thickness": {"value": 6, "unit": "mm"}})
        call("assembly_add_part", id="arm", part_id="arm")
        return
    script = "from build123d import Box\ndef build():\n    return Box(30, 30, 30)"
    call("cad_create_part", part_id="plate", name="Side plate", generator="plate")
    call("cad_create_part", part_id="cube", name="Cube", script=script)
    call("cad_create_part", part_id="servo", name="Servo", generator="hobby_servo", component_id="towerpro-mg996r")
    for instance, part, z in (("left", "plate", 0), ("right", "plate", 60), ("cube", "cube", 30), ("servo", "servo", 120)):
        place = {"translation": {"value": [0, 0, z], "unit": "mm"}, "rotation": [1, 0, 0, 0]}
        call("assembly_add_part", id=instance, part_id=part, transform=place)
    if name == "Finished":
        approve("G4", "MECH_SIM")


if __name__ == "__main__":
    main()
