"""Machines that drive: a floor with walls, boxes and lines, and what a machine on wheels meets there.

The floor is flat. The machine moves over it forwards, sideways and turning, but doesn't lean or jump. How its
wheels roll and slip is worked out with the motors, in `_shafts.py`. This file says where everything is: which
wheels stand where, what is close enough to touch, and what a distance sensor sees.

Coordinates of the floor: x and y in m, and angles counted from x towards y. The assembly stands at the start
with its own origin and axes on those of the start.
"""

from collections.abc import Sequence
from dataclasses import dataclass, field
from itertools import pairwise
from math import atan2, ceil, cos, degrees, hypot, inf, pi, radians, sin
from typing import Annotated, Any

import numpy as np
from forge_core.errors import NotFound, ValidationFailed
from forge_core.schemas import Assembly, Id, Joint, Model, Part, Transform
from forge_core.units import Length, Quantity, q
from forge_physics.live import LiveJoints
from forge_physics.mjcf import to_assembly
from pydantic import Field, FiniteFloat, model_validator

GRIP = 0.6
SLIDE = 0.2
CONTROL = "floor:"
"""Begins the controls of the floor: `floor:restart`, and `floor:box1.x` in mm."""
RESTART = CONTROL + "restart"
_FAR = 20.0  # m, the farthest place on the floor
_WALL = 0.01  # m thick
_NEAR = 0.01
_INSIDE = 5e-3  # m that something is in the machine before it counts as put there, and not as touched
_LOOSE = 1.5e-3  # m that a wheel may hang over the floor before somebody is told
CONE = radians(7.5)
"""Half the angle in which an HC-SR04 hears its echo. Its data sheet gives 15 degrees for the whole."""
_LEVEL = radians(15)
_STEP = 0.02  # m between two places of a smooth line, about
SPOT = 2e-3
"""Radius of what a line sensor sees of the floor, in m. Assumed: no data sheet gives it for these modules."""

Point = tuple[float, float]


def course(at: list[Point], smooth: bool, closed: bool) -> list[Point]:
    """A line through places in m. `courseOf` in the page's lib/track.ts draws the same one."""
    ring = closed and len(at) > 2
    if not smooth or len(at) < 3:
        return [*at, at[0]] if ring else at
    last = len(at) - 1

    def get(i: int) -> Point:
        return at[i % len(at)] if ring else at[min(max(i, 0), last)]

    out = [at[0]]
    for i in range(len(at) if ring else last):
        p0, p1, p2, p3 = get(i - 1), get(i), get(i + 1), get(i + 2)
        steps = min(max(ceil(hypot(p2[0] - p1[0], p2[1] - p1[1]) / _STEP - 1e-9), 4), 24)
        for n in range(1, steps + 1):
            t = n / steps
            # Catmull-Rom: at each place the line runs parallel to the one between its neighbours.
            w0, w1 = (-t + 2 * t**2 - t**3) / 2, (2 - 5 * t**2 + 3 * t**3) / 2
            w2, w3 = (t + 4 * t**2 - 3 * t**3) / 2, (-(t**2) + t**3) / 2
            out.append(
                (w0 * p0[0] + w1 * p1[0] + w2 * p2[0] + w3 * p3[0],
                 w0 * p0[1] + w1 * p1[1] + w2 * p2[1] + w3 * p3[1])
            )  # fmt: skip
    return out


class FloorPath(Model):
    """Places on the floor, one after the other."""

    value: Annotated[list[tuple[FiniteFloat, FiniteFloat]], Field(min_length=2, max_length=200)] = Field(
        description="[x, y] of each place"
    )
    unit: str = "mm"

    @model_validator(mode="after")
    def _is_length(self) -> "FloorPath":
        if not Quantity(value=1, unit=self.unit).is_compatible("m"):
            raise ValueError("places on the floor need a unit of length, such as mm")
        return self

    def metres(self) -> list[Point]:
        one = Quantity(value=1, unit=self.unit).m_as("m")
        return [(x * one, y * one) for x, y in self.value]


ZERO = Quantity(value=0, unit="mm")


class FloorStart(Model):
    x: Length = ZERO
    y: Length = ZERO
    turned: Quantity = Field(
        default=Quantity(value=0, unit="deg"), description="From x towards y, seen from above to the left"
    )


class FloorWheel(Model):
    joint_id: Id = Field(description="The turning joint of the wheel. Its axis must lie flat")
    diameter: Length | None = Field(default=None, description="Default: from the size of the 3D part")
    grip: FiniteFloat | None = Field(default=None, gt=0, le=2, description="Where it differs from the others")


class FloorRoom(Model):
    """Four walls around the middle of the floor."""

    width: Length = Field(description="Along x, between the walls")
    depth: Length = Field(description="Along y")


