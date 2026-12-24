"""Joining parts with screws, inserts, nuts or rivets: the holes to cut, and whether it works. Snap-fits are
in `snaps.py`.

Everything is judged in the frame of one fastener: it enters at z = 0 and points to -Z. The checks look only
at the solids, so they also hold after a part was changed.
"""

from collections.abc import Mapping, Sequence
from typing import Annotated, Literal, Self

import numpy as np
from build123d import Align, Cylinder, Location
from build123d.topology import Shape
from forge_core.errors import ValidationFailed
from forge_core.schemas import Id, Model, PartHole, SimCheck, Vec3
from forge_core.units import Length, LengthVec3, Quantity
from pydantic import Field, model_validator

from forge_mechanical.geometry import mm_vector, placed, rotation_matrix
from forge_mechanical.stdlib.fasteners import CAP_SCREW, CLEARANCE, NUT

TOUCH = 0.1  # mm between parts that are pressed together
TIP_ROOM = 0.5  # mm of hole and of material beyond the tip of a screw
DRIVER_REACH = 40.0  # mm that a screwdriver or rivet tool needs in front of the head
_DEEP = 400.0
# Suppliers of screws for plastic (EJOT, TR Fastenings) give a hole of 0.7 to 0.88 times the thread, about
# twice the thread as depth, and a boss of twice the thread across. Printed parts still need a test piece.
PLASTIC_HOLE, PLASTIC_GRIP, PLASTIC_LOOSEST, BOSS = 0.8, 2.0, 0.88, 2.0

Method = Literal["screw_in_plastic", "screw_and_insert", "screw_and_nut", "rivet", "glue", "snap_fit"]
Size = Literal["M2", "M2.5", "M3", "M4", "M5", "M6", "M8"]


class Insert(Model):
    """A heat-set insert. Makers differ, so these come from the package or the maker's page."""

    hole_diameter: Length
    length: Length
    boss_diameter: Length | None = Field(default=None, description="Smallest outside of the post, if given")
    source: Annotated[str, Field(min_length=3)] = Field(description="Where these numbers come from")


class Rivet(Model):
    """A blind rivet, with the numbers from its package."""

    diameter: Length
    hole_diameter: Length
    head_diameter: Length
    grip_min: Length
    grip_max: Length
    source: Annotated[str, Field(min_length=3)] = Field(description="Where these numbers come from")


class Snap(Model):
    """A springy arm with a nose at its end, on the first part, and a slot in the wall of the second."""

    toward: Annotated[list[Vec3], Field(min_length=1, max_length=16)] = Field(
        description="The way each nose points, to the wall that it snaps into, in the assembly. One for all "
        "points, or one per point"
    )
    arm_length: Length = Field(description="From the first part to the flat side of the nose")
    arm_thickness: Length
    width: Length = Field(default=Quantity(value=8, unit="mm"), description="Of the arm, along the wall")
    catch: Length = Field(
        default=Quantity(value=0.8, unit="mm"),
        description="How far the nose reaches into the wall. The arm bends this far when it snaps in",
    )
    clearance: Length = Field(
        default=Quantity(value=0.5, unit="mm"),
        description="Gap between arm and wall, and around the nose. print_list_profiles has one per material",
    )
    opened_often: bool = Field(
        default=True, description="False if it's closed once or a few times: the arm may then bend further"
    )

    @model_validator(mode="after")
    def _sizes(self) -> Self:
        for name in ("arm_length", "arm_thickness", "width", "catch", "clearance"):
            if getattr(self, name).m_as("mm") < 0.1:
                raise ValueError(f"{name} must be at least 0.1 mm")
        if any(not np.isclose(np.linalg.norm(v), 1, atol=1e-3) for v in self.toward):
            raise ValueError("toward: every direction must have length 1")
        return self


