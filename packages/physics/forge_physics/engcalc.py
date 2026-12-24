"""Engineering hand calculations. Each returns a worked derivation.

Sources are named by section and equation subject, so they can be found in any recent edition:
- Shigley: Budynas & Nisbett, Shigley's Mechanical Engineering Design.
- Hibbeler: R. C. Hibbeler, Engineering Mechanics: Statics / Dynamics.
"""

from math import pi
from typing import Annotated, Literal, Self

from forge_core.errors import ValidationFailed
from forge_core.schemas import Model, TorqueSpeedPoint
from forge_core.units import (
    AngularSpeed,
    Current,
    Duration,
    Length,
    Mass,
    MomentOfInertia,
    Quantity,
    Torque,
    Voltage,
    q,
)
from pydantic import AfterValidator, Field, model_validator

from forge_physics.derivation import CalcResult, Derivation, G
from forge_physics.motors import available, curve_points, top_speed

SHIGLEY_SCREW = "Shigley, Mechanics of Power Screws"
SHIGLEY_GEAR = "Shigley, Gears - General"
SHIGLEY_BELT = "Shigley, Timing Belts"
STATICS = "Hibbeler, Statics"
DYNAMICS = "Hibbeler, Dynamics"
CIRCUITS = "Ohm's law and Joule heating"


def _unit(example: str) -> AfterValidator:
    def check(value: Quantity) -> Quantity:
        if not value.is_compatible(example):
            raise ValueError(f"unit {value.unit!r} is not compatible with {example!r}")
        return value

    return AfterValidator(check)


Angle = Annotated[Quantity, _unit("rad")]
Force = Annotated[Quantity, _unit("N")]
Speed = Annotated[Quantity, _unit("m/s")]
Resistance = Annotated[Quantity, _unit("ohm")]
Power = Annotated[Quantity, _unit("W")]
Charge = Annotated[Quantity, _unit("mA*h")]
ThermalResistance = Annotated[Quantity, _unit("K/W")]
CurrentDensity = Annotated[Quantity, _unit("A/mm^2")]
Efficiency = Annotated[float, Field(gt=0, le=1)]
Fraction = Annotated[float, Field(ge=0, le=1)]
Teeth = Annotated[int, Field(ge=6, le=1000)]


def _positive(**values: Quantity | None) -> None:
    for name, value in values.items():
        if value is not None and value.value <= 0:
            raise ValidationFailed(f"{name} must be positive")


# --- Loads ----------------------------------------------------------------------------------------


class RotaryLoadIn(Model):
    """A mass turned about an axis, e.g. an arm, a camera or a pan platform."""

    kind: Literal["rotary"] = "rotary"
    mass: Mass
    com_distance: Length = Field(description="From the axis to the centre of mass")
    worst_angle: Angle = Field(
        default=Quantity(value=0, unit="deg"),
        description="Angle of the arm above horizontal where gravity torque is largest; 0 is the worst case",
    )
    vertical_axis: bool = Field(default=False, description="True if the axis is vertical: no gravity torque")
    inertia: MomentOfInertia | None = Field(
        default=None, description="About the axis; default treats the mass as a point"
    )
    move_angle: Angle = Field(description="Size of the move")
    move_time: Duration = Field(description="Time for the move")
    ramp_fraction: Annotated[float, Field(gt=0, le=0.5)] = Field(
        default=0.25, description="Share of the time spent accelerating, and again decelerating"
    )
    friction_torque: Torque = Quantity(value=0, unit="N*m")


class LinearLoadIn(Model):
    """A carriage moved along a rail or an incline."""

    kind: Literal["linear"] = "linear"
    mass: Mass
    incline: Angle = Field(default=Quantity(value=0, unit="deg"), description="90 deg is a vertical lift")
    friction_coefficient: Annotated[float, Field(ge=0, le=2)]
    external_force: Force = Quantity(value=0, unit="N")
    distance: Length
    move_time: Duration
    ramp_fraction: Annotated[float, Field(gt=0, le=0.5)] = 0.25