class FloorBox(Model):
    id: Id
    x: Length = Field(description="Of its middle")
    y: Length
    width: Length = Field(description="Along x")
    depth: Length = Field(description="Along y")
    height: Length = Quantity(value=150, unit="mm")
    turned: Quantity = Quantity(value=0, unit="deg")


class FloorWall(Model):
    id: Id
    path: FloorPath
    height: Length = Quantity(value=150, unit="mm")


class FloorLine(Model):
    """A dark line on a light floor."""

    path: FloorPath
    width: Length = Quantity(value=20, unit="mm")
    smooth: bool = Field(default=False, description="A curve without corners through the places of `path`")
    closed: bool = Field(default=False, description="It goes on from the last place to the first one")

    def course(self) -> list[Point]:
        """The places of the line in m, close enough together for a curve."""
        return course(self.path.metres(), self.smooth, self.closed)


class Floor(Model):
    """A flat floor for a machine on wheels, with what stands on it."""

    wheels: Annotated[list[FloorWheel], Field(min_length=1, max_length=8)]
    rests: Annotated[list[Id], Field(max_length=8)] = Field(
        default_factory=list,
        description="Other parts that stand on the floor and slide, such as a ball caster",
    )
    grip: FiniteFloat = Field(
        default=GRIP, gt=0, le=2,
        description="Friction of the wheels on the floor. Assumed: 0.6 for rubber on a smooth hard floor",
    )  # fmt: skip
    slide: FiniteFloat = Field(
        default=SLIDE, ge=0, le=2, description="Friction of the `rests`. Assumed: 0.2 for smooth plastic"
    )
    start: FloorStart = Field(default_factory=FloorStart)
    room: FloorRoom | None = None
    boxes: Annotated[list[FloorBox], Field(max_length=30)] = Field(default_factory=list)
    walls: Annotated[list[FloorWall], Field(max_length=30)] = Field(default_factory=list)
    lines: Annotated[list[FloorLine], Field(max_length=20)] = Field(default_factory=list)

    @model_validator(mode="after")
    def _fits(self) -> "Floor":
        names = [x.id for x in (*self.boxes, *self.walls)]
        if len(set(names)) < len(names) or "room" in names:
            raise ValueError("every box and wall needs a name of its own, and none may be called room")
        if len({w.joint_id for w in self.wheels}) < len(self.wheels):
            raise ValueError("a joint can be only one wheel")
        sizes = [x for b in self.boxes for x in (b.width, b.depth, b.height)]
        sizes += [w.height for w in self.walls] + [x.width for x in self.lines]
        sizes += [self.room.width, self.room.depth] if self.room else []
        if any(s.value <= 0 for s in sizes):
            raise ValueError("sizes must be above 0")
        if not all(a.is_compatible("rad") for a in (self.start.turned, *(b.turned for b in self.boxes))):
            raise ValueError("turned must be an angle, such as 45 deg")
        far = [x.m_as("m") for b in self.boxes for x in (b.x, b.y)]
        far += [x.m_as("m") for x in (self.start.x, self.start.y)] + [s.m_as("m") / 2 for s in sizes]
        far += [x for p in (*self.walls, *self.lines) for xy in p.path.metres() for x in xy]
        if any(abs(x) > _FAR for x in far):
            raise ValueError(f"the floor ends {_FAR:g} m from its middle")
        return self


# --- Shapes ---------------------------------------------------------------------------------------


@dataclass
class Slab:
    """Something with four straight sides that stands on the floor."""

    id: str
    x: float
    y: float
    wide: float  # half of its width
    deep: float
    turned: float
    height: float

    def corners(self) -> list[Point]:
        c, s = cos(self.turned), sin(self.turned)
        ends = ((-1, -1), (1, -1), (1, 1), (-1, 1))
        spots = [(a * self.wide, b * self.deep) for a, b in ends]
        return [(self.x + c * a - s * b, self.y + s * a + c * b) for a, b in spots]


def _along(name: str, a: Point, b: Point, height: float) -> Slab:
    long, turned = hypot(b[0] - a[0], b[1] - a[1]), atan2(b[1] - a[1], b[0] - a[0])
    middle = (a[0] + b[0]) / 2, (a[1] + b[1]) / 2
    return Slab(name, *middle, (long + _WALL) / 2, _WALL / 2, turned, height)


def slabs(floor: Floor) -> list[Slab]:
    out = [
        Slab(
            b.id, b.x.m_as("m"), b.y.m_as("m"), b.width.m_as("m") / 2, b.depth.m_as("m") / 2,
            b.turned.m_as("rad"), b.height.m_as("m"),
        )
        for b in floor.boxes
    ]  # fmt: skip
    for w in floor.walls:
        path = w.path.metres()
        out += [_along(w.id, a, b, w.height.m_as("m")) for a, b in pairwise(path) if a != b]
    if floor.room:
        x, y = (floor.room.width.m_as("m") + _WALL) / 2, (floor.room.depth.m_as("m") + _WALL) / 2
        around = [(-x, -y), (x, -y), (x, y), (-x, y), (-x, -y)]
        out += [_along("room", a, b, 0.15) for a, b in pairwise(around)]
    return out


