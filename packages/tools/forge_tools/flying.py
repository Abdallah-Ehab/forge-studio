"""A machine with propellers that flies: its settings, whether it can fly at all, and what it did in a run."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Annotated, Any, Literal

import numpy as np
from forge_core.errors import ValidationFailed
from forge_core.schemas import Assembly, Circuit, Id, Model, Part, Ref, Vec3
from forge_core.units import LengthVec3, Quantity, q
from forge_electronics.circuit import find_component, quantity
from forge_electronics.live import esc_wires
from forge_parts import get_part
from forge_physics.flight import (
    CHANNELS,
    Feeler,
    G,
    MotorData,
    Rotor,
    Sky,
    Strike,
    drift,
    hover,
    propeller_of,
    shares,
    strongest,
    tilt,
)
from forge_physics.live import LiveJoints
from forge_physics.mjcf import to_assembly
from forge_physics.surroundings import Air
from pydantic import Field, model_validator

CONTROL = "flight:"
RESTART = f"{CONTROL}restart"
WINDS = (f"{CONTROL}wind_x", f"{CONTROL}wind_y")
MOST_WIND = 20.0  # m/s
LEAN = 50.0  # degrees; leaning further than this, a machine near the ground is falling over
_USABLE = 0.8  # of a lithium battery; emptier than this damages it
_HARD = 1.5  # m/s
_REST = 0.03  # m above the start
_OWN = 0.2  # A for a small controller with its sensors


class RotorSetting(Model):
    joint_id: Id = Field(description="The turning joint that carries it")
    propeller: Id = Field(description="Of the parts library, such as tmotor-t1045")
    kind: Literal["ccw", "cw"] = Field(
        description="The way this propeller has to turn, seen from above, to push up. Neighbours must "
        "differ, or the machine spins round"
    )


def _calm() -> Quantity:
    return Quantity(value=0, unit="m/s")


class Flight(Model):
    """Lets a machine with propellers fly. Up is +z of the assembly, and it starts standing on its lowest
    parts."""

    rotors: Annotated[list[RotorSetting], Field(min_length=1, max_length=12)]
    wind_x: Quantity = Field(default_factory=_calm, description="Steady wind along x, up to 20 m/s")
    wind_y: Quantity = Field(default_factory=_calm)

    @model_validator(mode="after")
    def _check(self) -> "Flight":
        if len({r.joint_id for r in self.rotors}) < len(self.rotors):
            raise ValueError("two propellers sit on the same joint")
        for wind in (self.wind_x, self.wind_y):
            if not wind.is_compatible("m/s") or abs(wind.m_as("m/s")) > MOST_WIND:
                raise ValueError(f"the wind needs a speed of at most {MOST_WIND:g} m/s")
        return self


# --- Setting it up --------------------------------------------------------------------------------


def rotors_of(
    flight: Flight, assembly: Assembly, parts: Mapping[str, Part], joints: LiveJoints
) -> list[Rotor]:
    """Raises ValidationFailed, with the reason in words, if one can't work. Also takes the propellers out of
    the friction and the air of the joints, because their own numbers have both."""
    by_id = {j.id: j for j in joints.joints}
    mass = np.array(joints.frozen(joints.start({}), [0.0] * len(joints.independent), 0)["mass"])
    out = []
    for r in flight.rotors:
        joint = by_id.get(r.joint_id)
        if joint is None or joint.child is None or joint.kind != "revolute":
            raise ValidationFailed(f"there is no turning joint {r.joint_id!r} for a propeller")
        if joint.id not in joints.independent:
            raise ValidationFailed(
                f"{joint.id} follows another joint; a propeller needs one that turns by itself"
            )
        if joint.limits:
            raise ValidationFailed(f"{joint.id} has end stops, so a propeller can't turn on it")
        axis = np.array(joint.axis, dtype=float) / np.linalg.norm(joint.axis)
        if axis[2] < 0.7:
            raise ValidationFailed(f"the axis of {joint.id} must point up, along +z")
        n = joints.independent.index(joint.id)
        at = np.array(joint.origin.m_as("m"))
        out.append(
            Rotor(
                joint.id,
                n,
                joint.child,
                at,
                axis,
                r.kind,
                propeller_of(get_part(r.propeller)),
                float(mass[n, n]),
            )
        )
        if joint.friction is None:
            joints.dynamics.friction[n] = 0.0
    blades = {i.part_id for i in assembly.instances if i.id in {r.instance for r in out}}
    slow = {k: v.model_copy(update={"bounding_box": None}) if k in blades else v for k, v in parts.items()}
    joints.dynamics.air = Air(assembly, slow, joints.dynamics.model)
    return out


def feeler_of(
    assembly: Assembly, ref: Ref, instance_id: Id, x_axis: Vec3, z_axis: Vec3, point: LengthVec3
) -> Feeler:
    """A motion sensor on a part of the machine."""
    i = next((i for i in assembly.instances if i.id == instance_id), None)
    if i is None:
        raise ValidationFailed(f"{ref}: there is no part {instance_id!r} in the assembly")
    x, z = np.array(x_axis, dtype=float), np.array(z_axis, dtype=float)
    if not (np.linalg.norm(x) and np.linalg.norm(z)) or abs(x @ z) > 0.02 * np.linalg.norm(
        x
    ) * np.linalg.norm(z):
        raise ValidationFailed(f"{ref}: x_axis and z_axis must be at a right angle to each other")
    zero = to_assembly(i.transform, np.zeros(3))
    x, z = (to_assembly(i.transform, v / np.linalg.norm(v)) - zero for v in (x, z))
    axes = np.column_stack([x, np.cross(z, x), z])
    return Feeler(ref, to_assembly(i.transform, np.array(point.m_as("m"))), axes)


# --- Will it fly? ---------------------------------------------------------------------------------


class RotorCheck(Model):
    joint_id: Id
    motor: Ref
    share: Quantity = Field(description="What it has to push while the machine hovers")
    throttle: float = Field(description="For that, from 0 to 1")
    current: Quantity = Field(description="From the battery, while it hovers")
    most: Quantity = Field(description="What it pushes at full throttle")


class FlyCheck(Model):
    """Worked out from the weight, the propellers, the motors and the battery, without a run."""

    verdict: Literal["yes", "barely", "no", "unknown"]
    says: str
    mass: Quantity = Field(
        description="Of all parts of the assembly. Wires and screws count only if they are in it"
    )
    push: Quantity | None = Field(default=None, description="Of all propellers at full throttle")
    ratio: float | None = Field(default=None, description="That push for each unit of weight. 2 is good")
    throttle: float | None = Field(default=None, description="To hover, on average, from 0 to 1")
    current: Quantity | None = Field(default=None, description="From the battery while it hovers")
    time: Quantity | None = Field(default=None, description="Hovering with 80 % of the battery")
    rotors: list[RotorCheck] = Field(default_factory=list)
    problems: list[str] = Field(default_factory=list)


@dataclass
class _Powered:
    rotor: Rotor
    ref: Ref
    esc: Ref
    motor: MotorData
    way: int


@dataclass
class _Battery:
    ref: Ref
    volts: float
    ohms: float
    amp_hours: float | None
    most: float | None


def _battery(circuit: Circuit, escs: Sequence[Ref]) -> _Battery:
    nets = {(p.ref, p.pin): n for n in circuit.nets for p in n.pins}
    found = set[Ref]()
    for esc in escs:
        net = nets.get((esc, "BAT+"))
        found |= {
            p.ref for p in (net.pins if net else ())
            if get_part(find_component(circuit, p.ref).component_id).params.get("supply_kind") == "source"
        }  # fmt: skip
    if len(found) != 1:
        raise ValidationFailed("the speed controllers need one battery straight at their BAT+")
    c = find_component(circuit, found.pop())
    part = get_part(c.component_id)
    volts = quantity(c, part, "output_voltage", "V")
    if not volts:
        raise ValidationFailed(f"{c.ref} gives no voltage")
    return _Battery(
        c.ref, volts, quantity(c, part, "internal_resistance", "ohm") or 0.0,
        quantity(c, part, "capacity", "A*h"), quantity(c, part, "max_current", "A"),
    )  # fmt: skip


def _powered(rotors: Sequence[Rotor], circuit: Circuit, assembly: Assembly) -> list[_Powered]:
    out = []
    for r in rotors:
        a = next((a for a in assembly.actuators if a.joint_id == r.joint), None)
        if a is None or a.circuit_ref is None or all(c.ref != a.circuit_ref for c in circuit.components):
            raise ValidationFailed(f"no motor of the circuit turns {r.joint}")
        c = find_component(circuit, a.circuit_ref)
        part = get_part(c.component_id)
        if part.params.get("motor_type") != "bldc":
            raise ValidationFailed(
                f"Forge can only work this out for brushless motors, and {c.ref} is {part.name}"
            )
        k, ohms = (
            quantity(c, part, "back_emf_constant", "V*s/rad"),
            quantity(c, part, "winding_resistance", "ohm"),
        )
        if not k or not ohms:
            raise ValidationFailed(f"the library doesn't know enough about {part.name}")
        esc, wires = esc_wires(circuit, c.ref)
        way = 1 if wires in (("U", "V", "W"), ("V", "W", "U"), ("W", "U", "V")) else -1
        motor = MotorData(k, ohms, quantity(c, part, "idle_current", "A") or 0.0)
        out.append(_Powered(r, c.ref, esc, motor, way))
    return out


def _grams(newton: float) -> Quantity:
    return q(round(newton / G * 1000, 0) + 0.0, "gf")


def fly_check(rotors: Sequence[Rotor], circuit: Circuit, assembly: Assembly, joints: LiveJoints) -> FlyCheck:
    """Raises nothing: what isn't known is said in words."""
    joints.frozen(joints.start({}), [0.0] * len(joints.independent), 0)
    mass, centre, _ = joints.whole()
    shown = q(round(mass * 1000, 1), "g")
    try:
        driven = _powered(rotors, circuit, assembly)
        battery = _battery(circuit, [d.esc for d in driven])
    except ValidationFailed as exc:
        return FlyCheck(verdict="unknown", says=f"It isn't known yet: {exc.message}.", mass=shown)
    problems, weight = [], mass * G
    wrong = [d for d in driven if d.way != d.rotor.sign]
    problems += [
        f"{d.ref} turns the wrong way for its propeller, so it pushes down. Swap two of its three wires, "
        "or put the other kind of propeller on it"
        for d in wrong
    ]
    places = [(float(r.at[0] - centre[0]), float(r.at[1] - centre[1])) for r in rotors]
    each = shares(places, [-r.sign for r in rotors], weight)
    if each is None:
        turning = sum(r.sign for r in rotors)
        problems.append(
            "It can't stay level without turning round. "
            + (
                "As many propellers have to turn one way as the other, and neighbours differently"
                if turning
                else "The heavy parts must be between the propellers, with at least four of them around"
            )
        )
        each = [weight / len(rotors)] * len(rotors)
    elif max(each) > 1.25 * min(each):
        problems.append(
            f"The weight isn't in the middle, so {driven[each.index(max(each))].ref} has to push "
            f"{max(each) / min(each):.1f} times as strongly as {driven[each.index(min(each))].ref}. "
            "Move the battery"
        )

    def at_battery(amps: Any) -> tuple[float, float]:
        """The battery's voltage sinks with the current."""
        volts = battery.volts
        for _ in range(60):
            volts = (volts + max(battery.volts - battery.ohms * amps(volts), 0.2 * battery.volts)) / 2
        return volts, amps(volts)

    full, amps_full = at_battery(lambda v: sum(strongest(d.motor, d.rotor.propeller, v)[1] for d in driven))
    pushes = [strongest(d.motor, d.rotor.propeller, full) for d in driven]
    volts, amps = at_battery(
        lambda v: (
            _OWN
            + sum(hover(d.motor, d.rotor.propeller, p, v).current for d, p in zip(driven, each, strict=True))
        )
    )
    loads = [hover(d.motor, d.rotor.propeller, p, volts) for d, p in zip(driven, each, strict=True)]
    ratio = sum(p for p, _ in pushes) / weight
    for d, (push, current) in zip(driven, pushes, strict=True):
        for name, ref in (("motor", d.ref), ("speed controller", d.esc)):
            c = find_component(circuit, ref)
            most = quantity(c, get_part(c.component_id), "max_current", "A")
            if most and current > most:
                problems.append(
                    f"At full throttle the {name} {ref} gets {current:.0f} A, but may only have {most:g} A"
                )
        strong = d.rotor.propeller.strongest
        if strong and push > strong:
            problems.append(
                f"At full throttle the propeller of {d.ref} is loaded beyond what its maker allows"
            )
    if battery.most and amps_full > battery.most:
        problems.append(
            f"At full throttle {battery.ref} gives {amps_full:.0f} A, but may only give {battery.most:g} A"
        )
    heavy = max(x.throttle for x in loads) >= 1
    verdict: Literal["yes", "barely", "no"] = (
        "no" if ratio <= 1 or heavy or wrong else "barely" if ratio < 1.5 else "yes"
    )
    if len(wrong) == 0 and ratio > 1 and shares(places, [-r.sign for r in rotors], weight) is None:
        verdict = "no"
    minutes = battery.amp_hours * _USABLE / amps * 60 if battery.amp_hours and not heavy else None
    says = {
        "yes": f"Yes. At full throttle it pushes {ratio:.1f} times its weight, and it hovers at "
        f"{100 * float(np.mean([x.throttle for x in loads])):.0f} % throttle"
        + (f" for about {minutes:.0f} minutes." if minutes else "."),
        "barely": f"Only just. It pushes {ratio:.1f} times its weight. Below 1.5 it is hard to control, "
        "and 2 is good. Make it lighter, or give it larger propellers.",
        "no": problems[0] + "." if wrong or (problems and ratio > 1 and not heavy) else (
            f"No. It pushes only {ratio:.2g} times its weight. Make it lighter, or give it stronger motors "
            "and larger propellers."
        ),
    }[verdict]  # fmt: skip
    return FlyCheck(
        verdict=verdict, says=says, mass=shown, push=_grams(sum(p for p, _ in pushes)), ratio=round(ratio, 2),
        throttle=round(float(np.mean([x.throttle for x in loads])), 3) if not heavy else None,
        current=q(round(amps, 2), "A") if not heavy else None,
        time=q(round(minutes, 1), "min") if minutes else None,
        rotors=[
            RotorCheck(
                joint_id=d.rotor.joint, motor=d.ref, share=_grams(p), throttle=round(x.throttle, 3),
                current=q(round(x.current, 2), "A"), most=_grams(full_push),
            )
            for d, p, x, (full_push, _) in zip(driven, each, loads, pushes, strict=True)
        ],
        problems=problems,
    )  # fmt: skip


