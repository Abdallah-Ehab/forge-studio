"""Snap-fits: a springy arm with a nose on one part, and a slot in the wall of the other.

Each hook is judged in a frame of its own: +X is the way to the wall, -Z the way from the root of the arm to
its nose. Where the wall and the root are is measured on the solids beside the hook, not on it, so the same
measurement works before and after the hook is made, and a hook can be fitted again when a part has changed.
"""

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

import numpy as np
from build123d import Align, Box, Face, Location, Solid, Vector, Wire
from build123d.topology import Shape
from forge_core.errors import ValidationFailed
from forge_core.schemas import PartSnap, SimCheck
from forge_core.units import LengthVec3, Quantity

from forge_mechanical.fastening import TOUCH, Fastening, missing
from forge_mechanical.geometry import mm_vector, placed

FORMULA_SOURCE = "https://fab.cba.mit.edu/classes/S62.12/people/vernelle.noel/Plastic_Snap_fit_design.pdf"
"""Bayer, "Snap-Fit Joints for Plastics - A Design Guide": strain of the arm (table 1, design 1), how much of
the strain at yield is allowed (page 11), and 60 % of that if the joint is opened often (table 2)."""
STANDING_SOURCE = "https://www.fictiv.com/articles/how-to-design-snap-fit-components"
"""Half the strain for an arm that is printed standing up."""
YIELD_SHARE, OFTEN_SHARE, STANDING_SHARE = 0.7, 0.6, 0.5

LAND = 0.4  # mm that the nose is straight before its slope, so that it isn't a knife edge
SLOPE = math.tan(math.radians(30))  # of the nose, against the way in
PLAY = 0.2  # mm between the flat side of the nose and the edge of the slot
RIM = 2.0  # mm of wall around the slot
_ROOT_REACH, _WALL_REACH = 10.0, 30.0  # mm from the point given to the face that is looked for
_EMBED = 0.3  # mm that the arm overlaps the part it grows from


@dataclass(frozen=True)
class SnapMaterial:
    """What the hooks are printed in. None for what isn't known."""

    name: str
    min_wall: float | None = None  # mm
    yield_strain: float | None = None  # %
    source: str = ""


def snap_strain(length: float, thickness: float, deflection: float) -> float:
    """Strain in % at the root of an arm of constant thickness: 1.5 t y / l^2."""
    return 150 * thickness * deflection / length**2


def allowed_strain(material: SnapMaterial | None, opened_often: bool, standing: bool = False) -> float | None:
    """In %, or None if nobody knows it for this material."""
    if material is None or material.yield_strain is None:
        return None
    share = YIELD_SHARE * (OFTEN_SHARE if opened_often else 1) * (STANDING_SHARE if standing else 1)
    return share * material.yield_strain


def shortest_arm(thickness: float, deflection: float, allowed: float) -> float:
    return math.sqrt(150 * thickness * deflection / allowed)


def nose_length(catch: float, clearance: float) -> float:
    """From the flat side of the nose to its tip."""
    return LAND + (catch + clearance) / SLOPE


class _Hook:
    """The sizes in mm, and the outlines as (x, z) from the wall and the root."""

    def __init__(self, f: Fastening) -> None:
        assert f.snap is not None
        s = f.snap
        self.length, self.t, self.w = (v.m_as("mm") for v in (s.arm_length, s.arm_thickness, s.width))
        self.catch, self.gap = s.catch.m_as("mm"), s.clearance.m_as("mm")
        self.tip = self.length + nose_length(self.catch, self.gap)
        self.outer, self.inner = -self.gap, -self.gap - self.t
        # Rounded corners at the root. The one on the side of the wall has to stay clear of it.
        self.round_in, self.round_out = 0.5 * self.t, max(0.01, min(0.5 * self.t, self.gap - 0.05))
        self.slot = (-self.length + PLAY, -self.length - LAND - self.catch / SLOPE - self.gap)

    def outline(self) -> list[tuple[float, float]]:
        quarter = np.linspace(0, np.pi / 2, 5)
        a, b = self.round_in, self.round_out
        inside = [(self.inner - a + a * math.sin(v), -a + a * math.cos(v)) for v in quarter]
        outside = [(self.outer + b - b * math.cos(v), -b + b * math.sin(v)) for v in quarter]
        end = -self.length
        return [
            (self.inner - a, _EMBED), *inside, (self.inner, -self.tip), (self.outer, -self.tip),
            (self.catch, end - LAND), (self.catch, end), (self.outer, end), *outside,
            (self.outer + b, _EMBED),
        ]  # fmt: skip


