"""Uploading, tried with the real arduino-cli and avrdude on a pretend board: a boot loader that speaks the
protocol of an Arduino (STK500 version 1) at the other end of a virtual serial cable."""

import json
import os
import pty
import shutil
import subprocess
import termios
import threading
import time
import tty
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from forge_core.errors import ForgeError, ValidationFailed
from forge_core.schemas import Actor
from forge_core.store import ProjectStore, Workspace
from forge_electronics.circuit import add_component
from forge_tools import cables, monitor, upload
from forge_tools.arduino import program_of
from forge_tools.cables import ConnectedBoard, connected_boards
from forge_tools.registry import ToolContext, call_tool, get_tool

needs_compiler = pytest.mark.skipif(
    not (Path.home() / ".arduino15/packages/arduino/hardware/avr").is_dir()
    or not shutil.which("arduino-cli"),
    reason="arduino-cli with arduino:avr isn't installed",
)
CODE = (
    "void setup() { pinMode(13, OUTPUT); }\nvoid loop() { digitalWrite(13, !digitalRead(13)); delay(500); }\n"
)


class Board:
    """The boot loader of an ATmega328P."""

    def __init__(self, speed: int = termios.B115200, signature: bytes = b"\x1e\x95\x0f") -> None:
        self.flash = bytearray(b"\xff" * 32768)
        self.speed, self.signature, self.finished = speed, signature, False
        self.end, self.cable = pty.openpty()
        tty.setraw(self.cable)
        self.port = os.ttyname(self.cable)
        self.at = 0
        self.thread = threading.Thread(target=self._listen, daemon=True)
        self.thread.start()

    def close(self) -> None:
        os.close(self.cable)
        self.thread.join(5)
        os.close(self.end)

    def _take(self, n: int) -> bytes:
        got = b""
        while len(got) < n:
            got += os.read(self.end, n - len(got))
        return got

    def _listen(self) -> None:
        try:
            while True:
                command = self._take(1)
                if termios.tcgetattr(self.end)[5] != self.speed:
                    continue  # at another speed the bytes are nonsense
                answer = self._answer(command[0])
                if self._take(1) == b" ":
                    os.write(self.end, b"\x14" + answer + b"\x10")
        except OSError:
            return  # the cable is gone

    def _answer(self, command: int) -> bytes:
        match command:
            case 0x41:  # a parameter, such as the version
                self._take(1)
                return b"\x04"
            case 0x42 | 0x45:  # about the chip
                self._take(20 if command == 0x42 else 5)
            case 0x55:
                self.at = 2 * int.from_bytes(self._take(2), "little")
            case 0x56:  # a raw command for the chip
                asked = self._take(4)
                return self.signature[asked[2] : asked[2] + 1] if asked[0] == 0x30 else b"\x00"
            case 0x64:
                size = int.from_bytes(self._take(2), "big")
                self._take(1)
                self.flash[self.at : self.at + size] = self._take(size)
            case 0x74:
                size = int.from_bytes(self._take(2), "big")
                self._take(1)
                return bytes(self.flash[self.at : self.at + size])
            case 0x75:
                return self.signature
            case 0x51:
                self.finished = True
            case _:
                pass
        return b""


@pytest.fixture
def store(tmp_path: Path) -> ProjectStore:
    return Workspace(tmp_path / "projects").create("Upload")


def call(store: ProjectStore, name: str, actor: Actor = "user", **args: Any) -> dict[str, Any]:
    return call_tool(name, args, ToolContext(Workspace(store.root.parent), store.id, actor=actor))


def ready(store: ProjectStore, part: str = "arduino-uno-r3") -> str:
    """A project with code. Returns its revision."""
    with store.edit_circuit() as circuit:
        add_component(circuit, part, "U1")
    call(store, "firmware_set", ref="U1", code=CODE)
    return call(store, "firmware_get", ref="U1")["boards"][0]["revision"]


def plug(monkeypatch: pytest.MonkeyPatch, *boards: ConnectedBoard) -> None:
    for module in (upload, monitor):
        monkeypatch.setattr(module, "connected_boards", lambda: [*boards])


@pytest.fixture
def boards() -> Iterator[list[Board]]:
    made: list[Board] = []
    yield made
    for board in made:
        board.close()


def bytes_of(program: str) -> dict[int, int]:
    """Intel HEX as address: byte."""
    out: dict[int, int] = {}
    for line in program.split():
        raw = bytes.fromhex(line[1:])
        if raw[3] == 0:
            out |= dict(enumerate(raw[4 : 4 + raw[0]], int.from_bytes(raw[1:3], "big")))
    return out


