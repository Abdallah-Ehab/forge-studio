"""Printed cases for circuits: a box with standoffs and openings, a lid that is screwed or snapped on, and
checks that everything fits.

What is inside is described in mm by whoever measured it: boards as plates with boxes on top. The checks look
only at the solids and these descriptions, so they also hold for a case that was changed or drawn by hand.
"""

import math
from collections.abc import Mapping
from typing import Annotated, Literal, Self

import numpy as np
from build123d import Align, Box, Cylinder, Location
from build123d.topology import Shape
from forge_core.errors import ValidationFailed
from forge_core.schemas import Id, Model, SimCheck
from forge_core.units import Length, Quantity, QuantityVec3
from pydantic import Field, model_validator

from forge_mechanical.fastening import Fastening, Snap
from forge_mechanical.geometry import placed
from forge_mechanical.snaps import (
    RIM,
    SnapMaterial,
    allowed_strain,
    nose_length,
    shortest_arm,
)

ROOM = 0.3  # mm that has to stay free around everything inside; prints and boards are never exact
MARGIN = 0.5  # mm that an opening is wider than its part, on every side
EAR = 4.0  # mm, radius of the screw posts at the corners
REACH = 30.0  # mm outside the case that a plug or finger needs free
TOUCH = 0.05  # mm
BASE, LID = "case-base", "case-lid"
LID_SNAPS = "case-lid-snaps"  # id of the joint that holds a lid with hooks
HOOK_WIDTH, HOOK_THICKNESS = 8.0, 1.2  # mm
HOLD = 0.3  # mm that a nose still reaches into the wall when the lid slides away from it

Side = Literal["left", "right", "front", "back", "top", "inside"]
Mm = Length


def _mm(value: Quantity) -> float:
    return value.m_as("mm")


class BoardItem(Model):
    """Something on top of a board, as a box around it."""

    name: Id
    refs: list[str] = Field(default_factory=list, description="The circuit components that it is, e.g. J1")
    x: Mm = Field(description="Its centre, from the centre of the board")
    y: Mm
    size_x: Mm
    size_y: Mm
    height: Mm
    raised: Mm = Field(default=Quantity(value=0, unit="mm"), description="Its underside above the board")
    opening: Side = Field(
        description="Where it must be reachable or visible: left is -x, right +x, front -y, back +y"
    )
    reason: str = Field(default="", description="Why a connector, switch, knob or LED may stay inside")


class BoardHole(Model):
    x: Mm
    y: Mm


class CaseBoard(Model):
    """A board or module, lying flat with its parts on top."""

    id: Id
    refs: list[str] = Field(default_factory=list, description="The circuit component that it is, e.g. U1")
    source: Annotated[str, Field(min_length=3)] = Field(
        description="Where the dimensions come from: a drawing that you read, or 'measured by the user'. "
        "Never guess"
    )
    x: Mm = Field(default=Quantity(value=0, unit="mm"), description="Its centre in the case")
    y: Mm = Quantity(value=0, unit="mm")
    size_x: Mm
    size_y: Mm
    thickness: Mm = Quantity(value=1.6, unit="mm")
    holes: list[BoardHole] = Field(
        default_factory=list, description="Mounting holes, from the board's centre"
    )
    held_by: str = Field(default="", description="What holds a board without mounting holes, e.g. foam tape")
    items: list[BoardItem] = Field(default_factory=list)


class CaseContents(Model):
    boards: Annotated[list[CaseBoard], Field(min_length=1, max_length=8)]
    outside: dict[str, str] = Field(
        default_factory=dict, description="Circuit components that are not in the case, with the reason"
    )

    @model_validator(mode="after")
    def _unique(self) -> Self:
        ids = [b.id for b in self.boards]
        if len(set(ids)) < len(ids) or {BASE, LID} & set(ids):
            raise ValueError(f"every board needs its own id, other than {BASE} and {LID}")
        return self