@dataclass(frozen=True)
class _Seat:
    wall: float  # where the wall begins, along +X
    thickness: float  # of the wall
    root: float  # where the hook begins, along Z


def frames(f: Fastening) -> list[np.ndarray]:
    """The frame of each hook in the assembly."""
    assert f.snap is not None
    out = []
    ways = f.snap.toward * (len(f.points) if len(f.snap.toward) == 1 else 1)
    for point, way in zip(f.points, ways, strict=True):
        up = -np.array(f.direction, float) / np.linalg.norm(f.direction)
        x = np.array(way, float) - up * (up @ np.array(way, float))
        x /= np.linalg.norm(x)
        at = np.eye(4)
        at[:3, :3] = np.stack([x, np.cross(up, x), up], axis=1)
        at[:3, 3] = point.m_as("mm")
        out.append(at)
    return out


def _box(x: tuple[float, float], y: tuple[float, float], z: tuple[float, float]) -> Shape:
    (x0, x1), (y0, y1), (z0, z1) = sorted(x), sorted(y), sorted(z)
    return Box(x1 - x0, y1 - y0, z1 - z0, align=(Align.MIN,) * 3).moved(Location((x0, y0, z0)))  # pyright: ignore[reportArgumentType]


def _shared(a: Shape, b: Shape) -> float:
    common = a & b
    return float(sum(s.volume for s in common.solids())) if common else 0.0


def _along(shape: Shape, axis: int, at: tuple[float, float, float]) -> list[tuple[float, float]]:
    """The material on a line through `at`, as (low, high) along the axis."""
    low, high = [v - 0.02 for v in at], [v + 0.02 for v in at]
    low[axis], high[axis] = at[axis] - 60, at[axis] + 60
    common = _box(*((a, b) for a, b in zip(low, high, strict=True))) & shape
    boxes = [s.bounding_box() for s in common.solids()] if common else []
    return [(tuple(b.min)[axis], tuple(b.max)[axis]) for b in boxes]


def _seat(f: Fastening, local: Mapping[str, Shape], h: _Hook) -> _Seat:
    """Find the wall and the root. Raises if they aren't there or aren't flat."""
    first, second = f.instances
    sides = (-1.0, 1.0)

    def wall(root: float) -> tuple[float, float]:
        starts, ends = [], []
        for side in sides:
            for down in (0.5, h.length / 2, h.tip):
                pieces = _along(local[second], 0, (0, side * (h.w / 2 + h.gap + 1), root - down))
                if not pieces or min(abs(p[0]) for p in pieces) > _WALL_REACH:
                    raise ValidationFailed(
                        f"{f.id}: {second} has no flat wall there that is "
                        f"{h.w + 2 * (h.gap + 1):.1f} mm wide and {h.tip:.1f} mm high. "
                        "Keep away from corners, or make the hook smaller"
                    )
                start, end = min(pieces, key=lambda p: abs(p[0]))
                starts.append(start)
                ends.append(end)
        if max(starts) - min(starts) > TOUCH:
            raise ValidationFailed(
                f"{f.id}: the wall of {second} isn't flat there, or is slanted "
                f"({max(starts) - min(starts):.2f} mm)"
            )
        return float(np.mean(starts)), min(ends) - max(starts)

    def root(places: tuple[float, ...]) -> float:
        bottoms = []
        for side in sides:
            for across in places:
                pieces = _along(local[first], 2, (across, side * (h.w / 2 + 0.5), 0))
                if not pieces or min(abs(p[0]) for p in pieces) > _ROOT_REACH:
                    raise ValidationFailed(
                        f"{f.id}: {first} has no face there for the hook to grow from; give a point on it"
                    )
                bottoms.append(min((p[0] for p in pieces), key=abs))
        if max(bottoms) - min(bottoms) > TOUCH:
            raise ValidationFailed(f"{f.id}: {first} isn't flat where the hook grows from it, or is slanted")
        return float(np.mean(bottoms))

    near = wall(root((0,)))[0]
    down = root((near + h.inner, near + h.outer))
    return _Seat(*wall(down), down)


