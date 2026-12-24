"""Circuit and moving parts together: motors lift weights, and joints press switches."""

import base64
import shutil
import time
from math import pi
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from forge_core import workflow
from forge_core.errors import NotFound, ValidationFailed
from forge_core.schemas import Circuit, Inertia, Part, PartInstance
from forge_core.store import ProjectStore, Workspace
from forge_core.units import Quantity, QuantityVec3, q
from forge_electronics.circuit import add_component, find_component
from forge_electronics.reference import wire
from forge_parts import get_part
from forge_tools import ToolContext, call_tool, livecode, playbook
from forge_tools.coderuns import RUNNER

needs_compiler = pytest.mark.skipif(
    not shutil.which("arduino-cli")
    or not (Path.home() / ".arduino15/packages/arduino/hardware/avr").is_dir()
    or not (RUNNER.parents[1] / "node_modules/avr8js").exists(),
    reason="arduino-cli with arduino:avr, or avr8js, isn't installed",
)

LEAD = 0.05  # m for a turn
WEIGHT = 0.2  # kg


def part(id: str, mass: float, com: tuple[float, float, float] = (0, 0, 0), inertia: float = 1e-6) -> Part:
    return Part(
        id=id, name=id, mass=q(mass, "kg"), center_of_mass=QuantityVec3.of(*com, "mm"),
        inertia=Inertia(ixx=inertia, iyy=inertia, izz=inertia),
    )  # fmt: skip


class Bench:
    def __init__(self, folder: Path) -> None:
        self.workspace = Workspace(folder / "projects")
        self.store: ProjectStore = self.workspace.create("Machine")

    def __call__(self, name: str, /, **args: Any) -> dict[str, Any]:
        return call_tool(name, args, ToolContext(self.workspace, self.store.id, actor="user"))

    def circuit(self, circuit: Circuit) -> None:
        with self.store.edit_circuit() as target:
            target.components, target.nets = circuit.components, circuit.nets

    def assembly(self, joints: list[dict], actuators: list[dict], parts: list[Part], loads=()) -> None:
        for p in parts:
            self.store.save_part(p)
        with self.store.edit_assembly() as a:
            new = type(a).model_validate(
                {
                    "instances": [PartInstance(id=p.id, part_id=p.id).model_dump() for p in parts],
                    "joints": joints, "actuators": actuators, "loads": list(loads),
                }
            )  # fmt: skip
            a.instances, a.joints, a.actuators, a.loads = (
                new.instances,
                new.joints,
                new.actuators,
                new.loads,
            )


@pytest.fixture
def bench(tmp_path: Path) -> Any:
    yield Bench(tmp_path)
    assert not livecode._sessions


def qty(value: float, unit: str) -> dict[str, Any]:
    return {"value": value, "unit": unit}


def change(control: str, value: Any) -> dict[str, Any]:
    return {"control": control, "value": value}


def powered(motor: str = "pololu-1101", volts: float = 6, extra: bool = False) -> Circuit:
    """A supply, a button and a motor. The other end of the motor leads through a limit switch."""
    c = Circuit()
    add_component(c, "generic-dc-source", "PS1", params={"output_voltage": q(volts, "V")})
    add_component(c, "pushbutton-generic", "SW1", params={"active": True})
    add_component(c, "omron-ss-5gl", "SW2")
    add_component(c, motor, "M1")
    wire(c, {"IN": "PS1.V+ SW1.1", "M": "SW1.2 M1.M1", "B": "M1.M2 SW2.COM", "GND": "PS1.V- SW2.NC"})
    return c


