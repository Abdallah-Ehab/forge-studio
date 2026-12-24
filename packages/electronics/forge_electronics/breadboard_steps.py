"""The plan in words: what to push where, in which order, and what to watch out for."""

from collections.abc import Callable

from forge_core.schemas import Circuit
from forge_parts import get_part
from forge_parts.footprints import row_module

from forge_electronics.board import SAFE_VOLTS as DEADLY_VOLTS
from forge_electronics.board import Board, NetNeed, motor_amps, net_needs, nets_of
from forge_electronics.breadboard import (
    BOARD_STEP,
    HOLES,
    MOST_AMPS,
    RAIL_Y,
    SAFE_AMPS,
    SAFE_VOLTS,
    TILT_SOURCE,
    BoardSize,
    BreadboardPlan,
    BuildStep,
    Hole,
    HoleAt,
    JumperWire,
    Leg,
    PartOnBreadboard,
    WireColor,
    WireEndAt,
    is_thick,
    mains_in,
    resistor_bands,
    volts_in,
)
from forge_electronics.breadboard_place import Layout, lay_out
from forge_electronics.circuit import find_component, quantity
from forge_electronics.kicad import value_text

SIGNAL_COLORS: tuple[WireColor, ...] = ("yellow", "green", "blue", "white", "purple", "grey", "brown")
_FIRST = ("module", "chip", "row_module")
_FLAT = ("resistor", "diode")
_BY_HEIGHT = (
    "thermistor", "disc", "photocell", "button", "slide_switch", "transistor", "ir_receiver", "digit",
    "trimmer", "led", "rgb_led", "buzzer", "can", "tilt", "power_transistor", "upright",
)  # fmt: skip
GENERAL = [
    "Work with the power off, and pull the USB plug too.",
    "In the middle, the five holes a to e with the same number are connected, and so are f to j. Nothing "
    "goes over the gap.",
    "The long rails are connected along the board. For a rail, any free hole near the given column will do. "
    "Go by the printed + and -, because their order differs between makers.",
]


def _colors(circuit: Circuit, layout: Layout) -> dict[str, WireColor]:
    """Black for ground, red for the main supply, orange for another supply, and the others by turns."""
    out: dict[str, WireColor] = {}
    turn = 0
    supplies = {r.net for r in circuit.rails}
    for net in circuit.nets:
        if net.kind == "ground":
            out[net.name] = "black"
        elif net.name == layout.rails.plus:
            out[net.name] = "red"
        elif net.kind == "power" or net.name in supplies:
            out[net.name] = "orange"
        elif any(w.net == net.name for w in layout.wires):
            out[net.name] = SIGNAL_COLORS[turn % len(SIGNAL_COLORS)]
            turn += 1
    return out


def _parts(circuit: Circuit, layout: Layout) -> list[PartOnBreadboard]:
    nets, out = nets_of(circuit), []
    for ref, seat in layout.seats.items():
        item, part = find_component(circuit, ref), get_part(find_component(circuit, ref).component_id)
        form = layout.shapes[ref].form
        x0, y0, x1, y1 = seat.body
        out.append(
            PartOnBreadboard(
                ref=ref,
                component_id=part.id,
                name=part.name,
                value=value_text(item, part) if value_text(item, part) != part.name else "",
                form=form,
                legs=[
                    Leg(pin=pin, pad=pad, hole=HoleAt.of(hole), net=nets.get((ref, pin or "")))
                    for pad, pin, hole in seat.legs
                ],
                body=(round(x0, 3), round(y0, 3), round(x1, 3), round(y1, 3)),
                bands=resistor_bands(item) if form == "resistor" else [],
                turned=seat.turned,
            )
        )
    return out


def part_sources(plan: BreadboardPlan) -> list[str]:
    """Where the sizes and the pin orders of its small modules come from."""
    found = [url for p in plan.parts if (m := row_module(p.component_id)) for url in m.sources]
    if any(p.form == "tilt" for p in plan.parts):
        found.append(TILT_SOURCE)
    return list(dict.fromkeys(found))


# --- Steps ----------------------------------------------------------------------------------------


def _leg(part: PartOnBreadboard, pin: str) -> str:
    return next(leg.hole.text for leg in part.legs if leg.pin == pin)


