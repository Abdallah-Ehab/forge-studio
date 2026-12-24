"""Every step of every lesson: the answer is right, and what was there before it isn't."""

import shutil
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from forge_core.store import ProjectStore, Workspace
from forge_tools import ToolContext, call_tool
from forge_tools.bench import replace_draft
from forge_tools.coderuns import RUNNER
from forge_tools.examples import build
from forge_tools.lessons import _flashes, _Lesson, _State, lessons

EVERY = [x for x in lessons().values() if not x.in_3d]
CAN_RUN = (
    shutil.which("arduino-cli") is not None
    and (Path.home() / ".arduino15/packages/arduino/hardware/avr").is_dir()
    and (RUNNER.parents[1] / "node_modules/avr8js").exists()
)


def ctx(store: ProjectStore) -> ToolContext:
    return ToolContext(Workspace(store.root.parent), store.id, actor="user")


def call(store: ProjectStore, tool: str, **args: Any) -> dict[str, Any]:
    return call_tool(tool, args, ctx(store))


def start(tmp_path: Path, lesson_id: str) -> ProjectStore:
    workspace = Workspace(tmp_path / "projects")
    made = call_tool("lesson_start", {"lesson_id": lesson_id}, ToolContext(workspace, None, actor="user"))
    return workspace.open(made["project"]["id"])


def put(store: ProjectStore, state: _State) -> None:
    replace_draft(ctx(store), build(state.parts, state.nets))
    if state.code is not None:
        now = call(store, "firmware_get")["boards"][0]["revision"]
        call(store, "firmware_set", ref="U1", code=state.code, revision=now)


@pytest.mark.parametrize("lesson", EVERY, ids=lambda x: x.id)
def test_the_answers_are_right_and_needed(tmp_path: Path, lesson: _Lesson) -> None:
    if any(s.check.code for s in lesson.steps) and not CAN_RUN:
        pytest.skip("arduino-cli with arduino:avr, or avr8js, isn't installed")
    store = start(tmp_path, lesson.id)
    out = call(store, "lesson_check")
    assert out["done"] == 0
    for n, step in enumerate(lesson.steps):
        out = call(store, "lesson_check", check=True)
        assert out["done"] == n and out["missing"], f"step {n + 1} is done before anybody did it"
        put(store, step.show)
        out = call(store, "lesson_check", check=True)
        assert out["done"] == n + 1, out["missing"]
    assert out["learned"] == lesson.learned
    order = list(lessons())
    after = order[order.index(lesson.id) + 1]
    assert (out["next"] or {}).get("id") == after


def test_another_right_circuit_counts_too(tmp_path: Path) -> None:
    store = start(tmp_path, "first-led")
    put(store, _State.model_validate({
        "parts": {"BT1": {"part": "battery-9v-block", "at": [0, 0]}, "R7": {"part": "resistor-generic",
                  "value": "560 ohm", "at": [9, 0]}, "D4": {"part": "kingbright-wp7113gd", "at": [20, 0]}},
        "nets": {"A": "BT1.V+ D4.A", "B": "D4.K R7.1", "GND": "R7.2 BT1.V-"},
    }))  # fmt: skip
    assert [call(store, "lesson_check", check=True)["done"] for _ in range(3)] == [1, 2, 3]


def test_what_is_missing_is_told_with_numbers(tmp_path: Path) -> None:
    store = start(tmp_path, "first-led")
    assert "no supply" in call(store, "lesson_check", check=True)["missing"]
    first = lessons()["first-led"]
    put(store, first.steps[1].show)
    call(store, "lesson_check", check=True)
    call(store, "lesson_check", check=True)
    assert "D1 has 3" in call(store, "lesson_check", check=True)["missing"]  # (5 V - 2 V) / 1 kohm
    alone = first.steps[1].show.model_copy(update={"nets": {"5V": "PS1.V+ D1.A", "GND": "PS1.V- D1.K"}})
    put(store, alone)
    assert "would break" in call(store, "lesson_check", check=True)["missing"]


