"""Motors that turn shafts while the circuit runs, against what can be worked out by hand."""

from math import exp, pi
from typing import Any

import pytest
from forge_core.errors import ValidationFailed
from forge_core.schemas import Circuit
from forge_core.units import q
from forge_electronics._shafts import Shafts
from forge_electronics.circuit import add_component
from forge_electronics.live import LiveCircuit, ShaftMotor
from forge_electronics.reference import wire
from forge_parts import get_part

FREE = 1e9


def powered(motor: str, volts: float = 6, **params: Any) -> Circuit:
    c = Circuit()
    add_component(c, "generic-dc-source", "PS1", params={"output_voltage": q(volts, "V")})
    add_component(c, motor, "M1", params=params)
    wire(c, {"IN": "PS1.V+ M1.M1", "GND": "PS1.V- M1.M2"})
    return c


def joint(
    inertia: float = 1e-4, load: float = 0, friction: float = 0, damping: float = 0, high: float = FREE
):
    return {
        "mass": [[inertia]], "damping": [[damping]], "load": [load], "friction": [friction], "low": [-FREE],
        "high": [high],
    }  # fmt: skip


def run(live: LiveCircuit, until: float, frozen: dict[str, Any]) -> None:
    while live.t < until - 1e-9:
        live.step(round(min(live.t + 0.0025, until), 9), [], frozen, calm=True)


def param(motor: str, name: str, unit: str) -> float:
    value: Any = get_part(motor).params[name]
    return value.m_as(unit)


@pytest.mark.parametrize("motor", ["pololu-1101", "pololu-994", "pololu-998"])
def test_free_speed_and_stall_are_those_of_the_datasheet(motor: str) -> None:
    alone = joint(param(motor, "rotor_inertia", "kg*m^2"))  # nothing but the light rotor: the hardest case
    with LiveCircuit(powered(motor), {}, [], [ShaftMotor("M1", 0)], [0.0], alone) as live:
        run(live, 0.3, alone)
        assert live.shafts.v[0] == pytest.approx(param(motor, "no_load_speed", "rad/s"), rel=2e-3)
        assert live.last["I(M1)"] == pytest.approx(param(motor, "no_load_current", "A"), rel=5e-3)
    held = joint(high=0.0)
    with LiveCircuit(powered(motor), {}, [], [ShaftMotor("M1", 0)], [0.0], held) as live:
        run(live, 0.05, held)
        amps = live.last["I(M1)"]
        assert amps == pytest.approx(param(motor, "stall_current", "A"), rel=5e-3) and live.shafts.x == [0.0]
        # The published stall torque is what is left after the gears and the friction.
        loss = param(motor, "torque_constant", "N*m/A") / param(motor, "back_emf_constant", "V*s/rad")
        out = live.shafts.torque[0] * loss - param(motor, "friction_torque", "N*m")
        assert out == pytest.approx(param(motor, "stall_torque", "N*m"), rel=0.01)


def test_it_speeds_up_as_the_formula_says() -> None:
    """With a heavy flywheel the winding is fast, so the speed rises as 1 - exp(-t/T), T = J R / (Ke Kt)."""
    motor, inertia = "pololu-1101", 5e-4
    ke, kt = param(motor, "back_emf_constant", "V*s/rad"), param(motor, "torque_constant", "N*m/A")
    wait = inertia * (param(motor, "winding_resistance", "ohm") + 0.01) / (ke * kt)
    wheel = joint(inertia)
    with LiveCircuit(powered(motor), {}, [], [ShaftMotor("M1", 0)], [0.0], wheel) as live:
        run(live, wait, wheel)
        first = live.shafts.v[0]
        run(live, 12 * wait, wheel)
        assert first / live.shafts.v[0] == pytest.approx(1 - exp(-1), abs=0.01)


@pytest.mark.parametrize(("ratio", "efficiency"), [(1, 1), (3, 1), (3, 0.8)])
def test_a_gear_and_a_load(ratio: float, efficiency: float) -> None:
    """Steady speed and current from the motor's own equations, with a constant torque on the joint."""
    motor, load = "pololu-1101", 0.05
    ke, kt = param(motor, "back_emf_constant", "V*s/rad"), param(motor, "torque_constant", "N*m/A")
    amps = (load / ratio / efficiency + param(motor, "friction_torque", "N*m")) / kt
    speed = (6 - amps * (param(motor, "winding_resistance", "ohm") + 0.01)) / ke / ratio
    arm = joint(1e-4 * ratio**2, load)
    with LiveCircuit(powered(motor), {}, [], [ShaftMotor("M1", 0, ratio, efficiency)], [0.0], arm) as live:
        run(live, 0.5, arm)
        assert live.shafts.v[0] == pytest.approx(speed, rel=2e-3)
        assert live.last["I(M1)"] == pytest.approx(amps, rel=5e-3)