def lift(bench: Bench, efficiency: float = 1.0, top: float = 500, **actuator: Any) -> None:
    """A motor winds up a weight."""
    bench.assembly(
        [
            {"id": "turn", "kind": "revolute", "child": "drum", "axis": [0, 1, 0]},
            {"id": "lift", "kind": "prismatic", "child": "weight", "axis": [0, 0, 1],
             "limits": {"lower": qty(0, "mm"), "upper": qty(top, "mm")}},
            {"id": "rope", "kind": "screw", "driver_joint_id": "turn", "driven_joint_id": "lift",
             "lead": qty(LEAD, "m"), "efficiency": efficiency},
        ],
        [{"id": "winch", "joint_id": "turn", "kind": "dc_brushed", "component_id": "pololu-1101",
          "circuit_ref": "M1", **actuator}],
        [part("drum", 0.01), part("weight", WEIGHT)],
    )  # fmt: skip


def number(name: str, unit: str) -> float:
    value: Any = get_part("pololu-1101").params[name]
    return value.m_as(unit)


def joint(out: dict[str, Any], name: str) -> dict[str, Any]:
    return next(j for j in out["joints"] if j["joint_id"] == name)


@pytest.mark.parametrize(("ratio", "efficiency"), [(1, 1.0), (2, 0.7)])
def test_a_lifted_weight_takes_the_current_and_speed_of_the_formulas(
    bench: Bench, ratio: float, efficiency: float
) -> None:
    bench.circuit(powered())
    lift(bench, efficiency, gear_ratio=ratio)
    out = bench("machine_run", length=qty(1, "s"))
    torque = WEIGHT * 9.80665 * LEAD / (2 * pi) / efficiency / ratio
    ke, kt = number("back_emf_constant", "V*s/rad"), number("torque_constant", "N*m/A")
    amps = (torque + number("friction_torque", "N*m")) / kt
    ohms = number("winding_resistance", "ohm") + 0.01 + 0.1 + 0.03  # supply, button and switch
    speed = (6 - amps * ohms) / ke / ratio * LEAD / (2 * pi) * 1000
    times = [t["value"] for t in out["times"]]
    places = [p["value"] for p in joint(out, "lift")["positions"]]
    assert (places[-1] - places[10]) / (times[-1] - times[10]) == pytest.approx(speed, rel=2e-3)
    assert out["motors"][0]["mean_current"]["value"] == pytest.approx(amps, rel=0.06)
    # All that the motor took is in the weight or lost on the way.
    height = places[-1] / 1000
    kept = WEIGHT * (9.80665 * height + (speed / 1000) ** 2 / 2)
    assert out["motors"][0]["energy"]["value"] == pytest.approx(
        kept + out["friction_loss"]["value"], rel=0.01
    )
    assert not joint(out, "lift")["end_stops"] and joint(out, "lift")["moving_at_end"]


def test_an_end_stop_a_stall_and_a_weight_that_comes_down(bench: Bench) -> None:
    bench.circuit(powered())
    lift(bench, top=40)
    away = [{"at": qty(1, "s"), "changes": [change("SW1.active", False)]}]
    out = bench("machine_run", length=qty(2, "s"), moments=away)
    up = joint(out, "lift")
    assert up["highest"]["value"] == 40 and up["end_stops"][0]["end"] == "upper"
    stall = out["motors"][0]["stalls"][0]
    assert stall["current"]["value"] == pytest.approx(6 / 3.89, rel=0.01)
    assert stall["end"]["value"] == pytest.approx(1, abs=0.02)
    text = " ".join(out["problems"])
    assert "M1 stalls" in text and "lift runs into its upper end stop" in text
    # Without current 15.6 mN*m pull against 11.1 mN*m of friction.
    assert up["lowest"]["value"] == 0 and up["end"]["value"] == 0


def test_a_bad_screw_holds_the_weight_by_itself(bench: Bench) -> None:
    bench.circuit(powered())
    lift(bench, efficiency=0.4)
    out = bench("machine_run", length=qty(1, "s"), before=[change("SW1.active", False)],
                start_positions={"turn": qty(2, "rad")})  # fmt: skip
    assert joint(out, "lift")["lowest"] == joint(out, "lift")["highest"] == qty(15.92, "mm")


