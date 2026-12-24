"""Code and circuit side by side, while somebody presses buttons."""

import base64
import shutil
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from forge_core.errors import NotFound, ValidationFailed
from forge_core.store import Workspace
from forge_tools import ToolContext, call_tool, livecode
from forge_tools.coderuns import RUNNER

pytestmark = pytest.mark.skipif(
    not shutil.which("arduino-cli")
    or not (Path.home() / ".arduino15/packages/arduino/hardware/avr").is_dir()
    or not (RUNNER.parents[1] / "node_modules/avr8js").exists(),
    reason="arduino-cli with arduino:avr, or avr8js, isn't installed",
)


class Live:
    """An example that runs live, and what was seen so far."""

    def __init__(self, folder: Path, example: str, code: str | None = None) -> None:
        self.workspace = Workspace(folder / "projects")
        self.project: str | None = None
        self.project = self.call("project_start_example", example_id=example)["project"]["id"]
        if code:
            old = self.call("firmware_get", ref="U1")["boards"][0]
            self.call("firmware_set", ref="U1", code=code, revision=old["revision"])
        self.start()

    def start(self) -> None:
        made = self.call("firmware_live_start", ref="U1")
        self.session, self.channels, self.dt = made["session_id"], made["channels"], made["dt"]
        self.rows = np.zeros((0, len(self.channels)))
        self.serial, self.pictures, self.said = "", [], {}

    def call(self, name: str, /, **args: Any) -> dict[str, Any]:
        return call_tool(name, args, ToolContext(self.workspace, self.project, actor="user"))

    def step(self, **args: Any) -> dict[str, Any]:
        out = self.call("firmware_live_step", session_id=self.session, **args)
        new = np.frombuffer(base64.b64decode(out["samples"]), "<f4").reshape(-1, len(self.channels))
        assert out["first"] == len(self.rows)  # nothing is missing
        self.rows = np.concatenate([self.rows, new])
        self.serial += out["serial"]
        self.pictures += out["pictures"]
        self.said = out
        return out

    def watch(self, until: Callable[[], bool], seconds: float = 15) -> None:
        end = time.monotonic() + seconds
        while not until():
            assert time.monotonic() < end, self.said
            self.step()

    def last(self, channel: str) -> float:
        return float(self.rows[-1, self.channels.index(channel)]) if len(self.rows) else 0.0

    @property
    def t(self) -> float:
        return len(self.rows) * self.dt


@pytest.fixture
def live(tmp_path: Path) -> Any:
    made: list[Live] = []

    def start(*args: Any) -> Live:
        made.append(Live(tmp_path, *args))
        return made[-1]

    yield start
    for one in made:
        one.call("firmware_live_stop", session_id=one.session)
    assert not livecode._sessions


def press(value: bool) -> dict[str, Any]:
    return {"changes": [{"control": "SW1.active", "value": value}]}


def test_a_button_reaches_the_code_while_it_runs(live: Callable[..., Live]) -> None:
    one = live("traffic-light")
    one.watch(lambda: one.last("I(D3)") > 0.005)  # green, for five seconds
    assert one.last("I(D2)") < 1e-4
    pressed_at = one.t
    one.step(**press(True))
    one.watch(lambda: one.last("I(D2)") > 0.005)  # yellow, much earlier
    assert one.t - pressed_at < 0.6 and one.t < 4
    one.step(**press(False))
    one.watch(lambda: one.last("I(D1)") > 0.005)
    assert one.last("I(D2)") < 1e-4 and not one.said["problems"]
    # The draft remembers how the controls were left.
    one.step(**press(True))
    one.call("firmware_live_stop", session_id=one.session)
    draft = one.call("bench_open")
    assert next(c for c in draft["controls"] if c["id"] == "SW1.active")["value"] is True


COUNTER = """
int presses = 0;
bool before = false;
void setup() { pinMode(2, INPUT_PULLUP); Serial.begin(9600); Serial.println("ready"); }
void loop() {
  bool now = digitalRead(2) == LOW;
  if (now && !before) Serial.println(++presses);
  before = now;
  delay(20);
}
"""


