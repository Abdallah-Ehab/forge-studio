"""A cross with four propellers in the air, against formulas."""

from math import exp, pi, sqrt
from typing import Any

import numpy as np
import pytest
from forge_core.schemas import Assembly, BoundingBox, Inertia, Joint, Part, PartInstance
from forge_core.units import QuantityVec3, q
from forge_parts import get_part
from forge_physics.flight import (
    SIDEWAYS,
    Feeler,
    G,
    MotorData,
    Rotor,
    Sky,
    hover,
    propeller_of,
    shares,
    strongest,
    tilt,
)
from forge_physics.live import LiveJoints

T1045 = propeller_of(get_part("tmotor-t1045"))
MOTOR = MotorData(0.01038, 0.253, 0.8)
ARM = 0.16  # m, along x and along y
SPIN = 6e-5
MASS = 1.0
PLACES = [(ARM, ARM), (-ARM, ARM), (-ARM, -ARM), (ARM, -ARM)]


def box(x: float, y: float, z: float) -> np.ndarray:
    return np.array([[a, b, c] for a in (-x / 2, x / 2) for b in (-y / 2, y / 2) for c in (0, z)], float)


def cross(wind: tuple[float, float] = (0, 0), feelers: tuple[Feeler, ...] = ()) -> Sky:
    def part(name: str, mass: float, own: float, size: tuple[float, float, float]) -> Part:
        x, y, z = size
        return Part(
            id=name, name=name, mass=q(mass, "kg"), center_of_mass=QuantityVec3.of(0, 0, z / 2, "mm"),
            inertia=Inertia(ixx=own, iyy=own, izz=2 * own),
            bounding_box=BoundingBox(
                min=QuantityVec3.of(-x / 2, -y / 2, 0, "mm"), max=QuantityVec3.of(x / 2, y / 2, z, "mm")
            ),
        )  # fmt: skip

    parts = {
        "frame": part("frame", MASS - 0.04, 5e-3, (100, 100, 60)),
        "blade": part("blade", 0.01, 1e-6, (254, 20, 8)),
    }
    instances, joints, rotors = [PartInstance(id="frame", part_id="frame")], [], []
    for n, (x, y) in enumerate(PLACES):
        name = f"blade{n}"
        spot = QuantityVec3.of(x, y, 0.06, "m")
        instances.append(PartInstance.model_validate(
            {"id": name, "part_id": "blade", "transform": {"translation": spot.model_dump()}}
        ))  # fmt: skip
        joints.append(
            Joint(id=f"spin{n}", kind="revolute", parent="frame", child=name, axis=[0, 0, 1], origin=spot)
        )
        rotors.append(
            Rotor(
                f"spin{n}",
                n,
                name,
                np.array([x, y, 0.06]),
                np.array([0, 0, 1.0]),
                "cw" if n % 2 else "ccw",
                T1045,
                SPIN,
            )
        )
    assembly = Assembly(instances=instances, joints=joints)
    mech = LiveJoints(assembly, parts).mech
    return Sky(
        assembly,
        mech,
        parts,
        {"frame": [box(100, 100, 60)], "blade": [box(254, 20, 8)]},
        rotors,
        feelers,
        wind,
    )


def spins(push: float | list[float]) -> list[float]:
    """Speeds for a push of each propeller, in N."""
    pushes = push if isinstance(push, list) else [push] * 4
    return [sqrt(p / T1045.push) * (-1 if n % 2 else 1) for n, p in enumerate(pushes)]


def fly(sky: Sky, speeds: list[float], seconds: float) -> None:
    for _ in range(round(seconds / 0.0025)):
        sky.on(speeds, 0.0025)


