import shutil
from pathlib import Path
from typing import Any

import pytest
from forge_core.errors import GateLocked, NotFound
from forge_core.store import Workspace
from forge_tools import ToolContext, call_tool
from forge_tools.examples import _examples

MS, S = "ms", "s"
needs_compiler = pytest.mark.skipif(shutil.which("arduino-cli") is None, reason="arduino-cli isn't installed")


class Started:
    def __init__(self, folder: Path, example: str) -> None:
        self.workspace = Workspace(folder / "projects")
        args = {"example_id": example}
        made = call_tool("project_start_example", args, ToolContext(self.workspace, None, actor="user"))
        self.project = made["project"]

    def call(self, name: str, /, **args: Any) -> dict[str, Any]:
        return call_tool(name, args, ToolContext(self.workspace, self.project["id"], actor="user"))


def test_an_unknown_example_is_refused(tmp_path: Path) -> None:
    with pytest.raises(NotFound):
        Started(tmp_path, "nothing")


@pytest.mark.parametrize("example", list(_examples()))
def test_every_example_is_a_working_draft(tmp_path: Path, example: str) -> None:
    started = Started(tmp_path, example)
    assert "Try this:" in started.project["description"] and not started.project["approved_gates"]
    draft = started.call("bench_open")
    assert len(draft["circuit"]["components"]) == len(_examples()[example].parts)
    assert not started.call("circuit_get")["circuit"]["components"]
    pressed = [{"control": c["id"], "value": True} for c in draft["controls"] if c["kind"] == "button"]
    out = started.call("bench_simulate", changes=pressed, duration={"value": 100, "unit": MS})
    assert out["error"] is None and not out["problems"] and not out["unfinished"]
    if not _examples()[example].code:
        light = next(x for x in out["levels"] if x["channel"] == "I(D1)")
        assert 0.005 < light["peak"]["value"] < 0.02
    codes = started.call("firmware_get", ref="U1")["boards"] if _examples()[example].code else []
    assert all(b["code"] for b in codes if b["ref"] == "U1")


@needs_compiler
@pytest.mark.parametrize(
    ("example", "channel", "least"),
    [("blink", "I(D1)", 0.005), ("traffic-light", "I(D3)", 0.005), ("knob-bar", "I(D1)", 0.003),
     ("motor-speed", "I(M1)", 0.02), ("two-way-motor", "I(M1)", 0.02)],
)  # fmt: skip
def test_the_code_moves_something(tmp_path: Path, example: str, channel: str, least: float) -> None:
    started = Started(tmp_path, example)
    out = started.call("firmware_run", ref="U1", length={"value": 1, "unit": S})
    assert out["run"]["status"] == "completed" and not out["notes"]
    results = started.call("spice_get_results", run_id=out["run"]["id"])
    peak = max(abs(x["maximum"]["value"]) for x in results["statistics"] if x["channel"] == channel)
    assert peak > least


@needs_compiler
def test_the_weather_station_shows_the_temperature(tmp_path: Path) -> None:
    out = Started(tmp_path, "weather-station").call("firmware_run", ref="U1", length={"value": 1, "unit": S})
    assert out["serial"].startswith("25.00 C") and all(p["answered"] for p in out["parts"])


def _changes(seconds: float, **values: Any) -> dict[str, Any]:
    changes = [{"control": name.replace("__", "."), "value": v} for name, v in values.items()]
    return {"at": {"value": seconds, "unit": S}, "changes": changes}


def _seen(started: Started, out: dict[str, Any], at: float) -> dict[str, str]:
    look = {"run_id": out["run"]["id"], "at": {"value": at, "unit": S}, "as_text": True}
    return started.call("firmware_get_display", **look)["texts"]


@needs_compiler
def test_the_parking_sensor_warns(tmp_path: Path) -> None:
    started = Started(tmp_path, "parking-sensor")
    moments = [_changes(0.5, U2__distance=8), _changes(1, U2__distance=420)]
    out = started.call("firmware_run", ref="U1", length={"value": 1.5, "unit": S}, moments=moments)
    assert not out["notes"] and all(p["answered"] for p in out["parts"])
    sound = [_seen(started, out, t)["BZ1"] for t in (0.03, 0.2, 0.9, 1.4)]
    tones = [float(x.split()[0]) if "Hz" in x else 0 for x in sound]
    assert tones == pytest.approx([1000, 0, 1500, 0], rel=0.01)
    assert not [c for c in out["run"]["checks"] if not c["passed"]]


