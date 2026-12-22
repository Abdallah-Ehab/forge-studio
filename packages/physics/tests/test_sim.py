# pyright: reportAttributeAccessIssue=false
"""MJCF generation and scenarios, checked against hand calculations."""

import time as clock
from math import asin, cos, degrees, pi, radians
from pathlib import Path
from typing import Any

import mujoco
import numpy as np
import pytest
from forge_core.errors import NotFound, ValidationFailed
from forge_core.schemas import (
    Actuator,
    Assembly,
    Inertia,
    Joint,
    JointLimits,
    Load,
    Part,
    PartInstance,
    TorqueSpeedPoint,
    Transform,
)
from forge_core.units import Quantity, QuantityVec3, q
from forge_parts import get_part
from forge_physics.mjcf import GRAVITY, build_model
from forge_physics.scenario import (
    Dynamics,
    Move,
    Scenario,
    ScenarioResult,
    SpeedGoal,
    _Judge,
    _legs,
    _plan,
    run_scenario,
)

GOLDEN = Path(__file__).parent / "golden"
ARM_TORQUE = GRAVITY * (0.3 * 0.12 + 0.1 * 0.06)  # N*m at horizontal


def part(id: str, mass: float, com: tuple[float, float, float], inertia: float = 1e-5) -> Part:
    return Part(
        id=id,
        name=id,
        mass=q(mass, "kg"),
        center_of_mass=QuantityVec3.of(*com, "mm"),
        inertia=Inertia(ixx=inertia, iyy=inertia, izz=inertia),
    )


def line(stall: float, rpm: float) -> list[TorqueSpeedPoint]:
    return [
        TorqueSpeedPoint(speed=q(0, "rpm"), torque=q(stall, "N*m")),
        TorqueSpeedPoint(speed=q(rpm, "rpm"), torque=q(0, "N*m")),
    ]


PARTS = {"base": part("base", 1, (0, 0, 0)), "arm": part("arm", 0.1, (60, 0, 0), 3e-5)}


def arm(ratio: float = 1, efficiency: float = 1, **actuator: Any) -> Assembly:
    """An arm: 100 g at 60 mm plus a 300 g payload at 120 mm. It lifts for a positive angle."""
    motor: dict[str, Any] = {
        "torque_speed_curve": line(0.12, 600), "rotor_inertia": q("5e-6 kg*m^2"), "kind": "dc_brushed",
        "gear_ratio": ratio, "gear_efficiency": efficiency,
    }  # fmt: skip
    return Assembly(
        instances=[
            PartInstance(id="base", part_id="base"),
            PartInstance(
                id="arm", part_id="arm", transform=Transform(translation=QuantityVec3.of(0, 0, 300, "mm"))
            ),
        ],
        joints=[
            Joint(id="ground", kind="fixed", child="base"),
            Joint(
                id="tilt", kind="revolute", parent="base", child="arm", axis=[0, -1, 0],
                origin=QuantityVec3.of(0, 0, 300, "mm"), damping=q("0.01 N*m*s/rad"),
                limits=JointLimits(lower=q("-120 deg"), upper=q("90 deg")),
            ),
        ],
        actuators=[Actuator(id="motor", joint_id="tilt", **(motor | actuator))],
        loads=[
            Load(
                id="camera", instance_id="arm", kind="payload", magnitude=q("300 g"),
                point=QuantityVec3.of(120, 0, 0, "mm"),
            )
        ],
    )  # fmt: skip


LIFT = Scenario(
    moves=[Move(joint_id="tilt", to=q("0 deg"), duration=q("1.5 s"), ramp=q("0.5 s"))],
    start_positions={"tilt": q("-90 deg")},
)


def run(
    assembly: Assembly, scenario: Scenario = LIFT, parts: dict[str, Part] | None = None
) -> ScenarioResult:
    library = {a.component_id: get_part(a.component_id) for a in assembly.actuators if a.component_id}
    return run_scenario(assembly, build_model(assembly, parts or PARTS, library), scenario)


