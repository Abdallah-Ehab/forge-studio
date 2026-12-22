"""Torque-speed curves of library motors, from their datasheet parameters."""

from itertools import pairwise
from math import inf, pi, sqrt

import numpy as np
from forge_core.errors import ValidationFailed
from forge_core.schemas import Component, Model, ParamValue, TorqueSpeedPoint
from forge_core.units import Quantity, q

Curve = list[tuple[float, float]]  # rad/s, N*m; or m/s, N

LINEAR = "Assumed: torque falls linearly from stall to no-load speed, as for a permanent-magnet DC motor."


FIXED_VOLTAGE = "torque and speed are the library's published values, not scaled to a supply. The part:"


class MotorCurve(Model):
    """What a motor can deliver at its output shaft."""

    component_id: str
    points: list[TorqueSpeedPoint]
    rotor_inertia: Quantity | None
    assumptions: list[str]


def _need(component: Component, name: str) -> Quantity:
    value = component.params.get(name)
    if not isinstance(value, Quantity):
        raise ValidationFailed(f"part {component.id!r} has no {name} in the library, so its curve is unknown")
    return value


def _optional(component: Component, name: str) -> Quantity | None:
    value: ParamValue | None = component.params.get(name)
    return value if isinstance(value, Quantity) else None


def _linear(stall: Quantity, speed: Quantity, scale: float) -> list[TorqueSpeedPoint]:
    return [
        TorqueSpeedPoint(speed=q(0, "rpm"), torque=q(stall.m_as("N*m") * scale, "N*m")),
        TorqueSpeedPoint(speed=q(speed.m_as("rpm") * scale, "rpm"), torque=q(0, "N*m")),
    ]


def stepper_torque(
    speed: float, *, volts: float, amps: float, ohms: float, henry: float, kt: float, pole_pairs: float
) -> float:
    """Torque of an ideal sine-driven stepper, limited by the current that the supply can push.

    Solves (R*I + Ke*w)^2 + (p*w*L*I)^2 = V^2 for the phase current I, with Ke = Kt in SI units.
    """
    a = ohms**2 + (pole_pairs * speed * henry) ** 2
    b = 2 * ohms * kt * speed
    c = (kt * speed) ** 2 - volts**2
    if c >= 0:
        return 0.0
    return kt * min(amps, (-b + sqrt(b * b - 4 * a * c)) / (2 * a))


