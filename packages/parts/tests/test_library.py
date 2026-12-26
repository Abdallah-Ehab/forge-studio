import pytest
from forge_core.errors import NotFound, ValidationFailed
from forge_core.schemas import Component, ComponentCategory
from forge_core.units import Quantity, q
from forge_parts import ParamConstraint, all_parts, get_part, search_parts, spice_library_path
from forge_parts.library import _words

PARTS = all_parts()


def ids(parts: list[Component]) -> set[str]:
    return {p.id for p in parts}


def test_library_covers_the_starter_set() -> None:
    assert len(PARTS) >= 55
    assert {p.category for p in PARTS} == set(ComponentCategory)


@pytest.mark.parametrize("part", PARTS, ids=lambda p: p.id)
def test_part_is_honest_and_complete(part: Component) -> None:
    sources = [part.datasheet_url, *part.source_urls]
    if part.verification == "verified":
        assert any(s and s.startswith(("https://", "http://")) for s in sources)
    else:
        assert part.notes, "say why it is unverified"
    assert part.description
    assert bool(part.pins) == (part.category is not ComponentCategory.MECHANICAL)
    if part.spice:
        for value in part.spice.params.values():
            assert isinstance(value, str) and value.startswith("$"), "model values must come from params"
        if part.spice.path:
            text = spice_library_path(part.spice.path).read_text().lower()
            assert f".subckt {part.spice.name} " in text


@pytest.mark.parametrize("part_id", ["pololu-1101", "pololu-998", "pololu-994", "tt-motor-1-48"])
def test_dc_motor_constants_agree_with_published_figures(part_id: str) -> None:
    def si(name: str, unit: str) -> float:
        value = get_part(part_id).params[name]
        assert isinstance(value, Quantity)
        return value.m_as(unit)

    volts, r = si("rated_voltage", "V"), si("winding_resistance", "ohm")
    i0, i_stall = si("no_load_current", "A"), si("stall_current", "A")
    ke, kt = si("back_emf_constant", "V*s/rad"), si("torque_constant", "N*m/A")
    assert volts / r == pytest.approx(i_stall, rel=0.01)
    assert (volts - i0 * r) / ke == pytest.approx(si("no_load_speed", "rad/s"), rel=0.01)
    assert kt * (i_stall - i0) == pytest.approx(si("stall_torque", "N*m"), rel=0.01)
    assert kt * i0 == pytest.approx(si("friction_torque", "N*m"), rel=0.01)


def test_search_by_constraint_converts_units() -> None:
    limits = [
        ParamConstraint(name="holding_torque", min=q("400 mN*m")),
        ParamConstraint(name="frame", equals="nema17"),
    ]
    assert ids(search_parts("stepper", ComponentCategory.MOTOR, limits)) == {"stepperonline-17hs19-2004s1"}


def test_search_words_category_and_max() -> None:
    assert ids(search_parts("ESP32")) == {"esp32-devkitc-32e"}
    assert search_parts("esp32", ComponentCategory.MOTOR) == []
    bucks = search_parts(
        "buck", ComponentCategory.POWER, [ParamConstraint(name="supply_voltage_min", max=q("5 V"))]
    )
    assert ids(bucks) == {"lm2596s-adj"}


def test_parts_without_the_parameter_do_not_match() -> None:
    found = search_parts("servo", constraints=[ParamConstraint(name="torque_voltage", max=q("5 V"))])
    assert ids(found) == {"towerpro-mg996r"}  # the other servos don't say


def test_verified_first_and_only() -> None:
    flags = [p.verification for p in search_parts()]
    assert flags == sorted(flags, reverse=True)
    assert {p.verification for p in search_parts(verified_only=True)} == {"verified"}


@pytest.mark.parametrize("limit", [q("1 V"), 0.4])
def test_incomparable_constraint_is_an_error(limit: Quantity | float) -> None:
    with pytest.raises(ValidationFailed):
        search_parts(constraints=[ParamConstraint(name="holding_torque", min=limit)])


def test_unknown_part_and_path_escape() -> None:
    with pytest.raises(NotFound):
        get_part("flux-capacitor")
    with pytest.raises(NotFound):
        spice_library_path("../library.py")


def test_results_are_copies() -> None:
    get_part("irlz44n").params.clear()
    assert get_part("irlz44n").params


@pytest.mark.parametrize(
    "limit, expected",
    [
        (ParamConstraint(name="motor_type", equals="smart_servo"), {"robotis-xl430-w250-t"}),
        (ParamConstraint(name="idle_current", max=q("1 A")), {"tmotor-air2216ii-kv920"}),
        (ParamConstraint(name="max_force", min=q("50 N")), {"actuonix-l16-100-63-12-p"}),
        (ParamConstraint(name="holding_torque", min=q("1 N*m")), {"pololu-1474"}),
        (ParamConstraint(name="dynamic_load_rating", min=q("3000 N")), {"skf-608"}),
        (ParamConstraint(name="lead", equals=q("8 mm")), {"pololu-2688", "lead-screw-tr8x8-generic"}),
    ],
)
def test_actuators_and_mechanical_parts_are_searchable(limit: ParamConstraint, expected: set[str]) -> None:
    assert ids(search_parts(constraints=[limit])) == expected


def test_mechanical_parts_are_found_by_word() -> None:
    assert "skf-608" in ids(search_parts("bearing", ComponentCategory.MECHANICAL))


@pytest.mark.parametrize(
    ("words", "first"),
    [
        ("light sensor", "photoresistor-gl5528"), ("distance", "hc-sr04"), ("ultrasonic", "hc-sr04"),
        ("beeper", "buzzer-active-tmb12a05"), ("battery", "battery-18650-samsung-25r"),
        ("9v battery", "battery-9v-block"),
        ("coin cell", "battery-cr2032"), ("neopixel", "ws2812b-ring-12"), ("humidity", "dht22-am2302"),
        ("motion", "mpu6050-gy-521"), ("movement", "pir-hc-sr501"),
        ("remote control", "ir-receiver-tsop38238"),
        ("lcd", "lcd-1602-i2c"), ("gyroscope", "mpu6050-gy-521"), ("eeprom", "at24c32"),
        ("yellow motor", "tt-motor-1-48"), ("robot car wheel", "wheel-tt-65mm"),
        ("drone motor", "tmotor-air2216ii-kv920"), ("esc", "tmotor-air-20a"), ("lipo", "lipo-3s-2200"),
        ("propeller", "tmotor-t1045"), ("radio receiver", "flysky-fs-ia6b"),
        ("l298n", "l298n-module"), ("motor driver", "l9110s-module"),
        ("water pump", "water-pump-mini-3-6v"), ("mosfet module", "mosfet-module-irf520"),
        ("plant", "soil-moisture-v1.2"), ("soil", "soil-moisture-v1.2"),
        ("line follower", "tcrt5000-module"),
        ("white led", "kingbright-wp7113qwc-d"),
        ("knob", "potentiometer-generic"), ("keyboard", "keypad-4x4"),
        ("seven segment", "seven-segment-sc56-11ewa"),
        ("magnet door", "reed-switch-generic"), ("2n2222", "pn2222a"), ("melody", "buzzer-passive-cem-1203"),
    ],
)  # fmt: skip
def test_everyday_words_find_the_right_part(words: str, first: str) -> None:
    found = [p.id for p in search_parts(words)]
    assert first in found[:6], found


def test_other_words_belong_to_parts() -> None:
    assert {*_words()} <= {p.id for p in PARTS}