class Fastening(Model):
    """One way of joining parts, at one or more places."""

    id: Id
    method: Method
    instances: Annotated[list[Id], Field(min_length=2, max_length=6)] = Field(
        description="From the head to the tip. A screw in plastic or in an insert is held by the last one. "
        "For a snap-fit two: the one that gets the hooks, then the one that gets the slots"
    )
    points: list[LengthVec3] = Field(
        default_factory=list,
        max_length=16,
        description="Where each fastener enters the first part, or, for a snap-fit, where a hook grows from "
        "the first part: a point on that face, near the wall that it snaps into",
    )
    direction: Vec3 = Field(
        default=[0, 0, -1],
        description="From the head to the tip, or from the root of a hook to its nose, in the assembly",
    )
    size: Size | None = Field(default=None, description="Of the screw")
    length: Length | None = Field(default=None, description="Of the screw, without its head")
    insert: Insert | None = None
    rivet: Rivet | None = None
    snap: Snap | None = None

    @model_validator(mode="after")
    def _complete(self) -> Self:
        if len(set(self.instances)) < len(self.instances):
            raise ValueError("every part can be named only once")
        if self.method == "glue":
            return self
        if not self.points:
            raise ValueError("points: say where the fasteners go")
        if not np.isclose(np.linalg.norm(self.direction), 1, atol=1e-3):
            raise ValueError("direction must have length 1")
        if self.method == "snap_fit":
            if self.snap is None:
                raise ValueError("snap: give the size of the hooks")
            if len(self.instances) != 2:
                raise ValueError(
                    "a snap-fit joins two parts: the one with the hooks, then the one with the slots"
                )
            if len(self.snap.toward) not in (1, len(self.points)):
                raise ValueError("snap.toward: give one direction, or one for every point")
            if any(abs(np.dot(v, self.direction)) > 1e-3 for v in self.snap.toward):
                raise ValueError("snap.toward must be at a right angle to direction")
        elif self.method == "rivet":
            if self.rivet is None:
                raise ValueError("rivet: give the numbers from the package")
        elif self.size is None or self.length is None:
            raise ValueError("a screw needs a size and a length")
        if self.method == "screw_and_insert" and self.insert is None:
            raise ValueError("insert: give the numbers from the package")
        return self


def turn_to(direction: Sequence[float]) -> list[float]:
    """Quaternion that turns -Z to this direction."""
    x, y, z = np.array(direction, float) / np.linalg.norm(direction)
    if z > 1 - 1e-9:
        return [0.0, 1.0, 0.0, 0.0]
    turn = np.array([1 - z, y, -x, 0.0])  # 1 + dot and cross product of (0, 0, -1) with the direction
    return [float(v) + 0.0 for v in turn / np.linalg.norm(turn)]


def frame(point: LengthVec3, direction: Sequence[float]) -> np.ndarray:
    out = np.eye(4)
    out[:3, :3] = rotation_matrix(turn_to(direction))
    out[:3, 3] = point.m_as("mm")
    return out


def _rod(d: float, top: float, bottom: float, x: float = 0, y: float = 0) -> Shape:
    rod = Cylinder(d / 2, top - bottom, align=(Align.CENTER, Align.CENTER, Align.MIN))
    return rod.moved(Location((x, y, bottom)))


def _shared(a: Shape, b: Shape) -> float:
    common = a & b
    return float(sum(s.volume for s in common.solids())) if common else 0.0


def _ring(shape: Shape, radius: float) -> list[list[tuple[float, float]]]:
    """Material along eight lines around the axis, as (top, bottom) from the head to the tip."""
    out = []
    for angle in np.arange(0, 2 * np.pi, np.pi / 4) + 0.1:
        line = _rod(0.05, 5, -_DEEP, radius * float(np.cos(angle)), radius * float(np.sin(angle)))
        common = line & shape
        boxes = [s.bounding_box() for s in common.solids()] if common else []
        out.append(sorted(((b.max.Z, b.min.Z) for b in boxes), reverse=True))
    return out


def _span(shape: Shape, radius: float, start: float) -> tuple[float, float, float] | None:
    """(top, uneven, bottom) of the material that begins nearest to `start`. None if a line misses it."""
    tops, bottoms = [], []
    for line in _ring(shape, radius):
        if not line:
            return None
        top, bottom = min(line, key=lambda piece: abs(piece[0] - start))
        tops.append(top)
        bottoms.append(bottom)
    return max(tops), max(tops) - min(tops), max(bottoms)