def test_a_joint_opens_its_limit_switch(bench: Bench) -> None:
    bench.circuit(powered())
    lift(bench, efficiency=0.4)
    link = {"kind": "switch", "ref": "SW2", "joint_id": "lift", "pressed": "above", "at": qty(30, "mm")}
    made = bench("machine_link", links=[link])
    assert made["says"] == ["SW2 is pressed when lift is above 30 mm"]
    assert [c["id"] for c in made["controls"]] == ["PS1.output_voltage", "SW1.active"]
    out = bench("machine_run", length=qty(1.5, "s"))
    assert out["events"][0]["ref"] == "SW2" and out["events"][0]["what"] == "pressed"
    assert 30 < joint(out, "lift")["end"]["value"] < 32 and not joint(out, "lift")["moving_at_end"]
    with pytest.raises(ValidationFailed, match="by hand: SW2 is pressed when lift"):
        bench("machine_run", length=qty(1, "s"), before=[change("SW2.active", True)])
    assert bench("machine_link", remove=["SW2"])["links"] == []


def test_links_are_checked(bench: Bench) -> None:
    c = powered()
    add_component(c, "potentiometer-generic", "RV1", q("10 kohm"))
    wire(c, {"IN": "RV1.1", "GND": "RV1.2", "W": "RV1.W"})
    bench.circuit(c)
    lift(bench)
    switch = {"kind": "switch", "pressed": "above", "joint_id": "lift", "at": qty(30, "mm")}
    for bad, why in (
        ({**switch, "ref": "SW9"}, "SW9 isn't in the circuit"),
        ({**switch, "ref": "M1"}, "not a switch"),
        ({**switch, "ref": "SW2", "joint_id": "rope"}, "no turning or sliding joint 'rope'"),
        ({**switch, "ref": "SW2", "at": qty(30, "deg")}, "unit like mm"),
        ({"kind": "angle", "ref": "RV1", "joint_id": "turn"}, "not an AS5600"),
    ):
        with pytest.raises(ValidationFailed, match=why):
            bench("machine_link", links=[bad])
    with pytest.raises(NotFound, match="no joint operates SW2"):
        bench("machine_link", remove=["SW2"])
    knob = {"kind": "knob", "ref": "RV1", "joint_id": "lift", "at_zero": qty(0, "mm"),
            "at_full": qty(100, "mm")}  # fmt: skip
    assert bench("machine_link", links=[knob])["links"][0]["ref"] == "RV1"
    # A link that no longer fits is left out, and said by name.
    c.components = [x for x in c.components if x.ref != "RV1"]
    for net in c.nets:
        net.pins = [p for p in net.pins if p.ref != "RV1"]
    c.nets = [n for n in c.nets if n.pins]
    bench.circuit(c)
    assert "RV1 isn't in the circuit. This link is left out" in bench("machine_get")["problems"]


def test_a_knob_follows_its_joint(bench: Bench) -> None:
    c = powered()
    add_component(c, "potentiometer-generic", "RV1", q("10 kohm"))
    wire(c, {"IN": "RV1.1", "GND": "RV1.2", "W": "RV1.W"})
    bench.circuit(c)
    lift(bench, top=50)
    knob = {"kind": "knob", "ref": "RV1", "joint_id": "lift", "at_zero": qty(0, "mm"),
            "at_full": qty(100, "mm")}  # fmt: skip
    bench("machine_link", links=[knob])
    seen = watch(bench, 1.0)
    volts, place = seen["V(W)"], seen["q(lift)"]
    assert abs(volts[-1] - 3) < 0.05 and place[-1] == pytest.approx(0.05)
    assert (
        np.abs(volts - (6 - 6 * place / 0.1))[5:].max() < 0.1
        or np.abs(volts - 6 * place / 0.1)[5:].max() < 0.1
    )