def test_no_energy_appears_or_vanishes() -> None:
    """What the circuit gives is lifted, kept as motion, or lost to friction and the end stop."""
    inertia, load, friction, damping = 2e-4, 0.03, 0.01, 1e-4
    lift = joint(inertia, load, friction, damping, high=5.0)
    with LiveCircuit(powered("pololu-1101"), {}, [], [ShaftMotor("M1", 0, 2)], [0.0], lift) as live:
        for until in (0.1, 0.3, 1.0):  # speeding up, nearly steady, against the end stop
            run(live, until, lift)
            s = live.shafts
            kept = inertia * s.v[0] ** 2 / 2 + load * s.x[0]
            assert s.electric[0] == pytest.approx(kept + s.rubbed + s.stopped, rel=2e-3)
        assert s.x == [5.0] and s.v == [0.0]
        assert s.stopped > 0.9 * inertia * 9**2 / 2


def test_a_turned_motor_brakes_and_never_makes_energy() -> None:
    """A load turns a motor whose ends are joined, until friction, gears and winding take all of it."""
    motor, push = "pololu-1101", 0.08
    c = powered(motor, 0)
    turned = joint(1e-4, -push)
    ke, kt = param(motor, "back_emf_constant", "V*s/rad"), param(motor, "torque_constant", "N*m/A")
    left = push - param(motor, "friction_torque", "N*m")
    speed = left * (kt / ke) / ke * (param(motor, "winding_resistance", "ohm") + 0.01) / ke
    with LiveCircuit(c, {}, [], [ShaftMotor("M1", 0)], [0.0], turned) as live:
        run(live, 0.5, turned)
        s = live.shafts
        assert s.v[0] == pytest.approx(speed, rel=5e-3) and live.last["I(M1)"] < 0
        work = push * s.x[0]
        assert -s.electric[0] < work  # what comes back into the circuit
        assert work + s.electric[0] == pytest.approx(s.rubbed + 1e-4 * s.v[0] ** 2 / 2, rel=2e-3)


def test_friction_holds_a_small_load_without_power() -> None:
    small = joint(1e-4, 0.01)
    with LiveCircuit(powered("pololu-1101", 0), {}, [], [ShaftMotor("M1", 0)], [0.2], small) as live:
        run(live, 0.5, small)
        assert live.shafts.x == [0.2] and live.shafts.v == [0.0]


def test_two_joints_that_feel_each_other() -> None:
    """Without forces from outside, the angular momentum that the motor gives is in both of them."""
    frozen = {
        "mass": [[3e-4, 1e-4], [1e-4, 2e-4]], "damping": [[0, 0], [0, 0]], "load": [0, 0], "friction": [0, 0],
        "low": [-FREE, -FREE], "high": [FREE, FREE],
    }  # fmt: skip
    with LiveCircuit(powered("pololu-1101"), {}, [], [ShaftMotor("M1", 0)], [0.0, 0.0], frozen) as live:
        run(live, 0.2, frozen)
        a, b = live.shafts.v
        assert a > 10 and 1e-4 * a + 2e-4 * b == pytest.approx(0, abs=1e-9)


def stepper(motor: str = "stepperonline-17hs19-2004s1") -> Circuit:
    c = Circuit()
    add_component(c, "generic-dc-source", "PS1", params={"output_voltage": q("12 V")})
    add_component(c, "arduino-uno-r3", "U1")
    add_component(c, "pololu-a4988-carrier", "U2", params={"current_limit": q("1 A")})
    add_component(c, motor, "M1")
    wire(
        c,
        {
            "12V": "PS1.V+ U2.VMOT", "5V": "U1.5V U2.VDD U2.RESET U2.SLEEP",
            "GND": "PS1.V- U1.GND U2.GND U2.ENABLE U2.MS1 U2.MS2 U2.MS3",
            "STEP": "U1.D3 U2.STEP", "DIR": "U1.D4 U2.DIR",
            "A1": "U2.1A M1.A+", "A2": "U2.1B M1.A-", "B1": "U2.2A M1.B+", "B2": "U2.2B M1.B-",
        },
    )  # fmt: skip
    return c


@pytest.mark.parametrize(("load", "follows"), [(0.05, True), (0.3, False)])
def test_a_stepper_follows_its_steps_until_the_load_is_too_large(load: float, follows: bool) -> None:
    """At 1 A it can hold 0.59 N*m / (sqrt(2) * 2 A) * 1 A = 0.21 N*m. A load of 0.05 N*m turns it back by
    asin(0.05 / 0.21) of its electrical cycle, which is 0.15 steps."""
    arm = joint(2e-5, load, damping=5e-3)
    arm["low"] = [-0.5]
    with LiveCircuit(stepper(), {}, [("U1", "D3"), ("U1", "D4")], [ShaftMotor("M1", 0)], [0.0], arm) as live:
        edges = live.pin_edges(0, "U1", "D4", "high") + live.pin_edges(0, "U1", "D3", "low")
        live.step(0.05, edges, arm)
        for _ in range(20):
            at = live.t + 1e-6
            edges = live.pin_edges(at, "U1", "D3", "high") + live.pin_edges(at + 2e-3, "U1", "D3", "low")
            live.step(round(live.t + 5e-3, 6), edges, arm)
        run(live, 0.4, arm)
        angle, step = live.shafts.x[0], 1.8 * pi / 180
        if follows:
            assert angle == pytest.approx(19.85 * step, abs=0.02 * step) and live.shafts.slipped == [0]
        else:
            assert angle < 10 * step and live.shafts.slipped != [0]


