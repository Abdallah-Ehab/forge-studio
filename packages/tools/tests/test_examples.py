import re
import shutil
from itertools import pairwise, product
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from forge_core.errors import ForgeError, GateLocked, NotFound, SandboxViolation
from forge_core.store import Workspace
from forge_core.units import q
from forge_core.workflow import start_by_hand
from forge_tools import ToolContext, call_tool
from forge_tools.driving import FloorLine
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


@pytest.mark.parametrize("example", [e.id for e in _examples().values() if e.parts])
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
def test_the_plant_calls_when_it_is_dry_and_thanks_for_water(tmp_path: Path) -> None:
    started = Started(tmp_path, "thirsty-plant")
    # Between DRY and WET nothing changes, whichever way it goes.
    moments = [_changes(0.4, U2__moisture=35), _changes(0.8, U2__moisture=10), _changes(1.4, U2__moisture=40),
               _changes(1.9, U2__moisture=80)]  # fmt: skip
    out = started.call("firmware_run", ref="U1", length={"value": 2.4, "unit": S}, moments=moments)
    assert not out["notes"] and not [c for c in out["run"]["checks"] if not c["passed"]]
    lines = out["serial"].split("\r\n")
    assert lines[0].endswith("wet: 50") and lines.count("I'm thirsty!") == lines.count("Thank you!") == 1
    assert int(lines[lines.index("I'm thirsty!") - 1].split()[-1]) == pytest.approx(10, abs=1)
    assert int(lines[lines.index("Thank you!") - 1].split()[-1]) == pytest.approx(80, abs=1)
    signals = started.call("spice_get_results", run_id=out["run"]["id"], channels=["I(D1)", "I(D2)"])
    lit = [
        [t for t, amps in zip(x["axis"], x["values"], strict=True) if amps > 0.005] for x in signals["traces"]
    ]
    assert 0.75 < min(lit[1]) < 1.3 and 1.85 < max(lit[1]) < 2.3
    assert min(lit[0]) < 0.1 and max(lit[0]) > 2.3 and not [t for t in lit[0] if 1.3 < t < 1.85]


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


def _joint(out: dict[str, Any], name: str) -> dict[str, Any]:
    return next(j for j in out["joints"] if j["joint_id"] == name)


def _share_of_strongest(started: Started, out: dict[str, Any], motor: str, most: str = "9.4 kgf*cm") -> float:
    """The highest mean torque over 5 ms, as a share of what the servo can give, by default an MG996R."""
    with np.load(started.workspace.open(started.project["id"]).root / out["run"]["results_ref"]) as file:
        torque = file["values"][list(file["names"]).index(f"tau({motor})")]
    return float(np.abs(torque).max()) / q(most).m_as("N*m")


def _positions(out: dict[str, Any], name: str) -> list[float]:
    return [p["value"] for p in _joint(out, name)["positions"]]


@needs_compiler
def test_the_camera_looks_where_the_stick_points(tmp_path: Path) -> None:
    started = Started(tmp_path, "camera-head")
    assert started.call("assembly_check_interference")["report"]["ok"]
    assert not started.call("machine_get")["problems"]
    moments = [
        _changes(0.2, U2__x=1, U2__y=1),
        _changes(1, U2__pressed=True),
        _changes(1.2, U2__pressed=False),
    ]
    out = started.call("machine_run", length={"value": 2, "unit": S}, moments=moments)
    assert not out["problems"] and out["serial"].split() == ["ready", "centre"]
    pan, tilt = _positions(out, "pan"), _positions(out, "tilt")  # a value every 0.1 s
    # digitalWrite and the clock of the Arduino make each pulse a little longer, by 1 or 2 degrees.
    assert pan[9] == pytest.approx(-55, abs=2.5) and tilt[9] == pytest.approx(40, abs=2.5)
    assert pan[-1] == pytest.approx(0, abs=2) and tilt[-1] == pytest.approx(0, abs=2)
    assert _share_of_strongest(started, out, "pan-motor") < 0.2
    assert _share_of_strongest(started, out, "tilt-motor") < 0.05


