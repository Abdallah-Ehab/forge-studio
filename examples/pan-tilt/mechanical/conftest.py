"""A project that is open for mechanical design, in a temporary folder."""

import shutil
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
import design  # noqa: E402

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


def caller(workspace: Workspace, project_id: str) -> Call:
    def run(name: str, /, **args: Any) -> dict[str, Any]:
        return call_tool(name, args, ToolContext(workspace, project_id))

    return run


@pytest.fixture
def store(workspace: Workspace, monkeypatch: pytest.MonkeyPatch) -> ProjectStore:
    project = workspace.create("Pan tilt")
    open_stage(workspace, project.id, [Gate.G1, Gate.G2, Gate.G3], monkeypatch)
    assert project.load_project().stage is Stage.MECH_DESIGN
    return project


@pytest.fixture
def call(workspace: Workspace, store: ProjectStore) -> Call:
    return caller(workspace, store.id)


@pytest.fixture(scope="session")
def pan_tilt_files(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """The pan-tilt, built once through tools. Tests work on copies."""
    root = tmp_path_factory.mktemp("built")
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("FORGE_CONFIG_DIR", str(root / "config"))
        patch.setenv("FORGE_PROJECTS_DIR", str(root / "projects"))
        workspace = Workspace(root / "projects")
        project = workspace.create("Pan tilt")
        open_stage(workspace, project.id, [Gate.G1, Gate.G2, Gate.G3], patch)
        design.build(caller(workspace, project.id))
    return project.root


@pytest.fixture
def pan_tilt(workspace: Workspace, pan_tilt_files: Path) -> tuple[Call, ProjectStore]:
    shutil.copytree(pan_tilt_files, workspace.root / pan_tilt_files.name)
    # The key that signed the approvals of this test project.
    shutil.copytree(
        pan_tilt_files.parents[1] / "config", workspace.root.parent / "config", dirs_exist_ok=True
    )
    store = workspace.open(pan_tilt_files.name)
    return caller(workspace, store.id), store
