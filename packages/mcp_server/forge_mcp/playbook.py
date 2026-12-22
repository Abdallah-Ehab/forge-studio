"""Finds and reads the markdown playbook."""

import os
from pathlib import Path


def playbook_dir() -> Path:
    override = os.environ.get("FORGE_PLAYBOOK_DIR")
    return Path(override) if override else Path(__file__).resolve().parents[3] / "playbook"


def _files() -> dict[str, Path]:
    return {path.stem: path for path in sorted(playbook_dir().glob("*.md"))}


def pages() -> list[str]:
    return list(_files())


def uri(page: str) -> str:
    return f"forge://playbook/{page}"


def title(page: str) -> str:
    """The page's heading, which names its stage and gate."""
    return read(page).partition("\n")[0].lstrip("# ")


def read(page: str) -> str:
    """Return a page by name. Raises KeyError when there is no such page."""
    return _files()[page].read_text(encoding="utf-8")