@needs_compiler
def test_the_barrier_waits_for_the_car(tmp_path: Path) -> None:
    started = Started(tmp_path, "car-barrier")
    assert started.call("assembly_check_interference")["report"]["ok"]
    machine = started.call("machine_get")
    [car] = [j["by_hand"] for j in machine["joints"] if j["by_hand"]]
    assert not machine["problems"] and "U2.distance" not in [c["id"] for c in machine["controls"]]
    assert [(x["ref"], x["color"]) for x in machine["lights"]] == [("D1", "red"), ("D2", "green")]
    # At 230 mm the car stands below the arm. At 340 mm it is in the garage. Then it drives back out.
    moments = [
        {"at": {"value": t, "unit": S}, "changes": [{"control": car, "value": x}]}
        for t, x in ((0.3, 230), (3, 340), (5, 200))
    ]
    out = started.call("machine_run", length={"value": 6, "unit": S}, moments=moments)
    assert not out["problems"] and all(p["answered"] for p in out["parts"])
    assert out["serial"].splitlines() == ["ready", "a car, open", "the way is free, close", "a car, open"]
    arm, at = _positions(out, "arm"), _positions(out, "car")  # a value every 0.3 s
    assert arm[1] < 4 and at[9] == pytest.approx(230, abs=1)
    assert min(arm[5:10]) > 85  # more than WAIT below the arm, and it stays up
    assert arm[16] < 4 and arm[-1] > 85
    assert max(at) == pytest.approx(340, abs=1) and _joint(out, "car")["end"]["value"] < 201
    # Never does the arm lie where the car is. Its tail and nose are at these places below the arm.
    assert all(a > 30 for a, x in zip(arm, at, strict=True) if 195 < x < 265)
    assert _share_of_strongest(started, out, "arm-motor") < 0.05
    # By itself the sensor measures 50 cm, so there is no car and only the red light is on.
    alone = started.call("firmware_run", ref="U1", length={"value": 0.5, "unit": S})["run"]["id"]
    lights = started.call("spice_get_results", run_id=alone, channels=["I(D1)", "I(D2)"])["traces"]
    lit = {trace["channel"]: max(trace["values"]) for trace in lights}
    assert lit["I(D1)"] > 0.005 and lit["I(D2)"] < 1e-4


def test_the_robot_arm_hits_nothing_where_its_code_lets_it_go(tmp_path: Path) -> None:
    started = Started(tmp_path, "robot-arm")
    machine = started.call("machine_get")
    assert not machine["problems"] and all(m["works"] for m in machine["motors"])
    code = next(b for b in started.call("firmware_get", ref="U1")["boards"] if b["ref"] == "U1")["code"]
    lowest, highest = (
        [float(x) for x in re.search(rf"{name}\[\] *= \{{(.+?)\}}", code)[1].split(",")]  # type: ignore[index]
        for name in ("LOWEST", "HIGHEST")
    )
    fold = float(re.search(r"FOLD = (\d+)", code)[1])  # type: ignore[index]

    def pose(**degrees: float) -> dict[str, Any]:
        return {name: {"value": float(v), "unit": "deg"} for name, v in degrees.items()}

    poses = [
        pose(shoulder=s, elbow=min(e, fold - s), gripper=g)
        for s, e, g in product(*(np.linspace(lowest[j], highest[j], n) for j, n in ((1, 6), (2, 6), (3, 2))))
    ]
    assert started.call("assembly_check_interference", poses=poses)["report"]["ok"]
    # Without FOLD the arm would hit itself. One joint at a time, that isn't found.
    folded = [pose(shoulder=70, elbow=50)]
    assert started.call("assembly_check_interference")["report"]["ok"]
    assert not started.call("assembly_check_interference", poses=folded)["report"]["ok"]