class CaseStyle(Model):
    closing: Literal["screws", "snaps"] = Field(
        default="screws",
        description="How the lid is held: with screws in the corners, or with hooks that snap into slots in "
        "the walls. The user's choice",
    )
    wall: Mm = Quantity(value=2.4, unit="mm")
    clearance: Mm = Field(
        default=Quantity(value=1, unit="mm"), description="Between the boards and the walls"
    )
    standoff: Mm = Field(
        default=Quantity(value=4, unit="mm"), description="Height of the boards above the floor"
    )
    board_screw_hole: Mm = Field(
        default=Quantity(value=2.0, unit="mm"), description="Hole in the standoffs, for the user's screws"
    )
    lid_screw_hole: Mm = Field(default=Quantity(value=2.5, unit="mm"), description="Hole in the corner posts")
    lid_clearance_hole: Mm = Field(default=Quantity(value=3.4, unit="mm"), description="Hole in the lid")
    lid_opened_often: bool = Field(
        default=True,
        description="For snaps. False if the lid is opened a few times only: hooks can be shorter",
    )


class CasePlan(Model):
    """The solids to make, as scripts, and where to put them (mm)."""

    scripts: dict[Id, str]
    positions: dict[Id, list[float]]
    outside_size: list[float]
    lid_joint: Fastening | None = Field(default=None, description="The hooks of a lid that snaps on")


def _item_box(b: CaseBoard, i: BoardItem) -> list[float]:
    """x0, y0, z0, x1, y1, z1 with the board's centre at x = y = 0 and its underside at z = 0."""
    x, y, dx, dy = _mm(i.x), _mm(i.y), _mm(i.size_x) / 2, _mm(i.size_y) / 2
    z = _mm(b.thickness) + _mm(i.raised)
    return [x - dx, y - dy, z, x + dx, y + dy, z + _mm(i.height)]


class _Hooks:
    """Hooks for the lid of a case: their size in mm, and where they go."""

    def __init__(self, material: SnapMaterial | None, opened_often: bool, clearance: float) -> None:
        self.material, self.often = material, opened_often
        self.t = max(HOOK_THICKNESS, material.min_wall or 0 if material else 0)
        self.gap = max(clearance, 0.2)
        self.catch = round(self.gap + HOLD, 2)
        # From the wall to the boards: the gap, the arm, and the room to bend or the rounded corner.
        self.room = self.gap + self.t + max(self.catch + ROOM, self.t / 2 + MARGIN + 0.3)
        self.half = HOOK_WIDTH / 2 + self.gap + RIM  # of the wall that a hook needs

    def length(self, inside: float) -> float:
        """The best arm for a case this high inside: long enough to be printed standing up, if that fits."""
        most = math.floor((inside - nose_length(self.catch, self.gap) - self.gap - 0.2) * 10 + 1e-6) / 10
        flat = allowed_strain(self.material, self.often)
        standing = allowed_strain(self.material, self.often, standing=True)
        if flat is None or standing is None:
            least, best = 5 * self.t, 10 * self.t
        else:
            least, best = (shortest_arm(self.t, self.catch, v) for v in (flat, standing))
        least, best = math.ceil(least * 10) / 10, math.ceil(best * 10) / 10
        if most < least:
            name = self.material.name if self.material else "This material"
            hint = (
                " If the lid is opened a few times only, set lid_opened_often to false." if self.often else ""
            )
            raise ValidationFailed(
                f"the case is too low for a lid with hooks: {name} needs arms of {least:.1f} mm, and only "
                f"{max(most, 0):.1f} mm fit. Raise the standoff by {least - most:.1f} mm, use a tougher "
                f"material, or close the lid with screws.{hint}"
            )
        return min(best, most)

    def places(self, low: float, high: float, blocked: list[tuple[float, float]]) -> list[float]:
        """Where hooks fit along one wall: two if it's long, away from its corners and openings."""
        free = [
            float(v)
            for v in np.arange(low + self.half + 0.2, high - self.half - 0.2 + 1e-6, 0.5)
            if all(v + self.half < a or v - self.half > b for a, b in blocked)
        ]
        if not free:
            return []
        length = high - low
        wanted = [low + length / 4, high - length / 4] if length > 60 else [(low + high) / 2]
        found = [min(free, key=lambda v: abs(v - at)) for at in wanted]
        if len(found) == 2 and found[1] - found[0] < 2 * self.half + 1:
            found = found[:1]
        return found