def watch(
    bench: Bench, seconds: float, steps: dict[float, list] | None = None, **start: Any
) -> dict[str, Any]:
    """Follow a live run as the page does. Returns every channel and joint."""
    made = bench("machine_live_start", **start)
    samples, motion, todo, t = [], [], dict(steps or {}), 0.0
    names = made["channels"], made["motion"]
    while t < seconds:
        now = [c for at in sorted(todo) if at <= t for c in todo.pop(at)]
        out = bench("machine_live_step", session_id=made["session_id"], changes=now)
        assert out["ended"] is None
        assert out["first"] == sum(map(len, samples)) and out["motion_first"] == sum(map(len, motion))
        for rows, data, wide in ((samples, out["samples"], names[0]), (motion, out["motion"], names[1])):
            rows.append(np.frombuffer(base64.b64decode(data), "<f4").reshape(-1, len(wide)))
        t = (sum(map(len, samples)) - 1) * made["dt"]
    assert bench("machine_live_stop", session_id=made["session_id"]) == {"stopped": True}
    a, b = np.concatenate(samples), np.concatenate(motion)
    n = min(len(a), len(b))
    return {k: a[:n, i] for i, k in enumerate(names[0])} | {k: b[:n, i] for i, k in enumerate(names[1])}


def test_a_hand_pushes_a_car_and_the_sensor_measures_it(bench: Bench) -> None:
    c = powered()
    add_component(c, "hc-sr04", "U2")
    wire(c, {"IN": "U2.VCC", "GND": "U2.GND"})
    bench.circuit(c)
    limits = {"lower": qty(0, "mm"), "upper": qty(300, "mm")}
    bench.assembly(
        [{"id": "turn", "kind": "revolute", "child": "drum", "axis": [0, 1, 0]},
         {"id": "road", "kind": "prismatic", "child": "car", "axis": [1, 0, 0], "limits": limits,
          "friction": qty(0.2, "N")},
         {"id": "flap", "kind": "revolute", "child": "flap", "axis": [1, 0, 0],
          "limits": {"lower": qty(-90, "deg"), "upper": qty(90, "deg")}}],
        [{"id": "winch", "joint_id": "turn", "kind": "dc_brushed", "component_id": "pololu-1101",
          "circuit_ref": "M1"}],
        [part("drum", 0.01), part("car", 0.08), part("flap", 0.01, inertia=1e-5)],
    )  # fmt: skip
    eye = {"kind": "distance", "ref": "U2", "joint_id": "road", "at_zero": qty(400, "mm"), "grows": "below"}
    with pytest.raises(ValidationFailed, match="doesn't slide"):
        bench("machine_link", links=[{**eye, "joint_id": "turn"}])
    with pytest.raises(ValidationFailed, match="not a distance sensor"):
        bench("machine_link", links=[{**eye, "ref": "SW2"}])
    made = bench("machine_link", links=[eye])
    assert {j["joint_id"]: j["by_hand"] for j in made["joints"]} == {
        "turn": None, "road": "joint:road", "flap": "joint:flap",
    }  # fmt: skip
    for value, why in ((301, "goes from 0"), (True, "needs a position in mm")):
        with pytest.raises(ValidationFailed, match=why):
            bench("machine_run", length=qty(0.1, "s"), before=[change("joint:road", value)])
    with pytest.raises(ValidationFailed, match="no joint 'turn' that can be pushed"):
        bench("machine_run", length=qty(0.1, "s"), before=[change("joint:turn", 1)])
    push = [change("joint:road", 150), change("joint:flap", 45)]
    out = bench("machine_run", length=qty(1, "s"), before=push)
    # Friction holds the car where the hand lets go. It took half a second at 30 cm/s, and it came to rest.
    assert joint(out, "road")["end"]["value"] == pytest.approx(150, abs=0.5)
    assert joint(out, "road")["top_speed"]["value"] == pytest.approx(300, rel=0.01)
    assert 40 < joint(out, "flap")["highest"]["value"] < 50

    session = bench("machine_live_start")["session_id"]
    bench("machine_live_step", session_id=session, changes=push[:1])
    seen: dict[str, Any] = {}
    end = time.monotonic() + 20
    while abs(seen.get("U2", 0) - 25) > 0.1:
        assert time.monotonic() < end, seen
        seen = bench("machine_live_step", session_id=session)["pressed"]
    engine = livecode._sessions[session].engine
    distance = find_component(engine.circuit, "U2").params["distance"]
    assert isinstance(distance, Quantity) and distance.m_as("cm") == pytest.approx(25, abs=0.1)
    bench("machine_live_stop", session_id=session)


