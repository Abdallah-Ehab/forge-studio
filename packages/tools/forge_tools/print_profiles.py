"""Printers and materials: presets that come with Forge, and the user's own, which work for every project."""

import functools
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import yaml
from forge_core.errors import NotFound, ValidationFailed
from forge_core.files import file_lock, write_text_atomic
from forge_core.schemas import MaterialProfile, Model, PrinterProfile
from forge_core.signing import config_dir
from forge_core.units import q
from pydantic import Field, ValidationError

PRESETS = Path(__file__).with_name("print_presets.yaml")
PRINTER_NUMBERS = ("bed_x", "bed_y", "height", "nozzle", "layer_height")
MATERIAL_NUMBERS = ("min_wall", "clearance", "density", "shrinkage", "max_overhang", "yield_strain")


class PrintProfiles(Model):
    printers: list[PrinterProfile] = Field(default_factory=list)
    materials: list[MaterialProfile] = Field(default_factory=list)


@functools.cache
def _presets() -> PrintProfiles:
    raw = yaml.safe_load(PRESETS.read_text(encoding="utf-8"))
    for kind, numbers in (("printers", PRINTER_NUMBERS), ("materials", MATERIAL_NUMBERS)):
        for entry in raw[kind]:
            entry["origin"] = "preset"
            for name in numbers:
                if entry[name] is not None:
                    entry[name] = q(entry[name])
    return PrintProfiles.model_validate(raw)


def _path() -> Path:
    return config_dir() / "print_profiles.json"


def own_profiles() -> PrintProfiles:
    path = _path()
    try:
        return PrintProfiles.model_validate_json(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return PrintProfiles()
    except (ValidationError, UnicodeDecodeError) as exc:
        raise ValidationFailed(
            f"your print settings can't be read: {path}", {"problems": [str(exc)]}
        ) from exc


@contextmanager
def edit_own() -> Iterator[PrintProfiles]:
    """Read-modify-write under a lock. Nothing is saved if the block raises."""
    path = _path()
    with file_lock(path.with_suffix(".lock")):
        own = own_profiles()
        yield own
        write_text_atomic(path, own.model_dump_json(indent=2) + "\n")


def all_profiles() -> PrintProfiles:
    presets, own = _presets(), own_profiles()
    return PrintProfiles(
        printers=[*presets.printers, *own.printers], materials=[*presets.materials, *own.materials]
    )


def is_preset(profile_id: str) -> bool:
    return any(p.id == profile_id for p in (*_presets().printers, *_presets().materials))


def find_printer(profile_id: str) -> PrinterProfile:
    return _find(all_profiles().printers, profile_id, "printer")


def find_material(profile_id: str) -> MaterialProfile:
    return _find(all_profiles().materials, profile_id, "material")


def _find[P: PrinterProfile | MaterialProfile](profiles: list[P], profile_id: str, what: str) -> P:
    for profile in profiles:
        if profile.id == profile_id:
            return profile.model_copy(deep=True)
    raise NotFound(f"there is no {what} profile {profile_id!r}", {"known": [p.id for p in profiles]})