def hull(points: Sequence[Point]) -> list[Point]:
    """The outline around points, against the clock."""
    todo = sorted({(round(x, 7), round(y, 7)) for x, y in points})

    def half(ordered: Sequence[Point]) -> list[Point]:
        out: list[Point] = []
        for p in ordered:
            while len(out) > 1 and _cross(out[-2], out[-1], p) <= 0:
                out.pop()
            out.append(p)
        return out[:-1]

    return half(todo) + half(todo[::-1])


def _cross(a: Point, b: Point, c: Point) -> float:
    return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])


Touch = tuple[Point, Point, float]
"""A place, the direction away from the obstacle, and the gap (negative if one is inside the other)."""


def _from_slab(p: Point, slab: Slab) -> Touch:
    """From a corner of the machine to a slab."""
    c, s = cos(slab.turned), sin(slab.turned)
    dx, dy = p[0] - slab.x, p[1] - slab.y
    a, b = c * dx + s * dy, -s * dx + c * dy
    over, up = abs(a) - slab.wide, abs(b) - slab.deep
    if over > 0 and up > 0:
        gap = hypot(over, up)
        way = (over / gap * (1 if a > 0 else -1), up / gap * (1 if b > 0 else -1))
    elif over > up:
        gap, way = over, (1.0 if a > 0 else -1.0, 0.0)
    else:
        gap, way = up, (0.0, 1.0 if b > 0 else -1.0)
    return p, (c * way[0] - s * way[1], s * way[0] + c * way[1]), gap


def _from_corner(p: Point, outline: Sequence[Point]) -> Touch:
    """From the outline of the machine to a corner of a slab."""
    deepest, inside = (-inf, (0.0, 0.0)), True
    nearest = (inf, (0.0, 0.0))
    for a, b in zip(outline, [*outline[1:], outline[0]], strict=True):
        ex, ey = b[0] - a[0], b[1] - a[1]
        long = hypot(ex, ey)
        out = (ey / long, -ex / long)
        far = (p[0] - a[0]) * out[0] + (p[1] - a[1]) * out[1]
        inside &= far <= 0
        deepest = max(deepest, (far, out))
        share = min(max(((p[0] - a[0]) * ex + (p[1] - a[1]) * ey) / long**2, 0.0), 1.0)
        off = p[0] - a[0] - share * ex, p[1] - a[1] - share * ey
        size = hypot(*off)
        if size < nearest[0]:
            nearest = (size, (off[0] / size, off[1] / size) if size > 1e-9 else out)
    gap, way = deepest if inside else nearest
    return p, (-way[0], -way[1]), gap


def overlap(outline: Sequence[Point], slab: Slab) -> tuple[float, Point]:
    """How deep the machine and a slab overlap (negative if they don't), and the shortest way out."""
    c, s = cos(slab.turned), sin(slab.turned)
    sides = [(c, s), (-c, -s), (-s, c), (s, -c)]
    for a, b in zip(outline, [*outline[1:], outline[0]], strict=True):
        long = hypot(b[0] - a[0], b[1] - a[1])
        sides.append(((a[1] - b[1]) / long, (b[0] - a[0]) / long))  # into the machine
    corners = slab.corners()
    least = (inf, (0.0, 0.0))
    for way in sides:
        near = min(x * way[0] + y * way[1] for x, y in outline)
        far = max(x * way[0] + y * way[1] for x, y in corners)
        least = min(least, (far - near, way))
    return least


# --- The machine on it ----------------------------------------------------------------------------


@dataclass
class Wheel:
    """Something that stands on the floor. `name` is a joint, or a part that slides."""

    name: str
    radius: float
    """0 if it doesn't roll."""
    spot: np.ndarray
    """The middle of the wheel at home, in the assembly."""
    carrier: str
    """The part that it is, to follow a wheel that is steered."""
    joint: int
    """Which of the joints that move by themselves turns it."""
    turns: float
    """Turns of the wheel for one of that joint."""
    friction: float


@dataclass
class Bump:
    t: float
    thing: str
    speed: float


@dataclass
class Eye:
    """A distance sensor on the machine."""

    ref: str
    carrier: str
    at: np.ndarray
    way: np.ndarray


