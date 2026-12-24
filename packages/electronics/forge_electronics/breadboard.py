"""Solderless breadboards: their holes and strips, and how each part sits on one.

Positions are in steps of 2.54 mm, the distance between two holes. x points right along the columns, which are
numbered from the left, and y points up, from row a over the gap in the middle to row j. A second board lies
below the first one.
"""

import math
import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from functools import cached_property
from typing import Literal, NamedTuple

from forge_core.schemas import Circuit, ComponentInstance, Id, Model, NetName, Ref
from forge_core.units import Quantity
from forge_parts import get_part
from forge_parts.footprints import (
    Box,
    Footprint,
    beside_breadboard,
    get_footprint,
    row_module,
)
from pydantic import Field

from forge_electronics.board import default_footprint
from forge_electronics.circuit import param, quantity

PITCH = 2.54  # mm
ROWS = "abcdefghij"
# The gap in the middle is as wide as an ordinary chip: 7.62 mm from row e to row f.
ROW_Y = {row: float(n if n < 5 else n + 2) for n, row in enumerate(ROWS)}
RAIL_Y = {"-a": -2.6, "+a": -3.6, "+j": 13.6, "-j": 14.6}
BOARD_STEP = 26.0  # from one board to the next one below it

SAFE_AMPS = 1.0
AMPS_SOURCE = (
    "https://forum.digikey.com/t/breadboard-current-limitations-with-terminal-block-alternatives/38009"
)
BOARD_SOURCE = "https://www.busboard.com/documents/datasheets/BPS-DAT-%28BB830%29-Datasheet.pdf"
MOST_AMPS = 2.0  # the rating of a good board in BOARD_SOURCE; it also gives 36 V and legs of 0.4 to 0.7 mm
SAFE_VOLTS = 30.0
THICK = 1.0  # mm: holes that footprints have for legs that are a tight fit in a breadboard
TOO_THICK = 1.25  # mm: holes that footprints have for legs that don't fit

BoardSize = Literal["half", "full"]
Rail = Literal["-a", "+a", "+j", "-j"]
RAILS: tuple[Rail, ...] = ("-a", "+a", "+j", "-j")
COLUMNS: dict[BoardSize, int] = {"half": 30, "full": 63}
HOLES: dict[BoardSize, int] = {"half": 400, "full": 830}

WireColor = Literal[
    "black", "red", "orange", "yellow", "green", "blue", "white", "purple", "grey", "brown"
]  # fmt: skip
Form = Literal[
    "chip", "module", "row_module", "resistor", "diode", "disc", "can", "led", "button", "transistor",
    "power_transistor", "trimmer", "thermistor", "photocell", "buzzer", "tilt", "rgb_led", "ir_receiver",
    "slide_switch", "digit", "upright",
]  # fmt: skip


class Hole(NamedTuple):
    board: int  # from 1
    row: str  # a to j, or one of RAILS
    column: int

    @property
    def is_rail(self) -> bool:
        return len(self.row) == 2

    @property
    def name(self) -> str:
        if self.is_rail:
            return f"{self.row[0]} rail"
        return f"{self.row}{self.column}"


class Strip(NamedTuple):
    """Holes that metal inside the breadboard connects: five in a column, or half a rail."""

    board: int
    half: str  # a (rows a to e), j (rows f to j), or one of RAILS
    number: int  # the column, or 0 or 1 for the left or right half of a rail


def rail_columns(size: BoardSize) -> list[int]:
    """The columns next to which a rail has a hole: groups of five with a gap between them."""
    first, groups = (1, 5) if size == "half" else (3, 10)
    return [first + 6 * g + n for g in range(groups) for n in range(5)]


def rail_half(size: BoardSize, column: int) -> int:
    """The rails of many large boards are interrupted in the middle, so no plan counts on them there."""
    return int(size == "full" and column > 32)


def strip_of(hole: Hole, size: BoardSize) -> Strip:
    if hole.is_rail:
        return Strip(hole.board, hole.row, rail_half(size, hole.column))
    return Strip(hole.board, "a" if hole.row <= "e" else "j", hole.column)


