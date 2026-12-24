import shutil
import zipfile
from pathlib import Path
from typing import Any

import pytest
from forge_core.errors import Conflict, NotFound, ValidationFailed
from forge_core.schemas import Actor, Circuit, ComponentCategory, PinRef
from forge_core.store import ProjectStore, Workspace
from forge_core.units import q
from forge_electronics.circuit import add_component, connect
from forge_parts import all_parts
from forge_tools.arduino import compile_sketch, program_of
from forge_tools.arduino_libraries import missing_libraries
from forge_tools.firmware import BOARDS
from forge_tools.registry import ToolContext, call_tool

CODE = "void setup() {}\nvoid loop() {}  // größer\n"


@pytest.fixture
def store(tmp_path: Path) -> ProjectStore:
    return Workspace(tmp_path / "projects").create("Code")


def call(store: ProjectStore, name: str, actor: Actor = "user", **args: Any) -> dict[str, Any]:
    return call_tool(name, args, ToolContext(Workspace(store.root.parent), store.id, actor=actor))


def fill(circuit: Circuit) -> None:
    """An Uno with an LED on D9, a button on D2 and a loose end on D5."""
    add_component(circuit, "arduino-uno-r3", "U1")
    add_component(circuit, "resistor-generic", "R1", q("220 ohm"))
    add_component(circuit, "kingbright-wp7113id", "D1")
    add_component(circuit, "pushbutton-generic", "SW1")
    add_component(circuit, "resistor-generic", "R2", q("10 kohm"))
    nets = {
        "LED": "U1.D9 R1.1", "A": "R1.2 D1.A", "BTN": "U1.D2 SW1.1 R2.1", "5V": "U1.5V SW1.2",
        "LOOSE": "U1.D5", "GND": "U1.GND D1.K R2.2",
    }  # fmt: skip
    for name, pins in nets.items():
        connect(circuit, name, [PinRef(ref=r, pin=p) for r, p in (x.split(".") for x in pins.split())])


def changes(store: ProjectStore) -> list[dict[str, Any]]:
    return [e.data for e in store.events.read() if e.type == "firmware.changed"]


def test_every_board_has_pins_in_code() -> None:
    boards = [p for p in all_parts() if p.category is ComponentCategory.MCU]
    assert {p.id for p in boards} == set(BOARDS)
    for part in boards:
        usable = {p.id for p in part.pins if BOARDS[part.id].in_code(p.id)}
        assert len(usable) >= 20
        assert all(p.kind in ("bidirectional", "input") for p in part.pins if p.id in usable)
    esp = BOARDS["esp32-devkitc-32e"]
    assert [esp.in_code(p) for p in ("IO25", "VP", "D2", "3V3", "GND")] == ["25", "36", None, None, None]


def test_parts_on_a_bus_are_told_with_their_mistakes(store: ProjectStore) -> None:
    call(store, "bench_open")
    parts = {"arduino-uno-r3": 0, "oled-ssd1306-128x64-generic": 20, "adafruit-3013": 40}
    call(
        store,
        "bench_edit",
        operations=[{"op": "add", "part_id": p, "x": x, "y": 0} for p, x in parts.items()],
    )
    wires = "U1.5V DS1.VCC U1.A4 DS1.SDA U1.A5 DS1.SCL U1.5V U2.VIN".split()
    joined = [{"op": "connect", "a": a, "b": b} for a, b in zip(wires[::2], wires[1::2], strict=True)]
    grounds = [{"op": "ground", "pin": f"{ref}.GND"} for ref in ("U1", "DS1", "U2")]
    call(store, "bench_edit", operations=[*joined[:3], *grounds, joined[3]])
    (board,) = call(store, "firmware_get")["boards"]
    display, clock = board["bus_parts"]
    assert (display["address"], display["problem"], clock["clock"]) == ("0x3C", None, True)
    assert "SDA is not connected to U1" in clock["problem"]
    assert "const byte DS1_ADDRESS = 0x3C;" in board["starter"] and "Wire.begin();" in board["starter"]
    assert "U2_ADDRESS" not in board["starter"] and "A4;" not in board["starter"]


