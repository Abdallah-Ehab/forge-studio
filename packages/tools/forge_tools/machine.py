"""The whole machine: the code runs, it drives the circuit, the circuit drives the motors, the motors move the
joints of the assembly, and the joints press switches and turn sensors, which the code reads.

The electrical side is ngspice, the mechanical side MuJoCo. A small motor speeds up within a millisecond, so
the two can't just take turns: winding and rotor would shake each other. Instead the shafts live in the
process of ngspice and move on with each of its own time steps (`_shafts.py`). What MuJoCo works out changes
slowly: the inertia that each joint feels, gravity, and the friction in couplings. It is renewed every 2.5 ms.
"""

import base64
import functools
import time
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from functools import partial
from itertools import pairwise, product
from math import degrees, isfinite, pi, radians
from pathlib import Path
from typing import Annotated, Any, Literal

import numpy as np
from forge_core.errors import Conflict, ForgeError, NotFound, ValidationFailed
from forge_core.event_types import SimFrameBatch, SimStarted
from forge_core.files import write_text_atomic
from forge_core.schemas import (
    Actuator,
    Assembly,
    Circuit,
    Component,
    Id,
    Joint,
    Model,
    Ref,
    SimCheck,
    SimKind,
    SimRun,
    Vec3,
    content_hash,
    utcnow,
)
from forge_core.store import ProjectStore
from forge_core.units import Current, Duration, LengthVec3, Quantity, QuantityVec3, q
from forge_electronics.bench import Control, ControlValue, controls, operate
from forge_electronics.breadboard import led_color
from forge_electronics.circuit import find_component, param, quantity
from forge_electronics.devices import DEVICES, Reading
from forge_electronics.live import SAMPLE_S, LiveCircuit, ShaftMotor, esc_wires
from forge_electronics.sketch import runnable
from forge_mechanical.convex import convex_pieces, hull_corners
from forge_mechanical.geometry import load_shape
from forge_parts import get_part
from forge_parts.own import base_of
from forge_physics.flight import Feeler, Rotor, Sky, rotor_drag
from forge_physics.live import LiveJoints
from forge_physics.mjcf import to_assembly
from forge_physics.things import MOST as MOST_THINGS
from forge_physics.things import Thing, Things, thing_channels
from pydantic import (
    AwareDatetime,
    Field,
    FiniteFloat,
    NaiveDatetime,
    SerializerFunctionWrapHandler,
    model_serializer,
)

from forge_tools.bench import Bench, BenchChange, BenchMoment, current_bench, describe_check
from forge_tools.busparts import BusPart, Display, describe, seen, shown, strangers
from forge_tools.coderuns import TypedText, Values
from forge_tools.driving import (
    CONTROL as FLOOR,
)
from forge_tools.driving import (
    DriveFacts,
    Eye,
    Floor,
    Ground,
    drive_facts,
    drive_problems,
    eye_of,
    ground_of,
    spot_of,
)
from forge_tools.driving import channels as floor_channels
from forge_tools.driving import row as floor_row
from forge_tools.firmware import code_for, sketches
from forge_tools.flying import (
    CONTROL as FLIGHT,
)
from forge_tools.flying import (
    NOTES as FLIGHT_NOTES,
)
from forge_tools.flying import (
    Flight,
    FlightFacts,
    Flown,
    FlyCheck,
    check_control,
    feeler_of,
    flight_facts,
    flight_problems,
    fly_check,
    rotors_of,
)
from forge_tools.flying import channels as flight_channels
from forge_tools.flying import controls as flight_controls
from forge_tools.flying import operate as operate_flight
from forge_tools.flying import row as flight_row
from forge_tools.livecode import (
    Engine,
    LiveStepIn,
    LiveStepOut,
    LiveStopIn,
    LiveStopOut,
    Program,
    begin,
    find_session,
    follow,
    leave_running,
    limits_of,
    program_for,
    stop_session,
    waves_of,
)
from forge_tools.mechanical import _brep, assembly_parts
from forge_tools.physics import PLAYBACK_RATE
from forge_tools.registry import ToolContext, tool

FILE = ("mechanical", "machine.json")
STEP_S = 0.005
EXCHANGE_S = 0.0025
MAX_RUN_S = 60.0
WALL_S = 240.0
_LOOKS = 5
_PIECE_S = 0.5  # the limits of the parts are checked on pieces of this length
_STUCK_S = 0.1
_POSITIONS = 21  # of each joint, in the facts
_MAX_EVENTS = 200
_BATCH_BYTES = 48 * 1024
_THINGS_BACK = "things:restart"
_MEAN_S = 0.02
_HAND = "joint:"
"""Begins the control of a joint that a person pushes by hand."""
_HAND_SPEED = {"m": 0.3, "rad": pi}
_HAND_FORCE = {"m": 20.0, "rad": 2.0}
_HAND_THERE = {"m": 2e-4, "rad": radians(0.2)}
"""So close to its goal, the hand lets go."""

SERVO_CENTRE = Quantity(value=1472, unit="us")
SERVO_PER_DEGREE = Quantity(value=10.31, unit="us")


# --- What a joint operates ------------------------------------------------------------------------


class SwitchLink(Model):
    """A joint presses a switch or button, or brings the magnet to a Hall sensor."""

    kind: Literal["switch"]
    ref: Ref = Field(description="The switch in the circuit, such as SW2")
    joint_id: Id
    pressed: Literal["above", "below"] = Field(description="On which side of `at` it is pressed")
    at: Quantity = Field(description="Position of the joint: a length, or an angle for a turning one")


class KnobLink(Model):
    """A joint turns a potentiometer."""

    kind: Literal["knob"]
    ref: Ref = Field(description="The potentiometer in the circuit, such as RV1")
    joint_id: Id
    at_zero: Quantity = Field(description="Position of the joint where the knob is at 0")
    at_full: Quantity = Field(description="Position of the joint where the knob is at 1")


class AngleLink(Model):
    """The magnet of an AS5600 angle sensor sits on a turning joint."""

    kind: Literal["angle"]
    ref: Ref = Field(description="The sensor in the circuit, such as U2")
    joint_id: Id
    at_home: Quantity = Field(
        default=Quantity(value=0, unit="deg"), description="What it measures with the joint at 0"
    )
    turns: FiniteFloat = Field(
        default=1.0, description="Turns of the magnet for one of the joint; negative if it counts backwards"
    )


class DistanceLink(Model):
    """A distance sensor sees the part that a sliding joint moves."""

    kind: Literal["distance"]
    ref: Ref = Field(description="The sensor in the circuit, such as U2")
    joint_id: Id
    at_zero: Quantity = Field(description="Position of the joint where the part would touch the sensor")
    grows: Literal["above", "below"] = Field(
        default="above", description="On which side of `at_zero` the part is, so that the distance grows"
    )


class SightLink(Model):
    """A distance sensor sits on a machine that drives, and sees the walls and boxes of machine_floor. On one
    that flies, it looks down and measures how high it is."""

    kind: Literal["sight"]
    ref: Ref = Field(description="The sensor in the circuit, such as U2")
    instance_id: Id = Field(description="The part of the assembly that is this sensor, or carries it")
    point: LengthVec3 = Field(
        default_factory=lambda: QuantityVec3.of(0, 0, 0, "mm"),
        description="Where its front is, in the part's own frame",
    )
    direction: Vec3 = Field(description="Where it looks, in the part's own frame, such as [1, 0, 0]")


class LineLink(Model):
    """A line sensor below a machine that drives sees the dark lines of machine_floor."""

    kind: Literal["line"]
    ref: Ref = Field(description="A TCRT5000 module in the circuit, such as U3")
    instance_id: Id = Field(description="The part of the assembly that is this sensor, or carries it")
    point: LengthVec3 = Field(
        default_factory=lambda: QuantityVec3.of(0, 0, 0, "mm"),
        description="Its lowest point, right above the floor, in the part's own frame",
    )


class MotionLink(Model):
    """A motion sensor (MPU6050) sits on a machine that flies, and feels how it leans, turns and speeds up."""

    kind: Literal["motion"]
    ref: Ref = Field(description="The sensor in the circuit, such as U3")
    instance_id: Id = Field(description="The part of the assembly that is this sensor, or carries it")
    point: LengthVec3 = Field(
        default_factory=lambda: QuantityVec3.of(0, 0, 0, "mm"),
        description="Its middle, in the part's own frame",
    )
    x_axis: Vec3 = Field(
        default=[1, 0, 0], description="Where the arrow X on its board points, in the part's own frame"
    )
    z_axis: Vec3 = Field(default=[0, 0, 1], description="Where the side with the chip looks")


class ServoLink(Model):
    """How a hobby servo is mounted on its joint. Only needed where it differs from the usual."""

    kind: Literal["servo"]
    ref: Ref = Field(description="The servo in the circuit, such as M2")
    centre: Duration = Field(
        default=SERVO_CENTRE, description="Length of the pulses in the middle of the servo's travel"
    )
    at_centre: Quantity = Field(
        default=Quantity(value=0, unit="deg"),
        description="Position of the joint with the servo in the middle, such as 45 deg for 0 to 90",
    )
    per_degree: Quantity = Field(
        default=SERVO_PER_DEGREE,
        description="How much longer the pulses are for each degree of the servo; negative turns it round",
    )


Link = Annotated[
    SwitchLink | KnobLink | AngleLink | DistanceLink | SightLink | LineLink | MotionLink | ServoLink,
    Field(discriminator="kind"),
]


class Links(Model):
    items: list[Link] = Field(default_factory=list)
    floor: Floor | None = None
    things: list[Thing] = Field(default_factory=list)
    flight: Flight | None = None

    @model_serializer(mode="wrap")
    def _short(self, make: SerializerFunctionWrapHandler) -> dict[str, Any]:
        """A machine without a floor and things is saved as it always was."""
        return {k: v for k, v in make(self).items() if k not in ("floor", "things", "flight") or v}


def load_links(store: ProjectStore) -> Links:
    path = store.resolve(*FILE)
    return Links.model_validate_json(path.read_text()) if path.exists() else Links()


def _save(store: ProjectStore, links: Links) -> None:
    text = links.model_dump_json(indent=2) + "\n"
    write_text_atomic(store.artifact_path(*FILE), text)


def _unit(joint: Joint) -> str:
    return "rad" if joint.kind == "revolute" else "m"


def _shown(joint: Joint) -> str:
    return "deg" if joint.kind == "revolute" else "mm"


def _length(joint: Joint, value: float) -> Quantity:
    return q(round(q(value, _unit(joint)).m_as(_shown(joint)), 2) + 0.0, _shown(joint))


_SCREW = ".threshold"
"""Ends the one control of a linked line sensor that a person still turns."""
Kind = Literal["switch", "knob", "angle", "distance", "sight", "line", "motion", "servo"]