def _local(
    f: Fastening, shapes: Mapping[str, Shape], poses: Mapping[str, np.ndarray], at: np.ndarray
) -> dict[str, Shape]:
    return {i: placed(shapes[i], np.linalg.inv(at) @ poses[i]) for i in f.instances}


def snaps_for(
    f: Fastening, shapes: Mapping[str, Shape], poses: Mapping[str, np.ndarray]
) -> dict[str, list[PartSnap]]:
    """The hooks and slots that each instance's part needs, in the coordinates of the part. The shapes may
    already have them."""
    out: dict[str, list[PartSnap]] = {name: [] for name in f.instances}
    if f.method != "snap_fit":
        return out
    h = _Hook(f)
    for at in frames(f):
        seat = _seat(f, _local(f, shapes, poses, at), h)
        top, bottom = h.slot
        through = (-0.01, seat.thickness + 0.01)
        slot = [(through[0], top), (through[1], top), (through[1], bottom), (through[0], bottom)]
        for name, add, outline, width in (
            (f.instances[0], True, h.outline(), h.w),
            (f.instances[1], False, slot, h.w + 2 * h.gap),
        ):
            to_part = np.linalg.inv(poses[name]) @ at

            def spot(x: float, y: float, z: float, seat: _Seat = seat, m: np.ndarray = to_part) -> np.ndarray:
                return (m @ [seat.wall + x, y, seat.root + z, 1])[:3]

            sweep = to_part[:3, :3] @ [0, width, 0]
            out[name].append(
                PartSnap(fastening=f.id, add=add, sweep=_vector(sweep),
                         outline=[_vector(spot(x, -width / 2, z)) for x, z in outline])
            )  # fmt: skip
    return out


def _vector(v: np.ndarray) -> LengthVec3:
    return mm_vector(np.round(v, 4) + 0.0)


def snap_solid(snap: PartSnap) -> Shape:
    points = [Vector(*p.m_as("mm")) for p in snap.outline]
    return Solid.extrude(Face(Wire.make_polygon(points, close=True)), Vector(*snap.sweep.m_as("mm")))


def shape_snaps(shape: Shape, snaps: Sequence[PartSnap]) -> Shape:
    """The part with its hooks and slots."""
    for snap in snaps:
        solid = snap_solid(snap)
        shape = shape + solid if snap.add else shape - solid  # pyright: ignore[reportOperatorIssue]
    if len(shape.solids()) == 0:
        raise ValidationFailed("the slots remove the whole part")
    return shape