NOTES = [
    "In the air it is one stiff body. Parts that turn on it, except the propellers, don't move its weight "
    "about",
    "Each propeller pushes as its maker measured, less when it climbs, and resists going sideways. Not "
    "worked out: the air near the floor that lifts it a little, propellers that disturb each other, gusts",
    "The motion sensor has no noise. In a real one, the shaking of the motors is far stronger than what it "
    "measures while hovering, so mount it on something soft, turn on its filter, and test without propellers "
    "first",
    "The current of a brushless motor is below zero while it turns the other way round",
    "A propeller that touches the floor breaks. Walls and people aren't there: fly a real one outside, far "
    "from both",
]


# --- In a run -------------------------------------------------------------------------------------


def channels(sky: Sky) -> list[str]:
    return [
        *(f"flight({c})" for c in CHANNELS),
        *(f"push({r.joint})" for r in sky.rotors),
        *(f"throttle({r.joint})" for r in sky.rotors),
    ]


def row(sky: Sky, throttles: Mapping[int, float | None]) -> list[float]:
    return [*sky.row(), *sky.pushes, *(throttles.get(r.index) or 0.0 for r in sky.rotors)]


def controls() -> list[str]:
    return [RESTART, *WINDS]


def check_control(control: str, value: Any) -> None:
    if control not in controls():
        raise ValidationFailed(f"nothing in the flight is called {control!r}", {"known": controls()})
    if control == RESTART:
        if not isinstance(value, bool):
            raise ValidationFailed(f"{control} is true or false")
    elif isinstance(value, bool) or not isinstance(value, int | float) or not abs(value) <= MOST_WIND:
        raise ValidationFailed(f"{control} is a speed in m/s, at most {MOST_WIND:g}")


