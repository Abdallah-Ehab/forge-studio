"""The named parameters of a part, with what is known about their limits, for changing them by hand."""

import ast
import inspect
from functools import cache
from typing import Any, Literal

from forge_core.errors import ValidationFailed
from forge_core.schemas import Model, Params, ParamValue
from forge_core.units import Quantity
from pydantic import Field

from forge_mechanical.library import list_generators
from forge_mechanical.stdlib import GENERATORS
from forge_mechanical.stdlib.fasteners import CLEARANCE
from forge_mechanical.stdlib.motors import NEMA

Kind = Literal["length", "angle", "number", "integer", "boolean", "text"]


class Dimension(Model):
    name: str
    kind: Kind
    value: ParamValue
    minimum: float | None = Field(default=None, description="In the unit of `value`")
    above_minimum: bool = Field(default=False, description="The minimum itself isn't allowed")
    maximum: float | None = Field(default=None, description="In the unit of `value`")
    choices: list[str] | None = None


# Limits that hold whatever the other dimensions are, in mm or degrees. The generators check the rest.
_MAX_TEETH = 400  # more takes minutes to build
_RANGES: dict[tuple[str, str], tuple[float, float]] = {
    ("spur_gear", "teeth"): (1, _MAX_TEETH),
    ("spur_gear", "pressure_angle"): (14.5, 30),
    ("gt2_pulley", "teeth"): (12, _MAX_TEETH),
    ("belt_loop", "teeth_a"): (1, _MAX_TEETH),
    ("belt_loop", "teeth_b"): (1, _MAX_TEETH),
    ("servo_horn", "arms"): (1, 8),
}
_MAY_BE_NEGATIVE = {"backlash", "fit_clearance"}  # an interference fit
_CHOICES = {"size": list(CLEARANCE), "frame": list(NEMA), "profile": ["2020", "2040"]}


@cache
def _above_zero(generator: str) -> frozenset[str]:
    """The parameters that the generator itself requires to be positive."""
    tree = ast.parse(inspect.getsource(GENERATORS[generator].fn))
    calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)]
    return frozenset(k.arg for c in calls if ast.unparse(c.func) == "positive" for k in c.keywords if k.arg)


def generator_dimensions(generator: str, parameters: Params) -> list[Dimension]:
    info = next(g for g in list_generators() if g.name == generator)
    out = []
    for p in info.params:
        d = Dimension(name=p.name, kind=p.kind, value=parameters.get(p.name, p.default))
        unit = {"length": "mm", "angle": "deg"}.get(p.kind)

        def shown(limit: float, d: Dimension = d, unit: str | None = unit) -> float:
            """In the unit in which the user sees the value."""
            if unit is None or not isinstance(d.value, Quantity):
                return limit
            return round(Quantity(value=limit, unit=unit).m_as(d.value.unit), 9)

        if limits := _RANGES.get((generator, p.name)):
            d.minimum, d.maximum = shown(limits[0]), shown(limits[1])
        elif p.name in _above_zero(generator):
            d.minimum, d.above_minimum = 0, True
        elif p.kind == "length" and p.name not in _MAY_BE_NEGATIVE:
            d.minimum = 0
        if p.kind == "text":
            d.choices = _CHOICES.get(p.name)
        out.append(d)
    return out


def _literal(node: ast.expr | None, constants: dict[str, Any]) -> Any:
    """The value of a default that is written out or names a constant, else None."""
    if isinstance(node, ast.Name):
        return constants.get(node.id)
    try:
        value = ast.literal_eval(node) if node else None
    except (ValueError, TypeError, SyntaxError):
        return None
    return value if isinstance(value, bool | int | float | str) else None


def script_dimensions(source: str, parameters: Params) -> tuple[list[Dimension], list[str]]:
    """What `build(...)` in a script takes, and the names of those whose present value can't be told.

    Nothing is run. A script says nothing about limits.
    """
    tree = ast.parse(source)
    build = next(
        (n for n in reversed(tree.body) if isinstance(n, ast.FunctionDef) and n.name == "build"), None
    )
    if build is None:
        return [], []
    constants = {
        target.id: _literal(n.value, {})
        for n in tree.body
        if isinstance(n, ast.Assign)
        for target in n.targets
        if isinstance(target, ast.Name)
    }
    args = [*build.args.args, *build.args.kwonlyargs]
    gap: list[ast.expr | None] = [None] * (len(build.args.args) - len(build.args.defaults))
    defaults = [*gap, *build.args.defaults, *build.args.kw_defaults]
    values: Params = {}
    unknown, whole = [], set()
    for arg, default in zip(args, defaults, strict=True):
        value = parameters.get(arg.arg, _literal(default, constants))
        if value is None:
            unknown.append(arg.arg)
            continue
        values[arg.arg] = value
        if arg.annotation is not None and ast.unparse(arg.annotation) == "int":
            whole.add(arg.arg)
    if build.args.kwarg:
        values = {**values, **parameters}
    return [Dimension(name=n, kind=_kind(v, n in whole), value=v) for n, v in values.items()], unknown


def _kind(value: ParamValue, whole: bool) -> Kind:
    if isinstance(value, Quantity):
        return "angle" if value.is_compatible("deg") and not value.is_compatible("mm") else "length"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, str):
        return "text"
    return "integer" if whole else "number"


def checked(d: Dimension, value: ParamValue) -> ParamValue:
    """The new value for a dimension. Raises ValidationFailed, in words for the user, if it can't be."""
    unit = d.value.unit if isinstance(d.value, Quantity) else ""
    if isinstance(d.value, Quantity):
        if not isinstance(value, Quantity) or not value.is_compatible(unit):
            what = "an angle" if d.kind == "angle" else "a length"
            raise ValidationFailed(f"{d.name} needs {what} with a unit, such as {d.value}")
        number = value.m_as(unit)
    elif d.kind in ("text", "boolean"):
        kind = str if d.kind == "text" else bool
        if not isinstance(value, kind):
            raise ValidationFailed(f"{d.name} must be {'a text' if kind is str else 'on or off'}")
        if d.choices and value not in d.choices:
            raise ValidationFailed(f"{d.name} must be one of {', '.join(d.choices)}")
        return value
    else:
        if isinstance(value, bool) or not isinstance(value, int | float):
            raise ValidationFailed(f"{d.name} must be a number without a unit")
        if float(value).is_integer() and isinstance(d.value, int):
            value = int(value)  # the script may count with it
        if d.kind == "integer" and not isinstance(value, int):
            raise ValidationFailed(f"{d.name} must be a whole number")
        number = value
    if d.minimum is not None and (number <= d.minimum if d.above_minimum else number < d.minimum):
        words = "more than" if d.above_minimum else "at least"
        raise ValidationFailed(f"{d.name} must be {words} {d.minimum:g} {unit}".rstrip())
    if d.maximum is not None and number > d.maximum:
        raise ValidationFailed(f"{d.name} must be at most {d.maximum:g} {unit}".rstrip())
    return value
