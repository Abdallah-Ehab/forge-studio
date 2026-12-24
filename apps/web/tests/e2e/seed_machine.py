"""A temporary project with the sliding gate of `examples/`: circuit, code, 3D parts and end switches."""

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[4] / "examples" / "sliding-gate"))

import gate  # noqa: E402
from forge_core.store import Workspace  # noqa: E402

if __name__ == "__main__":
    assert "FORGE_PROJECTS_DIR" in os.environ and "FORGE_CONFIG_DIR" in os.environ, "use temporary folders"
    gate.for_tests(Workspace())