def test_what_cannot_be_simulated_is_named_and_stands_still(bench: Bench) -> None:
    c = powered()
    add_component(c, "pololu-998", "M2")
    wire(c, {"M": "M2.M1", "GND": "M2.M2"})
    bench.circuit(c)
    lift(bench)
    with bench.store.edit_assembly() as a:
        a.instances.append(PartInstance(id="arm", part_id="drum"))
        extra = {"id": "swing", "kind": "revolute", "child": "arm", "axis": [0, 1, 0]}
        a.joints.append(type(a.joints[0]).model_validate(extra))
        lost = {"id": "arm-motor", "joint_id": "swing", "kind": "smart_servo", "component_id": "pololu-998"}
        a.actuators.append(type(a.actuators[0]).model_validate(lost))
    out = bench("machine_run", length=qty(0.3, "s"))
    text = " ".join(out["problems"])
    assert "arm-motor can't be simulated: it names no motor of the circuit" in text
    assert "swing stands still" in text and "M2 moves no joint" in text
    assert joint(out, "swing")["highest"] == joint(out, "swing")["lowest"] == qty(0, "deg")
    assert joint(out, "lift")["end"]["value"] > 10
    with bench.store.edit_assembly() as a:
        a.actuators[0].component_id = "pololu-994"
    with pytest.raises(ValidationFailed, match="it is pololu-994, but M1 in the circuit is pololu-1101"):
        bench("machine_run")


def kept(bench: Bench, out: dict[str, Any], name: str) -> Any:
    """A curve of a run that was kept, 200 values a second."""
    with np.load(bench.store.root / out["run"]["results_ref"]) as file:
        return file["values"][list(file["names"]).index(name)]


def servo_circuit() -> Circuit:
    c = Circuit()
    add_component(c, "generic-dc-source", "PS1", params={"output_voltage": q("5 V")})
    add_component(c, "arduino-uno-r3", "U1")
    add_component(c, "towerpro-mg996r", "M1")
    wire(c, {"5V": "PS1.V+ M1.VCC", "SIG": "U1.D9 M1.SIG", "GND": "PS1.V- U1.GND M1.GND"})
    return c


def arm(bench: Bench, kind: str, component: str, load: float = 0.0, **actuator: Any) -> None:
    push = {"id": "push", "instance_id": "arm", "kind": "torque", "magnitude": qty(load, "N*m"),
            "direction": [0, 0, -1]}  # fmt: skip
    bench.assembly(
        [{"id": "turn", "kind": "revolute", "child": "arm", "axis": [0, 0, 1], "damping":
          qty(1e-3, "N*m*s/rad")}],
        [{"id": "motor", "joint_id": "turn", "kind": kind, "component_id": component, "circuit_ref": "M1",
          **actuator}],
        [part("arm", 0.05, inertia=5e-5)],
        [push] if load else [],
    )  # fmt: skip


def pulses(us: float) -> dict[str, Any]:
    return {"level": "pwm", "duty": us * 50e-6, "frequency": qty(50, "Hz")}