@needs_compiler
def test_the_robot_arm_goes_where_it_was_before(tmp_path: Path) -> None:
    started = Started(tmp_path, "robot-arm")
    moments = [
        _changes(0.3, RV1__position=0.7, RV2__position=0.8),
        _changes(1.8, SW1__active=True),
        _changes(1.9, SW1__active=False),
        _changes(2, RV1__position=0.4, RV2__position=0.4, RV3__position=0.3, RV4__position=0),
        _changes(3.6, SW1__active=True),
        _changes(3.7, SW1__active=False),
        _changes(3.8, SW2__active=True),
        _changes(3.9, SW2__active=False),
    ]
    out = started.call("machine_run", length={"value": 7.5, "unit": S}, moments=moments)
    assert not out["problems"] and all(p["answered"] for p in out["parts"])
    said = ["ready", "position 1 remembered", "position 2 remembered", "playing", "done"]
    assert out["serial"].splitlines() == said
    first = {"turn": 32, "shoulder": 46, "elbow": -17.5, "gripper": 22.5}
    second = {"turn": -16, "shoulder": 8, "elbow": -42.5, "gripper": 0}
    times = [t["value"] for t in out["times"]]
    for joint, there in first.items():
        places = dict(zip(times, _positions(out, joint), strict=True))
        assert min(abs(x - there) for t, x in places.items() if 1.3 < t < 2) < 2
        assert min(abs(x - there) for t, x in places.items() if 4 < t < 6.5) < 4  # by itself
        assert places[times[-1]] == pytest.approx(second[joint], abs=2)
        assert not _joint(out, joint)["end_stops"]
        assert _joint(out, joint)["top_speed"]["value"] < 250  # an SG90 can do 600
        assert _share_of_strongest(started, out, f"{joint}-motor", "1.2 kgf*cm") < 0.6  # the weakest sold


def _carry(tmp_path: Path, seconds: float, closed: int = 4, **changed: Any) -> dict[str, Any]:
    started = Started(tmp_path, "pick-and-place")
    block = started.call("machine_get")["things"][0]
    started.call("machine_things", things=[block | changed])
    board = started.call("firmware_get")["boards"][0]
    code = board["code"].replace("CLOSED = 4;", f"CLOSED = {closed};")
    started.call("firmware_set", ref="U1", code=code, revision=board["revision"])
    press = [_changes(0.3, SW1__active=True), _changes(0.5, SW1__active=False)]
    out = started.call("machine_run", length={"value": seconds, "unit": S}, moments=press)
    return out | out["things"][0]


@needs_compiler
def test_the_arm_carries_a_block_to_the_side(tmp_path: Path) -> None:
    out = _carry(tmp_path, 16.5)
    assert out["serial"].splitlines() == ["ready, press the button", "got it", "put down"]
    x, y, z = out["end"]["value"]
    assert out["start"]["value"] == [85, -4.5, 0]
    assert np.hypot(x, y) == pytest.approx(87, abs=5) and np.degrees(np.arctan2(y, x)) == pytest.approx(
        48, abs=5
    )
    assert out["highest"]["value"] > 35 and abs(z) < 0.5 and not out["lifted"]


@needs_compiler
@pytest.mark.parametrize(
    ("closed", "changed", "holds"),
    [
        (4, {"mass": {"value": 100, "unit": "g"}}, False),
        (4, {"grip": 0.1}, False),
        (14, {}, False),
        (0, {"mass": {"value": 100, "unit": "g"}, "width": {"value": 8, "unit": "mm"},
             "x": {"value": 84, "unit": "mm"}}, True),
    ],
    ids=["heavy", "slippery", "open", "narrow"],
)  # fmt: skip
def test_the_arm_holds_only_what_it_can(
    tmp_path: Path, closed: int, changed: dict[str, Any], holds: bool
) -> None:
    out = _carry(tmp_path, 8.6, closed, **changed)
    assert out["lifted"] is holds and (out["highest"]["value"] > 35) is holds


def test_things_are_kept_and_guarded(tmp_path: Path) -> None:
    started = Started(tmp_path, "pick-and-place")
    machine = started.call("machine_get")
    ball = {"id": "ball1", "shape": "ball", "width": {"value": 10, "unit": "mm"}}
    ball |= {
        "mass": {"value": 5, "unit": "g"},
        "x": {"value": 0, "unit": "mm"},
        "y": {"value": 90, "unit": "mm"},
    }
    both = [*machine["things"], ball]
    after = started.call("machine_things", things=both, revision=machine["things_revision"])
    assert [t["id"] for t in after["things"]] == ["block", "ball1"]
    with pytest.raises(ForgeError, match="have changed"):
        started.call("machine_things", things=[], revision=machine["things_revision"])
    with pytest.raises(ForgeError, match="same id"):
        started.call("machine_things", things=[ball, ball])
    started.call("machine_link", links=[])  # links leave the things alone
    assert len(started.call("machine_get")["things"]) == 2
    assert started.call("machine_things", things=[])["things_revision"] == "none"