def _seen_from(part: Component) -> Reading | None:
    """What a distance sensor can measure."""
    device = DEVICES.get(base_of(part.id))
    return next((r for r in device.readings if r.name == "distance"), None) if device else None


def _linkable(part: Component) -> Kind | None:
    """How a joint can operate this part, if it can."""
    if isinstance(part.params.get("active"), bool):
        return "switch"
    if part.params.get("motor_type") == "hobby_servo":
        return "servo"
    if _seen_from(part):
        return "distance"
    if base_of(part.id) == "tcrt5000-module":
        return "line"
    if base_of(part.id) == "mpu6050-gy-521":
        return "motion"
    return "knob" if part.id.startswith("potentiometer") else "angle" if part.id == "as5600" else None


def _link_problem(link: Link, circuit: Circuit, joints: dict[str, Joint], assembly: Assembly) -> str | None:
    """Why a link can't work, in words."""
    part = next((get_part(c.component_id) for c in circuit.components if c.ref == link.ref), None)
    if part is None:
        return f"{link.ref} isn't in the circuit"
    words = {
        "switch": "a switch, a button or a Hall sensor", "knob": "a potentiometer",
        "angle": "an AS5600 angle sensor", "distance": "a distance sensor", "sight": "a distance sensor",
        "line": "a TCRT5000 line sensor", "motion": "a motion sensor MPU6050",
        "servo": "a hobby servo",
    }  # fmt: skip
    if ("distance" if link.kind == "sight" else link.kind) != _linkable(part):
        return f"{link.ref} is {part.name}, not {words[link.kind]}"
    if isinstance(link, ServoLink):
        if not link.per_degree.is_compatible("s") or link.per_degree.value == 0:
            return f"{link.ref}: per_degree must be a time, such as 10.3 us, and not zero"
        if not link.at_centre.is_compatible("rad"):
            return f"{link.ref}: at_centre must be an angle, such as 45 deg"
        return None
    if isinstance(link, MotionLink):
        try:
            _feeler(assembly, link)
        except ValidationFailed as exc:
            return exc.message
        return None
    if isinstance(link, SightLink):
        try:
            eye_of(assembly, link.ref, link.instance_id, link.point, link.direction, level=False)
        except ValidationFailed as exc:
            return exc.message
        return None
    if isinstance(link, LineLink):
        try:
            spot_of(assembly, link.ref, link.instance_id, link.point)
        except ValidationFailed as exc:
            return exc.message
        return None
    joint = joints.get(link.joint_id)
    if joint is None:
        return f"{link.ref}: there is no turning or sliding joint {link.joint_id!r}"
    if isinstance(link, AngleLink):
        return None if joint.kind == "revolute" else f"{link.ref}: {joint.id} doesn't turn"
    if isinstance(link, DistanceLink):
        if joint.kind != "prismatic":
            return f"{link.ref}: {joint.id} doesn't slide, so it changes no distance in a straight line"
        return None if link.at_zero.is_compatible("m") else f"{link.ref}: at_zero needs a unit like mm"
    places = [link.at] if isinstance(link, SwitchLink) else [link.at_zero, link.at_full]
    if any(not p.is_compatible(_unit(joint)) for p in places):
        return f"{link.ref}: positions of {joint.id} need a unit like {_shown(joint)}"
    if isinstance(link, KnobLink) and link.at_zero.m_as(_unit(joint)) == link.at_full.m_as(_unit(joint)):
        return f"{link.ref}: at_zero and at_full must differ"
    return None


def _feeler(assembly: Assembly, link: MotionLink) -> Feeler:
    return feeler_of(assembly, link.ref, link.instance_id, link.x_axis, link.z_axis, link.point)


def _link_words(link: Link) -> str:
    if isinstance(link, SwitchLink):
        return f"{link.ref} is pressed when {link.joint_id} is {link.pressed} {link.at}"
    if isinstance(link, KnobLink):
        return f"{link.ref} goes from 0 at {link.at_zero} to 1 at {link.at_full} of {link.joint_id}"
    if isinstance(link, AngleLink):
        return f"{link.ref} measures the angle of {link.joint_id}"
    if isinstance(link, DistanceLink):
        return f"{link.ref} measures how far {link.joint_id} is from {link.at_zero}"
    if isinstance(link, SightLink):
        return f"{link.ref} on {link.instance_id} sees what is in front of it: walls and boxes, or the floor"
    if isinstance(link, MotionLink):
        return f"{link.ref} on {link.instance_id} feels how the machine moves"
    if isinstance(link, LineLink):
        return f"{link.ref} on {link.instance_id} sees the dark lines on the floor"
    return f"{link.ref} holds its joint at {link.at_centre} with pulses of {link.centre}"


# --- The machine ----------------------------------------------------------------------------------


@dataclass
class Drive:
    actuator: Actuator
    motor: ShaftMotor
    kind: str
    free_speed: float
    """rad/s at the motor's own shaft."""


@dataclass
class Machine:
    circuit: Circuit
    joints: LiveJoints
    drives: list[Drive]
    links: list[Link]
    still: dict[Id, str]
    """Why a motor doesn't move, by actuator."""
    problems: list[str]
    assumptions: list[str]
    start: list[float]
    hands: list[Id]
    """Joints without a motor, which a person can push from one end to the other."""
    ground: Ground | None = None
    """The floor, for a machine on wheels."""
    eyes: dict[Ref, Eye] = field(default_factory=dict)
    things: Things | None = None
    """What it can push and lift. Only made for a run, because it takes a moment."""
    rotors: list[Rotor] = field(default_factory=list)
    """The propellers of a machine that flies."""
    feelers: list[Feeler] = field(default_factory=list)
    sky: Sky | None = None
    """Where it flies. Only made for a run too."""


def _drive(a: Actuator, circuit: Circuit, joints: LiveJoints, links: list[Link], notes: list[str]) -> Drive:
    """Raises ValidationFailed, with the reason in words, if this motor can't be simulated."""
    if a.circuit_ref is None:
        raise ValidationFailed("it names no motor of the circuit; set circuit_ref with assembly_set_actuator")
    instance = next((c for c in circuit.components if c.ref == a.circuit_ref), None)
    if instance is None:
        raise ValidationFailed(f"{a.circuit_ref} isn't in the circuit, or nothing is connected to it")
    part = get_part(instance.component_id)
    if a.component_id and a.component_id != instance.component_id:
        raise ValidationFailed(f"it is {a.component_id}, but {a.circuit_ref} in the circuit is {part.id}")
    kind = str(part.params.get("motor_type"))
    if (
        kind not in ("dc_brushed", "bldc", "hobby_servo", "stepper_bipolar", "stepper_unipolar")
        or not part.spice
    ):
        raise ValidationFailed(f"Forge has no live model of {part.name}")
    joint = next((j for j in joints.joints if j.id == a.joint_id), None)
    if joint is None:
        raise ValidationFailed(f"{a.joint_id} doesn't turn or slide")
    if joint.id not in joints.independent:
        raise ValidationFailed(f"{joint.id} follows another joint; put the motor on that one")
    if joint.kind != "revolute":
        raise ValidationFailed(f"a turning motor can't drive {joint.id}, which slides; use a screw or a belt")
    at = joints.independent.index(joint.id)
    needed = {
        "dc_brushed": ["back_emf_constant", "torque_constant", "friction_torque", "winding_resistance",
                       "winding_inductance"],
        "hobby_servo": ["stall_torque", "speed", "travel", "running_current", "stall_current"],
        "stepper_bipolar": ["holding_torque", "rated_current", "step_angle", "winding_resistance",
                            "winding_inductance"],
        "stepper_unipolar": ["pull_in_torque", "rated_voltage", "step_angle", "gear_ratio",
                             "winding_resistance", "winding_inductance"],
        "bldc": ["back_emf_constant", "idle_current", "winding_resistance", "winding_inductance"],
    }[kind]  # fmt: skip
    if missing := [n for n in needed if param(instance, part, n) is None]:
        raise ValidationFailed(f"the library has no {' or '.join(missing)} of {part.name}")
    inertia = quantity(instance, part, "rotor_inertia", "kg*m^2") or 0.0
    if a.rotor_inertia:
        inertia = a.rotor_inertia.m_as("kg*m^2")
    if not inertia:
        notes.append(f"The rotor inertia of {part.name} isn't known, so {a.id} speeds up too fast")
    joints.rotors[at] += a.gear_ratio**2 * inertia
    pulses = angles = (0.0, 0.0)
    esc = esc_wires(circuit, instance.ref)[0] if kind == "bldc" else None
    speed = quantity(instance, part, "no_load_speed", "rad/s") or 0.0
    if kind == "hobby_servo":
        speed = quantity(instance, part, "speed", "rad/s") or 0.0
        link = next((x for x in links if isinstance(x, ServoLink) and x.ref == instance.ref), None)
        link = link or ServoLink(kind="servo", ref=instance.ref)
        half = (quantity(instance, part, "travel", "rad") or 0.0) / 2
        reach, turned = abs(link.per_degree.m_as("s")) * degrees(half), half / a.gear_ratio
        pulses = link.centre.m_as("s") - reach, link.centre.m_as("s") + reach
        turned = turned if link.per_degree.value > 0 else -turned
        middle = link.at_centre.m_as("rad")
        angles = middle - turned, middle + turned
        notes.append(
            f"{instance.ref}: pulses of {link.centre.m_as('us'):.0f} us hold {joint.id} at "
            f"{link.at_centre.m_as('deg'):g} degrees, and "
            f"{abs(link.per_degree.m_as('us')):.3g} us more turn the servo by 1 degree, up to "
            f"{degrees(half):.0f} degrees each way. Servos differ; measure yours and set it with machine_link"
        )
        notes.append(
            f"{instance.ref}: its own control is ideal, only limited by the torque, speed and supply voltage "
            "in the library. Without pulses for 0.1 s it lets go "
            "and turns freely, where a real one still has some friction"
        )
        if param(instance, part, "resting_current") is None:
            notes.append(
                f"{instance.ref}: the library has no current at rest, so it always draws its running current"
            )
        else:
            notes.append(f"{instance.ref}: its current rises evenly with its speed and with its torque")
    elif kind == "bldc":
        notes.append(
            f"{instance.ref}: {esc} gives it a share of the battery's voltage as long as its pulses are. The "
            "fast switching is averaged. Wires U, V, W at A, B, C turn it counterclockwise, and swapping two "
            "of them the other way; a real one may be the other way round, so try it without propellers"
        )
    elif kind.startswith("stepper"):
        notes.append(
            f"{instance.ref}: steps, lost steps and the current in its windings are simulated. Friction and "
            "losses inside the motor aren't known, so it swings longer after a step than a real one"
        )
    if kind == "stepper_unipolar":
        notes.append(
            f"{instance.ref}: its torque with one winding on is taken as the datasheet's pull-in torque, "
            "which is less than it really has. A real one also holds itself without current; this one doesn't"
        )
    motor = ShaftMotor(instance.ref, at, a.gear_ratio, a.gear_efficiency, pulses, angles, esc)
    return Drive(a, motor, kind, speed)