@pytest.mark.parametrize(("load", "reaches"), [(0.0, True), (0.5, True), (1.2, False)])
def test_a_servo_goes_where_its_pulses_say_as_fast_as_it_can(
    bench: Bench, load: float, reaches: bool
) -> None:
    bench.circuit(servo_circuit())
    arm(bench, "hobby_servo", "towerpro-mg996r", load)
    turn = [{"at": qty(0.4, "s"), "changes": [change("U1.D9", pulses(1472 + 45 * 10.31))]}]
    out = bench("machine_run", length=qty(1.2, "s"), before=[change("U1.D9", pulses(1472))], moments=turn)
    told = joint(out, "turn")
    if reaches:
        assert told["end"]["value"] == pytest.approx(45, abs=0.5)
        # Its speed falls with the load, along a straight line.
        most = 353 * (1 - load / 0.9218)
        speed = np.degrees(kept(bench, out, "qd(turn)")[80:]).max()  # from the second pulse on
        assert 0.9 * most < speed <= 1.001 * most
        assert not out["motors"][0]["stalls"]
    else:
        assert told["end"]["value"] < 0 and "M1.VCC" not in out["problems"]
    assert any("pulses of 1472 us" in a for a in out["assumptions"])


@pytest.mark.parametrize("part_id", ["towerpro-mg996r", "towerpro-sg90"])
def test_a_servo_that_only_holds_its_place_takes_little(bench: Bench, part_id: str) -> None:
    c = servo_circuit()
    next(x for x in c.components if x.ref == "M1").component_id = part_id
    bench.circuit(c)
    arm(bench, "hobby_servo", part_id, 0)
    turn = [{"at": qty(0.3, "s"), "changes": [change("U1.D9", pulses(1472 + 45 * 10.31))]}]
    out = bench("machine_run", length=qty(1, "s"), before=[change("U1.D9", pulses(1472))], moments=turn)
    amps = np.abs(kept(bench, out, "I(M1.VCC)"))
    assert amps[-20:].mean() == pytest.approx(0.010, abs=0.003)
    assert amps.max() > 0.1  # while it turns
    assert any("its current rises evenly" in a for a in out["assumptions"])


@needs_compiler
def test_a_servo_driver_turns_a_joint(bench: Bench) -> None:
    c = servo_circuit()
    add_component(c, "adafruit-815", "U2")
    for net in c.nets:
        net.pins = [p for p in net.pins if p.pin not in ("D9", "SIG")]
    c.nets = [n for n in c.nets if n.name != "SIG"]
    wire(c, {
        "5V": "U2.V+", "LOGIC": "U1.5V U2.VCC", "GND": "U2.GND", "SDA": "U1.A4 U2.SDA", "SCL": "U1.A5 U2.SCL",
        "SIG": "U2.PWM7 M1.SIG",
    })  # fmt: skip
    bench.circuit(c)
    arm(bench, "hobby_servo", "towerpro-mg996r", 0.2)
    page = playbook.read("modules").partition("## Servos with the PCA9685")[2]
    code = page.partition("```arduino\n")[2].partition("```")[0]
    code = code.replace("angle(0, 90);", "angle(7, 90);").replace(
        "void loop() {}", "void loop() { delay(400); angle(7, 135); while (true); }"
    )
    bench("firmware_set", ref="U1", code=code)
    out = bench("machine_run", length=qty(1.1, "s"))
    ticks = (int(1500 * 4096 / 20000), int(1750 * 4096 / 20000))
    before, after = (((t * 122 / 25) - 1472) / 10.31 for t in ticks)
    places = [p["value"] for p in joint(out, "turn")["positions"]]
    times = [t["value"] for t in out["times"]]
    at = max(n for n, t in enumerate(times) if t <= 0.4)
    assert places[at] == pytest.approx(before, abs=0.5)
    assert joint(out, "turn")["end"]["value"] == pytest.approx(after, abs=0.5)
    seen = watch(bench, 1.1)
    assert np.degrees(seen["q(turn)"][-1]) == pytest.approx(after, abs=0.5)
    assert np.degrees(seen["q(turn)"][int(0.4 / 1.1 * len(seen["q(turn)"]))]) == pytest.approx(
        before, abs=0.5
    )


