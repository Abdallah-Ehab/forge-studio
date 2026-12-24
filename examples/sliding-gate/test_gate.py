"""The whole machine: Arduino code, driver, gearmotor, rack, gate and end switches, all through tools."""

import shutil
from pathlib import Path
from typing import Any

import gate
import pytest
from forge_core import workflow
from forge_core.schemas import Stage
from forge_core.store import ProjectStore, Workspace
from forge_tools import ToolContext, call_tool

needs_compiler = pytest.mark.skipif(
    not shutil.which("arduino-cli")
    or not (Path.home() / ".arduino15/packages/arduino/hardware/avr").is_dir(),
    reason="arduino-cli with arduino:avr isn't installed",
)


@pytest.fixture
def store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> ProjectStore:
    store = Workspace(tmp_path / "projects").create("Sliding gate")
    print(workflow, Stage)
    return store