def test_pins_and_starter_come_from_the_circuit(store: ProjectStore) -> None:
    assert call(store, "firmware_get") == {"boards": []}
    with store.edit_circuit() as circuit:
        fill(circuit)
    (board,) = call(store, "firmware_get")["boards"]
    assert board["ide_name"] == "Arduino Uno" and board["code"] is None and board["in_circuit"]
    assert [(p["pin"], p["in_code"], p["connected_to"]) for p in board["pins"]] == [
        ("D2", "2", ["SW1", "R2 (10 kohm)"]),
        ("D9", "9", ["R1 (220 ohm), then D1"]),
    ]
    assert "const int SW1_PIN = 2;" in board["starter"] and "pinMode(SW1_PIN, INPUT);" in board["starter"]
    assert "const int D1_PIN = 9;" in board["starter"] and "pinMode(D1_PIN, OUTPUT);" in board["starter"]


def test_a_board_in_the_draft_counts(store: ProjectStore) -> None:
    call(store, "bench_open")
    add = {"op": "add", "part_id": "esp32-devkitc-32e", "x": 0, "y": 0}
    call(store, "bench_edit", operations=[add])
    assert [b["ref"] for b in call(store, "firmware_get")["boards"]] == ["U1"]
    assert call(store, "firmware_set", ref="U1", code=CODE)["path"] == "firmware/U1/U1.ino"
    (store.root / "electronics" / "bench.json").write_text("{")
    (left,) = call(store, "firmware_get")["boards"]  # the board is gone, but the code is not
    assert left["code"] == CODE and not left["in_circuit"]


def test_nobody_overwrites_what_they_have_not_read(store: ProjectStore) -> None:
    with store.edit_circuit() as circuit:
        fill(circuit)
    first = call(store, "firmware_set", ref="U1", code=CODE)
    assert (store.root / "firmware/U1/U1.ino").read_text(encoding="utf-8") == CODE
    with pytest.raises(Conflict):
        call(store, "firmware_set", "agent", ref="U1", code="// mine")
    second = call(store, "firmware_set", "agent", ref="U1", code="// mine", revision=first["revision"])
    with pytest.raises(Conflict):
        call(store, "firmware_set", ref="U1", code="// late", revision=first["revision"])
    call(store, "firmware_set", ref="U1", code="// more", revision=second["revision"])
    assert changes(store) == [{"ref": "U1", "exists": True}] * 2  # not every save of the user
    last = call(store, "firmware_get", ref="U1")["boards"][0]["revision"]
    assert call(store, "firmware_set", ref="U1", code=" \n", revision=last)["revision"] is None
    assert not (store.root / "firmware/U1/U1.ino").exists() and changes(store)[-1]["exists"] is False


def test_only_boards_get_code(store: ProjectStore) -> None:
    with store.edit_circuit() as circuit:
        fill(circuit)
    for ref in ("R1", "U2"):
        with pytest.raises(NotFound):
            call(store, "firmware_set", ref=ref, code=CODE)
        with pytest.raises(NotFound):
            call(store, "firmware_get", ref=ref)
    with pytest.raises(ValidationFailed):
        call(store, "firmware_set", ref="a/b", code=CODE)


def test_the_download_holds_the_code(store: ProjectStore) -> None:
    with store.edit_circuit() as circuit:
        fill(circuit)
    call(store, "firmware_set", ref="U1", code=CODE)
    out = call(store, "outputs_export", contents=["code"])
    with zipfile.ZipFile(store.root / out["path"]) as archive:
        assert archive.read("code/U1/U1.ino").decode() == CODE


def board_with(store: ProjectStore, code: str, board: str = "arduino-uno-r3") -> None:
    with store.edit_circuit() as circuit:
        add_component(circuit, board, "U1")
    call(store, "firmware_set", ref="U1", code=code)


GOOD = "int x;\nvoid setup() { pinMode(9, OUTPUT); blink(); }\nvoid loop() {}\nvoid blink() { x = 1; }\n"
needs_compiler = pytest.mark.skipif(
    not (Path.home() / ".arduino15/packages/arduino/hardware/avr").is_dir()
    or not shutil.which("arduino-cli"),
    reason="arduino-cli with arduino:avr isn't installed",
)


@needs_compiler
def test_checking_code(store: ProjectStore) -> None:
    board_with(store, GOOD)
    out = call(store, "firmware_check", ref="U1")
    assert out["check"]["ok"] and out["check"]["problems"] == []
    assert 400 < out["check"]["program_used"] < out["check"]["program_max"] == 32256
    assert out["check"]["memory_max"] == 2048
    bad = "void setup() {\n  nothing();\n}\nvoid loop() {}\n"
    call(store, "firmware_set", ref="U1", code=bad, revision=out["revision"])
    check = call(store, "firmware_check", ref="U1")["check"]
    assert not check["ok"]
    assert (check["problems"][0]["line"], check["problems"][0]["severity"]) == (2, "error")
    assert "nothing" in check["problems"][0]["message"]


