import json
import zipfile
from pathlib import Path
from typing import Any

import pytest
from forge_core.errors import NotFound, ValidationFailed
from forge_core.schemas import Actor, Circuit
from forge_core.store import ProjectStore, Workspace
from forge_core.units import q
from forge_electronics.breadboard import BreadboardPlan
from forge_electronics.breadboard_check import compare
from forge_electronics.circuit import add_component
from forge_electronics.reference import rail, wire
from forge_tools.examples import _examples, build
from forge_tools.registry import ToolContext, call_tool


@pytest.fixture
def store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> ProjectStore:
    monkeypatch.setenv("FORGE_CONFIG_DIR", str(tmp_path / "config"))
    return Workspace(tmp_path / "projects").create("Lamp <1>")


def call(store: ProjectStore, name: str, actor: Actor = "agent", **args: Any) -> dict[str, Any]:
    return call_tool(name, args, ToolContext(Workspace(store.root.parent), store.id, actor=actor))


def lamp(circuit: Circuit) -> None:
    add_component(circuit, "usb-c-5v-supply", "PS1")
    add_component(circuit, "pushbutton-generic", "SW1")
    add_component(circuit, "resistor-generic", "R1", q("220 ohm"))
    add_component(circuit, "kingbright-wp7113id", "D1")
    wire(circuit, {"5V": "PS1.V+ SW1.1", "SW": "SW1.2 R1.1", "LED": "R1.2 D1.A", "GND": "D1.K PS1.V-"})
    rail(circuit, "5V", "5 V")


@pytest.fixture
def made(store: ProjectStore) -> ProjectStore:
    with store.edit_circuit() as circuit:
        lamp(circuit)
    call(store, "breadboard_make")
    return store


@pytest.mark.parametrize("board", ["arduino-uno-r3", "arduino-nano"])
@pytest.mark.parametrize("example", [e.id for e in _examples().values() if e.parts])
def test_every_example_can_be_built(store: ProjectStore, example: str, board: str) -> None:
    source = _examples()[example].model_copy(deep=True)
    mcu = [p for p in source.parts.values() if p.part == "arduino-uno-r3"]
    if not mcu and board == "arduino-nano":
        pytest.skip("this example has no Arduino")
    for p in mcu:
        p.part = board
    circuit = build(source.parts, source.nets)
    with store.edit_circuit() as c:
        c.components, c.nets = circuit.components, circuit.nets
    out = call(store, "breadboard_make")
    plan = out["plan"]
    large = example == "running-light" or (example, board) == ("drone", "arduino-nano")  # many legs and wires
    assert out["check"]["ok"] and (plan["size"], plan["boards"]) == ("full" if large else "half", 1)
    assert compare(BreadboardPlan.model_validate(plan), circuit).ok
    assert {p["ref"] for p in plan["parts"]} | {b["ref"] for b in plan["beside"]} == set(source.parts)
    assert ("U1" in {p["ref"] for p in plan["parts"]}) == (bool(mcu) and board == "arduino-nano")
    assert len(plan["steps"]) == len(plan["parts"]) + len(plan["wires"])
    if example == "drone":  # its four speed controllers may take 20 A each
        assert any(
            "80 A" in w and "BATTERY12V" in w and "around the breadboard" in w for w in plan["warnings"]
        )
    assert len(plan["wires"]) <= {
        "running-light": 28,
        "robot-arm": 33,
        "pick-and-place": 24,
        "robot-car": 21,
        "line-follower": 22,
        "joystick-car": 20,
        "drone": 43,
    }.get(example, 15)


def test_the_plan_as_facts(made: ProjectStore) -> None:
    stage, before = made.load_project().stage, made.load_circuit()
    out = call(made, "breadboard_get")
    assert out["exists"] and not out["stale"] and not out["from_draft"] and out["drawing"] is None
    assert out["board"] == "a breadboard with 400 holes"
    texts = [t for s in out["plan"]["steps"] for t in s["text"]]
    assert any("Its rings are red, red, brown, gold." in t for t in texts)
    led = next(p for p in out["plan"]["parts"] if p["ref"] == "D1")
    names = {leg["pin"]: leg["hole"]["name"] for leg in led["legs"]}
    assert any(names["A"] in t and names["K"] in t for t in texts)
    assert made.load_project().stage == stage and made.load_circuit() == before and not made.list_runs()
    assert call(made, "breadboard_get", drawing=True)["drawing"].startswith("<svg")
    events = [e for e in made.events.read() if e.type == "breadboard.changed"]
    assert len(events) == 1


