"""Circuit boards from the user's circuit: placing, routing, checking and the files for a board maker.

A board follows the circuit that the user sees, which is their draft or the design. Making one changes
neither, so it may happen in any stage, and it is never evidence for a gate.
"""

import io
import json
import zipfile
from collections.abc import Callable
from pathlib import Path
from typing import Annotated, Literal

from forge_core.errors import Conflict, NotFound, ValidationFailed
from forge_core.event_types import BoardChanged
from forge_core.files import write_bytes_atomic, write_text_atomic
from forge_core.schemas import Circuit, Model, NetName, Ref, RelPath, content_hash
from forge_core.store import ProjectStore
from forge_core.units import Current, Duration, Length, Quantity, q
from forge_electronics.board import (
    HEATING,
    MAX_PARTS,
    MAX_SIDE,
    MIN_SIDE,
    RULES,
    SAFE_SOURCE,
    SAFE_VOLTS,
    WIDTH_SOURCE,
    Board,
    BoardHole,
    BoardPart,
    NoFootprint,
    Rotation,
    RulesId,
    Track,
    Via,
    amps,
    choices_of,
    crowded_pads,
    dangerous,
    fingerprint,
    follow,
    missing_parts,
    net_needs,
    nets_of,
    placement_problems,
    shape_of,
    turned,
    turned_box,
    unroute,
)
from forge_electronics.board_kicad import (
    ORIGIN,
    board_text,
    footprint_names,
    make_gerbers,
    print_svg,
    project_settings,
    run_drc,
    write_board,
)
from forge_electronics.board_place import corner_holes, place, place_and_size
from forge_electronics.board_route import route
from forge_electronics.board_verify import CopperReport, MissingLink, compare
from forge_electronics.kicad import ErcReport, export_kicad, value_text
from forge_electronics.sketch import differences
from forge_mechanical.enclosure import BoardHole as CaseHole
from forge_mechanical.enclosure import BoardItem, CaseBoard
from forge_parts import get_part
from pydantic import Field, FiniteFloat

from forge_tools.bench import shown_circuit
from forge_tools.registry import ToolContext, tool

THIN_RUN = 8.0  # mm that a track may be too narrow for its current before Forge complains
NOT_CHECKED = [
    "Forge doesn't check noise, heat, impedance, high voltage, or radio interference (EMC).",
    "Sizes of generic parts, such as capacitors and coils, are typical ones. Compare them with the parts "
    "you have.",
    "Let a person who knows circuit boards look at it before you order it.",
]


def _path(store: ProjectStore) -> Path:
    return store.artifact_path("electronics", "board.json")


def load_board(store: ProjectStore) -> Board | None:
    try:
        return Board.model_validate(json.loads(_path(store).read_text()))
    except FileNotFoundError:
        return None
    except ValueError as exc:
        raise ValidationFailed(
            "the board can't be read: it is damaged, or a newer version of Forge saved it. "
            "board_make with start_over makes a new one"
        ) from exc


def _the_board(store: ProjectStore) -> Board:
    board = load_board(store)
    if board is None:
        raise NotFound("there is no board yet; make one with board_make")
    return board


def _save(store: ProjectStore, board: Board) -> None:
    for p in board.parts:
        p.x, p.y = round(p.x, 4), round(p.y, 4)
    write_text_atomic(_path(store), board.model_dump_json() + "\n")


# --- What the board looks like --------------------------------------------------------------------


class PadShape(Model):
    number: str
    pin: str | None
    net: str | None
    x: float
    y: float
    w: float
    h: float
    round: bool
    drill: float


class PartShape(Model):
    """In mm from the part's origin, before turning."""

    pads: list[PadShape]
    lines: list[list[tuple[float, float]]] = Field(description="Outline")
    dot: tuple[float, float] | None = Field(description="Mark next to pad 1")
    room: list[tuple[float, float, float, float]] = Field(description="Boxes that other parts may not enter")
    labels: list[tuple[float, float, str, bool]] = Field(description="x, y, text, turned by 90 degrees")
    name_at: tuple[float, float]


class PartOnBoard(Model):
    ref: Ref
    name: str
    value: str
    footprint: str
    footprint_name: str
    choices: list[str] = Field(description="Footprints that fit; terminal and header are for wires")
    x: float = Field(description="Of its origin, in mm from the board's top left corner; y points down")
    y: float
    rotation: Rotation = Field(description="Anticlockwise, in degrees")
    fixed: bool = Field(description="Placed by hand, so automatic placement leaves it alone")
    for_wires: bool = Field(description="The part itself isn't on the board, only a place for its wires")
    notes: list[str]
    sources: list[str]
    shape: PartShape | None = Field(description="Only with `drawing`")


class NetOnBoard(Model):
    name: NetName
    kind: str
    current: Quantity | None = Field(description="Worst case; null if Forge can't tell")
    why: str
    set_by_hand: bool
    width: Length = Field(description="Of its tracks, for that current")


class BoardProblem(Model):
    severity: Literal["error", "warning"]
    text: str
    refs: list[Ref] = Field(default_factory=list)


class CheckRow(Model):
    id: Literal["copper", "drc", "schematic"]
    status: Literal["ok", "warning", "problem", "not_checked"]
    text: str
    details: list[str] = Field(default_factory=list)


