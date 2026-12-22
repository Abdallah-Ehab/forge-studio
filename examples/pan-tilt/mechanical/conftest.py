"""A project that is open for mechanical design, in a temporary folder."""

import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from forge_core import workflow
from forge_core.schemas import Gate, Stage
from forge_core.store import ProjectStore, Workspace
from forge_tools import ToolContext, call_tool

sys.path.insert(0, str(Path(__file__).parent))

Call = Callable[..., dict[str, Any]]


def open_stage(workspace: Workspace, project_id: str, gates: list[Gate], monkeypatch) -> None:
    """Play the user approving earlier gates. Their evidence is another module's concern, so it is skipped."""
    options = [{"id": "a", "title": "A"}, {"id": "b", "title": "B"}]
    store = workspace.open(project_id)
    for gate in gates:
        with monkeypatch.context() as patch:
            patch.setattr(workflow, "_check_evidence", lambda store, proposal: None)
            args = {"title": gate, "options": options, "recommended_option_id": "a"}
            made = call_tool("proposal_create", args, ToolContext(workspace, project_id))["proposal"]
            asked = {"proposal_id": made["id"]}
            call_tool("workflow_request_approval", asked, ToolContext(workspace, project_id))
            workflow.decide(store, gate, "approve", made["id"])


@pytest.fixture
def workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Workspace:
    monkeypatch.setenv("FORGE_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("FORGE_PROJECTS_DIR", str(tmp_path / "projects"))
    return Workspace(tmp_path / "projects")


@pytest.fixture
def store(workspace: Workspace, monkeypatch: pytest.MonkeyPatch) -> ProjectStore:
    project = workspace.create("Pan tilt")
    open_stage(workspace, project.id, [Gate.G1, Gate.G2, Gate.G3], monkeypatch)
    assert project.load_project().stage is Stage.MECH_DESIGN
    return project


@pytest.fixture
def call(workspace: Workspace, store: ProjectStore) -> Call:
    def run(name: str, /, **args: Any) -> dict[str, Any]:
        return call_tool(name, args, ToolContext(workspace, store.id))

    return run
