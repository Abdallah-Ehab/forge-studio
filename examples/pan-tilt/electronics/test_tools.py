"""The electronics and parts tools, one behaviour at a time, on small circuits."""

import base64
import threading
import zipfile
from collections.abc import Callable
from typing import Any

import numpy as np
import pytest
from forge_core import workflow
from forge_core.errors import Cancelled, Conflict, GateLocked, ValidationFailed
from forge_core.schemas import Gate, Proposal, Stage
from forge_core.store import ProjectStore, Workspace
from forge_tools import ToolContext, call_tool, get_tool

Call = Callable[..., dict[str, Any]]


def qty(value: float, unit: str) -> dict[str, Any]:
    return {"value": value, "unit": unit}


TRAN = {"kind": "tran", "stop_time": qty(5, "ms")}
OP = {"kind": "op"}


@pytest.fixture
def store(workspace: Workspace, monkeypatch: pytest.MonkeyPatch) -> ProjectStore:
    """A project in the electronics stages, past a really signed G1."""
    project = workspace.create("Small circuit")
    options = [{"id": "a", "title": "A"}, {"id": "b", "title": "B"}]
    args = {"title": "t", "options": options, "recommended_option_id": "a"}
    made = call_tool("proposal_create", args, ToolContext(workspace, project.id))["proposal"]["id"]
    call_tool("workflow_request_approval", {"proposal_id": made}, ToolContext(workspace, project.id))
    workflow.decide(project, Gate.G1, "approve", made)
    return project


@pytest.fixture
def call(workspace: Workspace, store: ProjectStore) -> Call:
    return lambda name, /, **args: call_tool(name, args, ToolContext(workspace, store.id))


def divider(call: Call) -> None:
    call("circuit_add_component", part_id="generic-dc-source", ref="PS1")
    call("circuit_add_component", part_id="resistor-generic", ref="R1", value=qty(1, "kohm"))
    call("circuit_add_component", part_id="resistor-generic", ref="R2", value=qty(1, "kohm"))
    call("circuit_connect", net="IN", pins=["PS1.V+", "R1.1"], voltage=qty(5, "V"))
    call("circuit_connect", net="OUT", pins=["R1.2", "R2.1"])
    call("circuit_connect", net="GND", pins=["R2.2", "PS1.V-"])


def set_requirement(store: ProjectStore, **fields: Any) -> None:
    from forge_core.schemas import Requirement

    base = {"id": "E-1", "text": "Output", "category": "performance", "tags": ["electrical"]}
    store.save_requirements([Requirement.model_validate({**base, **fields})])


def events(store: ProjectStore, kind: str) -> list[dict[str, Any]]:
    return [e.data for e in store.events.read() if e.type == kind]


def test_parts_tools_need_no_project(workspace: Workspace) -> None:
    ctx = ToolContext(workspace)
    limit = {"name": "holding_torque", "min": qty(0.4, "N*m")}
    found = call_tool("parts_search", {"query": "stepper", "constraints": [limit]}, ctx)
    assert {p["id"] for p in found["parts"]} == {"stepperonline-17hs19-2004s1", "pololu-1474"}
    assert call_tool("parts_search", {"limit": 3}, ToolContext(workspace))["total"] > 40
    part = call_tool("parts_get", {"part_id": "tmc2209-stepstick"}, ToolContext(workspace))["part"]
    assert part["verification"] == "unverified"


def test_editing_emits_the_contract_events(call: Call, store: ProjectStore) -> None:
    divider(call)
    assert [e["ref"] for e in events(store, "circuit.component_added")] == ["PS1", "R1", "R2"]
    assert events(store, "circuit.net_connected")[-1]["name"] == "GND"
    out = call("circuit_update_component", ref="R2", value=qty(2, "kohm"))
    assert out["component"]["value"] == qty(2, "kohm")
    assert events(store, "circuit.component_added")[-1]["value"] == qty(2, "kohm")
    out = call("circuit_remove", refs=["R1"], pins=["R2.2"])
    assert {n["name"] for n in out["changed_nets"]} == {"IN", "OUT", "GND"}
    assert events(store, "circuit.component_removed") == [{"ref": "R1"}]
    assert [c["ref"] for c in call("circuit_get")["circuit"]["components"]] == ["PS1", "R2"]
    assert store.load_project().stage is Stage.ELECTRONICS_DESIGN