def machine_of(
    store: ProjectStore, bench: Bench, start: dict[Id, Quantity], links: list[Link] | None = None
) -> Machine:
    """Put the assembly and the circuit together. Raises ValidationFailed if nothing can be simulated."""
    assembly: Assembly = store.load_assembly()
    if not assembly.instances:
        raise ValidationFailed("the assembly is empty, so there is nothing to move")
    joints = LiveJoints(assembly, assembly_parts(store, assembly))
    by_id = {j.id: j for j in joints.joints}
    circuit, _ = runnable(bench.circuit)
    kept = load_links(store)
    links = kept.items if links is None else links
    problems, works = [], []
    for link in links:
        problem = _link_problem(link, circuit, by_id, assembly)
        if problem:
            problems.append(f"{problem}. This link is left out")
        else:
            works.append(link)
    positions = {}
    for name, value in start.items():
        if name not in joints.independent:
            raise NotFound(f"no joint {name!r} that moves by itself", {"known": joints.independent})
        if not value.is_compatible(_unit(by_id[name])):
            raise ValidationFailed(f"the start of joint {name!r} needs a unit like {_shown(by_id[name])}")
        positions[name] = value.m_as(_unit(by_id[name]))
    begins = joints.start(positions)
    drives, still = list[Drive](), dict[Id, str]()
    notes = [
        "Rigid bodies. Parts of the machine don't touch or stop each other; only the limits of the joints "
        "are end stops",
        "Backlash, bending, heat, and how a motor changes when it gets warm are not simulated",
    ]
    for a in assembly.actuators:
        try:
            if any(d.motor.ref == a.circuit_ref for d in drives):
                raise ValidationFailed(f"{a.circuit_ref} already drives another joint")
            drives.append(_drive(a, circuit, joints, works, notes))
        except ValidationFailed as exc:
            still[a.id] = exc.message
    driven = {d.actuator.joint_id for d in drives}
    for a in assembly.actuators:
        if a.id in still and a.joint_id not in driven and a.joint_id in joints.independent:
            joints.lock(a.joint_id, begins[joints.independent.index(a.joint_id)])
            problems.append(f"{a.id} can't be simulated: {still[a.id]}. {a.joint_id} stands still")
        elif a.id in still:
            problems.append(f"{a.id} can't be simulated: {still[a.id]}")
    refs = {d.motor.ref for d in drives}
    for c in circuit.components:
        if get_part(c.component_id).params.get("motor_type") and c.ref not in refs:
            if c.ref not in {a.circuit_ref for a in assembly.actuators}:
                problems.append(f"{c.ref} moves no joint; link it with assembly_set_actuator, circuit_ref")
    used = {a.joint_id for a in assembly.actuators}
    if free := [j for j in joints.independent if j not in used]:
        notes.append(f"Joints without a motor swing freely: {', '.join(free)}")
    hands = [j for j in free if by_id[j].limits]
    if hands:
        notes.append(
            f"By hand, {', '.join(hands)} moves with at most 30 cm/s and 20 N, or half a turn a second and "
            "2 N*m, and the hand lets go where it wanted to go"
        )
    if any(isinstance(link, DistanceLink) for link in works):
        notes.append(
            "A distance sensor sees only the part of its joint, at any angle and without errors. Walls and "
            "other parts don't disturb it"
        )
    ground, eyes = None, dict[Ref, Eye]()
    if kept.floor:
        try:
            told = list[str]()
            ground = ground_of(kept.floor, assembly, assembly_parts(store, assembly), joints, told)
            notes += told
            problems += ground.problems
        except ForgeError as exc:
            problems.append(f"It can't drive: {exc.message}. It stands still in the air")
    rotors, feelers = list[Rotor](), list[Feeler]()
    if kept.flight:
        try:
            rotors = rotors_of(kept.flight, assembly, assembly_parts(store, assembly), joints)
            notes += FLIGHT_NOTES
        except ForgeError as exc:
            problems.append(f"It can't fly: {exc.message}. It stands still")
    for link in [x for x in works if isinstance(x, MotionLink)]:
        if rotors:
            feelers.append(_feeler(assembly, link))
            continue
        works.remove(link)
        problems.append(f"{link.ref} feels nothing, because the machine doesn't fly (machine_flight)")
    for link in [x for x in works if isinstance(x, SightLink)]:
        if rotors:
            eyes[link.ref] = eye_of(
                assembly, link.ref, link.instance_id, link.point, link.direction, level=False
            )
            continue
        if ground:
            try:
                eyes[link.ref] = eye_of(assembly, link.ref, link.instance_id, link.point, link.direction)
                continue
            except ValidationFailed as exc:
                problems.append(exc.message)
        else:
            problems.append(f"{link.ref} has nothing to look at without a floor (machine_floor)")
        works.remove(link)
    spots = dict[Ref, Eye]()
    for link in [x for x in works if isinstance(x, LineLink)]:
        if ground is None:
            works.remove(link)
            problems.append(f"{link.ref} has nothing to look at without a floor (machine_floor)")
            continue
        spots[link.ref] = spot = spot_of(assembly, link.ref, link.instance_id, link.point)
        high = ground.above(spot) * 1000
        if not 1 - 1e-3 <= high <= 8 + 1e-3:
            problems.append(
                f"{link.ref} is {high:.1f} mm above the floor. A line sensor has to be 1 to 8 mm above it. "
                "It is taken as seeing well"
            )
    if spots:
        notes.append(
            f"Assumed: {' and '.join(spots)} sees a round spot of 4 mm right below it. The floor is evenly "
            "bright, the lines are evenly dark, and sunlight doesn't disturb it"
        )
    if eyes and ground:
        notes.append(
            f"{' and '.join(eyes)} hears an echo from everything within 7.5 degrees to each side that is as "
            "high as it is, also from slanted and soft surfaces, where a real one often hears nothing"
        )
    flying = {r.joint for r in rotors}
    if bare := [
        j.id for j in joints.joints if j.damping is None and j.friction is None and j.id not in flying
    ]:
        notes.append(
            f"No friction was given for {', '.join(bare)}, so it is estimated as dry plastic on a thin shaft"
        )
    if any(d.kind == "dc_brushed" for d in drives):
        notes.append("A gearmotor without power holds only by its own friction; gears often hold better")
    inertia = [i for i in range(len(joints.independent)) if joints.rotors[i]]
    if any(d.kind == "dc_brushed" for d in drives) and inertia:
        for d in drives:
            part = get_part(find_component(circuit, d.motor.ref).component_id)
            notes += [f"{d.motor.ref}: {n}" for n in part.notes if n.startswith("Assumed: ")]
    return Machine(
        circuit, joints, drives, works, still, problems, notes, begins, hands, ground, eyes | spots,
        rotors=rotors, feelers=feelers,
    )  # fmt: skip


@dataclass
class Happened:
    t: float
    ref: str
    text: str


@dataclass
class _Pulse:
    """What a pin does that only speed controllers listen to."""

    rose: float
    width: float = 0.0
    period: float = 0.0
    shown: float = 0.0


