"""Printed cases for circuits: a box with standoffs and openings, a flat lid, and checks that everything fits.

What is inside is described in mm by whoever measured it: boards as plates with boxes on top. The checks look
only at the solids and these descriptions, so they also hold for a case that was changed or drawn by hand.
"""

from collections.abc import Mapping
from typing import Annotated, Literal, Self

import numpy as np
from build123d import Align, Box, Cylinder, Location
from build123d.topology import Shape
from forge_core.errors import ValidationFailed
from forge_core.schemas import Id, Model, SimCheck
from forge_core.units import Length, Quantity
from pydantic import Field, model_validator

from forge_mechanical.geometry import placed

ROOM = 0.3  # mm that has to stay free around everything inside; prints and boards are never exact
MARGIN = 0.5  # mm that an opening is wider than its part, on every side
EAR = 4.0  # mm, radius of the screw posts at the corners
REACH = 30.0  # mm outside the case that a plug or finger needs free
TOUCH = 0.05  # mm
BASE, LID = "case-base", "case-lid"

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


class CasePlan(Model):
    """The solids to make, as scripts, and where to put them (mm)."""

    scripts: dict[Id, str]
    positions: dict[Id, list[float]]
    outside_size: list[float]


def _item_box(b: CaseBoard, i: BoardItem) -> list[float]:
    """x0, y0, z0, x1, y1, z1 with the board's centre at x = y = 0 and its underside at z = 0."""
    x, y, dx, dy = _mm(i.x), _mm(i.y), _mm(i.size_x) / 2, _mm(i.size_y) / 2
    z = _mm(b.thickness) + _mm(i.raised)
    return [x - dx, y - dy, z, x + dx, y + dy, z + _mm(i.height)]


def plan_case(contents: CaseContents, style: CaseStyle) -> CasePlan:
    """Lay out a case around the boards. Raises if something can't work, and says what to change."""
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
    inner = [low[0] - room, low[1] - room, high[0] + room, high[1] + room]
    board_z = wall + stand
    ceiling = board_z + top + room
    outer = [inner[0] - wall, inner[1] - wall, inner[2] + wall, inner[3] + wall]
    if outer[3] - outer[1] < 4 * EAR:
        raise ValidationFailed("the case is too narrow for its corner screws; add clearance")
    ears = [
        (x, y)
        for x in (outer[0] - EAR + wall / 2, outer[2] + EAR - wall / 2)
        for y in (outer[1] + EAR, outer[3] - EAR)
    ]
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
    pilot = _mm(style.lid_screw_hole)
    base = f"""{_HELPERS}{layout}
def build(wall={wall}, height={ceiling:.4f}, standoff={stand}, ear={EAR}, screw_hole={pilot}):
    x0, y0, x1, y1 = INNER
    body = block([x0 - wall, y0 - wall, 0, x1 + wall, y1 + wall, height])
    for x, y in EARS:
        body += post(x, y, 2 * ear, 0, height)
    body -= block([x0, y0, wall, x1, y1, height + 1])
    for x, y, hole in POSTS:
        body += post(x, y, max(5.0, hole + 3), wall - 0.1, wall + standoff)
        if hole:
            body -= post(x, y, hole, wall, wall + standoff + 1)
    for cut in CUTS:
        body -= block(cut)
    for x, y in EARS:
        body -= post(x, y, screw_hole, max(wall, height - 12), height + 1)
    return body
"""
    lid = f"""{_HELPERS}{layout}
def build(wall={wall}, ear={EAR}, screw_hole={_mm(style.lid_clearance_hole)}):
    x0, y0, x1, y1 = INNER
    body = block([x0 - wall, y0 - wall, 0, x1 + wall, y1 + wall, wall])
    for x, y in EARS:
        body += post(x, y, 2 * ear, 0, wall)
        body -= post(x, y, screw_hole, -1, wall + 1)
    for cut in LID_CUTS:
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
    size = [outer[2] - outer[0] + 4 * EAR - 2 * (wall / 2), outer[3] - outer[1], ceiling + wall]
    return CasePlan(scripts=scripts, positions=positions, outside_size=[round(v, 3) for v in size])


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