@needs_compiler
def test_the_running_light_follows_the_knob_and_the_button(tmp_path: Path) -> None:
    started = Started(tmp_path, "running-light")
    moments = [_changes(0.6, RV1__position=1.0), _changes(0.8, SW1__active=True)]
    out = started.call("firmware_run", ref="U1", length={"value": 1.1, "unit": S}, moments=moments)
    assert not out["notes"] and not [c for c in out["run"]["checks"] if not c["passed"]]
    names = [f"I(D{n})" for n in range(1, 9)]
    signals = started.call("spice_get_results", run_id=out["run"]["id"], channels=names)

    def lit(at: float) -> str:
        found = ""
        for one in signals["traces"]:
            before = [amps for t, amps in zip(one["axis"], one["values"], strict=True) if t <= at]
            found += "o" if before[-1] > 2e-3 else "."
        return found

    assert [lit(0.08 + 0.161 * n) for n in range(4)] == ["o.......", ".o......", "..o.....", "...o...."]
    seen = {lit(0.85 + 0.01 * n) for n in range(24)}
    assert {"oooooooo", "...oo...", "o......o"} <= seen


@needs_compiler
def test_the_night_light_needs_dark_and_somebody(tmp_path: Path) -> None:
    started = Started(tmp_path, "night-light")
    moments = [_changes(0.3, U2__active=True), _changes(0.6, R1__light=3)]
    out = started.call("firmware_run", ref="U1", length={"value": 1, "unit": S}, moments=moments)
    signals = started.call("spice_get_results", run_id=out["run"]["id"], channels=["I(D1)"])
    [lamp] = signals["traces"]
    lit = [t for t, amps in zip(lamp["axis"], lamp["values"], strict=True) if amps > 0.005]
    assert 0.6 < min(lit) < 0.75


@needs_compiler
def test_the_thermometer_writes_words(tmp_path: Path) -> None:
    started = Started(tmp_path, "lcd-thermometer")
    moments = [_changes(1, U2__temperature=-3.4, U2__humidity=22)]
    out = started.call("firmware_run", ref="U1", length={"value": 2.5, "unit": S}, moments=moments)
    assert all(p["answered"] for p in out["parts"])
    assert _seen(started, out, 0.9)["DS1"] == "25.0 °C  50 %\nFeels good"
    assert _seen(started, out, 2.4)["DS1"] == "-3.4 °C  22 %\nAir is too dry"


@needs_compiler
def test_the_ring_follows_the_knob(tmp_path: Path) -> None:
    started = Started(tmp_path, "colour-ring")
    moments = [_changes(0.2, U2__position=-2), _changes(0.5, U2__pressed=True)]
    out = started.call("firmware_run", ref="U1", length={"value": 0.8, "unit": S}, moments=moments)
    assert _seen(started, out, 0.1)["DS1"].split()[0] == "#FF3C00"
    assert _seen(started, out, 0.4)["DS1"].split()[10] == "#FF3C00"
    assert _seen(started, out, 0.7)["DS1"].split()[10] == "#00C83C"


def test_a_machine_comes_with_its_parts_and_approves_nothing(tmp_path: Path) -> None:
    started = Started(tmp_path, "sliding-gate")
    assert started.project["approved_gates"] == {} and started.project["stage"] == "INTAKE"
    machine = started.call("machine_get")
    assert [m["works"] for m in machine["motors"]] == [True] and len(machine["links"]) == 2
    high = [
        {"control": "U1.D9", "value": {"level": "high"}},
        {"control": "U1.D10", "value": {"level": "low"}},
    ]
    out = started.call("machine_run", use_code=False, length={"value": 0.5, "unit": "s"}, before=high)
    assert next(j for j in out["joints"] if j["joint_id"] == "slide")["end"]["value"] > 20
    # Its parts are there to try. Changing them is designing, and that still needs the user's approval.
    with pytest.raises(GateLocked):
        started.call("cad_update_part", part_id="gate", name="Another gate")