class MachineEngine(Engine):
    """Code, circuit and moving parts together."""

    step_s = STEP_S
    edge_s = 2e-6

    def __init__(
        self, machine: Machine, bench: Bench, program: Program | None, cancelled: Callable[[], bool]
    ) -> None:
        self.machine = machine
        self.x, self.v = list(machine.start), [0.0] * len(machine.start)
        self.motion: list[list[float]] = []
        """A row for each `SAMPLE_S`, first at 0; the columns are `names`."""
        self.happened: list[Happened] = []
        self.hits: list[tuple[float, int, float]] = []
        ids = [j.id for j in machine.joints.joints]
        self.names = [*(f"q({n})" for n in ids), *(f"qd({n})" for n in ids)]
        self.names += [f"tau({d.actuator.id})" for d in machine.drives]
        self.ground = machine.ground
        self.names += floor_channels(self.ground) if self.ground else []
        self.things = machine.things
        self.names += thing_channels(self.things.things) if self.things else []
        self.sky = machine.sky
        self.names += flight_channels(self.sky) if self.sky else []
        self._pulled = [0.0] * len(machine.drives)
        self._pulled_for = 0.0
        self.where = {n: k for k, n in enumerate(ids)}
        self.told: dict[str, Any] = {}
        self.hands: dict[Id, float] = {}
        """Where somebody pushes joints to now."""
        self._impulse = [0.0] * len(machine.drives)
        if any(isinstance(link, KnobLink | AngleLink | LineLink | MotionLink) for link in machine.links):
            self.step_s = EXCHANGE_S  # code that steers by what it measures needs to know sooner
        self.sent: tuple[int, int, int, int, int] = (0, 0, 0, 0, 0)
        """How much of `motion`, `happened`, `hits`, the bumps and the strikes the page has."""
        self.library = {c.ref: get_part(c.component_id) for c in machine.circuit.components}
        bench = bench.model_copy(deep=True)
        for control, value in self._linked().items():
            operate(bench.circuit, {}, control, value)
        self.straight: dict[int, list[int]] = {}
        self._pulse: dict[int, _Pulse] = {}
        self._heard: list[list[float]] = []
        self._mean_at = 0.0
        super().__init__(bench, program, cancelled)
        self.straight = self._straight()
        self._log()

    def open(self, changing: dict[tuple[Ref, str], Any], pins: list[tuple[Ref, str]]) -> LiveCircuit:
        m = self.machine
        at = m.ground.at if m.ground else None
        return LiveCircuit(
            self.circuit, changing, pins, [d.motor for d in m.drives], self.x, self._frozen(0), at
        )

    def _straight(self) -> dict[int, list[int]]:
        """The board's pins that lead to nothing but speed controllers, and their motors. The code tells those
        about every pulse itself, because the circuit would need several steps for each edge."""
        escs = {d.motor.esc: n for n, d in enumerate(self.machine.drives) if d.motor.esc}
        if not escs or not self.program:
            return {}
        nets = {(p.ref, p.pin): net for net in self.circuit.nets for p in net.pins}
        out = {}
        for number, end in self.pins.items():
            others = [p for p in nets[end].pins if (p.ref, p.pin) != end]
            grounds = [nets.get((p.ref, "GND")) for p in others if p.ref in escs and p.pin == "SIG"]
            if others and len(grounds) == len(others) and all(
                g and any(p.ref == end[0] and p.pin.startswith("GND") for p in g.pins) for g in grounds
            ):  # fmt: skip
                out[number] = [escs[p.ref] for p in others]
        return out

    def takes(self, t: float, pin: int, state: int) -> bool:
        if pin not in self.straight:
            return False
        if state > 1 or pin not in self._pulse:
            # It begins to be an output, or stops: the circuit has to know.
            self._pulse.pop(pin, None)
            if state <= 1:
                self._pulse[pin] = _Pulse(t)
            return False
        pulse = self._pulse[pin]
        self._heard += [[n, t, state] for n in self.straight[pin]]
        if state == 1:
            pulse.period, pulse.rose = t - pulse.rose, t
        else:
            pulse.width = t - pulse.rose
        return True

    def _means(self) -> list[list[Any]]:
        """The average voltage of pins whose pulses the circuit doesn't see, now and then."""
        if self.live.t < self._mean_at:
            return []
        self._mean_at = self.live.t + _MEAN_S
        edges = []
        for pin, p in self._pulse.items():
            quiet = self.live.t - p.rose > 2 * max(p.period, _MEAN_S)
            share = 0.0 if quiet or not p.period else min(p.width / p.period, 1.0)
            if abs(share - p.shown) > 2e-3:
                p.shown = share
                edges += self.live.mean_edges(self.live.t + self.soon, *self.pins[pin], share)
        return edges

    def _frozen(self, ahead: float) -> dict[str, Any]:
        out = self.machine.joints.frozen(self.x, self.v, ahead)
        if self.machine.ground:
            out["body"] = self.machine.ground.frozen()
        if self.things and ahead > 0:
            pushed = self.things.on(self.x, self.v, self._pull(), ahead)
            out["load"] = [a - float(b) for a, b in zip(out["load"], pushed, strict=True)]
            self._pulled_for = ahead
        if self.sky:
            self.sky.on(self.v, ahead)
            for r in self.sky.rotors:
                load, damping = rotor_drag(self.sky.drag(r), self.v[r.index])
                out["load"][r.index] += load
                out["damping"][r.index][r.index] += damping
        return out

    def _pull(self) -> Any:
        """How strongly the motors turned each joint in the time just before, in N*m."""
        out = np.zeros(len(self.x))
        shafts = self.live.shafts if self._pulled_for else None
        now = (shafts and shafts.impulse) or self._pulled
        if self._pulled_for:
            for d, a, b in zip(self.machine.drives, now, self._pulled, strict=True):
                out[d.motor.joint] += (a - b) / self._pulled_for * d.motor.ratio
        self._pulled = list(now)
        return out

    def controls(self) -> list[Control]:
        """Without those that a joint operates, and the load of motors that have a real one."""
        taken = {link.ref for link in self.machine.links} | {d.motor.ref for d in self.machine.drives}
        return [c for c in super().controls() if c.ref not in taken or c.id.endswith(_SCREW)]

    def refuse(self, change: BenchChange) -> None:
        if change.control.startswith(_HAND):
            self._goal(change.control, change.value)
            return
        if self.ground and change.control.startswith(FLOOR):
            self.ground.check(change.control, change.value)
            return
        if self.things and change.control == _THINGS_BACK:
            return
        if self.sky and change.control.startswith(FLIGHT):
            check_control(change.control, change.value)
            return
        ref = change.control.partition(".")[0]
        for link in self.machine.links:
            if link.ref == ref and not isinstance(link, ServoLink):
                raise ValidationFailed(f"{ref} can't be operated by hand: {_link_words(link)}")
        super().refuse(change)

    def operate(self, control: str, value: ControlValue) -> list[list[Any]]:
        if self.ground and control.startswith(FLOOR):
            self.ground.operate(control, value)
            return []
        if self.things and control == _THINGS_BACK:
            if value:
                self.things.restart()
            return []
        if self.sky and control.startswith(FLIGHT):
            operate_flight(self.sky, control, value)
            return []
        if not control.startswith(_HAND):
            return super().operate(control, value)
        self.hands[control.removeprefix(_HAND)] = self._goal(control, value)
        return []

    def _goal(self, control: str, value: ControlValue) -> float:
        """Where a hand pushes a joint to, in rad or m. Raises if it can't."""
        name = control.removeprefix(_HAND)
        if name not in self.machine.hands:
            known = [_HAND + j for j in self.machine.hands]
            raise ValidationFailed(f"no joint {name!r} that can be pushed by hand", {"known": known})
        joint = next(j for j in self.machine.joints.joints if j.id == name)
        if isinstance(value, bool) or not isinstance(value, int | float):
            raise ValidationFailed(f"{control} needs a position in {_shown(joint)}")
        assert joint.limits is not None
        goal = q(value, _shown(joint)).m_as(_unit(joint))
        low, high = joint.limits.lower.m_as(_unit(joint)), joint.limits.upper.m_as(_unit(joint))
        if not low - 1e-9 <= goal <= high + 1e-9:
            raise ValidationFailed(
                f"{control} goes from {_length(joint, low)} to {_length(joint, high)}, not to {value:g}"
            )
        return goal

    def _pushes(self) -> list[list[float]]:
        """The hands that push now, for the shafts. Those that have arrived let go."""
        rows = []
        for name, goal in list(self.hands.items()):
            joint = next(j for j in self.machine.joints.joints if j.id == name)
            n, unit = self.machine.joints.independent.index(name), _unit(joint)
            if abs(self.x[n] - goal) < _HAND_THERE[unit]:
                del self.hands[name]
            else:
                rows.append([n, goal, _HAND_SPEED[unit], _HAND_FORCE[unit]])
        return rows

    def on(self, until: float, edges: list[list[Any]]) -> Any:
        rows = []
        while True:
            start = self.live.t
            grid = (int(start / EXCHANGE_S + 1e-6) + 1) * EXCHANGE_S
            end = until if grid > until - 1e-6 else round(grid, 9)
            edges = edges + self._press() + self._means()
            frozen = self._frozen(end - start)
            frozen["heard"], self._heard = self._heard, []
            frozen["hands"] = self._pushes()
            rows.append(self.live.step(end, edges, frozen))
            edges = []
            state = self.live.shafts
            self.x, self.v = state.x, state.v
            self.hits += [(t, int(j), v) for t, j, v in state.hits]
            if self.ground and state.body:
                self.ground.heard(state.body, end)
            if len(self.motion) * SAMPLE_S <= end + 1e-6:
                self._log()
            if end == until:
                return np.concatenate(rows)

    def _positions(self) -> Any:
        return self.machine.joints.positions(self.x)

    def _log(self) -> None:
        joints = self.machine.joints
        now, before = self.live.shafts.impulse or self._impulse, self._impulse
        ratios = [d.motor.ratio for d in self.machine.drives]
        turned = [(a - b) / SAMPLE_S * r for a, b, r in zip(now, before, ratios, strict=True)]
        self._impulse = now
        there = floor_row(self.ground) if self.ground else []
        loose = self.things.row() if self.things else []
        air = flight_row(self.sky, self._throttles()) if self.sky else []
        self.motion.append(
            [*joints.positions(self.x), *joints.positions(self.v), *turned, *there, *loose, *air]
        )

    def _throttles(self) -> dict[int, float | None]:
        said = self.live.shafts.throttle
        return {d.motor.joint: x for d, x in zip(self.machine.drives, said, strict=False)}

    def flown(self) -> Flown:
        """What the run knows about the propellers, besides where it was."""
        assert self.sky
        turns = {d.motor.joint: (d, n) for n, d in enumerate(self.machine.drives)}
        out, armed = Flown(self.sky.strikes), self.live.shafts.armed
        for r in self.sky.rotors:
            if r.index not in turns:
                continue
            drive, n = turns[r.index]
            if armed and armed[n] is False and self.live.shafts.throttle[n] == 0 and abs(self.v[r.index]) < 1:
                out.asleep.append(drive.motor.esc or drive.motor.ref)
            if self.v[r.index] * r.sign < -10:
                out.backwards.append(drive.motor.ref)
        return out

    def _linked(self) -> dict[str, Any]:
        """The controls that joints operate, with their values now."""
        at, out = self._positions(), dict[str, Any]()
        by_id = {j.id: j for j in self.machine.joints.joints}
        for link in self.machine.links:
            if isinstance(link, ServoLink):
                continue
            if isinstance(link, LineLink):
                assert self.machine.ground
                dark = self.machine.ground.darkness(self.machine.eyes[link.ref])
                out[f"{link.ref}.darkness"] = round(100 * dark)
                continue
            if isinstance(link, MotionLink):
                felt = self._felt(link.ref)
                for axis, a, w in zip("xyz", felt.acceleration, felt.turning, strict=True):
                    out[f"{link.ref}.acceleration_{axis}"] = float(a)
                    out[f"{link.ref}.rotation_{axis}"] = degrees(float(w))
                continue
            if isinstance(link, SightLink):
                eye = self.machine.eyes[link.ref]
                if self.sky:
                    far = self.sky.distance(eye.at, eye.way)
                else:
                    assert self.machine.ground
                    far = self.machine.ground.distance(eye)
                out[f"{link.ref}.distance"] = self._sensed(link.ref, far)
                continue
            x, unit = float(at[self.where[link.joint_id]]), _unit(by_id[link.joint_id])
            if isinstance(link, SwitchLink):
                beyond = x - link.at.m_as(unit)
                out[f"{link.ref}.active"] = beyond >= 0 if link.pressed == "above" else beyond <= 0
            elif isinstance(link, KnobLink):
                zero, full = link.at_zero.m_as(unit), link.at_full.m_as(unit)
                out[f"{link.ref}.position"] = min(max((x - zero) / (full - zero), 0.0), 1.0)
            elif isinstance(link, DistanceLink):
                far = (x - link.at_zero.m_as("m")) * (1 if link.grows == "above" else -1)
                out[f"{link.ref}.distance"] = self._sensed(link.ref, far)
            else:
                angle = (link.at_home.m_as("rad") + link.turns * x) % (2 * pi)
                out[f"{link.ref}.angle"] = degrees(angle)
        return out

    def _felt(self, ref: Ref) -> Any:
        assert self.sky
        return next(x for f, x in zip(self.sky.feelers, self.sky.felt, strict=True) if f.ref == ref)

    def _read(self, control: str, value: Any) -> bool:
        """Sets what a sensor on a data line measures. Only the code sees it, so the circuit needn't know."""
        ref, _, name = control.partition(".")
        device = DEVICES.get(base_of(self.library[ref].id))
        reading = next((r for r in device.readings if r.name == name), None) if device else None
        if reading is None:
            return False
        if reading.step:
            value = round(value / reading.step) * reading.step
        instance = find_component(self.circuit, ref)
        instance.params = {**instance.params, name: q(value, reading.unit) if reading.unit else value}
        return True

    def _sensed(self, ref: Ref, far: float) -> float:
        """What a distance sensor makes of a distance in m, in its own unit."""
        seen_from = _seen_from(self.library[ref])
        assert seen_from is not None
        far = q(far, "m").m_as(seen_from.unit) if isfinite(far) else seen_from.high
        return min(max(far, seen_from.low), seen_from.high)

    def _readings(self, program: Program) -> Values:
        """An angle sensor follows its joint also between two steps, at the speed that the joint has now."""
        out = super()._readings(program)
        speeds = self.machine.joints.positions(self.v)
        for link in self.machine.links:
            if isinstance(link, AngleLink) and link.ref in out:
                (t, value), *_ = out[link.ref]["angle"]
                assert not isinstance(value, str)
                rate = degrees(speeds[self.where[link.joint_id]]) * link.turns
                ahead = [n * self.step_s / _LOOKS for n in range(_LOOKS)]
                out[link.ref]["angle"] = [(t + h, (value + rate * h) % 360) for h in ahead]
        return out

    def _press(self) -> list[list[Any]]:
        """The joints operate their switches, knobs and sensors."""
        edges: list[list[Any]] = []
        for control, value in self._linked().items():
            old = self.told.get(control)
            if old is not None and (old == value if isinstance(value, bool) else abs(old - value) < 1e-5):
                continue
            self.told[control] = value
            if old is None:
                continue
            if self._read(control, value):
                continue
            edges += self.operate(control, value)
            if isinstance(value, bool) and len(self.happened) < _MAX_EVENTS:
                ref = control.partition(".")[0]
                self.happened.append(Happened(self.live.t, ref, "pressed" if value else "let go"))
        return edges


