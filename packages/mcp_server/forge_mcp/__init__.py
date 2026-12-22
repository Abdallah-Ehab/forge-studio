"""Forge MCP server.

`serve_stdio()` is what `forge mcp` runs. `mount_http(app, build_server(workspace))` is what `forge serve`
uses to answer on `/mcp`.
"""

import asyncio
import io
import logging
import os
import sys
from typing import Any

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


class _ProtocolStdout(io.TextIOWrapper):
    """Text written here goes to stderr. Only the MCP transport, which takes `buffer`, reaches the client."""

    def __init__(self, protocol: io.BufferedWriter) -> None:
        super().__init__(os.fdopen(os.dup(2), "wb"), encoding="utf-8", line_buffering=True)
        self._protocol = protocol

    @property
    def buffer(self) -> Any:
        return self._protocol


def _reserve_stdout() -> None:
    """Keep stdout for the protocol: one stray line from a CAD library or a child process would corrupt it."""
    sys.stdout.flush()
    protocol = os.fdopen(os.dup(1), "wb")
    os.dup2(2, 1)
    sys.stdout = _ProtocolStdout(protocol)


def serve_stdio(workspace: Workspace | None = None) -> None:
    """Serve over stdio until the client disconnects. Stdout is for the protocol; the rest goes to stderr."""
    _reserve_stdout()
    logging.basicConfig(stream=sys.stderr, level=logging.WARNING)
    asyncio.run(run_stdio(build_server(workspace)))