def plan_case(
    contents: CaseContents, style: CaseStyle, material: SnapMaterial | None = None, clearance: float = 0.5
) -> CasePlan:
    """Lay out a case around the boards. Raises if something can't work, and says what to change.
    `material` and `clearance` (mm) are of the print, for a lid with hooks."""
    wall, room, stand = _mm(style.wall), _mm(style.clearance), _mm(style.standoff)
    if wall < 0.8 or room < ROOM or stand < 1:
        raise ValidationFailed(f"wall must be at least 0.8 mm, clearance {ROOM} mm and standoff 1 mm")
    low, high, top = [1e9, 1e9], [-1e9, -1e9], 0.0
    for b in contents.boards:
        at, half = (_mm(b.x), _mm(b.y)), (_mm(b.size_x) / 2, _mm(b.size_y) / 2)
        boxes = [[-half[0], -half[1], 0, half[0], half[1], _mm(b.thickness)]]
        boxes += [_item_box(b, i) for i in b.items if i.opening in ("inside", "top")]
        for n in (0, 1):
            low[n] = min([low[n], *(at[n] + box[n] for box in boxes)])
            high[n] = max([high[n], *(at[n] + box[n + 3] for box in boxes)])
        tall = [
            _item_box(b, i)[5] + (MARGIN if i.opening != "inside" else 0)
            for i in b.items
            if i.opening != "top"
        ]
        top = max([top, _mm(b.thickness), *tall])
    hooks = _Hooks(material, style.lid_opened_often, clearance) if style.closing == "snaps" else None
    side_hooks: dict[Side, list[float]] = {}
    rooms = [room, room]
    if hooks:
        for b in contents.boards:  # standoffs can stick out below a board, and hooks have to pass them
            for h in b.holes:
                for n, v in enumerate((_mm(b.x) + _mm(h.x), _mm(b.y) + _mm(h.y))):
                    radius = max(5.0, _mm(style.board_screw_hole) + 3) / 2
                    low[n], high[n] = min(low[n], v - radius), max(high[n], v + radius)
        side_hooks = _hooked_sides(contents, hooks, low, high, room)
        rooms[0 if "left" in side_hooks else 1] = max(room, hooks.room)
    inner = [low[0] - rooms[0], low[1] - rooms[1], high[0] + rooms[0], high[1] + rooms[1]]
    board_z = wall + stand
    ceiling = board_z + top + room
    outer = [inner[0] - wall, inner[1] - wall, inner[2] + wall, inner[3] + wall]
    if not hooks and outer[3] - outer[1] < 4 * EAR:
        raise ValidationFailed("the case is too narrow for its corner screws; add clearance")
    ears = (
        []
        if hooks
        else [
            (x, y)
            for x in (outer[0] - EAR + wall / 2, outer[2] + EAR - wall / 2)
            for y in (outer[1] + EAR, outer[3] - EAR)
        ]
    )
    cuts, lid_cuts, posts = [], [], []
    for b in contents.boards:
        bx, by = _mm(b.x), _mm(b.y)
        for i in b.items:
            x0, y0, z0, x1, y1, z1 = _item_box(b, i)
            box = [
                bx + x0 - MARGIN,
                by + y0 - MARGIN,
                board_z + z0 - MARGIN,
                bx + x1 + MARGIN,
                by + y1 + MARGIN,
                board_z + z1 + MARGIN,
            ]
            if i.opening == "left":
                box[0] = outer[0] - 1
            elif i.opening == "right":
                box[3] = outer[2] + 1
            elif i.opening == "front":
                box[1] = outer[1] - 1
            elif i.opening == "back":
                box[4] = outer[3] + 1
            if i.opening in ("left", "right") and any(box[1] < y + EAR and box[4] > y - EAR for _, y in ears):
                raise ValidationFailed(
                    f"the opening for {i.name} on the {i.opening} is too close to a corner screw; "
                    "turn the board, "
                    "move it in y, or add clearance"
                )
            if i.opening == "top":
                lid_cuts.append([box[0], box[1], -1.0, box[3], box[4], wall + 1])
            elif i.opening != "inside":
                cuts.append(box)
        half = (_mm(b.size_x) / 2, _mm(b.size_y) / 2)
        if b.holes:
            posts += [(bx + _mm(h.x), by + _mm(h.y), _mm(style.board_screw_hole)) for h in b.holes]
        else:
            posts += [
                (bx + sx * (half[0] - 2.5), by + sy * (half[1] - 2.5), 0) for sx in (-1, 1) for sy in (-1, 1)
            ]

    def rounded(rows: list) -> list:
        return [[round(float(v), 4) + 0.0 for v in row] for row in rows]

    layout = (
        f"INNER = {rounded([inner])[0]}\nEARS = {rounded(ears)}\n"
        f"CUTS = {rounded(cuts)}\nLID_CUTS = {rounded(lid_cuts)}\nPOSTS = {rounded(posts)}\n"
    )
    # Only what the case really has can be changed later in the 3D tab.
    more_base = "" if hooks else f", ear={EAR}, screw_hole={_mm(style.lid_screw_hole)}"
    more_lid = "" if hooks else f", ear={EAR}, screw_hole={_mm(style.lid_clearance_hole)}"
    base_posts = (
        ""
        if hooks
        else """    for x, y in EARS:
        body += post(x, y, 2 * ear, 0, height)
"""
    )
    base_holes = (
        ""
        if hooks
        else """    for x, y in EARS:
        body -= post(x, y, screw_hole, max(wall, height - 12), height + 1)
"""
    )
    lid_posts = (
        ""
        if hooks
        else """    for x, y in EARS:
        body += post(x, y, 2 * ear, 0, wall)
        body -= post(x, y, screw_hole, -1, wall + 1)
"""
    )
    base = f"""{_HELPERS}{layout}
def build(wall={wall}, height={ceiling:.4f}, standoff={stand}{more_base}):
    x0, y0, x1, y1 = INNER
    body = block([x0 - wall, y0 - wall, 0, x1 + wall, y1 + wall, height])
{base_posts}    body -= block([x0, y0, wall, x1, y1, height + 1])
    for x, y, hole in POSTS:
        body += post(x, y, max(5.0, hole + 3), wall - 0.1, wall + standoff)
        if hole:
            body -= post(x, y, hole, wall, wall + standoff + 1)
    for cut in CUTS:
        body -= block(cut)
{base_holes}    return body
"""
    lid = f"""{_HELPERS}{layout}
def build(wall={wall}{more_lid}):
    x0, y0, x1, y1 = INNER
    body = block([x0 - wall, y0 - wall, 0, x1 + wall, y1 + wall, wall])
{lid_posts}    for cut in LID_CUTS:
        body -= block(cut)
    return body
"""
    scripts, positions = {BASE: base, LID: lid}, {BASE: [0.0, 0.0, 0.0], LID: [0.0, 0.0, ceiling]}
    for b in contents.boards:
        boxes = [
            [
                -_mm(b.size_x) / 2,
                -_mm(b.size_y) / 2,
                0,
                _mm(b.size_x) / 2,
                _mm(b.size_y) / 2,
                _mm(b.thickness),
            ]
        ]
        # Down to the board, so that a raised part is still one solid with it.
        boxes += [[*box[:2], _mm(b.thickness) - 0.01, *box[3:]] for box in (_item_box(b, i) for i in b.items)]
        holes = [[_mm(h.x), _mm(h.y)] for h in b.holes]
        scripts[b.id] = f"""{_HELPERS}BOXES = {rounded(boxes)}
HOLES = {rounded(holes)}

def build(hole={_mm(style.board_screw_hole) + 0.4}):
    body = block(BOXES[0])
    for x, y in HOLES:
        body -= post(x, y, hole, -1, {_mm(b.thickness) + 1})
    for box in BOXES[1:]:
        body += block(box)
    return body
"""
        positions[b.id] = [_mm(b.x), _mm(b.y), board_z]
    ear_room = 0 if hooks else 4 * EAR - wall
    size = [outer[2] - outer[0] + ear_room, outer[3] - outer[1], ceiling + wall]
    joint = _lid_joint(hooks, side_hooks, inner, wall, ceiling) if hooks else None
    return CasePlan(
        scripts=scripts, positions=positions, outside_size=[round(v, 3) for v in size], lid_joint=joint
    )