def outcome(result: ScenarioResult) -> dict[str, bool]:
    return {c.name: c.passed for c in result.checks}


# --- Model ----------------------------------------------------------------------------------------


def screw_lift(efficiency: float = 1.0) -> Assembly:
    """A motor turns a screw that lifts a 2 kg carriage."""
    return Assembly(
        instances=[
            PartInstance(id="base", part_id="base"),
            PartInstance(id="screw", part_id="rod"),
            PartInstance(id="carriage", part_id="carriage"),
        ],
        joints=[
            Joint(id="ground", kind="fixed", child="base"),
            Joint(id="turn", kind="revolute", parent="base", child="screw", damping=q("1e-4 N*m*s/rad")),
            Joint(id="lift", kind="prismatic", parent="base", child="carriage", friction=q("1 N")),
            Joint(
                id="nut", kind="screw", driver_joint_id="turn", driven_joint_id="lift", lead=q("8 mm"),
                efficiency=efficiency, backlash=q("0.1 mm"),
            ),
        ],
        actuators=[
            Actuator(id="motor", joint_id="turn", kind="dc_brushed", torque_speed_curve=line(0.2, 1000))
        ],
    )  # fmt: skip


LIFT_PARTS = {
    "base": part("base", 1, (0, 0, 0)),
    "rod": part("rod", 0.1, (0, 0, 100)),
    "carriage": part("carriage", 2, (0, 0, 50), 1e-3),
}


@pytest.mark.parametrize(
    ("name", "assembly", "parts"),
    [("arm", arm(5, 0.9), PARTS), ("screw_lift", screw_lift(), LIFT_PARTS)],
)
def test_golden_mjcf(name: str, assembly: Assembly, parts: dict[str, Part]):
    text = build_model(assembly, parts).xml
    path = GOLDEN / f"{name}.xml"
    assert text == path.read_text(), f"if the change is intended, update {path}"


def test_mass_properties_are_combined_in_assembly_coordinates():
    model = build_model(arm(), PARTS).compile()
    body = model.body("arm")
    assert body.mass[0] == pytest.approx(0.4)
    assert body.ipos == pytest.approx([(0.1 * 60 + 0.3 * 120) / 400e-3 / 1000, 0, 0.3])
    # Parallel axis: 0.1 and 0.3 kg, 60 mm apart, reduced mass 0.075 kg.
    assert sorted(body.inertia) == pytest.approx([3e-5, 3e-5 + 0.075 * 0.06**2, 3e-5 + 0.075 * 0.06**2])


def test_rotated_part():
    r = 0.5**0.5
    assembly = arm()
    assembly.instances[1].transform = Transform(
        translation=QuantityVec3.of(0, 0, 300, "mm"), rotation=[r, 0, 0, r]
    )
    assembly.loads.clear()
    body = build_model(assembly, PARTS).compile().body("arm")
    assert body.ipos == pytest.approx([0, 0.06, 0.3])


# --- Stall and fix --------------------------------------------------------------------------------


def test_undersized_motor_stalls_and_gearing_fixes_it():
    direct = run(arm(1))
    assert direct.verdict == "fail"
    done = outcome(direct)
    assert not done["tilt: reaches and holds its target"]
    assert not done["tilt: no stall"]
    assert not done["tilt: required torque within available"]
    assert [m.kind for m in direct.markers] == ["stall"]
    assert direct.markers[0].ref == "motor"
    # It swings about the angle where gravity equals the stall torque.
    balance = degrees(asin(0.12 / ARM_TORQUE)) - 90
    end = np.degrees(direct.channels["q(tilt)"][-500:])
    assert end.min() - 6 < balance < end.max() + 6

    geared = run(arm(6, 0.9))
    assert not geared.markers
    assert all(c.passed for c in geared.checks if c.severity == "error"), geared.checks
    assert np.degrees(geared.channels["q(tilt)"][-1]) == pytest.approx(0, abs=0.05)
    # Held at horizontal, the joint torque is the gravity torque.
    assert geared.channels["tau(motor)"][-1] == pytest.approx(ARM_TORQUE, rel=1e-3)
    assert geared.channels["tau_req(motor)"][-1] == pytest.approx(ARM_TORQUE, rel=1e-6)
    assert geared.channels["tau_avail(motor)"][-1] == pytest.approx(0.12 * 6 * 0.9, rel=1e-3)
    # 0.648 / 0.412 = 1.57 at rest, but less while moving.
    assert 1 < [c.actual for c in geared.checks if "safety" in c.name][0] < 1.57  # type: ignore[operator]

    bigger = run(arm(1, torque_speed_curve=line(1.0, 300)))
    assert bigger.verdict == "pass"


