from pathlib import Path
from typing import Any

import pytest
from forge_core.errors import NotFound, ValidationFailed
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