def _part_text(p: PartOnBreadboard) -> list[str]:
    side = {False: "row a", True: "row j"}
    at = [f"{leg.pin} in {leg.hole.text}" for leg in p.legs]
    match p.form:
        case "resistor":
            rings = [f"Its rings are {', '.join(p.bands)}."] if p.bands else []
            if p.bands[-1:] == ["brown"]:
                rings[0] += " This value only exists with five rings."
            return [
                *rings,
                f"One leg in {p.legs[0].hole.text}, the other in {p.legs[1].hole.text}. It doesn't matter "
                "which way round.",
            ]
        case "led":
            return [
                f"The long leg (A) in {_leg(p, 'A')}, the short leg (K, at the flat side) in {_leg(p, 'K')}.",
                "The other way round it stays dark.",
            ]
        case "diode":
            return [f"The end with the stripe (K) in {_leg(p, 'K')}, the other end (A) in {_leg(p, 'A')}."]
        case "can":
            return [
                f"The long leg (+) in {_leg(p, '+')}, the leg at the stripe (-) in {_leg(p, '-')}.",
                "Never the other way round: it can burst. Check that the voltage printed on it is higher "
                "than that of your supply.",
            ]
        case "disc" | "thermistor" | "photocell":
            return [
                f"One leg in {p.legs[0].hole.text}, the other in {p.legs[1].hole.text}, either way round."
            ]
        case "tilt":
            return [
                f"One leg in {p.legs[0].hole.text}, the other in {p.legs[1].hole.text}, either way round.",
                "It stands upright. Tilt the whole breadboard to try it.",
            ]
        case "buzzer":
            return [
                f"Put it over the gap, with plus (+) in {_leg(p, '+')} and minus (-) in {_leg(p, '-')}.",
                "Look for the + printed on it. The plus leg is often the longer one.",
                "Its legs may be a little closer together than the holes. Bend them apart carefully.",
            ]
        case "rgb_led":
            return [
                f"The longest leg is K (minus), in {_leg(p, 'K')}. The single leg next to it is R, in "
                f"{_leg(p, 'R')}. On its other side come B in {_leg(p, 'B')} and G in {_leg(p, 'G')}.",
                "Spread the four legs a little. If green and blue are the wrong way round later, yours has "
                "them swapped: swap their two wires.",
            ]
        case "ir_receiver":
            return [
                f"The round lens points to {side[p.turned]}. Then its legs are: {', '.join(at)}.",
                "Others that look the same can have their legs in another order. Compare them with the data "
                "sheet of yours.",
            ]
        case "slide_switch":
            return [
                f"Its legs: {', '.join(at)}. COM is the one in the middle.",
                "If it switches the wrong way round, turn it around. If its legs don't fit the holes, yours "
                "has another distance between them: solder short wires to it.",
            ]
        case "digit":
            first = next(leg for leg in p.legs if leg.pad == "1")
            return [
                f"Put it over the gap so that you can read it, with the dot at the lower right. Pin 1 "
                f"({first.pin}) is at the lower left and goes in {first.hole.text}.",
                f"The lower legs: {', '.join(at[:5])}. The upper legs: {', '.join(at[5:][::-1])}.",
            ]
        case "upright":
            module = row_module(p.component_id)
            front = (
                "The two round eyes look" if p.component_id == "hc-sr04" else "The side with the slots looks"
            )
            text = [
                f"It stands on its pins in row j, seen from left to right: {', '.join(at)}.",
                f"{front} away from the breadboard, over its edge.",
            ]
            if module and not module.sources:
                text.append(module.note)
            if p.body[3] - RAIL_Y["+j"] > -(p.legs[0].hole.board - 1) * BOARD_STEP:
                text.append("It hides holes of the rails in front of it, so the plan doesn't use those.")
            return text
        case "button":
            legs = ", ".join(leg.hole.text for leg in p.legs)
            return [
                f"Push it in over the gap, with its four legs in {legs}.",
                "It only fits this way. Two legs on opposite sides of the gap are always connected; pressing "
                "connects the left pair with the right pair.",
            ]
        case "transistor":
            text = [f"The flat side points to {side[p.turned]}. Then its legs are: {', '.join(at)}."]
            if get_part(p.component_id).category == "sensor":
                text.append("Check the flat side twice. The wrong way round it gets hot and can break.")
            return text
        case "power_transistor":
            return [
                f"The metal back points to {side[not p.turned]}. Then its legs are: {', '.join(at)}.",
                "The metal back is connected to the middle leg, so nothing else may touch it.",
            ]
        case "trimmer":
            return [f"Its legs: {', '.join(at)}. W is the one in the middle."]
        case "row_module":
            module = row_module(p.component_id)
            text = [
                f"Push its pins in row j: {', '.join(at)}. The module hangs over the edge of the breadboard."
            ]
            if module and not module.sources:
                text.append(module.note)
            if p.component_id == "mpu6050-gy-521":
                text.append(
                    "Its row of pins usually has to be soldered on first, with the chip on the upper side."
                )
            text.append("It hides holes of the rails below it, so the plan doesn't use those.")
            return text
        case "chip":
            first = next(leg for leg in p.legs if leg.pad == "1")
            return [
                f"Put it over the gap with the notch on the {'right' if p.turned else 'left'}. Pin 1 "
                f"({first.pin}) goes in {first.hole.text}.",
                "Bend the legs straight first, and look that all of them go in.",
            ]
    named = [leg for leg in p.legs if leg.pin]
    left = min(leg.hole.name[1:].zfill(3) for leg in named)
    right = max(leg.hole.name[1:].zfill(3) for leg in named)
    corners = [
        f"{leg.pin} in {leg.hole.text}" for leg in named if leg.hole.name[1:].zfill(3) in (left, right)
    ]
    text = [f"Push it in over the gap, evenly and without force: {', '.join(corners)}."]
    if get_part(p.component_id).category == "mcu":
        text.append("Its USB socket points to the left. Don't plug the cable in yet.")
    return text