class BoardOut(Model):
    exists: bool
    from_draft: bool = Field(default=False, description="It follows the user's draft, not the design")
    stale: bool = Field(default=False, description="The circuit has changed since; call board_make")
    changes: list[str] = Field(default_factory=list, description="What changed in the circuit since")
    width: Length | None = None
    height: Length | None = None
    rules: RulesId = "board_maker"
    parts: list[PartOnBoard] = Field(default_factory=list)
    without_footprint: list[NoFootprint] = Field(
        default_factory=list, description="Not on the board, because Forge knows no footprint for them"
    )
    left_out: dict[Ref, str] = Field(default_factory=dict)
    holes: list[BoardHole] = Field(default_factory=list)
    nets: list[NetOnBoard] = Field(default_factory=list)
    ground_pour: bool = True
    routed: bool = False
    connections: int = 0
    missing: list[MissingLink] = Field(default_factory=list, description="Connections without a track")
    via_count: int = 0
    tracks: list[Track] | None = Field(default=None, description="Only with `drawing`")
    vias: list[Via] | None = None
    problems: list[BoardProblem] = Field(default_factory=list)
    checks: list[CheckRow] | None = Field(
        default=None, description="Of the last board_check, if the board hasn't changed since"
    )
    not_checked: list[str] = Field(default_factory=lambda: list(NOT_CHECKED))


def _copper(board: Board) -> CopperReport:
    text = board_text(board, "board")
    return compare(text, board.circuit, ORIGIN, board.left_out, RULES[board.rules].clearance)


