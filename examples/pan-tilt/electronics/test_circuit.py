from typing import Any

import circuit_design
import pytest
from forge_core import workflow
from forge_core.errors import ValidationFailed
from forge_core.schemas import Gate, Stage
from forge_core.store import Workspace
from forge_electronics.reference import pan_tilt
from forge_tools import ToolContext, call_tool

OPTIONS = [{"id": "a", "title": "Stepper and servo"}, {"id": "b", "title": "Two geared servos"}]


def test_reference_circuit_goes_through_g2_with_tools_only(workspace: Workspace) -> None:
    project = workspace.create("Pan tilt")

    def call(name: str, /, **args: Any) -> dict[str, Any]:
        return call_tool(name, args, ToolContext(workspace, project.id))

    def propose(**more: Any) -> str:
        made = call("proposal_create", title="t", options=OPTIONS, recommended_option_id="a", **more)
        return made["proposal"]["id"]

    call("requirements_set", requirements=circuit_design.REQUIREMENTS)
    concept = propose()
    call("workflow_request_approval", proposal_id=concept)
    workflow.decide(project, Gate.G1, "approve", concept)  # the user's part

    circuit_design.build(call)
    report = call("circuit_validate")
    assert report["ok"], report["issues"]
    # The package's own reference circuit is this one; keep them the same.
    built, reference = project.load_circuit(), pan_tilt()
    assert {c.ref: (c.component_id, c.value, c.params) for c in built.components} == {
        c.ref: (c.component_id, c.value, c.params) for c in reference.components
    }
    assert {n.name: {(p.ref, p.pin) for p in n.pins} for n in built.nets} == {
        n.name: {(p.ref, p.pin) for p in n.pins} for n in reference.nets
    }

    with pytest.raises(ValidationFailed, match="evidence"):
        call("workflow_request_approval", proposal_id=propose())
    out = circuit_design.simulate(call)
    assert out["failed"] == [] and out["run"]["verdict"] == "pass"
    covered = {r for c in out["run"]["checks"] for r in c["requirement_ids"]}
    assert covered == {r["id"] for r in circuit_design.REQUIREMENTS}

    circuit = propose(evidence_run_ids=[out["run"]["id"]])
    call("workflow_request_approval", proposal_id=circuit)
    workflow.decide(project, Gate.G2, "approve", circuit)
    assert project.load_project().stage is Stage.ACTUATION_SELECTION


def test_a_1_amp_catch_diode_fails() -> None:
    """The converter model leaves the diode's current out, and this once passed at 0.86 mA."""
    from forge_electronics.checks import run_checks
    from forge_electronics.netlist import Analysis
    from forge_electronics.simulation import simulate

    circuit = pan_tilt()
    next(c for c in circuit.components if c.ref == "D1").component_id = "1n5819"
    analysis = Analysis.model_validate(circuit_design.RUN["analysis"])
    checks = {c.name: c for c in run_checks(circuit, simulate(circuit, analysis), analysis)}
    assert not checks["D1 current"].passed
