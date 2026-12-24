"""The whole machine: Arduino code, driver, gearmotor, rack, gate and end switches, all through tools."""

import shutil
import sys
from pathlib import Path
from typing import Any

import pytest
from forge_core.store import Workspace
from forge_tools.coderuns import RUNNER

sys.path.insert(0, str(Path(__file__).parent))
import gate  # noqa: E402

needs_compiler = pytest.mark.skipif(
    not shutil.which("arduino-cli")
    or not (Path.home() / ".arduino15/packages/arduino/hardware/avr").is_dir()
    or not (RUNNER.parents[1] / "node_modules/avr8js").exists(),
    reason="arduino-cli with arduino:avr, or avr8js, isn't installed",
)


@pytest.fixture(scope="module")
def call(tmp_path_factory: pytest.TempPathFactory) -> Any:
    folder = tmp_path_factory.mktemp("gate")
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("FORGE_CONFIG_DIR", str(folder / "config"))
        yield gate.for_tests(Workspace(folder / "projects"))[1]


def slide(out: dict[str, Any]) -> dict[str, Any]:
    return next(j for j in out["joints"] if j["joint_id"] == "slide")


def test_the_parts_fit(call: Any) -> None:
    assert call("assembly_check_interference")["report"]["ok"]
    machine = call("machine_get")
    assert machine["code"] == "U1" and machine["problems"] == []
    assert machine["motors"][0]["works"] and [c["id"] for c in machine["controls"]] == [
        "PS1.output_voltage",
        "SW1.active",
    ]


@needs_compiler
def test_the_button_opens_and_closes_the_gate(call: Any) -> None:
    moments = gate.press(0.3) + gate.press(2.2)
    out = call("machine_run", length=gate.qty(4, "s"), moments=moments)
    assert out["serial"].split("\r\n")[:-1] == ["ready", "opening", "open", "closing", "closed"]
    assert [(e["ref"], e["what"]) for e in out["events"]] == [
        ("SW3", "let go"), ("SW2", "pressed"), ("SW2", "let go"), ("SW3", "pressed"),
    ]  # fmt: skip
    told = slide(out)
    assert 115 < told["highest"]["value"] < 117 and 3 < told["end"]["value"] < 5
    assert not told["end_stops"] and not told["moving_at_end"] and out["problems"] == []
    # The driver gives the motor 200/255 of 6 V. Without current it would coast, but the pulses are fast.
    assert 70 < told["top_speed"]["value"] < 84


@needs_compiler
def test_without_its_end_switch_the_gate_runs_into_the_stop(call: Any) -> None:
    call("machine_link", remove=["SW2"])
    old = call("firmware_get", ref="U1")["boards"][0]
    # At full speed there are no pulses to calculate, so this is much faster too.
    full = gate.SKETCH.replace("SPEED = 200", "SPEED = 255")
    new = call("firmware_set", ref="U1", code=full, revision=old["revision"])["revision"]
    try:
        out = call("machine_run", length=gate.qty(2.5, "s"), moments=gate.press(0.2))
    finally:
        call("firmware_set", ref="U1", code=gate.SKETCH, revision=new)
        call("machine_link", links=gate.LINKS)
    told = slide(out)
    assert told["end"]["value"] == 120 and told["end_stops"][0]["end"] == "upper"
    # The stop takes the speed away over two time steps, and the first touch is what counts.
    assert told["end_stops"][0]["speed"]["value"] == pytest.approx(told["top_speed"]["value"], rel=0.02)
    assert out["motors"][0]["stalls"] and "M1 stalls" in " ".join(out["problems"])


def test_without_code_the_pins_are_set_by_hand(call: Any) -> None:
    high = {"control": "U1.D9", "value": {"level": "high"}}
    low = {"control": "U1.D10", "value": {"level": "low"}}
    out = call("machine_run", use_code=False, length=gate.qty(1, "s"), before=[high, low])
    # 6 V, less what driver and winding take: the 100 rpm of the datasheet, slowed by rack and guides.
    assert 78 < slide(out)["top_speed"]["value"] < 83.8 and out["serial"] == ""
