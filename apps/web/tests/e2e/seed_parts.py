"""Temporary projects for the assessment, dimension and version tests. All of it goes through the real tools."""

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from forge_core.store import Workspace  # noqa: E402
from forge_tools import ToolContext, call_tool  # noqa: E402
from seed import add_design, button_led  # noqa: E402


def main() -> None:
    assert "FORGE_PROJECTS_DIR" in os.environ and "FORGE_CONFIG_DIR" in os.environ, "use temporary folders"
    workspace = Workspace()
    lamp = workspace.create("Lamp draft")
    add_design(lamp, button_led())
    change = {"op": "set_value", "ref": "R1", "value": {"value": 22, "unit": "ohm"}}
    for name, args in (("bench_open", {}), ("bench_edit", {"operations": [change]})):
        call_tool(name, args, ToolContext(workspace, lamp.id, actor="user"))


if __name__ == "__main__":
    main()