def load_torque(inp: RotaryLoadIn | LinearLoadIn) -> CalcResult:
    _positive(mass=inp.mass, move_time=inp.move_time)
    if isinstance(inp, LinearLoadIn):
        return _linear_load(inp)
    d = Derivation(
        m=inp.mass, g=G, r=inp.com_distance, theta=inp.worst_angle, angle=inp.move_angle, t=inp.move_time,
        k=inp.ramp_fraction, T_f=inp.friction_torque,
    )  # fmt: skip
    if inp.vertical_axis:
        d.assume("The axis is vertical, so gravity gives no torque about it.")
        d.values["T_g"] = q("0 N*m")
    else:
        d.step("T_g", "Gravity torque", "m * g * r * cos(theta)", "N*m", f"{STATICS}: moment of a force")
    if inp.inertia:
        d.values["J"] = inp.inertia
    else:
        d.step("J", "Inertia about the axis", "m * r**2", "kg*m^2", f"{DYNAMICS}: mass moment of inertia")
        d.assume("The load is a point mass at its centre of mass, which underestimates its inertia.")
    d.step("w", "Peak speed", "abs(angle) / (t * (1 - k))", "rad/s", f"{DYNAMICS}: trapezoidal profile")
    d.step("alpha", "Peak acceleration", "w / (k * t)", "rad/s^2", f"{DYNAMICS}: trapezoidal profile")
    d.step("T_a", "Acceleration torque", "J * alpha", "N*m", f"{DYNAMICS}: rotation about a fixed axis")
    d.step("T", "Peak torque at the joint", "abs(T_g) + T_a + T_f", "N*m")
    d.assume("Gravity, acceleration and friction all peak together, which is conservative.")
    return d.result(
        gravity_torque="T_g", inertia="J", acceleration_torque="T_a", peak_torque="T", peak_speed="w"
    )


def _linear_load(inp: LinearLoadIn) -> CalcResult:
    d = Derivation(
        m=inp.mass, g=G, theta=inp.incline, mu=inp.friction_coefficient, F_e=inp.external_force,
        s=inp.distance, t=inp.move_time, k=inp.ramp_fraction,
    )  # fmt: skip
    d.step("F_g", "Weight along the travel", "m * g * sin(theta)", "N", f"{STATICS}: inclined plane")
    d.step("F_f", "Friction", "mu * m * g * cos(theta)", "N", f"{STATICS}: dry friction")
    d.step("v", "Peak speed", "abs(s) / (t * (1 - k))", "m/s", f"{DYNAMICS}: trapezoidal profile")
    d.step("a", "Peak acceleration", "v / (k * t)", "m/s^2", f"{DYNAMICS}: trapezoidal profile")
    d.step("F_a", "Acceleration force", "m * a", "N", f"{DYNAMICS}: Newton's second law")
    d.step("F", "Peak force", "F_g + F_f + F_a + F_e", "N")
    d.assume("Moving up the incline, with every contribution at its peak together.")
    return d.result(
        gravity_force="F_g",
        friction_force="F_f",
        acceleration_force="F_a",
        peak_force="F",
        peak_speed="v",
    )


# --- Drivetrain -----------------------------------------------------------------------------------


class GearDriveIn(Model):
    """A gear or toothed-belt reduction between a motor and a rotary load."""

    kind: Literal["gear", "belt"]
    driver_teeth: Teeth
    driven_teeth: Teeth
    pitch: Length = Field(description="Gears: the module. Belts: the tooth pitch, 2 mm for GT2")
    load_torque: Torque
    load_speed: AngularSpeed
    load_inertia: MomentOfInertia | None = None
    efficiency: Efficiency = Field(
        description="Typically 0.94 to 0.98 per stage for good spur gears or belts"
    )
    allowable_belt_tension: Force | None = None


class LeadScrewIn(Model):
    """A lead screw moving an axial load."""

    kind: Literal["lead_screw"]
    force: Force = Field(description="Axial load, in the raising direction")
    speed: Speed
    pitch_diameter: Length = Field(description="Mean thread diameter; nominal minus half the pitch")
    lead: Length = Field(description="Travel per turn, i.e. pitch times starts")
    friction_coefficient: Annotated[float, Field(ge=0, lt=1)]
    thread_half_angle: Angle = Field(
        default=Quantity(value=15, unit="deg"), description="15 for trapezoidal Tr threads, 0 for square"
    )
    collar_friction: Annotated[float, Field(ge=0, lt=1)] = 0.0
    collar_diameter: Length = Quantity(value=0, unit="mm")


class RackIn(Model):
    """A rack and pinion, or a belt pulled by a pulley, turning rotation into travel."""

    kind: Literal["rack_pinion", "belt_linear"]
    teeth: Teeth
    pitch: Length = Field(description="Rack: the module. Belt: the tooth pitch")
    force: Force
    speed: Speed
    moved_mass: Mass | None = None
    efficiency: Efficiency
    allowable_belt_tension: Force | None = None


