"""Assembly kinematics, interference, clearance and mass."""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from math import pi

import numpy as np
from build123d.topology import Shape
from forge_core.errors import NotFound, ValidationFailed
from forge_core.schemas import Assembly, Id, Joint, Model, Part
from forge_core.units import Quantity, QuantityVec3, q

from forge_mechanical.geometry import mm_vector, placed, rotation_matrix, to_matrix

FULL_TURN_STEP = 5.0  # degrees; small enough that a thin post can't hide between two positions of a hand
COUPLINGS = ("gear", "screw", "belt")
JointPositions = dict[str, float]  # rad or mm


def moving_joints(assembly: Assembly) -> list[Joint]:
    return [j for j in assembly.joints if j.kind in ("revolute", "prismatic")]


def _tree(assembly: Assembly) -> dict[str, Joint]:
    """The joint that carries each instance. Raises if the joints don't form a tree."""
    carrier: dict[str, Joint] = {}
    for joint in assembly.joints:
        if joint.kind in COUPLINGS or joint.child is None:
            continue
        if joint.child in carrier:
            raise ValidationFailed(
                f"instance {joint.child!r} is the child of two joints; closed loops aren't supported",
                {"joints": [carrier[joint.child].id, joint.id]},
            )
        carrier[joint.child] = joint
    for start in carrier:
        seen, node = {start}, carrier[start].parent
        while node in carrier:
            if node in seen:
                raise ValidationFailed(f"the joints around instance {node!r} form a loop")
            seen.add(node)
            node = carrier[node].parent
    return carrier


def validate_joints(assembly: Assembly) -> None:
    """Checks that the schema can't express: tree structure, coupling ends and limit units."""
    _tree(assembly)
    kinds = {j.id: j.kind for j in assembly.joints}
    driven: set[str] = set()
    for j in assembly.joints:
        if j.kind in COUPLINGS:
            ends = [kinds[j.driver_joint_id or ""], kinds[j.driven_joint_id or ""]]
            wanted = ["revolute", "prismatic"] if j.kind == "screw" else ["revolute", "revolute"]
            if ends != wanted:
                raise ValidationFailed(f"{j.kind} joint {j.id!r} must connect {' to '.join(wanted)} joints")
            if j.driven_joint_id in driven:
                raise ValidationFailed(f"joint {j.driven_joint_id!r} is driven by two couplings")
            driven.add(j.driven_joint_id or "")


def resolve_positions(assembly: Assembly, given: Mapping[str, Quantity]) -> JointPositions:
    """Joint positions in rad or mm. Unlisted joints are at 0 and couplings are followed."""
    joints = {j.id: j for j in moving_joints(assembly)}
    out: JointPositions = {}
    for joint_id, value in given.items():
        if joint_id not in joints:
            raise NotFound(f"no moving joint {joint_id!r}", {"known": sorted(joints)})
        out[joint_id] = value.m_as("rad" if joints[joint_id].kind == "revolute" else "mm")
    couplings = [j for j in assembly.joints if j.kind in COUPLINGS]
    for _ in couplings:  # enough passes for the longest chain
        for c in couplings:
            driver, driven = c.driver_joint_id or "", c.driven_joint_id or ""
            if driver in out and driven not in given:
                factor = c.lead.m_as("mm") / (2 * pi) if c.kind == "screw" and c.lead else 1 / (c.ratio or 1)
                out[driven] = out[driver] * factor
    return {joint_id: out.get(joint_id, 0.0) for joint_id in joints}


def _motion(joint: Joint, position: float) -> np.ndarray:
    """Displacement caused by the joint, in assembly coordinates."""
    origin = np.array(joint.origin.m_as("mm"))
    axis = np.array(joint.axis) / np.linalg.norm(joint.axis)
    out = np.eye(4)
    if joint.kind == "prismatic":
        out[:3, 3] = axis * position
    elif joint.kind == "revolute":
        half = position / 2
        out[:3, :3] = rotation_matrix([np.cos(half), *(np.sin(half) * axis)])
        out[:3, 3] = origin - out[:3, :3] @ origin
    return out