class _Sizes:
    """Radii (mm) that follow from the method."""

    def __init__(self, f: Fastening) -> None:
        if f.rivet:
            self.d = f.rivet.diameter.m_as("mm")
            self.through, self.head = f.rivet.hole_diameter.m_as("mm"), f.rivet.head_diameter.m_as("mm")
        else:
            size = f.size or ""
            self.d, self.head = CAP_SCREW[size][0], CAP_SCREW[size][1]
            self.through = CLEARANCE[size]
        self.held = {
            "screw_in_plastic": PLASTIC_HOLE * self.d,
            "screw_and_insert": f.insert.hole_diameter.m_as("mm") if f.insert else 0,
        }.get(f.method, 0.0)
        self.seat = (self.through + self.head) / 4  # halfway between the hole and the edge of the head


def _stack(f: Fastening, shapes: Mapping[str, Shape], sizes: _Sizes) -> dict[str, tuple[float, float]]:
    """Top and bottom of every part along the fastener. Raises if they don't lie on each other."""
    spans: dict[str, tuple[float, float]] = {}
    end = 0.0
    for n, name in enumerate(f.instances):
        holds = bool(sizes.held) and n == len(f.instances) - 1
        # The part that holds the screw may be a post that is narrower than the head.
        found = _span(shapes[name], sizes.held / 2 + 0.4 if holds else sizes.seat, end)
        if found is None:
            raise ValidationFailed(f"{f.id}: {name} has no material all around the hole there")
        top, uneven, bottom = found
        if n == 0 and abs(top) > 1:
            raise ValidationFailed(
                f"{f.id}: {name} begins {-top:.2f} mm behind the point; give a point on it"
            )
        if uneven > TOUCH:
            raise ValidationFailed(
                f"{f.id}: {name} isn't flat around the hole, or is slanted ({uneven:.2f} mm)"
            )
        if n and abs(top - end) > TOUCH:
            raise ValidationFailed(
                f"{f.id}: {f.instances[n - 1]} and {name} don't touch there ({abs(top - end):.2f} mm)"
            )
        spans[name] = (top, bottom)
        end = bottom
    return spans


def _cuts(
    f: Fastening, spans: dict[str, tuple[float, float]], sizes: _Sizes
) -> dict[str, list[tuple[float, float, float]]]:
    """(diameter, top, bottom) of the holes per part."""
    out: dict[str, list[tuple[float, float, float]]] = {}
    seat = spans[f.instances[0]][0]
    for n, name in enumerate(f.instances):
        top, bottom = spans[name]
        if not (sizes.held and n == len(f.instances) - 1):
            out[name] = [(sizes.through, top + 0.01, bottom - 0.01)]
            continue
        tip = seat - (f.length.m_as("mm") if f.length else 0) - TIP_ROOM
        if f.insert:
            depth = f.insert.length.m_as("mm")
            out[name] = [(sizes.held, top + 0.01, top - depth - TIP_ROOM), (sizes.through, top + 0.01, tip)]
        else:
            out[name] = [(sizes.held, top + 0.01, tip)]
        out[name] = [c for c in out[name] if c[1] > c[2]]
    return out


def holes_for(
    f: Fastening, shapes: Mapping[str, Shape], poses: Mapping[str, np.ndarray]
) -> dict[str, list[PartHole]]:
    """The holes that each instance's part needs, in the coordinates of the part."""
    out: dict[str, list[PartHole]] = {name: [] for name in f.instances}
    if f.method in ("glue", "snap_fit"):
        return out
    sizes = _Sizes(f)
    for point in f.points:
        at = frame(point, f.direction)
        local = {i: placed(shapes[i], np.linalg.inv(at) @ poses[i]) for i in f.instances}
        for name, cuts in _cuts(f, _stack(f, local, sizes), sizes).items():
            to_part = np.linalg.inv(poses[name]) @ at
            for diameter, top, bottom in cuts:
                start, end = ((to_part @ [0, 0, z, 1])[:3] for z in (top, bottom))
                out[name].append(
                    PartHole(fastening=f.id, diameter=Quantity(value=round(diameter, 4), unit="mm"),
                             start=mm_vector(np.round(start, 5)), end=mm_vector(np.round(end, 5)))
                )  # fmt: skip
    return out