def test_required_torque_matches_hand_calculation():
    result = run(arm(6))
    # Mid-ramp at 0.25 s. Peak speed (pi/2)/(1.5-0.5), ramp 0.5 s.
    accel = (pi / 2) / 1.0 / 0.5
    speed = accel * 0.25
    angle = -pi / 2 + accel * 0.25**2 / 2
    inertia = 3e-5 + 0.1 * 0.06**2 + 0.3 * 0.12**2 + 36 * 5e-6
    expected = inertia * accel + ARM_TORQUE * cos(angle) + 0.01 * speed
    assert result.channels["tau_req(motor)"][250] == pytest.approx(expected, rel=1e-6)
    assert result.channels["q(tilt)"][250] == pytest.approx(angle, abs=1e-3)


def test_stepping_agrees_with_mujoco():
    """Two coupled swinging links, against MuJoCo's own integrator."""
    assembly = arm()
    assembly.actuators.clear()
    assembly.joints[1].limits = None  # MuJoCo's end stops are soft, ours are rigid
    assembly.instances.append(
        PartInstance(
            id="tip", part_id="arm", transform=Transform(translation=QuantityVec3.of(120, 0, 300, "mm"))
        )
    )
    assembly.joints.append(
        Joint(
            id="elbow", kind="revolute", parent="arm", child="tip", axis=[0, -1, 0],
            origin=QuantityVec3.of(120, 0, 300, "mm"), friction=q("0.002 N*m"),
        )
    )  # fmt: skip
    mech = build_model(assembly, PARTS)
    ours = Dynamics(assembly, mech)
    model = mech.compile()
    data = mujoco.MjData(model)
    x, v = np.zeros(2), np.zeros(2)
    lowest = 0.0
    for _ in range(1000):
        mass, load = ours.at(x, v)
        x, v = ours.step(x, v, mass, load, np.zeros(2))
        mujoco.mj_step(model, data)
        lowest = min(lowest, x[0])
        assert x == pytest.approx(data.qpos, abs=0.03)
    assert lowest < -pi / 2  # it really swung


def test_dry_friction_holds_and_stops_are_rigid():
    assembly = arm()
    assembly.actuators.clear()
    assembly.joints[1].friction = q(ARM_TORQUE * 1.01, "N*m")
    x, v = np.zeros(1), np.zeros(1)
    held = Dynamics(assembly, build_model(assembly, PARTS))
    for _ in range(500):
        x, v = held.step(x, v, *held.at(x, v), np.zeros(1))
    assert x[0] == pytest.approx(0, abs=1e-9)
    assembly.joints[1].friction = None
    assembly.joints[1].limits = JointLimits(lower=q("-30 deg"), upper=q("90 deg"))
    falling = Dynamics(assembly, build_model(assembly, PARTS))
    for _ in range(500):
        x, v = falling.step(x, v, *falling.at(x, v), np.zeros(1))
    assert degrees(x[0]) == pytest.approx(-30, abs=1e-6)


def test_torque_never_exceeds_the_curve():
    result = run(arm(1))
    assert (np.abs(result.channels["tau(motor)"]) <= result.channels["tau_avail(motor)"] + 1e-12).all()