def holes_of(strip: Strip, size: BoardSize) -> list[Hole]:
    if strip.half in RAILS:
        return [
            Hole(strip.board, strip.half, c) for c in rail_columns(size) if rail_half(size, c) == strip.number
        ]
    return [Hole(strip.board, row, strip.number) for row in (ROWS[:5] if strip.half == "a" else ROWS[:4:-1])]


def position(hole: Hole, size: BoardSize) -> tuple[float, float]:
    y = RAIL_Y[hole.row] if hole.is_rail else ROW_Y[hole.row]
    x = hole.column + (0.5 if hole.is_rail and size == "half" else 0.0)
    return x, y - (hole.board - 1) * BOARD_STEP


# --- The plan -------------------------------------------------------------------------------------


class HoleAt(Model):
    board: int = Field(default=1, description="Which breadboard, if there are more")
    name: str = Field(description="As printed on the board, such as e12, or `+ rail` or `- rail`")
    beside_row: Literal["a", "j"] | None = Field(
        default=None, description="For a rail: the one that runs next to this row"
    )
    near: int | None = Field(
        default=None, description="For a rail: the column it is next to; any free hole near there will do"
    )

    @classmethod
    def of(cls, hole: Hole) -> "HoleAt":
        if not hole.is_rail:
            return cls(board=hole.board, name=hole.name)
        side: Literal["a", "j"] = "a" if hole.row[1] == "a" else "j"
        return cls(board=hole.board, name=hole.name, beside_row=side, near=hole.column)

    @property
    def key(self) -> str:
        """The name of exactly this hole, for the drawing."""
        name = f"{self.name[0]}{self.beside_row}{self.near}" if self.beside_row else self.name
        return f"{self.board}:{name}"

    @property
    def text(self) -> str:
        where = (
            f"the {'plus' if self.name[0] == '+' else 'minus'} rail ({self.name[0]}) beside row "
            f"{self.beside_row}, near column {self.near}"
            if self.beside_row
            else self.name
        )
        return where


class Leg(Model):
    pin: str | None = Field(description="Of the library part; null if it has no name for this pin")
    pad: str = Field(description="Number of the pin on the part's drawing")
    hole: HoleAt
    net: NetName | None


class PartOnBreadboard(Model):
    ref: Ref
    component_id: Id
    name: str
    value: str
    form: Form
    legs: list[Leg]
    body: Box = Field(description="x0, y0, x1, y1 in steps of 2.54 mm; y points up from row a to row j")
    bands: list[str] = Field(default_factory=list, description="Colour rings of a resistor with this value")
    turned: bool = Field(default=False, description="It points the other way round than on its drawing")


class PartBeside(Model):
    ref: Ref
    component_id: Id
    name: str
    pins: list[str] = Field(description="Pins that get a wire")
    why: str = Field(description="Why it isn't on the breadboard")
    how: str = Field(default="", description="How to connect it")
    needs_adapter: bool = Field(default=False, description="A surface-mounted chip on an adapter board")

    @property
    def brings_power(self) -> bool:
        """A supply or a microcontroller board. The drawing has them on the left, and other parts on the
        right."""
        part = get_part(self.component_id)
        return part.category == "mcu" or part.params.get("supply_kind") == "source"


class WireEndAt(Model):
    """Either a hole, or a pin of a part beside the breadboard."""

    hole: HoleAt | None = None
    ref: Ref | None = None
    pin: str | None = None


class JumperWire(Model):
    net: NetName
    color: WireColor
    a: WireEndAt
    b: WireEndAt


class BuildStep(Model):
    kind: Literal["part", "wire"]
    title: str
    text: list[str]
    refs: list[Ref] = Field(default_factory=list)
    wire: int | None = Field(default=None, description="Number of the wire in `wires`, from 0")
    holes: list[HoleAt]


class BreadboardPlan(Model):
    size: BoardSize
    boards: int
    parts: list[PartOnBreadboard]
    beside: list[PartBeside]
    wires: list[JumperWire]
    steps: list[BuildStep] = Field(description="In the order of building")
    warnings: list[str]
    notes: list[str]