@needs_compiler
@pytest.mark.parametrize(
    ("part", "name", "speed"),
    [
        ("arduino-uno-r3", "arduino:avr:uno", termios.B115200),
        ("arduino-nano", "arduino:avr:nano", termios.B57600),  # an older one, which has to be found out
    ],
)
def test_the_program_arrives(
    store: ProjectStore,
    monkeypatch: pytest.MonkeyPatch,
    boards: list[Board],
    part: str,
    name: str,
    speed: int,
) -> None:
    revision = ready(store, part)
    boards.append(board := Board(speed))
    plug(monkeypatch, ConnectedBoard(port=board.port, name=None, board=None))
    out = call(store, "firmware_upload", ref="U1", port=board.port, revision=revision)
    assert "runs now" in out["message"]
    sent = bytes_of(program_of("U1", CODE, name))
    assert len(sent) > 700 and {at: board.flash[at] for at in sent} == sent
    assert board.finished


@needs_compiler
def test_another_chip_gets_nothing(
    store: ProjectStore, monkeypatch: pytest.MonkeyPatch, boards: list[Board]
) -> None:
    revision = ready(store)
    boards.append(board := Board(signature=b"\x1e\x98\x01"))  # an Arduino Mega
    plug(monkeypatch, ConnectedBoard(port=board.port, name=None, board=None))
    with pytest.raises(ValidationFailed, match="isn't the one that the code was made for"):
        call(store, "firmware_upload", ref="U1", port=board.port, revision=revision)
    assert {*board.flash} == {0xFF}


@needs_compiler
def test_a_silent_board_is_told_soon(
    store: ProjectStore, monkeypatch: pytest.MonkeyPatch, boards: list[Board]
) -> None:
    revision = ready(store)
    boards.append(board := Board(termios.B9600))
    plug(monkeypatch, ConnectedBoard(port=board.port, name=None, board=None))
    begun = time.monotonic()
    with pytest.raises(ValidationFailed, match="some only charge"):
        call(store, "firmware_upload", ref="U1", port=board.port, revision=revision)
    assert time.monotonic() - begun < 40


def test_what_stops_an_upload(store: ProjectStore, monkeypatch: pytest.MonkeyPatch) -> None:
    revision = ready(store)

    def never(*_: Any) -> None:
        raise AssertionError("nothing may be sent")

    monkeypatch.setattr(upload, "_send", never)
    mega = ConnectedBoard(port="/dev/ttyACM0", name="Arduino Mega", board="arduino:avr:mega")
    shut = ConnectedBoard(port="/dev/ttyUSB0", name=None, board=None, problem="Your user account may not")
    plug(monkeypatch, mega, shut)
    for port, version, why in (
        ("/dev/ttyACM0", revision, "is an Arduino Mega"),
        ("/dev/ttyUSB0", revision, "may not"),
        ("/dev/sda", revision, "nothing is on /dev/sda"),
        ("/dev/ttyACM0", "older", "has changed since"),
    ):
        with pytest.raises(ValidationFailed, match=why):
            call(store, "firmware_upload", ref="U1", port=port, revision=version)


def test_only_a_person_uploads(store: ProjectStore) -> None:
    revision = ready(store)
    assert get_tool("firmware_upload").for_app  # agents don't see it
    with pytest.raises(ForgeError, match="only the user"):
        call(store, "firmware_upload", actor="agent", ref="U1", port="/dev/ttyACM0", revision=revision)


def test_looking_for_boards(monkeypatch: pytest.MonkeyPatch) -> None:
    usb = {"vid": "0x2341", "pid": "0x0043"}
    said = {"detected_ports": [
        {"matching_boards": [{"name": "Arduino Uno", "fqbn": "arduino:avr:uno"}],
         "port": {"address": "/dev/ttyACM0", "protocol": "serial", "properties": usb}},
        {"port": {"address": "/dev/ttyUSB0", "protocol": "serial", "properties": {"vid": "0x1A86"}}},
        {"port": {"address": "/dev/ttyS0", "protocol": "serial"}},
        {"port": {"address": "192.168.1.7", "protocol": "network", "properties": usb}},
    ]}  # fmt: skip
    monkeypatch.setattr(cables, "arduino_cli", lambda: "arduino-cli")

    def answer(text: str) -> None:
        done = subprocess.CompletedProcess([], 0, stdout=text)
        monkeypatch.setattr(subprocess, "run", lambda *_, **__: done)

    answer(json.dumps(said))
    assert [(b.port, b.name) for b in connected_boards()] == [
        ("/dev/ttyACM0", "Arduino Uno"), ("/dev/ttyUSB0", None),
    ]  # fmt: skip
    answer("{}")
    assert connected_boards() == []
    answer("what?")
    with pytest.raises(ValidationFailed, match="newer version"):
        connected_boards()


