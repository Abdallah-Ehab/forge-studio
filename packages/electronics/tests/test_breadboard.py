import re

import pytest
from forge_core.schemas import Circuit
from forge_core.units import q
from forge_electronics.breadboard import (
    COLUMNS,
    HOLES,
    RAIL_Y,
    ROW_Y,
    BreadboardPlan,
    Hole,
    HoleAt,
    PartBeside,
    color_bands,
    holes_of,
    rail_columns,
    rail_nets,
    shape_for,
    strip_of,
)
from forge_electronics.breadboard_check import compare
from forge_electronics.breadboard_draw import draw
from forge_electronics.breadboard_place import NoRoom
from forge_electronics.breadboard_steps import make_plan, too_dangerous
from forge_electronics.circuit import add_component
from forge_electronics.reference import rail, wire


def lamp() -> Circuit:
    c = Circuit()
    add_component(c, "usb-c-5v-supply", "PS1")
    add_component(c, "pushbutton-generic", "SW1")
    add_component(c, "resistor-generic", "R1", q("220 ohm"))
    add_component(c, "kingbright-wp7113id", "D1")
    wire(c, {"5V": "PS1.V+ SW1.1", "SW": "SW1.2 R1.1", "LED": "R1.2 D1.A", "GND": "D1.K PS1.V-"})
    rail(c, "5V", "5 V")
    return c


def single(part_id: str, nets: dict[str, str], supply: str = "5 V", ref: str = "U1") -> Circuit:
    """One part with a supply, and a resistor so that something is on the breadboard."""
    c = Circuit()
    add_component(c, "generic-dc-source", "PS1", params={"output_voltage": q(supply)})
    add_component(c, "resistor-generic", "R1", q("1 kohm"))
    add_component(c, part_id, ref)
    wire(c, {"VCC": "PS1.V+ R1.1", "GND": "PS1.V-"} | nets)
    return c


def right(plan: BreadboardPlan, circuit: Circuit) -> None:
    report = compare(plan, circuit)
    assert report.ok, report


# --- The board itself -----------------------------------------------------------------------------


@pytest.mark.parametrize("size", ["half", "full"])
def test_the_holes_are_those_of_a_real_board(size) -> None:
    holes = [Hole(1, row, c) for row in ROW_Y for c in range(1, COLUMNS[size] + 1)]
    holes += [Hole(1, row, c) for row in RAIL_Y for c in rail_columns(size)]
    assert len(holes) == HOLES[size]
    assert all(h in holes_of(strip_of(h, size), size) for h in holes)
    strips = {strip_of(h, size) for h in holes}
    # 126 strips of five on a large board, as in its data sheet, and its rails count as interrupted.
    assert len(strips) == (60 + 4 if size == "half" else 126 + 8)
    assert sum(len(holes_of(s, size)) for s in strips) == len(holes)


def test_strips() -> None:
    assert strip_of(Hole(1, "a", 7), "half") == strip_of(Hole(1, "e", 7), "half")
    assert strip_of(Hole(1, "e", 7), "half") != strip_of(Hole(1, "f", 7), "half")
    assert strip_of(Hole(1, "+a", 3), "full") != strip_of(Hole(1, "+a", 61), "full")
    assert strip_of(Hole(1, "+a", 1), "half") == strip_of(Hole(1, "+a", 29), "half")


@pytest.mark.parametrize(
    ("ohms", "bands"),
    [
        (220, "red red brown gold"),
        (330, "orange orange brown gold"),
        (1000, "brown black red gold"),
        (10_000, "brown black orange gold"),
        (4_700, "yellow violet red gold"),
        (1_000_000, "brown black green gold"),
        (4.7, "yellow violet gold gold"),
        (0.47, "yellow violet silver gold"),
        (10, "brown black black gold"),
        (99, "white white black gold"),
        (4_990, "yellow white white brown brown"),
        (1.234, ""),
        (0, ""),
    ],
)
def test_color_bands(ohms: float, bands: str) -> None:
    assert " ".join(color_bands(ohms)) == bands


# --- Plans ----------------------------------------------------------------------------------------