# --- How parts sit on it --------------------------------------------------------------------------


@dataclass(frozen=True)
class Seat:
    """One way to put a part on the board."""

    legs: tuple[tuple[str, str | None, Hole], ...]
    body: Box
    turned: bool = False
    leads: Box | None = None  # from leg to leg, for bare legs that lie over other holes
    label: Box | None = None  # room for the name beside it
    odd: float = 0.0  # how unusual it looks: circuits are easier to follow if similar parts lie alike

    @cached_property
    def room(self) -> Box:
        """Where no other part and no other leg may be."""
        a, b = self.body, self.leads or self.body
        return min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3])


class Shape:
    """What a part looks like and where it can go. Subclasses list the possible places."""

    def __init__(self, item: ComponentInstance, form: Form, footprint: Footprint | None) -> None:
        self.item, self.footprint = item, footprint
        self.form: Form = form

    def seats(self, size: BoardSize, boards: int, limit: int) -> Iterator[Seat]:
        """All places with every leg in a column up to `limit`, which counts on over all boards."""
        raise NotImplementedError


def _columns(size: BoardSize, boards: int, limit: int) -> Iterator[tuple[int, int]]:
    per = COLUMNS[size]
    for n in range(min(limit, per * boards)):
        yield n // per + 1, n % per + 1


class _Rigid(Shape):
    """Pins at fixed places: chips, modules, transistors, buttons and trimmers. `rows` are the rows in which
    its lowest pins may be. It can stand as on its drawing after a quarter turn, or turned around, except
    for digits, which must be readable."""

    def __init__(
        self, item: ComponentInstance, form: Form, footprint: Footprint, rows: str, quarter: bool
    ) -> None:
        super().__init__(item, form, footprint)
        self.ways: list[tuple[list[tuple[str, str | None, float, float]], Box, bool]] = []
        usb = next((t for t in footprint.labels if t.text.startswith("USB")), None)
        for turned in (False, True) if form != "digit" else (False,):
            sign = -1 if turned else 1

            def move(x: float, y: float, sign: int = sign) -> tuple[float, float]:
                # In footprints y points down. A quarter turn anticlockwise lays a module along the board.
                a, b = (y, x) if quarter else (x, -y)
                return sign * a / PITCH, sign * b / PITCH

            if usb and move(usb.x, usb.y)[0] > 0:
                continue  # the cable has to come in from the left
            at = [(p.number, p.pin, *move(p.x, p.y)) for p in footprint.pads]
            x0, y0 = min(p[2] for p in at), min(p[3] for p in at)
            # Legs that are a little closer together than the holes are bent apart around the middle.
            x0 -= sum(round(p[2] - x0) - (p[2] - x0) for p in at) / len(at)
            one, two = move(*footprint.body[:2]), move(*footprint.body[2:])
            body = (
                min(one[0], two[0]) - x0, min(one[1], two[1]) - y0,
                max(one[0], two[0]) - x0, max(one[1], two[1]) - y0,
            )  # fmt: skip
            self.ways.append(([(n, pin, x - x0, y - y0) for n, pin, x, y in at], body, turned))
        self.rows = rows

    def seats(self, size: BoardSize, boards: int, limit: int) -> Iterator[Seat]:
        by_y = {y: row for row, y in ROW_Y.items()}
        for board, column in _columns(size, boards, limit):
            for pins, body, turned in self.ways:
                for low in self.rows:
                    legs = []
                    for number, pin, x, y in pins:
                        high = ROW_Y[low] + y
                        row = by_y.get(float(round(high)))
                        # Legs give a little: the button's are 6.5 mm apart and go over the gap of 7.62 mm.
                        near = abs(high - round(high)) < 0.45
                        spot = column + round(x)
                        if row is None or not near or not 1 <= spot <= COLUMNS[size]:
                            break
                        legs.append((number, pin, Hole(board, row, spot)))
                    else:
                        dx, dy = position(Hole(board, low, column), size)
                        odd = 0.0 if self.form in ("chip", "module", "button") else turned + 2.0 * (low > "e")
                        yield Seat(
                            tuple(legs),
                            (body[0] + dx, body[1] + dy, body[2] + dx, body[3] + dy),
                            turned,
                            odd=odd,
                        )