@needs_compiler
def test_the_car_finds_its_way(tmp_path: Path) -> None:
    started = Started(tmp_path, "robot-car")
    assert started.call("assembly_check_interference")["report"]["ok"]
    machine = started.call("machine_get")
    assert not machine["problems"] and machine["floor"]["works"]
    press = [_changes(0.1, SW1__active=True), _changes(0.3, SW1__active=False)]
    out = started.call("machine_run", length={"value": 5, "unit": S}, moments=press)
    drive = out["drive"]
    assert not drive["bumps"] and drive["tips_at"] is None
    assert drive["distance"]["value"] > 500 and drive["turned"]["value"] > 60
    ready, go, first, *_ = out["serial"].splitlines()
    assert (ready, go) == ("ready, press the button", "go") and re.fullmatch(r"2\d cm, turn away", first)
    # It stops before the first box, whose near side is at about 85 mm, and drives back.
    way = [p["x"]["value"] for p in drive["path"]]
    assert -290 < max(way[:8]) < -150 and all(j["top_speed"]["value"] > 0 for j in out["joints"])
    # The sensor measures no less than 2 cm. With a smaller TOO_NEAR it bumps, as the tips say.
    code = started.call("firmware_get")["boards"][0]
    late = code["code"].replace("TOO_NEAR = 25", "TOO_NEAR = 1")
    started.call("firmware_set", ref="U1", code=late, revision=code["revision"])
    out = started.call("machine_run", length={"value": 3, "unit": S}, moments=press)
    assert out["drive"]["bumps"][0]["thing"] == "box1"


def _off_the_line(x: float, y: float, line: list[list[float]]) -> float:
    ends = [np.array(p, dtype=float) for p in line]
    at, best = np.array([x, y]), float("inf")
    for a, b in pairwise(ends):
        share = min(max(float((at - a) @ (b - a) / ((b - a) @ (b - a))), 0.0), 1.0)
        best = min(best, float(np.linalg.norm(at - a - share * (b - a))))
    return best


@needs_compiler
def test_the_car_follows_the_line_all_the_way_round(tmp_path: Path) -> None:
    started = Started(tmp_path, "line-follower")
    assert started.call("assembly_check_interference")["report"]["ok"]
    machine = started.call("machine_get")
    assert not machine["problems"] and [x["kind"] for x in machine["links"]] == ["line", "line"]
    out = started.call("machine_run", length={"value": 10, "unit": S})
    drive = out["drive"]
    assert not drive["bumps"] and drive["tips_at"] is None
    assert drive["turned"]["value"] == pytest.approx(360, abs=30)  # once round
    drawn = FloorLine.model_validate(machine["floor"]["floor"]["lines"][0])
    line = [[x * 1000, y * 1000] for x, y in drawn.course()]
    assert max(_off_the_line(p["x"]["value"], p["y"]["value"], line) for p in drive["path"]) < 20
    says = out["serial"].splitlines()
    assert says[0] == "ready, following the line" and {"left", "right", "middle"} <= set(says)
    assert all(0.1 < m["mean_current"]["value"] < 0.8 and not m["stalls"] for m in out["motors"])


def test_the_car_goes_where_the_stick_points(tmp_path: Path) -> None:
    started = Started(tmp_path, "joystick-car")
    assert started.call("assembly_check_interference")["report"]["ok"]
    assert not started.call("machine_get")["problems"]
    moments = [
        _changes(0.1, U3__y=1.0),
        _changes(1.1, U3__y=0.5),
        _changes(1.6, U3__x=0.0),  # to the left, on the spot
        _changes(2.0, U3__x=0.5),
        _changes(2.4, U3__y=0.0),  # backwards
        _changes(2.9, U3__pressed=True),
    ]
    out = started.call("machine_run", length={"value": 3.4, "unit": S}, moments=moments)
    assert out["serial"].splitlines() == [
        *("ready, move the stick", "forwards", "stand still", "turn left", "stand still"),
        *("backwards", "stop", "stand still"),
    ]
    drive = out["drive"]
    assert not drive["bumps"] and drive["turned"]["value"] > 30 and drive["distance"]["value"] > 0