def test_a_short_click_counts_and_the_button_comes_up_again(live: Callable[..., Live]) -> None:
    one = live("traffic-light", COUNTER)
    one.watch(lambda: "ready" in one.serial)
    for n in range(
        1, 5
    ):  # press and release at once, as the page sends a click that was quicker than an answer
        one.step(changes=press(True)["changes"] + press(False)["changes"])
        one.watch(lambda n=n: f"{n}" in one.serial)
    start = one.t
    one.watch(lambda: one.t > start + 0.3)
    assert one.serial.split() == ["ready", "1", "2", "3", "4"]


def test_a_new_start_keeps_the_switches(live: Callable[..., Live]) -> None:
    one = live("traffic-light")
    one.step(**press(True))
    one.start()
    controls = one.call("bench_open")["controls"]
    assert next(c for c in controls if c["id"] == "SW1.active")["value"] is True


def test_many_starts_at_once_leave_one_run(live: Callable[..., Live]) -> None:
    one = live("traffic-light")
    with ThreadPoolExecutor(5) as pool:
        made = [*pool.map(lambda _: one.call("firmware_live_start", ref="U1")["session_id"], range(5))]
    assert len(livecode._sessions) == 1
    one.session = next(s for s in made if s in livecode._sessions)


def test_a_knob_is_read_and_text_arrives(live: Callable[..., Live]) -> None:
    code = """
    void setup() { Serial.begin(9600); }
    void loop() {
      while (Serial.available()) { Serial.print("got "); Serial.println((char)Serial.read()); }
      Serial.println(analogRead(A0)); delay(100);
    }"""
    one = live("knob-bar", code)
    one.watch(lambda: one.serial.count("\n") > 3)
    assert abs(int(one.serial.split()[1]) - 511) < 5
    one.step(changes=[{"control": "RV1.position", "value": 0.9}], text="x")
    one.watch(lambda: "got x" in one.serial and one.serial.rstrip().endswith(("920", "921", "922")))
    with pytest.raises(ValidationFailed, match="while the code runs"):
        one.step(changes=[{"control": "U1.D6", "value": {"level": "high"}}])


def test_a_display_and_a_sensor(live: Callable[..., Live]) -> None:
    one = live("weather-station")
    one.watch(lambda: "25.00 C" in one.serial and bool(one.pictures))
    one.step(changes=[{"control": "U2.temperature", "value": 31}])
    one.watch(lambda: "31.0" in one.serial)
    assert all(p["answered"] for p in one.said["parts"]) and one.pictures[-1]["ref"] == "DS1"


def test_a_capacitor_keeps_its_charge_between_steps(live: Callable[..., Live]) -> None:
    code = "void setup() { pinMode(9, OUTPUT); digitalWrite(9, HIGH); } void loop() {}"
    one = live("blink", code)
    one.watch(lambda: one.t > 0.3)
    column = one.rows[:, one.channels.index("I(D1)")]
    assert column[10:].std() < 1e-5 < column[-1]  # no steps where the pieces join