class _RowModule(Shape):
    """A small board with its pins in row j. The rest of it hangs over the edge of the breadboard. One that
    stands upright looks away from the breadboard."""

    def __init__(self, item: ComponentInstance) -> None:
        found = row_module(item.component_id)
        assert found is not None
        super().__init__(item, "upright" if found.stands else "row_module", None)
        self.turned = found.pins_at == "top"
        self.pins = [(str(n + 1), pin) for n, pin in enumerate(found.pins)]
        if self.turned:
            self.pins.reverse()
        self.width, self.depth = found.size[0] / PITCH, found.size[1] / PITCH
        self.behind = found.behind / PITCH

    def seats(self, size: BoardSize, boards: int, limit: int) -> Iterator[Seat]:
        count = len(self.pins)
        for board, column in _columns(size, boards, limit):
            if column + count - 1 > COLUMNS[size]:
                continue
            legs = tuple((n, pin, Hole(board, "j", column + i)) for i, (n, pin) in enumerate(self.pins))
            x, y = position(legs[0][2], size)
            left = x + (count - 1) / 2 - self.width / 2
            back = y - self.behind
            # Beside the board there are the cables.
            over = max(0.0, -0.7 - left) + max(0.0, left + self.width - COLUMNS[size] - 1.7)
            yield Seat(legs, (left, back, left + self.width, back + self.depth), self.turned, odd=4 * over)


@dataclass(frozen=True)
class _Reach:
    form: Form
    spans: tuple[int, ...]  # steps between the legs, the best one first
    length: float  # of the body between the legs, in mm
    width: float
    across: bool = False  # it may lie over the gap in the middle
    rail: bool = False  # one leg may go into a rail
    rails: bool = False  # it may stand between plus and minus


_BENDABLE = {
    "axial-10.16": _Reach("resistor", (4, 3, 5), 6.3, 2.5, across=True, rail=True),
    "do-35": _Reach("diode", (3, 4), 4.0, 2.0, across=True, rail=True),
    "do-41": _Reach("diode", (4, 3, 5), 5.2, 2.7, across=True, rail=True),
    "disc-5.0": _Reach("disc", (2, 1, 3), 5.0, 2.5, rails=True),
    "can-5": _Reach("can", (1, 2), 5.0, 5.0, rails=True),
    "can-8": _Reach("can", (1, 2), 8.0, 8.0, rails=True),
    "can-10": _Reach("can", (2, 1), 10.0, 10.0, rails=True),
    "led-5": _Reach("led", (1,), 5.8, 5.8),
    "photocell-5": _Reach("photocell", (1, 2), 5.16, 4.2),
    "buzzer-12-6.5": _Reach("buzzer", (), 12.0, 12.0, across=True),
    "buzzer-12-7.6": _Reach("buzzer", (), 12.0, 12.0, across=True),
}
# Parts that look different from others with the same footprint, or have none of their own.
TILT_SOURCE = "https://learn.adafruit.com/tilt-sensor?view=all"
_SPECIAL = {
    "thermistor-ntc-10k": _Reach("thermistor", (2, 1, 3), 5.0, 2.5, rail=True),
    "tilt-switch-generic": _Reach("tilt", (1, 2), 4.0, 4.0),  # its size is from TILT_SOURCE
}


