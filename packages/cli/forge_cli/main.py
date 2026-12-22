"""Entry point of the `forge` command."""

import asyncio
import errno
import logging
import socket
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any

import typer
from forge_core.errors import ForgeError
from forge_core.store import Workspace

if TYPE_CHECKING:
    from fastapi import FastAPI

app = typer.Typer(no_args_is_help=True, help="Forge: AI-driven hardware design studio.")
schemas_app = typer.Typer(no_args_is_help=True, help="Work with the generated schemas.")
app.add_typer(schemas_app, name="schemas")

REPO_ROOT = Path(__file__).resolve().parents[3]
HOST = "127.0.0.1"

# Imports inside commands keep `forge --help` and `forge doctor` fast, and `doctor` usable when a
# heavier dependency is broken.


def _fail(exc: ForgeError) -> typer.Exit:
    typer.secho(f"{exc.code}: {exc.message}", fg="red", err=True)
    return typer.Exit(1)


def run_in_background(api: "FastAPI", job: Callable[[], Awaitable[None]]) -> None:
    """Run `job` while the server runs. If it fails, log it and keep serving."""
    outer = api.router.lifespan_context

    async def guarded() -> None:
        try:
            await job()
        except Exception:
            logging.getLogger(__name__).exception("the built-in agent stopped")

    @asynccontextmanager
    async def lifespan(host: Any) -> AsyncIterator[Any]:
        async with outer(host) as state:
            task = asyncio.create_task(guarded())
            try:
                yield state
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    api.router.lifespan_context = lifespan


def _claim_port(port: int) -> socket.socket:
    """Take the port before anything else starts, or exit with one clear line."""
    listener = socket.socket()
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)  # allows a quick restart
    try:
        listener.bind((HOST, port))
        listener.listen()
    except OSError as exc:
        listener.close()
        if exc.errno == errno.EADDRINUSE:
            other = 8770 if port != 8770 else 8780
            message = f"Port {port} is already used by another program. Try: forge serve --port {other}"
        else:
            message = f"Can't use port {port}: {exc.strerror}"
        typer.secho(message, fg="red", err=True)
        raise typer.Exit(1) from None
    return listener


@app.command()
def serve(
    port: Annotated[int, typer.Option(min=1, max=65535, help="Port on 127.0.0.1")] = 8765,
) -> None:
    """Run the API, event stream, MCP over HTTP at /mcp, built-in agent, and the web UI if it is built."""
    listener = _claim_port(port)
    import uvicorn
    from forge_api import create_app, mount_web
    from forge_mcp import build_server, mount_http
    from forge_orchestrator import serve as run_agent

    workspace = Workspace()
    api = create_app(workspace)
    mount_http(api, build_server(workspace))
    run_in_background(api, lambda: run_agent(workspace))
    web_dir = REPO_ROOT / "apps" / "web" / "dist"
    if (web_dir / "index.html").is_file():
        mount_web(api, web_dir)
    else:
        typer.echo("The web UI isn't built. Run `pnpm build` or `pnpm dev` in apps/web.")

    class Server(uvicorn.Server):
        async def startup(self, sockets: list[socket.socket] | None = None) -> None:
            await super().startup(sockets)
            address = f"http://{HOST}:{port}"
            typer.echo(f"Forge: {address}   MCP: {address}/mcp   Projects: {workspace.root}")

    config = uvicorn.Config(api, host=HOST, port=port, log_level="warning", timeout_graceful_shutdown=3)
    with suppress(KeyboardInterrupt):
        Server(config).run(sockets=[listener])


@app.command()
def mcp() -> None:
    """Run the MCP server over stdio, for agents such as Claude Code, Codex CLI or Gemini CLI."""
    from forge_mcp import serve_stdio

    serve_stdio()


@app.command()
def new(
    name: str,
    description: Annotated[str, typer.Option("--description", "-d", help="What you want to build")] = "",
) -> None:
    """Create a project."""
    from forge_tools import ToolContext, call_tool

    workspace = Workspace()
    try:
        args = {"name": name, "description": description}
        project = call_tool("project_create", args, ToolContext(workspace, actor="user"))["project"]
    except ForgeError as exc:
        raise _fail(exc) from exc
    typer.echo(f"Created {project['id']} in {workspace.root / project['id']}")


@app.command()
def doctor() -> None:
    """Check that the programs Forge needs are installed. Fails if a required one is missing."""
    from forge_cli.doctor import run_checks

    checks = run_checks()
    for check in checks:
        mark, color = ("ok", "green") if check.ok else ("MISSING", "red" if check.required else "yellow")
        optional = "" if check.required else ", optional"
        typer.echo(typer.style(f"{mark:8}", fg=color) + f"{check.name:12}{check.detail}")
        if not check.ok:
            typer.echo(f"{'':8}needed for: {check.purpose}{optional}")
    if any(c.required and not c.ok for c in checks):
        raise typer.Exit(1)


@app.command()
def replay(
    project_id: str,
    since: Annotated[int, typer.Option(min=0, help="Skip events up to this sequence number")] = 0,
    speed: Annotated[float, typer.Option(min=0, help="Playback speed; 0 prints without pauses")] = 1.0,
    as_json: Annotated[bool, typer.Option("--json", help="Print the stored events unchanged")] = False,
) -> None:
    """Print a project's recorded events with their original timing (pauses over 2 s are shortened)."""
    from forge_core.events import replay as play

    try:
        events = Workspace().open(project_id).events.read(since)
    except ForgeError as exc:
        raise _fail(exc) from exc
    for event in play(events, speed):
        if as_json:
            typer.echo(event.model_dump_json())
            continue
        detail = " ".join(f"{k}={v}" for k, v in event.data.items() if v not in (None, "", [], {}))
        if len(detail) > 120:
            detail = f"{detail[:117]}..."
        typer.echo(f"{event.seq:5} {event.ts:%H:%M:%S} {event.actor:6} {event.type}  {detail}")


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