@dataclass
class Ground:
    """The floor of a run, with the machine on it."""

    floor: Floor
    joints: LiveJoints
    wheels: list[Wheel]
    level: float
    """Height of the floor in the assembly."""
    outline: list[Point]
    start: list[float]
    things: list[Slab]
    problems: list[str] = field(default_factory=list)
    at: list[float] = field(default_factory=list)
    """x, y and angle now."""
    speed: list[float] = field(default_factory=lambda: [0.0, 0.0, 0.0])
    slips: list[float] = field(default_factory=list)
    slid: list[float] = field(default_factory=list)
    bumps: list[Bump] = field(default_factory=list)
    tipped: list[float] = field(default_factory=list)
    put: list[float] | None = None
    onto: list[str] = field(default_factory=list)
    """Boxes that somebody put onto the machine."""
    jumps: list[tuple[float, float]] = field(default_factory=list)
    """When it was put back to its start: between these two times."""

    def __post_init__(self) -> None:
        self.at = list(self.start)
        self.slips = [0.0] * len(self.wheels)
        self.slid = [0.0] * len(self.wheels)
        self.reach = max(hypot(*p) for p in self.outline)
        self.seen_at = 0.0  # time of the last look
        self.jumping = False
        pieces = [(*a, *b, x.width.m_as("m") / 2) for x in self.floor.lines for a, b in pairwise(x.course())]
        self.lines = np.array(pieces, dtype=float).reshape(-1, 5)
        self.moved()
        self.inside_now = self.inside()

    def moved(self) -> None:
        """To be called after a change of `things`: what is worked out once for all of them."""
        self.middles = np.array([(s.x, s.y) for s in self.things], dtype=float).reshape(-1, 2)
        self.radii = np.array([hypot(s.wide, s.deep) for s in self.things])
        self.heights = np.array([s.height for s in self.things])
        self.corners = np.array([s.corners() for s in self.things], dtype=float).reshape(-1, 4, 2)

    def inside(self, at: list[float] | None = None) -> list[str]:
        """What stands where the machine is."""
        x, y, turn = at or self.put or self.at
        c, s = cos(turn), sin(turn)
        here = [(x + c * a - s * b, y + s * a + c * b) for a, b in self.outline]
        close = np.hypot(self.middles[:, 0] - x, self.middles[:, 1] - y) < self.reach + self.radii
        found = [self.things[n] for n in np.flatnonzero(close)]
        return list(dict.fromkeys(f.id for f in found if overlap(here, f)[0] > _INSIDE))

    # --- For the shafts

    def frozen(self) -> dict[str, Any]:
        """For `Body` in `_shafts.py`, right after the joints were asked for the same pose."""
        mass, centre, inertia = self.joints.whole()
        out = {
            "mass": mass,
            "inertia": inertia,
            "centre": [centre[0], centre[1], centre[2] - self.level],
            "points": [self._standing(w) for w in self.wheels],
            "bumps": self._near(),
        }
        if self.put:
            out["put"], self.at, self.put = self.put, list(self.put), None
            self.jumping = True
        return out

    def _standing(self, w: Wheel) -> dict[str, Any]:
        spot = self.joints.carried(w.carrier, w.spot)
        along = [1.0, 0.0]
        if w.radius:
            _, axis = self.joints.axle(w.name)
            size = hypot(axis[0], axis[1])
            along = [float(axis[1] / size), float(-axis[0] / size)]
        return {
            "at": [float(spot[0]), float(spot[1])], "along": along, "joint": w.joint,
            "roll": w.radius * w.turns, "friction": w.friction,
        }  # fmt: skip

    def _near(self) -> list[dict[str, Any]]:
        """What the machine could touch before the next look."""
        x, y, turn = self.put or self.at
        c, s = cos(turn), sin(turn)
        margin = _NEAR + 0.01 * hypot(self.speed[0], self.speed[1])
        found: list[tuple[float, dict[str, Any]]] = []
        away = np.hypot(self.middles[:, 0] - x, self.middles[:, 1] - y)
        for n in np.flatnonzero(away <= self.reach + self.radii + margin).tolist():
            thing = self.things[n]
            dx, dy = thing.x - x, thing.y - y
            here = Slab(
                thing.id, c * dx + s * dy, c * dy - s * dx, thing.wide, thing.deep, thing.turned - turn, 0
            )
            touches = [_from_slab(p, here) for p in self.outline]
            touches += [_from_corner(p, self.outline) for p in here.corners()]
            if min(gap for *_, gap in touches) < -_INSIDE:
                # Deep inside, each corner would have its own nearest way out, and they would pull it apart.
                deep, out = overlap(self.outline, here)
                touches = [(p, out, -deep) for p, _, gap in touches if gap < 0]
            for at, way, gap in touches:
                if gap < margin:
                    found.append((gap, {"at": list(at), "normal": list(way), "gap": gap, "thing": n}))
        found.sort(key=lambda f: f[0])
        return [row for _, row in found[:8]]

    def heard(self, body: dict[str, Any], t: float) -> None:
        """What the shafts say that the machine did."""
        self.at, self.speed = body["at"], body["speed"]
        self.slips, self.slid = body["slips"], body["slid"]
        if self.jumping:
            self.jumps.append((self.seen_at, t))
            self.jumping = False
        self.seen_at = t
        self.bumps += [Bump(at, self.things[int(n)].id, speed) for at, n, speed in body["hits"]]
        if body["tips"]:
            self.tipped.append(t)

    # --- What a person does

    def controls(self) -> list[str]:
        return [RESTART, *(f"{CONTROL}{b.id}.{axis}" for b in self.floor.boxes for axis in "xy")]

    def check(self, control: str, value: Any) -> None:
        if control not in self.controls():
            raise ValidationFailed(f"nothing on the floor is called {control!r}", {"known": self.controls()})
        if control == RESTART:
            if not isinstance(value, bool):
                raise ValidationFailed(f"{control} is true or false")
        elif isinstance(value, bool) or not isinstance(value, int | float):
            raise ValidationFailed(f"{control} needs a place in mm")
        elif abs(value) > _FAR * 1000:
            raise ValidationFailed(f"the floor ends {_FAR:g} m from its middle")

    def operate(self, control: str, value: Any) -> None:
        self.check(control, value)
        if control == RESTART:
            if value:
                self.put = list(self.start)
                self.inside_now = self.inside(self.start)
                self.onto += [name for name in self.inside_now if name not in self.onto]
            return
        name, _, axis = control.removeprefix(CONTROL).rpartition(".")
        setattr(next(s for s in self.things if s.id == name), axis, value / 1000)
        before = name in self.inside_now
        self.moved()
        self.inside_now = self.inside()
        if name in self.inside_now and not before and name not in self.onto:
            self.onto.append(name)

    # --- What sensors see

    def darkness(self, spot: Eye) -> float:
        """How much of the small round spot below a line sensor is dark, from 0 to 1."""
        at = self.joints.carried(spot.carrier, spot.at)
        x, y, turn = self.at
        px, py = x + cos(turn) * at[0] - sin(turn) * at[1], y + sin(turn) * at[0] + cos(turn) * at[1]
        if not len(self.lines):
            return 0.0
        ax, ay, bx, by, half = self.lines.T
        dx, dy = bx - ax, by - ay
        size = np.maximum(dx * dx + dy * dy, 1e-18)
        share = np.clip(((px - ax) * dx + (py - ay) * dy) / size, 0.0, 1.0)
        off = np.hypot(px - ax - share * dx, py - ay - share * dy)

        def below(edge: np.ndarray) -> np.ndarray:
            """How much of the spot lies on one side of a straight edge, from 0 to 1."""
            u = np.clip(edge / SPOT, -1.0, 1.0)
            return 0.5 + (u * np.sqrt(1 - u * u) + np.arcsin(u)) / pi

        return float((below(half - off) - below(-half - off)).max())

    def above(self, spot: Eye) -> float:
        """How high a sensor is above the floor, in m."""
        return float(self.joints.carried(spot.carrier, spot.at)[2]) - self.level

    def distance(self, eye: Eye) -> float:
        """How far away the nearest thing is, in m, in the cone of a distance sensor. Infinite without any."""
        at, way = (
            self.joints.carried(eye.carrier, eye.at),
            self.joints.carried(eye.carrier, eye.way, way=True),
        )
        x, y, turn = self.at
        c, s = cos(turn), sin(turn)
        px, py = x + c * at[0] - s * at[1], y + s * at[0] + c * at[1]
        tall = self.heights >= at[2] - self.level
        if not tall.any():
            return inf
        middle = atan2(way[1], way[0]) + turn
        # Every side of every slab, in a frame that looks along the middle of the cone.
        dx, dy = self.corners[tall, :, 0] - px, self.corners[tall, :, 1] - py
        along, across = cos(middle) * dx + sin(middle) * dy, cos(middle) * dy - sin(middle) * dx
        ax, ay = along, across
        bx, by = np.roll(along, -1, axis=1), np.roll(across, -1, axis=1)
        if ((ax * by - ay * bx) >= 0).all(axis=1).any():
            return 0.0  # it is inside something
        # The piece of each side that is between the two edges of the cone.
        first, last = np.zeros_like(ax), np.ones_like(ax)
        for sign in (1.0, -1.0):
            a, b = ax * sin(CONE) + sign * ay * cos(CONE), bx * sin(CONE) + sign * by * cos(CONE)
            with np.errstate(divide="ignore", invalid="ignore"):
                cross = a / (a - b)
            first = np.where((a < 0) & (b >= 0), np.maximum(first, cross), first)
            last = np.where((a >= 0) & (b < 0), np.minimum(last, cross), last)
            last = np.where((a < 0) & (b < 0), -1.0, last)
        ex, ey = bx - ax, by - ay
        share = np.clip(
            -(ax * ex + ay * ey) / np.maximum(ex * ex + ey * ey, 1e-18), first, np.maximum(first, last)
        )
        reach = np.hypot(ax + share * ex, ay + share * ey)[first <= last]
        return float(reach.min()) if reach.size else inf