def test_a_failed_edit_changes_nothing(call: Call, store: ProjectStore) -> None:
    divider(call)
    before = call("circuit_get")
    with pytest.raises(Conflict):
        call("circuit_connect", net="IN", pins=["R2.1"])
    with pytest.raises(ValidationFailed):
        call("circuit_connect", net="NEW", pins=["R1"])
    with pytest.raises(ValidationFailed):
        call("circuit_connect", net="EMPTY")
    with pytest.raises(ValidationFailed):
        call("circuit_update_component", ref="R1", value=qty(1, "V"))
    assert call("circuit_get") == before


def test_unknown_parameter_is_pointed_out(call: Call) -> None:
    params = {"curent_limit": qty(1, "A")}
    out = call("circuit_add_component", part_id="pololu-drv8825-carrier", params=params)
    assert "curent_limit" in out["notes"][0]


def test_arranging_keeps_runs_valid(call: Call, store: ProjectStore) -> None:
    divider(call)
    run = call("spice_run", analysis=OP)["run"]
    assert set(call("circuit_arrange")["moved"]) == {"PS1", "R1", "R2"}
    assert events(store, "circuit.component_added")[-1]["position"]
    assert not call("spice_get_results", run_id=run["id"])["stale"]
    call("circuit_update_component", ref="R1", value=qty(3, "kohm"))
    assert call("spice_get_results", run_id=run["id"])["stale"]


def test_run_streams_frames_and_is_saved(call: Call, store: ProjectStore) -> None:
    divider(call)
    out = call("spice_run", title="Divider", analysis=TRAN)
    run = out["run"]
    assert run["verdict"] == "pass" and run["status"] == "completed" and out["failed"] == []
    assert store.load_project().stage is Stage.ELECTRONICS_SIM
    order = [e.type for e in store.events.read() if e.type.startswith("sim.") and e.type != "sim.progress"]
    assert order == ["sim.started", *["sim.frame_batch"] * (len(order) - 2), "sim.completed"]
    batch = events(store, "sim.frame_batch")[0]
    rows = np.frombuffer(base64.b64decode(batch["frames"]), "<f4").reshape(-1, len(batch["channels"]))
    assert rows[5, batch["channels"].index("V(OUT)")] == pytest.approx(2.5, rel=1e-3)
    assert store.load_run(run["id"]).design_hash == call("circuit_get")["design_hash"]

    view = call("spice_get_results", run_id=run["id"], channels=["V(OUT)"], max_points=20)
    stats = {s["channel"]: s for s in view["statistics"]}
    assert list(stats) == ["V(OUT)"] and view["run"] is None
    whole = call("spice_get_results", run_id=run["id"])
    stats = {s["channel"]: s for s in whole["statistics"]}
    assert stats["I(R1)"]["mean"]["value"] == pytest.approx(2.5e-3, rel=1e-3)
    assert whole["run"]["checks"] == run["checks"]
    trace = view["traces"][0]
    assert trace["unit"] == "V" and len(trace["axis"]) == len(trace["values"]) <= 20
    with pytest.raises(ValidationFailed, match="no channels"):
        call("spice_get_results", run_id=run["id"], channels=["V(NOPE)"])


def test_same_inputs_same_hash(call: Call) -> None:
    divider(call)
    first, second = (call("spice_run", analysis=OP)["run"] for _ in range(2))
    assert first["inputs_hash"] == second["inputs_hash"] and first["checks"] == second["checks"]
    assert call("spice_run", analysis=TRAN)["run"]["inputs_hash"] != first["inputs_hash"]


def test_frequency_sweep(call: Call, store: ProjectStore) -> None:
    divider(call)
    call("circuit_add_component", part_id="capacitor-ceramic-generic", ref="C1", value=qty(1, "uF"))
    call("circuit_connect", net="OUT", pins=["C1.1"])
    call("circuit_connect", net="GND", pins=["C1.2"])
    sweep = {
        "kind": "ac",
        "start_frequency": qty(1, "Hz"),
        "stop_frequency": qty(100, "kHz"),
        "ac_source": "PS1",
    }
    cutoff = {
        "channel": "V(OUT)",
        "statistic": "cutoff",
        "target": qty(318.3, "Hz"),
        "tolerance": qty(1, "%"),
    }
    run = call("spice_run", analysis=sweep, measurements=[cutoff])["run"]
    assert run["verdict"] == "pass" and events(store, "sim.frame_batch") == []
    stats = call("spice_get_results", run_id=run["id"])["statistics"]
    assert next(s for s in stats if s["channel"] == "V(OUT)")["maximum"] == pytest.approx(0.5, rel=1e-3)


def test_broken_circuits_are_not_simulated(call: Call, store: ProjectStore) -> None:
    divider(call)
    call("circuit_remove", pins=["R2.2"])
    with pytest.raises(ValidationFailed) as caught:
        call("spice_run", analysis=OP)
    assert any("R2.2" in p for p in caught.value.details["problems"])
    assert store.list_runs() == []


