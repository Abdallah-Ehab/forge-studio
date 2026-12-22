"""What the MCP server needs from the rest of Forge.

The server only depends on this protocol, so it can be tested against a stub registry.
"""

import threading
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any, Protocol

ProgressCallback = Callable[[float, str], None]


class ToolSpecLike(Protocol):
    """The parts of a registry ToolSpec that the MCP server reads."""

    @property
    def name(self) -> str: ...
    @property
    def title(self) -> str: ...
    @property
    def description(self) -> str: ...
    @property
    def input_schema(self) -> dict[str, Any]: ...
    @property
    def output_schema(self) -> dict[str, Any] | None: ...
    @property
    def read_only(self) -> bool: ...
    @property
    def destructive(self) -> bool: ...
    @property
    def requires_project(self) -> bool: ...


class Backend(Protocol):
    def all_tools(self) -> Sequence[ToolSpecLike]: ...

    def call_tool(
        self,
        name: str,
        args: dict[str, Any],
        *,
        project_id: str | None,
        on_progress: ProgressCallback,
        cancel: threading.Event,
    ) -> dict[str, Any]:
        """Run a tool synchronously (called from a worker thread)."""
        ...

    def project_dir(self, project_id: str) -> Path: ...

    def read_project(self, project_id: str, section: str, item_id: str | None = None) -> dict[str, Any]:
        """Read a section: project, requirements, circuit, assembly or simrun (with item_id)."""
        ...

    def read_part(self, part_id: str) -> dict[str, Any]: ...
