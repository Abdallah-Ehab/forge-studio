import pytest
from forge_core.schemas import PowerRail
from forge_core.units import Quantity, QuantityVec3, UnitError, parse_unit, q
from pydantic import ValidationError


def test_parse_and_convert() -> None:
    assert q("2 N*m").m_as("mN*m") == pytest.approx(2000)
    assert q("-1.5e-3 A") == Quantity(value=-1.5e-3, unit="A")
    assert q(60, "rpm").m_as("rad/s") == pytest.approx(6.283185, rel=1e-6)
    assert q("25 degC").to("kelvin").value == pytest.approx(298.15)
    assert q("5 %").m_as("dimensionless") == pytest.approx(0.05)
    assert QuantityVec3.of(1, 2, 3, "m").m_as("mm") == pytest.approx([1000, 2000, 3000])


@pytest.mark.parametrize("unit", ["", " ", "bogus", "5 V", "V**", "N*", "__import__('os')"])
def test_bad_units_rejected(unit: str) -> None:
    with pytest.raises(ValidationError):
        Quantity(value=1, unit=unit)


@pytest.mark.parametrize("value", [float("nan"), float("inf")])
def test_non_finite_rejected(value: float) -> None:
    with pytest.raises(ValidationError):
        Quantity(value=value, unit="V")


@pytest.mark.parametrize("text", ["5", "V", "5 5 V", "five V"])
def test_bad_text_rejected(text: str) -> None:
    with pytest.raises(ValueError):
        q(text)


def test_dimension_mismatch() -> None:
    with pytest.raises(ValueError):
        q("1 V").to("A")
    with pytest.raises(ValidationError):
        PowerRail(net="VCC", voltage=q("1 A"))


@pytest.mark.parametrize(
    "unit",
    [
        "m*9**9**9",
        "m**9**9**9",
        "m**(9**9**9)",
        "(9)**99**99",
        "((9)**99)**99",
        "m^9⁹⁹⁹⁹⁹⁹⁹⁹",
        "9⁹⁹⁹⁹⁹⁹⁹⁹",
        "m**999999",
    ],
)
def test_units_that_would_take_forever_are_refused(unit: str) -> None:
    with pytest.raises(UnitError):
        parse_unit(unit)


@pytest.mark.parametrize(
    "unit",
    ["kg*m^2", "kg*m**2", "g/cm^3", "V*s/rad", "1/s", "V/Hz^0.5", "m^(-1)", "(m/s)^2", "m²", "inch_H2O", "%"],
)
def test_usual_units_are_known(unit: str) -> None:
    assert parse_unit(unit)