def pose(assembly: Assembly, positions: JointPositions | None = None) -> dict[str, np.ndarray]:
    """Each instance's 4x4 matrix (mm) with the joints at these positions."""
    carrier = _tree(assembly)
    positions = positions or {}
    moved: dict[str, np.ndarray] = {}

    def displacement(instance: str) -> np.ndarray:
        if instance not in moved:
            joint = carrier.get(instance)
            if joint is None:
                moved[instance] = np.eye(4)
            else:
                base = displacement(joint.parent) if joint.parent else np.eye(4)
                moved[instance] = base @ _motion(joint, positions.get(joint.id, 0.0))
        return moved[instance]

    return {i.id: displacement(i.id) @ to_matrix(i.transform) for i in assembly.instances}


# --- Interference ---------------------------------------------------------------------------------


class Interference(Model):
    a: Id
    b: Id
    volume: Quantity
    center: QuantityVec3
    joint_positions: dict[str, Quantity]


class Clearance(Model):
    a: Id
    b: Id
    distance: Quantity
    joint_positions: dict[str, Quantity]


class InterferenceReport(Model):
    ok: bool
    interferences: list[Interference]
    close_pairs: list[Clearance]
    ignored_pairs: list[list[Id]]
    poses_checked: int
    pairs_checked: int


def sweep_positions(assembly: Assembly, steps: int) -> list[dict[str, Quantity]]:
    """The home pose, then each undriven joint through its range with the others at home. A turning joint
    without limits makes a full turn; a sliding one stays at home, as its range isn't known."""
    driven = {j.driven_joint_id for j in assembly.joints if j.kind in COUPLINGS}
    out: list[dict[str, Quantity]] = [{}]
    for joint in moving_joints(assembly):
        if joint.id in driven or steps < 2:
            continue
        if joint.limits is None:
            if joint.kind == "revolute":
                turn = np.arange(FULL_TURN_STEP, 360, FULL_TURN_STEP)
                out += [{joint.id: q(float(v), "deg")} for v in turn]
            continue
        unit = "deg" if joint.kind == "revolute" else "mm"
        lower, upper = joint.limits.lower.m_as(unit), joint.limits.upper.m_as(unit)
        out += [{joint.id: q(float(v), unit)} for v in np.linspace(lower, upper, steps) if v]
    return out


@dataclass
class _Box:
    low: np.ndarray
    high: np.ndarray

    @classmethod
    def of(cls, shape: Shape) -> "_Box":
        box = shape.bounding_box()
        return cls(np.array(tuple(box.min)), np.array(tuple(box.max)))

    def gap(self, other: "_Box") -> float:
        d = np.maximum(np.maximum(self.low - other.high, other.low - self.high), 0)
        return float(np.linalg.norm(d))