def test_it_stands_until_the_push_is_stronger_than_its_weight() -> None:
    sky = cross()
    sky._before = spins(0.24 * MASS * G)
    fly(sky, spins(0.24 * MASS * G), 0.5)
    assert abs(sky.height) < 1e-3 and tilt(sky.row()[3:]) < 0.1
    sky._before = spins(0.275 * MASS * G)
    fly(sky, spins(0.275 * MASS * G), 0.3)
    # A tenth of g upwards, and less the faster it climbs.
    late = T1045.slips_at * spins(0.275 * MASS * G)[0] / (1.1 * G)
    assert sky.height == pytest.approx(0.5 * 0.1 * G * 0.3**2 * (1 - 0.3 / (3 * late)), rel=0.03)


def test_climbing_ends_where_push_and_weight_meet_again() -> None:
    sky = cross()
    one = 0.4 * MASS * G
    speeds = spins(one)
    fly(sky, speeds, 6)
    speed = float(sky.data.qvel[2])
    # Its push falls evenly until 0 at slips_at x speed of the propeller, and the air brakes its top.
    left = 4 * one * (1 - speed / (T1045.slips_at * abs(speeds[0])))
    air = 0.5 * 1.2 * 1.2 * 0.01 * 2 * speed**2
    assert left - air == pytest.approx(MASS * G, rel=0.05) and speed > 3


def test_propellers_of_one_kind_turn_it_round() -> None:
    """Without the others, nothing balances what the air does to them."""
    sky = cross()
    sky.data.qpos[2] += 1
    sky._home = sky.data.qpos.copy()
    speeds = spins([0.5 * MASS * G, 0.0, 0.5 * MASS * G, 0.0])
    sky._before = speeds
    fly(sky, speeds, 0.2)
    twist = 2 * T1045.drag * speeds[0] ** 2
    around = 1e-2 + 4 * (2e-6 + 0.01 * 2 * ARM**2)
    # Turning round moves the propellers sideways through the air, which brakes a little.
    brake = SIDEWAYS * MASS * G * 2 * ARM**2 / around
    assert float(sky.data.qvel[5]) == pytest.approx(
        -twist / around * (1 - exp(-brake * 0.2)) / brake, rel=0.03
    )
    # Speeding up a propeller turns it as well.
    sky = cross()
    sky.data.qpos[2] += 1
    sky.on([100, 0, 0, 0], 0.0025)
    assert float(sky.data.qvel[5]) == pytest.approx(-SPIN * 100 / around, rel=0.03)


def test_more_push_on_one_side_leans_it_the_other_way() -> None:
    sky = cross()
    sky.data.qpos[2] += 1
    base, more = 0.25 * MASS * G, 0.02
    speeds = spins([base + more, base + more, base - more, base - more])  # those at +y push more
    sky._before = speeds
    fly(sky, speeds, 0.1)
    w, x, y, z = sky.row()[3:]
    assert x > 0.004 and abs(y) < 0.1 * x and abs(z) < 0.1 * x and w > 0  # it rolls about +x
    around = 5e-3 + 4 * (1e-6 + 0.01 * ARM**2)
    # The side that rises pushes less and the one that sinks more, which brakes the turning.
    brake = 4 * base * ARM**2 / (T1045.slips_at * abs(speeds[0]))
    fast = 4 * more * ARM / brake * (1 - exp(-brake / around * 0.1))
    assert float(sky.data.qvel[3]) == pytest.approx(fast, rel=0.03)


def test_a_motion_sensor_feels_gravity_leaning_and_turning() -> None:
    way = np.array([[0.0, 1, 0], [-1, 0, 0], [0, 0, 1]])  # its x looks along -y
    straight = Feeler("U1", np.zeros(3), np.eye(3))
    sky = cross(feelers=(straight, Feeler("U2", np.zeros(3), way)))
    fly(sky, [0.0] * 4, 0.3)
    assert sky.felt[0].acceleration == pytest.approx([0, 0, 1], abs=5e-3)
    sky.data.qpos[2] += 5
    fly(sky, [0.0] * 4, 0.1)
    assert np.abs(sky.felt[0].acceleration).max() < 0.02  # falling freely, it feels nothing
    sky.data.qvel[3:6] = [1.0, 0, 0]
    sky.on([0.0] * 4, 0.0025)
    assert sky.felt[0].turning == pytest.approx([1, 0, 0], abs=0.02)
    assert sky.felt[1].turning == pytest.approx([0, 1, 0], abs=0.02)