@needs_compiler
@pytest.mark.parametrize("where", ["secret.h", "/etc/passwd", "/job/data/arduino-cli.yaml"])
def test_code_cant_read_other_files(store: ProjectStore, tmp_path: Path, where: str) -> None:
    (tmp_path / "secret.h").write_text("MY SECRET")
    path = where if where.startswith("/") else str(tmp_path / where)
    board_with(store, f'#include "{path}"\nvoid setup() {{}}\nvoid loop() {{}}\n')
    check = call(store, "firmware_check", ref="U1")["check"]
    assert "No such file" in check["problems"][0]["message"] and "SECRET" not in str(check)


def test_the_command_for_a_missing_library(tmp_path: Path) -> None:
    code = "#include <Wire.h>\n#include <Servo.h>\n #include <LiquidCrystal_I2C.h>\n#include <DHT.h>\n"
    (tmp_path / "DHT" / "src").mkdir(parents=True)
    (tmp_path / "DHT" / "src" / "DHT.h").touch()
    found = missing_libraries("Servo.h: No such file or directory", code, tmp_path)
    assert [m.command for m in found] == [
        'arduino-cli lib install "Servo"', 'arduino-cli lib install "LiquidCrystal I2C"',
    ]  # fmt: skip
    assert (
        "Forge doesn't download anything by itself" in found[0].help
        and str(found[0].command) in found[0].help
    )
    [other] = missing_libraries("Strange.h: No such file or directory", "", tmp_path / "nowhere")
    assert other.library is None and other.command == "arduino-cli lib search Strange"
    [wifi] = missing_libraries("WiFi.h: No such file or directory", "", tmp_path)
    assert wifi.command is None and "ESP32" in wifi.help
    assert missing_libraries("expected ';' before '}'", code, tmp_path) == []


LIBRARY = """
#pragma once
#include <Arduino.h>
class Servo { public: void attach(int pin) { pinMode(pin, OUTPUT); } void write(int) {} };
"""


@needs_compiler
def test_a_library_that_the_user_installs_is_found(
    store: ProjectStore, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = tmp_path / "sketchbook"
    folder.mkdir()
    monkeypatch.setenv("ARDUINO_DIRECTORIES_USER", str(folder))
    code = "#include <Servo.h>\nServo s;\nvoid setup() { s.attach(9); s.write(90); }\nvoid loop() {}\n"
    board_with(store, code)
    check = call(store, "firmware_check", ref="U1")["check"]
    assert not check["ok"] and check["problems"][0]["line"] == 1
    assert [m["command"] for m in check["missing"]] == ['arduino-cli lib install "Servo"']
    with pytest.raises(ValidationFailed, match='arduino-cli lib install "Servo"'):
        program_of("U1", code, "arduino:avr:uno")
    library = folder / "libraries" / "Servo"
    (library / "src").mkdir(parents=True)
    (library / "src" / "Servo.h").write_text(LIBRARY)
    (library / "library.properties").write_text("name=Servo\nversion=1.0.0\narchitectures=avr\n")
    check = call(store, "firmware_check", ref="U1")["check"]
    assert check["ok"] and check["missing"] == []


@needs_compiler
def test_too_large_a_program_is_a_mistake(store: ProjectStore) -> None:
    board_with(store, "char a[3000];\nvoid setup() { a[millis()] = 1; }\nvoid loop() { Serial.print(a); }\n")
    check = call(store, "firmware_check", ref="U1")["check"]
    assert not check["ok"] and "Not enough memory" in check["problems"][0]["message"]


def test_what_cant_be_checked_is_explained(store: ProjectStore, monkeypatch: pytest.MonkeyPatch) -> None:
    board_with(store, GOOD, "raspberry-pi-pico")
    assert call(store, "firmware_get")["boards"][0]["can_check"] is False
    with pytest.raises(ValidationFailed, match="Uno and Nano"):
        call(store, "firmware_check", ref="U1")
    with pytest.raises(NotFound, match="no code"):
        call(store, "firmware_check", ref="U2")
    monkeypatch.setattr("shutil.which", lambda name: None)
    with pytest.raises(ValidationFailed, match="isn't installed"):
        compile_sketch("U1", GOOD, "arduino:avr:uno")