def test_a_lamp_with_a_button() -> None:
    circuit = lamp()
    plan = make_plan(circuit)
    right(plan, circuit)
    assert (plan.size, plan.boards, len(plan.wires)) == ("half", 1, 4)
    assert [b.ref for b in plan.beside] == ["PS1"] and plan.beside[0].pins == ["V+", "V-"]
    # Flat parts first, then higher ones, then wires, and the supply last with plus at the very end.
    assert [s.title.split(":")[0] for s in plan.steps[:3]] == ["R1", "SW1", "D1"]
    assert [s.kind for s in plan.steps] == ["part"] * 3 + ["wire"] * 4
    assert plan.steps[-1].refs == ["PS1"] and "V+" in plan.steps[-1].text[0]
    assert {w.color for w in plan.wires if w.net == "GND"} == {"black"}
    assert {w.color for w in plan.wires if w.net == "5V"} == {"red"}
    rails = {end.hole.name for w in plan.wires for end in (w.a, w.b) if end.hole and end.hole.beside_row}
    assert rails == {"+ rail", "- rail"}
    (r1,) = [p for p in plan.parts if p.ref == "R1"]
    assert r1.bands == ["red", "red", "brown", "gold"]
    led = next(s for s in plan.steps if s.title.startswith("D1"))
    assert "long leg (A)" in led.text[0]


def test_the_same_circuit_gives_the_same_plan() -> None:
    assert make_plan(lamp()) == make_plan(lamp())


def test_a_nano_sits_over_the_gap_with_free_holes_on_both_sides() -> None:
    circuit = lamp()
    add_component(circuit, "arduino-nano", "U1")
    wire(circuit, {"5V": "U1.5V", "SW": "U1.D2", "GND": "U1.GND"})
    plan = make_plan(circuit)
    right(plan, circuit)
    nano = next(p for p in plan.parts if p.ref == "U1")
    rows = {leg.hole.name[0] for leg in nano.legs}
    assert rows == {"d", "h"} and len(nano.legs) == 30
    # Its USB socket, next to D12 and D13, is at the left end.
    assert {leg.pin for leg in nano.legs if leg.hole.name[1:] == "1"} == {"D12", "D13"}
    assert plan.steps[0].refs == ["U1"]


def test_a_chip_has_its_notch_where_the_text_says() -> None:
    circuit = single("uln2003a", {"GND": "U1.E", "IN": "R1.2 U1.1B"})
    plan = make_plan(circuit)
    right(plan, circuit)
    chip = next(p for p in plan.parts if p.ref == "U1")
    assert {leg.hole.name[0] for leg in chip.legs} == {"e", "f"}
    one = next(leg for leg in chip.legs if leg.pad == "1")
    # Seen from above with the notch on the left, pin 1 is at the bottom left.
    assert not chip.turned and one.hole.name[0] == "e"
    assert "notch on the left" in plan.steps[0].text[0]


def test_what_does_not_fit_stays_beside() -> None:
    def why(part_id: str) -> PartBeside:
        c = Circuit()
        found = shape_for(add_component(c, part_id))
        assert isinstance(found, PartBeside)
        return found

    assert "sockets" in why("arduino-uno-r3").how
    assert why("pololu-1101").why == "It has its own wires."
    assert "too thick" in why("1n5822").why
    assert "so wide" in why("esp32-devkitc-32e").why
    assert "sideways" in why("led-matrix-max7219-8x8-generic").why
    for part_id in ("as5600", "ao3400a", "ams1117-3.3", "ina219", "drv8871"):
        assert why(part_id).needs_adapter
    assert "SOIC-8" in why("as5600").how


def test_adapters_are_named_in_the_warnings() -> None:
    circuit = single("as5600", {"VCC": "U1.VDD5V", "GND": "U1.GND", "OUT": "U1.OUT R1.2"})
    plan = make_plan(circuit)
    right(plan, circuit)
    assert any("U1" in w and "adapter" in w for w in plan.warnings)


def test_rails_go_to_ground_and_the_main_supply() -> None:
    circuit = lamp()
    assert rail_nets(circuit, ["R1", "D1", "SW1"]).plus == "5V"
    assert rail_nets(circuit, []).minus is None  # nothing is on the board, so it needs no rails


def test_two_supplies_never_share_the_plus_rail() -> None:
    circuit = lamp()
    add_component(circuit, "meanwell-gst60a12", "PS2")
    add_component(circuit, "resistor-generic", "R2", q("1 kohm"))
    add_component(circuit, "kingbright-wp7113gd", "D2")
    wire(circuit, {"12V": "PS2.V+ R2.1", "L2": "R2.2 D2.A", "GND": "PS2.V- D2.K"})
    rail(circuit, "12V", "12 V")
    plan = make_plan(circuit)
    right(plan, circuit)
    on_plus = {
        w.net for w in plan.wires for end in (w.a, w.b) if end.hole and end.hole.name.startswith("+")
    }  # fmt: skip
    assert len(on_plus) == 1
    assert {w.color for w in plan.wires if w.net in ("5V", "12V")} == {"red", "orange"}