# --- Tools ----------------------------------------------------------------------------------------


class LinkIn(Model):
    links: list[Link] = Field(
        default_factory=list, description="Added, or in place of the link that the same part had"
    )
    remove: list[Ref] = Field(default_factory=list, description="Parts whose link goes away")


class MachineMotor(Model):
    actuator_id: Id
    ref: Ref | None = Field(description="The motor in the circuit")
    joint_id: Id
    works: bool = Field(description="Whether a live run can move it")
    message: str = Field(description="Why not, or how it is simulated")


class MachineJoint(Model):
    joint_id: Id
    turns: bool
    start: Quantity
    lower: Quantity | None = Field(description="End stop, if the joint has limits")
    upper: Quantity | None
    by_hand: str | None = Field(
        description="The control with which a person pushes this joint, in mm or deg, also in the `moments` "
        "of machine_run"
    )


class Linkable(Model):
    """A part of the circuit that a joint can operate."""

    ref: Ref
    kind: Kind
    name: str
    component_id: Id


class Light(Model):
    """An LED of the circuit."""

    ref: Ref
    name: str
    color: str
    bright: float = Field(description="Current in A at which it is about as bright as it gets")


class FloorWheelOut(Model):
    joint_id: Id
    diameter: Quantity


class FloorOut(Model):
    """The floor as the machine stands on it."""

    floor: Floor
    works: bool
    wheels: list[FloorWheelOut]
    outline: list[tuple[float, float]] = Field(
        description="The machine from above, in mm in the frame of the assembly. This is what bumps"
    )
    level: Quantity = Field(description="Height of the floor in the assembly")
    controls: list[str] = Field(
        description="For the `moments` of machine_run: floor:restart (true puts the machine back at the "
        "start), and the place of each box in mm"
    )


class FlightOut(Model):
    flight: Flight
    works: bool
    check: FlyCheck | None = Field(description="Will it fly? Worked out without a run")
    controls: list[str] = Field(
        description="For the `moments` of machine_run: flight:restart (true puts it back where it started), "
        "and the wind along x and y in m/s"
    )


class MachineOut(Model):
    motors: list[MachineMotor]
    joints: list[MachineJoint]
    links: list[Link]
    says: list[str] = Field(description="The links in words")
    linkable: list[Linkable] = Field(description="Parts of the circuit that machine_link can link")
    lights: list[Light]
    code: Ref | None = Field(description="The board whose code runs, if there is any")
    controls: list[Control] = Field(description="What a person can operate; joints operate the others")
    problems: list[str] = Field(description="What isn't simulated, by name and with the reason")
    assumptions: list[str]
    floor: FloorOut | None = Field(default=None, description="For a machine on wheels")
    things: list[Thing] = Field(
        default_factory=list, description="Loose things on the table, from machine_things"
    )
    flight: FlightOut | None = Field(default=None, description="For a machine that flies")
    things_revision: str = Field(
        description="Of these things. With it, machine_things keeps somebody else's change"
    )
    table: Quantity = Field(description="Height of the table in the assembly: its lowest point")
    floor_revision: str = Field(
        description="Of the floor in the project. With it, machine_floor keeps somebody else's change"
    )


def _floor_revision(floor: Floor | None) -> str:
    return content_hash([floor])[:16] if floor else "none"


def _things_revision(things: list[Thing]) -> str:
    return content_hash(things)[:16] if things else "none"


def _floor_out(floor: Floor | None, ground: Ground | None) -> FloorOut | None:
    if floor is None:
        return None
    if ground is None:
        return FloorOut(floor=floor, works=False, wheels=[], outline=[], level=q(0, "mm"), controls=[])
    return FloorOut(
        floor=floor,
        works=True,
        wheels=[
            FloorWheelOut(joint_id=w.name, diameter=q(round(w.radius * 2000, 2), "mm"))
            for w in ground.wheels
            if w.radius
        ],
        outline=[(round(x * 1000, 1), round(y * 1000, 1)) for x, y in ground.outline],
        level=q(round(ground.level * 1000, 2) + 0.0, "mm"),
        controls=ground.controls(),
    )


class NoArgs(Model):
    """No arguments."""


def _board(store: ProjectStore, circuit: Circuit, ref: Ref | None) -> Ref | None:
    """The board whose code runs. None if there is no code."""
    if ref is not None:
        return ref
    here = {c.ref for c in circuit.components}
    found = []
    for name in sketches(store):
        try:
            code_for(store, name)
        except ForgeError:
            continue
        found += [name] if name in here else []
    if len(found) > 1:
        raise ValidationFailed(f"several boards have code ({', '.join(found)}); say which one with ref")
    return found[0] if found else None


_WAYS = {
    "dc_brushed": "from the current in its winding, against its own friction",
    "bldc": "from the current that its speed controller gives it, against its own friction",
    "hobby_servo": "to the angle that its pulses ask for, as fast as it can",
    "stepper_bipolar": "from the current in its windings, step by step",
    "stepper_unipolar": "from the current in its windings, step by step",
}


def _describe(store: ProjectStore, bench: Bench) -> MachineOut:
    machine = machine_of(store, bench, {})
    joints = machine.joints
    ways = {d.actuator.id: _WAYS[d.kind] for d in machine.drives}
    at = joints.positions(machine.start)
    board = _board(store, bench.circuit, None)
    linked = {link.ref for link in machine.links} | {d.motor.ref for d in machine.drives}
    flight = load_links(store).flight

    def limit(j: Joint, which: str) -> Quantity | None:
        return _length(j, getattr(j.limits, which).m_as(_unit(j))) if j.limits else None

    return MachineOut(
        motors=[
            MachineMotor(
                actuator_id=a.id, ref=a.circuit_ref, joint_id=a.joint_id, works=a.id in ways,
                message=ways.get(a.id) or machine.still[a.id],
            )
            for a in store.load_assembly().actuators
        ],
        joints=[
            MachineJoint(
                joint_id=j.id, turns=j.kind == "revolute", start=_length(j, float(x)),
                lower=limit(j, "lower"), upper=limit(j, "upper"),
                by_hand=_HAND + j.id if j.id in machine.hands else None,
            )
            for j, x in zip(joints.joints, at, strict=True)
        ],
        links=machine.links,
        says=[_link_words(link) for link in machine.links],
        linkable=[
            Linkable(ref=c.ref, kind=kind, name=part.name, component_id=c.component_id)
            for c in machine.circuit.components
            for part in [get_part(c.component_id)]
            if (kind := _linkable(part))
        ],
        lights=[
            Light(ref=c.ref, name=part.name, color=led_color(part.name), bright=most / 2)
            for c in machine.circuit.components
            for part in [get_part(c.component_id)]
            if "LED" in part.name and {p.id for p in part.pins} == {"A", "K"}
            if (most := quantity(c, part, "max_current", "A"))
        ],
        code=board,
        controls=[
            c
            for c in controls(machine.circuit, bench.pins)
            if (c.ref not in linked or c.id.endswith(_SCREW)) and not (c.kind == "pin" and board)
        ],
        problems=machine.problems,
        assumptions=machine.assumptions,
        floor=_floor_out(floor := (kept := load_links(store)).floor, machine.ground),
        things=kept.things,
        flight=FlightOut(
            flight=flight,
            works=bool(machine.rotors),
            check=fly_check(machine.rotors, machine.circuit, store.load_assembly(), joints)
            if machine.rotors else None,
            controls=flight_controls() if machine.rotors else [],
        ) if flight else None,
        things_revision=_things_revision(kept.things),
        table=q(round(_table(store) * 1000, 2) + 0.0, "mm"),
        floor_revision=_floor_revision(floor),
    )  # fmt: skip


@tool(name="machine_get", title="Get the whole machine", read_only=True, destructive=False, recorded=False)
def machine_get(ctx: ToolContext, inp: NoArgs) -> MachineOut:
    """How circuit and moving parts belong together: which motor of the circuit drives which joint and how it
    is simulated, which joint presses which switch or turns which sensor, what a person can operate, and what
    can't be simulated and why. Motors are linked by the circuit_ref of assembly_set_actuator, switches and
    sensors by machine_link. The circuit is the user's draft, or the design if there is no draft."""
    return _describe(ctx.project, current_bench(ctx.project))


@tool(name="machine_link", title="Link joints to switches and sensors", read_only=True, destructive=False)
def machine_link(ctx: ToolContext, inp: LinkIn) -> MachineOut:
    """Say which joint operates which part of the circuit, for machine_run and the live mode: a switch, button
    or Hall sensor that is pressed on one side of a position, a potentiometer that a joint turns, an AS5600
    whose magnet sits on a joint, a distance sensor that sees what a joint moves, or how a servo is mounted.
    For an end switch, put it a little before the limit of the joint. This is kept in the project and isn't
    part of what the gates approve."""
    store, bench = ctx.project, current_bench(ctx.project)
    with store.lock("machine"):
        kept = load_links(store)
        items = {link.ref: link for link in kept.items}
        for ref in inp.remove:
            if items.pop(ref, None) is None:
                raise NotFound(f"no joint operates {ref}", {"known": sorted(items)})
        assembly = store.load_assembly()
        joints = {j.id: j for j in assembly.joints if j.kind in ("revolute", "prismatic")}
        for link in inp.links:
            if problem := _link_problem(link, bench.circuit, joints, assembly):
                raise ValidationFailed(problem)
            items[link.ref] = link
        _save(store, kept.model_copy(update={"items": list(items.values())}))
    return _describe(store, bench)


