"""A wrong pin order ruins a board, so the pads of every part are compared with its drawing, written down here
again."""

from forge_core.schemas import ComponentCategory
from forge_parts import all_parts, get_part
from forge_parts.footprints import (
    GRID,
    Footprint,
    footprint_choices,
    get_footprint,
    known_parts,
    wire_choices,
)


def shape(part_id: str, choice: str | None = None) -> Footprint:
    found = get_footprint(part_id, choice or footprint_choices(part_id)[0])
    assert found
    return found


def columns(part_id: str) -> tuple[str, str]:
    """Pins of a module from top to bottom, left and right column, as it is drawn. "-" has no pin."""
    pads = sorted(shape(part_id).pads, key=lambda p: p.y)
    left = min(p.x for p in pads)
    return (
        " ".join(p.pin or "-" for p in pads if p.x == left),
        " ".join(p.pin or "-" for p in pads if p.x != left),
    )


def upside_down(column: str) -> str:
    return " ".join(column.split()[::-1])


def row(part_id: str) -> list[str | None]:
    return [p.pin for p in sorted(shape(part_id).pads, key=lambda p: (p.x, p.y))]


def test_every_part_is_complete() -> None:
    parts = {p.id: p for p in all_parts()}
    assert set(known_parts()) <= set(parts)
    for part_id in known_parts():
        pins = {p.id for p in parts[part_id].pins}
        for choice in footprint_choices(part_id):
            found = shape(part_id, choice)
            assert {p.pin for p in found.pads if p.pin} == pins, (part_id, choice)
            assert found.sources and found.verified
            first = found.pads[0]
            assert abs(first.x / GRID - round(first.x / GRID)) < 1e-3
            for n, a in enumerate(found.pads):
                assert a.drill == 0 or min(a.w, a.h) - a.drill >= 0.5  # copper around the hole
                for b in found.pads[n + 1 :]:
                    gap = max(abs(a.x - b.x) - (a.w + b.w) / 2, abs(a.y - b.y) - (a.h + b.h) / 2)
                    assert gap > 0.19 or a.number == b.number, (part_id, choice, a.number, b.number)
                assert any(c[0] <= a.x <= c[2] and c[1] <= a.y <= c[3] for c in found.courtyards)


def test_parts_without_a_footprint() -> None:
    electric = [p for p in all_parts() if p.category is not ComponentCategory.MECHANICAL]
    assert "gct-usb4085" in {p.id for p in electric if not footprint_choices(p.id)}
    assert get_footprint("gct-usb4085", "dip-16") is None
    assert wire_choices(get_part("gct-usb4085")) == ["terminal-6", "header-6"]
    assert get_footprint("gct-usb4085", "terminal-6")
    assert wire_choices(get_part("arduino-nano")) == []  # so many wires are no terminal


def test_nano_from_above() -> None:
    """The figure in section 5 of Arduino's datasheet has the USB socket at the top; ours is at the bottom."""
    left, right = columns("arduino-nano")
    assert upside_down(right) == "D13 3V3 - A0 A1 A2 A3 A4 A5 A6 A7 5V RESET GND VIN"
    assert upside_down(left) == "D12 D11 D10 D9 D8 D7 D6 D5 D4 D3 D2 GND RESET D0 D1"


def test_uno_from_above() -> None:
    """Arduino's pinout, page 1, TOP VIEW. KiCad's footprint is its mirror image."""
    left, right = columns("arduino-uno-r3")
    assert left == "- IOREF RESET 3V3 5V GND GND VIN A0 A1 A2 A3 A4 A5"
    assert right == "A5 A4 AREF GND D13 D12 D11 D10 D9 D8 D7 D6 D5 D4 D3 D2 D1 D0"
    ys = sorted(p.y for p in shape("arduino-uno-r3").pads if p.x > 0)
    # The famous odd gap between D7 and D8.
    assert round(ys[10] - ys[9], 2) == 4.06
    # The sockets are beyond the end with SCL: USB on the side of the digital pins, power next to it.
    usb, power = shape("arduino-uno-r3").keep_clear
    assert usb[0] > 0 > power[2] and max(usb[3], power[3]) < ys[0]