def _box(part: Part, transform: Transform) -> np.ndarray:
    """The corners of a part's bounding box in the assembly, in m."""
    b = part.bounding_box
    if b is None:
        raise ValidationFailed(f"the size of part {part.id} isn't known")
    low, high = b.min.m_as("m"), b.max.m_as("m")
    corners = [
        np.array([x, y, z]) for x in (low[0], high[0]) for y in (low[1], high[1]) for z in (low[2], high[2])
    ]
    return np.array([to_assembly(transform, p) for p in corners])


def _round(
    part: Part, transform: Transform, origin: np.ndarray, axis: np.ndarray
) -> tuple[float, float, float] | None:
    """The radius of a part around an axis, and where it begins and ends along that. It is the same however
    far the part was turned around the axis, unlike the bounding box. None if it lies askew to the axis."""
    b = part.bounding_box
    assert b
    zero = to_assembly(transform, np.zeros(3))
    turned = np.array([to_assembly(transform, one) - zero for one in np.eye(3)])  # its own axes
    own = turned @ axis
    k = int(np.argmax(np.abs(own)))
    if abs(own[k]) < 0.9999:
        return None
    centre = turned @ (origin - zero)
    ends = np.array([b.min.m_as("m"), b.max.m_as("m")]) - centre
    radius = max(float(np.abs(ends[:, i]).max()) for i in range(3) if i != k)
    low, high = sorted(float(e * own[k]) for e in ends[:, k])
    return radius, low, high