def drivetrain(inp: GearDriveIn | LeadScrewIn | RackIn) -> CalcResult:
    if isinstance(inp, LeadScrewIn):
        return _lead_screw(inp)
    return _gear(inp) if isinstance(inp, GearDriveIn) else _rack(inp)


def _gear(inp: GearDriveIn) -> CalcResult:
    _positive(pitch=inp.pitch)
    belt = inp.kind == "belt"
    source = SHIGLEY_BELT if belt else SHIGLEY_GEAR
    d = Derivation(
        N1=inp.driver_teeth, N2=inp.driven_teeth, T_L=inp.load_torque, w_L=inp.load_speed, eta=inp.efficiency
    )
    d.step("i", "Ratio, driver speed to load speed", "N2 / N1", None, f"{source}: speed ratio")
    d.step("T_M", "Torque at the driver", "T_L / (i * eta)", "N*m", f"{source}: power balance")
    d.step("w_M", "Speed of the driver", "w_L * i", "rpm", f"{source}: speed ratio")
    outputs = {"ratio": "i", "driver_torque": "T_M", "driver_speed": "w_M", "driver_pitch_diameter": "d1"}
    if belt:
        d.values["p"] = inp.pitch
        d.step("d1", "Pitch diameter of the driver", "N1 * p / pi", "mm", f"{source}: pitch diameter")
        d.step("F_t", "Belt pull at the driver", "2 * T_M / d1", "N", f"{source}: torque and tension")
        outputs["belt_pull"] = "F_t"
        _belt_check(d, inp.allowable_belt_tension)
    else:
        d.values["m"] = inp.pitch
        d.step("d1", "Pitch diameter of the driver", "m * N1", "mm", f"{source}: module")
        d.step("C", "Centre distance", "m * (N1 + N2) / 2", "mm", f"{source}: centre distance")
        d.step("W_t", "Tangential tooth load", "2 * T_M / d1", "N", f"{source}: transmitted load")
        outputs |= {"centre_distance": "C", "tooth_load": "W_t"}
        if min(inp.driver_teeth, inp.driven_teeth) < 17:
            d.assume(
                "Gears with fewer than 17 teeth at 20 degrees pressure angle are undercut unless shifted."
            )
    if inp.load_inertia:
        d.values["J_L"] = inp.load_inertia
        formula = "J_L / i**2"
        d.step("J_r", "Load inertia seen by the driver", formula, "kg*m^2", f"{DYNAMICS}: kinetic energy")
        outputs["reflected_inertia"] = "J_r"
    d.assume(
        f"Efficiency {inp.efficiency:g} was given, not measured. Backlash and tooth strength aren't checked."
    )
    return d.result(**outputs)


def _belt_check(d: Derivation, limit: Quantity | None) -> None:
    pull = d.quantity("F_t")
    if limit is None:
        d.assume("Belt strength is not checked, because no allowable tension was given.")
        return
    d.check("belt pull", limit, pull.to(limit.unit), pull.m_as("N") <= limit.m_as("N"))


def _lead_screw(inp: LeadScrewIn) -> CalcResult:
    _positive(force=inp.force, pitch_diameter=inp.pitch_diameter, lead=inp.lead)
    d = Derivation(
        F=inp.force, v=inp.speed, d_m=inp.pitch_diameter, l=inp.lead, f=inp.friction_coefficient,
        alpha=inp.thread_half_angle, f_c=inp.collar_friction, d_c=inp.collar_diameter,
    )  # fmt: skip
    d.step(
        "s", "Thread friction, with the flank angle", "f / cos(alpha)", None, f"{SHIGLEY_SCREW}: sec(alpha)"
    )
    d.step("T_c", "Collar friction torque", "F * f_c * d_c / 2", "N*m", f"{SHIGLEY_SCREW}: collar torque")
    d.step(
        "T_R",
        "Torque to raise the load",
        "F * d_m / 2 * (l + pi * s * d_m) / (pi * d_m - s * l) + T_c",
        "N*m",
        f"{SHIGLEY_SCREW}: raising torque",
    )
    d.step(
        "T_L",
        "Torque to lower the load",
        "F * d_m / 2 * (pi * s * d_m - l) / (pi * d_m + s * l) + T_c",
        "N*m",
        f"{SHIGLEY_SCREW}: lowering torque",
    )
    d.step("e", "Efficiency when raising", "F * l / (2 * pi * T_R)", None, f"{SHIGLEY_SCREW}: efficiency")
    d.step("w", "Screw speed", "2 * pi * v / l", "rpm", "Definition of lead")
    holds = d.quantity("T_L").value > 0
    d.assume(
        "Self-locking: the load doesn't drive the screw when the motor is off. Vibration can defeat this."
        if holds
        else "Not self-locking: the load drives the screw back, so the motor or a brake must hold it."
    )
    d.assume(f"Friction coefficient {inp.friction_coefficient:g} was given; it varies with lubrication.")
    out = d.result(
        raising_torque="T_R", lowering_torque="T_L", efficiency="e", screw_speed="w", thread_friction="s"
    )
    out.outputs["self_locking"] = holds
    return out


