"""Worked calculations whose shown formula is the one that is evaluated.

Formulas are constants in this package, never user input, because they are evaluated as Python.
"""

import re
from typing import Any

import numpy as np
import pint
from forge_core.errors import ValidationFailed
from forge_core.schemas import CalcStep, Model, ParamValue, SimCheck
from forge_core.units import Quantity, parse_unit, ureg

_FUNCTIONS = {
    "sin": np.sin,
    "cos": np.cos,
    "tan": np.tan,
    "atan": np.arctan,
    "sqrt": np.sqrt,
    "abs": abs,
    "max": max,
    "min": min,
}
_WORD = re.compile(r"[A-Za-z_]\w*")
G = Quantity(value=9.80665, unit="m/s^2")


class CalcResult(Model):
    """A calculation with its steps in order. `outputs` holds the headline values by name."""

    outputs: dict[str, ParamValue]
    derivation: list[CalcStep]
    checks: list[SimCheck] = []
    assumptions: list[str] = []


def _pretty(formula: str) -> str:
    return formula.replace("**", "^")


def _show(value: Any) -> str:
    if isinstance(value, Quantity):
        return f"({value.value:.4g} {value.unit})"
    return f"{value:.4g}" if value >= 0 else f"({value:.4g})"


class Derivation:
    """Collects steps. Each result becomes a symbol that later formulas can use."""

    def __init__(self, **symbols: Quantity | float) -> None:
        self.values: dict[str, Quantity | float] = dict(symbols)
        self.steps: list[CalcStep] = []
        self.assumptions: list[str] = []
        self.checks: list[SimCheck] = []

    def __getitem__(self, name: str) -> Quantity | float:
        return self.values[name]

    def quantity(self, name: str) -> Quantity:
        value = self.values[name]
        assert isinstance(value, Quantity)
        return value

    def number(self, name: str) -> float:
        value = self.values[name]
        assert not isinstance(value, Quantity)
        return float(value)

    def step(self, symbol: str, title: str, formula: str, unit: str | None, source: str | None = None) -> Any:
        """Evaluate `formula`, record it, and keep the result as `symbol` in `unit` (None: a plain number)."""
        names = {n for n in _WORD.findall(formula) if n in self.values}
        scope: dict[str, Any] = {"pi": np.pi, **_FUNCTIONS}
        for name in names:
            v = self.values[name]
            scope[name] = ureg.Quantity(v.value, parse_unit(v.unit)) if isinstance(v, Quantity) else v
        try:
            raw = eval(formula, {"__builtins__": {}}, scope)  # noqa: S307 - a constant of this package
            magnitude = (
                float(raw.to(parse_unit(unit) if unit else "dimensionless").magnitude)
                if isinstance(raw, pint.Quantity)
                else float(raw)
            )
        except ZeroDivisionError as exc:
            raise ValidationFailed(f"{title}: division by zero in {_pretty(formula)}") from exc
        except pint.DimensionalityError as exc:
            raise ValidationFailed(f"{title}: units don't match in {_pretty(formula)}: {exc}") from exc
        if not np.isfinite(magnitude):
            raise ValidationFailed(f"{title}: no finite result for these inputs")
        result = Quantity(value=magnitude, unit=unit) if unit else magnitude
        substitution = _WORD.sub(
            lambda m: _show(self.values[m[0]]) if m[0] in names else m[0], _pretty(formula)
        )
        self.steps.append(
            CalcStep(
                title=title,
                formula=f"{symbol} = {_pretty(formula)}",
                substitution=substitution,
                result=result,
                source=source,
            )
        )
        self.values[symbol] = result
        return result

    def assume(self, text: str) -> None:
        self.assumptions.append(text)

    def check(
        self, name: str, expected: ParamValue, actual: ParamValue, passed: bool, message: str = ""
    ) -> None:
        self.checks.append(
            SimCheck(name=name, expected=expected, actual=actual, passed=passed, message=message)
        )

    def result(self, **outputs: str) -> CalcResult:
        """`outputs` maps each output name to the symbol that holds it."""
        return CalcResult(
            outputs={name: self.values[symbol] for name, symbol in outputs.items()},
            derivation=self.steps,
            checks=self.checks,
            assumptions=self.assumptions,
        )