def test_reached_means_held_not_touched():
    """A joint that is on target at the final sample but swings through it has not reached it."""
    assembly = arm(6)
    result = run(assembly)
    mech = build_model(assembly, PARTS)
    joint = mech.joints[0]
    plan = _plan(joint, _legs(joint, LIFT.moves, -pi / 2, 0.75), -pi / 2, result.time)
    held = result.channels["q(tilt)"]
    swinging = held + np.where(
        result.time > 1.5, radians(10) * np.sin(2 * pi * (result.time - result.time[-1])), 0
    )
    assert swinging[-1] == pytest.approx(held[-1])
    speeds = np.zeros_like(held)
    assert _Judge(LIFT, plan, mech.drives[0], result.time, held, speeds).reached().passed
    check = _Judge(LIFT, plan, mech.drives[0], result.time, swinging, speeds).reached()
    assert not check.passed
    assert isinstance(check.actual, Quantity) and check.actual.m_as("deg") == pytest.approx(10, abs=0.2)


def test_falling_onto_the_end_stop_does_not_pass():
    """Gravity pulls the arm to the target, where the joint limit holds it. The motor did nothing."""
    assembly = arm(1, torque_speed_curve=line(0.01, 600))
    assembly.joints[1].limits = JointLimits(lower=q("-45 deg"), upper=q("90 deg"))
    down = Scenario(moves=[Move(joint_id="tilt", to=q("-45 deg"), duration=q("1 s"))])
    result = run(assembly, down)
    assert result.verdict == "fail"
    assert not outcome(result)["tilt: required torque within available"]


# --- Couplings and loads --------------------------------------------------------------------------


def test_screw_coupling():
    scenario = Scenario(moves=[Move(joint_id="turn", to=q("5 turn"), duration=q("1 s"))])
    result = run(screw_lift(), scenario, LIFT_PARTS)
    assert result.verdict == "pass"
    assert result.channels["q(lift)"][-1] == pytest.approx(
        0.040, abs=1e-5
    )  # dry friction leaves a small offset
    slip = result.channels["q(lift)"] - result.channels["q(turn)"] * 0.008 / (2 * pi)
    assert np.abs(slip).max() < 1e-12
    # Work balance: 2*pi*T = m*g*lead. Dry friction adds nothing to the demand at rest.
    hold = 2 * GRAVITY * 0.008 / (2 * pi)
    assert result.channels["tau_req(motor)"][-1] == pytest.approx(hold, rel=1e-6)
    # At constant speed it also overcomes 1 N of friction and the bearing's damping.
    speed = 5 * 2 * pi / 0.8
    moving = (2 * GRAVITY + 1) * 0.008 / (2 * pi) + 1e-4 * speed
    assert result.channels["tau_req(motor)"][500] == pytest.approx(moving, rel=1e-6)
    assert any("Backlash" in a for a in result.assumptions)
    lossy = run(screw_lift(0.5), scenario, LIFT_PARTS)
    assert lossy.channels["tau_avail(motor)"][500] == pytest.approx(
        0.5 * result.channels["tau_avail(motor)"][500], rel=0.01
    )


def test_external_force():
    assembly = arm(6)
    assembly.loads.append(
        Load(
            id="push", instance_id="arm", kind="force", magnitude=q("1 N"), direction=[0, 0, -1],
            point=QuantityVec3.of(100, 0, 0, "mm"),
        )
    )  # fmt: skip
    result = run(assembly)
    assert result.channels["tau_req(motor)"][-1] == pytest.approx(ARM_TORQUE + 0.1, rel=1e-6)
    assert result.channels["tau(motor)"][-1] == pytest.approx(ARM_TORQUE + 0.1, rel=1e-3)


def test_linear_actuator():
    assembly = screw_lift()
    assembly.instances.pop(1)
    assembly.joints = [j for j in assembly.joints if j.id in ("ground", "lift")]
    assembly.actuators = [
        Actuator(id="ram", joint_id="lift", kind="linear", max_force=q("60 N"), max_speed=q("50 mm/s"))
    ]
    scenario = Scenario(moves=[Move(joint_id="lift", to=q("20 mm"), speed=q("20 mm/s"))])
    result = run(assembly, scenario, LIFT_PARTS)
    assert result.verdict == "pass"
    assert result.channels["tau_req(ram)"][-1] == pytest.approx(2 * GRAVITY)