def _rack(inp: RackIn) -> CalcResult:
    _positive(pitch=inp.pitch)
    belt = inp.kind == "belt_linear"
    source = SHIGLEY_BELT if belt else SHIGLEY_GEAR
    d = Derivation(N=inp.teeth, p=inp.pitch, F=inp.force, v=inp.speed, eta=inp.efficiency)
    formula = "N * p / pi" if belt else "N * p"
    d.step("d1", "Pitch diameter", formula, "mm", f"{source}: pitch diameter")
    d.step("l", "Travel per turn", "pi * d1", "mm", f"{source}: rolling without slip")
    d.step("T", "Torque at the pinion or pulley", "F * d1 / (2 * eta)", "N*m", f"{source}: transmitted load")
    d.step("w", "Speed of the pinion or pulley", "2 * v / d1", "rpm", f"{source}: pitch-line velocity")
    outputs = {"pitch_diameter": "d1", "travel_per_turn": "l", "torque": "T", "speed": "w"}
    if inp.moved_mass:
        d.values["m"] = inp.moved_mass
        formula = "m * (d1 / 2)**2"
        d.step("J_r", "Moved mass seen as inertia", formula, "kg*m^2", f"{DYNAMICS}: kinetic energy")
        outputs["reflected_inertia"] = "J_r"
    if belt:
        d.values["F_t"] = inp.force
        _belt_check(d, inp.allowable_belt_tension)
    d.assume(f"Efficiency {inp.efficiency:g} was given, not measured.")
    d.assume("Not self-locking: the motor must hold the load.")
    return d.result(**outputs)


# --- Motor sizing ---------------------------------------------------------------------------------


class MotorSizingIn(Model):
    """Does a motor, through a gear ratio, meet a load?"""

    load_torque: Torque = Field(description="Peak torque at the load")
    load_speed: AngularSpeed = Field(description="Speed at which that torque is needed")
    load_inertia: MomentOfInertia | None = None
    gear_ratio: Annotated[float, Field(gt=0)] = 1.0
    gear_efficiency: Efficiency = 1.0
    safety_factor: Annotated[float, Field(ge=1, le=10)] = 1.5
    torque_speed_curve: list[TorqueSpeedPoint] = Field(description="At the motor shaft; see calc_motor_curve")
    rotor_inertia: MomentOfInertia | None = None


def motor_sizing(inp: MotorSizingIn) -> CalcResult:
    _positive(load_torque=inp.load_torque)
    curve = curve_points(inp.torque_speed_curve)
    d = Derivation(
        T_L=inp.load_torque,
        w_L=inp.load_speed,
        i=inp.gear_ratio,
        eta=inp.gear_efficiency,
        S=inp.safety_factor,
    )
    d.step("T_M", "Torque needed at the motor", "T_L / (i * eta)", "N*m", f"{SHIGLEY_GEAR}: power balance")
    d.step("w_M", "Speed needed at the motor", "abs(w_L) * i", "rpm", f"{SHIGLEY_GEAR}: speed ratio")
    speed = d.quantity("w_M").m_as("rad/s")
    d.values["T_av"] = q(available(curve, speed), "N*m")
    d.step("T_d", "Design torque", "T_M * S", "N*m")
    d.step("n", "Actual safety factor", "T_av / T_M", None)
    factor = d.number("n")
    d.check(
        "torque at speed",
        d.quantity("T_d"),
        d.quantity("T_av"),
        factor >= inp.safety_factor,
        f"The curve gives {factor:.2f} times the needed torque at {speed * 30 / pi:.0f} rpm; "
        f"{inp.safety_factor:g} is wanted.",
    )
    outputs = {"motor_torque": "T_M", "motor_speed": "w_M", "available_torque": "T_av", "safety_factor": "n"}
    result_extra: dict[str, float] = {}
    span = _ratio_range(inp, curve)
    if span:
        result_extra = {"min_gear_ratio": span[0], "max_gear_ratio": span[1]}
        d.assume(f"Any ratio from {span[0]:.3g} to {span[1]:.3g} would meet the load with this motor.")
    else:
        d.assume("No gear ratio makes this motor meet the load: it lacks the power, not just the torque.")
    if inp.load_inertia:
        d.values["J_L"] = inp.load_inertia
        d.step("J_r", "Load inertia at the motor", "J_L / i**2", "kg*m^2", f"{DYNAMICS}: kinetic energy")
        outputs["reflected_inertia"] = "J_r"
        if inp.rotor_inertia:
            d.values["J_m"] = inp.rotor_inertia
            d.step("k", "Inertia ratio, load to rotor", "J_r / J_m", None)
            outputs["inertia_ratio"] = "k"
    out = d.result(**outputs)
    out.outputs |= result_extra
    return out