def test_the_answer_can_be_undone_and_never_replaces_the_program(tmp_path: Path) -> None:
    store = start(tmp_path, "blink")
    before = call(store, "bench_open")["circuit"]
    assert call(store, "lesson_show")["code"] is None
    call(store, "lesson_check", check=True)
    code = call(store, "firmware_get")["boards"][0]["code"]
    assert "HIGH" in call(store, "lesson_show")["code"]
    assert call(store, "firmware_get")["boards"][0]["code"] == code
    call(store, "bench_edit", operations=[{"op": "undo"}])
    assert call(store, "bench_open")["circuit"]["nets"] == before["nets"]


def test_other_projects_have_no_lesson(tmp_path: Path) -> None:
    store = Workspace(tmp_path / "projects").create("Mine")
    assert call(store, "lesson_check", check=True)["lesson"] is None


def step_one(lesson: str, **nets: str) -> _State:
    return lessons()[lesson].steps[0].show.model_copy(update={"nets": nets})


@pytest.mark.parametrize(
    ("lesson", "nets", "right"),
    [
        ("blink", {"A": "U1.5V R1.1", "B": "R1.2 D1.A", "GND": "U1.GND D1.K"}, False),
        ("blink", {"A": "U1.D8 R1.1", "B": "R1.2 D1.A", "GND": "U1.GND D1.K"}, False),
        ("blink", {"A": "U1.D9 D1.A", "B": "D1.K R1.1", "GND": "U1.GND R1.2"}, True),
        ("ask-button", {"A": "U1.D2 SW1.1", "GND": "U1.GND D1.K"}, False),
        ("ask-button", {"A": "U1.D2 SW1.1", "B": "U1.5V SW1.2", "GND": "U1.GND D1.K"}, False),
        ("ask-button", {"A": "U1.D2 SW1.2", "GND": "U1.GND D1.K SW1.1"}, True),
        ("transistor", {"5V": "PS1.V+ R1.1", "A": "R1.2 D1.A", "B": "D1.K Q1.B", "GND": "PS1.V-"}, False),
        ("transistor", {"5V": "PS1.V+ R1.1", "A": "R1.2 D1.A Q1.C", "GND": "PS1.V- Q1.E"}, False),
        ("melody", {"A": "R1.2 BZ1.+", "GND": "U1.GND"}, False),
        ("melody", {"A": "U1.D8 BZ1.-", "B": "BZ1.+ R1.1", "GND": "U1.GND R1.2"}, True),
    ],
)
def test_the_wiring_must_be_right_before_the_program(
    tmp_path: Path, lesson: str, nets: dict[str, str], right: bool
) -> None:
    store = start(tmp_path, lesson)
    put(store, step_one(lesson, **nets))
    out = call(store, "lesson_check", check=True)
    assert (out["done"] == 1) is right and bool(out["missing"]) is not right


def test_a_flash_that_nobody_can_see_does_not_count() -> None:
    def seen(*parts: tuple[float, float]) -> int:
        """Each part is a time in s and a current in mA."""
        at, axis, values = 0.0, [], []
        for long, amps in parts:
            axis += [at, at + long - 1e-7]
            values += [amps / 1000] * 2
            at += long
        return _flashes(np.array(axis), np.array(values))

    assert seen(*[(0.5, 10), (0.5, 0)] * 5) == 5
    assert seen(*[(0.5, 10), (4e-6, 0)] * 5) == 1  # without the second delay
    assert seen(*[(4e-6, 10), (0.5, 0)] * 5) == 0  # without the first one
    assert seen((0.5, 0), (0.5, 10), (1e-5, 0), (1e-5, 10), (0.5, 0), (0.5, 10)) == 2
    pulses = [(1e-3, 10), (1e-3, 0)] * 250
    assert seen(*([*pulses, (0.5, 0)] * 5)) == 5  # half as bright, with analogWrite
    assert seen(*pulses) == 1  # far too fast to see