def leds(count: int) -> Circuit:
    c = Circuit()
    add_component(c, "usb-c-5v-supply", "PS1")
    nets = {"5V": "PS1.V+", "GND": "PS1.V-"}
    for n in range(1, count + 1):
        add_component(c, "resistor-generic", f"R{n}", q("330 ohm"))
        add_component(c, "kingbright-wp7113gd", f"D{n}")
        nets["5V"] += f" R{n}.1"
        nets["GND"] += f" D{n}.K"
        nets[f"L{n}"] = f"R{n}.2 D{n}.A"
    wire(c, nets)
    return c


def test_more_parts_need_a_larger_board() -> None:
    circuit = leds(14)
    plan = make_plan(circuit)
    right(plan, circuit)
    assert plan.size == "full" and plan.boards == 1
    # Each half of a rail that is used gets power, also if the rail is interrupted.
    assert any("interrupted" in n for n in plan.notes)
    with pytest.raises(NoRoom):
        make_plan(leds(25), "half")


def test_two_boards() -> None:
    circuit = Circuit()
    add_component(circuit, "usb-c-5v-supply", "PS1")
    nets = {"5V": "PS1.V+", "GND": "PS1.V-"}
    for n in range(1, 5):
        add_component(circuit, "raspberry-pi-pico", f"U{n}")
        nets["5V"] += f" U{n}.VSYS"
        nets["GND"] += f" U{n}.GND"
    wire(circuit, nets)
    plan = make_plan(circuit)
    right(plan, circuit)
    assert plan.boards == 2 and any("two breadboards" in n for n in plan.notes)
    assert "2:" in draw(plan)


# --- The check ------------------------------------------------------------------------------------


def _wire(plan: BreadboardPlan, net: str):
    return next(w for w in plan.wires if w.net == net and w.a.hole)


def test_the_check_finds_a_wire_that_is_missing() -> None:
    circuit = lamp()
    for n in range(4):
        plan = make_plan(circuit)
        del plan.wires[n]
        report = compare(plan, circuit)
        assert not report.ok and report.missing and not report.shorts


def test_the_check_finds_every_wire_in_a_wrong_strip() -> None:
    circuit = lamp()
    good = make_plan(circuit)
    for n, w in enumerate(good.wires):
        if not w.a.hole:
            continue
        plan = good.model_copy(deep=True)
        end = plan.wires[n].a
        assert end.hole
        column = int(re.sub(r"\D", "", end.hole.name))
        end.hole = HoleAt(name=f"b{column + 20}")
        assert not compare(plan, circuit).ok


def test_the_check_finds_shorts() -> None:
    circuit = lamp()
    plan = make_plan(circuit)
    led = next(p for p in plan.parts if p.ref == "D1")
    a, k = led.legs[1].hole.name, led.legs[0].hole.name
    extra = _wire(plan, "GND").model_copy(deep=True)
    assert extra.a.hole and extra.b.hole
    free = [r for r in "abde" if f"{r}{a[1:]}" not in used_holes(plan)]
    extra.a.hole = HoleAt(name=f"{free[0]}{a[1:]}")
    extra.b.hole = HoleAt(name=f"{[r for r in 'bde' if f'{r}{k[1:]}' not in used_holes(plan)][0]}{k[1:]}")
    plan.wires.append(extra)
    report = compare(plan, circuit)
    assert not report.ok and any("D1" in s for s in report.shorts)


def used_holes(plan: BreadboardPlan) -> set[str]:
    holes = {leg.hole.name for p in plan.parts for leg in p.legs}
    return holes | {end.hole.name for w in plan.wires for end in (w.a, w.b) if end.hole}


@pytest.mark.parametrize("name", ["z3", "a31", "k1", "a0", "e", "+ rail"])
def test_the_check_knows_which_holes_exist(name: str) -> None:
    circuit = lamp()
    plan = make_plan(circuit)
    end = _wire(plan, "GND").a
    end.hole = HoleAt(name=name)
    report = compare(plan, circuit)
    assert not report.ok and "there is no hole" in report.mistakes[0]