def _hooked_sides(
    contents: CaseContents, hooks: _Hooks, low: list[float], high: list[float], room: float
) -> dict[Side, list[float]]:
    """Two opposite walls with room for hooks, and where along each. More hooks first, then long walls."""
    options: list[tuple[int, float, dict[Side, list[float]]]] = []
    pairs: tuple[tuple[Side, Side], ...] = (("left", "right"), ("front", "back"))
    for across, pair in enumerate(pairs):
        n = 1 - across  # the direction along these walls
        found: dict[Side, list[float]] = {}
        for side in pair:
            blocked = []
            for b in contents.boards:
                for i in b.items:
                    if i.opening == side:
                        box, at = _item_box(b, i), _mm((b.x, b.y)[n])
                        blocked.append((at + box[n] - MARGIN, at + box[n + 3] + MARGIN))
            found[side] = hooks.places(low[n] - room, high[n] + room, blocked)
        if all(found.values()):
            options.append((sum(map(len, found.values())), high[n] - low[n], found))
    if not options:
        raise ValidationFailed(
            f"no two opposite walls have {2 * hooks.half:.0f} mm free for a hook beside the openings and "
            "corners; move an opening to another side, add clearance, or close the lid with screws"
        )
    return max(options, key=lambda o: (o[0], o[1]))[2]


