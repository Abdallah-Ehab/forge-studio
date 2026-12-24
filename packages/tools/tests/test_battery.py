"""How long a battery lasts, asked through the tool."""

from pathlib import Path
from typing import Any

import pytest
from forge_core.errors import NotFound, ValidationFailed
from forge_core.schemas import Circuit
from forge_core.store import ProjectStore, Workspace
from forge_core.units import q
from forge_electronics.circuit import add_component
from forge_electronics.reference import wire
from forge_parts import get_part
from forge_tools import ToolContext, call_tool

MA, S = "mA", "s"


@pytest.fixture
def store(tmp_path: Path) -> ProjectStore:
    return Workspace(tmp_path / "projects").create("Battery")


def fill(store: ProjectStore, parts: dict[str, tuple[str, str | None]], nets: dict[str, str]) -> None:
    c = Circuit()
    for ref, (part, value) in parts.items():
        add_component(c, part, ref, q(value) if value else None)
    wire(c, nets)
    with store.edit_circuit() as target:
        target.components, target.nets, target.rails = c.components, c.nets, c.rails


def call(store: ProjectStore, tool: str, actor: Any = "user", **args: Any) -> dict[str, Any]:
    return call_tool(tool, args, ToolContext(Workspace(store.root.parent), store.id, actor=actor))


def life(store: ProjectStore, **args: Any) -> dict[str, Any]:
    return call(store, "calc_battery_life", ref="BT1", **args)


def resistor(store: ProjectStore, battery: str, ohms: str) -> None:
    fill(store, {"BT1": (battery, None), "R1": ("resistor-generic", ohms)},
         {"PLUS": "BT1.V+ R1.1", "GND": "BT1.V- R1.2"})  # fmt: skip


def uno(store: ProjectStore, battery: str, pin: str = "VIN") -> None:
    parts = {"BT1": (battery, None), "SW1": ("pushbutton-generic", None), "U1": ("arduino-uno-r3", None),
             "R1": ("resistor-generic", "1 kohm")}  # fmt: skip
    fill(store, parts, {"PLUS": "BT1.V+ SW1.1", "ON": f"SW1.2 U1.{pin}", "RAIL": "U1.5V R1.1",
                        "GND": "BT1.V- U1.GND R1.2"})  # fmt: skip


def test_what_the_draft_draws_now(store: ProjectStore) -> None:
    # 6 V / (59.1 + 0.9) ohm = 100 mA: 2500 mAh down to 3.2 V, 1700 mAh down to 4.8 V.
    resistor(store, "battery-4xaa", "59.1 ohm")
    out = life(store)
    assert out["average_current"]["value"] == pytest.approx(100, rel=1e-3)
    assert out["shortest"]["value"] == pytest.approx(17, rel=0.01)
    assert out["longest"]["value"] == pytest.approx(25, rel=0.01)
    assert out["summary"] == "About 17 to 25 hours" and out["run_id"] is None and not out["warnings"]


def test_an_arduino_counts_with_what_the_board_itself_draws(store: ProjectStore) -> None:
    # 5 V / 1 kohm = 5 mA, and 50 mA for the board, whose regulator the simulation has already counted.
    uno(store, "battery-9v-block")
    call(store, "bench_open")
    call(store, "bench_simulate", changes=[{"control": "SW1.active", "value": True}])
    out = life(store)
    assert out["average_current"]["value"] == pytest.approx(55, rel=0.01)
    assert out["summary"].startswith("Up to") and [b["ref"] for b in out["boards"]] == ["U1"]
    assert any("34.5 mA" in a for a in out["advice"])
    assert out["result"]["assumptions"][0].startswith("It ends when the battery falls below the 7 V")

    call(store, "bench_simulate", changes=[{"control": "SW1.active", "value": False}])
    with pytest.raises(ValidationFailed, match="nothing draws current"):
        life(store)


def test_a_sleeping_phase(store: ProjectStore) -> None:
    resistor(store, "battery-4xaa", "59.1 ohm")
    phases = [
        {"name": "awake", "draft": True, "duration": {"value": 6, "unit": S}},
        {"name": "asleep", "current": {"value": 1, "unit": MA}, "duration": {"value": 54, "unit": S}},
    ]
    out = life(store, phases=phases)
    assert out["average_current"]["value"] == pytest.approx(0.1 * 100 + 0.9 * 1, rel=1e-3)
    assert out["phases"][0]["share_of_charge"] == pytest.approx(10 / 10.9, rel=1e-3)
    assert out["advice"][0] == "“awake” uses 92% of the charge."


def test_a_recorded_run(store: ProjectStore) -> None:
    resistor(store, "battery-4xaa", "59.1 ohm")
    call(store, "bench_open")
    run = call(store, "bench_record", title="On", length={"value": 50, "unit": "ms"})["run"]
    # The draft changes afterwards, but the run keeps its circuit.
    call(store, "bench_edit", operations=[{"op": "remove", "ref": "R1"}])
    out = life(store, phases=[{"run_id": run["id"]}])
    assert out["average_current"]["value"] == pytest.approx(100, rel=1e-3)