def _title(p: PartOnBreadboard) -> str:
    return f"{p.ref}: {p.name}{f', {p.value}' if p.value else ''}"


def _end_text(circuit: Circuit, end: WireEndAt) -> str:
    if end.hole:
        return end.hole.text
    name = get_part(find_component(circuit, end.ref or "").component_id).name
    return f"pin {end.pin} of {end.ref} ({name})"


def _wire_order(circuit: Circuit, layout: Layout) -> Callable[[JumperWire], tuple[int, ...]]:
    source = {
        c.ref
        for c in circuit.components
        if get_part(c.component_id).params.get("supply_kind") == "source"
    }  # fmt: skip
    rank = {"black": 1, "orange": 2, "red": 3}

    def key(w: JumperWire) -> tuple[int, ...]:
        refs = {end.ref for end in (w.a, w.b) if end.ref}
        columns = [end.hole.near or int(end.hole.name[1:]) for end in (w.a, w.b) if end.hole]
        return bool(refs & source), bool(refs), rank.get(w.color, 0), min(columns, default=0)

    return key


def _steps(circuit: Circuit, parts: list[PartOnBreadboard], wires: list[JumperWire]) -> list[BuildStep]:
    def turn(p: PartOnBreadboard) -> tuple[int, int, int]:
        column = min(leg.hole.near or int(leg.hole.name[1:]) for leg in p.legs)
        if p.form in _FIRST:
            return 0, _FIRST.index(p.form), column
        return (1, 0, column) if p.form in _FLAT else (2, _BY_HEIGHT.index(p.form), column)

    steps = [
        BuildStep(
            kind="part", title=_title(p), text=_part_text(p), refs=[p.ref],
            holes=[leg.hole for leg in p.legs],
        )
        for p in sorted(parts, key=turn)
    ]  # fmt: skip
    for n, w in enumerate(wires):
        color = w.color.capitalize()
        kind = "Bridge between two rails" if _is_bridge(w) else f"{color} wire, {w.net}"
        steps.append(
            BuildStep(
                kind="wire",
                title=kind,
                text=[f"{color} wire from {_end_text(circuit, w.a)} to {_end_text(circuit, w.b)}."],
                refs=[end.ref for end in (w.a, w.b) if end.ref],
                wire=n,
                holes=[end.hole for end in (w.a, w.b) if end.hole],
            )
        )
    return steps


def _is_bridge(w: JumperWire) -> bool:
    return all(end.hole and end.hole.beside_row for end in (w.a, w.b))


# --- What to watch out for ------------------------------------------------------------------------


def _is_load(need: NetNeed) -> bool:
    """Whether a current comes from what the parts take, and not only from what the supply could give."""
    return need.amps is not None and need.kind != "ground" and not need.why.startswith("the most that")


