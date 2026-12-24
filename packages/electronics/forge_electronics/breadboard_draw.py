"""Draws a breadboard plan from above, as SVG for the app and for paper.

Every hole has `data-hole`, and every part and wire has `data-step` with its number in `plan.steps`, so that a
page can show one step after the other. Colours are CSS variables with values for paper.
"""

import math
from collections.abc import Iterable, Iterator
from html import escape

from forge_parts import get_part
from forge_parts.footprints import row_module

from forge_electronics.breadboard import (
    BOARD_STEP,
    COLUMNS,
    PITCH,
    RAIL_Y,
    ROW_Y,
    BreadboardPlan,
    Hole,
    HoleAt,
    JumperWire,
    PartBeside,
    PartOnBreadboard,
    WireEndAt,
    led_color,
    position,
    rail_columns,
)

U = 10.0  # drawing units for 2.54 mm
CARD = 12.5  # width of a card for a part beside the board, in steps of 2.54 mm
GAP = 5.0  # from a card to the board
_LINE = 1.5  # between two pins on a card
LANE = 5.5  # between wires side by side, in drawing units

WIRE_COLORS = {
    "black": "#1c2126", "red": "#e0332e", "orange": "#f08a24", "yellow": "#f2cf1d", "green": "#2fa84f",
    "blue": "#2f7fe0", "white": "#f4f6f7", "purple": "#9a55d6", "grey": "#98a3ab", "brown": "#8a5530",
}  # fmt: skip
_RINGS = {
    "black": "#16191c", "brown": "#7a4420", "red": "#d9302a", "orange": "#f07f1c", "yellow": "#f5d327",
    "green": "#2c9c49", "blue": "#2a6fd6", "violet": "#8d46c4", "grey": "#8b949b", "white": "#ffffff",
    "gold": "#c79a2b", "silver": "#c3cad0",
}  # fmt: skip
_LED = {"red": "#ff4a3d", "green": "#3fd865", "yellow": "#ffd83a", "blue": "#4a9bff", "white": "#f6fbff"}
_LEG = "var(--bb-leg,#7d8890)"
_INK = "var(--bb-ink,#16222b)"
_SOFT = "var(--bb-soft,#5b6a74)"
_PAPER = "var(--bb-board,#fbfbf8)"
Point = tuple[float, float]


def _n(v: float) -> str:
    return f"{v:.1f}".rstrip("0").rstrip(".")


def _at(hole: HoleAt, size: str) -> Point:
    row = f"{hole.name[0]}{hole.beside_row}" if hole.beside_row else hole.name[0]
    column = hole.near if hole.beside_row else int(hole.name[1:])
    x, y = position(Hole(hole.board, row, column or 0), "half" if size == "half" else "full")
    return x * U, -y * U


def _text(
    x: float, y: float, words: str, size: float = 5, color: str = _INK, anchor: str = "middle",
    turn: float = 0, bold: bool = False, halo: bool = False,
) -> str:  # fmt: skip
    more = f' transform="rotate({_n(turn)} {_n(x)} {_n(y)})"' if turn else ""
    more += ' font-weight="600"' if bold else ""
    more += (
        f' stroke="{_PAPER}" stroke-width="2" paint-order="stroke" stroke-linejoin="round"' if halo else ""
    )
    return (
        f'<text x="{_n(x)}" y="{_n(y)}" font-size="{_n(size)}" fill="{color}" text-anchor="{anchor}" '
        f'dominant-baseline="central"{more}>{escape(words)}</text>'
    )


def _rect(x0: float, y0: float, x1: float, y1: float, fill: str, rx: float = 1, more: str = "") -> str:
    return (
        f'<rect x="{_n(x0)}" y="{_n(y0)}" width="{_n(x1 - x0)}" height="{_n(y1 - y0)}" rx="{_n(rx)}" '
        f'fill="{fill}"{" " + more if more else ""}/>'
    )


# --- The empty board ------------------------------------------------------------------------------


