"""Every calculator against an example worked by hand or taken from the cited source."""

from math import pi, sqrt

import pytest
from forge_core.errors import ValidationFailed
from forge_core.schemas import TorqueSpeedPoint
from forge_core.units import Quantity, q
from forge_parts import get_part
from forge_physics import engcalc as ec
from forge_physics.derivation import CalcResult, Derivation
from forge_physics.motors import available, curve_points, motor_curve, top_speed


def value(result: CalcResult, name: str, unit: str | None = None) -> float:
    out = result.outputs[name]
    if unit is None:
        assert isinstance(out, (int, float))
        return float(out)
    assert isinstance(out, Quantity)
    return out.m_as(unit)


def line(stall: str, speed: str) -> list[TorqueSpeedPoint]:
    return [
        TorqueSpeedPoint(speed=q("0 rpm"), torque=q(stall)),
        TorqueSpeedPoint(speed=q(speed), torque=q("0 N*m")),
    ]


def test_steps_show_the_formula_that_was_evaluated():
    d = Derivation(m=q("300 g"), r=q("4 cm"))
    d.step("J", "Inertia", "m * r**2", "kg*m^2", "source")
    step = d.result(inertia="J").derivation[0]
    assert step.formula == "J = m * r^2"
    assert step.substitution == "(300 g) * (4 cm)^2"
    assert isinstance(step.result, Quantity)
    assert step.result.m_as("kg*m^2") == pytest.approx(4.8e-4)
    with pytest.raises(ValidationFailed, match="units"):
        d.step("x", "Nonsense", "m + r", "kg")


def test_rotary_load():
    # 0.3 kg at 40 mm: gravity 0.3*9.80665*0.04 = 0.117680 N*m, J = 4.8e-4 kg*m^2.
    # 90 deg in 1 s with quarter ramps: w = 1.5708/0.75 = 2.0944 rad/s, alpha = 8.3776 rad/s^2.
    out = ec.load_torque(
        ec.RotaryLoadIn(
            mass=q("300 g"), com_distance=q("40 mm"), move_angle=q("90 deg"), move_time=q("1 s"),
            friction_torque=q("10 mN*m"),
        )
    )  # fmt: skip
    assert value(out, "gravity_torque", "N*m") == pytest.approx(0.117680, abs=1e-6)
    assert value(out, "peak_speed", "rad/s") == pytest.approx(2.0944, abs=1e-4)
    assert value(out, "acceleration_torque", "N*m") == pytest.approx(4.8e-4 * 8.3776, rel=1e-4)
    assert value(out, "peak_torque", "N*m") == pytest.approx(0.117680 + 0.0040212 + 0.01, abs=1e-6)
    assert all(s.source or s.title.startswith("Peak torque") for s in out.derivation)
    pan = ec.load_torque(
        ec.RotaryLoadIn(
            mass=q("300 g"), com_distance=q("40 mm"), move_angle=q("90 deg"), move_time=q("1 s"),
            vertical_axis=True, inertia=q("1e-3 kg*m^2"),
        )
    )  # fmt: skip
    assert value(pan, "peak_torque", "N*m") == pytest.approx(8.3776e-3, rel=1e-4)


def test_linear_load():
    # 2 kg up 30 deg, mu 0.1: 9.80665 N + 1.69856 N; 0.3 m in 1 s: v = 0.4 m/s, a = 1.6 m/s^2 -> 3.2 N.
    out = ec.load_torque(
        ec.LinearLoadIn(
            mass=q("2 kg"), incline=q("30 deg"), friction_coefficient=0.1, distance=q("300 mm"),
            move_time=q("1 s"),
        )
    )  # fmt: skip
    assert value(out, "gravity_force", "N") == pytest.approx(9.80665)
    assert value(out, "friction_force", "N") == pytest.approx(1.69856, abs=1e-5)
    assert value(out, "peak_force", "N") == pytest.approx(9.80665 + 1.69856 + 3.2, abs=1e-5)


def test_lead_screw_against_shigley():
    """Shigley, power screw example: square thread, 32 mm major diameter, 4 mm pitch, double thread,
    f = fc = 0.08, dc = 40 mm, F = 6.4 kN. Book: T_R = 26.18 N*m, T_L = 9.77 N*m, e = 0.311."""
    out = ec.drivetrain(
        ec.LeadScrewIn(
            kind="lead_screw", force=q("6.4 kN"), speed=q("8 mm/s"), pitch_diameter=q("30 mm"),
            lead=q("8 mm"), friction_coefficient=0.08, thread_half_angle=q("0 deg"), collar_friction=0.08,
            collar_diameter=q("40 mm"),
        )
    )  # fmt: skip
    assert value(out, "raising_torque", "N*m") == pytest.approx(26.18, abs=0.01)
    assert value(out, "lowering_torque", "N*m") == pytest.approx(9.77, abs=0.01)
    assert value(out, "efficiency") == pytest.approx(0.311, abs=0.001)
    assert value(out, "screw_speed", "rpm") == pytest.approx(60)