def motor_curve(
    component: Component, supply_voltage: Quantity | None = None, current_limit: Quantity | None = None
) -> MotorCurve:
    """The curve at the part's own output shaft, so an integrated gearbox is already included."""
    kind = component.params.get("motor_type")
    notes: list[str] = []
    if component.verification == "unverified":
        notes.append(f"Unverified library data: {component.id}.")
    inertia = _optional(component, "rotor_inertia")
    if kind == "stepper_bipolar":
        if supply_voltage is None:
            raise ValidationFailed("a stepper's curve depends on the driver supply; give supply_voltage")
        rated = _need(component, "rated_current").m_as("A")
        amps = min(rated, current_limit.m_as("A")) if current_limit else rated
        volts = supply_voltage.m_as("V")
        if amps <= 0 or volts <= 0:
            raise ValidationFailed("supply voltage and current limit must be positive")
        ohms = _need(component, "winding_resistance").m_as("ohm")
        henry = _need(component, "winding_inductance").m_as("H")
        # Holding torque is specified with both phases at rated current, which is sqrt(2) times the torque
        # of a sine drive whose peak is the rated current.
        kt = _need(component, "holding_torque").m_as("N*m") / (sqrt(2) * rated)
        pole_pairs = pi / 2 / _need(component, "step_angle").m_as("rad")

        def torque(w: float) -> float:
            return stepper_torque(
                w, volts=volts, amps=amps, ohms=ohms, henry=henry, kt=kt, pole_pairs=pole_pairs
            )

        # Back-EMF alone uses up the supply here, so this is the end of the curve.
        speeds = np.linspace(0, volts / kt, 400)
        torques = [torque(float(w)) for w in speeds]
        # Dense where the curve bends, which is well below the end.
        corner = next((float(w) for w, t in zip(speeds, torques, strict=True) if t < 0.999 * torques[0]), 0)
        grid = sorted({0.0, *np.geomspace(max(corner / 2, speeds[1] / 8), speeds[-1], 24).tolist()})
        points = [TorqueSpeedPoint(speed=q(w * 30 / pi, "rpm"), torque=q(torque(w), "N*m")) for w in grid]
        notes += [
            "Estimated, not a measured pull-out curve: ideal sine drive limited by winding resistance, "
            "inductance and back-EMF. Real pull-out torque is lower, so use a safety factor of about 2.",
            f"Driver set to {amps:g} A per phase from {volts:g} V; the motor is rated {rated:g} A.",
        ]
    elif kind == "dc_brushed":
        rated_v = _need(component, "rated_voltage").m_as("V")
        volts = supply_voltage.m_as("V") if supply_voltage else rated_v
        if not 0 < volts <= 1.001 * rated_v:
            raise ValidationFailed(
                f"{component.id} is rated {rated_v:g} V; {volts:g} V is outside 0 to rated"
            )
        points = _linear(_need(component, "stall_torque"), _need(component, "no_load_speed"), volts / rated_v)
        notes += [LINEAR, f"Supply {volts:g} V; stall torque and speed scale with voltage."]
        notes.append("Stall torque is a short-term limit; continuous torque is far lower.")
    elif kind in ("hobby_servo", "smart_servo"):
        points = _linear(_need(component, "stall_torque"), _need(component, "speed"), 1)
        if supply_voltage:
            notes.insert(0, f"The curve is NOT for {supply_voltage}: {FIXED_VOLTAGE} {component.description}")
        notes += [LINEAR, "Servo torque and speed are the library values at their stated voltage."]
    elif kind == "bldc":
        points = _linear(_need(component, "stall_torque"), _need(component, "no_load_speed"), 1)
        if supply_voltage:
            notes.insert(0, f"The curve is NOT for {supply_voltage}: {FIXED_VOLTAGE} {component.description}")
        notes.append(LINEAR)
    else:
        raise ValidationFailed(f"no torque-speed model for motor type {kind!r} ({component.id})")
    if inertia is None:
        notes.append(f"Rotor inertia of {component.id} isn't published here, so it is left out.")
    return MotorCurve(component_id=component.id, points=points, rotor_inertia=inertia, assumptions=notes)


def curve_points(points: list[TorqueSpeedPoint]) -> Curve:
    """Plain SI points, checked for order."""
    curve = [(p.speed.m_as("rad/s"), p.torque.m_as("N*m")) for p in points]
    if not curve or curve[0][0] != 0:
        raise ValidationFailed("a torque-speed curve must start at zero speed")
    if any(b[0] <= a[0] for a, b in pairwise(curve)) or any(t < 0 for _, t in curve):
        raise ValidationFailed("a torque-speed curve needs increasing speeds and no negative torque")
    return curve


def available(curve: Curve, speed: float) -> float:
    """Torque available in the direction of motion. Against the motion the motor brakes with its stall
    torque; beyond the last point it gives nothing."""
    if speed <= 0:
        return curve[0][1]
    if speed > curve[-1][0]:
        return 0.0
    return float(np.interp(speed, [w for w, _ in curve], [t for _, t in curve]))


def top_speed(curve: Curve, torque: float) -> float:
    """The highest speed at which the curve still gives `torque`; negative if it never does."""
    if curve[0][1] < torque:
        return -inf
    for (w0, t0), (w1, t1) in reversed(list(pairwise(curve))):
        if t1 >= torque:
            return w1
        if t0 >= torque:
            return w0 + (t0 - torque) / (t0 - t1) * (w1 - w0)
    return 0.0