def _board(plan: BreadboardPlan, board: int) -> str:
    size, last = plan.size, COLUMNS[plan.size]
    top, bottom = -(15.7 * U), 4.7 * U
    down = (board - 1) * BOARD_STEP * U
    out = [
        _rect(-0.7 * U, top + down, (last + 1.7) * U, bottom + down, _PAPER, 4, f'stroke="{_SOFT}"'),
        _rect(-0.7 * U, -6 * U + down, (last + 1.7) * U, -5 * U + down, "var(--bb-gap,#e3e6e4)", 0),
    ]
    first, end = (v * U for v in (rail_columns(size)[0] - 0.5, rail_columns(size)[-1] + 1))
    for row, y in RAIL_Y.items():
        sign, inner = row[0], row in ("-a", "+j")
        color = "var(--bb-plus,#d9302a)" if sign == "+" else "var(--bb-minus,#2a62c9)"
        line = -y * U + down + (-1 if inner == (row[1] == "a") else 1) * 5.4
        out.append(
            f'<line x1="{_n(first)}" x2="{_n(end)}" y1="{_n(line)}" y2="{_n(line)}" stroke="{color}" '
            'stroke-width="0.9"/>'
        )
        for x in (first - 6, end + 6):
            out.append(_text(x, -y * U + down, "+" if sign == "+" else "−", 9, color, bold=True))
    for row, y in ROW_Y.items():
        for x in (0.0, (last + 1) * U):
            out.append(_text(x, -y * U + down, row, 5.5, _SOFT))
    for column in range(1, last + 1):
        if column == 1 or column % 5 == 0:
            for y in (0.95 * U, -11.95 * U):
                out.append(_text(column * U, y + down, str(column), 5, _SOFT))
    holes = [Hole(board, row, c) for row in ROW_Y for c in range(1, last + 1)]
    holes += [Hole(board, row, c) for row in RAIL_Y for c in rail_columns(size)]
    for hole in holes:
        x, y = (v * U for v in position(hole, size))
        key = HoleAt.of(hole).key
        out.append(
            f'<rect class="bb-hole" data-hole="{key}" x="{_n(x - 1.7)}" y="{_n(-y - 1.7)}" width="3.4" '
            f'height="3.4" rx="0.6" fill="var(--bb-hole,#a9b2b7)"/>'
        )
    return "".join(out)


# --- Parts ----------------------------------------------------------------------------------------


def _line(a: Point, b: Point, width: float = 1.8, color: str = _LEG) -> str:
    return (
        f'<line x1="{_n(a[0])}" y1="{_n(a[1])}" x2="{_n(b[0])}" y2="{_n(b[1])}" stroke="{color}" '
        f'stroke-width="{width}" stroke-linecap="round"/>'
    )


def _dots(points: list[Point]) -> str:
    return "".join(
        f'<circle cx="{_n(x)}" cy="{_n(y)}" r="2.3" fill="{_LEG}" stroke="{_INK}" stroke-width="0.4"/>'
        for x, y in points
    )


def _along(a: Point, b: Point, inside: str) -> str:
    """A body between two legs, drawn from left to right and then turned the way from a to b."""
    cx, cy = (a[0] + b[0]) / 2, (a[1] + b[1]) / 2
    turn = math.degrees(math.atan2(b[1] - a[1], b[0] - a[0]))
    return f'<g transform="translate({_n(cx)} {_n(cy)}) rotate({_n(turn)})">{inside}</g>'


def _resistor(p: PartOnBreadboard, at: list[Point]) -> str:
    half = 6.3 / PITCH * U / 2
    rings = "".join(
        _rect(x - 1.15, -4.4, x + 1.15, 4.4, _RINGS[color], 0, f'data-ring="{color}"')
        for color, x in zip(
            p.bands, (-9, -5, -1, 8.6) if len(p.bands) == 4 else (-9.5, -6, -2.5, 1, 8.8), strict=True
        )
    ) if p.bands else ""  # fmt: skip
    body = _rect(-half, -4.6, half, 4.6, "#e2c795", 3, 'stroke="#8c7440" stroke-width="0.5"')
    return _line(at[0], at[1]) + _along(at[0], at[1], body + rings) + _dots(at)


def _diode(p: PartOnBreadboard, at: list[Point]) -> str:
    # The first leg is K, at the stripe.
    glass = p.component_id == "1n4148"
    half, wide = ((2.0 if glass else 2.6) / PITCH * U, 3.6 if glass else 4.6)
    fill = "#d97a3a" if glass else "#23282d"
    body = _rect(-half, -wide, half, wide, fill, 1.5, f'stroke="{_SOFT}" stroke-width="0.6"')
    stripe = _rect(-half + 1.8, -wide, -half + 4.2, wide, "#e8edf0", 0)
    return _line(at[0], at[1]) + _along(at[0], at[1], body + stripe) + _dots(at)


def _led(p: PartOnBreadboard, at: list[Point]) -> str:
    # The first leg is K, at the flat side.
    r, color = 2.9 / PITCH * U, _LED[led_color(p.name)]
    edge_color = "#8b98a1" if led_color(p.name) == "white" else color  # else it is gone on paper
    flat = r * 0.8
    edge = math.sqrt(r * r - flat * flat)
    body = (
        f'<path d="M {_n(-flat)} {_n(-edge)} A {_n(r)} {_n(r)} 0 1 1 {_n(-flat)} {_n(edge)} Z" '
        f'fill="{color}" fill-opacity="0.82" stroke="{edge_color}" stroke-width="1.4" '
        f'data-led="{led_color(p.name)}"/>'
    )
    return _along(at[0], at[1], body) + _dots(at)


