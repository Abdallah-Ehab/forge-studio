import math
import shutil
from pathlib import Path

import pytest
from forge_core.schemas import Circuit, Params
from forge_core.units import q
from forge_electronics.board import (
    RULES,
    Board,
    Track,
    Via,
    dangerous,
    fingerprint,
    follow,
    net_needs,
    overlap,
    part_boxes,
    placed_pads,
    placement_problems,
    track_width,
    turned,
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
from forge_electronics.board_verify import CopperReport, compare, parse
from forge_electronics.circuit import add_component
from forge_electronics.kicad import export_kicad
from forge_electronics.reference import dc_motor, led_mosfet, pan_tilt, rail, wire

needs_kicad = pytest.mark.skipif(shutil.which("kicad-cli") is None, reason="needs kicad-cli")


def button_led() -> Circuit:
    c = Circuit()
    add_component(c, "meanwell-gst25a05", "PS1")
    add_component(c, "pushbutton-generic", "SW1")
    add_component(c, "resistor-generic", "R1", q("330 ohm"))
    add_component(c, "kingbright-wp7113id", "D1")
    wire(c, {"5V": "PS1.V+ SW1.1", "SW": "SW1.2 R1.1", "LED": "R1.2 D1.A", "GND": "D1.K PS1.V-"})
    rail(c, "5V", "5 V")
    return c


def traffic_light() -> Circuit:
    c = Circuit()
    add_component(c, "arduino-nano", "U1")
    add_component(c, "meanwell-gst60a12", "PS1")
    add_component(c, "pushbutton-generic", "SW1")
    add_component(c, "capacitor-electrolytic-generic", "C1", q("47 uF"))
    add_component(c, "capacitor-ceramic-generic", "C2", q("100 nF"))
    nets = {
        "12V": "PS1.V+ U1.VIN C1.+",
        "5V": "U1.5V C2.1",
        "BTN": "SW1.1 U1.D5",
        "GND": "PS1.V- U1.GND C1.- SW1.2 C2.2",
    }
    for n, pin in enumerate(("D2", "D3", "D4"), 1):
        add_component(c, "resistor-generic", f"R{n}", q("330 ohm"))
        add_component(c, "kingbright-wp7113id", f"D{n}")
        nets |= {f"OUT{n}": f"U1.{pin} R{n}.1", f"LED{n}": f"R{n}.2 D{n}.A"}
        nets["GND"] += f" D{n}.K"
    wire(c, nets)
    rail(c, "12V", "12 V")
    return c


def motor_driver() -> Circuit:
    c = Circuit()
    supply: Params = {"output_voltage": q("7.5 V"), "max_current": q("3 A")}
    add_component(c, "generic-dc-source", "PS1", params=supply)
    add_component(c, "arduino-nano", "U1")
    add_component(c, "pololu-drv8833-carrier", "U2")
    add_component(c, "pololu-1101", "M1")
    add_component(c, "capacitor-electrolytic-generic", "C1", q("220 uF"))
    nets = {
        "VM": "PS1.V+ U2.VIN C1.+ U1.VIN", "GND": "PS1.V- U1.GND U2.GND C1.-", "MA1": "U2.AOUT1 M1.M1",
        "MA2": "U2.AOUT2 M1.M2", "A1": "U1.D5 U2.AIN1", "A2": "U1.D6 U2.AIN2", "5V": "U1.5V U2.SLP",
    }  # fmt: skip
    wire(c, nets)
    rail(c, "VM", "7.5 V")
    return c


def finished(circuit: Circuit, rules: str = "board_maker") -> Board:
    board = Board(width=50, height=50, circuit=Circuit(), rules=rules)  # type: ignore[arg-type]
    assert not follow(board, circuit).missing
    assert place_and_size(board, True)
    result = route(board, seconds=60)
    assert not result.unrouted and not result.stopped, result
    return board


def copper(board: Board, clearance: float | None = None) -> CopperReport:
    gap = RULES[board.rules].clearance if clearance is None else clearance
    return compare(board_text(board, "x"), board.circuit, ORIGIN, clearance=gap)


@pytest.fixture(scope="module")
def lamp() -> Board:
    return finished(button_led())


def test_width_follows_ipc_2221() -> None:
    # The worked example of the source: 3 A, 10 degrees, 1 oz, outside: 53.8 mil. And 11.8 mil for 1 A.
    assert track_width(3) == pytest.approx(53.8 * 0.0254, rel=0.02)
    assert track_width(1) == pytest.approx(11.8 * 0.0254, rel=0.03)


def test_currents_of_nets() -> None:
    board = Board(width=50, height=50, circuit=Circuit())
    follow(board, motor_driver())
    needs = net_needs(board)
    assert needs["MA1"].amps == 1.6 and "M1" in needs["MA1"].why
    # The motor's stall current and one assumed ampere for the Nano.
    assert needs["VM"].amps == pytest.approx(2.6, abs=0.01) and "1 A for U1" in needs["VM"].why
    assert needs["GND"].amps == needs["VM"].amps
    assert needs["A1"].amps is None and needs["A1"].width == RULES["board_maker"].track
    board.currents["A1"] = 2
    assert net_needs(board)["A1"].width == pytest.approx(0.8)
    follow(board, button_led())
    # A button can't pass more than its rating, whatever the supply could give.
    assert net_needs(board)["5V"].amps == pytest.approx(0.05)


def test_danger() -> None:
    circuit = button_led()
    assert not dangerous(circuit)
    circuit.rails[0].voltage = q("230 V")
    assert dangerous(circuit) == ["net 5V has 230 V"]
    circuit = Circuit()
    add_component(circuit, "generic-dc-source", "PS1", params={"output_voltage": q("0.4 kV")})
    assert dangerous(circuit) == ["PS1 has 400 V"]


def test_turning_is_anticlockwise() -> None:
    assert turned(1, 0, 90) == (0, -1)  # y points down
    assert turned(0, 1, 90) == (1, 0)
    assert turned(1, 2, 180) == (-1, -2)


@pytest.mark.parametrize("circuit", [button_led, traffic_light, motor_driver, led_mosfet, dc_motor])
def test_boards_without_help(circuit: object, tmp_path: Path) -> None:
    board = finished(circuit())  # type: ignore[operator]
    assert not placement_problems(board)
    report = copper(board)
    assert not report.missing and not report.shorts and not report.tight
    assert report.smallest_gap is not None and report.smallest_gap >= 0.2 - 1e-3
    if shutil.which("kicad-cli"):
        assert drc(board, tmp_path) == []


def drc(board: Board, folder: Path) -> list[str]:
    export_kicad(board.circuit, folder, "test", footprint_names(board), project_settings(board))
    report = run_drc(write_board(board, folder, "test")[0])
    assert report.ran
    return [f"{v.severity} {v.type}: {v.description} {v.items}" for v in report.violations]


def test_connectors_are_at_the_edge_and_capacitors_near_their_chip() -> None:
    board = Board(width=50, height=50, circuit=Circuit())
    follow(board, traffic_light())
    assert place_and_size(board, True)
    supply = board.part("PS1")
    assert supply
    outward = turned(0, 1, supply.rotation)
    distance = {
        (1, 0): board.width - supply.x, (-1, 0): supply.x, (0, 1): board.height - supply.y, (0, -1): supply.y,
    }[round(outward[0]), round(outward[1])]  # fmt: skip
    assert distance < 7
    pads = placed_pads(board)
    cap = next(p for p in pads if p.ref == "C2" and p.net == "5V")
    pin = next(p for p in pads if p.ref == "U1" and p.net == "5V")
    assert math.dist((cap.x, cap.y), (pin.x, pin.y)) < 12


def test_pan_tilt(tmp_path: Path) -> None:
    """The largest example: surface parts, 3 A tracks and 56 pads of modules."""
    board = finished(pan_tilt())
    report = copper(board)
    assert not report.missing and not report.shorts and not report.tight
    if shutil.which("kicad-cli"):
        assert not [v for v in drc(board, tmp_path) if v.startswith("error")]


def test_nothing_stands_on_the_sockets_of_an_uno() -> None:
    circuit = Circuit()
    add_component(circuit, "arduino-uno-r3", "U1")
    add_component(circuit, "generic-dc-source", "PS1")
    add_component(circuit, "towerpro-sg90", "M1")
    wire(circuit, {"5V": "PS1.V+ U1.5V M1.VCC", "GND": "PS1.V- U1.GND M1.GND", "SIG": "U1.D9 M1.SIG"})
    board = finished(circuit)
    uno, *others = (part_boxes(board)[ref] for ref in ("U1", "PS1", "M1"))
    assert len(uno) == 4
    assert not any(overlap(a, b) > 0.01 for a in uno for other in others for b in other)


def test_etched_at_home() -> None:
    board = finished(button_led(), "home_etching")
    assert min(t.width for t in board.tracks) >= 0.5
    assert copper(board).smallest_gap >= 0.5 - 1e-3  # type: ignore[operator]
    assert {t.layer for t in board.tracks} == {"bottom"} and not board.vias


def test_the_checker_finds_faults(lamp: Board) -> None:
    """It must not repeat what the router believes."""
    assert not copper(lamp).missing
    broken = lamp.model_copy(deep=True)
    gone = broken.tracks.pop(0)
    assert {m.net for m in copper(broken).missing} == {gone.net}

    # A track with the right name in the file, but between the wrong pads.
    pads = {(p.ref, p.pin): p for p in placed_pads(lamp)}
    a, b = pads["R1", "1"], pads["R1", "2"]
    short = lamp.model_copy(deep=True)
    short.tracks.append(Track(net="SW", layer="top", width=0.3, points=[(a.x, a.y), (b.x, b.y)]))
    assert copper(short).shorts == ["LED and SW"]

    # On the other side of the board, a surface track that passes a hole's pad still touches it, but a via
    # that is only near is too close.
    near = lamp.model_copy(deep=True)
    near.vias.append(Via(net="GND", x=a.x, y=a.y - a.h / 2 - 0.45, diameter=0.7, drill=0.3))
    found = copper(near)
    assert ("GND", "SW") in found.tight and found.smallest_gap == pytest.approx(0.1, abs=0.01)


def test_the_checker_knows_loose_pins() -> None:
    board = finished(motor_driver())
    pads = [p for p in placed_pads(board) if p.ref == "U1" and p.net is None]
    a = next(p for p in pads if p.pin == "D12")
    b = next(p for p in pads if p.pin == "D11")
    board.tracks.append(Track(net="A1", layer="top", width=0.3, points=[(a.x, a.y), (b.x, b.y)]))
    assert copper(board).shorts == ["U1.D11, which isn't connected and U1.D12, which isn't connected"]


@needs_kicad
def test_kicad_finds_the_same_faults(lamp: Board, tmp_path: Path) -> None:
    broken = lamp.model_copy(deep=True)
    broken.ground_pour = False
    net = broken.tracks.pop(0).net
    found = drc(broken, tmp_path)
    assert any("unconnected_items" in v and net in v for v in found)


def test_impossible_boards_are_reported() -> None:
    board = Board(width=20, height=10, circuit=Circuit())
    follow(board, traffic_light())
    assert not place(board, tries=1)
    assert placement_problems(board)

    # A wall of mounting holes between two pads leaves no way.
    walled = Board(width=40, height=30, circuit=Circuit())
    follow(walled, button_led())
    assert place(walled, tries=1)
    pad = next(p for p in placed_pads(walled) if p.ref == "R1")
    walled.holes = []
    blocked = RULES["board_maker"]
    ring = [
        Track(net="GND", layer=layer, width=0.6, points=[(pad.x + x, pad.y + y) for x, y in square])
        for layer in ("top", "bottom")
        for square in [[(-1.6, -1.6), (1.6, -1.6), (1.6, 1.6), (-1.6, 1.6), (-1.6, -1.6)]]
    ]  # fmt: skip
    walled.tracks = ring  # type: ignore[assignment]
    result = route(walled, keep={"GND"}, seconds=20)
    assert pad.net in {net for net, _, _ in result.unrouted}
    assert pad.net in {m.net for m in copper(walled).missing}
    assert not copper(walled).shorts and blocked.clearance == 0.2


def test_time_and_stop() -> None:
    board = Board(width=50, height=50, circuit=Circuit())
    follow(board, traffic_light())
    assert place_and_size(board, True)
    result = route(board, seconds=60, stopped=lambda: True)
    assert result.stopped == "it was stopped"
    # What is kept is finished and clean, and the rest is reported.
    report = copper(board)
    assert not report.shorts and not report.tight
    assert {m.net for m in report.missing} == {net for net, _, _ in result.unrouted}


def test_following_the_circuit(lamp: Board) -> None:
    board = lamp.model_copy(deep=True)
    circuit = button_led()
    assert fingerprint(circuit) == fingerprint(board.circuit)
    circuit.components[0].position = None
    circuit.nets[1].name = "PRESSED"
    assert fingerprint(circuit) != fingerprint(board.circuit)
    change = follow(board, circuit)
    assert not change.new and not change.gone and not change.unrouted
    assert "PRESSED" in {t.net for t in board.tracks} and not copper(board).missing
    circuit = button_led()
    circuit.components = [c for c in circuit.components if c.ref != "D1"]
    for net in circuit.nets:
        net.pins = [p for p in net.pins if p.ref != "D1"]
    change = follow(board, circuit)
    assert change.gone == ["D1"] and set(change.unrouted) == {"LED", "GND"}


def test_corner_holes() -> None:
    assert [(h.x, h.y) for h in corner_holes(40, 30)] == [(4.5, 4.5), (35.5, 4.5), (4.5, 25.5), (35.5, 25.5)]


def test_file_format(lamp: Board) -> None:
    text = board_text(lamp, 'a "name" \\ with (signs)')
    tree = parse(text)
    assert tree[0] == "kicad_pcb"
    title = next(x for x in tree if x[0] == "title_block")
    assert title[1][1] == 'a "name" \\ with (signs)'
    assert text == board_text(lamp, 'a "name" \\ with (signs)')
    with pytest.raises(ValueError):
        parse("(a (b)")


@needs_kicad
def test_gerbers(lamp: Board, tmp_path: Path) -> None:
    pcb = write_board(lamp, tmp_path, "lamp")[0]
    out = tmp_path / "gerbers"
    out.mkdir()
    assert make_gerbers(pcb, out) == ""
    drill = next(p for p in out.iterdir() if p.name.endswith("-PTH.drl") and "NPTH" not in p.name).read_text()
    holes = sum(line.startswith("X") for line in drill.splitlines())
    assert holes == sum(1 for p in placed_pads(lamp) if p.drill) + len(lamp.vias)


def test_print_at_real_size(lamp: Board) -> None:
    bottom, top = print_svg(lamp, "bottom"), print_svg(lamp, "top")
    assert f'width="{lamp.width + 10:g}mm"' in bottom and "50 mm when printed at 100 %" in bottom
    assert "scale(-1 1)" in top and "scale(-1 1)" not in bottom
    assert ">D1<" in print_svg(lamp, "parts")
