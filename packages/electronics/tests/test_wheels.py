"""A small car on two driven wheels and a sliding ball, against what can be worked out by hand."""

import time
from math import cos, degrees, hypot, pi, sin
from typing import Any

import pytest
from forge_core.schemas import Circuit
from forge_core.units import q
from forge_electronics.circuit import add_component
from forge_electronics.live import LiveCircuit, ShaftMotor
from forge_electronics.reference import wire
from forge_parts import get_part

RADIUS, HALF = 0.03, 0.06  # m: of the wheels, and from the middle to each of them
MASS, INERTIA, HEIGHT = 0.4, 6e-4, 0.03
WHEEL = 2e-5  # kg*m^2, with the rotor
MOTOR = "pololu-1101"


def param(name: str, unit: str) -> float:
    value: Any = get_part(MOTOR).params[name]
    return value.m_as(unit)


def powered(left: float, right: float) -> Circuit:
    c = Circuit()
    for side, volts in (("1", left), ("2", right)):
        add_component(c, "generic-dc-source", f"PS{side}", params={"output_voltage": q(volts, "V")})
        add_component(c, MOTOR, f"M{side}")
    wire(c, {"A": "PS1.V+ M1.M1", "B": "PS2.V+ M2.M1", "GND": "PS1.V- M1.M2 PS2.V- M2.M2"})
    return c


def standing(
    grip: float = 0.8, centre: float = -0.01, bumps: Any = (), height: float = HEIGHT
) -> dict[str, Any]:
    return {
        "mass": [[WHEEL, 0], [0, WHEEL]], "damping": [[0, 0], [0, 0]], "load": [0, 0], "friction": [0, 0],
        "low": [-1e9, -1e9], "high": [1e9, 1e9],
        "body": {
            "mass": MASS, "inertia": INERTIA, "centre": [centre, 0, height], "bumps": list(bumps),
            "points": [
                {"at": [0, HALF], "along": [1, 0], "joint": 0, "roll": RADIUS, "friction": grip},
                {"at": [0, -HALF], "along": [1, 0], "joint": 1, "roll": RADIUS, "friction": grip},
                {"at": [-0.08, 0], "along": [1, 0], "joint": -1, "roll": 0.0, "friction": 0.0},
            ],
        },
    }  # fmt: skip


class Car:
    def __init__(self, left: float, right: float, frozen: dict[str, Any], at: Any = (0.0, 0.0, 0.0)) -> None:
        motors = [ShaftMotor("M1", 0), ShaftMotor("M2", 1)]
        self.live = LiveCircuit(powered(left, right), {}, [], motors, [0.0, 0.0], frozen, at)
        self.frozen = frozen
        self.path: list[list[float]] = []

    def __enter__(self) -> "Car":
        return self

    def __exit__(self, *_: object) -> None:
        self.live.close()

    def go(self, until: float) -> dict[str, Any]:
        while self.live.t < until - 1e-9:
            self.live.step(round(min(self.live.t + 0.0025, until), 9), [], self.frozen, calm=True)
            assert self.live.shafts.body
            self.path.append(self.live.shafts.body["at"])
        assert self.live.shafts.body
        return self.live.shafts.body


def holding() -> dict[str, Any]:
    """Wheels that never slip. A real car with such a grip would lift its front, so its weight is low."""
    return standing(grip=20, height=0)


def test_it_drives_as_far_as_its_wheels_turn() -> None:
    with Car(6, 6, holding()) as car:
        body = car.go(1.5)
        fastest = param("no_load_speed", "rad/s") * RADIUS
        assert body["speed"][0] == pytest.approx(fastest, rel=5e-3)
        x, y, turn = body["at"]
        assert [x / RADIUS] * 2 == pytest.approx(car.live.shafts.x, rel=1e-4)
        assert abs(y) < 1e-6 and abs(turn) < 1e-6 and max(body["slid"][:2]) < 1e-4


def test_the_motors_feel_the_mass_of_the_car() -> None:
    with Car(6, 6, holding()) as car:
        # Speed rises along an exponential whose time follows from the winding and all that has to move.
        ke, kt = param("back_emf_constant", "V*s/rad"), param("torque_constant", "N*m/A")
        moved = 2 * WHEEL + MASS * RADIUS**2
        slow = moved / 2 * param("winding_resistance", "ohm") / (ke * kt)
        body = car.go(slow)
        fastest = param("no_load_speed", "rad/s") * RADIUS
        assert body["speed"][0] == pytest.approx(fastest * (1 - 1 / 2.71828), rel=0.02)


