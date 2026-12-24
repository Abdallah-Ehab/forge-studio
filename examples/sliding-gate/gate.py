"""The ready-made example "Sliding gate" as a design with approved gates, for tests: a gearmotor with a pinion
moves the gate by a rack, two end switches tell the Arduino where it is, and a button opens and closes it.
"""

from collections.abc import Callable
from typing import Any

from forge_core import workflow
from forge_core.schemas import Circuit, Gate, Proposal
from forge_core.store import ProjectStore, Workspace
from forge_electronics.reference import rail
from forge_tools import ToolContext, call_tool
from forge_tools.examples import build, build_machine, find_example

Call = Callable[..., dict[str, Any]]


def mm(value: float) -> dict[str, Any]:
    return {"value": value, "unit": "mm"}


def qty(value: float, unit: str) -> dict[str, Any]:
    return {"value": value, "unit": unit}


EXAMPLE = find_example("sliding-gate")
SKETCH = EXAMPLE.code["U1"]
LINKS: list[dict[str, Any]] = [
    {"kind": "switch", "ref": "SW2", "joint_id": "slide", "pressed": "above", "at": mm(115)},
    {"kind": "switch", "ref": "SW3", "joint_id": "slide", "pressed": "below", "at": mm(5)},
]


def circuit() -> Circuit:
    c = build(EXAMPLE.parts, EXAMPLE.nets)
    rail(c, "VM", "6 V")
    return c


def press(at: float, control: str = "SW1.active") -> list[dict[str, Any]]:
    """Somebody presses a button for a fifth of a second."""
    return [
        {"at": qty(at, "s"), "changes": [{"control": control, "value": True}]},
        {"at": qty(at + 0.2, "s"), "changes": [{"control": control, "value": False}]},
    ]


def for_tests(workspace: Workspace, name: str = "Sliding gate") -> tuple[ProjectStore, Call]:
    """The finished gate, for tests in a TEMPORARY folder only: it plays the user who approves the gates, and
    skips their evidence."""
    store = workspace.create(name)

    def call(tool: str, /, **args: Any) -> dict[str, Any]:
        return call_tool(tool, args, ToolContext(workspace, store.id))

    design = circuit()
    with store.edit_circuit() as target:
        target.components, target.nets, target.rails = design.components, design.nets, design.rails
    options = [{"id": "a", "title": "One"}, {"id": "b", "title": "Two"}]
    check, workflow._check_evidence = workflow._check_evidence, lambda *_: None
    try:
        for gate, stage in (("G1", "CONCEPT"), ("G2", "ELECTRONICS_SIM"), ("G3", "ACTUATION_SELECTION")):
            made = {"id": f"prop-{gate}", "gate": gate, "stage": stage, "title": gate, "options": options}
            workflow.create_proposal(store, Proposal.model_validate(made), "agent")
            workflow.request_approval(store, made["id"], "agent")
            workflow.decide(store, Gate(gate), "approve", made["id"], "a")
    finally:
        workflow._check_evidence = check
    build_machine(ToolContext(workspace, store.id), EXAMPLE)
    call("firmware_set", ref="U1", code=SKETCH)
    return store, call
