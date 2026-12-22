"""Builds the MCP server and its transports."""

from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from typing import Any

from fastmcp import FastMCP
from fastmcp.server.http import StarletteWithLifespan
from forge_tools import playbook
from starlette.applications import Starlette
from starlette.routing import Route

from forge_mcp.backend import Backend
from forge_mcp.prompts import add_prompts
from forge_mcp.resources import add_resources
from forge_mcp.tool_adapter import RegistryTool

_INTRO = (
    "Forge designs hardware projects in stages: requirements, concept, electronics, actuation, mechanics and "
    "outputs. Each stage ends at a gate that only a person can approve, in the Forge UI. "
    "Before working on a stage, read its playbook page: it says what the gate asks for. After requesting "
    "approval, wait with decision_wait and continue by yourself once the user has decided."
)


def instructions() -> str:
    """What every client is told on connecting, whether or not it can read resources."""
    pages = "\n".join(f"- {playbook.uri(p)}: {playbook.title(p)}" for p in playbook.pages())
    return (
        f"{_INTRO}\n\nPlaybook pages, as MCP resources:\n{pages}\n\n"
        "If you can't read resources, the playbook_read tool returns the same pages, e.g. electronics."
    )


def create_server(backend: Backend) -> FastMCP:
    """Create a server exposing every registry tool, plus resources and prompts."""
    server: FastMCP = FastMCP("forge", instructions=instructions())
    for spec in backend.all_tools():
        server.add_tool(RegistryTool.from_spec(spec, backend))
    add_resources(server, backend)
    add_prompts(server)
    return server


async def run_stdio(server: FastMCP) -> None:
    """Serve over stdio. Nothing else may write to stdout."""
    await server.run_stdio_async(show_banner=False)


def create_http_app(
    server: FastMCP, path: str = "/mcp", allowed_origins: Sequence[str] = ()
) -> StarletteWithLifespan:
    """Streamable HTTP app. Only loopback Host and Origin headers are accepted."""
    return server.http_app(
        path=path, host_origin_protection=True, allowed_origins=list(allowed_origins) or None
    )


def mount_http(
    app: Starlette, server: FastMCP, path: str = "/mcp", allowed_origins: Sequence[str] = ()
) -> None:
    """Serve MCP at `path` inside an existing Starlette or FastAPI app.

    Call it before adding catch-all routes such as a static UI. It also runs the MCP session manager
    in the host app's lifespan, which streamable HTTP needs.
    """
    mcp_app = create_http_app(server, path, allowed_origins)
    outer = app.router.lifespan_context

    @asynccontextmanager
    async def lifespan(host: Any) -> AsyncIterator[Any]:
        async with mcp_app.lifespan(mcp_app), outer(host) as state:
            yield state

    app.router.lifespan_context = lifespan
    app.router.routes.append(Route(path, endpoint=mcp_app, include_in_schema=False))
