# pyright: reportAttributeAccessIssue=false
"""Runs a motion scenario on a MuJoCo model and judges it.

MuJoCo supplies the mass matrix, gravity, Coriolis and damping terms. The time stepping is ours, in terms of
the independent joints only, so that gears, belts and screws hold exactly. MuJoCo's own couplings are soft: a
light rotor on a lead screw slipped by up to 13 mm under a 2 kg load.
"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from math import inf, radians
from typing import Annotated, Literal

import mujoco
import numpy as np
from forge_core.errors import NotFound, ValidationFailed
from forge_core.schemas import Assembly, Id, Joint, Model, ParamValue, Part, SimCheck, SimMarker, Vec3
from forge_core.units import Duration, Quantity, q
from pydantic import Field

from forge_physics.mjcf import TIMESTEP, Drive, MechModel, to_assembly
from forge_physics.motors import available
from forge_physics.surroundings import COOLING, HOT, ROOM, SOFT, Air

BANDWIDTH = 40.0  # rad/s, critically damped
STALL_WINDOW = 0.5  # s
MAX_DURATION = 60.0  # s
_BACK_DRIVE_SPEED = 1e-3  # rad/s or m/s; below this the direction of power flow is noise
_POLL_STEPS = 200
SPEED_WINDOW = 0.1  # s
USUAL_SAFETY_FACTOR = 1.5
# A joint further than this from its command is not under control, so its speed doesn't count.
_FOLLOWING = {"rad": radians(5), "m": 0.0025}

JointQuantity = Literal[
    "speed", "travel", "highest_position", "lowest_position", "settling_time", "torque_safety_factor"
]


class Move(Model):
    """Move one actuated joint with constant acceleration, constant speed, then constant deceleration."""

    joint_id: Id
    to: Quantity = Field(description="Target position; an angle, or a length for prismatic joints")
    start: Duration | None = Field(
        default=None, description="Default: 0, or as soon as the joint's previous move was judged"
    )
    duration: Duration | None = Field(default=None, description="Give this or speed")
    speed: Quantity | None = Field(default=None, description="Cruise speed; give this or duration")
    ramp: Duration = Field(
        default=Quantity(value=0.2, unit="s"), description="Time to reach cruise speed, and again to stop"
    )


class SpeedGoal(Model):
    joint_id: Id
    min_speed: Quantity = Field(description="To be kept for 0.1 s while the joint follows its command")


class Scenario(Model):
    name: str = "scenario"
    moves: Annotated[list[Move], Field(min_length=1, max_length=50)]
    start_positions: dict[Id, Quantity] = Field(default_factory=dict, description="Default: home, i.e. 0")
    speed_goals: list[SpeedGoal] = Field(
        default_factory=list, description="Speeds that each named joint must really reach"
    )
    hold: Annotated[float, Field(ge=0.2, le=10)] = Field(
        default=0.5, description="Seconds that a target must be held for it to count as reached"
    )
    settle: Annotated[float, Field(ge=0, le=2)] = Field(
        default=0.25, description="Seconds between the end of a move and the start of the hold window"
    )
    angle_tolerance: Quantity = Field(
        default=Quantity(value=1, unit="deg"), description="For reaching a target; at most 5 deg"
    )
    length_tolerance: Quantity = Field(
        default=Quantity(value=0.5, unit="mm"), description="For reaching a target; at most 5 mm"
    )
    safety_factor: Annotated[float, Field(ge=1, le=5)] = Field(
        default=USUAL_SAFETY_FACTOR,
        description="Wanted available torque over required torque. Less gives a warning. Use about 2 for "
        "steppers, because their curves are estimates. A value below 1.5 is reported to the user.",
    )
    wind: Quantity | None = Field(
        default=None,
        description="Speed of a steady wind on the moving parts, e.g. 10 m/s. Default: still air",
    )
    wind_direction: Vec3 = Field(
        default_factory=lambda: [1.0, 0.0, 0.0],
        description="Where the wind blows to, in assembly coordinates",
    )


@dataclass(frozen=True)
class JointMeasures:
    """What one actuated joint did, in rad or m, and seconds."""

    unit: str
    moved: bool
    sustained_speed: float
    peak_speed: float
    low: float
    high: float
    held_low: float
    held_high: float
    settling_time: float | None  # None: it never settled
    torque_safety_factor: float


@dataclass
class ScenarioResult:
    time: np.ndarray  # s
    channels: dict[str, np.ndarray]  # SI units
    checks: list[SimCheck]
    markers: list[SimMarker]
    assumptions: list[str]
    parameters: dict[str, ParamValue]
    measures: dict[str, JointMeasures]

    def measure(
        self, quantity: JointQuantity, joint_id: str, comparator: Literal["eq", "ge", "le"]
    ) -> tuple[ParamValue | None, str]:
        """A measured value, and how it was measured. Where there is a choice, it is the value that is harder
        to pass with: a minimum speed must be sustained, but a maximum also counts brief peaks.
        """
        if joint_id not in self.measures:
            raise NotFound(f"no actuated joint {joint_id!r}", {"known": sorted(self.measures)})
        m = self.measures[joint_id]
        if not m.moved:
            raise ValidationFailed(
                f"the scenario doesn't move joint {joint_id!r}, so it can't show its {quantity}"
            )
        turning = m.unit == "rad"
        shown, most = "deg" if turning else "mm", comparator == "le"

        def length(value: float) -> Quantity:
            return q(round(q(value, m.unit).m_as(shown), 2) + 0.0, shown)

        rounded = f", to the nearest 0.01 {shown}"

        if quantity == "speed":
            value = q(m.peak_speed if most else m.sustained_speed, f"{m.unit}/s").m_as(f"{shown}/s")
            how = "highest speed" if most else f"highest speed kept for {SPEED_WINDOW:g} s under control"
            return q(float(f"{value:.4g}"), f"{shown}/s"), how
        if quantity == "travel":
            if most:
                return length(m.high - m.low), "whole distance covered, overshoot included" + rounded
            return length(
                max(m.held_high - m.held_low, 0.0)
            ), "distance between the furthest positions held" + rounded
        if quantity == "highest_position":
            return length(m.high if most else m.held_high), "highest position" + (
                "" if most else " held"
            ) + rounded
        if quantity == "lowest_position":
            low = m.low if comparator == "ge" else m.held_low
            return length(low), "lowest position" + ("" if comparator == "ge" else " held") + rounded
        if not most and quantity == "settling_time":
            raise ValidationFailed("a settling time can only prove a maximum (comparator `le`)")
        if quantity == "settling_time":
            how = "longest time from the end of a move until the joint stays within tolerance"
            return (None if m.settling_time is None else q(round(m.settling_time, 4), "s")), how
        return round(m.torque_safety_factor, 3), "lowest available torque over required torque"

    @property
    def verdict(self) -> Literal["pass", "fail", "warn"]:
        failed = {c.severity for c in self.checks if not c.passed}
        return "fail" if "error" in failed else "warn" if failed else "pass"

    def positions(self, index: int) -> dict[str, float]:
        """Joint positions in rad or m at one sample."""
        return {n[2:-1]: float(v[index]) for n, v in self.channels.items() if n.startswith("q(")}


def _turning(joint: Joint) -> bool:
    return joint.kind == "revolute"


def _unit(joint: Joint) -> str:
    return "rad" if _turning(joint) else "m"


def _position(joint: Joint, value: Quantity, what: str) -> float:
    """SI position, checked against the unit and the limits of the joint."""
    unit = _unit(joint)
    if not value.is_compatible(unit):
        raise ValidationFailed(f"{what} of joint {joint.id!r} needs a unit compatible with {unit}")
    out = value.m_as(unit)
    if joint.limits:
        low, high = joint.limits.lower.m_as(unit), joint.limits.upper.m_as(unit)
        if not low - 1e-9 <= out <= high + 1e-9:
            raise ValidationFailed(f"{what} {value} is outside the limits of joint {joint.id!r}")
    return out


@dataclass(frozen=True)
class _Leg:
    start: float
    end: float
    origin: float
    target: float
    ramp: float

    def at(self, t: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        """Position, speed and acceleration at times inside the leg."""
        length = self.end - self.start
        peak = (self.target - self.origin) / (length - self.ramp)
        accel = peak / self.ramp
        s = t - self.start
        up, down = s < self.ramp, s > length - self.ramp
        left = length - s
        x = self.origin + peak * (s - self.ramp / 2)
        x = np.where(up, self.origin + accel * s**2 / 2, x)
        x = np.where(down, self.target - accel * left**2 / 2, x)
        v = np.where(up, accel * s, np.where(down, accel * left, peak))
        a = np.where(up, accel, np.where(down, -accel, 0.0))
        return x, v, a


@dataclass
class _Plan:
    joint: Joint
    legs: list[_Leg]
    x: np.ndarray
    v: np.ndarray
    a: np.ndarray
    target: np.ndarray  # where the joint is going, at each time


def _legs(joint: Joint, moves: list[Move], origin: float, gap: float) -> list[_Leg]:
    legs: list[_Leg] = []
    free_at = 0.0
    for move in moves:
        target = _position(joint, move.to, "target")
        start = move.start.m_as("s") if move.start else free_at
        if start < free_at - 1e-9:
            raise ValidationFailed(
                f"a move of joint {joint.id!r} starts at {start:g} s, before the previous one has ended and "
                f"been held ({free_at:g} s)"
            )
        distance, ramp = abs(target - origin), move.ramp.m_as("s")
        if distance == 0:
            raise ValidationFailed(f"a move of joint {joint.id!r} goes nowhere: it is already at {move.to}")
        if ramp <= 0 or (move.duration is None) == (move.speed is None):
            raise ValidationFailed("a move needs a positive ramp, and either duration or speed")
        if move.duration:
            length = move.duration.m_as("s")
            if length <= 0:
                raise ValidationFailed("a move needs a positive duration")
            ramp = min(ramp, length / 2)
        else:
            assert move.speed
            if not move.speed.is_compatible(f"{_unit(joint)}/s"):
                raise ValidationFailed(f"the speed of joint {joint.id!r} needs a unit like {_unit(joint)}/s")
            speed = abs(move.speed.m_as(f"{_unit(joint)}/s"))
            if speed == 0:
                raise ValidationFailed("a move needs a speed above zero")
            ramp = min(ramp, distance / speed)  # a short move only just reaches its speed
            length = distance / speed + ramp
        # Whole time steps, so that the shortest ramp still has samples.
        ramp = max(ramp, 2 * TIMESTEP)
        length = max(length, 2 * ramp)
        legs.append(_Leg(start, start + length, origin, target, ramp))
        origin, free_at = target, start + length + gap
    return legs


def _plan(joint: Joint, legs: list[_Leg], origin: float, time: np.ndarray) -> _Plan:
    x, v, a = np.full_like(time, origin), np.zeros_like(time), np.zeros_like(time)
    target = np.full_like(time, origin)
    for leg in legs:
        inside = (time >= leg.start) & (time < leg.end)
        x[inside], v[inside], a[inside] = leg.at(time[inside])
        x[time >= leg.end] = leg.target
        target[time >= leg.start] = leg.target
    return _Plan(joint, legs, x, v, a, target)


class _Loads:
    """Constant external forces and torques, applied at points that move with their bodies."""

    def __init__(self, assembly: Assembly, model: mujoco.MjModel) -> None:
        transforms = {i.id: i.transform for i in assembly.instances}
        self.model = model
        self.items = []
        for load in assembly.loads:
            if load.kind == "payload":
                continue
            unit = np.array(load.direction) / np.linalg.norm(load.direction or [1])
            vector = unit * load.magnitude.m_as("N" if load.kind == "force" else "N*m")
            point = np.array(load.point.m_as("m")) if load.point else np.zeros(3)
            body = mujoco.mj_name2id(model, mujoco.mjtObj.mjOBJ_BODY, load.instance_id)
            home = to_assembly(transforms[load.instance_id], point)
            force, torque = (vector, np.zeros(3)) if load.kind == "force" else (np.zeros(3), vector)
            self.items.append((body, home, force, torque))

    def apply(self, data: mujoco.MjData) -> np.ndarray:
        out = np.zeros(self.model.nv)
        for body, home, force, torque in self.items:
            point = data.xmat[body].reshape(3, 3) @ home + data.xpos[body]
            mujoco.mj_applyFT(self.model, data, force, torque, point, body, out)
        return out


def _limit(drive: Drive, torque: float, speed: float) -> float:
    """The most torque the drive can put on the joint in the direction of `torque`, at this speed."""
    direction = 1.0 if torque >= 0 else -1.0
    # Losses act against the motor when it drives the load and help it when it is back-driven.
    driving = speed * direction > -_BACK_DRIVE_SPEED
    eta = drive.efficiency if driving else 1 / drive.efficiency
    return available(drive.curve, speed * drive.ratio * direction) * drive.ratio * eta


class Dynamics:
    """The equations of motion in terms of the independent joints."""

    def __init__(
        self,
        assembly: Assembly,
        mech: MechModel,
        parts: Mapping[str, Part] | None = None,
        wind: np.ndarray | None = None,
    ) -> None:
        """With `parts`, the air slows them; without, there is none."""
        self.model = mech.compile()
        self.data = mujoco.MjData(self.model)
        self.loads = _Loads(assembly, self.model)
        self.air = Air(assembly, parts or {}, self.model, wind) if parts else None
        self.c = mech.coupling
        self.full = np.zeros((self.model.nv, self.model.nv))
        self.each = np.zeros(self.model.nv)
        self.damping = self.c.T @ np.diag(self.model.dof_damping) @ self.c
        self.friction = np.abs(self.c).T @ np.array(self.model.dof_frictionloss)
        # Every joint follows exactly one independent joint, so all limits can be moved onto those.
        count = self.c.shape[1]
        self.low, self.high = np.full(count, -inf), np.full(count, inf)
        for n in np.flatnonzero(self.model.jnt_limited):
            j = int(np.flatnonzero(self.c[n])[0])
            ends = sorted(self.model.jnt_range[n] / self.c[n, j])
            self.low[j], self.high[j] = max(self.low[j], ends[0]), min(self.high[j], ends[1])

    def at(self, x: np.ndarray, v: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        """Mass matrix, and the torque that balances gravity, motion, damping and external loads."""
        d = self.data
        d.qpos[:], d.qvel[:] = self.c @ x, self.c @ v
        mujoco.mj_fwdPosition(self.model, d)
        mujoco.mj_fwdVelocity(self.model, d)
        mujoco.mj_fullM(self.model, d, self.full)
        self.each = d.qfrc_bias - d.qfrc_passive - self.loads.apply(d)  # by joint, also the coupled ones
        if self.air:
            self.each -= self.air.apply(d)
        return self.c.T @ self.full @ self.c, self.c.T @ self.each

    def step(
        self, x: np.ndarray, v: np.ndarray, mass: np.ndarray, load: np.ndarray, torque: np.ndarray
    ) -> tuple[np.ndarray, np.ndarray]:
        """Semi-implicit Euler with implicit damping. Dry friction and end stops are impulses, solved joint
        by joint until they agree."""
        h = TIMESTEP
        inverse = np.linalg.inv(mass + h * self.damping)
        v = v + h * inverse @ (torque - load)
        rub, stop = np.zeros_like(v), np.zeros_like(v)
        for _ in range(50):
            change = 0.0
            for j in range(len(v)):
                own = inverse[j, j]
                new = float(np.clip(rub[j] - v[j] / own, -h * self.friction[j], h * self.friction[j]))
                v = v + inverse[:, j] * (new - rub[j])
                change += abs(new - rub[j])
                rub[j] = new
                # The stop's impulse keeps the next position inside the range, and never pulls.
                least, most = (self.low[j] - x[j]) / h, (self.high[j] - x[j]) / h
                free = v[j] - own * stop[j]
                new = (least - free) / own if free < least else (most - free) / own if free > most else 0.0
                v = v + inverse[:, j] * (new - stop[j])
                change += abs(new - stop[j])
                stop[j] = new
            if change < 1e-12:
                break
        return x + h * v, v


def _check_scenario(scenario: Scenario) -> None:
    for value, unit, most in (
        (scenario.angle_tolerance, "deg", 5.0),
        (scenario.length_tolerance, "mm", 5.0),
    ):
        if not value.is_compatible(unit) or not 0 < value.m_as(unit) <= most:
            raise ValidationFailed(f"tolerances must be above 0 and at most {most:g} {unit}")


def _wind(scenario: Scenario) -> np.ndarray:
    if scenario.wind is None:
        return np.zeros(3)
    if not scenario.wind.is_compatible("m/s") or not 0 <= scenario.wind.m_as("m/s") <= 60:
        raise ValidationFailed("the wind needs a speed from 0 to 60 m/s")
    way = np.array(scenario.wind_direction, dtype=float)
    if not np.linalg.norm(way):
        raise ValidationFailed("the direction of the wind can't be 0, 0, 0")
    return way / np.linalg.norm(way) * scenario.wind.m_as("m/s")


def _heat(drive: Drive, torque: np.ndarray, parameters: dict[str, ParamValue]) -> tuple[SimCheck | None, str]:
    """How warm a motor gets if it repeats this run for hours. The torque is at the joint."""
    name = f"The heat of motor {drive.id!r}"
    if drive.warming is None:
        return None, f"{name} isn't known: the library doesn't have enough numbers for it."
    watts = drive.warming.watts(torque / (drive.ratio * drive.efficiency))
    parameters[f"heat({drive.id})"] = q(float(f"{watts:.3g}"), "W")
    hot = drive.warming.temperature(watts)
    if hot is None:
        return (
            None,
            f"{name} is about {watts:.2g} W. Its size isn't in the library, so its temperature isn't known.",
        )
    parameters[f"temperature({drive.id})"] = q(round(hot), "degC")
    note = (
        f"{name}: about {watts:.2g} W, which makes it about {hot:.0f} °C if this run repeats for hours "
        f"in a room of {ROOM:g} °C. A rough estimate: {COOLING:g} W per m² and °C, on its outside only."
    )
    if hot > SOFT:
        note += f" A PLA part that touches it goes soft from about {SOFT:g} °C."
    check = SimCheck(
        name=f"motor {drive.id} stays cool enough",
        expected=q(HOT, "degC"),
        actual=q(round(hot), "degC"),
        passed=hot <= HOT,
        severity="warning",
        message="An estimate for hours of this run. Less current, rests, a heat sink or a larger motor help.",
        joint_id=drive.joint,
    )
    return check, note


def run_scenario(
    assembly: Assembly,
    mech: MechModel,
    scenario: Scenario,
    on_progress: Callable[[float], None] = lambda fraction: None,
    parts: Mapping[str, Part] | None = None,
) -> ScenarioResult:
    """Simulate. With `parts`, whose boxes give their size, the air is part of it. `on_progress` is called
    often and may raise to stop the run."""
    _check_scenario(scenario)
    dynamics = Dynamics(assembly, mech, parts, _wind(scenario))
    by_id = {j.id: j for j in mech.joints}
    drives = {d.joint: d for d in mech.drives}
    if not drives:
        raise ValidationFailed("the assembly has no actuators; add them with assembly_set_actuator")
    for joint_id in [m.joint_id for m in scenario.moves] + [g.joint_id for g in scenario.speed_goals]:
        if joint_id not in drives:
            raise NotFound(f"no actuated joint {joint_id!r}", {"known": sorted(drives)})
    for joint_id in scenario.start_positions:
        if joint_id not in mech.independent:
            raise NotFound(f"no independent joint {joint_id!r}", {"known": sorted(mech.independent)})

    origins = {
        n: _position(by_id[n], scenario.start_positions[n], "start") if n in scenario.start_positions else 0.0
        for n in mech.independent
    }
    gap = scenario.settle + scenario.hold
    legs = {
        n: _legs(by_id[n], [m for m in scenario.moves if m.joint_id == n], origins[n], gap)
        for n in mech.independent
    }
    duration = max(leg.end for some in legs.values() for leg in some) + gap
    if duration > MAX_DURATION:
        raise ValidationFailed(f"the scenario lasts {duration:.1f} s; the most is {MAX_DURATION:g} s")
    steps = round(duration / TIMESTEP) + 1
    time = np.arange(steps) * TIMESTEP
    plans = [_plan(by_id[n], legs[n], origins[n], time) for n in mech.independent]
    x_ref, v_ref, a_ref = (np.array([getattr(p, k) for p in plans]) for k in ("x", "v", "a"))

    driven = [mech.independent.index(d.joint) for d in mech.drives]
    rubbing = dynamics.friction[:, None] * np.sign(v_ref)

    # What the commanded motion needs, from inverse dynamics along the reference itself.
    need, limit_ref = np.zeros((len(driven), steps)), np.zeros((len(driven), steps))
    for k in range(steps):
        if k % _POLL_STEPS == 0:
            on_progress(0.4 * k / steps)
        mass, load = dynamics.at(x_ref[:, k], v_ref[:, k])
        torque = mass @ a_ref[:, k] + load + rubbing[:, k]
        for n, (drive, j) in enumerate(zip(mech.drives, driven, strict=True)):
            need[n, k] = torque[j]
            limit_ref[n, k] = _limit(drive, torque[j], v_ref[j, k])

    # The stepping has x[k] = x[k-1] + h * v[k], so the controller follows speeds and accelerations defined
    # in the same way. With the exact ones it lags by h * a / BANDWIDTH while braking, and dry friction then
    # keeps that error (0.007 deg in a typical move) for good.
    v_step = np.diff(x_ref, axis=1, prepend=x_ref[:, :1]) / TIMESTEP
    a_step = np.diff(v_step, axis=1, append=v_step[:, -1:]) / TIMESTEP

    x, v = x_ref[:, 0].copy(), np.zeros(len(plans))
    pos, vel = np.zeros_like(x_ref), np.zeros_like(x_ref)
    tau, tau_max = np.zeros((len(driven), steps)), np.zeros((len(driven), steps))
    block = np.ix_(driven, driven)
    for k in range(steps):
        if k % _POLL_STEPS == 0:
            on_progress(0.4 + 0.6 * k / steps)
        pos[:, k], vel[:, k] = x, v
        mass, load = dynamics.at(x, v)
        accel = a_step[:, k] + 2 * BANDWIDTH * (v_step[:, k] - v) + BANDWIDTH**2 * (x_ref[:, k] - x)
        # The step applies damping at the new speed, so the controller compensates it there too.
        felt = mass + TIMESTEP * dynamics.damping
        wanted = felt[block] @ accel[driven] + (load + rubbing[:, k])[driven]
        torque = np.zeros(len(plans))
        for n, (drive, j) in enumerate(zip(mech.drives, driven, strict=True)):
            tau_max[n, k] = _limit(drive, wanted[n], v[j])
            tau[n, k] = torque[j] = float(np.clip(wanted[n], -tau_max[n, k], tau_max[n, k]))
        x, v = dynamics.step(x, v, mass, load, torque)
        if not (np.isfinite(x).all() and np.abs(v).max() < 1e6):
            raise ValidationFailed(
                f"the simulation became unstable at {time[k]:.3f} s; check masses, inertias and loads"
            )

    all_pos, all_vel = mech.coupling @ pos, mech.coupling @ vel
    channels = {f"q({j.id})": all_pos[n] for n, j in enumerate(mech.joints)}
    channels |= {f"qd({j.id})": all_vel[n] for n, j in enumerate(mech.joints)}
    for prefix, values in (("tau", tau), ("tau_req", need), ("tau_avail", tau_max)):
        channels |= {f"{prefix}({d.id})": values[n] for n, d in enumerate(mech.drives)}

    checks: list[SimCheck] = []
    markers: list[SimMarker] = []
    measures: dict[str, JointMeasures] = {}
    parameters: dict[str, ParamValue] = {
        "scenario": scenario.name,
        "duration": q(duration, "s"),
        "hold": q(scenario.hold, "s"),
        "safety_factor": scenario.safety_factor,
    }
    for n, (drive, j) in enumerate(zip(mech.drives, driven, strict=True)):
        judge = _Judge(scenario, plans[j], drive, time, pos[j], vel[j])
        checks += [judge.reached(), judge.tracking()]
        stall, marker = judge.stall(tau[n], tau_max[n])
        checks.append(stall)
        markers += [marker] if marker else []
        checks += judge.torque(need[n], limit_ref[n])
        checks += judge.speed_and_travel()
        measures[drive.joint] = judge.measures(need[n], limit_ref[n])
        unit = "deg" if _turning(judge.joint) else "mm"
        low, high = float(judge.x.min()), float(judge.x.max())
        parameters[f"min({drive.joint})"] = q(low, judge.unit).to(unit)
        parameters[f"max({drive.joint})"] = q(high, judge.unit).to(unit)
    heat = [_heat(d, tau[n], parameters) for n, d in enumerate(mech.drives)]
    checks += [c for c, _ in heat if c and not c.passed]
    assumptions = [
        *mech.assumptions,
        *_air_notes(dynamics, scenario),
        *(note for _, note in heat),
        f"Ideal controller: it knows the masses and tracks with a bandwidth of {BANDWIDTH:g} rad/s. "
        "Only the motor's torque-speed curve limits it.",
        "Steppers follow the same model; lost steps show up as a stall or a missed target.",
    ]
    if scenario.safety_factor < USUAL_SAFETY_FACTOR:
        assumptions.insert(
            0,
            f"The wanted torque safety factor was lowered to {scenario.safety_factor:g}; "
            f"the usual minimum is {USUAL_SAFETY_FACTOR:g}.",
        )
    if dynamics.loads.items:
        assumptions.append("External forces and torques keep their direction in assembly coordinates.")
    return ScenarioResult(time, channels, checks, markers, assumptions, parameters, measures)


def _air_notes(dynamics: Dynamics, scenario: Scenario) -> list[str]:
    if not dynamics.air:
        return ["Air isn't in this run, because the size of the moving parts isn't known."]
    windy = scenario.wind is not None and scenario.wind.value > 0
    return [
        ("A steady wind of " + str(scenario.wind) if windy else "Still air")
        + " pushes on the box around each moving part. Real parts are rounder, so this is on the high side. "
        "Lift isn't in it: it can't show whether something flies."
    ]


class _Judge:
    """Pass/fail checks for one actuated joint."""

    def __init__(
        self, scenario: Scenario, plan: _Plan, drive: Drive, time: np.ndarray, x: np.ndarray, v: np.ndarray
    ) -> None:
        self.scenario, self.plan, self.drive, self.time, self.x, self.v = scenario, plan, drive, time, x, v
        self.joint = plan.joint
        self.unit = _unit(self.joint)
        self.shown = "deg" if _turning(self.joint) else "mm"
        tolerance = scenario.angle_tolerance if _turning(self.joint) else scenario.length_tolerance
        self.tolerance = tolerance.m_as(self.unit)

    def _length(self, value: float) -> Quantity:
        return q(value, self.unit).to(self.shown)

    def _check(
        self, what: str, expected: ParamValue, actual: ParamValue, passed: bool, message: str = "",
        severity: Literal["error", "warning"] = "error",
    ) -> SimCheck:  # fmt: skip
        return SimCheck(
            name=f"{self.joint.id}: {what}", expected=expected, actual=actual, passed=passed, message=message,
            severity=severity, joint_id=self.joint.id, refs=[self.drive.id],
        )  # fmt: skip

    def reached(self) -> SimCheck:
        """The largest distance from the target at any time in a hold window, over all moves."""
        s = self.scenario
        name = "reaches and holds its target"
        windows = [(leg.end + s.settle, leg.end + s.settle + s.hold, leg.target) for leg in self.plan.legs]
        if not windows:
            name = "holds its position"
            windows = [(0.0, float(self.time[-1]), float(self.plan.x[0]))]
        errors = []
        for start, end, target in windows:
            inside = (self.time >= start - 1e-9) & (self.time <= end + 1e-9)
            errors.append(float(np.abs(self.x[inside] - target).max()))
        worst = int(np.argmax(errors))
        text = (
            f"Largest distance from {self._length(windows[worst][2])} during {windows[worst][0]:.2f} to "
            f"{windows[worst][1]:.2f} s."
        )
        passed = errors[worst] <= self.tolerance
        return self._check(name, self._length(self.tolerance), self._length(errors[worst]), passed, text)

    def tracking(self) -> SimCheck:
        error = np.abs(self.x - self.plan.x)
        k = int(error.argmax())
        limit = 5 * self.tolerance
        text = f"Largest distance behind the commanded motion, at {self.time[k]:.2f} s."
        actual = float(error[k])
        return self._check("tracking error", self._length(limit), self._length(actual), actual <= limit, text)

    def stall(self, tau: np.ndarray, top: np.ndarray) -> tuple[SimCheck, SimMarker | None]:
        """Full torque for a whole window without new progress. Speed alone would miss a stall, because an
        overloaded arm swings about its balance point instead of standing still."""
        full = (np.abs(tau) >= 0.99 * top) & (np.abs(self.plan.x - self.x) > self.tolerance)
        distance = np.abs(self.plan.target - self.x)
        progress = self.tolerance / 2
        best, best_time, held, goal = inf, 0.0, 0.0, None
        for k in np.flatnonzero(full | np.concatenate([[True], np.diff(self.plan.target) != 0])):
            t = float(self.time[k])
            if self.plan.target[k] != goal:
                goal, best, best_time = self.plan.target[k], inf, t
            if distance[k] < best - progress:
                best, best_time = float(distance[k]), t
            held = held + TIMESTEP if full[k] and (k == 0 or full[k - 1]) else 0.0
            if held > STALL_WINDOW and t - best_time > STALL_WINDOW:
                where = self._length(float(self.x[round(best_time / TIMESTEP)]))
                text = (
                    f"{self.drive.id} stalls at {where}: full torque for {STALL_WINDOW:g} s without progress."
                )
                marker = SimMarker(t=q(best_time, "s"), kind="stall", message=text, ref=self.drive.id)
                return self._check("no stall", "no stall", f"stall at {best_time:.2f} s", False, text), marker
        return self._check("no stall", "no stall", "no stall", True), None

    @staticmethod
    def _load(need: np.ndarray, top: np.ndarray) -> np.ndarray:
        """Required torque as a fraction of the available torque."""
        size = np.abs(need)
        with np.errstate(divide="ignore", invalid="ignore"):
            return np.where(size < 1e-12, 0.0, size / top)

    def torque(self, need: np.ndarray, top: np.ndarray) -> list[SimCheck]:
        """Required against available torque, both at the commanded speed."""
        size, load = np.abs(need), self._load(need, top)
        k = int(load.argmax())
        unit = "N*m" if _turning(self.joint) else "N"
        speed = self._commanded_speed(k)
        text = f"At {self.time[k]:.2f} s, commanded speed {speed}, at the joint after gearing and losses."
        needed, given = q(float(size[k]), unit), q(float(top[k]), unit)
        compared = (
            f"The motion needs {needed.value:.3g} {unit} (`actual`); the motor can give "
            f"{given.value:.3g} {unit} (`expected`, the limit). {text}"
        )
        factor = float(1 / load[k]) if load[k] > 0 else 1e9
        wanted = self.scenario.safety_factor
        return [
            self._check(
                "required torque within available", given, needed, bool(load[k] <= 1), compared,
            ),
            self._check(
                "torque safety factor", wanted, round(factor, 3), factor >= wanted, text, severity="warning"
            ),
        ]  # fmt: skip

    def _commanded_speed(self, k: int) -> Quantity:
        value = q(float(self.plan.v[k]), f"{self.unit}/s").to(f"{self.shown}/s")
        return q(round(value.value, 1), value.unit)

    def _sustained_speed(self) -> float:
        """The highest speed kept for a whole window, in one direction, while following the command. The peak
        would also count an overloaded arm that falls."""
        following = np.abs(self.x - self.plan.x) <= _FOLLOWING[self.unit]
        v = np.where(following, self.v, 0.0)
        windows = np.lib.stride_tricks.sliding_window_view(v, min(len(v), round(SPEED_WINDOW / TIMESTEP) + 1))
        return max(0.0, float(windows.min(axis=1).max()), float((-windows.max(axis=1)).max()))

    def measures(self, need: np.ndarray, top: np.ndarray) -> JointMeasures:
        s, held, settling = self.scenario, [], []
        for n, leg in enumerate(self.plan.legs):
            hold = leg.end + s.settle
            inside = (self.time >= hold - 1e-9) & (self.time <= hold + s.hold + 1e-9)
            held.append((float(self.x[inside].min()), float(self.x[inside].max())))
            # Until the next move starts, or the end.
            until = self.plan.legs[n + 1].start if n + 1 < len(self.plan.legs) else inf
            after = np.flatnonzero((self.time >= leg.end - 1e-9) & (self.time < until - 1e-9))
            outside = after[np.abs(self.x[after] - leg.target) > self.tolerance]
            last = int(outside[-1]) + 1 if len(outside) else int(after[0])
            settling.append(None if last > after[-1] else max(0.0, float(self.time[last]) - leg.end))
        known = [t for t in settling if t is not None]
        worst = float(self._load(need, top).max())
        return JointMeasures(
            unit=self.unit,
            moved=bool(held),
            sustained_speed=self._sustained_speed(),
            peak_speed=float(np.abs(self.v).max()),
            low=float(self.x.min()),
            high=float(self.x.max()),
            # The end of each window that is worse for the claim.
            held_low=min((high for _, high in held), default=0.0),
            held_high=max((low for low, _ in held), default=0.0),
            settling_time=max(known) if known and len(known) == len(settling) else None,
            torque_safety_factor=1 / worst if worst > 0 else 1e9,
        )

    def speed_and_travel(self) -> list[SimCheck]:
        out = []
        for goal in self.scenario.speed_goals:
            if goal.joint_id != self.joint.id:
                continue
            if not goal.min_speed.is_compatible(f"{self.unit}/s"):
                raise ValidationFailed(
                    f"the speed goal of {self.joint.id!r} needs a unit like {self.shown}/s"
                )
            speed = q(self._sustained_speed(), f"{self.unit}/s").to(goal.min_speed.unit)
            passed = speed.value >= goal.min_speed.value * (1 - 1e-3)
            text = f"Highest speed kept for {SPEED_WINDOW:g} s while the joint follows its command."
            out.append(self._check("reaches speed", goal.min_speed, speed, passed, text))
        if self.drive.travel is not None:
            # From the commands: a servo that can't get there would otherwise look fine in the model.
            span = float(np.ptp(self.plan.x)) * self.drive.ratio
            limit = q(self.drive.travel, "rad").to("deg")
            text = "Travel at the servo's own shaft, against what the part allows."
            passed = span <= self.drive.travel * (1 + 1e-6)
            out.append(self._check("within servo travel", limit, q(span, "rad").to("deg"), passed, text))
        return out