def test_a_servo_whose_joint_goes_from_0_to_90(bench: Bench) -> None:
    bench.circuit(servo_circuit())
    arm(bench, "hobby_servo", "towerpro-mg996r")
    mount = {"kind": "servo", "ref": "M1", "at_centre": qty(45, "deg")}
    with pytest.raises(ValidationFailed, match="must be an angle"):
        bench("machine_link", links=[{**mount, "at_centre": qty(45, "mm")}])
    for per_degree, end in ((10.31, 85), (-10.31, 5)):
        bench("machine_link", links=[{**mount, "per_degree": qty(per_degree, "us")}])
        out = bench("machine_run", length=qty(0.6, "s"), before=[change("U1.D9", pulses(1472 + 40 * 10.31))])
        assert joint(out, "turn")["end"]["value"] == pytest.approx(end, abs=0.5)


def test_a_small_geared_stepper_makes_its_steps(bench: Bench) -> None:
    c = Circuit()
    add_component(c, "generic-dc-source", "PS1", params={"output_voltage": q("5 V")})
    add_component(c, "arduino-uno-r3", "U1")
    add_component(c, "uln2003a", "U2")
    add_component(c, "28byj-48-5v", "M1")
    nets = {"5V": "PS1.V+ M1.COM U2.COM", "GND": "PS1.V- U1.GND U2.E"}
    for n, coil in enumerate("ABCD", 1):
        nets |= {f"IN{n}": f"U1.D{7 + n} U2.{n}B", f"C{n}": f"U2.{n}C M1.{coil}"}
    wire(c, nets)
    bench.circuit(c)
    arm(bench, "stepper", "28byj-48-5v")
    on = [("D8",), ("D8", "D9"), ("D9",), ("D9", "D10"), ("D10",), ("D10", "D11"), ("D11",), ("D11", "D8")]

    def state(n: int) -> list[dict[str, Any]]:
        wanted = on[n % 8]
        return [
            change(f"U1.{p}", {"level": "high" if p in wanted else "low"}) for p in ("D8", "D9", "D10", "D11")
        ]

    moments = [{"at": qty(0.05 + 0.01 * n, "s"), "changes": state(n)} for n in range(1, 41)]
    out = bench("machine_run", length=qty(0.6, "s"), before=state(0), moments=moments)
    # 40 half steps of 5.625 degrees, through gears of 64:1.
    assert joint(out, "turn")["end"]["value"] == pytest.approx(40 * 5.625 / 64, abs=0.03)
    assert out["motors"][0]["lost_steps"] == 0
    assert any("28BYJ-48" in a and "inertia" in a for a in out["assumptions"])


def test_a_run_is_kept_to_watch_but_is_no_evidence(bench: Bench) -> None:
    bench.circuit(powered())
    lift(bench)
    run = bench("machine_run", length=qty(0.2, "s"), title="Up")["run"]
    assert run["kind"] == "cosim" and run["verdict"] is None and run["design_hash"] is None
    assert run["parameters"]["draft"] is True and "proves nothing" in run["assumptions"][0]
    kinds = [e.type for e in bench.store.events.read()]
    assert kinds.count("sim.started") == 1 and "sim.frame_batch" in kinds
    made = bench(
        "proposal_create", title="Concept", evidence_run_ids=[run["id"]],
        options=[{"id": "a", "title": "A"}, {"id": "b", "title": "B"}],
    )["proposal"]  # fmt: skip
    assert workflow.usable_runs(bench.store, bench.store.load_proposal(made["id"])) == []


