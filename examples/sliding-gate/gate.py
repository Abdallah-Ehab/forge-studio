"""A small sliding gate as a list of Forge tool calls: a gearmotor with a pinion moves the gate by a rack, two
end switches tell the Arduino where it is, and a button opens and closes it.

Z is up, and the gate slides along X. The pinion has a pitch diameter of 16 mm. The rack is drawn as a plain
bar, and the motor's case is only its size.
"""

from collections.abc import Callable
from math import pi
from pathlib import Path
from typing import Any

from forge_core import workflow
from forge_core.schemas import Circuit, Gate, Proposal
from forge_core.store import ProjectStore, Workspace
from forge_core.units import q
from forge_electronics.circuit import add_component
from forge_electronics.reference import rail, wire
from forge_tools import ToolContext, call_tool

SKETCH = (Path(__file__).parent / "gate.ino").read_text()
MOTOR = "pololu-994"
TRAVEL = 120.0  # mm
LEAD = pi * 16  # mm of travel for a turn of the pinion
ALONG_Y = [0.5**0.5, -(0.5**0.5), 0.0, 0.0]

Call = Callable[..., dict[str, Any]]


def mm(value: float) -> dict[str, Any]:
    return {"value": value, "unit": "mm"}


def qty(value: float, unit: str) -> dict[str, Any]:
    return {"value": value, "unit": unit}


def place(x: float, y: float, z: float, rotation: list[float] | None = None) -> dict[str, Any]:
    return {"translation": {"value": [x, y, z], "unit": "mm"}, "rotation": rotation or [1, 0, 0, 0]}


def circuit() -> Circuit:
    c = Circuit(name="sliding gate")
    add_component(c, "generic-dc-source", "PS1", params={"output_voltage": q("6 V"), "max_current": q("3 A")})
    add_component(c, "arduino-uno-r3", "U1")
    add_component(c, "pololu-drv8833-carrier", "U2")
    add_component(c, MOTOR, "M1")
    add_component(c, "capacitor-electrolytic-generic", "C1", q("100 uF"))
    add_component(c, "pushbutton-generic", "SW1")
    add_component(c, "omron-ss-5gl", "SW2")
    add_component(c, "omron-ss-5gl", "SW3")
    nets = {
        "VM": "PS1.V+ U2.VIN C1.+", "MA": "U2.AOUT1 M1.M1", "MB": "U2.AOUT2 M1.M2",
        "OPEN": "U1.D9 U2.AIN1", "CLOSE": "U1.D10 U2.AIN2", "BUTTON": "U1.D2 SW1.1",
        "IS_OPEN": "U1.D3 SW2.NO", "IS_CLOSED": "U1.D4 SW3.NO",
        "GND": "PS1.V- U1.GND U2.GND C1.- SW1.2 SW2.COM SW3.COM",
    }  # fmt: skip
    wire(c, nets)
    rail(c, "VM", "6 V")
    return c


BASE = """from build123d import Box, Pos
def build():
    floor = Pos(60, 0, -2.5) * Box(300, 60, 5)
    guides = [Pos(60, y, 4) * Box(300, 4, 8) for y in (-6, 6)]
    posts = [Pos(x, 0, 45) * Box(8, 16, 90) for x in (-72, 192)]
    return floor + guides + posts
"""
GATE = """from build123d import Box, Pos
def build():
    return Pos(0, 0, 41) * Box(120, 5, 80) + Pos(0, 7, 31) * Box(120, 10, 5)
"""
PINION = "from build123d import Cylinder\ndef build():\n    return Cylinder(8, 8) - Cylinder(1.5, 8)\n"
GEARMOTOR = """from build123d import Box, Pos, Cylinder
def build():
    return Pos(0, 0, 18) * Box(12, 10, 26) + Pos(0, 0, 0) * Cylinder(1.5, 10)
"""


def parts(call: Call) -> None:
    for part, name, script, more in (
        ("base", "Base with guides", BASE, {"material": "pla"}),
        ("gate", "Gate with rack", GATE, {"material": "pla"}),
        ("pinion", "Pinion", PINION, {"material": "pla"}),
        ("gearmotor", "Gearmotor", GEARMOTOR, {"mass": qty(10, "g"), "component_id": MOTOR}),
    ):
        call("cad_create_part", part_id=part, name=name, script=script, **more)
    call("assembly_add_part", id="base", part_id="base")
    call("assembly_add_part", id="gate", part_id="gate")
    call("assembly_add_part", id="pinion", part_id="pinion", transform=place(60, 7, 20.5, ALONG_Y))
    call("assembly_add_part", id="gearmotor", part_id="gearmotor", transform=place(60, 11, 20.5, ALONG_Y))


def joints(call: Call) -> None:
    call("assembly_add_joint", id="floor", kind="fixed", child="base")
    call("assembly_add_joint", id="mount", kind="fixed", parent="base", child="gearmotor")
    call(
        "assembly_add_joint", id="slide", kind="prismatic", parent="base", child="gate", axis=[1, 0, 0],
        limits={"lower": mm(0), "upper": mm(TRAVEL)}, friction=qty(0.5, "N"),
    )  # fmt: skip
    call(
        "assembly_add_joint", id="turn", kind="revolute", parent="base", child="pinion", axis=[0, 1, 0],
        origin={"value": [60, 7, 20.5], "unit": "mm"}, friction=qty(1, "mN*m"),
    )  # fmt: skip
    call(
        "assembly_add_joint", id="rack", kind="screw", driver_joint_id="turn", driven_joint_id="slide",
        lead=mm(LEAD), efficiency=0.9,
    )  # fmt: skip
    call(
        "assembly_set_actuator", id="gate-motor", joint_id="turn", kind="dc_brushed", component_id=MOTOR,
        circuit_ref="M1",
    )  # fmt: skip


LINKS: list[dict[str, Any]] = [
    {"kind": "switch", "ref": "SW2", "joint_id": "slide", "pressed": "above", "at": mm(115)},
    {"kind": "switch", "ref": "SW3", "joint_id": "slide", "pressed": "below", "at": mm(5)},
]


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
    parts(call)
    joints(call)
    call("firmware_set", ref="U1", code=SKETCH)
    call("machine_link", links=LINKS)
    return store, call