def _narrow(board: Board) -> list[BoardProblem]:
    """Tracks that are too narrow for their current over more than the last bit to a pad."""
    needs = net_needs(board)
    out = []
    for net, need in needs.items():
        slim = [t for t in board.tracks if t.net == net and t.width < 0.95 * need.width]
        lengths = [
            (
                sum(
                    ((a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2) ** 0.5
                    for a, b in zip(t.points, t.points[1:], strict=False)
                ),
                t,
            )
            for t in slim
        ]
        if long := [x for x in lengths if x[0] > THIN_RUN]:
            length, track = max(long, key=lambda x: x[0])
            text = (
                f"A track of {net} is {track.width:g} mm wide over {length:.0f} mm, but {need.amps:.2g} A "
                f"needs "
                f"{need.width:g} mm. It can get hot. Make the board larger, or move the parts, and route "
                f"again."
            )
            out.append(BoardProblem(severity="warning", text=text))
    return out


def _problems(board: Board, copper: CopperReport) -> list[BoardProblem]:
    out = [
        BoardProblem(severity="error", text=t[0].upper() + t[1:] + ".", refs=r)
        for t, r in placement_problems(board)
    ]
    out += [
        BoardProblem(
            severity="error",
            text=f"{m.ref} ({m.name}) isn't on the board, because Forge knows no footprint for it. Give "
            f"it a place "
            "for wires, or leave it out.",
            refs=[m.ref],
        )
        for m in missing_parts(board)
    ]  # fmt: skip
    out += [BoardProblem(severity="error", text=f"The copper of {s} touches.") for s in copper.shorts]
    out += [
        BoardProblem(
            severity="error", text=f"The copper of {a or 'a pin'} and {b or 'a pin'} is too close together."
        )
        for a, b in copper.tight
    ]
    if board.routed and copper.missing:
        nets = sorted({m.net for m in copper.missing})
        text = f"{len(copper.missing)} connections have no track, on {', '.join(nets)}."
        out.append(BoardProblem(severity="error", text=text))
    out += _narrow(board)
    for ref in crowded_pads(board):
        text = f"The pads of {ref} are closer together than your way of making the board allows."
        out.append(BoardProblem(severity="warning", text=text, refs=[ref]))
    if board.rules == "home_etching" and board.tracks:
        top = sorted({t.net for t in board.tracks if t.layer == "top"})
        if board.vias or top:
            text = (
                f"Holes in a home-made board aren't plated. Solder a wire through each of the "
                f"{len(board.vias)} vias, "
                f"and solder parts on both sides where a track on top ends at them "
                f"({', '.join(top) or 'none'})."
            )
            out.append(BoardProblem(severity="warning", text=text))
    return out


def _state_hash(board: Board) -> str:
    return content_hash(board.model_dump(mode="json", exclude={"routed"}))


def _describe(store: ProjectStore, board: Board | None, drawing: bool) -> BoardOut:
    shown = shown_circuit(store)
    from_draft = fingerprint(shown) != fingerprint(store.load_circuit())
    if board is None:
        return BoardOut(exists=False, from_draft=from_draft)
    circuit = board.circuit
    stale = fingerprint(shown) != fingerprint(circuit)
    instances = {c.ref: c for c in circuit.components}
    connected = nets_of(circuit)
    parts = []
    for p in board.parts:
        shape, data = shape_of(p), get_part(p.component_id)
        form = None
        if drawing:
            form = PartShape(
                pads=[
                    PadShape(
                        number=a.number, pin=a.pin, net=connected.get((p.ref, a.pin or "")), x=a.x, y=a.y,
                        w=a.w, h=a.h,
                        round=a.shape == "circle", drill=a.drill,
                    )
                    for a in shape.pads
                ],
                lines=shape.drawing,
                dot=shape.dot,
                room=shape.courtyards + shape.keep_clear,
                labels=[(t.x, t.y, t.text, t.upright) for t in shape.labels],
                name_at=shape.name_at,
            )  # fmt: skip
        parts.append(
            PartOnBoard(
                ref=p.ref, name=data.name, value=value_text(instances[p.ref], data), footprint=p.footprint,
                footprint_name=shape.name, choices=choices_of(p.component_id), x=p.x, y=p.y,
                rotation=p.rotation,
                fixed=p.fixed, for_wires=shape.for_wires, notes=shape.notes, sources=shape.sources,
                shape=form,
            )
        )  # fmt: skip
    copper = _copper(board)
    nets = [
        NetOnBoard(
            name=n.net, kind=n.kind, current=amps(n.amps), why=n.why, set_by_hand=n.net in board.currents,
            width=q(round(n.width, 2), "mm"),
        )
        for n in net_needs(board).values()
    ]  # fmt: skip
    return BoardOut(
        exists=True,
        from_draft=from_draft,
        stale=stale,
        changes=differences(circuit, shown) or ["The supplies have changed."] if stale else [],
        width=q(board.width, "mm"),
        height=q(board.height, "mm"),
        rules=board.rules,
        parts=parts,
        without_footprint=missing_parts(board),
        left_out=board.left_out,
        holes=board.holes,
        nets=nets,
        ground_pour=board.ground_pour,
        routed=board.routed,
        connections=copper.connections,
        missing=copper.missing,
        via_count=len(board.vias),
        tracks=board.tracks if drawing else None,
        vias=board.vias if drawing else None,
        problems=_problems(board, copper),
        checks=_last_check(store, board),
    )


def _tell(ctx: ToolContext, what: str) -> None:
    ctx.emit("board.changed", BoardChanged(what=what))


# --- Making and changing --------------------------------------------------------------------------


def _size(value: Quantity | None) -> float | None:
    if value is None:
        return None
    mm = value.m_as("mm")
    if not MIN_SIDE <= mm <= MAX_SIDE:
        raise ValidationFailed(f"the sides of a board must be between {MIN_SIDE:g} and {MAX_SIDE:g} mm")
    return round(mm, 3)


class BoardMakeIn(Model):
    width: Length | None = Field(default=None, description="Left out: as large as the parts need")
    height: Length | None = None
    rules: RulesId | None = Field(
        default=None,
        description="board_maker (default): for ordering. home_etching: wide tracks and gaps, mostly on the "
        "bottom, with few vias",
    )
    mounting_holes: bool | None = Field(
        default=None, description="Four holes for M3 screws in the corners; default true for a new board"
    )
    start_over: bool = Field(default=False, description="Throw the board away and place everything again")


@tool(name="board_make", title="Make circuit board", read_only=True, destructive=False, long_running=True)
def board_make(ctx: ToolContext, inp: BoardMakeIn) -> BoardOut:
    """Make a circuit board (PCB) for the circuit that the user sees, which is their draft or the design: a
    footprint for every part, a board size, and a place for each part. Motors, supplies and other parts
    outside the board get a screw terminal or pin header. If there is a board, it takes over the changes of
    the circuit: parts keep their place, and connections that are the same keep their tracks. It draws no
    tracks; do that with board_route. It refuses voltages above 60 V. A board is no evidence for a gate and
    doesn't change the circuit."""
    store = ctx.project
    circuit = shown_circuit(store)
    if not circuit.components:
        raise ValidationFailed("there is no circuit yet to make a board for")
    if found := dangerous(circuit):
        raise ValidationFailed(
            f"Forge makes no boards for more than {SAFE_VOLTS:g} V, because such a voltage can kill. Buy "
            f"a finished, "
            "tested module for that part of the circuit",
            {"problems": found, "source": SAFE_SOURCE},
        )
    if len(circuit.components) > MAX_PARTS:
        raise ValidationFailed(f"Forge makes boards with {MAX_PARTS} parts at most")
    if (inp.width is None) != (inp.height is None):
        raise ValidationFailed("give both width and height, or neither")
    width, height = _size(inp.width), _size(inp.height)
    with store.lock("board"):
        old = None if inp.start_over else load_board(store)
        # A supply that is only there for the simulation still brings its wires to the board.
        board = old or Board(width=50, height=40, circuit=Circuit())
        before = (board.width, board.height)
        if inp.rules and inp.rules != board.rules:
            unroute(board, [n.name for n in board.circuit.nets])
            board.rules = inp.rules
        change = follow(board, circuit)
        ctx.progress(0.1, "placing the parts")
        if old is None:
            if not board.parts:
                raise ValidationFailed(
                    "Forge knows no footprint for any part of this circuit",
                    {"problems": [f"{m.ref}: {m.name}" for m in change.missing]},
                )
            holes = inp.mounting_holes is not False
            if width and height:
                board.width, board.height = width, height
                board.holes = corner_holes(width, height) if holes else []
                place(board, check=ctx.check_cancelled)
            else:
                place_and_size(board, holes, ctx.check_cancelled)
        else:
            if width and height and (width, height) != before:
                _resize(board, width, height)
            if inp.mounting_holes is not None:
                board.holes = corner_holes(board.width, board.height) if inp.mounting_holes else []
            if change.new:
                for growth in range(6):
                    if place(board, only=change.new, check=ctx.check_cancelled) or width:
                        break
                    if growth < 5 and board.width + 5 <= MAX_SIDE:
                        _resize(board, board.width + 5, board.height)
        _clear_way(board)
        _save(store, board)
    _tell(ctx, "made" if old is None else "updated")
    return _describe(store, board, False)


def _resize(board: Board, width: float, height: float) -> None:
    # Holes in the corners stay in the corners.
    if board.holes == corner_holes(board.width, board.height):
        board.holes = corner_holes(width, height)
    board.width, board.height = width, height


def _clear_way(board: Board) -> None:
    """Take away the tracks that parts, holes or the edge of the board are now in the way of."""
    rules = RULES[board.rules]
    bad: set[str] = set()
    for t in board.tracks:
        rim = rules.edge + t.width / 2 - 1e-3
        for x, y in t.points:
            if not (rim <= x <= board.width - rim and rim <= y <= board.height - rim):
                bad.add(t.net)
            for h in board.holes:
                if ((x - h.x) ** 2 + (y - h.y) ** 2) ** 0.5 < h.diameter / 2 + rules.clearance + t.width / 2:
                    bad.add(t.net)
    copper = _copper(board)
    drawn = {t.net for t in board.tracks}
    for pair in copper.tight:
        bad |= set(pair) & drawn
    for names in copper.shorts:
        bad |= set(names.split(" and ")) & drawn
    if bad:
        unroute(board, bad)


class MovePart(Model):
    op: Literal["move"]
    ref: Ref
    x: Length = Field(description="Of the part's origin, from the left edge of the board")
    y: Length = Field(description="From the top edge, downwards")


class TurnPart(Model):
    op: Literal["turn"]
    ref: Ref
    rotation: Rotation = Field(description="Anticlockwise, in degrees")


class SetFootprint(Model):
    op: Literal["footprint"]
    ref: Ref
    footprint: str = Field(description="One of the part's `choices`")


class SetSize(Model):
    op: Literal["size"]
    width: Length
    height: Length


class HoleAt(Model):
    x: Length
    y: Length
    diameter: Length = Quantity(value=3.2, unit="mm")


class SetHoles(Model):
    op: Literal["holes"]
    holes: Annotated[list[HoleAt], Field(max_length=20)] = Field(description="All mounting holes")


class LeaveOut(Model):
    op: Literal["leave_out"]
    ref: Ref
    reason: Annotated[str, Field(min_length=3)] = Field(description="Why it isn't on the board")


class PutOn(Model):
    op: Literal["put_on"]
    ref: Ref
    footprint: str | None = Field(default=None, description="One of its choices; default: the usual one")


class SetCurrent(Model):
    op: Literal["current"]
    net: NetName
    current: Current | None = Field(description="What flows here at most; null for Forge's estimate")


class SetPour(Model):
    op: Literal["ground_pour"]
    on: bool


class Loosen(Model):
    op: Literal["loosen"]
    refs: list[Ref] = Field(description="Parts that automatic placement may move again")


BoardOperation = Annotated[
    MovePart
    | TurnPart
    | SetFootprint
    | SetSize
    | SetHoles
    | LeaveOut
    | PutOn
    | SetCurrent
    | SetPour
    | Loosen,
    Field(discriminator="op"),
]


class BoardEditIn(Model):
    operations: Annotated[list[BoardOperation], Field(min_length=1, max_length=100)]
    drawing: bool = Field(default=False, description="Also return pads, tracks and outlines")


def _nets_at(board: Board, ref: str) -> set[str]:
    return {n.name for n in board.circuit.nets if any(p.ref == ref for p in n.pins)}


def _placed(board: Board, ref: str) -> BoardPart:
    part = board.part(ref)
    if part is None:
        raise NotFound(f"{ref} isn't on the board", {"known": [p.ref for p in board.parts]})
    return part


def _check_choice(ref: str, component_id: str, footprint: str) -> None:
    if footprint not in (choices := choices_of(component_id)):
        raise ValidationFailed(f"footprint {footprint!r} doesn't fit {ref}", {"choices": choices})


def _change(board: Board, op: BoardOperation) -> None:
    match op:
        case MovePart() | TurnPart():
            part = _placed(board, op.ref)
            if isinstance(op, MovePart):
                x, y = op.x.m_as("mm"), op.y.m_as("mm")
                if not (-20 <= x <= board.width + 20 and -20 <= y <= board.height + 20):
                    raise ValidationFailed(f"{op.ref} would be far outside the board")
                part.x, part.y = round(x, 4), round(y, 4)
            else:
                part.rotation = op.rotation
            part.fixed = True
            unroute(board, _nets_at(board, op.ref))
        case SetFootprint():
            part = _placed(board, op.ref)
            _check_choice(op.ref, part.component_id, op.footprint)
            part.footprint = op.footprint
            unroute(board, _nets_at(board, op.ref))
        case SetSize():
            width, height = _size(op.width), _size(op.height)
            assert width and height
            _resize(board, width, height)
        case SetHoles():
            holes = []
            for h in op.holes:
                d = h.diameter.m_as("mm")
                if not 0.5 <= d <= 20:
                    raise ValidationFailed("a mounting hole must be between 0.5 and 20 mm wide")
                holes.append(BoardHole(x=h.x.m_as("mm"), y=h.y.m_as("mm"), diameter=d))
            board.holes = holes
        case LeaveOut():
            if not any(c.ref == op.ref for c in board.circuit.components):
                raise NotFound(f"{op.ref} isn't in the circuit")
            unroute(board, _nets_at(board, op.ref))
            board.parts = [p for p in board.parts if p.ref != op.ref]
            board.left_out[op.ref] = op.reason
        case PutOn():
            _put_on(board, op.ref, op.footprint)
        case SetCurrent():
            if not any(n.name == op.net for n in board.circuit.nets):
                raise NotFound(f"no net {op.net!r}", {"known": [n.name for n in board.circuit.nets]})
            board.currents.pop(op.net, None)
            if op.current is not None:
                if not 0 < op.current.m_as("A") <= 30:
                    raise ValidationFailed("the current must be more than 0 and at most 30 A")
                board.currents[op.net] = op.current.m_as("A")
            unroute(board, [op.net])
        case SetPour():
            board.ground_pour = op.on
        case Loosen():
            for ref in op.refs:
                _placed(board, ref).fixed = False


def _put_on(board: Board, ref: str, footprint: str | None) -> None:
    component = next((c for c in board.circuit.components if c.ref == ref), None)
    if component is None:
        raise NotFound(f"{ref} isn't in the circuit")
    if board.part(ref):
        raise Conflict(f"{ref} is on the board already")
    choices = choices_of(component.component_id)
    if not choices:
        raise ValidationFailed(f"Forge has no footprint for {ref}, and it has too many pins for a terminal")
    chosen = footprint or choices[0]
    _check_choice(ref, component.component_id, chosen)
    board.left_out.pop(ref, None)
    board.parts.append(BoardPart(ref=ref, component_id=component.component_id, footprint=chosen, x=0, y=0))
    unroute(board, _nets_at(board, ref))
    place(board, only=[ref], tries=1)


@tool(name="board_edit", title="Change circuit board", read_only=True, destructive=False, recorded=False)
def board_edit(ctx: ToolContext, inp: BoardEditIn) -> BoardOut:
    """Change the board by hand: move and turn parts, choose another footprint, set the size, mounting holes
    or the current of a net, leave a part out or put it on. Moved parts stay where they are when parts are
    placed automatically later. Tracks that no longer fit are removed, so route again afterwards. All
    operations of a call succeed, or none does."""
    store = ctx.project
    with store.lock("board"):
        board = _the_board(store)
        for op in inp.operations:
            _change(board, op)
        _clear_way(board)
        _save(store, board)
    if ctx.actor != "user":  # the user's own page already knows
        _tell(ctx, "changed")
    return _describe(store, board, inp.drawing)


class BoardArrangeIn(Model):
    everything: bool = Field(default=False, description="Also the parts that were placed by hand")


@tool(
    name="board_arrange",
    title="Place parts on the board",
    read_only=True,
    destructive=False,
    long_running=True,
)
def board_arrange(ctx: ToolContext, inp: BoardArrangeIn) -> BoardOut:
    """Place the parts again within the board's size: connectors at the edge, decoupling capacitors next to
    their chip, short connections. Parts that were moved by hand stay. All tracks are removed."""
    store = ctx.project
    with store.lock("board"):
        board = _the_board(store)
        free = [p.ref for p in board.parts if inp.everything or not p.fixed]
        if not free:
            raise ValidationFailed("every part was placed by hand; use `everything`, or loosen some")
        for p in board.parts:
            p.fixed = p.fixed and not inp.everything
        ctx.progress(0.1, "placing the parts")
        place(board, only=free, check=ctx.check_cancelled)
        unroute(board, [n.name for n in board.circuit.nets])
        _save(store, board)
    _tell(ctx, "arranged")
    return _describe(store, board, False)


class BoardGetIn(Model):
    drawing: bool = Field(
        default=False,
        description="Also pads, tracks and outlines, which is a lot of data; for drawing the board",
    )


@tool(name="board_get", title="Get circuit board", read_only=True, destructive=False, recorded=False)
def board_get(ctx: ToolContext, inp: BoardGetIn) -> BoardOut:
    """The circuit board as it is now: size, parts with their places and footprints, the current and track
    width of every net, connections without a track, and problems. `stale` says that the circuit has changed
    since the board was made."""
    return _describe(ctx.project, load_board(ctx.project), inp.drawing)


# --- Routing --------------------------------------------------------------------------------------


class BoardRouteIn(Model):
    seconds: Duration = Field(
        default=Quantity(value=60, unit="s"), description="Time it may take, 5 to 300 s"
    )
    only_missing: bool = Field(default=False, description="Keep the tracks of nets that are finished")


class BoardRouteOut(Model):
    complete: bool = Field(description="Every connection of the circuit has a track")
    connections: int
    missing: list[MissingLink] = Field(description="Connections that couldn't be made")
    vias: int
    problems: list[BoardProblem]
    stopped: str = Field(description="Why it ended early, or empty")
    notes: list[str]


def _stop_file(store: ProjectStore) -> Path:
    return store.root / ".forge" / "board-stop"


@tool(name="board_route", title="Route circuit board", read_only=True, destructive=False, long_running=True)
def board_route(ctx: ToolContext, inp: BoardRouteIn) -> BoardRouteOut:
    """Draw the copper tracks on both sides of the board, with vias where they change sides. Tracks get the
    width that their current needs (IPC-2221, 10 degrees C warmer, 35 um copper); near a pad they can be
    narrower. Free area becomes ground. It reports every connection that it couldn't make: then use a larger
    board, or move parts, and route again. Afterwards run board_check."""
    seconds = inp.seconds.m_as("s")
    if not 5 <= seconds <= 300:
        raise ValidationFailed("the time must be between 5 and 300 s")
    store = ctx.project
    with store.lock("board"):
        board = _the_board(store)
        before = _state_hash(board)
    if missing := missing_parts(board):
        raise ValidationFailed(
            "some parts have no place on the board yet; put them on or leave them out with board_edit",
            {"problems": [f"{m.ref}: {m.name}" for m in missing]},
        )
    if bad := placement_problems(board):
        raise ValidationFailed("the parts don't fit like this", {"problems": [t for t, _ in bad]})
    keep: set[str] = set()
    if inp.only_missing:
        copper = _copper(board)
        open_nets = {m.net for m in copper.missing}
        keep = {t.net for t in board.tracks} - open_nets
    flag = _stop_file(store)
    flag.unlink(missing_ok=True)  # an old request

    def stopped() -> bool:
        ctx.check_cancelled()
        return flag.exists()

    result = route(
        board, keep=keep, seconds=seconds, stopped=stopped,
        progress=lambda f, text: ctx.progress(f, text, record=False),
    )  # fmt: skip
    with store.lock("board"):
        now = load_board(store)
        if now is None or _state_hash(now) != before:
            raise Conflict("the board was changed while the tracks were drawn; route it again")
        _save(store, board)
    _tell(ctx, "routed")
    copper = _copper(board)
    notes = [
        f"Track widths: IPC-2221 for {HEATING:g} degrees C and 35 um copper ({WIDTH_SOURCE}). It's a rule "
        f"of thumb.",
    ]
    if board.ground_pour and any(
        m.net in {n.name for n in board.circuit.nets if n.kind == "ground"} for m in copper.missing
    ):
        notes.append("The ground area may join ground pads that have no track; board_check finds out.")
    return BoardRouteOut(
        complete=not copper.missing,
        connections=copper.connections,
        missing=copper.missing,
        vias=len(board.vias),
        problems=_problems(board, copper),
        stopped=result.stopped,
        notes=notes,
    )


class BoardStopOut(Model):
    asked: bool


class NoArgs(Model):
    """No arguments."""


@tool(name="board_stop", title="Stop routing", read_only=True, destructive=False, recorded=False)
def board_stop(ctx: ToolContext, inp: NoArgs) -> BoardStopOut:
    """Stop a board_route that is running. It keeps the tracks that are finished."""
    flag = _stop_file(ctx.project)
    flag.parent.mkdir(exist_ok=True)
    flag.touch()
    return BoardStopOut(asked=True)


# --- Checking -------------------------------------------------------------------------------------


class BoardCheckOut(Model):
    ok: bool = Field(description="Everything was checked, and there are no problems")
    checks: list[CheckRow]
    problems: list[BoardProblem]
    stale: bool
    not_checked: list[str] = NOT_CHECKED


class _SavedCheck(Model):
    board: str
    checks: list[CheckRow]


def _check_path(store: ProjectStore) -> Path:
    return store.artifact_path("electronics", "board-check.json")


def _last_check(store: ProjectStore, board: Board) -> list[CheckRow] | None:
    try:
        saved = _SavedCheck.model_validate_json(_check_path(store).read_text())
    except (FileNotFoundError, ValueError):
        return None
    return saved.checks if saved.board == _state_hash(board) else None


PARITY = {
    "net_conflict", "missing_footprint", "extra_footprint", "duplicate_footprints",
    "footprint_symbol_mismatch",
    "footprint_symbol_field_mismatch",
}  # fmt: skip
_WORDS = {
    "unconnected_items": "These two aren't connected",
    "clearance": "Copper too close together",
    "copper_edge_clearance": "Copper too close to the edge",
    "courtyards_overlap": "Two parts are in each other's way",
    "shorting_items": "Two nets touch",
    "tracks_crossing": "Two tracks cross",
    "hole_to_hole": "Two holes are too close together",
    "hole_clearance": "Copper too close to a hole",
    "track_width": "A track is too narrow",
    "starved_thermal": "A ground pad has little contact with the ground area",
    "silk_overlap": "Printed text over other print",
    "silk_over_copper": "Printed text over copper, where it can't be printed",
    "silk_edge_clearance": "Printed text over the edge of the board",
    "solder_mask_bridge": "No solder mask between two pads, so solder can join them",
    "net_conflict": "A pad has another net than in the circuit",
}


def _rows(report: ErcReport) -> list[CheckRow]:
    if not report.ran:
        text = f"{report.reason[0].upper()}{report.reason[1:]}, so KiCad's design rules check didn't run."
        return [CheckRow(id="drc", status="not_checked", text=text),
                CheckRow(id="schematic", status="not_checked", text="KiCad didn't compare the board with "
                "the circuit.")]  # fmt: skip

    def row(id: Literal["drc", "schematic"], found: list[int], good: str) -> CheckRow:
        items = [report.violations[n] for n in found]
        errors = sum(v.severity == "error" for v in items)
        details = [
            f"{_WORDS.get(v.type, v.description)}: {'; '.join(v.items[:3])}" if v.items else v.description
            for v in sorted(items, key=lambda v: v.severity)
        ]
        if not items:
            return CheckRow(id=id, status="ok", text=good)
        text = f"KiCad found {errors} errors and {len(items) - errors} warnings."
        return CheckRow(id=id, status="problem" if errors else "warning", text=text, details=details[:40])

    parity = [n for n, v in enumerate(report.violations) if v.type in PARITY]
    rest = [n for n in range(len(report.violations)) if n not in parity]
    return [
        row("drc", rest, "KiCad's design rules check found nothing."),
        row(
            "schematic",
            parity,
            "KiCad found the same parts and connections on the board as in the schematic.",
        ),
    ]


def _write_project(store: ProjectStore, board: Board, folder: Path) -> Path:
    """A KiCad project with schematic and board. Returns the board file."""
    export_kicad(board.circuit, folder, store.id, footprint_names(board), project_settings(board))
    return write_board(board, folder, store.id)[0]


def _check(store: ProjectStore, board: Board) -> tuple[list[CheckRow], Path]:
    folder = store.artifact_path("electronics", "board", "x").parent
    pcb = _write_project(store, board, folder)
    # The file as it was written, before KiCad touches it.
    copper = compare(pcb.read_text(), board.circuit, ORIGIN, board.left_out, RULES[board.rules].clearance)
    if copper.shorts or copper.missing or copper.tight:
        parts = (
            [f"{len(copper.missing)} of {copper.connections} connections are missing"]
            if copper.missing
            else []
        )
        parts += [f"{len(copper.shorts)} nets touch that shouldn't"] if copper.shorts else []
        parts += [f"{len(copper.tight)} pairs of nets are too close"] if copper.tight else []
        details = [f"{m.net}: {m.a.ref}.{m.a.pin} to {m.b.ref}.{m.b.pin}" for m in copper.missing]
        details += [f"{s} touch" for s in copper.shorts]
        row = CheckRow(id="copper", status="problem", text=", ".join(parts) + ".", details=details)
    else:
        text = f"All {copper.connections} connections of the circuit are on the board, and no others."
        if copper.smallest_gap is not None:
            text += f" The smallest gap is {copper.smallest_gap:g} mm."
        row = CheckRow(id="copper", status="ok", text=text)
    checks = [row, *_rows(run_drc(pcb))]
    saved = _SavedCheck(board=_state_hash(board), checks=checks)
    write_text_atomic(_check_path(store), saved.model_dump_json() + "\n")
    return checks, pcb


@tool(name="board_check", title="Check circuit board", read_only=True, destructive=False, long_running=True)
def board_check(ctx: ToolContext, inp: NoArgs) -> BoardCheckOut:
    """Check the board as it is now in two ways. Forge reads the finished file, follows the copper, and
    compares what it connects with the circuit. KiCad, if it is installed, runs its design rules check with
    the limits of the chosen way of making the board, and compares the board with the schematic. The result is
    no evidence for a gate. Noise, heat, impedance, high voltage and radio interference aren't checked, so a
    person should look at the board before it is ordered."""
    store = ctx.project
    board = _the_board(store)
    ctx.progress(0.2, "checking the board")
    checks, _ = _check(store, board)
    ctx.check_cancelled()
    _tell(ctx, "checked")
    state = _describe(store, board, False)
    ok = all(c.status == "ok" for c in checks) and not any(p.severity == "error" for p in state.problems)
    return BoardCheckOut(ok=ok, checks=checks, problems=state.problems, stale=state.stale)


# --- Files ----------------------------------------------------------------------------------------


class BoardExportIn(Model):
    kind: Literal["board_maker", "print"] = Field(
        description="board_maker: a ZIP with Gerber and drill files to upload. print: drawings at 1:1 as "
        "SVG, for "
        "etching at home and for soldering"
    )
    even_with_problems: bool = Field(
        default=False, description="Make the files although the checks found problems"
    )


class BoardExportOut(Model):
    path: RelPath = Field(description="The ZIP file")
    files: list[str]
    checks: list[CheckRow]
    notes: list[str]


def _zip(files: dict[str, bytes]) -> bytes:
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, content in sorted(files.items()):
            archive.writestr(name, content)
    return data.getvalue()


def _prints(board: Board) -> dict[str, bytes]:
    return {
        f"{name}.svg": print_svg(board, side).encode()
        for name, side in (
            ("copper-bottom", "bottom"),
            ("copper-top-mirrored", "top"),
            ("parts-from-above", "parts"),
        )
    }


def _gerbers(store: ProjectStore, pcb: Path, check: Callable[[], None]) -> tuple[dict[str, bytes], str]:
    folder = store.artifact_path("electronics", "board", "gerbers", "x").parent
    for old in folder.iterdir():
        old.unlink()
    why = make_gerbers(pcb, folder, check)
    return ({} if why else {p.name: p.read_bytes() for p in folder.iterdir() if p.is_file()}), why


@tool(name="board_export", title="Export circuit board", read_only=True, destructive=False, long_running=True)
def board_export(ctx: ToolContext, inp: BoardExportIn) -> BoardExportOut:
    """Write the files to have the board made: a ZIP with Gerber and drill files for a board maker, which
    needs KiCad, or drawings to print at real size. It checks the board first and refuses if something is
    wrong, unless `even_with_problems` is set. It orders and uploads nothing: that is for the user, after
    somebody has looked at the board."""
    store = ctx.project
    board = _the_board(store)
    ctx.progress(0.1, "checking the board")
    checks, pcb = _check(store, board)
    state = _describe(store, board, False)
    problems = [p.text for p in state.problems if p.severity == "error"]
    problems += [f"{c.text} {' '.join(c.details[:5])}".strip() for c in checks if c.status == "problem"]
    if state.stale:
        problems.append("The circuit has changed since the board was made.")
    if problems and not inp.even_with_problems:
        raise ValidationFailed("the board isn't ready", {"problems": problems})
    notes = [*(f"Not solved: {p}" for p in problems), *NOT_CHECKED]
    ctx.progress(0.5, "writing the files")
    if inp.kind == "print":
        files = _prints(board)
        notes.insert(0, "Print at 100 %, and measure the 50 mm line. The ground area isn't in the drawings.")
    else:
        files, why = _gerbers(store, pcb, ctx.check_cancelled)
        if why:
            raise ValidationFailed(f"{why}, and Forge needs KiCad to write Gerber files")
        size = f"{board.width:g} x {board.height:g} mm"
        notes.insert(0, f"Order it as: 2 layers, {size}, 1.6 mm thick, 1 oz copper.")
    target = ctx.artifact_path(
        "outputs", f"{store.id}-{'gerbers' if inp.kind == 'board_maker' else 'board-print'}.zip"
    )
    write_bytes_atomic(target, _zip(files))
    return BoardExportOut(path=store.relative(target), files=sorted(files), checks=checks, notes=notes)


def board_for(store: ProjectStore, circuit: Circuit) -> Board | None:
    """The project's board, if it belongs to exactly this circuit."""
    board = load_board(store)
    return board if board and fingerprint(board.circuit) == fingerprint(circuit) else None


def export_project(store: ProjectStore, circuit: Circuit, folder: Path) -> tuple[list[Path], str]:
    """KiCad's files for a circuit, with its board if there is one. Also says why the board is missing."""
    board = board_for(store, circuit)
    if board is None:
        why = (
            ""
            if load_board(store) is None
            else "The board isn't in the KiCad project: the circuit has changed."
        )
        return export_kicad(circuit, folder, store.id), why
    files = export_kicad(circuit, folder, store.id, footprint_names(board), project_settings(board))
    return [*files, *write_board(board, folder, store.id)], ""


def board_files(ctx: ToolContext, circuit: Circuit) -> tuple[dict[str, bytes], list[str]]:
    """Everything about the board for the project's ZIP, and what is wrong or missing."""
    store = ctx.project
    board = board_for(store, circuit)
    if board is None:
        return {}, ["There is no circuit board." if load_board(store) is None else
                    "No board files: the circuit has changed since the board was made."]  # fmt: skip
    checks, pcb = _check(store, board)
    files = {f"print/{name}": data for name, data in _prints(board).items()}
    notes = [f"Circuit board: {c.text}" for c in checks if c.status != "ok"]
    gerbers, why = _gerbers(store, pcb, ctx.check_cancelled)
    if why:
        notes.append(f"No Gerber files: {why}.")
    else:
        files["gerbers.zip"] = _zip(gerbers)
    return files, notes


# --- A case for the board -------------------------------------------------------------------------


class PartHeight(Model):
    ref: Ref
    height: Length = Field(description="Above the board, as measured or read in a drawing")


class BoardCaseIn(Model):
    heights: list[PartHeight] = Field(
        default_factory=list, description="Of the parts that have to be in the case"
    )


class BoardCaseOut(Model):
    board: CaseBoard | None = Field(
        description="For `contents.boards` of case_create; null until heights are known"
    )
    needs_height: list[Ref] = Field(
        description="Parts whose height you have to give: ask the user to measure"
    )
    notes: list[str]


@tool(name="board_describe_case", title="Describe board for a case", read_only=True, destructive=False)
def board_describe_case(ctx: ToolContext, inp: BoardCaseIn) -> BoardCaseOut:
    """Describe the project's circuit board for case_create: its size, mounting holes, and the places of its
    connectors, switches, knobs, LEDs and modules. Footprints don't say how high a part is, so give the
    heights that `needs_height` lists. Look at the openings: a guess is made from where a part stands."""
    board = _the_board(ctx.project)
    heights = {h.ref: h.height for h in inp.heights}
    items: list[BoardItem] = []
    unknown: list[str] = []
    middle = (board.width / 2, board.height / 2)

    def mm(value: FiniteFloat) -> Quantity:
        return q(round(value, 3), "mm")

    for part in board.parts:
        data, shape = get_part(part.component_id), shape_of(part)
        light = "LED" in data.name.split()
        if not (
            shape.leaves_board
            or light
            or data.category in ("switch", "mcu", "driver")
            or "potentiometer" in part.component_id
        ):
            continue
        if part.ref not in heights:
            unknown.append(part.ref)
            continue
        box = turned_box(shape.body, part.rotation)
        x0, y0, x1, y1 = (box[0] + part.x, box[1] + part.y, box[2] + part.x, box[3] + part.y)
        opening: Literal["left", "right", "front", "back", "top", "inside"] = "top"
        if data.category in ("mcu", "driver"):
            opening = "inside"
        elif shape.leaves_board:
            # Its front is at the bottom of its drawing. The case counts y upwards.
            dx, dy = turned(0, 1, part.rotation)
            opening = "right" if dx > 0.5 else "left" if dx < -0.5 else "front" if dy > 0.5 else "back"
        items.append(
            BoardItem(
                name=part.ref.lower(), refs=[part.ref], x=mm((x0 + x1) / 2 - middle[0]),
                y=mm(middle[1] - (y0 + y1) / 2), size_x=mm(x1 - x0), size_y=mm(y1 - y0),
                height=heights[part.ref],
                opening=opening,
            )
        )  # fmt: skip
    if stray := sorted(heights.keys() - {p.ref for p in board.parts}):
        raise NotFound(f"not on the board: {', '.join(stray)}")
    if unknown:
        return BoardCaseOut(
            board=None, needs_height=unknown, notes=["Heights are missing. Never guess them."]
        )
    result = CaseBoard(
        id="main-board",
        source="the circuit board made in Forge, with heights given by the user or read in drawings",
        size_x=mm(board.width),
        size_y=mm(board.height),
        holes=[CaseHole(x=mm(h.x - middle[0]), y=mm(middle[1] - h.y)) for h in board.holes],
        items=items,
    )
    notes = [
        "The USB socket of a microcontroller board isn't an opening yet; add one if it must be reachable.",
        "Parts that aren't listed must be lower than the ones that are.",
    ]
    if not board.holes:
        notes.append("The board has no mounting holes, so set held_by.")
    return BoardCaseOut(board=result, needs_height=[], notes=notes)