def _ratio_range(inp: MotorSizingIn, curve: list[tuple[float, float]]) -> tuple[float, float] | None:
    """Gear ratios for which the curve gives the design torque. The set is an interval for the concave or
    falling curves of real motors; it is searched on a fine grid."""
    need = inp.load_torque.m_as("N*m") * inp.safety_factor / inp.gear_efficiency
    speed = abs(inp.load_speed.m_as("rad/s"))
    low = need / max(t for _, t in curve)
    high = curve[-1][0] / speed if speed else 1000 * low
    if high < low:
        return None
    count = 2000
    ratios = [low * (high / low) ** (n / count) for n in range(count + 1)] if high > low else [low]
    good = [r for r in ratios if top_speed(curve, need / r * (1 - 1e-9)) >= speed * r * (1 - 1e-9)]
    return (good[0], good[-1]) if good else None


# --- Electrical -----------------------------------------------------------------------------------


class PowerLoad(Model):
    name: str
    voltage: Voltage
    current: Current = Field(description="Peak current of one unit")
    quantity: Annotated[int, Field(ge=1)] = 1
    duty: Fraction = Field(default=1.0, description="Share of the time it draws that current")


class PowerBudgetIn(Model):
    loads: Annotated[list[PowerLoad], Field(min_length=1, max_length=50)]
    supply_voltage: Voltage
    supply_current: Current = Field(description="Rated output of the supply")
    converter_efficiency: Efficiency = Field(
        default=0.85, description="For loads whose voltage differs from the supply's"
    )
    margin: Annotated[float, Field(ge=1, le=5)] = Field(default=1.25, description="Wanted headroom factor")


def power_budget(inp: PowerBudgetIn) -> CalcResult:
    _positive(supply_voltage=inp.supply_voltage, supply_current=inp.supply_current)
    d = Derivation(V_s=inp.supply_voltage, I_s=inp.supply_current, eta=inp.converter_efficiency, S=inp.margin)
    peaks, means = [], []
    for n, load in enumerate(inp.loads, 1):
        d.values |= {f"V{n}": load.voltage, f"I{n}": load.current, f"n{n}": load.quantity, f"D{n}": load.duty}
        direct = abs(load.voltage.m_as("V") - inp.supply_voltage.m_as("V")) < 0.01 * inp.supply_voltage.m_as(
            "V"
        )
        formula = f"n{n} * V{n} * I{n}" + ("" if direct else " / eta")
        d.step(f"P{n}", f"Peak input power: {load.name}", formula, "W", CIRCUITS)
        peaks.append(f"P{n}")
        means.append(f"P{n} * D{n}")
    d.step("P", "Total peak power", " + ".join(peaks), "W")
    d.step("P_avg", "Total average power", " + ".join(means), "W")
    d.step("I", "Peak supply current", "P / V_s", "A", CIRCUITS)
    d.step("n", "Headroom", "I_s / I", None)
    d.step("I_n", "Supply current wanted", "I * S", "A")
    d.check("supply current", d.quantity("I_n"), inp.supply_current, d.number("n") >= inp.margin)
    d.assume("All loads peak at the same time.")
    d.assume(f"Loads at another voltage run through a converter of efficiency {inp.converter_efficiency:g}.")
    return d.result(peak_power="P", average_power="P_avg", peak_current="I", headroom="n")