def test_pico_and_esp32_from_above() -> None:
    left, right = columns("raspberry-pi-pico")
    assert left == "GP0 GP1 GND GP2 GP3 GP4 GP5 GND GP6 GP7 GP8 GP9 GND GP10 GP11 GP12 GP13 GND GP14 GP15"
    assert right.startswith("VBUS VSYS GND 3V3_EN 3V3 ADC_VREF GP28 AGND GP27 GP26 RUN GP22 GND")
    assert right.endswith("GP21 GP20 GP19 GP18 GND GP17 GP16")
    j2, j3 = columns("esp32-devkitc-32e")
    assert j2 == "3V3 EN VP VN IO34 IO35 IO32 IO33 IO25 IO26 IO27 IO14 IO12 GND IO13 D2 D3 CMD 5V"
    assert j3 == "GND IO23 IO22 TX RX IO21 GND IO19 IO18 IO5 IO17 IO16 IO4 IO0 IO2 IO15 D1 D0 CLK"
    # The parts library numbers the same headers.
    for pin in get_part("esp32-devkitc-32e").pins:
        header, _, number = (pin.footprint_pad or "").partition("-")
        assert (j2 if header == "J2" else j3).split()[int(number) - 1] == pin.id


def test_drivers_from_above() -> None:
    assert columns("pololu-a4988-carrier") == (
        "GND VDD 1B 1A 2A 2B GND VMOT",
        "DIR STEP SLEEP RESET MS3 MS2 MS1 ENABLE",
    )
    assert columns("pololu-drv8825-carrier") == (
        "GND FAULT A2 A1 B1 B2 GND VMOT",
        "DIR STEP SLEEP RESET MODE2 MODE1 MODE0 ENBL",
    )
    # BIGTREETECH's manual shows EN at the top left, which is this drawing turned by 180 degrees.
    left, right = columns("tmc2209-stepstick")
    assert upside_down(right) == "EN MS1 MS2 PDN_UART PDN_UART - STEP DIR"
    assert upside_down(left) == "VM GND A2 A1 B1 B2 VIO GND"
    # Pololu's drawing shows the print on the bottom, with GND VIN OUT B1 on its left: our right.
    assert columns("pololu-drv8833-carrier") == (
        "GND VMM BIN1 BIN2 AIN2 AIN1 SLP FLT",
        "GND VIN BOUT1 BOUT2 AOUT2 AOUT1 AISEN BISEN",
    )
    xs = {p.x for p in shape("pololu-drv8833-carrier").pads}
    assert round(max(xs) - min(xs), 2) == 10.16


def test_small_parts() -> None:
    # Flat side or front at the bottom of the drawing, from left to right.
    assert row("2n3904") == ["E", "B", "C"]
    assert row("2n7000") == ["S", "G", "D"]
    assert row("irlz44n") == ["G", "D", "S"]
    for diode in ("1n4007", "1n5819", "1n5822", "1n4148", "kingbright-wp7113id"):
        assert row(diode) == ["K", "A"]
        assert [t.text for t in shape(diode).labels] == ["K"]
        assert shape(diode).labels[0].x < shape(diode).pads[0].x
    assert row("capacitor-electrolytic-generic") == ["+", "-"]
    assert shape("capacitor-electrolytic-generic").labels[0].text == "+"
    assert row("potentiometer-generic") == ["2", "W", "1"]
    button = {(p.pin, p.x > 0) for p in shape("pushbutton-generic").pads}
    corners = {(p.pin, p.y > 0) for p in shape("pushbutton-generic").pads}
    assert len(button) == 4 and corners == {("1", False), ("2", True)}