def check_snaps(
    f: Fastening,
    shapes: Mapping[str, Shape],
    poses: Mapping[str, np.ndarray],
    others: Mapping[str, Shape],
    material: SnapMaterial | None,
) -> list[SimCheck]:
    """Checks of parts that already have their hooks and slots. `others` are the solids, placed in the
    assembly, that could be in the way. What isn't known of the material is left out: see `not_checked`."""
    checks: list[SimCheck] = []
    h = _Hook(f)
    assert f.snap is not None
    first, second = f.instances

    def add(name: str, passed: bool, message: str) -> None:
        checks.append(
            SimCheck(name=f"{f.id}: {name}", expected=True, actual=passed, passed=passed, message=message,
                     refs=list(f.instances))
        )  # fmt: skip

    solids = [placed(shapes[i], poses[i]) for i in f.instances]
    apart, overlap = float(solids[0].distance_to(solids[1])), _shared(*solids)
    text = f"They are {apart:.2f} mm apart and overlap by {overlap:.2f} mm³."
    add(f"{first} and {second} lie on each other", apart <= TOUCH and overlap <= 0.01, text)

    allowed = allowed_strain(material, f.snap.opened_often)
    if material and allowed is not None:
        strain = snap_strain(h.length, h.t, h.catch)
        often = (
            f", and {100 * OFTEN_SHARE:.0f} % of that because it's opened often"
            if f.snap.opened_often
            else ""
        )
        text = (
            f"The arm stretches {strain:.2f} % at its root when it snaps in. {material.name} may stretch "
            f"{allowed:.2f} %: {100 * YIELD_SHARE:.0f} % of the {material.yield_strain:g} % where "
            f"it stays bent{often}. That is for a hook that is printed lying down. "
            f"This needs an arm of at least {shortest_arm(h.t, h.catch, allowed):.1f} mm, a thinner arm, or "
            "a smaller catch."
        )
        limit, found = (Quantity(value=round(v, 4), unit="%") for v in (allowed, strain))
        good = strain <= allowed + 1e-6
        checks.append(
            SimCheck(name=f"{f.id}: the arm doesn't stretch too far", expected=limit, actual=found,
                     passed=good, message=text, refs=[first])
        )  # fmt: skip
    if material and material.min_wall is not None:
        thin = min(h.t, h.w)
        text = f"It is {thin:g} mm; {material.name} needs at least {material.min_wall:g} mm."
        add("the arm is thick enough to print", thin >= material.min_wall - 1e-6, text)
    text = f"The nose reaches {h.catch:g} mm into the wall, and the part can slide {h.gap:g} mm sideways."
    add("the nose still holds when the part slides", h.catch > h.gap + 0.05, text)

    for n, at in enumerate(frames(f), 1):
        where = f" ({n} of {len(f.points)})" if len(f.points) > 1 else ""
        local = _local(f, shapes, poses, at)
        try:
            seat = _seat(f, local, h)
        except ValidationFailed as exc:
            add(f"the hook finds its wall{where}", False, exc.message.split(": ", 1)[-1] + ".")
            continue
        x, z, half = seat.wall, seat.root, h.w / 2

        def swept(points: list[tuple[float, float]], width: float, x: float = x, z: float = z) -> Shape:
            outline = [mm_vector([x + a, -width / 2, z + b]) for a, b in points]
            return snap_solid(
                PartSnap(fastening=f.id, add=True, outline=outline, sweep=mm_vector([0, width, 0]))
            )

        hook = swept(h.outline(), h.w)
        lost = missing(hook, local[first])
        ground = _box((x + h.inner - h.round_in - 0.1, x + h.outer + h.round_out),
                      (-half - 0.4, half + 0.4), (z + 0.02, z + _EMBED))  # fmt: skip
        bare = missing(ground, local[first])
        text = "The hook has another place or shape now. " if lost > 0.01 else ""
        text += f"{first} isn't solid where the hook grows from it." if bare > 0.01 else ""
        add(f"the hook is whole{where}", lost <= 0.01 and bare <= 0.01, text or "Hook and root are solid.")

        nose = [(0.0, -h.length), (h.catch, -h.length), (h.catch, -h.length - LAND),
                (0.0, -h.length - LAND - h.catch / SLOPE)]  # fmt: skip
        free = _shared(swept(nose, h.w), local[second]) < 0.01
        text = "Its nose is free in the slot." if free else f"{second} is in the way of the nose."
        add(f"the hook fits its slot{where}", free, text)
        inside = h.catch <= seat.thickness + 1e-6
        text = f"The wall is {seat.thickness:.2f} mm thick, and the nose reaches {h.catch:g} mm into it."
        add(f"the nose stays inside the wall{where}", inside, text)

        top, bottom = h.slot
        deep, side = (x + 0.02, x + max(seat.thickness, 0.1) - 0.02), half + h.gap
        frame = _box(deep, (-side - RIM, side + RIM), (z + top + RIM, z + bottom - RIM)) - _box(
            (x - 1, x + seat.thickness + 1), (-side - 0.02, side + 0.02), (z + top + 0.02, z + bottom - 0.02)
        )
        solid = missing(frame, local[second]) <= 0.01
        text = f"{RIM:g} mm of wall all around the slot."
        add(f"enough wall around the slot{where}", solid, text if solid else f"There has to be {text}")

        # The nose passes the whole wall while the arm is bent, so every height needs the same room.
        reach = h.catch * h.tip / h.length
        way = _box((x + h.inner - h.catch, x + h.outer), (-half, half), (z - 0.05, z - h.tip - h.gap))
        blocked = [
            i
            for i, s in others.items()
            if i not in f.instances and _shared(way, placed(s, np.linalg.inv(at))) > 0.01
        ]
        if _shared(way, local[second]) > 0.01:
            blocked.append(second)
        start = -h.round_in - 0.05
        behind = [(h.inner - 0.02, start), (h.inner - 0.02, -h.tip), (h.inner - 0.02 - reach, -h.tip)]
        if _shared(swept(behind, h.w), local[first]) > 0.01:
            blocked.append(first)
        text = (
            f"In the way: {', '.join(blocked)}. The arm needs {h.t + h.gap + h.catch:.1f} mm from the wall."
            if blocked
            else f"{h.catch:g} mm are free behind the arm."
        )
        add(f"room to bend{where}", not blocked, text)
    return checks