class WireIn(Model):
    current: Current
    length: Length = Field(description="One way; the return wire is included")
    supply_voltage: Voltage
    max_drop: Fraction = Field(default=0.03, description="Allowed share of the supply voltage")
    max_current_density: CurrentDensity = Field(
        default=Quantity(value=5, unit="A/mm^2"),
        description="A cautious value for hook-up wire in air; check the wire's own rating",
    )
    awg: Annotated[int, Field(ge=0, le=40)] | None = Field(
        default=None, description="Gauge to check; default finds the thinnest that works"
    )


COPPER = Quantity(value=1.724e-8, unit="ohm*m")


def _wire(inp: WireIn, gauge: int) -> Derivation:
    d = Derivation(
        I=inp.current, L=inp.length, V=inp.supply_voltage, n=gauge, rho=COPPER, k=inp.max_drop,
        d0=q("0.127 mm"), J_max=inp.max_current_density,
    )  # fmt: skip
    d.step("d", f"Diameter of AWG {gauge}", "d0 * 92**((36 - n) / 39)", "mm", "ASTM B258: AWG definition")
    d.step("A", "Copper area", "pi * d**2 / 4", "mm^2")
    d.step("R", "Resistance, there and back", "rho * 2 * L / A", "mohm", "IEC 60028: annealed copper, 20 C")
    d.step("dV", "Voltage drop", "I * R", "V", CIRCUITS)
    d.step("dV_max", "Allowed drop", "k * V", "V")
    d.step("J", "Current density", "I / A", "A/mm^2")
    d.step("P", "Heat in the wire", "I**2 * R", "W", CIRCUITS)
    drop, limit = d.quantity("dV"), d.quantity("dV_max")
    d.check("voltage drop", limit, drop, drop.value <= limit.value)
    density = d.quantity("J")
    allowed = inp.max_current_density.to("A/mm^2")
    d.check("current density", allowed, density, density.value <= allowed.value)
    d.assume("Copper at 20 C. Resistance rises about 0.4 % per degree. Connectors aren't included.")
    return d


def wire_gauge(inp: WireIn) -> CalcResult:
    _positive(current=inp.current, length=inp.length, supply_voltage=inp.supply_voltage)
    gauge = inp.awg if inp.awg is not None else 30
    d = _wire(inp, gauge)
    while inp.awg is None and gauge > 0 and not all(c.passed for c in d.checks):
        gauge -= 2  # common gauges are even
        d = _wire(inp, gauge)
    out = d.result(diameter="d", area="A", resistance="R", voltage_drop="dV", dissipation="P")
    out.outputs["awg"] = gauge
    return out


class HeatIn(Model):
    """Temperature of a part that turns electrical power into heat."""

    current: Current | None = Field(default=None, description="RMS current; give with resistance")
    resistance: Resistance | None = None
    paths: Annotated[int, Field(ge=1, le=12)] = Field(
        default=1, description="Equal conducting paths, e.g. 2 phases of a stepper"
    )
    power: Power | None = Field(default=None, description="Instead of current and resistance")
    thermal_resistance: ThermalResistance = Field(description="Junction or winding to ambient")
    ambient: Quantity = Quantity(value=25, unit="degC")
    max_temperature: Quantity

    @model_validator(mode="after")
    def _source(self) -> Self:
        if (self.power is None) == (self.current is None or self.resistance is None):
            raise ValueError("give either power, or both current and resistance")
        for t in (self.ambient, self.max_temperature):
            if not t.is_compatible("kelvin"):
                raise ValueError(f"{t.unit!r} is not a unit of temperature")
        return self


def heat(inp: HeatIn) -> CalcResult:
    # Kelvin inside: pint refuses to add offset units such as degC.
    d = Derivation(R_th=inp.thermal_resistance, T_a=inp.ambient.to("kelvin"))
    if inp.power:
        d.values["P"] = inp.power
    else:
        assert inp.current and inp.resistance
        d.values |= {"I": inp.current, "R": inp.resistance, "n": inp.paths}
        d.step("P", "Power turned into heat", "n * I**2 * R", "W", CIRCUITS)
    d.step("dT", "Temperature rise", "P * R_th", "kelvin", "Thermal Ohm's law, steady state")
    d.step("T", "Temperature", "T_a + dT", "kelvin")
    d.values["T_C"] = d.quantity("T").to("degC")
    limit = inp.max_temperature.to("degC")
    d.check("temperature", limit, d.quantity("T_C"), d.quantity("T_C").value <= limit.value)
    d.assume("Steady state, still air, and resistance at its given value although it rises with temperature.")
    return d.result(power="P", temperature_rise="dT", temperature="T_C")