def test_failed_and_cancelled_runs_are_recorded(
    call: Call, store: ProjectStore, workspace: Workspace
) -> None:
    divider(call)
    wrong = {"channel": "V(NOPE)", "target": qty(1, "V")}
    with pytest.raises(ValidationFailed):
        call("spice_run", analysis=OP, measurements=[wrong])
    failed = store.list_runs()[-1]
    assert failed.status == "failed" and failed.verdict is None and "V(NOPE)" in (failed.error or "")

    cancel = threading.Event()

    def stop(fraction: float, message: str) -> None:
        cancel.set()

    long = {"kind": "tran", "stop_time": qty(900, "ms"), "max_step": qty(100, "ns")}
    ctx = ToolContext(workspace, store.id, cancel=cancel, on_progress=stop)
    with pytest.raises(Cancelled):
        call_tool("spice_run", {"analysis": long}, ctx)
    assert store.list_runs()[-1].status == "cancelled"
    assert events(store, "sim.completed")[-1]["status"] == "cancelled"


def g2(call: Call, store: ProjectStore, *runs: str) -> str:
    """Ask for G2 approval. Returns the problems, or "" when the gate now waits for the user."""
    option = [{"id": "a", "title": "A"}]
    made = call("proposal_create", title="t", options=option, evidence_run_ids=list(runs))["proposal"]["id"]
    try:
        call("workflow_request_approval", proposal_id=made)
    except ValidationFailed as exc:
        return " | ".join(exc.details["problems"])
    return ""


def test_g2_refuses_missing_failing_and_stale_evidence(call: Call, store: ProjectStore) -> None:
    set_requirement(store, metric="V(OUT)", target=qty(2.5, "V"))
    divider(call)
    nothing_cited = g2(call, store)
    assert "cite a completed, passing run" in nothing_cited
    assert "no cited run checks requirement E-1 (Output)" in nothing_cited

    call("circuit_update_component", ref="R2", value=qty(2, "kohm"))
    failing = call("spice_run", analysis=OP)
    assert failing["run"]["verdict"] == "fail" and "E-1" in failing["failed"][0]
    assert "cite a completed, passing run" in g2(call, store, failing["run"]["id"])

    call("circuit_update_component", ref="R2", value=qty(1, "kohm"))
    good = call("spice_run", analysis=OP)["run"]["id"]
    call("circuit_update_component", ref="R2", value=qty(1.01, "kohm"))
    assert "has changed since" in g2(call, store, good)

    current = call("spice_run", analysis=OP)["run"]["id"]
    assert g2(call, store, current) == ""
    assert store.load_project().stage is Stage.AWAITING_APPROVAL
    with pytest.raises(GateLocked):
        call("circuit_remove", refs=["R2"])


def test_g2_refuses_uncovered_requirements_and_moved_targets(call: Call, store: ProjectStore) -> None:
    set_requirement(store)
    divider(call)
    assert "no cited run checks requirement E-1" in g2(
        call, store, call("spice_run", analysis=OP)["run"]["id"]
    )
    set_requirement(store, metric="V(OUT)", target=qty(2.5, "V"))
    run = call("spice_run", analysis=OP)["run"]["id"]
    set_requirement(store, metric="V(OUT)", target=qty(3, "V"))
    assert "requirement E-1 has changed since" in g2(call, store, run)


# The unloaded output is 2.5 V.
BASE = {"metric": "V(OUT)", "target": qty(2.45, "V"), "comparator": "ge", "tolerance": qty(5, "%")}


@pytest.mark.parametrize(
    "change",
    [
        {"target": qty(2.4, "V")},
        {"tolerance": qty(1, "%")},
        {"comparator": "le"},
        {"metric": "V(IN)"},
        {"priority": "should"},
    ],
    ids=lambda change: next(iter(change)),
)
def test_g2_refuses_a_run_from_before_a_requirement_changed(
    call: Call, store: ProjectStore, change: dict[str, Any]
) -> None:
    set_requirement(store, **BASE)
    divider(call)
    old = call("spice_run", analysis=OP)["run"]["id"]
    set_requirement(store, **{**BASE, **change})
    assert "requirement E-1 has changed since" in g2(call, store, old)
    set_requirement(store, **BASE)
    assert g2(call, store, old) == ""


