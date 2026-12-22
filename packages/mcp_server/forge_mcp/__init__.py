"""Forge MCP server.

`serve_stdio()` is what `forge mcp` runs. `mount_http(app, build_server(workspace))` is what `forge serve`
uses to answer on `/mcp`.
"""

import asyncio
import logging
import sys

from fastmcp import FastMCP
from forge_core.store import Workspace

from forge_mcp.backend import Backend, ToolSpecLike
from forge_mcp.registry_backend import RegistryBackend
from forge_mcp.server import create_http_app, create_server, mount_http, run_stdio

__all__ = [
    "Backend",
    "RegistryBackend",
    "ToolSpecLike",
    "build_server",
    "create_http_app",
    "create_server",
    "mount_http",
    "run_stdio",
    "serve_stdio",
]


def build_server(workspace: Workspace | None = None) -> FastMCP:
    """The MCP server over the real tool registry."""
    return create_server(RegistryBackend(workspace))


def serve_stdio(workspace: Workspace | None = None) -> None:
    """Serve over stdio until the client disconnects. Stdout belongs to the protocol; logs go to stderr."""
    logging.basicConfig(stream=sys.stderr, level=logging.WARNING)
    asyncio.run(run_stdio(build_server(workspace)))