def test_one_live_run_for_each_project_and_it_ends_alone(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    bench.circuit(powered())
    lift(bench)
    first = bench("machine_live_start")["session_id"]
    old = livecode._sessions[first]
    second = bench("machine_live_start")["session_id"]
    assert not old.is_alive() and old.live._process.poll() is not None
    monkeypatch.setattr(livecode, "LEFT_ALONE_S", 0.3)
    session = livecode._sessions[second]
    end = time.monotonic() + 5
    while session.is_alive():
        assert time.monotonic() < end
        time.sleep(0.05)
    assert session.live._process.poll() is not None
    assert "watching" in bench("machine_live_step", session_id=second)["ended"]


def test_an_unfinished_machine_says_what_is_missing(bench: Bench) -> None:
    with pytest.raises(ValidationFailed, match="assembly is empty"):
        bench("machine_run")
    lift(bench)
    with pytest.raises(ValidationFailed, match="M1 isn't in the circuit"):
        bench("machine_run")
    bench.circuit(powered())
    with pytest.raises(ValidationFailed, match="outside its limits"):
        bench("machine_run", start_positions={"turn": qty(-1, "rad")})
    with pytest.raises(NotFound, match="no joint 'lift' that moves by itself"):
        bench("machine_run", start_positions={"lift": qty(1, "mm")})


HOLDS_ANGLE = """
#include <Wire.h>
const int UP = 5, DOWN = 6;
int angle() {  // of the AS5600, 0 to 4095 for a turn
  Wire.beginTransmission(0x36); Wire.write(0x0E); Wire.endTransmission(false);
  Wire.requestFrom(0x36, 2);
  int high = Wire.read();
  return high << 8 | Wire.read();
}
void setup() { Wire.begin(); Serial.begin(115200); pinMode(UP, OUTPUT); pinMode(DOWN, OUTPUT); }
void loop() {
  int wanted = 512 + analogRead(A0);
  int left = wanted - angle();
  digitalWrite(UP, left > -6); digitalWrite(DOWN, left < 6);  // both: brake
  static unsigned long told = 0;
  if (millis() - told > 100) { told = millis(); Serial.println(left); }
}
"""


@needs_compiler
def test_code_holds_an_angle_that_it_measures(bench: Bench) -> None:
    """The way back: the AS5600 sits on the joint, and a knob that a person turns says where to go."""
    c = Circuit()
    add_component(c, "generic-dc-source", "PS1", params={"output_voltage": q("5 V")})
    add_component(c, "generic-dc-source", "PS2", params={"output_voltage": q("3.3 V")})
    add_component(c, "arduino-uno-r3", "U1")
    add_component(c, "pololu-drv8833-carrier", "U2")
    add_component(c, "as5600", "U3")
    add_component(c, "resistor-generic", "R1", q("4.7 kohm"))
    add_component(c, "resistor-generic", "R2", q("4.7 kohm"))
    add_component(c, "potentiometer-generic", "RV1", q("10 kohm"))
    add_component(c, "pololu-994", "M1")
    nets = {
        "5V": "PS1.V+ U1.5V U2.VIN RV1.2",
        "3V3": "PS2.V+ U3.VDD5V U3.VDD3V3 R1.1 R2.1", "GND": "PS1.V- PS2.V- U1.GND U2.GND U3.GND RV1.1",
        "UP": "U1.D5 U2.AIN1", "DOWN": "U1.D6 U2.AIN2", "MA": "U2.AOUT1 M1.M1", "MB": "U2.AOUT2 M1.M2",
        "SDA": "U1.A4 U3.SDA R1.2", "SCL": "U1.A5 U3.SCL R2.2", "KNOB": "U1.A0 RV1.W",
    }  # fmt: skip
    wire(c, nets)
    bench.circuit(c)
    arm(bench, "dc_brushed", "pololu-994")
    bench("firmware_set", ref="U1", code=HOLDS_ANGLE)
    bench(
        "machine_link", links=[{"kind": "angle", "ref": "U3", "joint_id": "turn", "at_home": qty(45, "deg")}]
    )
    turned = [{"at": qty(0.8, "s"), "changes": [change("RV1.position", 1.0)]}]
    out = bench("machine_run", length=qty(1.6, "s"), before=[change("RV1.position", 0.5)], moments=turned)
    assert out["parts"][0]["answered"], out["parts"]
    places = [p["value"] for p in joint(out, "turn")["positions"]]
    # 45 degrees at home is 512 of 4096, so the knob asks for 0 to 90 degrees.
    assert places[9] == pytest.approx(45, abs=2) and places[-1] == pytest.approx(90, abs=2)
    assert not out["problems"]
