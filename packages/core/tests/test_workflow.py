import hmac
import json
import stat
from pathlib import Path
from typing import Any

import pytest
from forge_core import workflow as wf
from forge_core.errors import Conflict, ForgeError, GateLocked, ValidationFailed
from forge_core.schemas import (
    Decision,
    Gate,
    Proposal,
    ProposalOption,
    Requirement,
    SimCheck,
    SimKind,
    SimRun,
    Stage,
)
from forge_core.signing import config_dir, sign, verify
from forge_core.store import ProjectStore, Workspace

LAST = {gate: stages[-1] for stages, gate in wf.SEGMENTS if gate}


@pytest.fixture
def store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> ProjectStore:
    validators = {gate: dict(fns) for gate, fns in wf._validators.items()}
    for gate in (Gate.G2, Gate.G4):
        validators[gate] = {"test": lambda store, proposal, runs: []}
    monkeypatch.setattr(wf, "_validators", validators)
    return Workspace(tmp_path / "p").create("Demo")


def _run(store: ProjectStore, gate: Gate) -> SimRun:
    run = SimRun(
        id=f"run-{gate}",
        kind=SimKind.MUJOCO if gate is Gate.G4 else SimKind.SPICE_OP,
        inputs_hash="i",
        status="completed",
        verdict="pass",
        checks=[SimCheck(name="v", expected=1, actual=1, passed=True)],
    )
    store.save_run(run)
    return run


def _propose(
    store: ProjectStore, gate: Gate, name: str = "", runs: list[str] | None = None, kind: Any = None
) -> str:
    options = [ProposalOption(id=i, title=i) for i in "ab"]
    proposal = Proposal(
        id=f"p-{gate}{name}",
        gate=gate,
        stage=LAST[gate],
        title="t",
        options=options,
        recommended_option_id="a",
        evidence_run_ids=[_run(store, gate).id] if runs is None else runs,
        kind=kind,
    )
    wf.create_proposal(store, proposal, "agent")
    return proposal.id


def _submit(store: ProjectStore, gate: Gate, name: str = "") -> str:
    proposal_id = _propose(store, gate, name)
    wf.request_approval(store, proposal_id, "agent")
    return proposal_id


def _pass(store: ProjectStore, *gates: Gate) -> None:
    for gate in gates:
        wf.decide(store, gate, "approve", _submit(store, gate))


def test_full_path(store: ProjectStore) -> None:
    for gate, (stages, _) in zip(Gate, wf.SEGMENTS[1:], strict=True):
        proposal_id = _submit(store, gate)
        assert store.load_project().stage is Stage.AWAITING_APPROVAL
        record = wf.decide(store, gate, "approve", proposal_id, option_id="b")
        assert record.option_id == "b" and verify(store.id, record)
        assert store.load_project().stage is stages[0]
        assert store.load_proposal(proposal_id).status == "approved"
    kinds = {e.type for e in store.events.read()}
    assert {"proposal.created", "gate.awaiting", "gate.decided", "workflow.stage_changed"} <= kinds


@pytest.mark.parametrize("gate", list(Gate))
def test_windows(store: ProjectStore, gate: Gate) -> None:
    _pass(store, *[g for g in Gate if g < gate])
    current = wf.segment_index(store.load_project().stage)
    for index, (stages, _) in enumerate(wf.SEGMENTS):
        for stage in stages:
            if index == current:
                with wf.stage_window(store, stage, "agent"):
                    pass
                assert store.load_project().stage is stage
            else:
                before = store.load_project()
                with pytest.raises(GateLocked), wf.stage_window(store, stage, "agent"):
                    pytest.fail("ran a locked tool")
                wf.note_stage(store, stage, "agent")
                assert store.load_project() == before
    _submit(store, gate)
    for stages, _ in wf.SEGMENTS:
        for stage in stages:
            with pytest.raises(GateLocked), wf.stage_window(store, stage, "agent"):
                pytest.fail("ran while awaiting approval")
    with pytest.raises(GateLocked):
        _propose(store, gate, "x")


def test_failed_tool_does_not_move_stage(store: ProjectStore) -> None:
    with pytest.raises(RuntimeError), wf.stage_window(store, Stage.CONCEPT, "agent"):
        raise RuntimeError
    assert store.load_project().stage is Stage.INTAKE


def test_reject(store: ProjectStore) -> None:
    first = _submit(store, Gate.G1)
    for feedback in (None, "  "):
        with pytest.raises(ValidationFailed):
            wf.decide(store, Gate.G1, "reject", first, feedback=feedback)
    wf.decide(store, Gate.G1, "reject", first, feedback="too big")
    project = store.load_project()
    assert (project.stage, project.pending_gate, project.approved_gates) == (Stage.CONCEPT, None, {})
    with pytest.raises(ValidationFailed):
        wf.request_approval(store, first, "agent")
    second = _submit(store, Gate.G1, "2")
    with pytest.raises(Conflict):  # a stale card can't approve a newer proposal
        wf.decide(store, Gate.G1, "approve", first)
    with pytest.raises(Conflict):
        wf.decide(store, Gate.G2, "approve", second)
    with pytest.raises(ValidationFailed):
        wf.decide(store, Gate.G1, "approve", second, option_id="zz")
    wf.decide(store, Gate.G1, "approve", second)
    with pytest.raises(Conflict):
        wf.decide(store, Gate.G1, "approve", second)