def test_too_little_voltage_and_other_supplies(store: ProjectStore) -> None:
    uno(store, "battery-4xaa")
    out = life(store, phases=[{"current": {"value": 60, "unit": MA}}])
    assert out["warnings"][0].startswith("U1 needs at least 7 V, but BT1 gives only 6 V")
    resistor(store, "generic-dc-source", "59.1 ohm")
    with pytest.raises(ValidationFailed, match="isn't a battery"):
        life(store)
    with pytest.raises(NotFound):
        call(store, "calc_battery_life", ref="BT7")


def test_an_agent_gets_evidence_only_without_the_draft(store: ProjectStore) -> None:
    resistor(store, "battery-4xaa", "59.1 ohm")
    out = call(store, "calc_battery_life", "agent", ref="BT1")
    assert store.load_run(out["run_id"]).parameters["draft"] is True
    phases = [{"current": {"value": 10, "unit": MA}}]
    out = call(store, "calc_battery_life", "agent", capacity={"value": 1200, "unit": "mA*h"}, phases=phases)
    assert out["longest"]["value"] == pytest.approx(120)
    assert "draft" not in store.load_run(out["run_id"]).parameters


def test_another_cell_of_the_same_shape_has_only_its_printed_capacity(store: ProjectStore) -> None:
    params = {"capacity": {"value": 2000, "unit": "mA*h"}, "output_voltage": {"value": 4.8, "unit": "V"}}
    own = call(store, "parts_save_own", name="4 x NiMH", like="battery-4xaa", params=params)
    part = own["part"]["id"]
    assert get_part(part).params["capacity"] == q("2000 mA*h")
    out = call(store, "calc_battery_life", battery_id=part, phases=[{"current": {"value": 100, "unit": MA}}])
    assert out["shortest"] is None and out["longest"]["value"] == pytest.approx(20)


NINE = ("battery-9v-block", None)
UNO = ("arduino-uno-r3", None)


@pytest.mark.parametrize("ref", ["BT1", "BT2"])
def test_batteries_in_a_row_both_feed_the_board(store: ProjectStore, ref: str) -> None:
    fill(store, {"BT1": NINE, "BT2": NINE, "U1": UNO},
         {"GND": "BT1.V- U1.GND", "MID": "BT1.V+ BT2.V-", "PLUS": "BT2.V+ U1.VIN"})  # fmt: skip
    out = call(store, "calc_battery_life", ref=ref)
    assert out["average_current"]["value"] == pytest.approx(50, rel=0.02)
    assert [b["ref"] for b in out["boards"]] == ["U1"] and not any(
        "isn't powered" in w for w in out["warnings"]
    )


def test_a_coil_does_not_feed_what_its_contact_switches(store: ProjectStore) -> None:
    fill(store, {"BT1": ("battery-4xaa", None), "BT2": NINE, "U1": UNO,
          "K1": ("relay-songle-srd-05vdc", None)},
         {"COIL": "BT1.V+ K1.A1", "GND": "BT1.V- K1.A2 BT2.V- U1.GND", "NINE": "BT2.V+ K1.COM",
          "ON": "K1.NO U1.VIN"})  # fmt: skip
    out = life(store)
    assert out["average_current"]["value"] == pytest.approx(6 / 70.9 * 1000, rel=0.02) and not out["boards"]
    assert [b["ref"] for b in call(store, "calc_battery_life", ref="BT2")["boards"]] == ["U1"]


@pytest.mark.parametrize("chip", ["lm2596s-5.0", "lm2596s-adj"])
def test_behind_a_buck_converter_a_board_takes_less(store: ProjectStore, chip: str) -> None:
    parts = {"BT1": NINE, "U2": (chip, None), "U1": UNO, "R1": ("resistor-generic", "3 kohm"),
             "R2": ("resistor-generic", "1 kohm")}  # fmt: skip
    feedback = "U2.OUT U1.5V" + (" U2.FB" if chip.endswith("5.0") else " R1.1")
    nets = {"PLUS": "BT1.V+ U2.VIN", "RAIL": feedback, "GND": "BT1.V- U2.GND U2.ON_OFF U1.GND R2.2"}
    nets["FB"] = "R1.2 R2.1" + ("" if chip.endswith("5.0") else " U2.FB")
    if chip.endswith("5.0"):
        nets["RAIL"] += " R1.1"
    fill(store, parts, nets)
    out = life(store)
    draws = out["boards"][0]["awake"]["value"]
    assert draws == pytest.approx(50 * 5 / 9 / (0.8 if chip.endswith("5.0") else 0.73), rel=0.03)
    assert any(f"draws about {draws:.3g} mA of this" in a for a in out["advice"]), out["advice"]


def test_a_motor_driver_feeds_the_board_too(store: ProjectStore) -> None:
    fill(store, {"BT1": NINE, "U2": ("l298n-module", None), "U1": UNO},
         {"PLUS": "BT1.V+ U2.+12V", "GND": "BT1.V- U2.GND U1.GND", "FIVE": "U2.+5V U1.5V"})  # fmt: skip
    out = life(store)
    assert [b["ref"] for b in out["boards"]] == ["U1"]
    assert not any("isn't powered" in w for w in out["warnings"])
    assert out["average_current"]["value"] > 90  # 50 mA for each of the two boards
    with store.edit_circuit() as c:  # without its jumper, it makes no 5 V
        next(x for x in c.components if x.ref == "U2").params["regulator_jumper"] = False
    assert "U1" not in [b["ref"] for b in life(store)["boards"]]