def test_a_hard_landing_and_a_propeller_that_hits_the_floor() -> None:
    sky = cross()
    sky.data.qpos[2] += 0.5
    fly(sky, [0.0] * 4, 0.6)
    assert not sky.broken and sky.strikes[0].speed == pytest.approx(sqrt(2 * G * 0.5), rel=0.05)
    sky.data.qpos[2], sky.data.qpos[3:] = 1.0, [0, 1, 0, 0]  # upside down
    fly(sky, spins(0.5), 1.0)
    assert sky.broken and any(s.propeller for s in sky.strikes)
    assert 0.0 in sky.pushes
    sky.restart()
    assert not sky.broken and sky.height == 0


def test_the_wind_carries_it_away() -> None:
    sky = cross(wind=(5, 0))
    sky.data.qpos[2] += 1
    speeds = spins(0.25 * MASS * G)
    sky._before = speeds
    fly(sky, speeds, 0.02)  # soon it leans as well
    middle = (0.96 * 0.03 + 0.04 * 0.064) / MASS
    speed = float(sky.data.qvel[0] + sky.data.qvel[4] * middle)
    frame, blades = 0.5 * 1.2 * 1.2 * 0.1 * 0.06 * 25, SIDEWAYS * MASS * G * 5
    assert speed == pytest.approx((frame + blades) / MASS * 0.02, rel=0.03)


def test_it_measures_the_height_also_when_it_leans() -> None:
    sky = cross()
    sky.data.qpos[2] += 1
    import mujoco

    mj: Any = mujoco

    down = np.array([0, 0, -1.0])
    mj.mj_forward(sky.model, sky.data)
    assert sky.distance(np.zeros(3), down) == pytest.approx(1, abs=1e-6)
    sky.data.qpos[3:] = [np.cos(pi / 12), np.sin(pi / 12), 0, 0]
    mj.mj_forward(sky.model, sky.data)
    assert sky.distance(np.zeros(3), down) == pytest.approx(1 / np.cos(pi / 6), rel=1e-6)
    assert sky.distance(np.zeros(3), -down) == np.inf


def test_what_a_motor_needs_is_near_the_makers_table() -> None:
    """AIR2216II KV920 with T1045 at 16 V: 40 % gives 309 g with 2.29 A, 100 % gives 1332 g with 16.37 A."""
    needed = hover(MOTOR, T1045, 0.309 * G, 16)
    assert needed.throttle == pytest.approx(0.40, abs=0.015) and needed.current == pytest.approx(
        2.29, rel=0.15
    )
    push, amps = strongest(MOTOR, T1045, 16)
    assert push / G == pytest.approx(1.332, rel=0.07) and amps == pytest.approx(16.37, rel=0.21)
    assert hover(MOTOR, T1045, push, 16).throttle == pytest.approx(1)
    assert strongest(MOTOR, T1045, 0.0) == (0.0, 0.8)


def test_how_the_propellers_share_the_weight() -> None:
    turning = [-1, 1, -1, 1]
    assert shares(PLACES, turning, 8.0) == pytest.approx([2] * 4)
    moved = [(x - 0.02, y) for x, y in PLACES]  # its middle is further back, so the back has to push more
    found: Any = shares([(x + 0.04, y) for x, y in moved], turning, 8.0)
    assert found[0] < 2 < found[1]
    assert shares(PLACES, [1, 1, 1, 1], 8.0) is None  # it would spin round
    assert shares(PLACES[:2], turning[:2], 8.0) is None  # two of them can't hold it level
    assert shares([(x + 0.5, y) for x, y in PLACES], turning, 8.0) is None
