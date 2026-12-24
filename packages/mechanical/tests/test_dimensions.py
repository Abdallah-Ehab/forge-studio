import pytest
from forge_core.errors import ValidationFailed
from forge_core.units import q
from forge_mechanical.dimensions import Dimension, checked, generator_dimensions, script_dimensions
from forge_mechanical.stdlib import GENERATORS


@pytest.mark.parametrize("name", sorted(GENERATORS))
def test_defaults_are_within_the_limits_and_every_text_has_choices(name: str):
    for d in generator_dimensions(name, {}):
        assert checked(d, d.value) == d.value
        free = d.name == "text"  # a name or a word that somebody writes
        assert (d.kind == "text" and not free) == bool(d.choices)


@pytest.mark.parametrize("name", sorted(GENERATORS))
def test_every_choice_is_known_to_the_generator(name: str):
    for d in generator_dimensions(name, {}):
        for choice in d.choices or []:
            try:
                GENERATORS[name].fn(**{d.name: choice})
            except ValueError as exc:  # too small for the largest motor is fine, unknown is not
                assert "must be one of" not in str(exc)


def test_limits_come_from_the_generator_and_follow_the_unit():
    dims = {d.name: d for d in generator_dimensions("plate", {"thickness": q("0.5 cm")})}
    assert dims["thickness"].above_minimum and dims["thickness"].minimum == 0
    assert not dims["centre_hole"].above_minimum and dims["centre_hole"].minimum == 0
    gear = {d.name: d for d in generator_dimensions("spur_gear", {"pressure_angle": q("0.35 rad")})}
    assert gear["pressure_angle"].maximum == pytest.approx(0.5236, abs=1e-4)
    assert gear["backlash"].minimum is None

    with pytest.raises(ValidationFailed, match="thickness must be more than 0 cm"):
        checked(dims["thickness"], q("0 mm"))
    with pytest.raises(ValidationFailed, match="needs a length with a unit"):
        checked(dims["thickness"], 5)
    with pytest.raises(ValidationFailed, match="needs a length with a unit"):
        checked(dims["thickness"], q("5 deg"))
    with pytest.raises(ValidationFailed, match="at most 400"):
        checked(gear["teeth"], 100_000)
    with pytest.raises(ValidationFailed, match="whole number"):
        checked(gear["teeth"], 20.5)


SCRIPT = """
from build123d import Box
DEPTH = 12.5
def build(width=40, depth=DEPTH, holes: int = 2, *, round_corners=True, label="A", tilt=-5.0, more=DEPTH * 2):
    return Box(width, depth, 5)
"""


def test_a_script_tells_its_parameters_without_being_run():
    dims, unknown = script_dimensions(SCRIPT, {"width": q("50 mm"), "tilt": q("5 deg")})
    assert unknown == ["more"]
    assert [(d.name, d.kind, d.value) for d in dims] == [
        ("width", "length", q("50 mm")),
        ("depth", "number", 12.5),
        ("holes", "integer", 2),
        ("round_corners", "boolean", True),
        ("label", "text", "A"),
        ("tilt", "angle", q("5 deg")),
    ]
    assert script_dimensions("def build():\n    return 1", {}) == ([], [])
    dims, _ = script_dimensions("def build(**sizes):\n    return 1", {"width": q("5 mm")})
    assert [d.name for d in dims] == ["width"]


def test_numbers_of_a_script_keep_their_kind():
    count = Dimension(name="count", kind="number", value=3)
    assert isinstance(checked(count, 4.0), int)  # it may be used in range()
    assert checked(count, 4.5) == 4.5
    with pytest.raises(ValidationFailed, match="without a unit"):
        checked(count, q("4 mm"))
    with pytest.raises(ValidationFailed, match="on or off"):
        checked(Dimension(name="round", kind="boolean", value=True), 1)