def test_it_goes_stale_with_the_circuit_that_the_user_sees(made: ProjectStore) -> None:
    call(made, "bench_open")
    call(
        made, "bench_edit", "user", operations=[{"op": "add", "part_id": "resistor-generic", "x": 1, "y": 9}]
    )
    out = call(made, "breadboard_get")
    assert out["stale"] and out["from_draft"] and "Added R2" in out["changes"][0]
    with pytest.raises(ValidationFailed, match="changed"):
        call(made, "breadboard_print")
    # The guide shows the user's draft too, and the old plan would be wrong for it.
    guide = call(made, "outputs_build_guide")["guide"]
    assert guide["breadboard"] is None and guide["wires"]
    # The download holds the design, which the plan still belongs to.
    assert inside_zip(made) == ({"build-guide.html", "breadboard.html"}, True)
    new = call(made, "breadboard_make")
    assert not new["stale"] and "R2" in {p["ref"] for p in new["plan"]["parts"]}
    assert call(made, "outputs_build_guide")["guide"]["breadboard"]
    assert inside_zip(made) == ({"build-guide.html"}, False)


def inside_zip(store: ProjectStore) -> tuple[set[str], bool]:
    out = call(store, "outputs_export", contents=["guide"])
    with zipfile.ZipFile(store.root / out["path"]) as z:
        names = {n.split("/")[-1] for n in z.namelist() if n.endswith(".html")}
        page = next(z.read(n).decode() for n in z.namelist() if n.endswith("build-guide.html"))
    assert "R2" not in page  # which is only in the draft
    assert ("breadboard.html" in names) != any("breadboard" in n for n in out["notes"])
    return names, "Build the circuit on a breadboard" in page


def test_the_page_the_guide_and_the_zip(made: ProjectStore) -> None:
    page = (made.root / call(made, "breadboard_print")["path"]).read_text()
    assert "<svg" in page and "Lamp &lt;1&gt;" in page and "<script" not in page and "<1>" not in page
    guide = call(made, "outputs_build_guide")["guide"]
    assert len(guide["breadboard"]["steps"]) == 7 and guide["wires"]
    assert {"Breadboard with 400 holes", "Jumper wires"} <= {n["name"] for n in guide["buy"]}
    text = (made.root / guide["file"]).read_text()
    assert "Build the circuit on a breadboard" in text and "All connections as a list" in text
    out = call(made, "outputs_export", contents=["guide"])
    with zipfile.ZipFile(made.root / out["path"]) as archive:
        assert {"build-guide.html", "breadboard.html"} <= set(archive.namelist())
        assert b"<svg" in archive.read("breadboard.html")


def test_refusals(store: ProjectStore) -> None:
    assert call(store, "breadboard_get")["exists"] is False
    with pytest.raises(NotFound):
        call(store, "breadboard_print")
    with pytest.raises(ValidationFailed, match="no circuit"):
        call(store, "breadboard_make")
    with store.edit_circuit() as c:
        add_component(c, "generic-dc-source", "PS1", params={"output_voltage": q("90 V")})
        add_component(c, "pololu-1101", "M1")
        wire(c, {"V": "PS1.V+ M1.M1", "GND": "PS1.V- M1.M2"})
    with pytest.raises(ValidationFailed, match="mains or more than 60 V"):
        call(store, "breadboard_make")
    with store.edit_circuit() as c:
        c.components[0].params = {"output_voltage": q("6 V")}
    with pytest.raises(ValidationFailed, match="no part of this circuit goes on a breadboard"):
        call(store, "breadboard_make")
    assert call(store, "breadboard_get")["exists"] is False


def test_a_plan_that_was_changed_on_disk_is_not_shown_as_right(made: ProjectStore) -> None:
    path = made.artifact_path("electronics", "breadboard.json")
    data = json.loads(path.read_text())
    data["plan"]["wires"].pop()
    path.write_text(json.dumps(data))
    out = call(made, "breadboard_get")
    assert not out["check"]["ok"] and out["check"]["missing"]
    assert call(made, "outputs_build_guide")["guide"]["breadboard"] is None
    with pytest.raises(ValidationFailed):
        call(made, "breadboard_print")
    path.write_text("{")
    with pytest.raises(ValidationFailed, match="damaged"):
        call(made, "breadboard_get")
    assert call(made, "breadboard_make")["check"]["ok"]