def test_an_example_that_fails_leaves_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    workspace = Workspace(tmp_path / "projects")

    def broken(*_: Any) -> None:
        raise SandboxViolation("bwrap (bubblewrap) isn't installed")

    monkeypatch.setattr("forge_tools.examples.build_machine", broken)
    with pytest.raises(SandboxViolation):
        call_tool("project_start_example", {"example_id": "sliding-gate"}, ToolContext(workspace))
    assert workspace.list() == []


@pytest.mark.parametrize("example", [e.id for e in _examples().values() if not e.parts])
def test_what_is_only_to_print(tmp_path: Path, example: str) -> None:
    started = Started(tmp_path, example)
    assert started.project["kind"] == "mechanical" and not started.project["approved_gates"]
    poses = [{"turn": {"value": v, "unit": "deg"}} for v in (4, 31, 77)] if example == "gear-toy" else []
    steps = 1 if poses else 9
    report = started.call("assembly_check_interference", sweep_steps=steps, poses=poses)["report"]
    assert not report["interferences"]
    for part in started.call("assembly_get")["parts"]:
        box = part["bounding_box"]
        assert all(b - a < 200 for a, b in zip(box["min"]["value"], box["max"]["value"], strict=True))
    # The user can go on without an agent and without any more questions, and then change it.
    store = started.workspace.open(started.project["id"])
    part = store.list_parts()[0].id
    with pytest.raises(ForgeError):
        started.call("cad_work_edges", part_id=part, edges=[])
    start_by_hand(store, "mechanical")
    assert store.load_project().kind == "mechanical"
    started.call("assembly_repeat_part", instance_id=store.load_assembly().instances[0].id,
                 row={"count": 2, "step": {"value": [300, 0, 0], "unit": "mm"}})  # fmt: skip


def test_the_phone_stand_follows_its_sizes(tmp_path: Path) -> None:
    started = Started(tmp_path, "phone-stand")
    start_by_hand(started.workspace.open(started.project["id"]), "mechanical")
    for angle, thick, cable in ((45, 12, 14), (80, 8, 0), (65, 20, 30)):
        sizes = {
            "phone_thickness": {"value": thick, "unit": "mm"},
            "cable_width": {"value": cable, "unit": "mm"},
        }
        sizes["angle"] = {"value": angle, "unit": "deg"}
        out = started.call("cad_update_part", part_id="stand", parameters=sizes)
        assert out["report"]["solid_count"] == 1 and out["report"]["is_valid"]
        low, high = (out["part"]["bounding_box"][end]["value"] for end in ("min", "max"))
        weight = out["part"]["center_of_mass"]["value"][1]
        assert low[1] + 10 < weight < high[1] - 10  # it stands, also when it is empty
    with pytest.raises(ForgeError, match="40 to 80"):
        started.call("cad_update_part", part_id="stand", parameters={"angle": {"value": 20, "unit": "deg"}})


def test_a_screwdriver_reaches_the_holes_of_the_wall_hook(tmp_path: Path) -> None:
    from build123d import Axis, Vector
    from forge_tools.mechanical import part_shape

    started = Started(tmp_path, "wall-hook")
    store = started.workspace.open(started.project["id"])
    start_by_hand(store, "mechanical")
    for reach, tip, screw in ((35, 20, 4), (80, 60, 5)):
        sizes = {"reach": reach, "tip_height": tip, "screw_diameter": screw}
        change = {k: {"value": v, "unit": "mm"} for k, v in sizes.items()}
        out = started.call("cad_update_part", part_id="hook", parameters=change)
        assert out["report"]["solid_count"] == 1 and out["report"]["is_valid"]
        low = tip + screw + 3
        for height in (low, low + 4 * screw + 4):
            for up in (
                -0.9 * screw / 2,
                0,
                0.9 * screw / 2,
            ):  # nothing in the way, from the wall to the front
                assert not part_shape(store, "hook").intersect(
                    Axis(Vector(0, 0, height + up), Vector(0, 1, 0))
                )