# --- Checks and input rules -----------------------------------------------------------------------


def test_servo_travel_and_speed_goal():
    """The MG996R turns 120 degrees in total, so it can't do +/-90 without step-up gearing."""

    def pan(ratio: float) -> dict[str, bool]:
        assembly = arm(ratio, kind="hobby_servo", component_id="towerpro-mg996r", torque_speed_curve=[])
        scenario = Scenario(
            moves=[Move(joint_id="tilt", to=q("90 deg"), speed=q("70 deg/s"))],
            start_positions={"tilt": q("-90 deg")},
            speed_goals=[SpeedGoal(joint_id="tilt", min_speed=q("60 deg/s"))],
        )
        return outcome(run(assembly, scenario))

    direct = pan(1)
    assert not direct["tilt: within servo travel"]
    assert direct["tilt: reaches speed"]
    assert pan(1 / 1.5)["tilt: within servo travel"]


def test_consecutive_moves_are_each_held():
    there_and_back = Scenario(
        moves=[
            Move(joint_id="tilt", to=q("-45 deg"), duration=q("0.6 s")),
            Move(joint_id="tilt", to=q("-90 deg"), duration=q("0.6 s")),
        ],
        start_positions={"tilt": q("-90 deg")},
    )
    result = run(arm(6), there_and_back)
    assert result.time[-1] == pytest.approx(2 * (0.6 + 0.75))
    assert outcome(result)["tilt: reaches and holds its target"]
    assert np.degrees(result.channels["q(tilt)"][1200]) == pytest.approx(-45, abs=0.1)
    there_and_back.moves[1].start = q("0.7 s")
    with pytest.raises(ValidationFailed, match="before the previous one"):
        run(arm(6), there_and_back)


def test_library_backs_the_curve():
    with pytest.raises(ValidationFailed, match="exceeds the stall_torque"):
        run(arm(1, component_id="pololu-998"))
    result = run(arm(1))
    assert any(a.startswith("Unverified") for a in result.assumptions)
    with pytest.raises(ValidationFailed, match="calc_motor_curve"):
        run(arm(1, kind="stepper", component_id="pololu-1200", torque_speed_curve=[]))


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (
            {"moves": [{"joint_id": "tilt", "to": {"value": 100, "unit": "deg"}, "duration": q("1 s")}]},
            "limits",
        ),
        ({"moves": [{"joint_id": "tilt", "to": {"value": 1, "unit": "mm"}, "duration": q("1 s")}]}, "unit"),
        ({"moves": [{"joint_id": "tilt", "to": q("0 deg")}]}, "duration or speed"),
        ({"angle_tolerance": q("90 deg")}, "tolerances"),
        ({"moves": [{"joint_id": "tilt", "to": q("0 deg"), "duration": q("100 s")}]}, "the most is"),
    ],
)
def test_bad_scenarios(change: dict[str, Any], message: str):
    data = LIFT.model_dump() | {
        k: [{n: (v.model_dump() if isinstance(v, Quantity) else v) for n, v in m.items()} for m in value]
        if isinstance(value, list)
        else value
        for k, value in change.items()
    }
    with pytest.raises(ValidationFailed, match=message):
        run(arm(6), Scenario.model_validate(data))


def test_unknown_or_passive_joint():
    with pytest.raises(NotFound, match="actuated"):
        run(arm(6), Scenario(moves=[Move(joint_id="pan", to=q("1 deg"), duration=q("1 s"))]))
    assembly = arm()
    assembly.actuators.clear()
    with pytest.raises(ValidationFailed, match="no actuators"):
        run(assembly)


def test_actuator_must_suit_its_joint():
    assembly = screw_lift()
    assembly.actuators[0].joint_id = "lift"
    with pytest.raises(ValidationFailed, match="screw joint"):
        build_model(
            assembly.model_copy(update={"joints": [j for j in assembly.joints if j.id != "nut"]}), LIFT_PARTS
        )
    with pytest.raises(ValidationFailed, match="driven by a coupling"):
        build_model(assembly, LIFT_PARTS)


