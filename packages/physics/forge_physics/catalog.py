"""Mechanism and actuator types with trade-off profiles.

Scores compare the types with each other. They are engineering judgement, not measurements, and must be shown
as such. Numbers for a real design come from the calculators and from the parts library.
"""

from typing import Annotated, Literal

from forge_core.schemas import Component, Model
from forge_parts import all_parts
from pydantic import Field

Score = Annotated[int, Field(ge=0, le=10)]
SCORES_NOTE = "Scores run from 0 (worst) to 10 (best). They are engineering judgement, not measured values."


class MechanismProfile(Model):
    """0 (worst) to 10 (best), so 10 for cost means cheap and 10 for noise means quiet."""

    precision: Score
    speed: Score
    force: Score
    backlash: Score
    self_locking: Score
    noise: Score
    cost: Score
    complexity: Score
    printability: Score


class ActuatorProfile(Model):
    """0 (worst) to 10 (best), so 10 for cost means cheap and 10 for complexity means simple."""

    precision: Score
    speed: Score
    torque_density: Score
    holding: Score
    efficiency: Score
    noise: Score
    cost: Score
    complexity: Score


MechanismId = Literal[
    "lead_screw", "ball_screw", "belt_linear", "rack_pinion", "crank_slider", "cam",
    "direct_drive", "spur_gear", "planetary_gear", "worm_gear", "belt_reduction",
]  # fmt: skip


class Mechanism(Model):
    id: MechanismId
    name: str
    conversion: Literal["rotary_to_linear", "rotary_to_rotary"]
    summary: str
    profile: MechanismProfile
    self_locking: Literal["yes", "no", "depends"]
    pros: list[str]
    cons: list[str]
    use_when: str
    calculator: str | None = Field(description="Tool and `kind` that computes it")
    generators: list[str] = Field(description="cad_list_generators entries that build its parts")


def _m(
    id: MechanismId, name: str, conversion: Literal["rotary_to_linear", "rotary_to_rotary"], summary: str,
    scores: tuple[int, int, int, int, int, int, int, int, int], locking: Literal["yes", "no", "depends"],
    pros: list[str], cons: list[str], use_when: str, calculator: str | None, generators: list[str],
) -> Mechanism:  # fmt: skip
    profile = MechanismProfile(**dict(zip(MechanismProfile.model_fields, scores, strict=True)))
    return Mechanism(
        id=id, name=name, conversion=conversion, summary=summary, profile=profile, self_locking=locking,
        pros=pros, cons=cons, use_when=use_when, calculator=calculator, generators=generators,
    )  # fmt: skip