def test_t8_screw_is_not_self_locking():
    def t8(lead: str) -> CalcResult:
        return ec.drivetrain(
            ec.LeadScrewIn(
                kind="lead_screw", force=q("20 N"), speed=q("20 mm/s"), pitch_diameter=q("7 mm"),
                lead=q(lead), friction_coefficient=0.15,
            )
        )  # fmt: skip

    # Self-locking needs pi*f/cos(15 deg)*7 mm = 3.415 mm > lead.
    assert t8("8 mm").outputs["self_locking"] is False
    assert t8("2 mm").outputs["self_locking"] is True


def test_gear_and_belt():
    # 20:60 module 1 gears at 90 %: 0.9 N*m needs 0.3333 N*m; centre distance (20+60)/2 = 40 mm.
    gear = ec.drivetrain(
        ec.GearDriveIn(
            kind="gear", driver_teeth=20, driven_teeth=60, pitch=q("1 mm"), load_torque=q("0.9 N*m"),
            load_speed=q("30 rpm"), load_inertia=q("9e-4 kg*m^2"), efficiency=0.9,
        )
    )  # fmt: skip
    assert value(gear, "ratio") == pytest.approx(3)
    assert value(gear, "driver_torque", "N*m") == pytest.approx(1 / 3)
    assert value(gear, "driver_speed", "rpm") == pytest.approx(90)
    assert value(gear, "centre_distance", "mm") == pytest.approx(40)
    assert value(gear, "tooth_load", "N") == pytest.approx(2 * (1 / 3) / 0.02)
    assert value(gear, "reflected_inertia", "kg*m^2") == pytest.approx(1e-4)
    # GT2, 20 teeth: pitch diameter 40/pi = 12.732 mm. 0.1 N*m pulls 15.708 N.
    belt = ec.drivetrain(
        ec.GearDriveIn(
            kind="belt", driver_teeth=20, driven_teeth=20, pitch=q("2 mm"), load_torque=q("0.1 N*m"),
            load_speed=q("30 rpm"), efficiency=1, allowable_belt_tension=q("15 N"),
        )
    )  # fmt: skip
    assert value(belt, "belt_pull", "N") == pytest.approx(15.708, abs=1e-3)
    assert [c.passed for c in belt.checks] == [False]


def test_rack_and_linear_belt():
    # Module 1, 20 teeth: d = 20 mm. 10 N at 80 %: T = 10*0.02/1.6 = 0.125 N*m. 0.1 m/s: 10 rad/s.
    rack = ec.drivetrain(
        ec.RackIn(
            kind="rack_pinion", teeth=20, pitch=q("1 mm"), force=q("10 N"), speed=q("100 mm/s"),
            moved_mass=q("1 kg"), efficiency=0.8,
        )
    )  # fmt: skip
    assert value(rack, "torque", "N*m") == pytest.approx(0.125)
    assert value(rack, "speed", "rad/s") == pytest.approx(10)
    assert value(rack, "reflected_inertia", "kg*m^2") == pytest.approx(1e-4)
    belt = ec.drivetrain(
        ec.RackIn(
            kind="belt_linear", teeth=20, pitch=q("2 mm"), force=q("10 N"), speed=q("0.1 m/s"), efficiency=1
        )
    )
    assert value(belt, "travel_per_turn", "mm") == pytest.approx(40)


def test_motor_sizing_and_ratio_range():
    # Linear motor, 0.12 N*m stall and 600 rpm. Load 0.412 N*m at 40 rpm, no margin, no losses.
    def size(ratio: float) -> CalcResult:
        return ec.motor_sizing(
            ec.MotorSizingIn(
                load_torque=q("0.412 N*m"), load_speed=q("40 rpm"), gear_ratio=ratio, safety_factor=1,
                torque_speed_curve=line("0.12 N*m", "600 rpm"), load_inertia=q("1e-3 kg*m^2"),
                rotor_inertia=q("1e-5 kg*m^2"),
            )
        )  # fmt: skip

    assert not size(1).checks[0].passed
    # Torque alone would allow 3.43:1, but at 5:1 the motor turns 200 rpm and only has 0.08 of 0.0824 N*m.
    assert not size(5).checks[0].passed
    fixed = size(6)
    assert fixed.checks[0].passed
    assert value(fixed, "available_torque", "N*m") == pytest.approx(0.12 * (1 - 240 / 600))
    assert value(fixed, "motor_torque", "N*m") == pytest.approx(0.412 / 6)
    assert value(fixed, "inertia_ratio") == pytest.approx(100 / 36)
    # 0.12*(1 - 40r/600)*r = 0.412 has the roots r = (0.12 +- sqrt(0.0144 - 4*0.008*0.412))/0.016.
    root = sqrt(0.0144 - 4 * 0.008 * 0.412)
    assert value(fixed, "min_gear_ratio") == pytest.approx((0.12 - root) / 0.016, rel=0.01)
    assert value(fixed, "max_gear_ratio") == pytest.approx((0.12 + root) / 0.016, rel=0.01)