def test_two_speeds_make_a_circle() -> None:
    with Car(6, 3, standing()) as car:
        car.go(1.0)
        a, b = car.live.shafts.v
        body = car.go(1.5)
        radius = HALF * (a + b) / (b - a)  # to the left if positive
        assert radius < 0
        assert body["speed"][0] / body["speed"][2] == pytest.approx(radius, rel=2e-3)
        # Three places on the way lie on a circle with this radius.
        (ax, ay, _), (bx, by, _), (cx, cy, _) = (car.path[n] for n in (-200, -120, -1))
        area = abs((bx - ax) * (cy - ay) - (cx - ax) * (by - ay)) / 2
        sides = hypot(bx - ax, by - ay) * hypot(cx - bx, cy - by) * hypot(ax - cx, ay - cy)
        assert sides / (4 * area) == pytest.approx(-radius, rel=5e-3)


def test_it_turns_on_the_spot() -> None:
    with Car(-6, 6, standing(grip=20, centre=0.0, height=0)) as car:
        body = car.go(1.0)
        x, y, turn = body["at"]
        assert hypot(x, y) < 1e-4
        assert turn == pytest.approx(RADIUS * car.live.shafts.x[1] / HALF, rel=1e-3)
        assert degrees(turn) > 360


def test_wheels_slip_on_ice_and_the_floor_gives_no_more_than_its_grip() -> None:
    grip = 0.05
    with Car(6, 6, standing(grip)) as car:
        body = car.go(0.4)
        # With the centre 10 mm behind the axle and the ball at 80 mm, 7/8 of the weight is on the wheels.
        # Speeding up moves m * a * height / 80 mm of it to the ball.
        g = 9.80665
        a = grip * g * 0.875 / (1 + grip * HEIGHT / 0.08)
        assert body["speed"][0] == pytest.approx(a * 0.4, rel=0.03)
        assert body["at"][0] == pytest.approx(a * 0.4**2 / 2, rel=0.05)
        rolled = car.live.shafts.x[0] * RADIUS
        assert body["slid"][0] == pytest.approx(rolled - body["at"][0], rel=0.02) and rolled > 0.2


@pytest.mark.parametrize("grip", [0.1, 0.3])
def test_it_stops_as_far_away_as_friction_says(grip: float) -> None:
    fast = 0.6
    still = standing(grip) | {"low": [0, 0], "high": [0, 0]}
    with Car(0, 0, still) as car:
        body: dict[str, Any] = still["body"]
        body["speed"] = [fast, 0, 0]  # pushed, with locked wheels
        car.go(0.0025)
        del body["speed"]
        end = car.go(1.5)
        # Braking moves weight from the ball to the wheels: grip * (7/8 g + a * height / 80 mm) = a
        a = grip * 9.80665 * 0.875 / (1 - grip * HEIGHT / 0.08)
        assert end["speed"] == pytest.approx([0, 0, 0], abs=1e-5)
        assert end["at"][0] == pytest.approx(fast**2 / 2 / a, rel=0.03)


def test_a_motor_that_is_too_weak_moves_nothing() -> None:
    volts = 0.9 * param("friction_torque", "N*m") / param("torque_constant", "N*m/A") * 3.75
    with Car(volts, volts, standing()) as car:
        body = car.go(0.5)
        assert abs(body["at"][0]) < 1e-6 and body["speed"][0] == pytest.approx(0, abs=1e-6)


def test_a_wall_stops_it_and_is_felt() -> None:
    ahead = {"at": [0.1, 0.0], "normal": [-1, 0], "thing": 3}
    frozen = standing(bumps=[ahead | {"gap": 0.1}])
    with Car(6, 6, frozen, (0.2, 0.1, pi / 6)) as car:
        hits: list[list[float]] = []
        while car.live.t < 1.0:
            x, y, _ = car.live.shafts.body["at"] if car.live.shafts.body else (0.2, 0.1, 0)
            gone = (x - 0.2) * cos(pi / 6) + (y - 0.1) * sin(pi / 6)
            frozen["body"]["bumps"] = [ahead | {"gap": 0.1 - gone}]
            hits += car.go(car.live.t + 0.0025)["hits"]
        body = car.live.shafts.body
        assert body
        gone = hypot(body["at"][0] - 0.2, body["at"][1] - 0.1)
        assert gone == pytest.approx(0.1, abs=2e-4) and abs(body["speed"][0]) < 1e-3
        assert len(hits) == 1 and hits[0][1] == 3 and 0.2 < hits[0][2] < 1
        # The motors are stronger than the grip, so the wheels go on turning.
        assert body["slips"][0] > 0.05


def test_it_tips_only_with_its_centre_outside_the_wheels() -> None:
    with Car(0, 0, standing(centre=-0.02)) as car:
        assert not car.go(0.01)["tips"]
    with Car(0, 0, standing(centre=0.01)) as car:
        assert car.go(0.01)["tips"]


def test_it_is_fast_enough() -> None:
    with Car(6, 5, standing()) as car:
        begun = time.monotonic()
        car.go(1.0)
        assert time.monotonic() - begun < 1.5