def test_chips_count_against_the_clock() -> None:
    """Pads run down the left side and up the right one; the pins are those of the datasheets."""
    for part_id, order in {
        "uln2003a": "1B 2B 3B 4B 5B 6B 7B E COM 7C 6C 5C 4C 3C 2C 1C",
        "drv8871": "GND IN2 IN1 ILIM VM OUT1 PGND OUT2 PGND",
        "as5600": "VDD5V VDD3V3 OUT GND PGO SDA SCL DIR",
        "ina219": "IN+ IN- GND VS SCL SDA A0 A1",
        "ams1117-3.3": "GND OUT VIN OUT",
        "lm2596s-5.0": "VIN OUT GND FB ON_OFF GND",
        "ao3400a": "G S D",
        "drv5023bi": "VCC OUT GND",
        "l298n": "SENSE_A OUT1 OUT2 VS IN1 EN_A IN2 GND VSS IN3 EN_B IN4 OUT3 OUT4 SENSE_B",
    }.items():
        assert [p.pin for p in shape(part_id).pads] == order.split(), part_id
    dip = shape("uln2003a").pads
    assert dip[0].x < 0 and dip[0].y == min(p.y for p in dip) and dip[7].x < 0 < dip[8].x
    assert dip[8].y == max(p.y for p in dip)


def test_wires_have_names() -> None:
    servo = shape("towerpro-mg996r")
    assert servo.id == "header-3" and [p.pin for p in servo.pads] == ["SIG", "VCC", "GND"]
    supply = shape("meanwell-lrs-50-12")
    assert supply.leaves_board and supply.for_wires
    assert [(t.text, t.x) for t in supply.labels] == [(p.pin, p.x) for p in supply.pads]
    assert any("mains" in note for note in supply.notes)
    assert [p.pin for p in shape("28byj-48-5v").pads] == ["COM", "A", "B", "C", "D"]


def test_everyday_parts() -> None:
    # The flat side of a TO-92, or the lens of the receiver, is at the bottom of the drawing.
    for part_id, order in {
        "pn2222a": "E B C", "2n3906": "E B C", "bc547b": "C B E", "bc557b": "C B E", "tmp36": "VS OUT GND",
        "ds18b20": "GND DQ VDD", "ir-receiver-tsop38238": "OUT GND VS", "irlb8721": "G D S",
        "irfz44n": "G D S",
        "irf520n": "G D S", "kingbright-wp154a4": "R K B G", "kingbright-wp7113qbc-d": "K A",
        "slide-switch-generic": "NC COM NO", "buzzer-passive-cem-1203": "+ -",
    }.items():  # fmt: skip
        assert [p.pin for p in sorted(shape(part_id).pads, key=lambda p: p.x)] == order.split(), part_id
    # Kingbright's drawing from the front: 10 9 8 7 6 above, 1 2 3 4 5 below.
    pads = sorted(shape("seven-segment-sc56-11ewa").pads, key=lambda p: (p.y, p.x))
    assert [p.pin for p in pads] == "G F CC A B E D CC C DP".split()
    # Songle's drawing: 2 mm from the shared contact to the coil, then 12.2 mm to the others; 12 mm apart.
    relay = {p.pin: p for p in shape("relay-songle-srd-05vdc").pads}
    assert (
        round(relay["A1"].x - relay["COM"].x, 1) in (1.9, 2.0)
        and round(relay["NO"].x - relay["A1"].x, 1) == 12.2
    )
    assert round(abs(relay["NO"].y - relay["NC"].y)) == 12 and relay["A1"].y * relay["A2"].y < 0
    memory = shape("at24c32").pads
    assert [p.pin for p in memory] == "A0 A1 A2 GND SDA SCL WP VCC".split()


def test_every_part_that_is_soldered_has_a_footprint() -> None:
    """The servo driver has too many pins for a header; it is connected with wires."""
    missing = {
        p.id
        for p in all_parts()
        if p.category is not ComponentCategory.MECHANICAL and not footprint_choices(p.id)
    }
    assert missing == {"gct-usb4085", "adafruit-815"}