def test_evidence_is_checked_twice(store: ProjectStore) -> None:
    problems = ["no passing run"]
    wf.register_evidence_validator(Gate.G2, lambda store, proposal, runs: problems)
    _pass(store, Gate.G1)
    proposal_id = _propose(store, Gate.G2)
    with pytest.raises(ValidationFailed) as caught:
        wf.request_approval(store, proposal_id, "agent")
    assert caught.value.details == {"problems": ["no passing run"]}
    problems.clear()
    wf.request_approval(store, proposal_id, "agent")
    problems.append("stale run")
    with pytest.raises(ValidationFailed):
        wf.decide(store, Gate.G2, "approve", proposal_id)
    assert store.load_project().pending_gate is Gate.G2
    wf.decide(store, Gate.G2, "reject", proposal_id, feedback="rerun")


def test_g1_needs_a_choice_and_unvalidated_gates_stay_shut(
    store: ProjectStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    single = Proposal(
        id="one", gate=Gate.G1, stage=Stage.CONCEPT, title="t", options=[ProposalOption(id="a", title="a")]
    )
    wf.create_proposal(store, single, "agent")
    with pytest.raises(ValidationFailed) as caught:
        wf.request_approval(store, "one", "agent")
    assert len(caught.value.details["problems"]) == 2
    _pass(store, Gate.G1)
    monkeypatch.setitem(wf._validators, Gate.G2, {})
    with pytest.raises(ValidationFailed, match="no evidence validator"):
        _submit(store, Gate.G2)


def test_refusal_without_runs_names_everything_missing(store: ProjectStore) -> None:
    wf.register_evidence_validator(
        Gate.G2, lambda store, proposal, runs: ["no cited run checks requirement R1"]
    )
    _pass(store, Gate.G1)
    with pytest.raises(ValidationFailed) as caught:
        wf.request_approval(store, _propose(store, Gate.G2, runs=[]), "agent")
    first, *others = caught.value.details["problems"]
    assert "cite a completed, passing run" in first and others == ["no cited run checks requirement R1"]


def test_reopen(store: ProjectStore) -> None:
    with pytest.raises(Conflict):
        wf.reopen(store, Gate.G1)
    _pass(store, Gate.G1, Gate.G2, Gate.G3)
    pending = _submit(store, Gate.G4)
    wf.reopen(store, Gate.G2, "wrong voltage")
    project = store.load_project()
    assert project.stage is Stage.ELECTRONICS_SIM
    assert list(project.approved_gates) == [Gate.G1]
    assert project.stale_stages == [
        Stage.ACTUATION_SELECTION, Stage.MECH_DESIGN, Stage.MECH_SIM, Stage.OUTPUTS,
    ]  # fmt: skip
    assert store.load_proposal(pending).status == "superseded"
    wf.decide(store, Gate.G2, "approve", _submit(store, Gate.G2, "2"))
    wf.decide(store, Gate.G3, "approve", _submit(store, Gate.G3, "2"))
    assert store.load_project().stale_stages == [Stage.MECH_DESIGN, Stage.MECH_SIM, Stage.OUTPUTS]


def test_edited_project_file_does_not_open_a_gate(store: ProjectStore) -> None:
    forged = Decision(id="dec-x", gate=Gate.G1, decision="approve", signature="0" * 64)
    store.append_decision(forged)
    with store.edit_project() as project:
        project.stage = Stage.ELECTRONICS_DESIGN
        project.approved_gates = {Gate.G1: "dec-x"}
    with pytest.raises(GateLocked), wf.stage_window(store, Stage.ELECTRONICS_DESIGN, "agent"):
        pytest.fail("a forged approval opened the gate")
    store.append_decision(sign("other-project", forged))
    with pytest.raises(GateLocked):
        wf.check_window(store, Stage.ELECTRONICS_DESIGN)


def test_old_approval_is_void_after_reopen(store: ProjectStore) -> None:
    _pass(store, Gate.G1)
    wf.reopen(store, Gate.G1)
    with store.edit_project() as project:
        project.stage = Stage.ELECTRONICS_DESIGN
    with pytest.raises(GateLocked):
        wf.check_window(store, Stage.ELECTRONICS_DESIGN)


def test_gates_wait_for_running_design_tools(store: ProjectStore) -> None:
    proposal_id = _propose(store, Gate.G1)
    with wf.stage_window(store, Stage.CONCEPT, "agent"), pytest.raises(Conflict):
        wf.request_approval(store, proposal_id, "agent")
    wf.request_approval(store, proposal_id, "agent")


def test_key_is_private(store: ProjectStore) -> None:
    sign(store.id, Decision(id="d", gate=Gate.G1, decision="approve"))
    assert stat.S_IMODE((config_dir() / "decision.key").stat().st_mode) == 0o600
    assert issubclass(Conflict, ForgeError)


@pytest.mark.parametrize("gate", [Gate.G2, Gate.G4])
def test_empty_or_failing_runs_are_never_evidence(
    store: ProjectStore, gate: Gate, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Even when the domain validator is satisfied with anything."""
    seen: list[list[str]] = []

    def lenient(store: ProjectStore, proposal: Proposal, runs: list[SimRun]) -> list[str]:
        seen.append([run.id for run in runs])
        return []

    monkeypatch.setitem(wf._validators, gate, {"test": lenient})
    _pass(store, *[g for g in Gate if g < gate])
    seen.clear()
    good = _run(store, gate)
    bad = {
        "empty": {"checks": []},
        "warn": {"verdict": "warn"},
        "none": {"verdict": None},
        "failed": {"status": "failed", "verdict": None},
        "calc": {"kind": SimKind.ENGCALC},
    }
    for name, change in bad.items():
        store.save_run(good.model_copy(update={"id": name, **change}))
        with pytest.raises(ValidationFailed) as caught:
            wf.request_approval(store, _propose(store, gate, name, [name]), "agent")
        assert "cite a completed, passing run" in caught.value.details["problems"][0]
    assert seen == [[], [], [], [], ["calc"]]  # the validator still runs, but can't open the gate
    seen.clear()
    wf.request_approval(store, _propose(store, gate, "ok", ["empty", good.id]), "agent")
    assert seen == [[good.id]]


def _circuit_only(store: ProjectStore) -> None:
    proposal_id = _propose(store, Gate.G1, "circuit", kind="circuit")
    wf.request_approval(store, proposal_id, "agent")
    wf.decide(store, Gate.G1, "approve", proposal_id)


def test_a_circuit_project_goes_from_g2_to_the_outputs(store: ProjectStore) -> None:
    _circuit_only(store)
    assert store.load_project().kind == "circuit"
    for stage in (Stage.ACTUATION_SELECTION, Stage.MECH_DESIGN):
        with pytest.raises(GateLocked, match="isn't part of this project"):
            wf.check_window(store, stage)
    _pass(store, Gate.G2)
    assert store.load_project().stage is Stage.OUTPUTS
    wf.check_window(store, Stage.OUTPUTS)
    with pytest.raises(GateLocked, match="isn't part of this project"):
        wf.check_window(store, Stage.MECH_DESIGN)


def test_the_kind_comes_from_the_signed_approval(store: ProjectStore) -> None:
    _pass(store, Gate.G1, Gate.G2)
    with store.edit_project() as project:  # an agent that edits the file to skip two gates
        project.kind, project.stage = "circuit", Stage.OUTPUTS
    with pytest.raises(GateLocked, match="no valid signed approval"):
        wf.check_window(store, Stage.OUTPUTS)
    record = store.list_decisions()[0]
    assert verify(store.id, record)
    assert not verify(store.id, record.model_copy(update={"kind": "circuit"}))
    assert not verify(store.id, record.model_copy(update={"kind": None}))


def test_approvals_from_before_kinds_stay_valid(store: ProjectStore) -> None:
    old = Decision(id="d", gate=Gate.G1, decision="approve")
    fields = old.model_dump(mode="json", exclude={"signature", "kind"})
    data = json.dumps({"project_id": store.id, "decision": fields}, sort_keys=True).encode()
    key = (config_dir() / "decision.key").read_bytes() if sign(store.id, old) else b""
    assert verify(store.id, old.model_copy(update={"signature": hmac.new(key, data, "sha256").hexdigest()}))


def test_reopening_g1_can_change_the_kind(store: ProjectStore) -> None:
    _circuit_only(store)
    _pass(store, Gate.G2)
    wf.reopen(store, Gate.G1)
    assert Stage.MECH_DESIGN not in store.load_project().stale_stages
    _pass(store, Gate.G1, Gate.G2)
    assert store.load_project().kind == "full"
    assert store.load_project().stage is Stage.ACTUATION_SELECTION
    wf.reopen(store, Gate.G1)
    _circuit_only(store)
    assert store.load_project().stale_stages == [
        Stage.ELECTRONICS_DESIGN,
        Stage.ELECTRONICS_SIM,
        Stage.OUTPUTS,
    ]


def test_a_circuit_project_cannot_promise_motion(store: ProjectStore) -> None:
    store.save_requirements(
        [Requirement(id="R1", text="Turns fast", category="performance", tags=["motion"])]
    )
    proposal_id = _propose(store, Gate.G1, kind="circuit")
    with pytest.raises(ValidationFailed) as error:
        wf.request_approval(store, proposal_id, "agent")
    assert "nothing checks requirements tagged 'motion': R1" in str(error.value.details)
