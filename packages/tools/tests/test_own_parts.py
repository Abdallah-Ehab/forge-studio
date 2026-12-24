from pathlib import Path
from typing import Any

import pytest
from forge_core import workflow
from forge_core.errors import Conflict, ForgeError, NotFound, ValidationFailed
from forge_core.schemas import Gate
from forge_core.store import Workspace
from forge_tools import ToolContext, call_tool


@pytest.fixture
def workspace(tmp_path: Path) -> Workspace:
    return Workspace(tmp_path / "projects")


def _call(workspace: Workspace, project: str | None, name: str, /, **args: Any) -> dict[str, Any]:
    return call_tool(name, args, ToolContext(workspace, project, actor="agent"))


def test_own_parts_work_in_a_circuit(workspace: Workspace) -> None:
    project = _call(workspace, None, "project_start_example", example_id="first-light")["project"]["id"]
    volts = {"forward_voltage": {"value": 3.1, "unit": "V"}}
    told = {"like": "kingbright-wp7113id", "params": volts, "sources": ["measured by the user"]}
    blue = _call(workspace, None, "parts_save_own", name="Blue LED", **told)
    echo = _call(
        workspace, None, "parts_save_own", name="Echo sensor",
        module={
            "pins": [{"id": "VCC", "kind": "power_in"}, {"id": "TRIG"}, {"id": "GND", "kind": "ground"}],
            "supply_voltage_min": {"value": 4.5, "unit": "V"},
            "supply_voltage_max": {"value": 5.5, "unit": "V"},
            "supply_current": {"value": 15, "unit": "mA"},
        },
    )  # fmt: skip
    assert (
        blue["part"]["verification"] == "unverified" and "measured by the user" in blue["part"]["notes"][-1]
    )
    listed = {p["id"]: p for p in _call(workspace, project, "bench_parts")["parts"]}
    assert listed[blue["part"]["id"]]["own"] and listed[echo["part"]["id"]]["own"]
    assert not listed["kingbright-wp7113id"]["own"]
    add = lambda part, x: {"op": "add", "part_id": part, "x": x, "y": 14}  # noqa: E731
    join = lambda a, b: {"op": "connect", "a": a, "b": b}  # noqa: E731
    draft = _call(
        workspace,
        project,
        "bench_edit",
        operations=[add(blue["part"]["id"], 20), add(echo["part"]["id"], 40)],
    )
    refs = {c["component_id"]: c["ref"] for c in draft["circuit"]["components"]}
    led, module = refs[blue["part"]["id"]], refs[echo["part"]["id"]]
    ops = [join("R1.2", f"{led}.A"), {"op": "ground", "pin": f"{led}.K"}, join("PS1.V+", f"{module}.VCC"),
           {"op": "ground", "pin": f"{module}.GND"}]  # fmt: skip
    ops.append({"op": "remove", "ref": "D1"})
    _call(workspace, project, "bench_edit", operations=ops)
    out = _call(workspace, project, "bench_simulate", changes=[{"control": "SW1.active", "value": True}])
    levels = {x["channel"]: x["final"]["value"] for x in out["levels"]}
    assert out["error"] is None and levels["I(R1)"] == pytest.approx((5 - 3.1) / 220, rel=0.08)
    assert levels[f"I({module})"] == pytest.approx(0.015, rel=0.05)
    assert _call(workspace, project, "board_make")["problems"] == []


def test_a_motor_with_other_numbers(workspace: Workspace) -> None:
    base = _call(workspace, None, "parts_get", part_id="pololu-1101")["part"]
    name, value = next((k, v) for k, v in base["params"].items() if isinstance(v, dict) and v["value"])
    changed = {name: {**value, "value": value["value"] * 2}}
    made = _call(workspace, None, "parts_save_own", name="Big one", like="pololu-1101", params=changed)[
        "part"
    ]
    assert made["params"][name]["value"] == value["value"] * 2 and made["pins"] == base["pins"]


@pytest.mark.parametrize(
    "bad",
    [{}, {"like": "arduino-uno-r3"}, {"like": "nothing"}, {"name": "a\n.control"},
     {"module": {"pins": [{"id": "A"}, {"id": "B"}]}}, {"like": "pololu-1101", "module": {}}],
)  # fmt: skip
def test_what_makes_no_sense_is_refused(workspace: Workspace, bad: dict[str, Any]) -> None:
    with pytest.raises((ValidationFailed, NotFound)):
        _call(workspace, None, "parts_save_own", **{"name": "X", **bad})


def test_an_approved_circuit_keeps_its_parts(workspace: Workspace) -> None:
    store = workspace.create("Lamp")

    def call(name: str, /, **args: Any) -> dict[str, Any]:
        return _call(workspace, store.id, name, **args)

    def lamp(most: float, **more: Any) -> str:
        params = {"max_current": {"value": most, "unit": "mA"}}
        made = call("parts_save_own", name="Lamp", like="kingbright-wp7113id", params=params, **more)
        return made["part"]["id"]

    def approve(gate: Gate, **proposal: Any) -> None:
        options = [{"id": "a", "title": "One"}, {"id": "b", "title": "Two"}]
        made = call("proposal_create", title="T", options=options, recommended_option_id="a", **proposal)
        call("workflow_request_approval", proposal_id=made["proposal"]["id"])
        workflow.decide(store, gate, "approve", made["proposal"]["id"])

    need = {
        "id": "R1", "text": "The LED gets at most 20 mA", "category": "performance", "tags": ["electrical"],
        "metric": "peak I(D1)", "comparator": "le", "target": {"value": 20, "unit": "mA"},
    }  # fmt: skip
    call("requirements_set", requirements=[need])
    approve(Gate.G1, kind="circuit")
    led = lamp(30)
    call("circuit_add_component", ref="PS1", part_id="generic-dc-source")
    call("circuit_add_component", ref="R1", part_id="resistor-generic", value={"value": 220, "unit": "ohm"})
    call("circuit_add_component", ref="D1", part_id=led)
    call("circuit_add_component", ref="SW1", part_id="pushbutton-generic", params={"active": True})
    for net, kind, pins in (
        ("5V", "power", ["PS1.V+", "SW1.1"]),
        ("ON", "signal", ["SW1.2", "R1.1"]),
        ("LED", "signal", ["R1.2", "D1.A"]),
        ("GND", "ground", ["PS1.V-", "D1.K"]),
    ):
        call("circuit_connect", net=net, kind=kind, pins=pins)
    old = call("spice_run", title="On", analysis={"kind": "op"})["run"]["id"]
    lamp(25, replace=True)  # the circuit is the same, but its part isn't
    assert call("spice_get_results", run_id=old)["stale"]
    with pytest.raises(ForgeError, match="not enough evidence") as refused:
        approve(Gate.G2, evidence_run_ids=[old])
    assert "one of its parts has changed" in str(refused.value.to_dict())
    new = call("spice_run", title="On", analysis={"kind": "op"})["run"]["id"]
    assert not call("spice_get_results", run_id=new)["stale"]
    approve(Gate.G2, evidence_run_ids=[new])

    with pytest.raises(Conflict, match="in the approved circuit of Lamp"):
        lamp(5, replace=True)
    with pytest.raises(Conflict, match="in the approved circuit of Lamp"):
        call("parts_remove_own", part_id=led)

    # A switch that somebody flips in the draft doesn't make it another design.
    call("bench_open")
    call("bench_simulate", changes=[{"control": "SW1.active", "value": False}])
    guide = call("outputs_build_guide")["guide"]
    assert guide["final"] and guide["verdicts"][0]["state"] == "passed"