def _can(p: PartOnBreadboard, at: list[Point]) -> str:
    plus = next(i for i, leg in enumerate(p.legs) if leg.pin == "+")
    a, b = at[plus], at[1 - plus]
    r = (p.body[2] - p.body[0]) * U / 2
    side = r * 0.62
    edge = math.sqrt(r * r - side * side)
    signs = _text(-r * 0.72, 0, "+", 7, "#ffffff", bold=True) + _text(
        r * 0.8, 0, "−", 6, "#16222b", bold=True
    )
    body = (
        f'<circle r="{_n(r)}" fill="#27405f" stroke="#8aa6c4" stroke-width="0.8" fill-opacity="0.9"/>'
        f'<path d="M {_n(side)} {_n(-edge)} A {_n(r)} {_n(r)} 0 0 1 {_n(side)} {_n(edge)} Z" fill="#c9d6e2"/>'
    ) + signs
    return _along(a, b, body) + _dots(at)


def _disc(p: PartOnBreadboard, at: list[Point]) -> str:
    body = '<ellipse rx="9.8" ry="4.6" fill="#d98a3c" stroke="#8a5220" stroke-width="0.6"/>'
    return _line(at[0], at[1]) + _along(at[0], at[1], body) + _dots(at)


def _thermistor(p: PartOnBreadboard, at: list[Point]) -> str:
    body = '<ellipse rx="6" ry="4.4" fill="#23282d" stroke="#8b98a1" stroke-width="0.7"/>'
    return _line(at[0], at[1]) + _along(at[0], at[1], body) + _dots(at)


def _photocell(p: PartOnBreadboard, at: list[Point]) -> str:
    """A pale disc with the dark zigzag line that every photoresistor has on its top."""
    zigzag = "M -6.5 -5.4 H 6.5 V -2.7 H -6.5 V 0 H 6.5 V 2.7 H -6.5 V 5.4 H 6.5"
    body = (
        '<ellipse rx="10.2" ry="8.3" fill="#e9b48a" stroke="#8a5220" stroke-width="0.8"/>'
        f'<path d="{zigzag}" fill="none" stroke="#a33a1e" stroke-width="1"/>'
    )
    return _along(at[0], at[1], body) + _dots(at)


def _buzzer(p: PartOnBreadboard, at: list[Point]) -> str:
    x0, y0, x1, y1 = _box(p)
    cx, cy, r = (x0 + x1) / 2, (y0 + y1) / 2, (x1 - x0) / 2
    plus = next(q for q, leg in zip(at, p.legs, strict=True) if leg.pin == "+")
    return (
        f'<circle cx="{_n(cx)}" cy="{_n(cy)}" r="{_n(r)}" fill="#23282d" stroke="#8b98a1" stroke-width="1"/>'
        f'<circle cx="{_n(cx)}" cy="{_n(cy)}" r="3.2" fill="#07090b" stroke="#5b6a74" stroke-width="0.8"/>'
        + _text(cx - 9, plus[1], "+", 9, "#ffffff", bold=True) + _dots(at)
    )  # fmt: skip


def _tilt(p: PartOnBreadboard, at: list[Point]) -> str:
    body = '<circle r="7.9" fill="#c9b04a" stroke="#6d5410" stroke-width="0.8"/>'
    return _line(at[0], at[1]) + _along(at[0], at[1], body) + _dots(at)


def _rgb_led(p: PartOnBreadboard, at: list[Point]) -> str:
    x0, y0, x1, y1 = _box(p)
    cx, cy, r = (x0 + x1) / 2, (y0 + y1) / 2, (x1 - x0) / 2
    out = [_line(at[0], at[-1], 1.4)]
    for n, color in enumerate(("red", "green", "blue")):
        a, b = (math.tau * (m / 3 - 0.25) for m in (n, n + 1))
        out.append(
            f'<path d="M {_n(cx)} {_n(cy)} L {_n(cx + r * math.cos(a))} {_n(cy + r * math.sin(a))} A {_n(r)} '
            f'{_n(r)} 0 0 1 {_n(cx + r * math.cos(b))} {_n(cy + r * math.sin(b))} Z" fill="{_LED[color]}" '
            'fill-opacity="0.75"/>'
        )
    out.append(
        f'<circle cx="{_n(cx)}" cy="{_n(cy)}" r="{_n(r)}" fill="none" stroke="#f6fbff" stroke-width="1.4"/>'
    )
    return "".join(out) + _dots(at) + _pin_names(p, at)


def _ir_receiver(p: PartOnBreadboard, at: list[Point]) -> str:
    x0, y0, x1, y1 = _box(p)
    # The lens is a half circle at the side that it looks to.
    way = -1 if p.turned else 1
    front = y1 if way > 0 else y0
    r, cx, edge = 5.2, (x0 + x1) / 2, front - way * 5.2
    body = _rect(
        x0, min(edge, y0 + y1 - front), x1, max(edge, y0 + y1 - front), "#23282d", 1, 'stroke="#8b98a1"'
    )
    lens = (
        f'<path d="M {_n(cx - r)} {_n(edge)} A {_n(r)} {_n(r)} 0 0 {int(way < 0)} {_n(cx + r)} {_n(edge)} Z" '
        'fill="#5a2430" stroke="#8b98a1" stroke-width="0.8"/>'
    )
    return body + lens + _dots(at) + _pin_names(p, at, below=p.turned)