# Score order: precision, speed, force, backlash, self_locking, noise, cost, complexity, printability.
MECHANISMS: list[Mechanism] = [
    _m(
        "lead_screw", "Lead screw", "rotary_to_linear",
        "A nut travels along a turning threaded rod.",
        (7, 3, 8, 5, 7, 7, 8, 8, 4), "depends",
        ["High force from a small motor", "Can hold its load without power", "Cheap and compact"],
        ["Slow, and long screws whip at speed", "Friction wastes much of the power", "The nut wears"],
        "Slow, precise or vertical motion. Check self-locking: a T8 screw with 8 mm lead usually is not.",
        "calc_drivetrain, kind lead_screw",
        ["lead_screw", "lead_screw_nut", "shaft_coupler", "radial_bearing"],
    ),
    _m(
        "ball_screw", "Ball screw", "rotary_to_linear",
        "A screw whose nut rolls on recirculating balls.",
        (9, 6, 9, 9, 1, 5, 2, 5, 0), "no",
        ["Very efficient", "Precise, with little or no play when preloaded", "Long life at high load"],
        ["Expensive", "Falls under gravity without a brake", "Needs lubrication and clean surroundings"],
        "Precise motion under high load, where the budget allows it.",
        "calc_drivetrain, kind lead_screw", [],
    ),
    _m(
        "belt_linear", "Toothed belt and pulley", "rotary_to_linear",
        "A carriage clamped to a toothed belt that a pulley pulls.",
        (6, 9, 4, 7, 0, 8, 9, 7, 6), "no",
        ["Fast over long distances", "Quiet and cheap", "Tolerates misalignment"],
        ["Belt stretch limits stiffness", "Needs tensioning", "Doesn't hold a load without power"],
        "Fast, light, long travel: camera sliders and printer axes.",
        "calc_drivetrain, kind belt_linear", ["gt2_pulley", "belt_loop", "radial_bearing"],
    ),
    _m(
        "rack_pinion", "Rack and pinion", "rotary_to_linear",
        "A gear rolls along a straight toothed bar.",
        (5, 8, 7, 3, 0, 4, 6, 7, 8), "no",
        ["Unlimited travel by joining racks", "Stiff over long travel", "Printable"],
        ["Backlash unless preloaded", "Noisier than a belt", "Doesn't hold a load without power"],
        "Long travel with more force than a belt can take.",
        "calc_drivetrain, kind rack_pinion", ["spur_gear"],
    ),
    _m(
        "crank_slider", "Crank and slider", "rotary_to_linear",
        "A crank and a connecting rod push a slider back and forth.",
        (4, 8, 5, 6, 1, 6, 9, 6, 9), "no",
        ["Continuous rotation gives repeated strokes", "No reversing of the motor", "Simple printed parts"],
        ["Fixed stroke", "Speed and force vary through the stroke", "Needs a position model for control"],
        "Repeated strokes of fixed length: pumps, shakers, feeders.",
        None, ["shaft", "radial_bearing"],
    ),
    _m(
        "cam", "Cam and follower", "rotary_to_linear",
        "A shaped disc pushes a follower through a fixed motion.",
        (6, 6, 4, 7, 4, 5, 7, 4, 7), "depends",
        ["Any motion profile, set by the shape", "Dwell without control effort"],
        ["Short stroke", "A new motion needs a new cam", "Contact wears and needs a return spring"],
        "A fixed, repeated short motion with dwells.",
        None, ["shaft", "radial_bearing"],
    ),
    _m(
        "direct_drive", "Direct drive", "rotary_to_rotary",
        "The motor shaft turns the load without a reduction.",
        (8, 9, 2, 10, 0, 9, 10, 10, 9), "no",
        ["No play and no gear noise", "Fewest parts", "Full motor speed"],
        ["The motor must supply the whole torque", "Load inertia acts on the motor in full"],
        "Light or balanced loads whose torque is well inside what the motor gives.",
        "calc_motor_sizing with gear_ratio 1", ["shaft_coupler", "servo_horn"],
    ),
    _m(
        "spur_gear", "Spur gear reduction", "rotary_to_rotary",
        "Two or more meshing cylindrical gears.",
        (6, 7, 7, 4, 1, 4, 8, 7, 8), "no",
        ["Efficient", "Printable with standard involute teeth", "Simple to calculate"],
        ["Backlash", "Audible at speed", "About 6:1 at most per stage before gears get large"],
        "Trading speed for torque at low cost, up to about 6:1 per stage.",
        "calc_drivetrain, kind gear", ["spur_gear", "shaft", "radial_bearing"],
    ),
    _m(
        "planetary_gear", "Planetary gearbox", "rotary_to_rotary",
        "Planet gears share the load around a central sun gear.",
        (7, 7, 9, 6, 1, 5, 4, 3, 5), "no",
        ["High torque in a small, coaxial package", "Efficient", "Sold ready-made for NEMA motors"],
        ["Many parts", "More expensive than spur gears", "Some backlash unless a precision type"],
        "High ratios in line with the motor.",
        "calc_motor_sizing with its ratio and efficiency", [],
    ),
    _m(
        "worm_gear", "Worm gear", "rotary_to_rotary",
        "A screw-like worm turns a wheel at right angles.",
        (6, 2, 8, 5, 8, 8, 5, 5, 4), "depends",
        ["Large ratio in one stage", "Often holds its load without power", "Quiet"],
        ["Friction wastes much of the power", "Runs warm", "Slow output"],
        "Slow axes that must stay put when unpowered.",
        "calc_motor_sizing with its ratio and efficiency", [],
    ),
    _m(
        "belt_reduction", "Toothed belt reduction", "rotary_to_rotary",
        "A small pulley drives a larger one through a toothed belt.",
        (7, 8, 5, 8, 0, 8, 8, 7, 6), "no",
        ["Quiet and nearly free of play", "Lets the motor sit away from the axis", "Damps vibration"],
        ["Large pulley for a high ratio", "Needs tensioning", "Small pulleys slip teeth under high torque"],
        "Quiet reductions up to about 5:1, such as camera pan axes.",
        "calc_drivetrain, kind belt", ["gt2_pulley", "belt_loop"],
    ),
]  # fmt: skip


ActuatorKind = Literal["dc_brushed", "bldc", "stepper", "hobby_servo", "smart_servo", "linear"]
_MOTOR_TYPES: dict[ActuatorKind, set[str]] = {
    "dc_brushed": {"dc_brushed"},
    "bldc": {"bldc"},
    "stepper": {"stepper_bipolar", "stepper_unipolar"},
    "hobby_servo": {"hobby_servo"},
    "smart_servo": {"smart_servo"},
    "linear": {"linear_actuator"},
}