def test_it_ends_when_nobody_watches(live: Callable[..., Live], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(livecode, "LEFT_ALONE_S", 0.5)
    one = live("blink")
    session = livecode._sessions[one.session]
    session.join(timeout=5)
    assert not session.is_alive() and session.live._process.poll() is not None
    assert "watching" in one.step()["ended"]
    with pytest.raises(NotFound, match="start it again"):
        one.step()


def test_a_second_start_replaces_the_first_and_mistakes_are_refused(live: Callable[..., Live]) -> None:
    one = live("blink")
    first = livecode._sessions[one.session]
    one.start()
    assert not first.is_alive() and len(livecode._sessions) == 1
    old = one.call("firmware_get", ref="U1")["boards"][0]
    one.call("firmware_set", ref="U1", code="void setup() { oops } void loop() {}", revision=old["revision"])
    with pytest.raises(ValidationFailed, match="mistakes"):
        one.call("firmware_live_start", ref="U1")


def test_a_shift_register_live(live: Callable[..., Live]) -> None:
    one = live("running-light")
    one.watch(lambda: one.last("I(D6)") > 2e-3)
    assert one.last("I(D1)") < 1e-4 and all(p["answered"] for p in one.said["parts"])
    one.step(**press(True))
    one.watch(lambda: all(one.last(f"I(D{n})") > 2e-3 for n in range(1, 9)))
    assert not one.said["problems"]
    with pytest.raises(ValidationFailed, match="while the code runs"):
        one.step(changes=[{"control": "U2.QA", "value": {"level": "high"}}])


def turn(**values: Any) -> dict[str, Any]:
    return {"changes": [{"control": name.replace("__", "."), "value": v} for name, v in values.items()]}


def test_distance_and_beeps_live(live: Callable[..., Live]) -> None:
    one = live("parking-sensor")
    one.watch(lambda: any(p["hertz"] for p in one.pictures))
    assert one.pictures[-1]["hertz"] == pytest.approx(1000, rel=0.01) and "49\r\n" in one.serial
    assert one.last("I(D2)") > 0.005
    one.step(**turn(U2__distance=10))
    one.watch(lambda: one.last("I(D3)") > 0.005)
    one.watch(lambda: one.pictures[-1]["hertz"] == pytest.approx(1500, rel=0.01))
    one.step(**turn(U2__distance=400))
    one.watch(lambda: not one.pictures[-1]["hertz"] and one.last("I(D1)") > 0.005)
    assert not one.said["problems"]


def test_a_knob_turns_a_ring_live(live: Callable[..., Live]) -> None:
    one = live("colour-ring")

    def fifth() -> bytes:
        return base64.b64decode(one.pictures[-1]["rows"])[12:15] if one.pictures else b""

    one.step(**turn(U2__position=4))
    one.watch(lambda: fifth() == bytes([255, 60, 0]))
    one.step(**turn(U2__pressed=True))
    one.watch(lambda: fifth() == bytes([0, 200, 60]))


def test_light_and_movement_live(live: Callable[..., Live]) -> None:
    """Sensors that are part of the circuit."""
    one = live("night-light")
    one.step(**turn(R1__light=2, U2__active=True))
    one.watch(lambda: one.last("I(D1)") > 0.005)
    one.step(**turn(R1__light=2000))
    one.watch(lambda: one.last("I(D1)") < 1e-4)


def test_a_beeper_and_a_digit_live(live: Callable[..., Live]) -> None:
    """What shows something by its current alone."""
    one = live("blink")
    one.call("firmware_live_stop", session_id=one.session)
    add = {"op": "add", "x": 40, "y": 10}
    wires = [("PS9.V+", "BZ1.+"), ("BZ1.-", "Q1.C"), ("Q1.B", "R2.1"), ("R2.2", "U1.D9"), ("U1.D9", "R3.1"),
             ("R3.2", "DS1.G")]  # fmt: skip
    made = one.call("bench_edit", operations=[
        {**add, "part_id": "buzzer-active-tmb12a05"}, {**add, "part_id": "pn2222a"},
        {**add, "part_id": "usb-c-5v-supply"},
        {**add, "part_id": "seven-segment-sc56-11ewa"},
        *({**add, "part_id": "resistor-generic", "value": {"value": 1, "unit": "kohm"}} for _ in range(2)),
    ])  # fmt: skip
    refs = {c["component_id"]: c["ref"] for c in made["circuit"]["components"]}
    names = {"PS9": refs["usb-c-5v-supply"], "BZ1": refs["buzzer-active-tmb12a05"], "Q1": refs["pn2222a"],
             "DS1": refs["seven-segment-sc56-11ewa"]}  # fmt: skip
    pin = lambda x: ".".join([names.get(x.split(".")[0], x.split(".")[0]), x.split(".")[1]])  # noqa: E731
    one.call("bench_edit", operations=[
        *({"op": "connect", "a": pin(a), "b": pin(b)} for a, b in wires),
        *({"op": "ground", "pin": pin(p)} for p in ("PS9.V-", "Q1.E", "DS1.CC")),
    ])  # fmt: skip
    one.start()
    one.watch(lambda: one.t > 1.3)
    tones = [p["hertz"] for p in one.pictures if p["ref"] == names["BZ1"]]
    digits = [p["rows"] for p in one.pictures if p["ref"] == names["DS1"]]
    assert tones[:3] == [2400, None, 2400]
    digits = [d for n, d in enumerate(digits) if n == 0 or d != digits[n - 1]]  # it gets brighter in steps
    assert [base64.b64decode(d) for d in digits[:3]] == [b"\x40", b"", b"\x40"]  # the middle line