def operate(sky: Sky, control: str, value: Any) -> None:
    check_control(control, value)
    if control == RESTART:
        if value:
            sky.restart()
        return
    x, y, _ = sky.air.wind
    sky.blow(*((float(value), float(y)) if control == WINDS[0] else (float(x), float(value))))


class FlightPlace(Model):
    x: Quantity
    y: Quantity
    height: Quantity = Field(description="Above where it stood at first")
    turned: Quantity = Field(description="To the left, seen from above")
    leans: Quantity = Field(description="From upright, in any direction")


class StrikeFact(Model):
    at: Quantity
    part: str
    speed: Quantity
    propeller: bool = Field(description="A turning propeller that hit the floor and broke")


class FlightFacts(Model):
    path: list[FlightPlace] = Field(description="Where it was at the `times`")
    highest: Quantity
    flew: Quantity = Field(description="Time in the air")
    took_off: Quantity | None = Field(description="First time more than 3 cm above its start")
    drifted: Quantity = Field(description="How far from its start it is in the end, seen from above")
    leaned: Quantity = Field(description="The most that it leaned")
    fastest: Quantity
    throttle: float = Field(description="On average in the air, from 0 to 1")
    touches: list[StrikeFact] = Field(description="Where it landed or hit the floor")


@dataclass
class Flown:
    """What only the run itself knows."""

    strikes: list[Strike] = field(default_factory=list)
    backwards: list[str] = field(default_factory=list)
    asleep: list[str] = field(default_factory=list)