def _hangs_on(joint: Joint, assembly: Assembly, joints: LiveJoints) -> str | None:
    """A joint between this wheel and the machine that turns freely, as in a swivel caster."""
    names = [j.id for j in joints.joints]
    rows = joints.mech.coupling
    driven = {n for a in assembly.actuators if a.joint_id in names
              for n in np.flatnonzero(rows[names.index(a.joint_id)])}  # fmt: skip
    above, seen = joint.parent, set()
    while above and above not in seen:
        seen.add(above)
        up = next((j for j in assembly.joints if j.child == above), None)
        if up and up.id in names and set(np.flatnonzero(rows[names.index(up.id)])) - driven:
            return up.id
        above = up.parent if up else None
    return None


def spot_of(assembly: Assembly, ref: str, instance_id: str, point: Any) -> Eye:
    """Where a line sensor looks at the floor."""
    instance = next((i for i in assembly.instances if i.id == instance_id), None)
    if instance is None:
        raise ValidationFailed(f"{ref}: there is no part {instance_id!r} in the assembly")
    return Eye(ref, instance_id, to_assembly(instance.transform, np.array(point.m_as("m"))), np.zeros(3))


def eye_of(
    assembly: Assembly, ref: str, instance_id: str, point: Any, direction: Any, level: bool = True
) -> Eye:
    instance = next((i for i in assembly.instances if i.id == instance_id), None)
    if instance is None:
        raise ValidationFailed(f"{ref}: there is no part {instance_id!r} in the assembly")
    at = to_assembly(instance.transform, np.array(point.m_as("m")))
    way = to_assembly(instance.transform, np.array(direction, dtype=float))
    way = way - to_assembly(instance.transform, np.zeros(3))
    # In the air, it may also look down, at the floor.
    if way[2] > sin(_LEVEL) or (level and way[2] < -sin(_LEVEL)):
        raise ValidationFailed(
            f"{ref} looks up or down. It has to look along the floor to see walls and boxes"
        )
    return Eye(ref, instance_id, at, way)