class FloorIn(Model):
    floor: Floor | None = Field(description="In place of the floor before. null takes the floor away")
    revision: str | None = Field(
        default=None,
        description="The floor_revision of machine_get that this is based on. Then it is refused if somebody "
        "has changed the floor since",
    )


@tool(name="machine_floor", title="Put the machine on a floor", read_only=True, destructive=False)
def machine_floor(ctx: ToolContext, inp: FloorIn) -> MachineOut:
    """Let a machine on wheels drive, in machine_run and the live mode: say which joints are its wheels, which
    parts slide on the floor, where it starts, and what is there: a room, boxes, walls and lines. It needs
    three places on the floor. Wheels roll, and slip beyond their grip; the motors feel the mass of the whole
    machine; walls and boxes stop it. A distance sensor sees them with a machine_link of the kind `sight`,
    and a line sensor sees the lines with one of the kind `line`.
    This is kept in the project and isn't part of what the gates approve."""
    store, bench = ctx.project, current_bench(ctx.project)
    with store.lock("machine"):
        kept = load_links(store)
        now = _floor_revision(kept.floor)
        if inp.revision is not None and inp.revision != now:
            raise Conflict("the floor has changed since it was read", {"revision": now})
        if inp.floor:
            assembly = store.load_assembly()
            parts = assembly_parts(store, assembly)
            ground_of(inp.floor, assembly, parts, LiveJoints(assembly, parts), [])  # raises what is wrong
        if inp.floor and kept.things:
            raise ValidationFailed(
                "loose things don't work with a machine that drives yet; remove them first"
            )
        if inp.floor and kept.flight:
            raise ValidationFailed("it flies already; take that away first with machine_flight")
        _save(store, kept.model_copy(update={"floor": inp.floor}))
    return _describe(store, bench)


# --- Loose things ---------------------------------------------------------------------------------


def _table(store: ProjectStore) -> float:
    """The machine stands on a table, so that is where its lowest part ends, in m."""
    assembly = store.load_assembly()
    parts = assembly_parts(store, assembly)
    lowest = []
    for i in assembly.instances:
        if box := parts[i.part_id].bounding_box:
            a, b = box.min.m_as("m"), box.max.m_as("m")
            corners = [np.array(c) for c in product(*zip(a, b, strict=True))]
            lowest += [float(to_assembly(i.transform, c)[2]) for c in corners]
    return min(lowest, default=0.0)


@functools.lru_cache(maxsize=256)
def _pieces(path: str, changed: int, size: int) -> tuple[list[Any], float]:
    return convex_pieces(load_shape(Path(path)))


@functools.lru_cache(maxsize=256)
def _hull(path: str, changed: int, size: int) -> tuple[list[Any], float]:
    return [hull_corners(load_shape(Path(path)))], 0.0


def _shapes(
    ctx: ToolContext, assembly: Assembly, find: Callable[[str, int, int], tuple[list[Any], float]]
) -> tuple[dict[str, list[Any]], list[str]]:
    """The corners of every part without its hollows, and the names of those that lost much by that."""
    store = ctx.project
    pieces, rough = dict[str, list[Any]](), []
    names = sorted({i.part_id for i in assembly.instances})
    for n, name in enumerate(names):
        ctx.check_cancelled()
        ctx.progress(0.05 * n / len(names), "finding out where parts can touch things", record=False)
        path = _brep(store, name)
        if not path.exists():
            raise NotFound(f"part {name!r} has no geometry; create it again")
        about = path.stat()
        pieces[name], extra = find(str(path), about.st_mtime_ns, about.st_size)
        if extra > 0.1:
            rough.append(store.load_part(name).name)
    return pieces, rough


def _with_things(ctx: ToolContext, machine: Machine) -> None:
    """Put the loose things of the project beside the machine."""
    store = ctx.project
    things = load_links(store).things
    if not things:
        return
    if machine.ground:
        machine.problems.append("Loose things don't work with a machine that drives yet; they are left out")
        return
    assembly = store.load_assembly()
    pieces, rough = _shapes(ctx, assembly, _pieces)
    joints = machine.joints
    machine.things = Things(things, assembly, joints.mech, pieces, joints.rotors, _table(store))
    machine.problems += machine.things.inside(machine.start)
    machine.assumptions.append(
        "Loose things are hard and slide by the friction coefficient of each. They touch the parts and the "
        "table, but not wires or screws that aren't in the assembly. Hands don't feel them exactly"
    )
    if rough:
        machine.assumptions.append(
            f"Hollows of {', '.join(rough)} are partly filled for touching, so nothing fits deep inside them"
        )


# --- Flying ---------------------------------------------------------------------------------------


def _with_sky(ctx: ToolContext, machine: Machine) -> None:
    """Put a machine with propellers under the sky."""
    flight = load_links(ctx.project).flight
    if not flight or not machine.rotors:
        return
    assembly = ctx.project.load_assembly()
    pieces, _ = _shapes(ctx, assembly, _hull)
    wind = flight.wind_x.m_as("m/s"), flight.wind_y.m_as("m/s")
    machine.sky = Sky(
        assembly, machine.joints.mech, assembly_parts(ctx.project, assembly), pieces, machine.rotors,
        machine.feelers, wind,
    )  # fmt: skip


class FlightIn(Model):
    flight: Flight | None = Field(description="In place of the one before. null takes it away")


@tool(name="machine_flight", title="Let the machine fly", read_only=True, destructive=False)
def machine_flight(ctx: ToolContext, inp: FlightIn) -> MachineOut:
    """Let a machine with propellers fly, in machine_run and the live mode: say which joints carry which
    propellers. It needs brushless motors with speed controllers (ESC) in the circuit, linked to the joints
    with assembly_set_actuator. The answer's `flight.check` says at once whether it can fly: the push against
    the weight, how much throttle it needs to hover, and for how many minutes. A machine_link of the kind
    `motion` lets an MPU6050 feel how it leans and turns, and one of the kind `sight` that looks down measures
    the height. Without code that keeps it level all the time, every drone falls over within a second.
    This is kept in the project and isn't part of what the gates approve."""
    store, bench = ctx.project, current_bench(ctx.project)
    with store.lock("machine"):
        kept = load_links(store)
        if inp.flight:
            if kept.floor or kept.things:
                raise ValidationFailed(
                    "a machine that flies can't have a floor to drive on or loose things yet"
                )
            assembly = store.load_assembly()
            parts = assembly_parts(store, assembly)
            rotors_of(inp.flight, assembly, parts, LiveJoints(assembly, parts))  # raises what is wrong
        _save(store, kept.model_copy(update={"flight": inp.flight}))
    return _describe(store, bench)


class ThingsIn(Model):
    things: Annotated[list[Thing], Field(max_length=MOST_THINGS)] = Field(
        description="In place of those before. An empty list takes all of them away"
    )
    revision: str | None = Field(
        default=None,
        description="The things_revision of machine_get that this is based on. Then it is refused if "
        "somebody has changed them since",
    )


@tool(name="machine_things", title="Put loose things on the table", read_only=True, destructive=False)
def machine_things(ctx: ToolContext, inp: ThingsIn) -> MachineOut:
    """Put boxes, balls and cans beside a machine that stands still, such as a robot arm, so that machine_run
    and the live mode show whether it can push, hold and lift them. They fall, slide and roll, and the motors
    feel their weight. `machine_get` gives the height of the table; x and y are those of the assembly. In
    machine_run, the control `things:restart` with true puts them back. It doesn't work with machine_floor.
    This is kept in the project and isn't part of what the gates approve."""
    store, bench = ctx.project, current_bench(ctx.project)
    if len({t.id for t in inp.things}) < len(inp.things):
        raise ValidationFailed("two things have the same id")
    with store.lock("machine"):
        kept = load_links(store)
        now = _things_revision(kept.things)
        if inp.revision is not None and inp.revision != now:
            raise Conflict("the things have changed since they were read", {"revision": now})
        if kept.floor and inp.things:
            raise ValidationFailed(
                "loose things don't work with a machine that drives yet; use the boxes of machine_floor"
            )
        if kept.flight and inp.things:
            raise ValidationFailed("loose things don't work with a machine that flies yet")
        _save(store, kept.model_copy(update={"things": inp.things}))
    return _describe(store, bench)


class MachineIn(Model):
    ref: Ref | None = Field(
        default=None, description="The board whose code runs. Only needed if several boards have code"
    )
    use_code: bool = Field(
        default=True, description="false: no code runs, and controller pins are controls, such as U1.D5"
    )
    start_positions: dict[Id, Quantity] = Field(
        default_factory=dict, description="Of joints that move by themselves. Default: home, i.e. 0"
    )
    clock: AwareDatetime | NaiveDatetime | None = Field(
        default=None, description="What clock parts show at the start, as for firmware_run"
    )


def _prepare(ctx: ToolContext, inp: MachineIn) -> tuple[Bench, Machine, Program | None]:
    store, bench = ctx.project, current_bench(ctx.project)
    machine = machine_of(store, bench, inp.start_positions)
    if not machine.drives:
        why = " ".join(f"{p}." for p in machine.problems)
        raise ValidationFailed(f"no motor of the circuit moves a joint. {why}".strip())
    _with_things(ctx, machine)
    _with_sky(ctx, machine)
    board = _board(store, bench.circuit, inp.ref) if inp.use_code else None
    return bench, machine, program_for(ctx, bench, board, inp.clock) if board else None


class RunIn(MachineIn):
    length: Duration = Field(
        default=Quantity(value=5, unit="s"), description="In the time of the machine, at most 60 s"
    )
    before: list[BenchChange] = Field(
        default_factory=list, description="Controls at the start, where they differ from the draft's"
    )
    moments: Annotated[list[BenchMoment], Field(max_length=100)] = Field(
        default_factory=list,
        description="What somebody does meanwhile, such as pressing SW1.active at 1 s and letting it go "
        "at 1.2 s, or pushing a joint without a motor with its control `by_hand` from machine_get, or moving "
        "a box on the floor with a control of its `floor`",
    )
    serial_input: Annotated[list[TypedText], Field(max_length=100)] = Field(
        default_factory=list, description="Text for Serial.read, in order"
    )
    title: Annotated[str, Field(min_length=1, max_length=80)] | None = None


class EndStopHit(Model):
    at: Duration
    end: Literal["lower", "upper"]
    speed: Quantity


