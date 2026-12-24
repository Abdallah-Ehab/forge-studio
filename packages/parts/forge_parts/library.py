"""The curated parts library: YAML files under `data/`, checked against `forge_core.schemas.Component`.

Data files use two shorthands: pins are written "<id> <kind> [pad]" and `!q 4.7 kohm` is a Quantity.
"""

import functools
import json
import re
from collections.abc import Iterable
from pathlib import Path
from typing import Any

import yaml
from forge_core.errors import NotFound, ValidationFailed
from forge_core.schemas import Component, ComponentCategory, Model, ParamValue
from forge_core.units import Quantity, q
from pydantic import Field

from forge_parts.own import is_own, own_parts

DATA = Path(__file__).parent / "data"
_WORDS = Path(__file__).parent / "words.yaml"


class _Loader(yaml.SafeLoader):
    """SafeLoader plus the `!q` tag, where only true and false are booleans (NO and ON are pin names)."""


def _quantity(loader: yaml.SafeLoader, node: yaml.Node) -> dict[str, Any]:
    return q(str(node.value)).model_dump()


_BOOL = "tag:yaml.org,2002:bool"
_Loader.yaml_implicit_resolvers = {
    first: [(tag, regexp) for tag, regexp in resolvers if tag != _BOOL]
    for first, resolvers in yaml.SafeLoader.yaml_implicit_resolvers.items()
}
_Loader.add_implicit_resolver(_BOOL, re.compile("^(?:true|false)$"), list("tf"))
_Loader.add_constructor("!q", _quantity)


def _pin(entry: Any) -> Any:
    if not isinstance(entry, str):
        return entry
    fields = entry.split()
    if len(fields) not in (2, 3):
        raise ValueError(f"pin {entry!r} is not '<id> <kind> [pad]'")
    return {"id": fields[0], "kind": fields[1], "footprint_pad": fields[2] if len(fields) == 3 else None}


def load_file(path: Path) -> list[Component]:
    """Parse one data file."""
    raw = yaml.load(path.read_text(), Loader=_Loader)  # noqa: S506 - _Loader is a SafeLoader
    return [Component.model_validate({**r, "pins": [_pin(p) for p in r.get("pins", [])]}) for r in raw]


@functools.cache
def _library() -> dict[str, Component]:
    parts: dict[str, Component] = {}
    for path in sorted(DATA.glob("*.yaml")):
        for part in load_file(path):
            if part.id in parts:
                raise ValueError(f"{path.name}: duplicate part id {part.id!r}")
            parts[part.id] = part
    return parts


def all_parts() -> list[Component]:
    """Every part, sorted by id. These are copies, so callers may change them."""
    return [part.model_copy(deep=True) for _, part in sorted({**_library(), **own_parts()}.items())]


def get_part(part_id: str) -> Component:
    part = _library().get(part_id) or (own_parts().get(part_id) if is_own(part_id) else None)
    if part is None:
        if is_own(part_id):
            raise NotFound(
                f"your own part {part_id!r} isn't in the settings of this computer; add it again",
                {"part_id": part_id},
            )
        raise NotFound(f"no part {part_id!r} in the library", {"part_id": part_id})
    return part.model_copy(deep=True)


def spice_library_path(relative: str) -> Path:
    """Absolute path of a model file named by `SpiceModel.path`."""
    path = (DATA / relative).resolve()
    if not path.is_relative_to(DATA.resolve()) or not path.is_file():
        raise NotFound(f"no model file {relative!r} in the parts library")
    return path


class ParamConstraint(Model):
    """Limits on one parameter. Quantities match in any compatible unit."""

    name: str = Field(description="Parameter name, e.g. holding_torque")
    min: ParamValue | None = None
    max: ParamValue | None = None
    equals: ParamValue | None = None


def _magnitudes(value: ParamValue, limit: ParamValue, name: str) -> tuple[float, float]:
    if isinstance(value, Quantity) and isinstance(limit, Quantity):
        if not value.is_compatible(limit.unit):
            raise ValidationFailed(f"{name} is in {value.unit}, which can't be compared with {limit.unit}")
        return value.m_as(limit.unit), limit.value
    plain = (int, float)
    if isinstance(value, plain) and isinstance(limit, plain):
        return float(value), float(limit)
    raise ValidationFailed(
        f"{name} can't be compared: use a quantity with a unit for physical values, a plain number otherwise"
    )


def _satisfies(part: Component, constraint: ParamConstraint) -> bool:
    value = part.params.get(constraint.name)
    if value is None:
        return False
    if constraint.min is not None:
        actual, limit = _magnitudes(value, constraint.min, constraint.name)
        if actual < limit * (1 - 1e-9):
            return False
    if constraint.max is not None:
        actual, limit = _magnitudes(value, constraint.max, constraint.name)
        if actual > limit * (1 + 1e-9):
            return False
    wanted = constraint.equals
    if wanted is None:
        return True
    if isinstance(value, str) or isinstance(wanted, str):
        return str(value).lower() == str(wanted).lower()
    actual, limit = _magnitudes(value, wanted, constraint.name)
    return abs(actual - limit) <= 1e-6 * max(abs(actual), abs(limit))


@functools.cache
def _words() -> dict[str, str]:
    return yaml.safe_load(_WORDS.read_text(encoding="utf-8"))


def other_words(part_id: str) -> str:
    """What else people call a part, for searching."""
    return _words().get(part_id, "")


def _text(part: Component) -> str:
    words = [part.id, part.name, part.description, part.manufacturer or "", part.mpn or "", part.category]
    words.append(other_words(part.id))
    words += [v for v in part.params.values() if isinstance(v, str)]
    return " ".join(words).lower()


def search_parts(
    query: str = "",
    category: ComponentCategory | None = None,
    constraints: Iterable[ParamConstraint] = (),
    verified_only: bool = False,
) -> list[Component]:
    """Parts matching every word of `query` and every constraint, verified ones first.

    A part that lacks a constrained parameter doesn't match, because we can't tell.
    """
    words = query.lower().split()
    limits = list(constraints)
    found = []
    for part in [*own_parts().values(), *_library().values()]:
        if category and part.category is not category:
            continue
        if verified_only and part.verification != "verified":
            continue
        text = _text(part)
        if all(w in text for w in words) and all(_satisfies(part, c) for c in limits):
            found.append(part)
    found.sort(key=lambda p: (not is_own(p.id), p.verification != "verified", p.id))
    return [part.model_copy(deep=True) for part in found]


def library_fingerprint(part_ids: Iterable[str]) -> str:
    """Canonical text of the given parts and their model files, for simulation input hashes."""
    parts = [get_part(i) for i in sorted(set(part_ids))]
    files = sorted({p.spice.path for p in parts if p.spice and p.spice.path})
    texts = {f: spice_library_path(f).read_text() for f in files}
    return json.dumps([[p.model_dump(mode="json") for p in parts], texts], sort_keys=True)
