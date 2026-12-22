"""Entry point of the `forge` command."""

from pathlib import Path
from typing import Annotated

import typer

app = typer.Typer(no_args_is_help=True, help="Forge: AI-driven hardware design studio.")
schemas_app = typer.Typer(no_args_is_help=True, help="Work with the generated schemas.")
app.add_typer(schemas_app, name="schemas")

REPO_ROOT = Path(__file__).resolve().parents[3]


@app.callback()
def _root() -> None:
    """Forge: AI-driven hardware design studio."""


@schemas_app.command("export")
def schemas_export(
    out: Annotated[Path, typer.Option(help="Folder for the JSON Schema files")] = REPO_ROOT / "schemas",
    ts: Annotated[Path | None, typer.Option(help="Also write TypeScript types to this folder")] = None,
) -> None:
    """Regenerate the JSON Schema files, and optionally the TypeScript types."""
    from forge_core.schema_export import export

    typer.echo(f"Wrote {len(export(out, ts))} files")


def main() -> None:
    app()
