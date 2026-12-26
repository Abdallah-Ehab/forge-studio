"""Machines that fly: the check before the first flight, and a drone that keeps itself level in a run."""

import shutil
from pathlib import Path
from typing import Any

import pytest
from forge_core.errors import ValidationFailed
from forge_core.store import Workspace
from forge_tools import ToolContext, call_tool
from forge_tools.bench import _load, _save

needs_compiler = pytest.mark.skipif(shutil.which("arduino-cli") is None, reason="arduino-cli isn't installed")
START = {1.9: {"U4.switch_a": 100}, 2.0: {"U4.throttle": 50}}


class Drone:
    def __init__(self, workspace: Workspace, id: str) -> None:
        self.workspace, self.id = workspace, id

    def call(self, name: str, /, **args: Any) -> dict[str, Any]:
        return call_tool(name, args, ToolContext(self.workspace, self.id, actor="user"))

    @property
    def check(self) -> dict[str, Any]:
        return self.call("machine_get")["flight"]["check"]

    def fly(self, seconds: float, moments: dict[float, dict[str, Any]]) -> dict[str, Any]:
        return self.call(
            "machine_run",
            length={"value": seconds, "unit": "s"},
            moments=[
                {
                    "at": {"value": t, "unit": "s"},
                    "changes": [{"control": k, "value": v} for k, v in changes.items()],
                }
                for t, changes in moments.items()
            ],
        )


@pytest.fixture(scope="module")
def built(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, str]:
    """Making it takes some seconds, so each test gets a copy."""
    folder = tmp_path_factory.mktemp("drone")
    context = ToolContext(Workspace(folder / "projects"), None, actor="user")
    return folder / "projects", call_tool("project_start_example", {"example_id": "drone"}, context)[
        "project"
    ]["id"]


@pytest.fixture
def drone(built: tuple[Path, str], tmp_path: Path) -> Drone:
    shutil.copytree(built[0], tmp_path / "projects")
    return Drone(Workspace(tmp_path / "projects"), built[1])


def test_it_knows_before_the_first_flight(drone: Drone) -> None:
    out = drone.call("machine_get")
    check = out["flight"]["check"]
    assert check["verdict"] == "yes" and out["flight"]["works"] and not check["problems"]
    pushes, weighs = check["push"]["value"], check["mass"]["value"]
    assert check["ratio"] == pytest.approx(pushes / weighs, abs=0.01) and 2 < check["ratio"] < 4
    assert sum(r["share"]["value"] for r in check["rotors"]) == pytest.approx(weighs, rel=0.01)
    assert 5 < check["time"]["value"] < 20 and 0.4 < check["throttle"] < 0.6
    assert {x["ref"]: x["kind"] for x in out["links"]} == {"U2": "motion", "U3": "sight"}


def test_a_heavy_battery_keeps_it_on_the_ground(drone: Drone) -> None:
    def weighs(kilos: float) -> dict[str, Any]:
        store = drone.workspace.open(drone.id)
        part = store.load_part("battery")
        assert part.mass
        store.save_part(
            part.model_copy(update={"mass": part.mass.model_copy(update={"value": kilos * 1000})})
        )
        return drone.check

    assert weighs(1.4)["verdict"] == "barely"
    heavy = weighs(4)
    assert heavy["verdict"] == "no" and "lighter" in heavy["says"] and heavy["time"] is None


def test_propellers_on_the_wrong_motors(drone: Drone) -> None:
    flight = drone.call("machine_get")["flight"]["flight"]
    rotors = flight["rotors"]
    swapped = [{**rotors[0], "kind": "ccw"}, *rotors[1:]]
    check = drone.call("machine_flight", flight={**flight, "rotors": swapped})["flight"]["check"]
    assert check["verdict"] == "no" and "M1 turns the wrong way" in check["says"]
    # Without a rotor there is nothing left that could hold its corner.
    check = drone.call("machine_flight", flight={**flight, "rotors": rotors[1:]})["flight"]["check"]
    assert check["verdict"] == "no" and "level" in check["says"]
    assert drone.call("machine_flight", flight=None)["flight"] is None