def _lid_joint(
    hooks: _Hooks, sides: dict[Side, list[float]], inner: list[float], wall: float, ceiling: float
) -> Fastening:
    length = hooks.length(ceiling - wall)
    ways: dict[Side, list[float]] = {
        "left": [-1, 0, 0], "right": [1, 0, 0], "front": [0, -1, 0], "back": [0, 1, 0]
    }  # fmt: skip
    points, toward = [], []
    for side, places in sides.items():
        n = 0 if side in ("left", "right") else 1
        way = ways[side]
        for along in places:
            at = [0.0, 0.0, ceiling]
            at[n] = (inner[n] if way[n] < 0 else inner[n + 2]) - way[n] * (hooks.gap + hooks.t / 2)
            at[1 - n] = along
            points.append(QuantityVec3(value=[round(v, 4) + 0.0 for v in at], unit="mm"))
            toward.append(way)

    def mm(value: float) -> Quantity:
        return Quantity(value=round(value, 4), unit="mm")

    snap = Snap(
        toward=toward, arm_length=mm(length), arm_thickness=mm(hooks.t), width=mm(HOOK_WIDTH),
        catch=mm(hooks.catch), clearance=mm(hooks.gap), opened_often=hooks.often,
    )  # fmt: skip
    return Fastening(id=LID_SNAPS, method="snap_fit", instances=[LID, BASE], points=points, snap=snap)


_HELPERS = """from build123d import Align, Box, Cylinder, Pos

LOW = (Align.MIN, Align.MIN, Align.MIN)

def block(b):
    return Pos(b[0], b[1], b[2]) * Box(b[3] - b[0], b[4] - b[1], b[5] - b[2], align=LOW)

def post(x, y, d, z0, z1):
    return Pos(x, y, z0) * Cylinder(d / 2, z1 - z0, align=(Align.CENTER, Align.CENTER, Align.MIN))

"""


# --- Checks ---------------------------------------------------------------------------------------


def _solid(box: list[float]) -> Shape:
    size = [box[n + 3] - box[n] for n in range(3)]
    return Box(*size, align=(Align.MIN,) * 3).moved(Location(tuple(box[:3])))  # pyright: ignore[reportArgumentType]


def _rod(x: float, y: float, d: float, z0: float, z1: float) -> Shape:
    return Cylinder(d / 2, z1 - z0, align=(Align.CENTER, Align.CENTER, Align.MIN)).moved(Location((x, y, z0)))