class _TwoLegs(Shape):
    """Parts whose two legs can be bent to the holes that suit best."""

    def __init__(self, item: ComponentInstance, footprint: Footprint, reach: _Reach) -> None:
        super().__init__(item, reach.form, footprint)
        self.reach = reach
        self.pads = [(p.number, p.pin) for p in footprint.pads]

    def _odd(self, a: Hole, b: Hole, turned: bool) -> float:
        if a.is_rail:
            return 0.0
        if self.form == "led":  # the long leg on the left
            return 14.0 * (a.row > "e") + 2.0 * (not turned) + (a.row not in "ch")
        if b.is_rail:
            return 3.0 if b.row[1] == "a" else 25.0
        if a.column == b.column:  # over the gap
            return 0.1 * turned + (a.row + b.row != "fe")
        spread = abs(b.column - a.column - self.reach.spans[0])
        return 2.0 + 0.1 * turned + 0.4 * abs("cdbeahgifj".index(a.row) % 5) + spread + 5.0 * (a.row > "e")

    def _seat(self, a: Hole, b: Hole, size: BoardSize, turned: bool) -> Seat:
        (ax, ay), (bx, by) = position(a, size), position(b, size)
        cx, cy = (ax + bx) / 2, (ay + by) / 2
        half = (self.reach.length / PITCH / 2, self.reach.width / PITCH / 2)
        dx, dy = half if abs(bx - ax) >= abs(by - ay) else half[::-1]
        ends = (b, a) if turned else (a, b)
        legs = tuple((n, pin, hole) for (n, pin), hole in zip(self.pads, ends, strict=True))
        leads = min(ax, bx), min(ay, by), max(ax, bx), max(ay, by)
        # The name of a part over the gap stands to its right, in the gap, and that of a lying one above it.
        label = None
        if self.form == "buzzer":
            pass  # on its top
        elif a.column == b.column and not b.is_rail:
            label = cx, cy - 0.6, cx + 2.2, cy + 0.6
        elif self.reach.across and not b.is_rail:
            label = cx - 1.2, cy + 0.5, cx + 1.2, cy + 1.2
        return Seat(legs, (cx - dx, cy - dy, cx + dx, cy + dy), turned, leads, label, self._odd(a, b, turned))

    def _pairs(self, board: int, column: int, size: BoardSize) -> Iterator[tuple[Hole, Hole]]:
        r = self.reach
        rows = "cdbeahgifj" if r.form not in ("led", "can", "photocell", "tilt") else "cdbhgi"
        for span in r.spans:
            if column + span <= COLUMNS[size]:
                for row in rows:
                    yield Hole(board, row, column), Hole(board, row, column + span)
        if r.across:
            # A buzzer in the middle leaves the outer rows free. Elsewhere it would hide whole strips.
            for low, high in ("ef",) if r.form == "buzzer" else ("ef", "df", "eg", "dg"):
                yield Hole(board, high, column), Hole(board, low, column)
        if column in rail_columns(size):
            if r.rail:
                for row, rail in (("a", "+a"), ("b", "-a"), ("i", "+j"), ("j", "-j")):
                    yield Hole(board, row, column), Hole(board, rail, column)
            if r.rails:
                for side in "aj":
                    yield Hole(board, f"+{side}", column), Hole(board, f"-{side}", column)

    def seats(self, size: BoardSize, boards: int, limit: int) -> Iterator[Seat]:
        for board, column in _columns(size, boards, limit):
            for a, b in self._pairs(board, column, size):
                yield self._seat(a, b, size, False)
                yield self._seat(a, b, size, True)


def _free_sides(width_mm: float) -> str:
    """The rows for the lower pins of a chip or module this wide, best first; empty if a side has no free
    holes left."""
    good = []
    for low in ROWS[:5]:
        high = ROW_Y[low] + round(width_mm / PITCH)
        free = min(ROW_Y[low], ROW_Y["j"] - high)
        if high in [ROW_Y[r] for r in ROWS[5:]] and free >= 1:
            good.append((-free, -ROW_Y[low], low))
    return "".join(low for _, _, low in sorted(good)[:1])


