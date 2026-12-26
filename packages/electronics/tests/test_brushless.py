"""A brushless motor with its speed controller and a propeller, against the table that the maker measured."""

from math import pi
from typing import Any

import pytest
from forge_core.errors import ValidationFailed
from forge_core.schemas import Circuit
from forge_core.units import q
from forge_electronics.circuit import add_component
from forge_electronics.live import LiveCircuit, ShaftMotor, esc_wires
from forge_electronics.reference import wire
from forge_parts import get_part

MAKER = {40: (309, 2.29, 4855), 50: (447, 3.60, 5780), 60: (628, 5.61, 6800), 80: (993, 10.59, 8468)}
"""Throttle in percent: thrust in g, current in A and rpm, at 16 V with the T1045 (store.tmotor.com)."""
INERTIA = 8e-5
WIRES = ("U", "V", "W")
HELD: dict[str, Any] = {
    "mass": [[INERTIA]], "damping": [[0.0]], "load": [0.0], "friction": [0.0], "low": [-1e9], "high": [1e9],
}  # fmt: skip


def powered(volts: float = 16, wires: tuple[str, ...] = WIRES) -> Circuit:
    c = Circuit()
    add_component(c, "arduino-uno-r3", "U1")
    add_component(
        c, "lipo-3s-2200", "BT1",
        params={"output_voltage": q(volts, "V"), "internal_resistance": q(0.1, "mohm")},
    )  # fmt: skip
    add_component(c, "tmotor-air-20a", "U2")
    add_component(c, "tmotor-air2216ii-kv920", "M1")
    nets = {f"W{a}": f"U2.{a} M1.{b}" for a, b in zip("ABC", wires, strict=True)}
    wire(c, {"BAT": "BT1.V+ U2.BAT+", "GND": "BT1.V- U2.BAT- U2.GND U1.GND", "S": "U1.D4 U2.SIG"} | nets)
    return c


def constant(name: str) -> float:
    prop: Any = get_part("tmotor-t1045").params
    wide = prop["diameter"].m_as("m")
    power = 4 if name == "thrust_coefficient" else 5
    return prop[name] * 1.2 * wide**power / (2 * pi) ** 2


def turn(live: LiveCircuit, until: float, pulse: float, every: float = 0.004) -> None:
    """Pulses for the speed controller, while the propeller pushes against the air."""
    drag = constant("torque_coefficient")
    while live.t < until - 1e-9:
        t, w = live.t, live.shafts.v[0] if live.shafts.v else 0.0
        end = round(t + 0.002, 9)
        frozen = {
            **HELD, "damping": [[2 * drag * abs(w)]], "load": [-drag * w * abs(w)],
        }  # fmt: skip
        edges = []
        n = round(t / every)
        if pulse and abs(n * every - t) < 1e-6:
            edges += live.pin_edges(t + 1e-6, "U1", "D4", "high")
        if pulse and abs(n * every + pulse - t) < 0.002 and n * every + pulse >= t:
            edges += live.pin_edges(n * every + pulse, "U1", "D4", "low")
        elif pulse and t <= (n - 1) * every + pulse < end:
            edges += live.pin_edges((n - 1) * every + pulse, "U1", "D4", "low")
        live.step(end, edges, frozen)


def begin(c: Circuit) -> LiveCircuit:
    motor = ShaftMotor("M1", 0, esc=esc_wires(c, "M1")[0])
    return LiveCircuit(c, {}, [("U1", "D4")], [motor], [0.0], HELD)


@pytest.mark.parametrize("throttle", list(MAKER))
def test_it_pushes_and_draws_what_the_maker_measured(throttle: int) -> None:
    with begin(powered()) as live:
        turn(live, 1.1, 0.001)
        assert live.shafts.armed == [True] and live.shafts.v == [0.0]
        turn(live, 1.8, 0.001 + throttle / 1e5)
        w, amps = live.shafts.v[0], -live.last["I(BT1)"]
    grams, amperes, rpm = MAKER[throttle]
    assert w * 30 / pi == pytest.approx(rpm, rel=0.04)
    assert constant("thrust_coefficient") * w * w / 9.80665e-3 == pytest.approx(grams, rel=0.05)
    assert abs(amps) == pytest.approx(amperes, rel=0.16)


def test_it_waits_for_no_throttle_first_and_stops_without_pulses() -> None:
    with begin(powered(11.1)) as live:
        turn(live, 0.5, 0.0015)
        assert live.shafts.v == [0.0] and live.shafts.armed == [False]
        turn(live, 1.6, 0.001)
        turn(live, 1.9, 0.0015)
        fast = live.shafts.v[0]
        assert fast > 300
        turn(live, 2.2, 0)
        assert live.shafts.throttle == [0.0] and 0 < live.shafts.v[0] < 0.9 * fast  # it runs out by itself


@pytest.mark.parametrize(
    ("wires", "way"), [(("V", "W", "U"), 1), (("V", "U", "W"), -1), (("U", "W", "V"), -1)]
)
def test_two_swapped_wires_turn_it_round(wires: tuple[str, ...], way: int) -> None:
    with begin(powered(11.1, tuple(wires))) as live:
        turn(live, 1.1, 0.001)
        turn(live, 1.4, 0.0015)
        assert live.shafts.v[0] * way > 300
        assert live.last["I(BT1)"] < -0.5 or live.last["I(BT1)"] > 0.5


def test_wires_that_lead_nowhere() -> None:
    c = powered()
    c.nets = [n for n in c.nets if n.name != "WC"]
    with pytest.raises(ValidationFailed, match="all three wires"):
        esc_wires(c, "M1")
    c.nets = [n for n in c.nets if not n.name.startswith("W")]
    with pytest.raises(ValidationFailed, match="speed controller"):
        esc_wires(c, "M1")
