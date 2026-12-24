import shutil
from pathlib import Path
from typing import Any

import pytest
from forge_core.errors import NotFound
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