def _slide_switch(p: PartOnBreadboard, at: list[Point]) -> str:
    x0, y0, x1, y1 = _box(p)
    knob = _rect(x0 + 7, y0 + 1.6, x0 + 17, y1 - 1.6, "#23282d", 1)
    return (
        _rect(x0, y0, x1, y1, "#b9c3ca", 1, 'stroke="#5b6a74" stroke-width="0.8"') + knob + _dots(at)
        + _pin_names(p, at)
    )  # fmt: skip


def _digit(p: PartOnBreadboard, at: list[Point]) -> str:
    x0, y0, x1, y1 = _box(p)
    cx, cy, w, h = (x0 + x1) / 2, (y0 + y1) / 2, 11.0, 18.0
    out = [_rect(x0, y0, x1, y1, "#1c2126", 1.5, 'stroke="#8b98a1" stroke-width="0.8"')]
    for a, b in (
        ((-w, -h), (w, -h)), ((w, -h), (w, 0)), ((w, 0), (w, h)), ((w, h), (-w, h)), ((-w, h), (-w, 0)),
        ((-w, 0), (-w, -h)), ((-w, 0), (w, 0)),
    ):  # fmt: skip
        out.append(_line((cx + a[0], cy + a[1]), (cx + b[0], cy + b[1]), 3.4, "#e2483d"))
    out.append(f'<circle cx="{_n(cx + w + 6)}" cy="{_n(cy + h)}" r="2.2" fill="#e2483d"/>')
    for (x, y), leg in zip(at, p.legs, strict=True):
        out.append(_text(x, y + (6 if y < cy else -6), leg.pin or "", 4.4, "#dff3f8", bold=True))
    return "".join(out) + _dots(at)


def _upright(p: PartOnBreadboard, at: list[Point]) -> str:
    """A sensor that stands on its pins, from above. Its front is at the top of the drawing."""
    x0, y0, x1, y1 = _box(p)
    cx = (x0 + x1) / 2
    if p.component_id == "hc-sr04":
        thin = 1.6 / PITCH * U
        out = [_rect(x0, y1 - thin - 4, x1, y1 - 4, "#1f56a8", 0.5, 'stroke="#8fb4ea" stroke-width="0.6"')]
        out.append(_rect(at[0][0] - 5, y1 - 5, at[-1][0] + 5, at[0][1] + 4, "#16191c", 1))
        for middle in (x0 + 38, x1 - 38):  # the two round eyes
            eye = 8.0 / PITCH * U
            out.append(_rect(middle - eye, y0, middle + eye, y1 - thin - 4, "#c3cad0", 2, 'stroke="#5b6a74"'))
            out.append(_rect(middle - eye + 2, y0, middle + eye - 2, y0 + 5, "#2a3036", 1))
    else:
        fill = "#f1f4f5" if p.component_id.startswith("dht22") else "#3f86d8"
        out = [_rect(x0, y0, x1, y1, fill, 1.5, 'stroke="#5b6a74" stroke-width="0.8"')]
        out += [_rect(x0 + 8 + 9 * n, y0, x0 + 13 + 9 * n, y0 + 6, "#5b6a74", 0.5) for n in range(5)]
    name = "HC-SR04" if p.component_id == "hc-sr04" else p.name.split()[0]
    out.append(_text(cx, y0 - 5, f"{p.ref} {name}, looks this way ↑", 5, bold=True, halo=True))
    ink = (
        "#ffffff"
        if p.component_id.startswith("dht11")
        else _INK
        if p.component_id == "hc-sr04"
        else "#16222b"
    )
    for (x, y), leg in zip(at, p.legs, strict=True):
        out.append(
            _text(
                x,
                y - 4,
                leg.pin or "",
                4.4,
                ink,
                "start",
                turn=-90,
                bold=True,
                halo=p.component_id == "hc-sr04",
            )
        )
    return "".join(out) + _dots(at)


def _box(p: PartOnBreadboard) -> tuple[float, float, float, float]:
    x0, y0, x1, y1 = p.body
    return x0 * U, -y1 * U, x1 * U, -y0 * U


def _button(p: PartOnBreadboard, at: list[Point]) -> str:
    x0, y0, x1, y1 = _box(p)
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    legs = "".join(_line(q, (q[0], cy + (9 if q[1] > cy else -9))) for q in at)
    return (
        legs + _rect(x0, cy - 11.8, x1, cy + 11.8, "#4a545c", 2, f'stroke="{_SOFT}" stroke-width="0.6"')
        + f'<circle cx="{_n(cx)}" cy="{_n(cy)}" r="6.6" fill="#20262b" stroke="#9aa7b0" stroke-width="0.8"/>'
        + _dots(at)
    )  # fmt: skip


def _pin_names(p: PartOnBreadboard, at: list[Point], color: str = _INK, below: bool | None = None) -> str:
    """Names beside the legs of a transistor or trimmer, on the side away from its body."""
    y0, y1 = _box(p)[1], _box(p)[3]
    if below is None:
        below = p.form != "power_transistor" or not p.turned
    y = y1 + 3.6 if below else y0 - 3.6
    return "".join(
        _text(x, y, leg.pin or "", 3.9 if len(leg.pin or "") > 2 else 4.6, color, bold=True, halo=True)
        for (x, _), leg in zip(at, p.legs, strict=True)
    )