def not_checked(f: Fastening, material: SnapMaterial | None, standing: bool | None) -> list[str]:
    """What nobody calculated, in words. `standing` is how the hooks are printed, None if not known."""
    if f.snap is None:
        return []
    h = _Hook(f)
    strain, out = snap_strain(h.length, h.t, h.catch), []
    if allowed_strain(material, f.snap.opened_often) is None:
        what = material.name if material else "this material"
        out.append(
            f"Whether the hooks of {f.id} break when they bend: how far {what} may stretch isn't known. They "
            f"stretch {strain:.2f} %."
        )
    if material is None or material.min_wall is None:
        out.append(f"Whether the hooks of {f.id} are thick enough to print: the smallest wall isn't known.")
    out.append(
        f"How much force the hooks of {f.id} hold, how hard they are to close, and how often they last."
    )
    if standing is None:
        out.append(
            f"Print direction of {f.id}: a hook that is printed standing up is weak, because its layers can "
            "pull apart. Print it lying on its side if you can."
        )
    elif standing:
        text = (
            f"Print direction of {f.id}: in the suggested print position the hooks stand up, so their layers "
            "can pull apart when they bend. The strain check is for a hook that is printed lying down."
        )
        half = allowed_strain(material, f.snap.opened_often, standing=True)
        if half is not None:
            over = strain > half + 1e-6
            text += (
                f" For a standing one, a guide advises half the strain, {half:.2f} % "
                f"({STANDING_SOURCE}). This one has "
                f"{strain:.2f} %, "
                + ("which is more, so it may break. " if over else "which is less. ")
                + (
                    "Use a longer arm, a tougher material or another print position."
                    if over
                    else "Test one first."
                )
            )
        out.append(text)
    else:
        out.append(
            f"Print direction of {f.id}: in the suggested print position the hooks lie down, which is the "
            "strong way. Keep it so in your slicer."
        )
    return out