def _shared(a: Shape, b: Shape) -> float:
    common = a & b
    return float(sum(s.volume for s in common.solids())) if common else 0.0


def _way_out(box: list[float], side: Side) -> list[float]:
    out = list(box)
    if side == "left":
        out[0], out[3] = box[0] - REACH, box[0]
    elif side == "right":
        out[0], out[3] = box[3], box[3] + REACH
    elif side == "front":
        out[1], out[4] = box[1] - REACH, box[1]
    elif side == "back":
        out[1], out[4] = box[4], box[4] + REACH
    else:
        out[2], out[5] = box[5], box[5] + REACH
    return out


def check_case(
    contents: CaseContents, solids: Mapping[str, Shape], poses: Mapping[str, np.ndarray]
) -> list[SimCheck]:
    """Whether the boards fit, rest on something, can be screwed down and reached, and whether the lid closes.
    `solids` are the case and the lid where they are in the assembly."""
    case = [solids[BASE], solids[LID]]
    checks: list[SimCheck] = []

    def add(name: str, passed: bool, message: str, *refs: str) -> None:
        checks.append(
            SimCheck(name=name, expected=True, actual=passed, passed=passed, message=message,
                     refs=list(refs))
        )  # fmt: skip

    for b in contents.boards:
        at = poses[b.id]
        half = (_mm(b.size_x) / 2, _mm(b.size_y) / 2)
        thick = _mm(b.thickness)
        plate = _solid([-half[0] - ROOM, -half[1] - ROOM, 0, half[0] + ROOM, half[1] + ROOM, thick])
        blocked = ["the board"] if sum(_shared(placed(plate, at), s) for s in case) > 0.01 else []
        for i in b.items:
            x0, y0, z0, x1, y1, z1 = _item_box(b, i)
            bigger = placed(_solid([x0 - ROOM, y0 - ROOM, z0, x1 + ROOM, y1 + ROOM, z1 + ROOM]), at)
            if sum(_shared(bigger, s) for s in case) > 0.01:
                blocked.append(i.name)
        add(
            f"{b.id} fits in the case",
            not blocked,
            f"{', '.join(blocked)} has less than {ROOM} mm of room."
            if blocked
            else f"At least {ROOM} mm of room on all sides.",
            b.id,
        )
        flat = placed(_solid([-half[0], -half[1], 0, half[0], half[1], thick]), at)
        gap = float(flat.distance_to(solids[BASE]))
        add(f"{b.id} rests on the case", gap <= TOUCH, f"It is {gap:.2f} mm above the nearest support.", b.id)
        bad = []
        for h in b.holes:
            x, y = _mm(h.x), _mm(h.y)
            free = _shared(placed(_rod(x, y, 1, -2.5, -0.01), at), solids[BASE]) < 0.01
            held = _shared(placed(_rod(x, y, 6, -1, -0.01), at), solids[BASE]) > 1
            if not (free and held):
                bad.append(f"({x:g}, {y:g})")
        if b.holes:
            text = (
                f"No screw hole with material around it under {', '.join(bad)}."
                if bad
                else "Every mounting hole has a screw hole under it."
            )
            add(f"{b.id} can be screwed down", not bad, text, b.id)
        else:
            text = (
                f"By {b.held_by}." if b.held_by else "It has no mounting holes; say in held_by what holds it."
            )
            add(f"{b.id} is held in place", bool(b.held_by.strip()), text, b.id)
        for i in b.items:
            if i.opening == "inside":
                continue
            way = placed(_solid(_way_out(_item_box(b, i), i.opening)), at)
            free = sum(_shared(way, s) for s in case) <= 0.01
            text = f"Free for {REACH:g} mm outwards." if free else "The case is in the way."
            add(f"{i.name} can be reached from the {i.opening}", free, text, b.id, *i.refs)
    gap = float(solids[BASE].distance_to(solids[LID]))
    overlap = _shared(solids[BASE], solids[LID])
    add(
        "the lid closes",
        gap <= TOUCH and overlap <= 0.01,
        f"{gap:.2f} mm apart, {overlap:.2f} mm^3 of overlap.",
        BASE,
        LID,
    )
    return checks