def _transistor(p: PartOnBreadboard, at: list[Point]) -> str:
    x0, y0, x1, y1 = _box(p)
    cx = (x0 + x1) / 2
    r = (x1 - x0) / 2
    # The flat side is at the bottom, or at the top if it is turned.
    flat, sweep = (y0, 0) if p.turned else (y1, 1)
    cy = y1 - r if p.turned else y0 + r
    half = math.sqrt(max(0.0, r * r - (flat - cy) ** 2))
    path = f"M {_n(cx - half)} {_n(flat)} A {_n(r)} {_n(r)} 0 1 {sweep} {_n(cx + half)} {_n(flat)} Z"
    return (
        f'<path d="{path}" fill="#2a3036" stroke="{_SOFT}" stroke-width="0.8"/>'
        + _dots(at)
        + _pin_names(p, at)
    )


def _power_transistor(p: PartOnBreadboard, at: list[Point]) -> str:
    x0, y0, x1, y1 = _box(p)
    tab = (y1 - 5, y1) if p.turned else (y0, y0 + 5)
    return (
        _rect(x0, y0, x1, y1, "#2a3036", 1, f'stroke="{_SOFT}" stroke-width="0.8"')
        + _rect(x0, tab[0], x1, tab[1], "#b9c3ca", 0) + _dots(at) + _pin_names(p, at)
    )  # fmt: skip


def _trimmer(p: PartOnBreadboard, at: list[Point]) -> str:
    x0, y0, x1, y1 = _box(p)
    screw = (x0 + 4 if p.turned else x1 - 4), (y0 + 4 if not p.turned else y1 - 4)
    return (
        _rect(x0, y0, x1, y1, "#2b62ad", 1, 'stroke="#9dbce6" stroke-width="0.6"')
        + f'<circle cx="{_n(screw[0])}" cy="{_n(screw[1])}" r="2.8" fill="#d8b04a" stroke="#6d5410" '
        f'stroke-width="0.5"/>' + _line((screw[0] - 2, screw[1]), (screw[0] + 2, screw[1]), 0.7, "#6d5410")
        + _dots(at) + _pin_names(p, at)
    )  # fmt: skip


def _module(p: PartOnBreadboard, at: list[Point]) -> str:
    x0, y0, x1, y1 = _box(p)
    chip = p.form == "chip"
    fill = "#23282d" if chip else "#0f5a6b"
    cy = (y0 + y1) / 2
    out = [_rect(x0, y0, x1, y1, fill, 2, 'stroke="#7fb6c4" stroke-width="0.8" fill-opacity="0.94"')]
    if chip:
        x, sweep = (x1, 0) if p.turned else (x0, 1)
        out.append(
            f'<path d="M {_n(x)} {_n(cy - 4)} A 4 4 0 0 {sweep} {_n(x)} {_n(cy + 4)}" fill="#7d8890"/>'
        )
    elif "nano" in p.component_id or "pico" in p.component_id:
        out.append(
            _rect(x0 - 5, cy - 9, x0 + 14, cy + 9, "#b9c3ca", 1.5, 'stroke="#5b6a74" stroke-width="0.6"')
        )
        out.append(_text(x0 + 4.5, cy, "USB", 5, "#16222b", turn=-90))
    for (x, y), leg in zip(at, p.legs, strict=True):
        if leg.pin:
            up = y < cy
            out.append(
                _text(
                    x, y + (4.4 if up else -4.4), leg.pin, 4.6, "#dff3f8", "end" if up else "start", turn=-90
                )
            )
    usb = "nano" in p.component_id or "pico" in p.component_id
    left = x0 + (14 if usb else 6)
    lines = _wrap(f"{p.ref} {p.name}", max(8, int((x1 - left) / 3.3)))
    size = min(6.0, (y1 - y0 - 40) / len(lines) / 1.15) if y1 - y0 > 50 else min(6.0, 14 / len(lines))
    for n, line in enumerate(lines):
        y = cy + (n - (len(lines) - 1) / 2) * size * 1.15
        out.append(_text((left + x1) / 2, y, line, size, "#ffffff", bold=True))
    return "".join(out) + _dots(at)


def _row_module(p: PartOnBreadboard, at: list[Point]) -> str:
    x0, y0, x1, y1 = _box(p)
    out = [_rect(x0, y0, x1, y1, "#173d77", 2, 'stroke="#8fb4ea" stroke-width="0.8" fill-opacity="0.93"')]
    module = row_module(p.component_id)
    if "oled" in p.component_id:
        out.append(
            _rect(x0 + 4, y0 + 10, x1 - 4, y1 - 32, "#07090b", 1, 'stroke="#5d7390" stroke-width="0.5"')
        )
        middle = (y0 + 10 + y1 - 32) / 2
    else:
        middle = (y0 + y1 - 26) / 2
    lines = _wrap(f"{p.ref} {p.name}", max(10, int((x1 - x0) / 3.1)))
    for n, line in enumerate(lines):
        out.append(
            _text((x0 + x1) / 2, middle + (n - (len(lines) - 1) / 2) * 6.6, line, 5.4, "#ffffff", bold=True)
        )
    for (x, y), leg in zip(at, p.legs, strict=True):
        out.append(_text(x, y - 4.4, leg.pin or "", 4.8, "#e4efff", "start", turn=-90))
    if module and not module.sources:
        out.append(_text((x0 + x1) / 2, y0 + 5, "size may differ", 3.8, "#c9dcf7"))
    return "".join(out) + _dots(at)