class JointFacts(Model):
    joint_id: Id
    start: Quantity
    end: Quantity
    lowest: Quantity
    highest: Quantity
    top_speed: Quantity
    moving_at_end: bool
    end_stops: list[EndStopHit] = Field(description="When it ran into the limits of the joint, and how fast")
    positions: list[Quantity] = Field(description="At the `times` of the result")


class StallFact(Model):
    begin: Duration
    end: Duration
    current: Current = Field(description="Mean in this time")


class MotorFacts(Model):
    ref: Ref
    actuator_id: Id
    joint_id: Id
    mean_current: Current = Field(description="Mean of the size. For a stepper, of its first winding")
    peak_current: Current = Field(description="Highest mean over 5 ms")
    energy: Quantity | None = Field(
        description="From the circuit, without the heat of the winding. Not known for servos"
    )
    stalls: list[StallFact] = Field(description="Times when it pushed but didn't turn")
    lost_steps: int | None = Field(description="Steppers: full steps that the shaft didn't follow")


class ThingFact(Model):
    """x and y of its middle, and the height of its lowest point above the table."""

    id: Id
    start: QuantityVec3
    end: QuantityVec3
    highest: Quantity
    lifted: bool = Field(description="At the end it is off the table: held, or lying on something")


class LinkFact(Model):
    at: Duration
    ref: Ref
    what: str


class RunOut(Model):
    run: SimRun
    seconds: float = Field(description="How long it ran; shorter than asked if it took too long to calculate")
    speed: float = Field(description="Simulated time over the time it took; 1 is real time")
    times: list[Duration]
    joints: list[JointFacts]
    motors: list[MotorFacts]
    events: list[LinkFact] = Field(description="When joints pressed and let go their switches")
    drive: DriveFacts | None = Field(default=None, description="What a machine on wheels did on its floor")
    flight: FlightFacts | None = Field(default=None, description="For a machine that flies")
    things: list[ThingFact] = Field(default_factory=list, description="Where loose things went")
    friction_loss: Quantity = Field(description="Lost in gears, bearings and couplings")
    serial: str = Field(description="What the code printed with Serial")
    parts: list[BusPart] = Field(description="Displays, sensors and clocks on I2C or SPI: did they answer?")
    problems: list[str] = Field(description="What went wrong or wasn't simulated, in words")
    assumptions: list[str]


def _periods(which: Any) -> Iterator[tuple[int, int]]:
    """First and last index of each time that it holds."""
    edges = np.flatnonzero(np.diff(np.concatenate([[0], which.astype(int), [0]])))
    for a, b in zip(edges[::2], edges[1::2], strict=True):
        yield int(a), int(b) - 1


def _seconds(t: float) -> Quantity:
    return q(round(t, 4), "s")


def _stops(engine: MachineEngine, hit: tuple[float, int, float]) -> Iterator[tuple[Joint, float]]:
    """The joints whose own limits stopped this movement, with the speed that each had. Several joints can
    follow one motor, and then the first one at its end stops them all."""
    t, own, speed = hit
    joints = engine.machine.joints
    for k, j in enumerate(joints.joints):
        factor = joints.mech.coupling[k, own]
        if not factor or j.limits is None:
            continue
        ends = [end.m_as(_unit(j)) / factor for end in (j.limits.lower, j.limits.upper)]
        reached = joints.high[own] if speed > 0 else joints.low[own]
        if any(abs(end - reached) < 1e-9 for end in ends):
            yield j, speed * factor


def _joint_facts(engine: MachineEngine, motion: Any, marks: Any) -> list[JointFacts]:
    joints, out = engine.machine.joints, []
    for k, j in enumerate(joints.joints):
        x, v = motion[:, k], motion[:, len(joints.joints) + k]
        hits: list[EndStopHit] = []
        for t, way in [(hit[0], v) for hit in engine.hits for stop, v in _stops(engine, hit) if stop is j]:
            if hits and t - hits[-1].at.m_as("s") < 0.02:
                continue
            fast = q(round(abs(q(way, f"{_unit(j)}/s").m_as(f"{_shown(j)}/s")), 2), f"{_shown(j)}/s")
            hits.append(EndStopHit(at=_seconds(t), end="upper" if way > 0 else "lower", speed=fast))
        fastest = q(float(np.abs(v).max()), f"{_unit(j)}/s").m_as(f"{_shown(j)}/s")
        out.append(
            JointFacts(
                joint_id=j.id,
                start=_length(j, x[0]),
                end=_length(j, x[-1]),
                lowest=_length(j, x.min()),
                highest=_length(j, x.max()),
                top_speed=q(round(fastest, 2), f"{_shown(j)}/s"),
                moving_at_end=bool(abs(v[-1]) > (radians(0.5) if _unit(j) == "rad" else 1e-4)),
                end_stops=hits[:20],
                positions=[_length(j, x[n]) for n in marks],
            )
        )
    return out


def _current_of(drive: Drive, names: list[str]) -> str:
    """The channel with the current that a motor takes. For a stepper, that of its first winding."""
    pin = {"hobby_servo": "VCC", "stepper_bipolar": "A+", "stepper_unipolar": "A"}.get(drive.kind)
    channel = f"I({drive.motor.ref}.{pin})"
    return channel if channel in names else f"I({drive.motor.ref})"


def _motor_facts(engine: MachineEngine, motion: Any, samples: Any) -> list[MotorFacts]:
    out = []
    joints, state = engine.machine.joints, engine.live.shafts
    names = engine.live.channels
    rows = min(len(motion), len(samples))
    for n, d in enumerate(engine.machine.drives):
        ref = d.motor.ref
        part = get_part(find_component(engine.circuit, ref).component_id)
        channel = _current_of(d, names)
        amps = np.abs(samples[:rows, names.index(channel)])
        joint = engine.where[d.actuator.joint_id]
        speed = np.abs(motion[:rows, len(joints.joints) + joint]) * d.motor.ratio
        torque = np.abs(motion[:rows, 2 * len(joints.joints) + n]) / d.motor.ratio
        stuck = np.zeros(rows, dtype=bool)
        if d.kind == "dc_brushed":
            instance = find_component(engine.circuit, ref)
            own = quantity(instance, part, "friction_torque", "N*m") or 0.0
            stuck = (speed < 0.01 * d.free_speed) & (torque > 1.5 * own + 1e-6)
        elif d.kind == "hobby_servo":
            strongest = quantity(find_component(engine.circuit, ref), part, "stall_torque", "N*m") or 0.0
            stuck = (speed < 0.01 * d.free_speed) & (torque > 0.9 * strongest)
        lost = abs(state.slipped[n]) * 4 if d.kind.startswith("stepper") and state.slipped else None
        out.append(
            MotorFacts(
                ref=ref,
                actuator_id=d.actuator.id,
                joint_id=d.actuator.joint_id,
                mean_current=q(round(float(amps.mean()), 4), "A"),
                peak_current=q(round(float(amps.max()), 4), "A"),
                energy=None if d.kind == "hobby_servo" else q(round(state.electric[n], 4), "J"),
                stalls=[
                    StallFact(
                        begin=_seconds(a * SAMPLE_S),
                        end=_seconds(b * SAMPLE_S),
                        current=q(round(float(amps[a : b + 1].mean()), 3), "A"),
                    )
                    for a, b in _periods(stuck)
                    if (b - a) * SAMPLE_S >= _STUCK_S
                ][:20],
                lost_steps=lost,
            )
        )
    return out


def _nearer(a: SimCheck, b: SimCheck) -> bool:
    """Whether `a` came closer to its limit."""

    def far(c: SimCheck) -> float:
        if not isinstance(c.actual, Quantity) or not isinstance(c.expected, Quantity):
            return 0.0
        return abs(c.actual.m_as(c.expected.unit) - c.expected.value)

    return far(a) < far(b)