def test_repeatable_fast_and_cancellable():
    start = clock.monotonic()
    first, second = run(arm(6)), run(arm(6))
    assert clock.monotonic() - start < 10
    for name, values in first.channels.items():
        assert np.array_equal(values, second.channels[name])

    def stop(fraction: float) -> None:
        if fraction > 0.5:
            raise InterruptedError

    with pytest.raises(InterruptedError):
        run_scenario(arm(6), build_model(arm(6), PARTS), LIFT, stop)


def test_a_falling_arm_has_no_speed_to_show():
    """An overloaded motor lets the arm drop. That is fast, but it isn't a speed the motor can deliver."""
    lift = Scenario(
        moves=[Move(joint_id="tilt", to=q("40 deg"), speed=q("90 deg/s"))],  # from horizontal, the worst case
        speed_goals=[SpeedGoal(joint_id="tilt", min_speed=q("60 deg/s"))],
    )
    result = run(arm(1), lift)
    speed, _ = result.measure("speed", "tilt", "ge")
    peak, _ = result.measure("speed", "tilt", "le")
    assert isinstance(speed, Quantity) and isinstance(peak, Quantity)
    assert speed.value < 30 and peak.value > 200
    assert not outcome(result)["tilt: reaches speed"]


def test_measures():
    """A move from -90 to 0 deg in 1.5 s with 0.5 s ramps cruises at 90 deg/s."""
    result = run(arm(6))
    assert result.measure("speed", "tilt", "ge")[0] == q("90 deg/s")
    assert result.measure("travel", "tilt", "ge")[0] == q("0 deg")  # only one position was held
    assert result.measure("highest_position", "tilt", "ge")[0] == q("0 deg")
    assert result.measure("lowest_position", "tilt", "ge")[0] == q("-90 deg")
    settling, _ = result.measure("settling_time", "tilt", "le")
    assert isinstance(settling, Quantity) and settling.value < 0.1
    factor = [c.actual for c in result.checks if c.name == "tilt: torque safety factor"]
    assert result.measure("torque_safety_factor", "tilt", "ge")[0] == factor[0]
    with pytest.raises(ValidationFailed, match="only prove a maximum"):
        result.measure("settling_time", "tilt", "ge")
    with pytest.raises(NotFound):
        result.measure("speed", "ground", "ge")
    # An overloaded joint never settles, so there is nothing to compare.
    assert run(arm(1)).measure("settling_time", "tilt", "le")[0] is None


def test_a_lowered_safety_factor_is_reported():
    lowered = run(arm(6), LIFT.model_copy(update={"safety_factor": 1.2}))
    assert "safety factor was lowered to 1.2" in lowered.assumptions[0]
    assert not any("lowered" in a for a in run(arm(6)).assumptions)


@pytest.mark.parametrize(("speed", "ramp"), [(60, 0.2), (300, 0.1), (90, 0.02)])
def test_friction_and_damping_leave_no_position_error(speed: float, ramp: float):
    """Time stepping once stopped joints 0.007 deg short, so it could miss a range equal to its limits."""
    assembly = arm(6, torque_speed_curve=line(5, 3000))
    tilt = next(j for j in assembly.joints if j.id == "tilt")
    tilt.friction, tilt.damping = q("0.05 N*m"), q("0.05 N*m*s/rad")
    move = Move(joint_id="tilt", to=q("0 deg"), speed=q(speed, "deg/s"), ramp=q(ramp, "s"))
    result = run(assembly, LIFT.model_copy(update={"moves": [move]}))
    assert abs(np.degrees(result.measures["tilt"].held_high)) < 1e-6


def test_a_real_miss_is_not_rounded_away():
    move = Move(joint_id="tilt", to=q("-0.02 deg"), speed=q("60 deg/s"))
    result = run(arm(6), LIFT.model_copy(update={"moves": [move]}))
    reached, how = result.measure("highest_position", "tilt", "ge")
    assert reached == q("-0.02 deg")
    assert "nearest 0.01 deg" in how
