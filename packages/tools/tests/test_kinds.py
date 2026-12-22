"""A project that is only a circuit, from the idea to its files, through the real tools and checks."""

from pathlib import Path
from typing import Any

import pytest
from forge_core import workflow
from forge_core.errors import GateLocked, ValidationFailed
from forge_core.schemas import Gate, Stage
from forge_core.store import ProjectStore, Workspace
from forge_tools import ToolContext, call_tool


def test_a_circuit_project_from_idea_to_files(tmp_path: Path) -> None:
    store: ProjectStore = Workspace(tmp_path / "projects").create("Lamp")

    def call(name: str, /, **args: Any) -> dict[str, Any]:
        return call_tool(name, args, ToolContext(Workspace(store.root.parent), store.id, actor="agent"))

    def approve(gate: Gate, **proposal: Any) -> None:
        options = [{"id": "a", "title": "One"}, {"id": "b", "title": "Two"}]
        made = call("proposal_create", title="T", options=options, recommended_option_id="a", **proposal)
        call("workflow_request_approval", proposal_id=made["proposal"]["id"])
        workflow.decide(store, gate, "approve", made["proposal"]["id"])

    need = {
        "id": "R1", "text": "The LED gets 10 to 20 mA", "category": "performance", "tags": ["electrical"],
        "metric": "peak I(D1)", "comparator": "le", "target": {"value": 20, "unit": "mA"},
    }  # fmt: skip
    call("requirements_set", requirements=[need])
    approve(Gate.G1, kind="circuit")
    assert call("project_get_status")["project"]["kind"] == "circuit"

    for ref, part, value in (("PS1", "generic-dc-source", None), ("R1", "resistor-generic", 220)):
        extra = {"value": {"value": value, "unit": "ohm"}} if value else {}
        call("circuit_add_component", ref=ref, part_id=part, **extra)
    call("circuit_add_component", ref="D1", part_id="kingbright-wp7113id")
    for net, kind, pins in (
        ("5V", "power", ["PS1.V+", "R1.1"]),
        ("LED", "signal", ["R1.2", "D1.A"]),
        ("GND", "ground", ["PS1.V-", "D1.K"]),
    ):
        call("circuit_connect", net=net, kind=kind, pins=pins)
    run = call("spice_run", title="On", analysis={"kind": "op"})["run"]
    assert run["verdict"] == "pass"
    with pytest.raises(ValidationFailed, match="decided at G1"):
        approve(Gate.G2, kind="full", evidence_run_ids=[run["id"]])
    approve(Gate.G2, evidence_run_ids=[run["id"]])

    status = call("project_get_status")
    assert status["project"]["stage"] == Stage.OUTPUTS and status["next_gate"] is None
    with pytest.raises(GateLocked, match="isn't part of this project"):
        call("cad_create_part", part_id="x", name="x", generator="x")
    assert call("outputs_export")