def shape_for(item: ComponentInstance) -> Shape | PartBeside:
    """How a part goes on a breadboard, or why it stays beside it."""
    part = get_part(item.component_id)

    def beside(why: str, how: str = "", adapter: bool = False) -> PartBeside:
        return PartBeside(
            ref=item.ref,
            component_id=part.id,
            name=part.name,
            pins=[],
            why=why,
            how=how,
            needs_adapter=adapter,
        )

    if why := beside_breadboard(part.id):
        return beside(why)
    if row_module(part.id):
        return _RowModule(item)
    if part.category == "motor":
        plug = {p.id for p in item.pins} == {"SIG", "VCC", "GND"}
        how = "Push jumper wires into its plug." if plug else (
            "Thin stranded wires don't hold in the holes. Solder them to stiff wire or pins, or use a "
            "terminal."
        )  # fmt: skip
        return beside("It has its own wires.", how)
    if part.params.get("supply_kind") == "source":
        return beside("It is the power supply.", "Bring its plus and minus over with one wire each.")
    if part.category == "connector":
        return beside("It isn't needed on a breadboard, where wires go straight into the holes.")
    if part.id == "arduino-uno-r3":
        return beside("Its pins don't fit the holes.", "Ordinary jumper wires fit into its sockets.")
    footprint_id = default_footprint(item)
    footprint = get_footprint(part.id, footprint_id) if footprint_id else None
    if footprint and part.id in _SPECIAL:
        return _TwoLegs(item, footprint, _SPECIAL[part.id])
    if footprint is None or footprint.for_wires:
        return beside("It doesn't fit the holes.", "Connect wires to its contacts.")
    if all(p.drill == 0 for p in footprint.pads):
        if part.id.startswith("lm2596") or part.id.startswith("ams1117") or part.id == "drv8871":
            return beside(
                f"It is a surface-mounted chip ({footprint.name.split(',')[0]}).",
                "Buy it as a finished module with pins, which has the small parts around it too, and compare "
                "the names of its pins.", True,
            )  # fmt: skip
        return beside(
            f"It is a surface-mounted chip ({footprint.name.split(',')[0]}).",
            f"Solder it on an adapter board from {footprint.name.split(',')[0]} to pins, or buy it as a "
            "module.",
            True,
        )
    legs = min(p.drill for p in footprint.pads)
    if footprint.id in _BENDABLE:
        return _TwoLegs(item, footprint, _BENDABLE[footprint.id])
    if footprint.id == "to-92":
        return _Rigid(item, "transistor", footprint, "cdbhgi", False)
    if footprint.id == "to-220":
        return _Rigid(item, "power_transistor", footprint, "cbdhgi", False)
    if footprint.id == "led-5-rgb":
        return _Rigid(item, "rgb_led", footprint, "cdbhgi", False)
    if footprint.id == "ir-receiver":
        return _Rigid(item, "ir_receiver", footprint, "cdbhgi", False)
    if footprint.id == "slide-switch-2.54":
        return _Rigid(item, "slide_switch", footprint, "cdbhgi", False)
    if footprint.id == "digit-0.56in":
        return _Rigid(item, "digit", footprint, _free_sides(15.24), False)
    if footprint.id == "trimmer-3296w":
        return _Rigid(item, "trimmer", footprint, "cdbhgi", False)
    if footprint.id == "button-6":
        return _Rigid(item, "button", footprint, "e", True)
    if legs >= TOO_THICK:
        return beside("Its legs are too thick for the holes.", "Solder thin stiff wires to it.")
    if footprint.id == "multiwatt-15":
        return beside("Its legs stand in two rows that don't fit the holes.", "Buy it as a module.")
    xs = sorted({p.x for p in footprint.pads})
    rows = _free_sides(xs[-1] - xs[0]) if len(xs) == 2 else ""
    if rows:
        return _Rigid(item, "chip" if footprint.id.startswith("dip") else "module", footprint, rows, True)
    if len(xs) == 2 and footprint.id.startswith("module"):
        return beside(
            "It is so wide that no holes beside its pins stay free.",
            "Use wires with a socket at one end for its pins, or push it over two breadboards side by side.",
        )
    return beside("It doesn't fit the holes.", "Connect wires to its pins.")


def is_thick(item: ComponentInstance) -> bool:
    """Legs that go in, but are thicker than what breadboards are made for."""
    footprint_id = default_footprint(item)
    footprint = get_footprint(item.component_id, footprint_id) if footprint_id else None
    return (
        footprint is not None
        and not footprint.for_wires
        and not footprint.id.startswith("module")
        and footprint.id != "button-6"
        and max(p.drill for p in footprint.pads) > THICK
    )