def cut_holes(shape: Shape, holes: Sequence[PartHole]) -> Shape:
    """The part with its holes. Holes that fall outside do nothing."""
    for hole in holes:
        a, b = np.array(hole.start.m_as("mm")), np.array(hole.end.m_as("mm"))
        depth = float(np.linalg.norm(b - a))
        if depth < 1e-6:
            continue
        rod = placed(_rod(hole.diameter.m_as("mm"), 0, -depth), frame(hole.start, ((b - a) / depth).tolist()))
        shape = shape - rod  # pyright: ignore[reportOperatorIssue]
    if len(shape.solids()) == 0:
        raise ValidationFailed("the holes remove the whole part")
    return shape


class Hardware(Model):
    """A bought part to place, by its generator."""

    kind: Literal["screw", "insert", "nut", "rivet"]
    generator: str
    parameters: dict[str, float | str]
    at: float = Field(description="Where its origin goes along the fastener, in mm")


def hardware_for(
    f: Fastening, shapes: Mapping[str, Shape], poses: Mapping[str, np.ndarray]
) -> list[Hardware]:
    """What one fastener consists of, placed by the first point."""
    if f.method in ("glue", "snap_fit"):
        return []
    sizes, at = _Sizes(f), frame(f.points[0], f.direction)
    local = {i: placed(shapes[i], np.linalg.inv(at) @ poses[i]) for i in f.instances}
    spans = _stack(f, local, sizes)
    seat, end = spans[f.instances[0]][0], spans[f.instances[-1]]
    if f.rivet:
        dims = {"diameter": sizes.d, "head_diameter": sizes.head, "grip": seat - end[1]}
        return [Hardware(kind="rivet", generator="blind_rivet", parameters=dims, at=seat)]
    length = f.length.m_as("mm") if f.length else 0.0
    screw: dict[str, float | str] = {"size": f.size or "", "length": length}
    if f.method == "screw_in_plastic":
        screw |= {"core_diameter": sizes.held, "core_length": max(0.0, length - (seat - end[0]))}
    out = [Hardware(kind="screw", generator="cap_screw", parameters=screw, at=seat)]
    if f.insert:
        deep = f.insert.length.m_as("mm")
        dims = {"thread_diameter": sizes.d, "outer_diameter": sizes.held, "length": deep}
        out.append(Hardware(kind="insert", generator="heat_set_insert", parameters=dims, at=end[0] - deep))
    if f.method == "screw_and_nut":
        nut = NUT[f.size or ""][2]
        out.append(
            Hardware(kind="nut", generator="hex_nut", parameters={"size": f.size or ""}, at=end[1] - nut)
        )
    return out


