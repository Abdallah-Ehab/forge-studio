"""Finds and reads the markdown playbook, and offers it as a tool."""

import os
from pathlib import Path

from forge_core.errors import NotFound
from forge_core.schemas import Model
from pydantic import Field

from forge_tools.registry import ToolContext, tool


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


class PlaybookReadIn(Model):
    page: str | None = Field(default=None, description="Page name; leave it out to get only the list")


class PlaybookPage(Model):
    name: str
    title: str


class PlaybookReadOut(Model):
    pages: list[PlaybookPage] = Field(description="Every page there is")
    page: str | None = Field(description="Name of the returned page")
    text: str | None = Field(description="The page as markdown")


@tool(
    name="playbook_read",
    title="Read playbook",
    read_only=True,
    destructive=False,
    requires_project=False,
)
def playbook_read(ctx: ToolContext, inp: PlaybookReadIn) -> PlaybookReadOut:
    """Return a page of the playbook: what each stage needs and what its gate asks for. Without a page name,
    return only the list of pages."""
    names = pages()
    if inp.page is not None and inp.page not in names:
        raise NotFound(f"no playbook page {inp.page!r}", {"pages": names})
    return PlaybookReadOut(
        pages=[PlaybookPage(name=name, title=title(name)) for name in names],
        page=inp.page,
        text=None if inp.page is None else read(inp.page),
    )