def _limits(engine: MachineEngine, samples: Any) -> list[SimCheck]:
    """The limits of the parts, on short pieces of the run. For each check, the first piece where it fails."""
    size, found = round(_PIECE_S / SAMPLE_S), dict[str, SimCheck]()
    ends = [*range(0, max(len(samples) - size // 2, 1), size), len(samples)]
    for a, b in pairwise(ends):
        for check in limits_of(engine.circuit, waves_of(engine.live, samples[a:b])):
            old = found.get(check.name)
            if old is None or (old.passed and (not check.passed or _nearer(check, old))):
                found[check.name] = check
    return list(found.values())


def _frames(run_id: str, names: list[str], rows: Any) -> Iterator[SimFrameBatch]:
    """For the page, which plays them at 60 a second."""
    axis = np.arange(len(rows)) * SAMPLE_S
    times = np.arange(int(axis[-1] * PLAYBACK_RATE) + 1) / PLAYBACK_RATE
    rows = np.stack([np.interp(times, axis, column) for column in rows.T], axis=1)
    size = _BATCH_BYTES // (4 * len(names))
    for first in range(0, len(rows), size):
        yield SimFrameBatch(
            run_id=run_id,
            kind=SimKind.COSIM,
            t0=first / PLAYBACK_RATE,
            dt=1 / PLAYBACK_RATE,
            channels=names,
            frames=base64.b64encode(rows[first : first + size].astype("<f4").tobytes()).decode(),
        )


def _moves(inp: "RunIn") -> list[dict[str, Any]]:
    """Where somebody put boxes during a run, in m, so that the page can show it again."""
    all_of = [(0.0, inp.before), *((m.at.m_as("s"), m.changes) for m in inp.moments)]
    return [
        {
            "at": at,
            "id": c.control.removeprefix(FLOOR)[:-2],
            "axis": c.control[-1],
            "to": float(c.value) / 1000,
        }
        for at, changes in all_of
        for c in changes
        if c.control.startswith(FLOOR)
        and c.control.endswith((".x", ".y"))
        and isinstance(c.value, int | float)
    ]


@tool(name="machine_run", title="Run the whole machine", read_only=True, destructive=False, long_running=True)
def machine_run(ctx: ToolContext, inp: RunIn) -> RunOut:
    """Run the whole machine for a given time without anybody watching: the code of an Arduino Uno or Nano
    drives the circuit, the circuit drives the motors, the motors move the joints, and the joints press end
    switches and turn sensors as machine_link says, which the code reads. `moments` press buttons meanwhile.
    Returns facts: positions over time, end stops that were hit, stalls, currents, lost steps, when switches
    were pressed, Serial, and what couldn't be simulated. Without code, controller pins are set by `before`
    and `moments`. The user can watch it again in the Motion sim tab. It's a run of the draft, so it is never
    evidence for a gate; use spice_run and mjsim_run_scenario for that."""
    length = inp.length.m_as("s")
    if not 0.05 <= length <= MAX_RUN_S:
        raise ValidationFailed(f"a run must last between 50 ms and {MAX_RUN_S:g} s")
    moments = [(m.at.m_as("s"), m.changes) for m in inp.moments]
    typed = [(t.at.m_as("s"), t.text.encode()) for t in inp.serial_input]
    for what, times in (("moments", [t for t, _ in moments]), ("texts for Serial", [t for t, _ in typed])):
        if times != sorted(times) or any(not 0 <= t < length for t in times):
            raise ValidationFailed(f"the {what} must be in order and inside the run")
    bench, machine, program = _prepare(ctx, inp)
    bench = bench.model_copy(deep=True)
    engine = MachineEngine(machine, bench, program, lambda: ctx.cancelled)
    begun, shortened = time.monotonic(), False
    rows: list[Any] = []
    try:
        for change in [*inp.before, *(c for _, changes in moments for c in changes)]:
            engine.refuse(change)
        now = list(inp.before)
        while engine.t < length - 1e-9:
            ctx.check_cancelled()
            ctx.progress(0.05 + 0.9 * engine.t / length, "running the machine")
            if time.monotonic() - begun > WALL_S:
                shortened = True
                break
            soon = engine.t + engine.step_s
            while moments and moments[0][0] < soon - 1e-9:
                now += moments.pop(0)[1]
            texts = [x for x in typed if x[0] < soon - 1e-9]
            typed = typed[len(texts) :]
            rows += engine.forward(now, texts)
            now = []
        took = time.monotonic() - begun
    finally:
        engine.close()
    samples = np.concatenate(rows)
    motion = np.array(engine.motion)
    seconds, said = engine.t, engine.said
    marks = np.linspace(0, len(motion) - 1, min(_POSITIONS, len(motion))).round().astype(int)
    joints, motors = _joint_facts(engine, motion, marks), _motor_facts(engine, motion, samples)
    checks = _limits(engine, samples)
    problems = [*machine.problems]
    if shortened:
        problems.append(f"It took too long to calculate, so it ends after {seconds:.3g} s")
    for m in motors:
        for s in m.stalls[:3]:
            problems.append(
                f"{m.ref} stalls from {s.begin} to {s.end}: it draws {s.current} and doesn't turn. A real "
                "motor gets hot"
            )
        if m.lost_steps:
            problems.append(f"{m.ref} loses {m.lost_steps} full steps")
    for j in joints:
        for hit in j.end_stops[:3]:
            problems.append(f"{j.joint_id} runs into its {hit.end} end stop at {hit.at} with {hit.speed}")
    lay = list[ThingFact]()
    if engine.things:
        wide = len(thing_channels(engine.things.things))
        lay = [
            ThingFact(
                id=f.id,
                start=QuantityVec3(value=[round(v * 1000, 1) + 0.0 for v in f.start], unit="mm"),
                end=QuantityVec3(value=[round(v * 1000, 1) + 0.0 for v in f.end], unit="mm"),
                highest=q(round(f.highest * 1000, 1) + 0.0, "mm"),
                lifted=f.lifted,
            )
            for f in engine.things.facts(motion[:, len(engine.names) - wide :])
        ]
    drove = None
    if engine.ground:
        there = motion[:, len(engine.names) - len(floor_channels(engine.ground)) :]
        drove = drive_facts(engine.ground, there, SAMPLE_S, marks)
        problems += drive_problems(drove)
    flew = None
    if engine.sky:
        air = motion[:, len(engine.names) - len(flight_channels(engine.sky)) :]
        flew = flight_facts(engine.sky, air, SAMPLE_S, marks)
        problems += flight_problems(flew, engine.flown())
    problems += [describe_check(c) for c in checks if not c.passed]
    parts: list[BusPart] = []
    if program:
        names = {n: pin for pin, n in program.numbers.items()}
        parts = describe(program.every, said.report, waves_of(engine.live, samples), names)
        problems += strangers(engine.circuit, program.every, said.report)
    assumptions = [
        "This is a run of the draft, so it proves nothing about the design",
        "Winding currents come from ngspice, the movement from the inertia and loads of the assembly",
        f"Switches, sensors and code hear of each other within {engine.step_s * 1000:g} ms",
        *(["The code ran in an emulator of the ATmega328P chip (avr8js)"] if program else []),
        *machine.assumptions,
        *engine.live.netlist.assumptions,
    ]
    channels = [_current_of(d, engine.live.channels) for d in machine.drives]
    wide = min(len(motion), len(samples))
    kept = np.column_stack(
        [motion[:wide], *(samples[:wide, engine.live.channels.index(c)] for c in channels)]
    )
    run = SimRun(
        id=f"cosim-{uuid.uuid4().hex[:10]}",
        kind=SimKind.COSIM,
        title=inp.title or "Whole machine",
        inputs_hash=content_hash(
            [
                engine.live.netlist.text,
                machine.joints.mech.xml,
                inp,
                *([engine.ground.floor] if engine.ground else []),
                *(engine.things.things if engine.things else []),
            ]
        ),
        parameters={"draft": True, "stop_time": q(seconds, "s")},
        status="completed",
        checks=[c.model_copy(update={"requirement_ids": []}) for c in checks],
        assumptions=list(dict.fromkeys(assumptions)),
        completed_at=utcnow(),
    )
    store = ctx.project
    path = store.run_path(run.id, run.kind, "results.npz")
    path.parent.mkdir(parents=True, exist_ok=True)
    axis = np.arange(wide) * SAMPLE_S
    np.savez_compressed(path, time=axis, names=[*engine.names, *channels], values=kept.T)
    run.results_ref = store.relative(path)
    store.save_run(run)
    stands = _floor_out(machine.ground.floor, machine.ground) if machine.ground else None
    ctx.emit("sim.started", SimStarted(
        run_id=run.id, kind=run.kind, title=run.title, circuit=bench.circuit,
        floor=stands.model_dump(mode="json") | {"moves": _moves(inp)} if stands else None,
        things=[t.model_dump(mode="json") for t in engine.things.things] if engine.things else None,
    ))  # fmt: skip
    for batch in _frames(run.id, [*engine.names, *channels], kept):
        ctx.emit("sim.frame_batch", batch)
    ctx.emit("sim.completed", run)
    return RunOut(
        run=run,
        seconds=round(seconds, 4),
        speed=round(seconds / took, 3),
        times=[_seconds(float(n) * SAMPLE_S) for n in marks],
        joints=joints,
        motors=motors,
        events=[LinkFact(at=_seconds(e.t), ref=e.ref, what=e.text) for e in engine.happened],
        drive=drove,
        flight=flew,
        things=lay,
        friction_loss=q(round(engine.live.shafts.rubbed, 4), "J"),
        serial=said.serial.decode(errors="replace"),
        parts=parts,
        problems=list(dict.fromkeys(problems)),
        assumptions=run.assumptions,
    )


# --- For the app ----------------------------------------------------------------------------------


class MachineStartOut(Model):
    session_id: Id
    channels: list[str]
    motion: list[str] = Field(
        description="q(joint) in rad or m, qd(joint) its speed, tau(motor) at the joint"
    )
    dt: float = Field(description="Seconds between two samples")
    displays: list[Display]
    unfinished: list[str]
    machine: MachineOut


@tool(
    name="machine_live_start",
    title="Start the live machine",
    read_only=True,
    destructive=False,
    long_running=True,
    recorded=False,
    for_app=True,
)
def machine_live_start(ctx: ToolContext, inp: MachineIn) -> MachineStartOut:
    """For the app, where a person watches the 3D model move and presses buttons: start code, circuit and
    moving parts together and keep them running. It stops by itself when nobody asks for samples. To find out
    what a machine does, use machine_run, which returns facts."""
    leave_running(ctx)
    bench, machine, program = _prepare(ctx, inp)
    session = begin(ctx.project.id, bench, program, partial(MachineEngine, machine))
    engine = session.engine
    assert isinstance(engine, MachineEngine)
    return MachineStartOut(
        session_id=session.id,
        channels=session.live.channels,
        motion=engine.names,
        dt=SAMPLE_S,
        displays=[*(shown(program.every, [], 0) if program else []), *seen(session.circuit, None, 0)],
        unfinished=engine.unfinished,
        machine=_describe(ctx.project, bench).model_copy(
            update={"code": program.board.ref if program else None, "controls": engine.controls()}
        ),
    )


class MachineStepOut(LiveStepOut):
    motion_first: int = Field(description="Number of the first row of `motion`")
    motion: str = Field(description="Base64 of 32-bit floats: a row per sample, a column per name")
    events: list[LinkFact] = Field(description="Switches that joints pressed or let go since the last call")
    pressed: dict[Ref, bool | float] = Field(description="What joints operate now, by part")
    notes: list[str] = Field(description="End stops and bumps since the last call, in words")


@tool(
    name="machine_live_step",
    title="Follow the live machine",
    read_only=True,
    destructive=False,
    recorded=False,
    for_app=True,
)
def machine_live_step(ctx: ToolContext, inp: LiveStepIn) -> MachineStepOut:
    """For the app: operate controls of the live machine, and get what happened since the last call."""
    session = find_session(ctx, inp.session_id)
    engine = session.engine
    if not isinstance(engine, MachineEngine):
        raise ValidationFailed("this live run has no moving parts; use firmware_live_step")
    out = follow(ctx, session, inp)
    first, told, hit, bumped, struck = engine.sent
    rows = engine.motion[first:]
    events, hits = engine.happened[told:], engine.hits[hit:]
    bumps = engine.ground.bumps[bumped:] if engine.ground else []
    strikes = engine.sky.strikes[struck:] if engine.sky else []
    engine.sent = (
        first + len(rows), told + len(events), hit + len(hits), bumped + len(bumps), struck + len(strikes),
    )  # fmt: skip
    return MachineStepOut(
        **dict(out),
        motion_first=first,
        motion=base64.b64encode(np.array(rows, dtype="<f4").tobytes()).decode(),
        events=[LinkFact(at=_seconds(e.t), ref=e.ref, what=e.text) for e in events],
        pressed={k.partition(".")[0]: v for k, v in dict(engine.told).items()},
        notes=[
            f"{j.id} ran into its end stop at {hit[0]:.2f} s" for hit in hits for j, _ in _stops(engine, hit)
        ]
        + [f"It bumped into {b.thing} at {b.t:.2f} s" for b in bumps]
        + [
            f"The propeller {s.what} broke on the floor at {s.t:.2f} s. Put it back at the start to repair it"
            for s in strikes
            if s.propeller
        ],
    )


@tool(
    name="machine_live_stop",
    title="Stop the live machine",
    read_only=True,
    destructive=False,
    recorded=False,
    for_app=True,
)
def machine_live_stop(ctx: ToolContext, inp: LiveStopIn) -> LiveStopOut:
    """For the app: end the live machine. The draft keeps the switches and knobs as they were left."""
    return LiveStopOut(stopped=stop_session(ctx, inp.session_id, inp.changes))