def _label(p: PartOnBreadboard, at: list[Point]) -> str:
    """The name next to a small part, where it hides no hole."""
    if p.form in ("module", "chip", "row_module", "upright"):
        return ""
    x0, y0, x1, y1 = _box(p)
    (ax, ay), (bx, by) = at[0], at[1]
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    if p.form == "led":
        # The second leg is A, the plus side.
        return _text(cx, cy - 6.4, p.ref, 5.2, "#101418", bold=True) + _text(
            bx, cy + 6, "+", 6, "#101418", bold=True
        )
    if p.form == "can":
        return _text(cx, y0 - 3.4, f"{p.ref} {p.value}", 4.8, bold=True, halo=True)
    if p.form == "resistor":
        if abs(ay - by) > abs(ax - bx):  # standing: to the right
            return _text(x1 + 2, cy - 2.6, p.ref, 5, anchor="start", bold=True, halo=True) + _text(
                x1 + 2,
                cy + 2.8,
                p.value.replace(" ohm", " Ω").replace(" kohm", " kΩ"),
                4.2,
                anchor="start",
                halo=True,
            )
        value = p.value.replace("kohm", "kΩ").replace("Mohm", "MΩ").replace("ohm", "Ω")
        return _text(cx, y0 - 3.6, f"{p.ref} {value}", 4.8, bold=True, halo=True)
    if p.form == "buzzer":
        return _text(
            cx, cy + 8.5 if p.legs[0].hole.name[0] == "f" else cy - 8.5, p.ref, 5, "#ffffff", bold=True
        )
    if p.form == "digit":
        return _text(x1 + 2, y0 + 4, p.ref, 5, anchor="start", bold=True, halo=True)
    if p.form == "ir_receiver":
        return _text(cx, y0 - 3.6 if p.turned else y1 + 3.6, p.ref, 5, bold=True, halo=True)
    if p.form == "button":
        return _text(cx, cy, p.ref, 4.6, "#ffffff", bold=True)
    if p.form in ("transistor", "power_transistor", "trimmer", "rgb_led", "slide_switch"):
        away = p.form == "power_transistor" and p.turned
        return _text(cx, y1 + 3.6 if away else y0 - 3.6, p.ref, 5, bold=True, halo=True)
    if abs(ay - by) > abs(ax - bx):
        return _text(x1 + 2, cy, p.ref, 5, anchor="start", bold=True, halo=True)
    return _text(cx, y0 - 3.4, f"{p.ref}{f' {p.value}' if p.value else ''}", 4.8, bold=True, halo=True)


_DRAW = {
    "resistor": _resistor, "diode": _diode, "led": _led, "can": _can, "disc": _disc, "button": _button,
    "transistor": _transistor, "power_transistor": _power_transistor, "trimmer": _trimmer, "module": _module,
    "chip": _module, "row_module": _row_module, "thermistor": _thermistor, "photocell": _photocell,
    "buzzer": _buzzer, "tilt": _tilt, "rgb_led": _rgb_led, "ir_receiver": _ir_receiver,
    "slide_switch": _slide_switch, "digit": _digit, "upright": _upright,
}  # fmt: skip


# --- What stays beside ----------------------------------------------------------------------------


def _wrap(text: str, width: int) -> list[str]:
    lines = [""]
    for word in text.split():
        if lines[-1] and len(lines[-1]) + len(word) + 1 > width:
            lines.append("")
        lines[-1] = f"{lines[-1]} {word}".strip()
    return lines


