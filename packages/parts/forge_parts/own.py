"""Parts that a user adds, for all their projects. They are saved in the settings folder, not in the library.

An own part is one of two things. Most are like a part of the library with other numbers: another motor,
another LED. Such a part keeps the model and the pins of the one it's based on, and its id begins with that
part's id and "--". Everything that Forge knows about the original by its id, such as its footprint or its
symbol, then holds for it too. The other kind is a module that Forge knows nothing about but its pins and
what it draws.

Nobody can give a simulation model as text: ngspice can run programs from a netlist.
"""

import math
import re
from pathlib import Path

from forge_core.errors import Conflict, NotFound, ValidationFailed
from forge_core.files import file_lock, write_text_atomic
from forge_core.schemas import Component, ComponentCategory, Model, Params, Pin, SpiceModel
from forge_core.signing import config_dir
from forge_core.units import Quantity
from pydantic import ValidationError

SPLIT = "--"
MODULE = f"own{SPLIT}"
_AT_A = 0.01  # the current for which a forward voltage is given
_THERMAL_V = 0.025852
_LOAD = "spice/forge_models.lib"


class _Saved(Model):
    parts: list[Component] = []


def base_of(part_id: str) -> str:
    """The library part that this one is like; the id itself for a part of the library."""
    return part_id.split(SPLIT)[0]


def is_own(part_id: str) -> bool:
    return SPLIT in part_id


def _path() -> Path:
    return config_dir() / "parts.json"


_cache: tuple[tuple[str, int, int], dict[str, Component]] | None = None


def own_parts() -> dict[str, Component]:
    """By id. Read again only when the file has changed, because this is asked for all the time."""
    global _cache
    path = _path()
    try:
        info = path.stat()
    except FileNotFoundError:
        return {}
    key = (str(path), info.st_mtime_ns, info.st_size)
    if _cache is None or _cache[0] != key:
        try:
            saved = _Saved.model_validate_json(path.read_text(encoding="utf-8"))
        except (ValidationError, UnicodeDecodeError) as exc:
            raise ValidationFailed(f"your own parts can't be read: {path}") from exc
        _cache = (key, {p.id: p for p in saved.parts})
    return _cache[1]


def _save(change: Component | None, remove: str | None = None) -> None:
    path = _path()
    with file_lock(path.with_suffix(".lock")):
        parts = {**own_parts()}
        if remove:
            del parts[remove]
        if change:
            parts[change.id] = change
        write_text_atomic(path, _Saved(parts=list(parts.values())).model_dump_json(indent=2) + "\n")


def _slug(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:40]
    if not slug:
        raise ValidationFailed("give the part a name with letters or digits")
    return slug


def like(base: Component, name: str, params: Params) -> Component:
    """A part like one of the library, with some other numbers."""
    unknown = sorted(set(params) - set(base.params))
    if unknown:
        raise ValidationFailed(f"{base.name} has no {', '.join(unknown)}", {"known": sorted(base.params)})
    for key, value in params.items():
        old = base.params[key]
        if isinstance(old, Quantity) != isinstance(value, Quantity) or (
            isinstance(old, Quantity) and isinstance(value, Quantity) and not value.is_compatible(old.unit)
        ):
            wanted = f"a value in {old.unit}" if isinstance(old, Quantity) else "a plain value"
            raise ValidationFailed(f"{key} needs {wanted}")
    out = base.model_copy(deep=True)
    out.id = f"{base_of(base.id)}{SPLIT}{_slug(name)}"
    out.name, out.params = name, {**base.params, **params}
    out.description = f"Your own part, like {base.name}."
    used: set[str] = set()
    if out.spice:
        used = {str(source).removeprefix("$") for source in out.spice.params.values()} & params.keys()
        if "forward_voltage" in params and out.spice.kind == "model":
            out.spice = _diode(out)
            used.add("forward_voltage")
    rest = sorted(params.keys() - used)
    out.notes = [n for n in base.notes if not n.startswith("Generic")]
    if out.spice and rest:
        out.notes.append(
            f"Assumed: simulated like {base.name}. Its own {', '.join(rest)} only count for the checks."
        )
    return out


def _diode(part: Component) -> SpiceModel:
    """A diode or LED whose voltage at 10 mA is the given one. The slope stays that of the original."""
    assert part.spice is not None and part.spice.text is not None
    found = re.search(r"D\(IS=\S+ N=(\S+) RS=(\S+?)([ )].*)", part.spice.text)
    volts = part.params["forward_voltage"]
    if not found or not isinstance(volts, Quantity):
        raise ValidationFailed("the forward voltage of this part can't be changed")
    slope, ohms = float(found[1]), float(found[2])
    inner = volts.m_as("V") - _AT_A * ohms
    if not 0.05 < inner < 5:
        raise ValidationFailed("the forward voltage must fit a diode or an LED, at 10 mA")
    current = _AT_A / math.expm1(inner / (slope * _THERMAL_V))
    name = "FORGE_OWN_" + re.sub(r"\W", "_", part.id.split(SPLIT)[1]).upper()
    text = f".model {name} D(IS={current:.4g} N={found[1]} RS={found[2]}{found[3]}"
    return part.spice.model_copy(update={"name": name, "text": text})


def module(
    name: str, category: ComponentCategory, pins: list[Pin], params: Params, description: str
) -> Component:
    """A board or chip of which only the pins and the supply are known."""
    plus = [p.id for p in pins if p.kind == "power_in"]
    ground = [p.id for p in pins if p.kind == "ground"]
    if not plus or not ground:
        raise ValidationFailed("say which pin is the supply (power_in) and which is ground")
    return Component(
        id=f"{MODULE}{_slug(name)}",
        category=category,
        name=name,
        description=description or "Your own module.",
        pins=pins,
        params=params,
        spice=SpiceModel(
            kind="behavioral", name="forge_load", path=_LOAD, pin_order=[plus[0], ground[0]],
            params={"IQ": "$supply_current"},
        ),
        notes=[
            "Assumed: only the current from its supply is simulated. Forge doesn't know what its other pins "
            "do, so nothing on them is right or wrong.",
        ],
    )  # fmt: skip


def save_own(part: Component, replace: bool) -> Component:
    if part.id in own_parts() and not replace:
        raise Conflict(f"you already have a part with this name ({part.id}); set `replace` to change it")
    _save(part)
    return part


def remove_own(part_id: str) -> None:
    if part_id not in own_parts():
        raise NotFound(f"{part_id!r} isn't one of your own parts", {"known": sorted(own_parts())})
    _save(None, remove=part_id)