# --- Colours --------------------------------------------------------------------------------------

BAND_COLORS = ("black", "brown", "red", "orange", "yellow", "green", "blue", "violet", "grey", "white")
BANDS_SOURCE = (
    "https://www.electronics-notes.com/articles/electronic_components/resistors/resistor-colour-coding.php"
)


def color_bands(ohms: float, digits: int = 2) -> list[str]:
    """The rings of a resistor: two digits, the number of zeros, and gold for 5 %. With three digits, five
    rings and brown for 1 %. Empty if the value has more digits than that."""
    if not math.isfinite(ohms) or ohms <= 0:
        return []
    power = math.floor(math.log10(ohms) + 1e-9) - digits + 1
    number = round(ohms / 10.0**power)
    if number == 10**digits:
        number, power = number // 10, power + 1
    if abs(number * 10.0**power - ohms) > 1e-6 * ohms:
        return color_bands(ohms, 3) if digits == 2 else []
    if not -2 <= power <= 7:
        return []
    last = {-1: "gold", -2: "silver"}.get(power) or BAND_COLORS[power]
    return [*(BAND_COLORS[int(d)] for d in str(number)), last, "gold" if digits == 2 else "brown"]


def resistor_bands(item: ComponentInstance) -> list[str]:
    ohms = quantity(item, get_part(item.component_id), "value", "ohm")
    return color_bands(ohms) if ohms else []


def led_color(name: str) -> str:
    return next((c for c in ("red", "green", "yellow", "blue", "white") if c in name.lower().split()), "red")


# --- Limits and the main supply -------------------------------------------------------------------

_MAINS = re.compile(
    r"mains|(?<!\d)(100|110|115|120|127|220|230|240)_?v?_?ac\b|(?<!\d)(220|230|240)_?v\b", re.I
)


def volts_in(circuit: Circuit) -> list[tuple[str, float]]:
    """The highest voltages that the circuit names: supplies and rails."""
    found = [(r.net, abs(r.voltage.m_as("V"))) for r in circuit.rails]
    for c in circuit.components:
        part = get_part(c.component_id)
        if part.params.get("supply_kind") == "source":
            found.append((c.ref, abs(quantity(c, part, "output_voltage", "V") or 0)))
    return sorted(found, key=lambda x: -x[1])


def mains_in(circuit: Circuit) -> list[str]:
    """Signs of mains voltage."""
    out = [f"net {n.name}" for n in circuit.nets if _MAINS.search(n.name)]
    for c in circuit.components:
        value = param(c, get_part(c.component_id), "value")
        if isinstance(value, Quantity) and value.is_compatible("V") and value.m_as("V") > 60:
            out.append(c.ref)
    return out


@dataclass(frozen=True)
class RailNets:
    minus: str | None
    plus: str | None


def rail_nets(circuit: Circuit, on_board: Iterable[str]) -> RailNets:
    """Which net goes on the minus rail and which on the plus rail: ground, and the supply with the most
    pins. A net that only joins two parts beside the board needs neither."""
    on = set(on_board)
    kinds = {(c.ref, p.id): p.kind for c in circuit.components for p in c.pins}
    supplies = {r.net for r in circuit.rails}

    def useful(pins: list[str]) -> bool:
        return len(pins) >= 3 or any(ref in on for ref in pins)

    minus, plus = [], []
    for net in circuit.nets:
        refs = [p.ref for p in net.pins]
        if len(refs) < 2 or not useful(refs):
            continue
        if net.kind == "ground":
            minus.append((len(refs), net.name))
        elif net.kind == "power" or net.name in supplies or any(
            kinds[p.ref, p.pin] == "power_out" for p in net.pins
        ):  # fmt: skip
            source = any(
                get_part(c.component_id).params.get("supply_kind") == "source"
                for c in circuit.components
                if c.ref in refs
            )
            plus.append((source, len(refs), net.name))
    return RailNets(max(minus)[1] if minus else None, max(plus)[2] if plus else None)