class _Cards:
    """Cards for the parts beside the board: what brings signals and power on the left, others on
    the right."""

    def __init__(self, plan: BreadboardPlan) -> None:
        self.at: dict[tuple[str, str], tuple[Point, int]] = {}  # where a wire starts, and in which direction
        self.drawings: list[str] = []
        self.box = [0.0, 0.0, 0.0, 0.0]
        targets: dict[tuple[str, str], Point] = {}
        for w in plan.wires:
            for one, other in ((w.a, w.b), (w.b, w.a)):
                if one.ref and one.pin and other.hole:
                    targets[one.ref, one.pin] = _at(other.hole, plan.size)
        shown = [b for b in plan.beside if b.pins]
        left = [b for b in shown if b.brings_power]
        right = [b for b in shown if b not in left]
        width = (COLUMNS[plan.size] + 1.7) * U
        # Wires from one side to the other go around the lower edge of the breadboard, not over its parts.
        sides = {b.ref: b in left for b in shown}
        across = [
            (w.a, w.b) if sides[w.a.ref] else (w.b, w.a)
            for w in plan.wires
            if w.a.ref and w.b.ref and sides[w.a.ref] != sides[w.b.ref]
        ]
        gap = max(GAP * U, (len(across) + 3) * LANE)
        self.last: dict[tuple[str, str], int] = {}  # these pins come last on their cards, in this order
        natural = {b.ref: [p.id for p in get_part(b.component_id).pins] for b in right}
        across.sort(key=lambda ends: (ends[1].ref or "", natural[ends[1].ref or ""].index(ends[1].pin or "")))
        self._note(end for _, end in across)
        self._column(right, targets, width + gap, -1, plan)
        across.sort(key=lambda ends: self.at[ends[1].ref or "", ends[1].pin or ""][0][1])
        self._note(end for end, _ in across)
        self._column(left, targets, -0.7 * U - gap - CARD * U, 1, plan)
        self.lanes = {(one.ref, one.pin, two.ref, two.pin): n for n, (one, two) in enumerate(across)}
        ends = [self.at[e.ref or "", e.pin or ""][0][1] for pair in across for e in pair]
        lowest = 4.7 * U + (plan.boards - 1) * BOARD_STEP * U
        self.floor = max([lowest, *ends]) + 2 * LANE
        if across:
            self.box[3] = max(self.box[3], self.floor + len(across) * LANE)

    def _note(self, ends: Iterable[WireEndAt]) -> None:
        for end in ends:
            self.last.setdefault((end.ref or "", end.pin or ""), len(self.last))

    def around(self, one: WireEndAt, two: WireEndAt) -> str | None:
        """The way of a wire from a card on the left to one on the right. In this order none cross."""
        for a, b in ((one, two), (two, one)):
            lane = self.lanes.get((a.ref, a.pin, b.ref, b.pin))
            if lane is not None:
                (ax, ay), (bx, by) = (
                    self.at[a.ref or "", a.pin or ""][0],
                    self.at[b.ref or "", b.pin or ""][0],
                )
                off, r = (len(self.lanes) - lane + 1) * LANE, 5
                x0, x1, y = ax + off, bx - off, self.floor + lane * LANE
                return (
                    f"M {_n(ax)} {_n(ay)} H {_n(x0 - r)} Q {_n(x0)} {_n(ay)} {_n(x0)} {_n(ay + r)} "
                    f"V {_n(y - r)} Q {_n(x0)} {_n(y)} {_n(x0 + r)} {_n(y)} H {_n(x1 - r)} "
                    f"Q {_n(x1)} {_n(y)} {_n(x1)} {_n(y - r)} V {_n(by + r)} "
                    f"Q {_n(x1)} {_n(by)} {_n(x1 + r)} {_n(by)} H {_n(bx)}"
                )
        return None

    def _column(
        self, parts: list[PartBeside], targets: dict[tuple[str, str], Point], x: float, way: int,
        plan: BreadboardPlan,
    ) -> None:  # fmt: skip
        def height_of(b: PartBeside) -> float:
            return 12 + 6.5 * len(_wrap(b.name, 26)) + _LINE * U * len(b.pins)

        def level(b: PartBeside) -> float:
            ys = [targets[b.ref, p][1] for p in b.pins if (b.ref, p) in targets]
            return sum(ys) / len(ys) if ys else 0.0

        parts = sorted(parts, key=level)
        whole = sum(height_of(b) for b in parts) + 12 * max(0, len(parts) - 1)
        middle = -5.5 * U + (plan.boards - 1) * BOARD_STEP * U / 2
        y = middle - whole / 2
        for b in parts:
            high = height_of(b)
            names = _wrap(b.name, 26)
            out = [
                _rect(x, y, x + CARD * U, y + high, "var(--bb-card,#eef2f4)", 4, f'stroke="{_SOFT}"'),
                _text(x + 6, y + 8, b.ref, 7, anchor="start", bold=True),
            ]
            out += [
                _text(x + 6, y + 16 + 6.5 * n, line, 5, _SOFT, anchor="start") for n, line in enumerate(names)
            ]
            # In the order in which the wires leave, so that few of them cross.
            pins = sorted(
                b.pins, key=lambda p: (self.last.get((b.ref, p), -1), targets.get((b.ref, p), (0, 0))[1], p)
            )
            for n, pin in enumerate(pins):
                py = y + 12 + 6.5 * len(names) + _LINE * U * (n + 0.5)
                px = x + CARD * U if way > 0 else x
                self.at[b.ref, pin] = (px, py), way
                out.append(_text(px - way * 6, py, pin, 6, anchor="end" if way > 0 else "start", bold=True))
                out.append(f'<circle cx="{_n(px)}" cy="{_n(py)}" r="2.6" fill="{_LEG}"/>')
            words = escape(f"{b.ref}: {b.name}. {b.why}")
            self.drawings.append(
                f'<g class="bb-card" data-ref="{escape(b.ref)}"><title>{words}</title>{"".join(out)}</g>'
            )
            self.box = [
                min(self.box[0], x), min(self.box[1], y), max(self.box[2], x + CARD * U),
                max(self.box[3], y + high),
            ]  # fmt: skip
            y += high + 12