def ground_of(
    floor: Floor, assembly: Assembly, parts: dict[str, Part], joints: LiveJoints, notes: list[str]
) -> Ground:
    """Put the machine on its floor. Raises ValidationFailed, with the reason in words, if it can't stand."""
    boxes = {i.id: _box(parts[i.part_id], i.transform) for i in assembly.instances}
    by_id = {j.id: j for j in joints.joints}
    fixed = [(j.parent, j.child) for j in assembly.joints if j.kind == "fixed" and j.parent]
    names = [j.id for j in joints.joints]
    problems, wheels, bottoms = [], [], []
    placed = {i.id: i for i in assembly.instances}
    for w in floor.wheels:
        joint = by_id.get(w.joint_id)
        if joint is None or joint.kind != "revolute" or joint.child is None:
            raise ValidationFailed(f"there is no turning joint {w.joint_id!r} for a wheel")
        group = [joint.child]
        for name in group:
            group += [b for a, b in fixed if a == name and b and b not in group]
        corners = np.concatenate([boxes[name] for name in group])
        axis = np.array(joint.axis) / np.linalg.norm(joint.axis)
        if abs(axis[2]) > 0.02:
            raise ValidationFailed(f"the axis of {joint.id} must lie flat, or it can't be a wheel")
        height = float(joint.origin.m_as("m")[2])
        origin, axis = np.array(joint.origin.m_as("m")), axis / np.linalg.norm(axis)
        flat = np.array([-axis[1], axis[0], 0.0])
        largest = 0.0
        for name in group:
            i = placed[name]
            if shape := _round(parts[i.part_id], i.transform, origin, axis):
                size, low, high = shape
                largest = max(largest, size)
                # For bumps, it is as wide as when it turns.
                boxes[name] = np.array([
                    origin + axis * end + way
                    for end in (low, high)
                    for way in (flat * size, -flat * size, np.array([0, 0, -size]), np.array([0, 0, size]))
                ])  # fmt: skip
            else:
                largest = max(largest, height - float(boxes[name][:, 2].min()))
        corners = np.concatenate([boxes[name] for name in group])
        radius = w.diameter.m_as("m") / 2 if w.diameter else largest
        if radius < 1e-3:
            raise ValidationFailed(f"the wheel on {joint.id} is smaller than 2 mm")
        if held := _hangs_on(joint, assembly, joints):
            problems.append(
                f"The wheel on {joint.id} hangs on {held}, which nothing turns. Casters that swivel by "
                "themselves aren't worked out: it would be dragged sideways. Put its part in `rests` instead"
            )
        middle = (corners.min(axis=0) + corners.max(axis=0)) / 2
        spot = origin + axis * float((middle - origin) @ axis)
        row = joints.mech.coupling[names.index(joint.id)]
        own = int(np.flatnonzero(row)[0])
        wheels.append(
            Wheel(joint.id, radius, spot, joint.child, own,
                  float(row[own]), w.grip or floor.grip)
        )  # fmt: skip
        bottoms.append(height - radius)
    level = min(bottoms)
    for name in floor.rests:
        if name not in boxes:
            raise NotFound(
                f"there is no part {name!r} that could stand on the floor", {"known": sorted(boxes)}
            )
        low = boxes[name]
        spot = (low.min(axis=0) + low.max(axis=0)) / 2
        wheels.append(Wheel(name, 0.0, spot, name, -1, 0.0, floor.slide))
        bottoms.append(float(low[:, 2].min()))
    for w, bottom in zip(wheels, bottoms, strict=True):
        off = bottom - level
        if abs(off) > _LOOSE:
            where = "above" if off > 0 else "below"
            problems.append(f"{w.name} ends {abs(off) * 1000:.1f} mm {where} the floor. It is taken as on it")
    around = hull([(float(w.spot[0]), float(w.spot[1])) for w in wheels])
    if sum(_cross(around[0], a, b) for a, b in pairwise(around[1:])) < 1e-5:
        raise ValidationFailed(
            "it stands on a line and falls over. It needs three places on the floor, such as two wheels "
            "and a ball caster in `rests`"
        )
    joints.frozen(joints.start({}), [0.0] * len(joints.independent), 0)
    _, centre, _ = joints.whole()
    ends = zip(around, [*around[1:], around[0]], strict=True)
    if any(_cross(a, b, (centre[0], centre[1])) < 0 for a, b in ends):
        problems.append(
            "The centre of mass isn't between the places where it stands, so it tips over. Move something "
            "heavy, such as the battery"
        )
    start = [floor.start.x.m_as("m"), floor.start.y.m_as("m"), floor.start.turned.m_as("rad")]
    outline = hull([(float(p[0]), float(p[1])) for b in boxes.values() for p in b])
    notes += [
        "The floor is flat and hard. The machine moves over it and turns, but it doesn't lean, jump or fall "
        "over; you are told when it would tip",
        f"Assumed: the wheels grip with a friction of {floor.grip:g} and slip beyond that"
        + (f", and {' and '.join(floor.rests)} slides with {floor.slide:g}" if floor.rests else "")
        + ". Real floors differ",
        "Wheels lose nothing by rolling: soft tyres, carpet and dust would slow it down",
        "For bumps, the machine is the outline around all its parts from above, at any height. It stops dead "
        "and doesn't bounce, and walls have no friction. Boxes and walls stay where they are",
    ]
    if len(wheels) > 3:
        notes.append("With more than three places on the floor, each one carries weight like an equal spring")
    if set(joints.independent) - {joints.independent[w.joint] for w in wheels if w.radius}:
        notes.append("Parts that turn on the machine don't push it round by their own swing")
    if any(load.kind != "payload" for load in assembly.loads):
        notes.append(
            "Forces and torques in the loads of the assembly act on its joints, but don't push it along"
        )
    ground = Ground(floor, joints, wheels, level, outline, start, slabs(floor), problems)
    problems += [
        f"It starts inside {name}, which pushes it out. Move its start" for name in ground.inside_now
    ]
    return ground