@pytest.mark.parametrize(
    ("said", "why"),
    [
        ("can't open device: Permission denied", "doesn't let Forge use"),
        ("can't open device: Device or resource busy", "Serial Monitor"),
        ("stk500_getsync(): not in sync: resp=0x00", "only charge"),
        ("timeout", "only charge"),
    ],
)
def test_mistakes_in_words(said: str, why: str) -> None:
    assert why in upload._explain(said, "/dev/ttyACM9")


def test_reading_from_a_board(store: ProjectStore, monkeypatch: pytest.MonkeyPatch) -> None:
    ready(store)
    end, cable = pty.openpty()
    port = os.ttyname(cable)
    plug(monkeypatch, ConnectedBoard(port=port, name=None, board=None))
    code = "const long SPEED = 57600;\nvoid setup() { Serial.begin(SPEED); }\nvoid loop() {}\n"
    old = call(store, "firmware_get", ref="U1")["boards"][0]["revision"]
    call(store, "firmware_set", ref="U1", code=code, revision=old)
    with pytest.raises(ForgeError, match="nothing was read"):
        call(store, "firmware_get_serial", actor="agent", ref="U1")

    made = call(store, "firmware_monitor_open", ref="U1", port=port)
    assert made["speed"] == 57600 and termios.tcgetattr(end)[5] == termios.B57600
    text = ""

    def follow(until: str, **more: Any) -> None:
        nonlocal text
        begun = time.monotonic()
        while until not in text:
            assert time.monotonic() - begun < 5, text
            out = call(store, "firmware_monitor_read", session_id=made["session_id"], **more)
            text, more = text + out["text"], {}

    degree = "21 °C\r\n".encode()
    os.write(end, degree[:4])  # in the middle of the sign
    follow("21 ")
    os.write(end, degree[4:] + b"\x00\x1b[31mred\n")
    follow("red\n")
    assert text == "21 °C\n[31mred\n"
    os.write(end, b"heard ")
    follow("heard", send="go\n")
    assert os.read(end, 100) == b"go\n"
    assert call(store, "firmware_monitor_close", session_id=made["session_id"])["stopped"]
    assert call(store, "firmware_monitor_read", session_id=made["session_id"])["ended"]
    assert call(store, "firmware_get_serial", actor="agent", ref="U1")["text"].endswith("red\nheard ")

    made = call(store, "firmware_monitor_open", ref="U1", port=port, speed=9600)
    assert termios.tcgetattr(end)[5] == termios.B9600
    os.close(cable)
    os.close(end)  # somebody pulls the cable out
    begun = time.monotonic()
    while not (said := call(store, "firmware_monitor_read", session_id=made["session_id"])["ended"]):
        assert time.monotonic() - begun < 5
    assert "is gone" in said
    monitor.close_monitors(port)
    assert not monitor._open_ones


def test_only_a_person_opens_the_monitor(store: ProjectStore) -> None:
    ready(store)
    with pytest.raises(ForgeError, match="only the user"):
        call(store, "firmware_monitor_open", actor="agent", ref="U1", port="/dev/ttyACM0")


@pytest.mark.parametrize(
    ("code", "speed"),
    [
        ("Serial.begin(115200);", 115200),
        ("#define BAUD 19200\nSerial . begin ( BAUD );", 19200),
        ("// Serial.begin(300);\nSerial.begin(9600);", 9600),
        ("Serial.begin(115200UL);", 115200),
        ("const long BAUD{115200};\nSerial.begin(BAUD);", 115200),
        ('print("http://x"); Serial.begin(19200);', 19200),
        ("Serial.begin(250000);", 250000),
        ("Serial.begin(speed());", None),
        ("Serial.begin(9600*12);", None),
        ("#define BAUD 9600 * 12\nSerial.begin(BAUD);", None),
        ("Serial.begin(115'200);", 115200),
        ("Serial.begin(9600, SERIAL_8E1);", 9600),
        ("#if 0\nSerial.begin(9600);\n#endif\nSerial.begin(115200);", 115200),
        ("#if 0\n#ifdef A\n#endif\nSerial.begin(300);\n#else\nSerial.begin(9600);\n#endif", 9600),
        ("", None),
    ],
)
def test_the_speed_comes_from_the_code(code: str, speed: int | None) -> None:
    assert monitor.speed_in(code) == speed
