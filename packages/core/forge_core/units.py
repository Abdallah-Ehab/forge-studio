"""Physical quantities. Everything physical crosses an API boundary as `{value, unit}`."""

import re
from functools import lru_cache
from typing import Annotated, Any, Self

import pint
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, FiniteFloat, field_validator

ureg: pint.UnitRegistry = pint.UnitRegistry()


class UnitError(ValueError):
    """An unknown unit, or a conversion between different dimensions."""


_NUMBER = re.compile(r"\s*([+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?)\s*(\S.*?)\s*")

_SMALL = r"[+-]?\d{1,2}(?:\.\d{1,3})?(?![\d.])"
_EXPONENT = re.compile(rf"(?:\*\*|\^)\s*(?:{_SMALL}|\(\s*{_SMALL}\s*\))")
# After the exponents are replaced by "#": a power of a power, or a number other than 1.
_ENDLESS = re.compile(r"#\s*(?:#|\*\*|\^|[⁰¹²³⁴-⁹])|\*\*|\^|(?<![\w.])(?!1(?![\w.]))[\d.]")


@lru_cache(maxsize=2048)
def parse_unit(unit: str) -> Any:
    """Return the pint unit for `unit`, or raise ValueError."""
    if not unit.strip():
        raise UnitError("unit is empty; use a plain number for dimensionless values")
    # pint works out powers of numbers, and one like 9**9**9 would take forever.
    if len(unit) > 200 or _ENDLESS.search(_EXPONENT.sub("#", unit)):
        raise UnitError(f"unknown unit {unit[:200]!r}")
    try:
        return ureg.parse_units(unit)
    except Exception as exc:  # pint raises many unrelated types on malformed input
        raise UnitError(f"unknown unit {unit!r}") from exc


def _check_unit(unit: str) -> str:
    parse_unit(unit)
    return unit


def _factor_convert(value: float, src: str, dst: str) -> float:
    if src == dst:
        return float(value)
    try:
        return float(ureg.Quantity(value, parse_unit(src)).to(parse_unit(dst)).magnitude)
    except pint.DimensionalityError as exc:
        raise UnitError(f"cannot convert {src!r} to {dst!r}") from exc


class Quantity(BaseModel):
    """A physical value with its unit, e.g. `{"value": 0.4, "unit": "N*m"}`."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    value: FiniteFloat
    unit: str = Field(description="A unit pint understands, e.g. mm, N*m, V, rpm")

    _unit = field_validator("unit")(_check_unit)

    def to(self, unit: str) -> "Quantity":
        return Quantity(value=self.m_as(unit), unit=unit)

    def m_as(self, unit: str) -> float:
        """Magnitude expressed in `unit`. Raises ValueError if the dimensions differ."""
        return _factor_convert(self.value, self.unit, unit)

    def is_compatible(self, unit: str) -> bool:
        return parse_unit(self.unit).dimensionality == parse_unit(unit).dimensionality

    def __str__(self) -> str:
        return f"{self.value:g} {self.unit}"


def q(text: str | float, unit: str | None = None) -> Quantity:
    """Build a Quantity: `q("2 N*m")` or `q(2, "N*m")`."""
    if unit is not None:
        return Quantity(value=float(text), unit=unit)
    match = _NUMBER.fullmatch(str(text))
    if match is None:
        raise ValueError(f"expected '<number> <unit>', got {text!r}")
    return Quantity(value=float(match[1]), unit=match[2])


class QuantityVec3(BaseModel):
    """An x, y, z vector sharing one unit."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    value: Annotated[list[FiniteFloat], Field(min_length=3, max_length=3)]
    unit: str

    _unit = field_validator("unit")(_check_unit)

    @classmethod
    def of(cls, x: float, y: float, z: float, unit: str) -> Self:
        return cls(value=[x, y, z], unit=unit)

    def m_as(self, unit: str) -> list[float]:
        return [_factor_convert(v, self.unit, unit) for v in self.value]

    def is_compatible(self, unit: str) -> bool:
        return parse_unit(self.unit).dimensionality == parse_unit(unit).dimensionality


def _dimension(example: str) -> AfterValidator:
    def check[T: Quantity | QuantityVec3](value: T) -> T:
        if not value.is_compatible(example):
            raise ValueError(f"unit {value.unit!r} is not compatible with {example!r}")
        return value

    return AfterValidator(check)


Length = Annotated[Quantity, _dimension("mm")]
Mass = Annotated[Quantity, _dimension("kg")]
Duration = Annotated[Quantity, _dimension("s")]
Voltage = Annotated[Quantity, _dimension("V")]
Current = Annotated[Quantity, _dimension("A")]
Torque = Annotated[Quantity, _dimension("N*m")]
MomentOfInertia = Annotated[Quantity, _dimension("kg*m^2")]
AngularSpeed = Annotated[Quantity, _dimension("rad/s")]
LengthVec3 = Annotated[QuantityVec3, _dimension("mm")]