def _warnings(circuit: Circuit, plan: BreadboardPlan) -> list[str]:
    out = []
    used = {leg.net for p in plan.parts for leg in p.legs} | {
        w.net for w in plan.wires if w.a.hole or w.b.hole
    }  # fmt: skip
    needs = [n for n in net_needs(Board(width=50, height=50, circuit=circuit)).values() if n.net in used]
    strong = [(n.amps or 0.0, n.why) for n in needs if _is_load(n)]
    for c in circuit.components:
        if any(net.name in used and any(p.ref == c.ref for p in net.pins) for net in circuit.nets):
            strong.append((motor_amps(c) or 0.0, f"worst-case current of {c.ref}"))
    strong.sort(reverse=True)
    if strong and strong[0][0] > SAFE_AMPS:
        amps, why = strong[0]
        names = ", ".join(sorted(n.net for n in needs if n.amps and n.amps > SAFE_AMPS))
        text = (
            f"Up to {amps:.2g} A may flow in {names} ({why}). A breadboard takes about {SAFE_AMPS:g} A "
            "before its contacts get hot. "
        )
        if amps > MOST_AMPS:
            text += (
                "Take these wires around the breadboard, with a screw terminal or solder, before you use "
                "full power."
            )
        else:
            text += "Only try it for a short time, and feel whether a contact gets warm."
        out.append(text)
    volts = volts_in(circuit)
    if volts and volts[0][1] > SAFE_VOLTS:
        out.append(
            f"{volts[0][0]} has {volts[0][1]:g} V. That is too much for a breadboard, where bare metal is "
            f"easy to touch and to connect by accident. Stay below {SAFE_VOLTS:g} V."
        )
    thick = [p.ref for p in plan.parts if is_thick(find_component(circuit, p.ref))]
    if thick:
        out.append(
            f"The legs of {', '.join(thick)} are a tight fit. Push them in straight, and use the same holes "
            "only for thick legs later, because the contacts stay wider."
        )
    for b in plan.beside:
        if b.needs_adapter:
            out.append(f"{b.ref} ({b.name}) can't go on a breadboard as it is. {b.why} {b.how}")
        if b.component_id.startswith("meanwell-lrs"):
            out.append(
                f"{b.ref} has open mains terminals. They can kill. Have somebody who is trained connect "
                "and cover them, and never bring mains wires near the breadboard."
            )
    return out


def _notes(circuit: Circuit, plan: BreadboardPlan) -> list[str]:
    out = [*GENERAL]
    rails = [leg.hole for p in plan.parts for leg in p.legs if leg.hole.beside_row]
    rails += [end.hole for w in plan.wires for end in (w.a, w.b) if end.hole and end.hole.beside_row]
    if plan.size == "full" and rails:
        out.append(
            "On many large boards the rails are interrupted in the middle, where the red and blue lines "
            "have a gap. This plan works with and without that gap."
        )
    for c in circuit.components:
        part = get_part(c.component_id)
        most = quantity(c, part, "max_current", "A") if part.params.get("supply_kind") == "source" else None
        if most and most > SAFE_AMPS:
            out.append(
                f"{c.ref} can give up to {most:g} A, and a breadboard takes about {SAFE_AMPS:g} A. If a "
                "wire is in the wrong hole, that much can flow: switch off at once if something gets hot, or "
                "set a lower limit if your supply has one."
            )
    if plan.boards > 1:
        out.append("You need two breadboards, one above the other. The lower one is board 2.")
    loose = [b for b in plan.beside if b.pins and "a socket at one end" in b.why + b.how]
    if loose:
        out.append(
            f"For {', '.join(b.ref for b in loose)} you need jumper wires with a socket at one end and a pin "
            "at the other."
        )
    return out


# --- All together ---------------------------------------------------------------------------------


def too_dangerous(circuit: Circuit) -> list[str]:
    """Voltages that may never come near a breadboard."""
    high = [f"{what} has {volts:g} V" for what, volts in volts_in(circuit) if volts > DEADLY_VOLTS]
    return high + [f"{what} looks like mains voltage" for what in mains_in(circuit)]


def make_plan(
    circuit: Circuit, size: BoardSize | None = None, check: Callable[[], None] = lambda: None
) -> BreadboardPlan:
    """The whole plan. Raises NoRoom if the circuit doesn't fit. Its result still has to be checked, with
    `breadboard_check.compare`."""
    layout = lay_out(circuit, size, check)
    colors = _colors(circuit, layout)

    def end(e: Hole | tuple[str, str]) -> WireEndAt:
        return WireEndAt(hole=HoleAt.of(e)) if isinstance(e, Hole) else WireEndAt(ref=e[0], pin=e[1])

    wires = [
        JumperWire(net=w.net, color=colors.get(w.net, "yellow"), a=end(w.a), b=end(w.b)) for w in layout.wires
    ]
    wires.sort(key=_wire_order(circuit, layout))
    parts = _parts(circuit, layout)
    plan = BreadboardPlan(
        size=layout.size,
        boards=layout.boards,
        parts=parts,
        beside=layout.beside,
        wires=wires,
        steps=_steps(circuit, parts, wires),
        warnings=[],
        notes=[],
    )
    plan.warnings, plan.notes = _warnings(circuit, plan), _notes(circuit, plan)
    return plan


def board_name(plan: BreadboardPlan) -> str:
    many = "two breadboards" if plan.boards > 1 else "a breadboard"
    return f"{many} with {HOLES[plan.size]} holes{' each' if plan.boards > 1 else ''}"
