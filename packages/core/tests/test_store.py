import json
from pathlib import Path

import pytest
from forge_core.errors import NotFound, ValidationFailed
from forge_core.schemas import (
    ComponentInstance,
    Decision,
    Gate,
    Net,
    Part,
    PinRef,
    Proposal,
    ProposalOption,
    Requirement,
    SimKind,
    SimRun,
    Stage,
)
from forge_core.store import ProjectStore, Workspace
from forge_core.units import q


@pytest.fixture
def store(tmp_path: Path) -> ProjectStore:
    return Workspace(tmp_path / "projects").create("My Slider")


def test_layout(store: ProjectStore) -> None:
    store.save_requirements([Requirement(id="r1", text="x", category="functional", target=q("5 V"))])
    with store.edit_circuit() as circuit:
        circuit.components.append(ComponentInstance(ref="R1", component_id="res"))
    with store.edit_assembly():
        pass
    store.append_decision(Decision(id="d1", gate=Gate.G1, decision="approve"))
    assert store.id == "my-slider"
    for path in (
        "forge.project.yaml requirements.yaml decisions.log.jsonl events.jsonl concepts "
        "electronics/circuit.json electronics/kicad electronics/sim mechanical/parts "
        "mechanical/assembly.json mechanical/exports mechanical/sim firmware outputs"
    ).split():
        assert (store.root / path).exists(), path
    assert not list(store.root.rglob(".tmp-*"))


def test_round_trips(store: ProjectStore) -> None:
    requirement = Requirement(id="r1", text="x", category="functional", target=q("5 V"))
    store.save_requirements([requirement])
    assert store.load_requirements() == [requirement]
    part = Part(id="plate", name="Plate", mass=q("10 g"))
    store.save_part(part)
    assert store.list_parts() == [part]
    for kind in SimKind:
        run = SimRun(id=f"run-{kind}", kind=kind, inputs_hash="h", status="running")
        store.save_run(run)
        assert store.load_run(run.id) == run
    assert len(store.list_runs()) == len(SimKind)
    proposal = Proposal(
        id="p1", gate=Gate.G1, stage=Stage.CONCEPT, title="t", options=[ProposalOption(id="a", title="a")]
    )
    store.save_proposal(proposal)
    decision = Decision(id="d1", gate=Gate.G1, decision="approve", proposal_id="p1")
    store.append_decision(decision)
    assert store.list_proposals() == [proposal]
    assert store.list_decisions() == [decision]
    kinds = [json.loads(x)["kind"] for x in (store.root / "decisions.log.jsonl").read_text().splitlines()]
    assert kinds == ["proposal", "decision"]


def test_failed_edits_save_nothing(store: ProjectStore) -> None:
    with pytest.raises(RuntimeError), store.edit_project() as project:
        project.stage = Stage.OUTPUTS
        raise RuntimeError
    with pytest.raises(ValidationFailed), store.edit_circuit() as circuit:
        circuit.nets.append(Net(name="A", pins=[PinRef(ref="missing", pin="1")]))
    assert store.load_project().stage is Stage.INTAKE
    assert store.load_circuit().nets == []


@pytest.mark.parametrize("path", ["../other", "a/../../x", "/etc/passwd", "link/secret"])
def test_traversal_rejected(store: ProjectStore, tmp_path: Path, path: str) -> None:
    (tmp_path / "outside").mkdir()
    (store.root / "link").symlink_to(tmp_path / "outside")
    with pytest.raises(ValidationFailed):
        store.artifact_path(path)
    with pytest.raises(ValidationFailed):
        store.resolve(path)


@pytest.mark.parametrize(
    "path",
    ["forge.project.yaml", "outputs/../decisions.log.jsonl", "events.jsonl", "proposals/p.json", "", "."],
)
def test_state_files_are_not_artifacts(store: ProjectStore, path: str) -> None:
    with pytest.raises(ValidationFailed):
        store.artifact_path(path)


def test_bad_ids(store: ProjectStore) -> None:
    for call in (store.load_part, store.load_run, store.load_proposal):
        with pytest.raises(ValidationFailed):
            call("../../x")
        with pytest.raises(NotFound):
            call("missing")


def test_workspace(tmp_path: Path) -> None:
    workspace = Workspace(tmp_path)
    assert workspace.list() == []
    ids = [workspace.create(name).id for name in ("A b", "A b", "!!!")]
    assert ids == ["a-b", "a-b-2", "project"]
    assert {p.id for p in workspace.list()} == set(ids)
    (tmp_path / "a-b" / "forge.project.yaml").write_text("id: [")
    assert {p.id for p in workspace.list()} == {"a-b-2", "project"}
    for bad in ("missing", "../x", "a-b/../a-b", ""):
        with pytest.raises(NotFound):
            workspace.open(bad)