def _turned(r: np.ndarray) -> float:
    w, x, y, z = r[3:7]
    return float(np.degrees(np.arctan2(2 * (w * z + x * y), 1 - 2 * (y * y + z * z))))


def flight_facts(sky: Sky, rows: np.ndarray, dt: float, marks: Any) -> FlightFacts:
    """`rows` has the columns of `channels`, one row each `dt` seconds."""
    up = rows[:, 2] > _REST
    leans = np.array([tilt(r[3:7]) for r in rows])
    speed = np.linalg.norm(np.diff(rows[:, :3], axis=0), axis=1) / dt if len(rows) > 1 else np.zeros(1)
    speed = np.where(speed > 60, 0, speed)  # it was put back
    n = len(sky.rotors)
    used = rows[up][:, 7 + n : 7 + 2 * n]
    first = np.flatnonzero(up)
    return FlightFacts(
        path=[
            FlightPlace(
                x=q(round(r[0] * 1000, 0) + 0.0, "mm"), y=q(round(r[1] * 1000, 0) + 0.0, "mm"),
                height=q(round(r[2] * 1000, 0) + 0.0, "mm"), turned=q(round(_turned(r), 1) + 0.0, "deg"),
                leans=q(round(float(leans[m]), 1), "deg"),
            )
            for m in marks
            for r in [rows[m]]
        ],
        highest=q(round(max(float(rows[:, 2].max()), 0.0) * 1000, 0), "mm"),
        flew=q(round(float(up.sum()) * dt, 2), "s"),
        took_off=q(round(float(first[0]) * dt, 2), "s") if len(first) else None,
        drifted=q(round(drift(rows) * 1000, 0), "mm"),
        leaned=q(round(float(leans.max()), 1), "deg"),
        fastest=q(round(float(speed.max()), 2), "m/s"),
        throttle=round(float(used.mean()), 3) if used.size else 0.0,
        touches=[
            StrikeFact(
                at=q(round(s.t, 2), "s"), part=s.what, speed=q(round(s.speed, 2), "m/s"),
                propeller=s.propeller,
            )
            for s in sky.strikes[:30]
        ],
    )  # fmt: skip


def flight_problems(facts: FlightFacts, flown: Flown) -> list[str]:
    out = [
        f"The propeller {t.part} hits the floor at {t.at} and breaks" for t in facts.touches if t.propeller
    ]
    hard = [t for t in facts.touches if not t.propeller and t.speed.m_as("m/s") > _HARD]
    if hard:
        out.append(f"It hits the floor at {hard[0].at} with {hard[0].speed}. That is a crash")
    if facts.leaned.m_as("deg") > LEAN:
        out.append(f"It leans {facts.leaned}, so it falls over")
    out += [
        f"{ref} turns the wrong way for its propeller. Swap two of its three wires" for ref in flown.backwards
    ]
    out += [
        f"{ref} never started. A speed controller waits for pulses of 1 ms for a second first, so that "
        "nobody gets hurt"
        for ref in flown.asleep
    ]
    return out