def test_the_check_finds_a_gap_in_the_rail() -> None:
    circuit = lamp()
    plan = make_plan(circuit)
    end = next(w.b for w in plan.wires if w.b.hole and w.b.hole.beside_row)
    assert end.hole
    end.hole = end.hole.model_copy(update={"near": 6})
    assert "there is no hole" in compare(plan, circuit).mistakes[0]


def test_the_check_finds_a_hole_used_twice() -> None:
    circuit = lamp()
    plan = make_plan(circuit)
    _wire(plan, "GND").a.hole = next(p for p in plan.parts if p.ref == "D1").legs[0].hole
    assert "used twice" in compare(plan, circuit).mistakes[0]


def test_the_check_finds_a_swapped_led_and_a_mirrored_chip() -> None:
    circuit = lamp()
    plan = make_plan(circuit)
    led = next(p for p in plan.parts if p.ref == "D1")
    led.legs[0].hole, led.legs[1].hole = led.legs[1].hole, led.legs[0].hole
    assert not compare(plan, circuit).ok

    circuit = single("uln2003a", {"GND": "U1.E", "IN": "R1.2 U1.1B"})
    plan = make_plan(circuit)
    chip = next(p for p in plan.parts if p.ref == "U1")
    for leg in chip.legs:  # as if somebody read the drawing from below
        row = leg.hole.name[0]
        leg.hole = HoleAt(name=("f" if row == "e" else "e") + leg.hole.name[1:])
    report = compare(plan, circuit)
    assert any("doesn't fit in its holes" in m for m in report.mistakes)


def test_the_check_finds_bare_legs_over_other_holes() -> None:
    circuit = lamp()
    plan = make_plan(circuit)
    r1 = next(p for p in plan.parts if p.ref == "R1")
    a, b = sorted(int(leg.hole.name[1:]) for leg in r1.legs)
    row = r1.legs[0].hole.name[0]
    _wire(plan, "GND").a.hole = HoleAt(name=f"{row}{(a + b) // 2}")
    assert any("lie over" in m for m in compare(plan, circuit).mistakes)


def test_the_check_is_strict_about_split_rails() -> None:
    circuit = leds(14)
    plan = make_plan(circuit)
    bridges = [
        n for n, w in enumerate(plan.wires)
        if w.a.hole and w.b.hole and w.a.hole.beside_row and w.b.hole.beside_row
    ]  # fmt: skip
    assert bridges
    del plan.wires[bridges[0]]
    assert compare(plan, circuit).missing


# --- Dangers --------------------------------------------------------------------------------------


def test_strong_currents_are_a_warning() -> None:
    circuit = single("pololu-1101", {"VCC": "M1.M1", "GND": "R1.2 M1.M2"}, "6 V", "M1")
    plan = make_plan(circuit)
    assert any("1.6 A" in w and "breadboard takes about 1 A" in w for w in plan.warnings)
    assert not make_plan(lamp()).warnings
    assert any("can give up to 3 A" in n for n in make_plan(lamp()).notes)


def test_voltages() -> None:
    def warned(volts: str) -> bool:
        c = single("kingbright-wp7113id", {"A": "R1.2 U1.A", "GND": "U1.K"}, volts)
        return any("too much for a breadboard" in w for w in make_plan(c).warnings)

    assert not warned("24 V") and warned("48 V")
    nets = {"A": "R1.2 U1.A", "GND": "U1.K"}
    assert too_dangerous(single("kingbright-wp7113id", nets, "90 V"))
    mains = lamp()
    mains.nets[0].name = "230VAC"
    mains.rails = []
    assert too_dangerous(mains) == ["net 230VAC looks like mains voltage"]
    assert not too_dangerous(lamp())


# --- The drawing ----------------------------------------------------------------------------------


def test_the_drawing_shows_holes_steps_and_ring_colours() -> None:
    plan = make_plan(lamp())
    svg = draw(plan)
    assert svg.count('class="bb-hole"') == 400
    assert re.findall(r'data-step="(\d+)"', svg) == [str(n) for n in range(len(plan.steps))]
    assert re.findall(r'data-ring="(\w+)"', svg) == ["red", "red", "brown", "gold"]
    assert 'data-led="red"' in svg
    for p in plan.parts:
        for leg in p.legs:
            assert f'data-hole="{leg.hole.key}"' in svg
