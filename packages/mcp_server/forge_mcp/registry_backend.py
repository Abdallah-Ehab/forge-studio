"""The real backend: the Forge tool registry and the projects folder."""

import threading
from collections.abc import Sequence
from pathlib import Path
from typing import Any, cast

from forge_core.errors import NotFound
from forge_core.store import Workspace
from forge_tools.registry import ToolContext, all_tools, call_tool

from forge_mcp.backend import ProgressCallback, ToolSpecLike


class RegistryBackend:
    """State is read from disk on every call, because other processes change it too."""

    def __init__(self, workspace: Workspace | None = None) -> None:
        self.workspace = workspace or Workspace()

    def all_tools(self) -> Sequence[ToolSpecLike]:
        # Pyright doesn't match ToolSpec's cached properties with the protocol's properties.
        return cast(Sequence[ToolSpecLike], [spec for spec in all_tools() if not spec.for_app])

    def call_tool(
        self,
        name: str,
        args: dict[str, Any],
        *,
        project_id: str | None,
        on_progress: ProgressCallback,
        cancel: threading.Event,
    ) -> dict[str, Any]:
        ctx = ToolContext(self.workspace, project_id, actor="agent", on_progress=on_progress, cancel=cancel)
        return call_tool(name, args, ctx)

    def project_dir(self, project_id: str) -> Path:
        return self.workspace.open(project_id).root

    def read_project(self, project_id: str, section: str, item_id: str | None = None) -> dict[str, Any]:
        store = self.workspace.open(project_id)
        match section:
            case "project":
                return store.load_project().model_dump(mode="json")
            case "requirements":
                return {"requirements": [r.model_dump(mode="json") for r in store.load_requirements()]}
            case "circuit":
                return store.load_circuit().model_dump(mode="json")
            case "assembly":
                return store.load_assembly().model_dump(mode="json")
            case "simrun":
                return store.load_run(item_id or "").model_dump(mode="json")
        raise NotFound(f"no project section {section!r}")

    def read_part(self, part_id: str) -> dict[str, Any]:
        """Goes through the `parts_get` tool, so there is one way to look up a part."""
        spec = next((s for s in all_tools() if s.name == "parts_get"), None)
        if spec is None:
            raise NotFound("the parts library is not available")
        field = next(iter(spec.input_model.model_fields))
        return call_tool("parts_get", {field: part_id}, ToolContext(self.workspace))