def test_g2_notices_a_reworded_requirement_without_a_number(call: Call, store: ProjectStore) -> None:
    set_requirement(store, text="Output is about 2.5 V")
    divider(call)
    measured = [{"channel": "V(OUT)", "target": qty(2.5, "V"), "requirement_ids": ["E-1"]}]
    old = call("spice_run", analysis=OP, measurements=measured)["run"]["id"]
    set_requirement(store, text="Output is about 3.3 V")
    assert "requirement E-1 has changed since" in g2(call, store, old)
    new = call("spice_run", analysis=OP, measurements=measured)["run"]["id"]
    assert g2(call, store, old, new) == ""


def test_reopening_g1_to_change_a_requirement_outdates_the_run(call: Call, store: ProjectStore) -> None:
    def approve_g1(target: dict[str, Any]) -> None:
        requirement = {"id": "E-1", "text": "Output", "category": "performance", "tags": ["electrical"]}
        call("requirements_set", requirements=[{**requirement, **BASE, "target": target}])
        options = [{"id": "a", "title": "A"}, {"id": "b", "title": "B"}]
        made = call("proposal_create", title="t", options=options, recommended_option_id="a")
        call("workflow_request_approval", proposal_id=made["proposal"]["id"])
        workflow.decide(store, Gate.G1, "approve", made["proposal"]["id"])  # the user's part

    workflow.reopen(store, Gate.G1)
    approve_g1(qty(2.45, "V"))
    divider(call)
    old = call("spice_run", analysis=OP)["run"]["id"]
    with pytest.raises(GateLocked):
        call("requirements_set", requirements=[])
    workflow.reopen(store, Gate.G1)
    approve_g1(qty(2.4, "V"))
    assert "requirement E-1 has changed since" in g2(call, store, old)
    assert g2(call, store, call("spice_run", analysis=OP)["run"]["id"]) == ""


def test_g2_refuses_design_errors_and_sweeps_alone(call: Call, store: ProjectStore) -> None:
    from forge_tools.electronics import circuit_evidence

    divider(call)
    sweep = {
        "kind": "ac",
        "start_frequency": qty(1, "Hz"),
        "stop_frequency": qty(1, "kHz"),
        "ac_source": "PS1",
    }
    gain = {"channel": "V(OUT)", "statistic": "max", "target": 0.5}
    run = call("spice_run", analysis=sweep, measurements=[gain])["run"]["id"]
    assert "frequency sweep checks no ratings" in g2(call, store, run)
    call("circuit_connect", net="IN", voltage=qty(6, "V"))
    proposal = Proposal.model_validate(
        {
            "id": "p",
            "gate": "G2",
            "stage": "ELECTRONICS_SIM",
            "title": "t",
            "options": [{"id": "a", "title": "A"}],
        }
    )
    assert any("rail 'IN' is 6 V" in p for p in circuit_evidence(store, proposal, []))


def test_no_tool_escapes_its_stage() -> None:
    for name in ("add_component", "update_component", "connect", "remove", "arrange"):
        spec = get_tool(f"circuit_{name}")
        assert not spec.read_only and spec.stage is Stage.ELECTRONICS_DESIGN
    assert get_tool("spice_run").read_only and get_tool("spice_run").long_running


def test_kicad_export(call: Call, store: ProjectStore) -> None:
    with pytest.raises(ValidationFailed, match="empty"):
        call("kicad_export")
    divider(call)
    out = call("kicad_export")
    assert out["files"][0] == f"electronics/kicad/{store.id}.kicad_sch"
    assert all(store.resolve(f).is_file() for f in out["files"])
    assert out["erc"]["violations"] == [] and (out["erc"]["ran"] or out["erc"]["reason"])


def test_export_of_a_circuit_alone(call: Call, store: ProjectStore) -> None:
    divider(call)
    out = call("outputs_export", contents=["circuit", "parts_list", "print"])
    assert f"circuit/{store.id}.kicad_sch" in out["files"] and out["notes"] == ["There are no 3D parts yet."]
    with zipfile.ZipFile(store.resolve(out["path"])) as archive:
        table = archive.read("parts_list.csv").decode("utf-8-sig")
    assert "2," in table and "R1 R2" in table  # equal resistors share a row


def test_run_states_the_currents_it_leaves_out(call: Call) -> None:
    divider(call)
    call("circuit_add_component", part_id="esp32-devkitc-32e", ref="U1")
    call("circuit_connect", net="GND", pins=["U1.GND"])
    call("circuit_connect", net="OUT", pins=["U1.IO34"])
    run = call("spice_run", analysis=OP)["run"]
    assert any(
        "U1 is powered from its USB port, whose current isn't counted" in a for a in run["assumptions"]
    )
    assert call("spice_get_results", run_id=run["id"])["run"]["assumptions"] == run["assumptions"]
