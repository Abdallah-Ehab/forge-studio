"""The pan-tilt reference design as a list of Forge tool calls.

Z is up. The pan axis is Z through the origin and the tilt axis is Y at z=98 mm. Servo dimensions are typical
of the standard size and unverified; check them against the servo you buy.
"""

from collections.abc import Callable
from math import sqrt
from pathlib import Path
from typing import Any

PARTS = Path(__file__).parent / "parts"
TILT_Z = 98.0
_R = sqrt(0.5)
UPRIGHT = [1.0, 0.0, 0.0, 0.0]
Z_TO_PLUS_Y = [_R, -_R, 0.0, 0.0]
SERVO_IN_ARM = [0.5, 0.5, -0.5, 0.5]  # shaft towards -Y, case hanging down

Call = Callable[..., dict[str, Any]]


def mm(value: float) -> dict[str, Any]:
    return {"value": value, "unit": "mm"}


def deg(value: float) -> dict[str, Any]:
    return {"value": value, "unit": "deg"}


def grams(value: float) -> dict[str, Any]:
    return {"value": value, "unit": "g"}


PART_CALLS: list[dict[str, Any]] = [
    {
        "part_id": "base",
        "name": "Base plate",
        "generator": "plate",
        "parameters": {"length": mm(120), "width": mm(120), "thickness": mm(5), "corner_radius": mm(8)},
    },
    # 55 g is the commonly listed MG996R mass; see the parts library for its source.
    {"part_id": "servo", "name": "Standard servo", "generator": "hobby_servo", "mass": grams(55)},
    {"part_id": "horn", "name": "Servo horn", "generator": "servo_horn"},
    {"part_id": "yoke", "name": "Pan yoke", "script": "yoke.py", "material": "petg"},
    {"part_id": "cradle", "name": "Tilt cradle", "script": "cradle.py", "material": "petg"},
    {"part_id": "bearing", "name": "608 bearing", "generator": "radial_bearing"},
    {
        "part_id": "idler_shaft",
        "name": "Tilt idler shaft",
        "generator": "shaft",
        "parameters": {"diameter": mm(8), "length": mm(16.5)},
    },
    {
        "part_id": "camera",
        "name": "Camera (300 g payload)",
        "generator": "box",
        "parameters": {"length": mm(50), "width": mm(56), "height": mm(64)},
        "mass": grams(300),
    },
]

# instance id, part id, x, y, z, rotation
INSTANCES: list[tuple[str, str, float, float, float, list[float]]] = [
    ("base", "base", 0, 0, 0, UPRIGHT),
    ("pan_servo", "servo", 0, 0, 41, UPRIGHT),
    ("pan_horn", "horn", 0, 0, 42, UPRIGHT),
    ("yoke", "yoke", 0, 0, 46, UPRIGHT),
    ("tilt_servo", "servo", 0, 40.5, TILT_Z, SERVO_IN_ARM),
    ("tilt_bearing", "bearing", 0, -47, TILT_Z, Z_TO_PLUS_Y),
    ("tilt_horn", "horn", 0, 35.5, TILT_Z, Z_TO_PLUS_Y),
    ("cradle", "cradle", 0, 0, TILT_Z, UPRIGHT),
    ("idler_shaft", "idler_shaft", 0, -47, TILT_Z, Z_TO_PLUS_Y),
    ("camera", "camera", 0, 0, TILT_Z + 8, UPRIGHT),
]


def _fixed(child: str, parent: str) -> dict[str, Any]:
    return {"id": f"{child}_fixed", "kind": "fixed", "parent": parent, "child": child}


JOINTS: list[dict[str, Any]] = [
    {"id": "base_ground", "kind": "fixed", "child": "base"},
    _fixed("pan_servo", "base"),
    {
        "id": "pan",
        "kind": "revolute",
        "parent": "pan_servo",
        "child": "pan_horn",
        "axis": [0, 0, 1],
        "limits": {"lower": deg(-90), "upper": deg(90)},
    },
    _fixed("yoke", "pan_horn"),
    _fixed("tilt_servo", "yoke"),
    _fixed("tilt_bearing", "yoke"),
    {
        "id": "tilt",
        "kind": "revolute",
        "parent": "yoke",
        "child": "tilt_horn",
        "origin": {"value": [0, 0, TILT_Z], "unit": "mm"},
        "axis": [0, 1, 0],
        "limits": {"lower": deg(-45), "upper": deg(45)},
    },
    _fixed("cradle", "tilt_horn"),
    _fixed("idler_shaft", "cradle"),
    _fixed("camera", "cradle"),
]


def build(call: Call) -> None:
    """Create the parts and the assembly. `call(tool_name, **arguments)` runs one tool."""
    for spec in PART_CALLS:
        args = dict(spec)
        if "script" in args:
            args["script"] = (PARTS / args["script"]).read_text()
        call("cad_create_part", **args)
    for name, part, x, y, z, rotation in INSTANCES:
        transform = {"translation": {"value": [x, y, z], "unit": "mm"}, "rotation": rotation}
        call("assembly_add_part", id=name, part_id=part, transform=transform)
    for joint in JOINTS:
        call("assembly_add_joint", **joint)
