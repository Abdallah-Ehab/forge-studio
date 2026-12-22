"""The pan-tilt reference design as a list of Forge tool calls.

Z is up. The pan axis is Z through the origin and the tilt axis is Y at z=126 mm.

Pan is a NEMA 17 stepper between the base and a deck, because the MG996R turns only 120 degrees in total and
pan needs 180. Tilt is an MG996R. Servo dimensions are typical of the standard size and unverified; check them
against the servo you buy.
"""

from collections.abc import Callable
from math import sqrt
from pathlib import Path
from typing import Any

PARTS = Path(__file__).parent / "parts"
DECK_Z = 55.0  # underside of the deck, where the pan motor's face sits
YOKE_Z = 74.0
TILT_Z = YOKE_Z + 52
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
    {
        "part_id": "deck",
        "name": "Motor deck",
        "generator": "motor_mount_plate",
        "parameters": {"frame": "NEMA17", "width": mm(100), "height": mm(100), "thickness": mm(5)},
    },
    {
        "part_id": "standoff",
        "name": "Deck standoff",
        "generator": "tube",
        "parameters": {"outer_diameter": mm(10), "inner_diameter": mm(4.3), "length": mm(DECK_Z - 5)},
        "material": "aluminium",
    },
    # The user manual gives about 0.4 kg: https://manuals.plus/asin/B00PNEQKC0
    {
        "part_id": "pan_stepper",
        "name": "NEMA 17 pan motor",
        "generator": "stepper_motor",
        "parameters": {"frame": "NEMA17", "body_length": mm(48), "shaft_length": mm(24)},
        "mass": grams(400),
        "component_id": "stepperonline-17hs19-2004s1",
    },
    {
        "part_id": "pan_hub",
        "name": "Pan hub",
        "generator": "tube",
        "parameters": {"outer_diameter": mm(30), "inner_diameter": mm(5), "length": mm(12)},
        "material": "aluminium",
    },
    # 55 g is the commonly listed MG996R mass; see the parts library for its source.
    {
        "part_id": "servo",
        "name": "Tilt servo",
        "generator": "hobby_servo",
        "mass": grams(55),
        "component_id": "towerpro-mg996r",
    },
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

STANDOFFS = [(-42, -42), (42, -42), (42, 42), (-42, 42)]

# instance id, part id, x, y, z, rotation
INSTANCES: list[tuple[str, str, float, float, float, list[float]]] = [
    ("base", "base", 0, 0, 0, UPRIGHT),
    *((f"standoff_{n}", "standoff", x, y, 5, UPRIGHT) for n, (x, y) in enumerate(STANDOFFS)),
    ("pan_stepper", "pan_stepper", 0, 0, DECK_Z, UPRIGHT),
    ("deck", "deck", 0, 0, DECK_Z, UPRIGHT),
    ("pan_hub", "pan_hub", 0, 0, YOKE_Z - 12, UPRIGHT),
    ("yoke", "yoke", 0, 0, YOKE_Z, UPRIGHT),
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
    *(_fixed(f"standoff_{n}", "base") for n in range(4)),
    _fixed("deck", "standoff_0"),
    _fixed("pan_stepper", "deck"),
    {
        "id": "pan",
        "kind": "revolute",
        "parent": "pan_stepper",
        "child": "pan_hub",
        "axis": [0, 0, 1],
        "limits": {"lower": deg(-90), "upper": deg(90)},
    },
    _fixed("yoke", "pan_hub"),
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


# --- Actuation and motion -------------------------------------------------------------------------

PAN_MOTOR = "stepperonline-17hs19-2004s1"
TILT_SERVO = "towerpro-mg996r"
UNDERSIZED = "pololu-998"  # N20 gearmotor, 0.86 kg*cm stall


def qty(value: float, unit: str) -> dict[str, Any]:
    return {"value": value, "unit": unit}


def set_pan_motor(call: Call) -> None:
    """The stepper as the circuit drives it: 1 A per phase from 12 V."""
    curve = call(
        "calc_motor_curve", component_id=PAN_MOTOR, supply_voltage=qty(12, "V"), current_limit=qty(1, "A")
    )
    call(
        "assembly_set_actuator",
        id="pan_motor",
        joint_id="pan",
        kind="stepper",
        component_id=PAN_MOTOR,
        circuit_ref="M1",
        torque_speed_curve=curve["points"],
        rotor_inertia=curve["rotor_inertia"],
    )


def set_tilt_motor(call: Call, component_id: str = TILT_SERVO, gear_ratio: float = 1) -> None:
    """The servo, or another motor to compare with it. External gears are assumed 90 % efficient.

    Both run from the 5 V rail. The servo's library curve is for 4.8 V already.
    """
    servo = component_id == TILT_SERVO
    supply = {} if servo else {"supply_voltage": qty(5, "V")}
    curve = call("calc_motor_curve", component_id=component_id, **supply)
    call(
        "assembly_set_actuator",
        id="tilt_motor",
        joint_id="tilt",
        kind="hobby_servo" if servo else "dc_brushed",
        component_id=component_id,
        circuit_ref="M2" if servo else None,
        torque_speed_curve=curve["points"],
        rotor_inertia=curve["rotor_inertia"],
        gear_ratio=gear_ratio,
        gear_efficiency=1 if gear_ratio == 1 else 0.9,
    )


# Both axes sweep their whole range faster than the required 60 deg/s.
SWEEP: dict[str, Any] = {
    "name": "full sweep",
    "moves": [
        {"joint_id": "pan", "to": deg(90), "speed": qty(90, "deg/s")},
        {"joint_id": "pan", "to": deg(-90), "speed": qty(90, "deg/s")},
        {"joint_id": "tilt", "to": deg(45), "speed": qty(75, "deg/s")},
        {"joint_id": "tilt", "to": deg(-45), "speed": qty(75, "deg/s")},
    ],
    "speed_goals": [
        {"joint_id": "pan", "min_speed": qty(60, "deg/s")},
        {"joint_id": "tilt", "min_speed": qty(60, "deg/s")},
    ],
}