def test_power_budget():
    # 12 V * 1.5 A * 1 = 18 W; 5 V * 0.9 A / 0.85 = 5.294 W; 23.294 W / 12 V = 1.941 A of 5 A.
    out = ec.power_budget(
        ec.PowerBudgetIn(
            supply_voltage=q("12 V"), supply_current=q("5 A"),
            loads=[
                ec.PowerLoad(name="pan", voltage=q("12 V"), current=q("1.5 A"), duty=0.5),
                ec.PowerLoad(name="tilt", voltage=q("5 V"), current=q("0.9 A")),
            ],
        )
    )  # fmt: skip
    assert value(out, "peak_power", "W") == pytest.approx(18 + 4.5 / 0.85)
    assert value(out, "average_power", "W") == pytest.approx(9 + 4.5 / 0.85)
    assert value(out, "peak_current", "A") == pytest.approx(1.9412, abs=1e-4)
    assert out.checks[0].passed


def test_wire_gauge():
    # AWG 22 by definition: 0.6438 mm, 0.3255 mm^2, 52.96 ohm/km. 1 m there and back at 2 A: 0.2118 V.
    out = ec.wire_gauge(ec.WireIn(current=q("2 A"), length=q("1 m"), supply_voltage=q("12 V"), awg=22))
    assert value(out, "diameter", "mm") == pytest.approx(0.6438, abs=1e-4)
    assert value(out, "voltage_drop", "V") == pytest.approx(0.2118, abs=2e-4)
    assert [c.passed for c in out.checks] == [True, False]  # 6.14 A/mm^2
    auto = ec.wire_gauge(ec.WireIn(current=q("2 A"), length=q("1 m"), supply_voltage=q("12 V")))
    assert auto.outputs["awg"] == 20
    assert all(c.passed for c in auto.checks)


def test_heat():
    # Two phases, 1 A rms through 1.6 ohm: 3.2 W. 10 K/W on 25 C: 57 C.
    out = ec.heat(
        ec.HeatIn(
            current=q("1 A"), resistance=q("1.6 ohm"), paths=2, thermal_resistance=q("10 K/W"),
            max_temperature=q(80, "degC"),
        )
    )  # fmt: skip
    assert value(out, "power", "W") == pytest.approx(3.2)
    assert value(out, "temperature", "degC") == pytest.approx(57)
    assert out.checks[0].passed
    with pytest.raises(ValueError, match="either power"):
        ec.HeatIn(thermal_resistance=q("1 K/W"), max_temperature=q(80, "degC"))


# --- Motor curves ---------------------------------------------------------------------------------


def test_stepper_curve():
    """17HS19-2004S1: 0.59 N*m at 2 A, 1.6 ohm, 3 mH, 50 pole pairs."""
    part = get_part("stepperonline-17hs19-2004s1")
    out = motor_curve(part, q("12 V"), q("1.5 A"))
    curve = curve_points(out.points)
    kt = 0.59 / (sqrt(2) * 2)
    assert curve[0][1] == pytest.approx(kt * 1.5)
    assert curve[-1] == (pytest.approx(12 / kt), pytest.approx(0, abs=1e-9))
    assert available(curve, 20) == pytest.approx(curve[0][1])  # limited by the driver's current
    # Where the supply is the limit, the voltages must balance: (R*I + Kt*w)^2 + (50*w*L*I)^2 = V^2.
    w = 40.0
    amps = available(curve, w) / kt
    assert (1.6 * amps + kt * w) ** 2 + (50 * w * 3e-3 * amps) ** 2 == pytest.approx(144, rel=0.03)
    faster = curve_points(motor_curve(part, q("24 V"), q("1.5 A")).points)
    assert available(faster, w) > available(curve, w)
    assert any("Estimated" in a for a in out.assumptions)
    with pytest.raises(ValidationFailed, match="supply_voltage"):
        motor_curve(part)


def test_dc_and_servo_curves():
    dc = curve_points(motor_curve(get_part("pololu-1101"), q("3 V")).points)
    assert dc[0][1] == pytest.approx(1.7 * 0.0980665 / 2)
    assert dc[1][0] == pytest.approx(155 * 2 * pi / 60)
    servo = motor_curve(get_part("towerpro-mg996r"))
    assert servo.points[0].torque.m_as("N*m") == pytest.approx(0.9218, abs=1e-4)
    assert servo.rotor_inertia is None and any("inertia" in a for a in servo.assumptions)
    with pytest.raises(ValidationFailed, match="rated 6 V"):
        motor_curve(get_part("pololu-1101"), q("12 V"))
    with pytest.raises(ValidationFailed, match="no torque-speed model"):
        motor_curve(get_part("drv8871"))


def test_curve_lookup():
    curve = [(0.0, 2.0), (10.0, 2.0), (20.0, 0.0)]
    assert available(curve, 15) == pytest.approx(1)
    assert available(curve, -50) == 2
    assert available(curve, 21) == 0
    assert top_speed(curve, 1) == pytest.approx(15)
    assert top_speed(curve, 3) < 0
    with pytest.raises(ValidationFailed, match="zero speed"):
        curve_points(line("1 N*m", "10 rpm")[1:])
