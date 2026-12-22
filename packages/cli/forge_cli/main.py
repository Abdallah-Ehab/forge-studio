"""Entry point of the `forge` command."""

import typer

app = typer.Typer(no_args_is_help=True, help="Forge: AI-driven hardware design studio.")


@app.callback()
def _root() -> None:
    """Forge: AI-driven hardware design studio."""


def main() -> None:
    app()