# --- Facts ----------------------------------------------------------------------------------------


class FloorPlace(Model):
    x: Quantity
    y: Quantity
    turned: Quantity = Field(description="From x towards y, counted on over full turns")


class BumpFact(Model):
    at: Quantity
    thing: str = Field(description="A box or wall by its name, or room for the outer walls")
    speed: Quantity


class SlipFact(Model):
    wheel: str = Field(description="The joint of the wheel")
    distance: Quantity = Field(description="How far it slid over the floor instead of rolling")
    begin: Quantity = Field(description="First time that it slipped by more than 2 cm/s")
    top_speed: Quantity


class DriveFacts(Model):
    """What a machine on wheels did on the floor."""

    path: list[FloorPlace] = Field(description="Where the origin of the assembly was, at the `times`")
    distance: Quantity = Field(description="Along the way, for the middle between the wheels")
    top_speed: Quantity
    turned: Quantity = Field(description="In the end, against the start")
    bumps: list[BumpFact]
    slips: list[SlipFact]
    put_onto: list[str] = Field(description="Boxes that were put where the machine was, and pushed it away")
    tips_at: Quantity | None = Field(description="First time that a wheel lifted off, so that it would tip")


CHANNELS = ("floor(x)", "floor(y)", "floor(turn)")
_SLIPS = 0.02


def channels(ground: Ground) -> list[str]:
    return [*CHANNELS, *(f"slip({w.name})" for w in ground.wheels if w.radius)]


def row(ground: Ground) -> list[float]:
    return [*ground.at, *(s for s, w in zip(ground.slips, ground.wheels, strict=True) if w.radius)]


def place(at: Sequence[float]) -> FloorPlace:
    return FloorPlace(
        x=q(round(at[0] * 1000, 1) + 0.0, "mm"), y=q(round(at[1] * 1000, 1) + 0.0, "mm"),
        turned=q(round(degrees(at[2]), 1) + 0.0, "deg"),
    )  # fmt: skip


def drive_facts(ground: Ground, rows: Any, dt: float, marks: Any) -> DriveFacts:
    """`rows` has the columns of `channels`, one row each `dt` seconds."""
    rolling = [w for w in ground.wheels if w.radius]
    middle = np.mean([w.spot[:2] for w in rolling], axis=0)
    turn = rows[:, 2]
    x = rows[:, 0] + np.cos(turn) * middle[0] - np.sin(turn) * middle[1]
    y = rows[:, 1] + np.sin(turn) * middle[0] + np.cos(turn) * middle[1]
    steps = np.hypot(np.diff(x), np.diff(y))
    for begin, end in ground.jumps:  # it didn't drive back to its start
        steps[max(int(begin / dt) - 1, 0) : int(end / dt) + 1] = 0
    slips = []
    for n, w in enumerate(rolling):
        beyond = np.flatnonzero(rows[:, 3 + n] > _SLIPS)
        if len(beyond):
            slips.append(
                SlipFact(
                    wheel=w.name,
                    distance=q(round(ground.slid[ground.wheels.index(w)] * 1000, 1), "mm"),
                    begin=q(round(float(beyond[0]) * dt, 3), "s"),
                    top_speed=q(round(float(rows[:, 3 + n].max()) * 1000, 0), "mm/s"),
                )
            )
    return DriveFacts(
        path=[place(rows[n]) for n in marks],
        distance=q(round(float(steps.sum()) * 1000, 1), "mm"),
        top_speed=q(round(float(steps.max()) / dt * 1000, 0) if len(steps) else 0.0, "mm/s"),
        turned=q(round(degrees(float(turn[-1] - turn[0])), 1) + 0.0, "deg"),
        bumps=[
            BumpFact(at=q(round(b.t, 3), "s"), thing=b.thing, speed=q(round(b.speed * 1000, 0), "mm/s"))
            for b in ground.bumps[:50]
        ],
        slips=slips,
        put_onto=ground.onto,
        tips_at=q(round(ground.tipped[0], 3), "s") if ground.tipped else None,
    )


def drive_problems(facts: DriveFacts) -> list[str]:
    out = [f"It bumps into {b.thing} at {b.at} with {b.speed}" for b in facts.bumps[:5]]
    if len(facts.bumps) > 5:
        out.append(f"It bumps {len(facts.bumps)} times in all")
    out += [
        f"{name} and the machine were put in the same place, so it was pushed away" for name in facts.put_onto
    ]
    out += [
        f"The wheel on {s.wheel} slips, first at {s.begin}, and slides {s.distance} in all"
        for s in facts.slips
        if s.distance.m_as("mm") > 20
    ]
    if facts.tips_at:
        out.append(f"At {facts.tips_at} a wheel would lift off the floor. A real one may tip over")
    return out