def check_fastening(
    f: Fastening, shapes: Mapping[str, Shape], poses: Mapping[str, np.ndarray], others: Mapping[str, Shape]
) -> list[SimCheck]:
    """Checks of parts that already have their holes. `others` are the solids, placed in the assembly, that
    could be in the way, without the hardware of this fastening."""
    checks: list[SimCheck] = []

    def add(name: str, passed: bool, message: str) -> None:
        checks.append(
            SimCheck(name=f"{f.id}: {name}", expected=True, actual=passed, passed=passed, message=message,
                     refs=list(f.instances))
        )  # fmt: skip

    if f.method == "glue":
        for a, b in zip(f.instances, f.instances[1:], strict=False):
            gap = float(placed(shapes[a], poses[a]).distance_to(placed(shapes[b], poses[b])))
            add(f"{a} and {b} touch", gap <= TOUCH, f"They are {gap:.2f} mm apart.")
        return checks

    sizes = _Sizes(f)
    for n, point in enumerate(f.points, 1):
        where = f" ({n} of {len(f.points)})" if len(f.points) > 1 else ""
        at = np.linalg.inv(frame(point, f.direction))
        local = {i: placed(shapes[i], at @ poses[i]) for i in f.instances}
        try:
            spans = _stack(f, local, sizes)
        except ValidationFailed as exc:
            add(f"the parts lie on each other{where}", False, exc.message.split(": ", 1)[-1] + ".")
            continue
        seat = spans[f.instances[0]][0]
        last, (top, bottom) = f.instances[-1], spans[f.instances[-1]]
        clamp = seat - (top if sizes.held else bottom)
        if f.rivet:
            low, high = f.rivet.grip_min.m_as("mm"), f.rivet.grip_max.m_as("mm")
            text = f"The parts are {clamp:.1f} mm thick together; this rivet holds {low:g} to {high:g} mm."
            add(f"the rivet has the right length{where}", low - 1e-6 <= clamp <= high + 1e-6, text)
            tip = bottom
        else:
            length = f.length.m_as("mm") if f.length else 0.0
            tip = seat - length
            if f.method == "screw_and_nut":
                need = clamp + NUT[f.size or ""][2]
                text = f"The parts and the nut need {need:.1f} mm; the screw has {length:g} mm."
                add(f"the screw goes through the nut{where}", length >= need - 1e-6, text)
            else:
                grip, deep = length - clamp, top - bottom
                if f.insert:
                    need, held = min(sizes.d, f.insert.length.m_as("mm")), "the insert"
                    fits = deep >= f.insert.length.m_as("mm") + TIP_ROOM
                    add(
                        f"{last} is thick enough for the insert{where}",
                        fits,
                        f"It is {deep:.1f} mm thick there.",
                    )
                else:
                    need, held = PLASTIC_GRIP * sizes.d, last
                text = f"It reaches {max(grip, 0):.1f} mm into {held}, and needs {need:.1f} mm. "
                text += (
                    f"A length of {clamp + need:.1f} to {max(clamp + deep - TIP_ROOM, 0):.1f} mm fits here."
                )
                add(f"the screw is long enough{where}", grip >= need - 1e-6, text)
                stays = tip >= bottom + TIP_ROOM - 1e-6
                add(f"the screw doesn't come out{where}", stays, f"{last} is {deep:.1f} mm thick there.")
            path = _rod(0.98 * (sizes.held if f.method == "screw_in_plastic" else sizes.d), seat, tip)
            free = sum(_shared(path, s) for s in local.values()) < 0.01
            add(f"the hole is wide and deep enough{where}", free, f"For {length:g} mm of screw.")
        if f.method == "screw_in_plastic":
            wall = _rod(BOSS * sizes.d, top - 0.05, max(tip, bottom)) - _rod(
                PLASTIC_LOOSEST * sizes.d, top, tip - 1
            )
            thin, about = missing(wall, local[last]), f"{BOSS * sizes.d:g} mm across"
        elif f.insert and f.insert.boss_diameter:
            boss, deep = f.insert.boss_diameter.m_as("mm"), f.insert.length.m_as("mm")
            wall = _rod(boss, top - 0.05, top - deep) - _rod(sizes.held + 0.1, top, top - deep - 1)
            thin, about = missing(wall, local[last]), f"{boss:g} mm across"
        else:
            thin, about = 0.0, ""
        if about:
            text = f"The post has to be solid, {about}." if thin > 0.01 else f"Solid, {about}."
            add(f"enough material around the thread{where}", thin <= 0.01, text)
        # The flat ring under the head is what presses the parts together.
        ring = _rod(sizes.head, seat - 0.05, seat - 0.25) - _rod(sizes.through + 0.02, seat, seat - 1)
        bare = missing(ring, local[f.instances[0]])
        add(f"the head is fully supported{where}", bare <= 0.02, f"The head is {sizes.head:g} mm wide.")
        tool = _rod(sizes.head + 0.5, seat + DRIVER_REACH, seat + 0.02)
        blocked = [name for name, s in others.items() if _shared(tool, placed(s, at)) > 0.01]
        text = (
            f"In the way: {', '.join(blocked)}."
            if blocked
            else f"{DRIVER_REACH:g} mm are free above the head."
        )
        add(f"room for the tool{where}", not blocked, text)
    return checks


def rod_between(start: np.ndarray, end: np.ndarray, diameter: float) -> Shape:
    length = float(np.linalg.norm(end - start))
    return placed(_rod(diameter, 0, -length), frame(mm_vector(start), ((end - start) / length).tolist()))


def missing(wanted: Shape, shape: Shape) -> float:
    """The part of `wanted` that isn't filled, 0 to 1."""
    whole = float(sum(s.volume for s in wanted.solids()))
    return 1 - _shared(wanted, shape) / whole if whole else 0.0