def test_parts_that_cannot_turn_a_joint_say_so() -> None:
    c = powered("pololu-1101")
    with pytest.raises(ValidationFailed, match="PS1"):
        LiveCircuit(c, {}, [], [ShaftMotor("PS1", 0)], [0.0], joint())


def test_a_joint_that_starts_on_its_stop_and_one_that_runs_into_it() -> None:
    held = joint(load=-0.05, high=0.0)  # pushed against it from the first moment
    with LiveCircuit(powered("pololu-994"), {}, [], [ShaftMotor("M1", 0)], [0.0], held) as live:
        run(live, 0.02, held)
        assert live.shafts.x == [0.0] and not live.shafts.hits
    ahead = joint(1e-6, high=20.0)
    with LiveCircuit(powered("pololu-994"), {}, [], [ShaftMotor("M1", 0)], [0.0], ahead) as live:
        hits = []
        while live.t < 2.5:
            run(live, live.t + 0.0025, ahead)
            hits += live.shafts.hits
        full = param("pololu-994", "no_load_speed", "rad/s")
        assert len(hits) == 1 and hits[0][2] == pytest.approx(full, rel=5e-3)


STALL, FREE_SPEED = 0.9218, 6.161  # MG996R at 4.8 V, in N*m and rad/s


def servo(to: float, volts: float = 5, load: float = 0, friction: float = 0, inertia: float = 1e-5) -> Any:
    """The shaft of a servo alone, without ngspice: its highest speed and where it is after a second."""
    job = {
        "kind": "servo", "joint": 0, "ratio": 1.0, "efficiency": 1.0, "stall": STALL, "speed": FREE_SPEED,
        "volts": 4.8, "pulses": [1e-3, 2e-3], "angles": [-to, to], "signal": "s", "plus": "p", "minus": "m",
        "load": "l", "sources": ["l"],
    }  # fmt: skip
    shafts = Shafts({"x": [0.0], "motors": [job], "frozen": joint(inertia, load, friction)})
    pins, top = {"s": 0.0, "p": volts, "m": 0.0}, 0.0
    for n in range(1, 5001):
        shafts.motors[0].width = 2e-3
        shafts.motors[0].heard = n * 2e-4
        shafts.go(n * 2e-4, pins, pins)
        top = max(top, abs(shafts.v[0]))
    return top, shafts.x[0]


@pytest.mark.parametrize("load", [-0.2, -0.05, 0, 0.05, 0.5])
@pytest.mark.parametrize("inertia", [1e-6, 1e-4, 1e-3])
def test_a_servo_is_as_fast_as_its_load_allows(load: float, inertia: float) -> None:
    """Speed falls with the torque along one straight line. A load that pulls the same way, such as a camera
    that tips over, makes it faster than its datasheet says, but never more than along this line."""
    top, end = servo(1.5, load=load, inertia=inertia)
    assert top == pytest.approx(FREE_SPEED * (1 - load / STALL), rel=0.02)
    assert end == pytest.approx(1.5, abs=2e-3)


@pytest.mark.parametrize("to", [0.02, 1.0, -1.0])
def test_a_servo_arrives_also_against_friction(to: float) -> None:
    assert servo(to, friction=0.01)[1] == pytest.approx(to, abs=2.5e-3)


def test_a_servo_with_less_voltage_is_slower_and_without_it_limp() -> None:
    assert servo(1.0, volts=2.4)[0] == pytest.approx(FREE_SPEED / 2, rel=0.01)
    assert servo(1.0, volts=0) == (0.0, 0.0)


def test_a_hand_pushes_a_joint_without_a_motor() -> None:
    shafts = Shafts({"x": [0.0], "motors": [], "frozen": joint(0.08, friction=0.2)})
    push = joint(0.08, friction=0.2) | {"hands": [[0, 0.1, 0.3, 20.0]]}
    pushed = []
    for n in range(1, 1001):
        shafts.frozen(push)
        shafts.go(n * 1e-3, {}, {})
        pushed.append(shafts.v[0])
    assert max(pushed) == pytest.approx(0.3, rel=1e-3) and shafts.x[0] == pytest.approx(0.1, abs=1e-4)
    shafts.frozen(joint(0.08, friction=0.2) | {"hands": [[0, 0.5, 0.3, 0.1]]})
    shafts.go(1.1, {}, {})
    assert shafts.x[0] == pytest.approx(0.1, abs=1e-4)  # weaker than the friction