def check_interference(
    assembly: Assembly,
    shapes: Mapping[str, Shape],
    poses: list[dict[str, Quantity]] | None = None,
    ignore: list[tuple[str, str]] | None = None,
    min_volume: Quantity | None = None,
    min_clearance: Quantity | None = None,
    on_pose: Callable[[int, int], None] = lambda done, total: None,
) -> InterferenceReport:
    """Boolean intersection of every pair of instances, in every pose.

    Overlaps up to `min_volume` (default 0.01 mm^3) are treated as contact. Pairs closer than
    `min_clearance` are listed too, but don't fail the check.
    """
    poses = poses or [{}]
    threshold = min_volume.m_as("mm^3") if min_volume else 0.01
    clearance = min_clearance.m_as("mm") if min_clearance else 0.0
    ids = [i.id for i in assembly.instances]
    part_of = {i.id: i.part_id for i in assembly.instances}
    ignored = {frozenset(pair) for pair in ignore or []}
    for pair in ignored:
        if unknown := pair - set(ids):
            raise NotFound(f"no instance {sorted(unknown)}")

    worst: dict[tuple[str, str], Interference] = {}
    closest: dict[tuple[str, str], Clearance] = {}
    seen: set[tuple[str, str, bytes]] = set()
    checked = 0
    for index, positions in enumerate(poses):
        on_pose(index, len(poses))
        resolved = resolve_positions(assembly, positions)
        matrices = pose(assembly, resolved)
        solids = {i: placed(shapes[part_of[i]], matrices[i]) for i in ids}
        boxes = {i: _Box.of(s) for i, s in solids.items()}
        for n, a in enumerate(ids):
            for b in ids[n + 1 :]:
                if frozenset((a, b)) in ignored or boxes[a].gap(boxes[b]) > clearance:
                    continue
                # Two instances that didn't move relative to each other give the same answer again.
                relative = np.round(np.linalg.inv(matrices[a]) @ matrices[b], 6) + 0.0
                key = (a, b, relative.tobytes())
                if key in seen:
                    continue
                seen.add(key)
                checked += 1
                common = solids[a] & solids[b]
                pieces = list(common.solids()) if common else []
                volume = sum(s.volume for s in pieces)
                if volume > threshold:
                    if (a, b) not in worst or volume > worst[a, b].volume.value:
                        c = (
                            sum((np.array(tuple(s.center())) * s.volume for s in pieces), np.zeros(3))
                            / volume
                        )
                        worst[a, b] = Interference(
                            a=a,
                            b=b,
                            volume=q(volume, "mm^3"),
                            center=mm_vector(c),
                            joint_positions=positions,
                        )
                elif clearance > 0:
                    distance = float(solids[a].distance_to(solids[b]))
                    if distance < clearance and (
                        (a, b) not in closest or distance < closest[a, b].distance.value
                    ):
                        closest[a, b] = Clearance(
                            a=a, b=b, distance=q(distance, "mm"), joint_positions=positions
                        )
    on_pose(len(poses), len(poses))
    return InterferenceReport(
        ok=not worst,
        interferences=sorted(worst.values(), key=lambda i: -i.volume.value),
        close_pairs=sorted(
            (c for pair, c in closest.items() if pair not in worst), key=lambda c: c.distance.value
        ),
        ignored_pairs=[sorted(p) for p in sorted(ignored, key=sorted)],
        poses_checked=len(poses),
        pairs_checked=checked,
    )


# --- Mass -----------------------------------------------------------------------------------------


class AssemblyMass(Model):
    mass: Quantity
    center_of_mass: QuantityVec3
    payload_mass: Quantity
    mass_with_payload: Quantity
    center_of_mass_with_payload: QuantityVec3


def assembly_mass(
    assembly: Assembly, parts: Mapping[str, Part], positions: JointPositions | None = None
) -> AssemblyMass:
    """Total mass and centre of mass in assembly coordinates, without and with payload loads."""
    matrices = pose(assembly, positions)
    if not assembly.instances:
        raise ValidationFailed("the assembly is empty")
    masses, points = [], []
    for i in assembly.instances:
        part = parts[i.part_id]
        if part.mass is None or part.center_of_mass is None:
            raise ValidationFailed(f"part {part.id!r} has no mass properties")
        masses.append(part.mass.m_as("g"))
        points.append((matrices[i.id] @ [*part.center_of_mass.m_as("mm"), 1])[:3])
    payloads, payload_points = [], []
    for load in assembly.loads:
        if load.kind == "payload":
            point = load.point.m_as("mm") if load.point else [0.0, 0.0, 0.0]
            payloads.append(load.magnitude.m_as("g"))
            payload_points.append((matrices[load.instance_id] @ [*point, 1])[:3])

    def centre(m: list[float], p: list[np.ndarray]) -> QuantityVec3:
        c = np.average(np.array(p), axis=0, weights=m)
        return mm_vector(c)

    total = sum(masses)
    return AssemblyMass(
        mass=q(total, "g"),
        center_of_mass=centre(masses, points),
        payload_mass=q(sum(payloads), "g"),
        mass_with_payload=q(total + sum(payloads), "g"),
        center_of_mass_with_payload=centre(masses + payloads, points + payload_points),
    )
