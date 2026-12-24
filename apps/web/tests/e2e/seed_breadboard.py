"""Temporary projects for the breadboard test: a first light as the user's draft, and a traffic light with an
Arduino Nano as the design. Three more examples have sensors that push into the breadboard."""

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from forge_core.store import Workspace  # noqa: E402
from forge_tools import ToolContext, call_tool  # noqa: E402
from forge_tools.examples import _examples, build  # noqa: E402
from seed import add_design  # noqa: E402


def main() -> None:
    assert "FORGE_PROJECTS_DIR" in os.environ and "FORGE_CONFIG_DIR" in os.environ, "use temporary folders"
    workspace = Workspace()
    call_tool(
        "project_start_example", {"example_id": "first-light", "name": "First light"}, ToolContext(workspace)
    )
    example = _examples()["traffic-light"].model_copy(deep=True)
    example.parts["U1"].part = "arduino-nano"
    traffic = workspace.create("Traffic light")
    add_design(traffic, build(example.parts, example.nets))
    call_tool("breadboard_make", {}, ToolContext(workspace, traffic.id))
    for example_id in ("parking-sensor", "night-light", "lcd-thermometer"):
        project = workspace.create(example_id)
        found = _examples()[example_id]
        add_design(project, build(found.parts, found.nets))
        call_tool("breadboard_make", {}, ToolContext(workspace, project.id))


if __name__ == "__main__":
    main()
