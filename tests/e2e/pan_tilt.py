"""The pan-tilt mount as data and as a run of tool calls, for end-to-end tests.

The examples hold the design itself; this adds what an agent says at each gate. Used by `test_pan_tilt.py` and
the browser test in `apps/web/tests/e2e`. Importing it does nothing and needs no pytest.
"""

import importlib.util
from collections.abc import Callable, Iterator
from pathlib import Path
from types import ModuleType
from typing import Any

EXAMPLE = Path(__file__).resolve().parents[2] / "examples" / "pan-tilt"


def load(path: Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location(path.stem, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


circuit_design = load(EXAMPLE / "electronics" / "circuit_design.py")
design = load(EXAMPLE / "mechanical" / "design.py")
qty = design.qty

PROMPT = "Design a pan-tilt mount for a 300 g camera, at least 60 deg/s, 12 V, with an ESP32."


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
_MOVE = {"move_angle": qty(90, "deg"), "move_time": qty(1.5, "s"), "mass": design.grams(300)}
LOADS = [  # pan, tilt
    {"kind": "rotary", "com_distance": design.mm(50), "vertical_axis": True, **_MOVE},
    {"kind": "rotary", "com_distance": design.mm(10), **_MOVE},
]


# --- Proposals ------------------------------------------------------------------------------------


def concept(title: str, recommended: str) -> dict[str, Any]:
    return {
        "title": title,
        "options": [
            {"id": "servo", "title": "Two servos", "pros": ["cheap"], "cons": ["pan range is limited"]},
            {"id": "mixed", "title": "Stepper pan, servo tilt", "pros": ["full pan"], "cons": ["heavier"]},
        ],
        "recommended_option_id": recommended,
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


def motors(
    options: list[str], run_ids: list[str], scores: dict[str, dict[str, float]] | None = None
) -> dict[str, Any]:
    titles = {"direct": "Stepper and servo, direct drive", "geared": "Stepper, and a small gearmotor at 3:1"}
    return {
        "title": "Motors",
        "options": [
            {"id": name, "title": titles[name], "scores": (scores or {}).get(name, {})} for name in options
        ],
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


# --- The whole run --------------------------------------------------------------------------------

# `apps/web/tests/e2e/journey.spec.ts` looks for the option and run titles, the verdicts and the number of
# evidence runs per gate. Tell its owner before changing any of them.


def script(call: Callable[..., dict[str, Any]]) -> Iterator[str]:
    """Design the mount in a new project. `call(tool_name, **arguments)` runs one tool, returns its result as
    a dict and raises if it fails. It adds `project_id` for the tools that take one; some refuse it.

    Yields the name of each gate once its approval has been requested. Resume it when the user has approved
    the recommended option; the script itself never decides. Motion runs are titled "Direct drive" (the small
    tilt motor stalls), "3:1 gears" (that fixes it) and "Final design" (the approved servo, cited at G4).
    """

    def ask(proposal: dict[str, Any]) -> None:
        made = call("proposal_create", **proposal)["proposal"]
        call("workflow_request_approval", proposal_id=made["id"])

    def simulate(title: str, verdict: str) -> str:
        out = call("mjsim_run_scenario", title=title, scenario=design.SWEEP, measurements=MEASUREMENTS)
        return passed(out["run"], verdict)

    call("requirements_set", requirements=REQUIREMENTS)
    ask(concept("Concepts", "mixed"))
    yield "G1"

    circuit_design.build(call)
    ask(circuit([passed(circuit_design.simulate(call)["run"])]))
    yield "G2"

    ask(motors(["direct", "geared"], *_size_motors(call)))
    yield "G3"

    design.build(call)
    design.set_pan_motor(call)
    design.set_tilt_motor(call, design.UNDERSIZED)
    simulate("Direct drive", "fail")
    design.set_tilt_motor(call, design.UNDERSIZED, gear_ratio=3)
    simulate("3:1 gears", "pass")
    design.set_tilt_motor(call)
    call("assembly_check_interference", sweep_steps=3)
    ask(final_design(simulate("Final design", "pass")))
    yield "G4"


def passed(run: dict[str, Any], verdict: str = "pass") -> str:
    """The id of a run that ended as the story needs it to."""
    if run["verdict"] != verdict:
        raise RuntimeError(f"{run['title']}: expected {verdict}, got {run['verdict']}")
    return run["id"]


def _size_motors(call: Callable[..., dict[str, Any]]) -> tuple[list[str], dict[str, dict[str, float]]]:
    """Evidence run ids for the direct drive, and the catalog's trade-off scores for both tilt motors."""
    types = {a["type"]["id"]: a["type"] for a in call("actuator_list_options")["actuators"]}
    evidence: list[str] = []
    curves = [
        call(
            "calc_motor_curve",
            component_id=design.PAN_MOTOR,
            supply_voltage=qty(12, "V"),
            current_limit=qty(1, "A"),
        ),
        call("calc_motor_curve", component_id=design.TILT_SERVO),
    ]
    for axis, load, curve in zip(("Pan", "Tilt"), LOADS, curves, strict=True):
        needed = call("calc_load_torque", title=f"{axis} load torque", load=load)
        sized = call(
            "calc_motor_sizing",
            title=f"{axis} motor sizing",
            load_torque=needed["result"]["outputs"]["peak_torque"],
            load_speed=qty(60, "deg/s"),
            torque_speed_curve=curve["points"],
            safety_factor=2,
        )
        evidence += [needed["run_id"], sized["run_id"]]
    return evidence, {
        "direct": types["hobby_servo"]["profile"],
        "geared": types["dc_brushed"]["profile"],
    }
