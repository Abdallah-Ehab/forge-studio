# pyright: reportAttributeAccessIssue=false
"""Assembly to MuJoCo model (MJCF).

Everything is in SI units and in assembly coordinates: every body frame coincides with the assembly frame at
the home pose, so joint origins, axes and centres of mass can be read off directly. Bodies carry mass
properties only. There are no contacts: collisions are a geometric check on the CAD shapes.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
from math import pi
from xml.sax.saxutils import quoteattr

import mujoco
import numpy as np
from forge_core.errors import ValidationFailed
from forge_core.schemas import Actuator, Assembly, Component, Joint, Part, Transform
from forge_core.units import Quantity

from forge_physics.motors import Curve, curve_points, motor_curve
from forge_physics.surroundings import DRY_FRICTION, SHAFT_RADIUS, Warming, rubbing, warming

GRAVITY = 9.80665
TIMESTEP = 0.001
COUPLINGS = ("gear", "screw", "belt")


@dataclass(frozen=True)
class Drive:
    """An actuator in plain SI units. Torque (or force) and speed are at the motor shaft."""

    id: str
    joint: str
    ratio: float
    efficiency: float  # gearbox and any coupling after it
    curve: Curve
    rotor_inertia: float
    travel: float | None  # rad, limited by the part itself
    warming: Warming | None = None


@dataclass
class MechModel:
    xml: str
    joints: list[Joint]  # the moving ones, in the order of MuJoCo's coordinates
    independent: list[str]
    coupling: np.ndarray  # q_all = coupling @ q_independent
    drives: list[Drive]
    assumptions: list[str] = field(default_factory=list)

    def compile(self) -> mujoco.MjModel:
        try:
            model = mujoco.MjModel.from_xml_string(self.xml)
        except ValueError as exc:
            raise ValidationFailed(f"MuJoCo rejects this assembly: {exc}") from exc
        order = [mujoco.mj_id2name(model, mujoco.mjtObj.mjOBJ_JOINT, n) for n in range(model.njnt)]
        assert order == [j.id for j in self.joints]
        return model


def _n(*values: float) -> str:
    return " ".join(f"{0.0 if abs(v) < 1e-15 else v:.9g}" for v in values)


def _rotation(w: float, x: float, y: float, z: float) -> np.ndarray:
    n = np.linalg.norm([w, x, y, z])
    w, x, y, z = w / n, x / n, y / n, z / n
    return np.array(
        [
            [1 - 2 * (y * y + z * z), 2 * (x * y - w * z), 2 * (x * z + w * y)],
            [2 * (x * y + w * z), 1 - 2 * (x * x + z * z), 2 * (y * z - w * x)],
            [2 * (x * z - w * y), 2 * (y * z + w * x), 1 - 2 * (x * x + y * y)],
        ]
    )


def to_assembly(transform: Transform, point: np.ndarray) -> np.ndarray:
    """A point (m) of an instance, in assembly coordinates at the home pose."""
    return _rotation(*transform.rotation) @ point + np.array(transform.translation.m_as("m"))


def _point_inertia(mass: float, offset: np.ndarray) -> np.ndarray:
    return mass * (offset @ offset * np.eye(3) - np.outer(offset, offset))


def _inertial(part: Part, transform: Transform, payloads: list[tuple[float, np.ndarray]]) -> str:
    if part.mass is None or part.center_of_mass is None or part.inertia is None:
        raise ValidationFailed(f"part {part.id!r} has no mass properties")
    r = _rotation(*transform.rotation)
    i = part.inertia
    tensor = np.array([[i.ixx, i.ixy, i.ixz], [i.ixy, i.iyy, i.iyz], [i.ixz, i.iyz, i.izz]])
    tensor = r @ (tensor * Quantity(value=1, unit=i.unit).m_as("kg*m^2")) @ r.T
    pieces = [
        (part.mass.m_as("kg"), to_assembly(transform, np.array(part.center_of_mass.m_as("m")))),
        *payloads,
    ]
    mass = sum(m for m, _ in pieces)
    if mass <= 0:
        raise ValidationFailed(f"part {part.id!r} has no mass")
    centre = sum((m * p for m, p in pieces), np.zeros(3)) / mass
    for m, p in pieces:
        tensor = tensor + _point_inertia(m, p - centre)
    t = tensor
    full = _n(t[0, 0], t[1, 1], t[2, 2], t[0, 1], t[0, 2], t[1, 2])
    return f'<inertial pos="{_n(*centre)}" mass="{_n(mass)}" fullinertia="{full}"/>'


def _si(value: Quantity | None, unit: str, what: str) -> float:
    if value is None:
        return 0.0
    if not value.is_compatible(unit):
        raise ValidationFailed(f"{what} needs a unit compatible with {unit}, not {value.unit}")
    return value.m_as(unit)


def _joint_xml(joint: Joint, armature: float, rubs: float = 0.0) -> str:
    turning = joint.kind == "revolute"
    damping = _si(joint.damping, "N*m*s/rad" if turning else "N*s/m", f"damping of joint {joint.id!r}")
    friction = _si(joint.friction, "N*m" if turning else "N", f"friction of joint {joint.id!r}") or rubs
    if damping < 0 or friction < 0:
        raise ValidationFailed(f"joint {joint.id!r} can't have negative damping or friction")
    axis = np.array(joint.axis) / np.linalg.norm(joint.axis)
    out = f'<joint name={quoteattr(joint.id)} type="{"hinge" if turning else "slide"}"'
    out += f' pos="{_n(*joint.origin.m_as("m"))}" axis="{_n(*axis)}"'
    if joint.limits:
        unit = "rad" if turning else "m"
        out += f' range="{_n(joint.limits.lower.m_as(unit), joint.limits.upper.m_as(unit))}"'
    for name, value in (("damping", damping), ("frictionloss", friction), ("armature", armature)):
        if value:
            out += f' {name}="{_n(value)}"'
    return out + "/>"


def _couple(assembly: Assembly, joints: list[Joint]) -> tuple[list[str], np.ndarray, dict[str, float]]:
    """Independent joints, the matrix from them to all joints, and the losses after each driver joint."""
    names = [j.id for j in joints]
    by_driven = {c.driven_joint_id: c for c in assembly.joints if c.kind in COUPLINGS}
    independent = [n for n in names if n not in by_driven]

    def row(name: str, seen: frozenset[str]) -> np.ndarray:
        if name in seen:
            raise ValidationFailed(f"the couplings around joint {name!r} form a loop")
        c = by_driven.get(name)
        if c is None:
            return np.array([float(name == n) for n in independent])
        return _factor(c) * row(c.driver_joint_id or "", seen | {name})

    def loss(name: str) -> float:
        after = [c for c in assembly.joints if c.kind in COUPLINGS and c.driver_joint_id == name]
        return min((c.efficiency * loss(c.driven_joint_id or "") for c in after), default=1.0)

    matrix = np.array([row(n, frozenset()) for n in names]).reshape(len(names), len(independent))
    return independent, matrix, {n: loss(n) for n in independent}


def _factor(coupling: Joint) -> float:
    """Driven position per driver position, in SI units."""
    if coupling.kind == "screw":
        assert coupling.lead
        return coupling.lead.m_as("m") / (2 * pi)
    return 1 / (coupling.ratio or 1)


def _check_against_library(actuator: Actuator, component: Component, curve: Curve) -> None:
    """A curve typed in by hand must not promise more than the part it names."""
    for name, unit, claimed in (
        ("stall_torque", "N*m", max(t for _, t in curve)),
        ("holding_torque", "N*m", max(t for _, t in curve)),
        ("no_load_speed", "rad/s", curve[-1][0]),
        ("speed", "rad/s", curve[-1][0]),
    ):
        limit = component.params.get(name)
        if isinstance(limit, Quantity) and claimed > 1.01 * limit.m_as(unit):
            raise ValidationFailed(
                f"the curve of actuator {actuator.id!r} exceeds the {name} of {component.id} in the library",
                {"library": limit.model_dump(), "curve": {"value": claimed, "unit": unit}},
            )


def _drive(
    actuator: Actuator, joint: Joint, losses: float, parts: Mapping[str, Component], notes: list[str]
) -> Drive:
    component = parts.get(actuator.component_id or "")
    inertia = _si(actuator.rotor_inertia, "kg*m^2", "rotor_inertia")
    label = f"actuator {actuator.id!r}"
    if component is None:
        notes.append(f"Unverified: {label} names no library part, so nothing backs its values.")
    elif component.verification == "unverified":
        notes.append(f"Unverified: the library data of {component.id} ({label}).")
    linear = actuator.kind == "linear"
    if linear != (joint.kind == "prismatic"):
        raise ValidationFailed(
            f"{label} is {actuator.kind} but joint {joint.id!r} is {joint.kind}. Drive a prismatic joint "
            "with a linear actuator, or add a revolute joint and couple the two with a screw joint."
        )
    if linear:
        params = component.params if component else {}
        force, speed = (
            actuator.max_force or params.get("max_force"),
            actuator.max_speed or params.get("max_speed"),
        )
        if not isinstance(force, Quantity) or not isinstance(speed, Quantity):
            raise ValidationFailed(f"{label} needs max_force and max_speed")
        curve: Curve = [(0.0, _si(force, "N", "max_force")), (_si(speed, "m/s", "max_speed"), 0.0)]
        if curve[1][0] <= 0 or curve[0][1] <= 0:
            raise ValidationFailed(f"{label} needs a positive max_force and max_speed")
        notes.append(f"Assumed: the force of {label} falls linearly to zero at its maximum speed.")
    elif actuator.torque_speed_curve:
        curve = curve_points(actuator.torque_speed_curve)
        if component:
            _check_against_library(actuator, component, curve)
        notes.append(f"Torque-speed curve of {label}: as set on the actuator.")
    elif component:
        if component.params.get("motor_type") == "stepper_bipolar":
            raise ValidationFailed(
                f"{label} has no torque_speed_curve. A stepper's curve depends on its supply and driver: get "
                "it from calc_motor_curve and set it with assembly_set_actuator."
            )
        made = motor_curve(component)
        curve = curve_points(made.points)
        notes += made.assumptions
    else:
        raise ValidationFailed(f"{label} needs a torque_speed_curve or a component_id")
    if not inertia and component:
        value = component.params.get("rotor_inertia")
        inertia = value.m_as("kg*m^2") if isinstance(value, Quantity) else 0.0
    if not linear and not inertia:
        notes.append(f"Rotor inertia of {label} is unknown and left out, so acceleration torque is too low.")
    travel = component.params.get("travel") if component else None
    return Drive(
        id=actuator.id,
        joint=joint.id,
        ratio=actuator.gear_ratio,
        efficiency=actuator.gear_efficiency * losses,
        curve=curve,
        rotor_inertia=inertia,
        travel=travel.m_as("rad") if isinstance(travel, Quantity) else None,
        warming=warming(component, curve[0][1]) if component and not linear else None,
    )


def build_model(
    assembly: Assembly, parts: Mapping[str, Part], components: Mapping[str, Component] | None = None
) -> MechModel:
    """Translate an assembly. `components` holds the library entries that the actuators name."""
    carrier: dict[str, Joint] = {}
    for joint in assembly.joints:
        if joint.kind not in COUPLINGS and joint.child:
            if joint.child in carrier:
                raise ValidationFailed(f"instance {joint.child!r} is the child of two joints")
            carrier[joint.child] = joint
    children: dict[str | None, list[str]] = {}
    for instance in assembly.instances:
        up = carrier.get(instance.id)
        children.setdefault(up.parent if up else None, []).append(instance.id)

    # MuJoCo numbers joints depth first, in the order the bodies are written.
    order: list[str] = []

    def walk(parent: str | None) -> None:
        for child in children.get(parent, []):
            order.append(child)
            walk(child)

    walk(None)
    if len(order) != len(assembly.instances):
        raise ValidationFailed("the joints form a loop")
    moving = [carrier[i] for i in order if i in carrier and carrier[i].kind != "fixed"]
    if not moving:
        raise ValidationFailed(
            "the assembly has no revolute or prismatic joint, so there is nothing to simulate"
        )
    independent, matrix, losses = _couple(assembly, moving)

    notes = ["Rigid bodies. Contacts and flexing are not simulated."]
    by_id = {j.id: j for j in moving}
    drives = []
    for actuator in assembly.actuators:
        joint = by_id.get(actuator.joint_id)
        if joint is None:
            raise ValidationFailed(f"actuator {actuator.id!r} must drive a revolute or prismatic joint")
        if joint.id not in independent:
            raise ValidationFailed(
                f"joint {joint.id!r} is driven by a coupling; put the actuator on its driver"
            )
        if joint.id in {d.joint for d in drives}:
            raise ValidationFailed(f"joint {joint.id!r} has two actuators")
        drives.append(_drive(actuator, joint, losses[joint.id], components or {}, notes))
    armature = {d.joint: d.ratio**2 * d.rotor_inertia for d in drives}
    free = [j for j in independent if j not in {d.joint for d in drives}]
    if free:
        notes.append(f"Joints without an actuator swing freely: {', '.join(free)}.")
    couplings = [j for j in assembly.joints if j.kind in COUPLINGS]
    if any(c.backlash for c in couplings):
        notes.append("Backlash is not simulated.")
    if any(c.efficiency < 1 for c in couplings):
        notes.append("Coupling losses are charged to the whole torque of the actuator that drives them.")

    payloads: dict[str, list[tuple[float, np.ndarray]]] = {}
    transforms = {i.id: i.transform for i in assembly.instances}
    for load in assembly.loads:
        if load.kind == "payload":
            point = np.array(load.point.m_as("m")) if load.point else np.zeros(3)
            at = to_assembly(transforms[load.instance_id], point)
            payloads.setdefault(load.instance_id, []).append((load.magnitude.m_as("kg"), at))
    part_of = {i.id: i.part_id for i in assembly.instances}

    def carried(name: str) -> float:
        mass = parts[part_of[name]].mass
        own = (mass.m_as("kg") if mass else 0.0) + sum(m for m, _ in payloads.get(name, []))
        return own + sum(carried(c) for c in children.get(name, []))

    # A joint whose friction nobody gave still rubs. Zero counts as given.
    down = np.array([0.0, 0.0, -GRAVITY])
    rubs = {
        j.id: rubbing(carried(j.child or ""), down, np.array(j.axis), j.kind == "revolute")
        for j in moving
        if j.damping is None and j.friction is None
    }
    if rubs:
        notes.append(
            f"Assumed friction, because none was given for: {', '.join(rubs)}. Plain joints without oil "
            f"(coefficient {DRY_FRICTION:g}), on {2000 * SHAFT_RADIUS:g} mm shafts, that carry the weight of "
            "their parts. A ball bearing rubs far less: set the friction of the joint."
        )

    lines = [
        '<mujoco model="forge">',
        '  <compiler angle="radian"/>',
        f'  <option timestep="{TIMESTEP}" gravity="0 0 -{GRAVITY}" integrator="implicitfast"/>',
        "  <worldbody>",
    ]

    def body(name: str, depth: int) -> None:
        pad = "  " * depth
        lines.append(f"{pad}<body name={quoteattr(name)}>")
        joint = carrier.get(name)
        if joint and joint.kind != "fixed":
            lines.append(f"{pad}  {_joint_xml(joint, armature.get(joint.id, 0.0), rubs.get(joint.id, 0.0))}")
        lines.append(f"{pad}  {_inertial(parts[part_of[name]], transforms[name], payloads.get(name, []))}")
        for child in children.get(name, []):
            body(child, depth + 1)
        lines.append(f"{pad}</body>")

    for root in children.get(None, []):
        body(root, 2)
    lines.append("  </worldbody>")
    if couplings:
        # For use in other MuJoCo tools. Forge's own runs apply couplings exactly; see scenario.py.
        lines.append("  <equality>")
        for c in couplings:
            ends = f"joint1={quoteattr(c.driven_joint_id or '')} joint2={quoteattr(c.driver_joint_id or '')}"
            lines.append(
                f"    <joint name={quoteattr(c.id)} {ends} "
                f'polycoef="0 {_n(_factor(c))} 0 0 0" solref="0.002 1" solimp="0.99 0.999 0.0001"/>'
            )
        lines.append("  </equality>")
    if drives:
        lines.append("  <actuator>")
        # The control signal is the torque or force at the joint, already limited by the motor's curve.
        lines += [f"    <motor name={quoteattr(d.id)} joint={quoteattr(d.joint)}/>" for d in drives]
        lines.append("  </actuator>")
    lines.append("</mujoco>")
    return MechModel("\n".join(lines) + "\n", moving, independent, matrix, drives, notes)