def test_what_can_not_fly_is_refused(drone: Drone) -> None:
    flight = drone.call("machine_get")["flight"]["flight"]
    for joint, propeller, words in (
        ("nothing", "tmotor-t1045", "no turning joint"),
        ("arm_fl_fixed", "tmotor-t1045", "no turning joint"),
        ("spin_fl", "tmotor-air-20a", "propeller"),
    ):
        rotor = {"joint_id": joint, "propeller": propeller, "kind": "cw"}
        with pytest.raises(ValidationFailed, match=words):
            drone.call("machine_flight", flight={**flight, "rotors": [rotor]})
    with pytest.raises(ValidationFailed, match="flies"):
        drone.call("machine_things", things=[{
            "id": "b", "shape": "box", "width": {"value": 20, "unit": "mm"},
            "depth": {"value": 20, "unit": "mm"},
            "height": {"value": 20, "unit": "mm"}, "mass": {"value": 9, "unit": "g"},
            "x": {"value": 0, "unit": "mm"}, "y": {"value": 400, "unit": "mm"},
        }])  # fmt: skip
    for changes in ({"flight:wind_x": 99}, {"flight:up": 1}, {"flight:restart": 1}):
        with pytest.raises(ValidationFailed):
            drone.fly(0.5, {0.1: changes})


@needs_compiler
def test_it_takes_off_flies_forwards_and_lands(drone: Drone) -> None:
    out = drone.fly(9.2, START | {4.5: {"U4.pitch": 100}, 5.5: {"U4.pitch": 0}, 6: {"U4.throttle": 0}})
    flight = out["flight"]
    assert not out["problems"] and "motors on" in out["serial"]
    assert flight["highest"]["value"] == pytest.approx(750, abs=80)
    assert 10 < flight["leaned"]["value"] < 16
    end = flight["path"][-1]
    assert end["height"]["value"] == pytest.approx(0, abs=5) and end["leans"]["value"] < 1
    assert end["x"]["value"] > 800 and abs(end["y"]["value"]) < 300
    assert flight["throttle"] == pytest.approx(
        drone.check["throttle"], abs=0.05
    )  # as it was worked out before
    assert flight["touches"] and not any(t["propeller"] for t in flight["touches"])


@needs_compiler
def test_a_swapped_wire_turns_it_over(drone: Drone) -> None:
    store = drone.workspace.open(drone.id)
    draft = _load(store)
    assert draft
    for net in draft.circuit.nets:
        for p in net.pins:
            if p.ref == "M1" and p.pin in ("U", "V"):
                p.pin = "V" if p.pin == "U" else "U"
    _save(store, draft)
    assert drone.check["verdict"] == "no"
    out = drone.fly(3.7, START)
    assert any("M1 turns the wrong way" in p for p in out["problems"])
    assert out["flight"]["leaned"]["value"] > 40


@needs_compiler
def test_the_motors_wait_for_the_switch(drone: Drone) -> None:
    out = drone.fly(3, {2: {"U4.throttle": 50}})
    assert out["flight"]["took_off"] is None and "motors on" not in out["serial"]
    assert out["flight"]["path"][-1]["height"]["value"] == 0


@needs_compiler
def test_it_never_starts_in_the_hands_of_somebody(drone: Drone) -> None:
    """With the switch on from the beginning, it waits until it has been off once."""
    switch = "U4.switch_a"
    moments = {0.1: {switch: 100}, 2.0: {"U4.throttle": 50}, 2.3: {switch: 0, "U4.throttle": 0}}
    out = drone.fly(3.8, moments | {2.5: {switch: 100}, 2.6: {"U4.throttle": 50}})
    assert "turn switch A off first" in out["serial"] and not out["problems"]
    assert 2.6 < out["flight"]["took_off"]["value"] < 3.6