# --- Wires ----------------------------------------------------------------------------------------


def _wire(w: JumperWire, cards: _Cards, size: str) -> str:
    ends: list[tuple[Point, int, HoleAt | None]] = []
    for end in (w.a, w.b):
        if end.hole:
            ends.append((_at(end.hole, size), 0, end.hole))
        else:
            point, way = cards.at[end.ref or "", end.pin or ""]
            ends.append((point, way, None))
    (a, way_a, hole_a), (b, way_b, hole_b) = ends
    if hole_a and hole_b:
        far = math.dist(a, b)
        bend = min(26.0, 1.5 + far * 0.1)
        mx, my = (a[0] + b[0]) / 2, (a[1] + b[1]) / 2
        # To the right for wires that go up or down, and towards the middle of the board for the others.
        nx, ny = (b[1] - a[1]) / (far or 1), -(b[0] - a[0]) / (far or 1)
        if nx < -0.3 or (abs(nx) <= 0.3 and ny > 0):
            nx, ny = -nx, -ny
        cx, cy = mx + 2 * bend * nx, my + 2 * bend * ny
        path = f"M {_n(a[0])} {_n(a[1])} Q {_n(cx)} {_n(cy)} {_n(b[0])} {_n(b[1])}"
    elif around := cards.around(w.a, w.b):
        path = around
    else:

        def pull(point: Point, way: int, hole: HoleAt | None, other: Point) -> Point:
            if hole is None:
                return point[0] + way * max(30.0, abs(other[0] - point[0]) * 0.35), point[1]
            low = hole.beside_row == "a" or not hole.beside_row and hole.name[0] <= "e"
            reach = 14 + abs(other[0] - point[0]) * 0.12
            return point[0] + (-10 if other[0] < point[0] else 10), point[1] + (reach if low else -reach)

        c, d = pull(a, way_a, hole_a, b), pull(b, way_b, hole_b, a)
        path = f"M {_n(a[0])} {_n(a[1])} C {_n(c[0])} {_n(c[1])} {_n(d[0])} {_n(d[1])} {_n(b[0])} {_n(b[1])}"
    color = WIRE_COLORS[w.color]
    tips = "".join(
        f'<circle cx="{_n(p[0])}" cy="{_n(p[1])}" r="2.5" fill="{color}" stroke="var(--bb-halo,#5b6a74)" '
        'stroke-width="0.7"/>'
        for p in (a, b)
    )
    halo = "var(--bb-halo-black,#5b6a74)" if w.color == "black" else "var(--bb-halo,#5b6a74)"
    return (
        f'<path d="{path}" fill="none" stroke="{halo}" stroke-width="4" '
        'stroke-linecap="round"/>'
        f'<path d="{path}" fill="none" stroke="{color}" stroke-width="2.7" stroke-linecap="round"/>'
        f'<path class="bb-grip" d="{path}" fill="none" stroke="transparent" stroke-width="9"/>{tips}'
    )


# --- The whole picture ----------------------------------------------------------------------------


def _items(plan: BreadboardPlan, cards: _Cards) -> Iterator[str]:
    parts = {p.ref: p for p in plan.parts}
    for n, step in enumerate(plan.steps):
        if step.wire is None:
            p = parts[step.refs[0]]
            at = [_at(leg.hole, plan.size) for leg in p.legs]
            inside, what = _DRAW[p.form](p, at) + _label(p, at), f' data-ref="{escape(p.ref)}"'
        else:
            inside, what = _wire(plan.wires[step.wire], cards, plan.size), f' data-wire="{step.wire}"'
        words = escape(f"{step.title}. {' '.join(step.text)}")
        yield (
            f'<g class="bb-item" data-step="{n}"{what} tabindex="0" role="button" aria-label="{words}">'
            f"<title>{words}</title>{inside}</g>"
        )


def draw(plan: BreadboardPlan) -> str:
    cards = _Cards(plan)
    x0, y0, x1, y1 = cards.box
    x0, x1 = min(x0, -0.7 * U), max(x1, (COLUMNS[plan.size] + 1.7) * U)
    tops = [-p.body[3] * U for p in plan.parts]
    y0 = min(y0, -15.7 * U, *tops)
    y1 = max(y1, 4.7 * U + (plan.boards - 1) * BOARD_STEP * U)
    box = f"{_n(x0 - 8)} {_n(y0 - 16)} {_n(x1 - x0 + 16)} {_n(y1 - y0 + 40)}"
    boards = "".join(_board(plan, n + 1) for n in range(plan.boards))
    items = list(_items(plan, cards))
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" class="bb" viewBox="{box}" role="group" '
        f'aria-label="Breadboard from above" font-family="system-ui,sans-serif">{boards}'
        f"{''.join(cards.drawings)}{''.join(items)}</svg>"
    )
