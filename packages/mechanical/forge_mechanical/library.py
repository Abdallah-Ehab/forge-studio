"""Unit-aware access to the standard-library generators."""

import inspect
from typing import Annotated, Any, Literal, get_args, get_origin

from build123d import Part as Solid
from forge_core.errors import NotFound, ValidationFailed
from forge_core.schemas import Model, Params, ParamValue
from forge_core.units import Quantity, q

from forge_mechanical.stdlib import GENERATORS, Generator


class GeneratorParam(Model):
    name: str
    kind: Literal["length", "angle", "number", "integer", "text"]
    default: ParamValue


class GeneratorInfo(Model):
    name: str
    title: str
    category: str
    description: str
    simplified: str
    default_material: str
    params: list[GeneratorParam]


_KINDS: dict[Any, Literal["number", "integer", "text"]] = {float: "number", int: "integer", str: "text"}


def _params(generator: Generator) -> list[GeneratorParam]:
    out = []
    for p in inspect.signature(generator.fn).parameters.values():
        if get_origin(p.annotation) is Annotated:
            unit = get_args(p.annotation)[1]
            kind = "length" if unit == "mm" else "angle"
            out.append(GeneratorParam(name=p.name, kind=kind, default=q(p.default, unit)))
        else:
            out.append(GeneratorParam(name=p.name, kind=_KINDS[p.annotation], default=p.default))
    return out


def list_generators() -> list[GeneratorInfo]:
    return [
        GeneratorInfo(
            name=g.name,
            title=g.title,
            category=g.category,
            description=g.description,
            simplified=g.simplified,
            default_material=g.default_material,
            params=_params(g),
        )
        for g in sorted(GENERATORS.values(), key=lambda g: (g.category, g.name))
    ]


def generate(name: str, params: Params) -> tuple[Solid, Params]:
    """Build a part. Returns it with the full parameter set, defaults included."""
    generator = GENERATORS.get(name)
    if generator is None:
        raise NotFound(f"no generator named {name!r}", {"known": sorted(GENERATORS)})
    known = {p.name: p for p in _params(generator)}
    unknown = sorted(set(params) - set(known))
    if unknown:
        raise ValidationFailed(f"{name} has no parameter {unknown}", {"known": sorted(known)})

    full: Params = {n: params.get(n, p.default) for n, p in known.items()}
    plain: dict[str, Any] = {}
    for n, value in full.items():
        kind = known[n].kind
        if kind in ("length", "angle"):
            unit = "mm" if kind == "length" else "deg"
            if not isinstance(value, Quantity) or not value.is_compatible(unit):
                raise ValidationFailed(f"{n!r} must be a quantity such as {{'value': 5, 'unit': '{unit}'}}")
            plain[n] = value.m_as(unit)
        else:
            types = {"number": (int, float), "integer": (int,), "text": (str,)}[kind]
            if isinstance(value, bool) or not isinstance(value, types):
                raise ValidationFailed(f"{n!r} must be of kind {kind}")
            plain[n] = value
    try:
        return generator.fn(**plain), full
    except ValueError as exc:
        raise ValidationFailed(f"{name}: {exc}") from exc
    except Exception as exc:  # OCCT raises its own exception types on impossible geometry
        raise ValidationFailed(f"{name} can't be built with these dimensions: {exc}") from exc