class ActuatorType(Model):
    id: ActuatorKind = Field(description="Matches Actuator.kind")
    name: str
    summary: str
    profile: ActuatorProfile
    needs: list[str] = Field(description="Driver, feedback and signals")
    pros: list[str]
    cons: list[str]
    use_when: str


def _a(
    id: ActuatorKind, name: str, summary: str, scores: tuple[int, int, int, int, int, int, int, int],
    needs: list[str], pros: list[str], cons: list[str], use_when: str,
) -> ActuatorType:  # fmt: skip
    profile = ActuatorProfile(**dict(zip(ActuatorProfile.model_fields, scores, strict=True)))
    return ActuatorType(
        id=id,
        name=name,
        summary=summary,
        profile=profile,
        needs=needs,
        pros=pros,
        cons=cons,
        use_when=use_when,
    )


# Score order: precision, speed, torque_density, holding, efficiency, noise, cost, complexity.
ACTUATORS: list[ActuatorType] = [
    _a(
        "dc_brushed", "Brushed DC gearmotor", "A simple motor that spins when powered, usually geared.",
        (3, 8, 6, 3, 6, 4, 9, 7), ["H-bridge driver", "Encoder or limit switches for position control"],
        ["Cheap", "High torque for its size with a gearbox", "Simple to drive"],
        ["No position without a sensor", "Brushes and small gears wear", "Gearbox play"],
        "Wheels, pumps and axes that have their own position sensor.",
    ),
    _a(
        "bldc", "Brushless motor", "A three-phase motor with electronic commutation.",
        (8, 10, 9, 4, 9, 9, 4, 2), ["Three-phase FOC driver", "Encoder for position control"],
        ["Smooth and quiet", "Efficient, high power for its size", "Long life"],
        ["Needs an encoder and a tuned controller", "Low torque without gearing", "Costly electronics"],
        "Smooth gimbals and fast, efficient axes.",
    ),
    _a(
        "stepper", "Stepper motor", "Moves in fixed steps and holds its position while powered.",
        (8, 4, 5, 9, 2, 5, 7, 8), ["Step/direction driver", "Limit switch for homing"],
        ["Positions without a sensor", "Strong at low speed and standstill", "Easy to control"],
        ["Loses steps silently when overloaded", "Torque falls quickly with speed", "Draws current at rest"],
        "Precise, moderate-speed axes with a known load.",
    ),
    _a(
        "hobby_servo", "Hobby servo", "Motor, gearbox and position control in one case, set by a pulse.",
        (5, 6, 7, 6, 5, 3, 9, 10), ["One PWM signal", "5 to 6 V supply able to give the stall current"],
        ["Position control built in", "No driver or homing", "Very cheap"],
        ["Limited travel, often 120 to 180 degrees", "Audible, with some play", "Reports nothing back"],
        "Light axes with limited travel. Check the travel first.",
    ),
    _a(
        "smart_servo", "Smart servo", "A servo on a serial bus that reports position, load and temperature.",
        (8, 6, 7, 7, 6, 5, 4, 7), ["Serial bus interface", "Supply for its voltage range"],
        ["Reports position and load", "Daisy-chained wiring", "Tunable control"],
        ["Costs far more than a hobby servo", "Needs a protocol library"],
        "Robot joints that need feedback or more than hobby-servo precision.",
    ),
    _a(
        "linear", "Linear actuator", "A motor, gearbox and screw in one rod that extends.",
        (5, 2, 8, 9, 3, 4, 4, 9), ["H-bridge driver, or a servo signal for some types"],
        ["Ready-made linear motion", "Usually holds its load without power", "Built-in limits"],
        ["Slow", "Fixed stroke", "Limited duty cycle"],
        "Pushing or lifting slowly over a fixed stroke.",
    ),
]  # fmt: skip


def mechanisms(conversion: Literal["rotary_to_linear", "rotary_to_rotary"] | None = None) -> list[Mechanism]:
    return [m for m in MECHANISMS if conversion in (None, m.conversion)]


def actuator_parts(kind: ActuatorKind) -> list[Component]:
    """Library parts of this type, verified ones first."""
    found = [p for p in all_parts() if p.params.get("motor_type") in _MOTOR_TYPES[kind]]
    return sorted(found, key=lambda p: (p.verification != "verified", p.id))
