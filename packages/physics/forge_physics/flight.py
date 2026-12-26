# pyright: reportAttributeAccessIssue=false
"""A machine that flies with propellers.

The whole machine is one rigid body that MuJoCo moves through the air. Its propellers turn elsewhere (in the
circuit's process, with their motors), and tell how fast they are for each short time. This works out how
strongly each one pushes, what the air does to the machine, whether it touches the floor, and what a motion
sensor on it feels.

SI units. Speeds of rotors are those of their joints, in rad/s.
"""

import xml.etree.ElementTree as ET
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from math import acos, cos, degrees, hypot, pi, sin
from typing import Literal

import mujoco
import numpy as np
from forge_core.errors import ValidationFailed
from forge_core.schemas import Assembly, Component, Part
from forge_core.units import Quantity

from forge_physics.mjcf import MechModel, to_assembly
from forge_physics.surroundings import AIR_DENSITY, Air

STEP = 0.0005  # s
G = 9.80665
FLOOR_GRIP = 0.6
SIDEWAYS = 0.025
"""How strongly a propeller resists going sideways through the air: a share of its push, for each m/s. In
between of what was measured on small drones (0.02 to 0.05)."""
_BREAKS = 50.0  # rad/s; a propeller that touches something while it turns faster than this breaks
_CONTACT: dict[str, str] = {"solref": "0.008 1", "solimp": "0.9 0.99 0.001", "condim": "4"}
_RIM = 16


@dataclass(frozen=True)
class Propeller:
    """What the library knows about one."""

    diameter: float
    push: float
    """N for each (rad/s)^2, standing still."""
    drag: float
    """N*m for each (rad/s)^2."""
    slips_at: float
    """m/s that it climbs for each rad/s when its blades push nothing any more."""
    strongest: float | None = None
    """N that its maker allows."""


def propeller_of(part: Component) -> Propeller:
    if part.params.get("mechanical_type") != "propeller":
        raise ValidationFailed(f"{part.name} is no propeller")

    def number(name: str) -> float:
        value = part.params.get(name)
        if isinstance(value, bool) or not isinstance(value, int | float):
            raise ValidationFailed(f"the library has no {name} of {part.name}, so its push isn't known")
        return float(value)

    wide, most = part.params.get("diameter"), part.params.get("max_thrust")
    if not isinstance(wide, Quantity):
        raise ValidationFailed(f"the library has no diameter of {part.name}")
    d = wide.m_as("m")
    return Propeller(
        d,
        number("thrust_coefficient") * AIR_DENSITY * d**4 / (2 * pi) ** 2,
        number("torque_coefficient") * AIR_DENSITY * d**5 / (2 * pi) ** 2,
        number("zero_thrust_advance") * d / (2 * pi),
        most.m_as("N") if isinstance(most, Quantity) else None,
    )


@dataclass(frozen=True)
class Rotor:
    """A propeller on a joint that a motor turns."""

    joint: str
    index: int
    """Which of the joints that move by themselves."""
    instance: str
    at: np.ndarray
    axis: np.ndarray
    """Of the joint; the propeller turns counterclockwise when it is seen from there."""
    kind: Literal["ccw", "cw"]
    """The way it has to turn to push along `axis`."""
    propeller: Propeller
    inertia: float

    @property
    def sign(self) -> int:
        return 1 if self.kind == "ccw" else -1


@dataclass(frozen=True)
class Feeler:
    """A motion sensor on the machine. Its own axes are the columns of `axes`, in the assembly."""

    ref: str
    at: np.ndarray
    axes: np.ndarray


@dataclass
class Felt:
    acceleration: np.ndarray = field(default_factory=lambda: np.zeros(3))
    """In g, with gravity: 1 g upwards while it stands still."""
    turning: np.ndarray = field(default_factory=lambda: np.zeros(3))
    """rad/s."""


@dataclass(frozen=True)
class Strike:
    t: float
    what: str
    speed: float
    propeller: bool


CHANNELS = ("x", "y", "z", "qw", "qx", "qy", "qz")


def rotor_drag(drag: float, speed: float) -> tuple[float, float]:
    """How the air brakes a propeller, as the constant part of the load and the damping of its joint: a
    straight line that touches the real curve at this speed."""
    return -drag * speed * abs(speed), 2 * drag * abs(speed)


class Sky:
    """The machine in the air, above a floor. `pieces` are the shapes of each part in mm, as for `Things`."""

    def __init__(
        self,
        assembly: Assembly,
        mech: MechModel,
        parts: Mapping[str, Part],
        pieces: Mapping[str, Sequence[np.ndarray]],
        rotors: Sequence[Rotor],
        feelers: Sequence[Feeler],
        wind: tuple[float, float] = (0.0, 0.0),
    ) -> None:
        self.rotors, self.feelers = list(rotors), list(feelers)
        self.level = 0.0
        self.model = self._model(assembly, mech, pieces)
        self.data = mujoco.MjData(self.model)
        self.air = Air(assembly, self._still(assembly, parts), self.model)
        self.steady = (float(wind[0]), float(wind[1]))
        self.air.wind = np.array([*self.steady, 0.0])
        self.body = self.model.body("#machine").id
        self.mass = float(self.model.body_subtreemass[self.body])
        self.broken: set[str] = set()
        self.strikes: list[Strike] = []
        self.felt = [Felt() for _ in self.feelers]
        self.t = 0.0
        self._touching: dict[str, float] = {}
        self._before = [0.0] * len(self.rotors)
        self.pushes = [0.0] * len(self.rotors)
        """N that each propeller gives now."""
        mujoco.mj_forward(self.model, self.data)
        self.centre = self.data.subtree_com[self.body].copy()
        """Of its mass, in the assembly at the start."""
        self._home = self.data.qpos.copy()
        self._feel(1)

    def _still(self, assembly: Assembly, parts: Mapping[str, Part]) -> dict[str, Part]:
        """The propellers are left out of the drag on boxes: their own numbers have it already."""
        turning = {i.part_id for i in assembly.instances if i.id in {r.instance for r in self.rotors}}
        return {
            k: (v.model_copy(update={"bounding_box": None}) if k in turning else v) for k, v in parts.items()
        }

    def _model(
        self, assembly: Assembly, mech: MechModel, pieces: Mapping[str, Sequence[np.ndarray]]
    ) -> mujoco.MjModel:
        root = ET.fromstring(mech.xml)
        for name in ("actuator", "equality", "sensor", "contact"):
            if (found := root.find(name)) is not None:
                root.remove(found)
        option, world = root.find("option"), root.find("worldbody")
        assert option is not None and world is not None
        option.attrib |= {"timestep": str(STEP), "cone": "elliptic"}
        machine = ET.Element("body", name="#machine")
        ET.SubElement(machine, "freejoint")
        ET.SubElement(machine, "inertial", pos="0 0 0", mass="1e-9", diaginertia="1e-15 1e-15 1e-15")
        for child in list(world):
            world.remove(child)
            machine.append(child)
        world.append(machine)
        for body in machine.iter("body"):
            for joint in body.findall("joint"):
                body.remove(joint)  # what turns on it counts as fixed, but for the spin of the propellers
        assets = ET.SubElement(root, "asset")
        instances, blades = {i.id: i for i in assembly.instances}, {r.instance: r for r in self.rotors}
        lowest = []
        for body in list(machine.iter("body")):
            name = body.get("name") or ""
            if name not in instances:
                continue
            i, r = instances[name], blades.get(name)
            corners = [
                np.array([to_assembly(i.transform, p) for p in piece / 1000])
                for piece in pieces.get(i.part_id, ())
            ]
            if not corners:
                continue
            at = _disc(r, np.concatenate(corners)) if r else np.concatenate(corners)
            lowest.append(float(at[:, 2].min()))
            ET.SubElement(assets, "mesh", name=name, vertex=_n(at.ravel()), inertia="shell")
            # Only the floor can touch it, and against a flat floor the hull of a part is as good as the part.
            ET.SubElement(
                body, "geom", name=name, type="mesh", mesh=name, contype="1", conaffinity="0", mass="0",
                friction=f"{FLOOR_GRIP} 0.005 0.0001", **_CONTACT,  # type: ignore[arg-type]
            )  # fmt: skip
        if not lowest:
            raise ValidationFailed("no part has a shape, so it can't stand anywhere")
        self.level = min(lowest)
        ET.SubElement(
            world, "geom", name="#floor", type="plane", size="0 0 1", pos=f"0 0 {self.level:.7g}",
            contype="0", conaffinity="1", friction=f"{FLOOR_GRIP} 0.005 0.0001", **_CONTACT,  # type: ignore[arg-type]
        )  # fmt: skip
        sensors = ET.SubElement(root, "sensor")
        for n, f in enumerate(self.feelers):
            turned = np.zeros(4)
            mujoco.mju_mat2Quat(turned, f.axes.ravel())
            ET.SubElement(machine, "site", name=f"#{n}", pos=_n(f.at), quat=_n(turned))
            ET.SubElement(sensors, "accelerometer", site=f"#{n}")
            ET.SubElement(sensors, "gyro", site=f"#{n}")
        try:
            return mujoco.MjModel.from_xml_string(ET.tostring(root, encoding="unicode"))
        except ValueError as exc:
            raise ValidationFailed(f"it can't be simulated in the air: {exc}") from exc

    # --- Time

    def on(self, speeds: Sequence[float], ahead: float) -> None:
        """Go on by `ahead` seconds. `speeds` are those of all joints that move by themselves, now."""
        if ahead <= 0:
            return
        d, m = self.data, self.model
        spins = [speeds[r.index] for r in self.rotors]
        # What a motor does to its propeller, it does to the machine the other way round.
        turned = [
            -(r.inertia * (w - b) / ahead + self.drag(r) * w * abs(w)) * r.axis
            for r, w, b in zip(self.rotors, spins, self._before, strict=True)
        ]
        self._before = spins
        steps = max(round(ahead / STEP), 1)
        reaction = np.sum(turned, axis=0) if turned else np.zeros(3)
        spin = np.sum([r.inertia * w * r.axis for r, w in zip(self.rotors, spins, strict=True)], axis=0)
        # Forces change slowly, so they are worked out once, in the frame of the machine.
        mujoco.mj_fwdPosition(m, d)
        mujoco.mj_fwdVelocity(m, d)
        turn, rate = d.xmat[self.body].reshape(3, 3), d.qvel[3:6]
        moving, wind = turn.T @ d.qvel[:3], turn.T @ self.air.wind
        force, torque = np.zeros(3), reaction - _cross(rate, spin)
        for n, (r, w) in enumerate(zip(self.rotors, spins, strict=True)):
            through = moving + _cross(rate, r.at) - wind
            speed = float(r.axis @ through)
            self.pushes[n] = self._push(r, w, speed)
            # The blade that moves against the air pushes more than the other one, and drags more too.
            sideways = -SIDEWAYS * abs(self.pushes[n]) * (through - speed * r.axis)
            force += self.pushes[n] * r.axis + sideways
            torque += _cross(r.at, sideways)
            # Turning propellers are gyroscopes: the machine has to turn their spin along with itself.
            torque += self.pushes[n] * _cross(r.at, r.axis)
        d.qfrc_applied[:] = self.air.apply(d)
        d.qfrc_applied[:3] += turn @ force
        d.qfrc_applied[3:6] += torque
        total = np.zeros(m.nsensordata)
        for _ in range(steps):
            mujoco.mj_step(m, d)
            total += d.sensordata
            self.t += STEP
            if d.ncon:
                self._touches(spins)
        if not np.isfinite(d.qpos).all():
            raise ValidationFailed("the flight became unstable")
        self._feel(steps, total)

    def drag(self, r: Rotor) -> float:
        """N*m for each (rad/s)^2. Of a broken propeller, only a stump is left."""
        return r.propeller.drag * (0.1 if r.joint in self.broken else 1.0)

    def _push(self, r: Rotor, speed: float, climbs: float) -> float:
        """`climbs` is how fast it moves along its axis through the air."""
        if r.joint in self.broken:
            return 0.0
        whole = r.propeller.push * speed * abs(speed) * r.sign
        if abs(speed) < 1:
            return 0.0
        way = 1 if whole > 0 else -1
        climb = climbs * way / (r.propeller.slips_at * abs(speed))
        # Falling into its own wind, a propeller pushes a little more, until the air gets rough.
        return whole * min(max(1 - climb, 0.0), 1.3)

    def _touches(self, spins: Sequence[float]) -> None:
        turning = {r.instance: (r, w) for r, w in zip(self.rotors, spins, strict=True)}
        for c in self.data.contact[: self.data.ncon]:
            name = self.model.geom(int(max(c.geom1, c.geom2, key=self._own))).name
            before = self._touching.get(name, -1.0)
            self._touching[name] = self.t
            if self.t - before < 0.3:
                continue
            speed = float(np.linalg.norm(self.data.cvel[self.body][3:]))
            r, w = turning.get(name, (None, 0.0))
            if r and abs(w) > _BREAKS and r.joint not in self.broken:
                self.broken.add(r.joint)
                self.strikes.append(Strike(self.t, name, speed, True))
            elif self.t > 0.05 and speed > 0.05:
                self.strikes.append(Strike(self.t, name, speed, False))

    def _own(self, geom: int) -> int:
        return int(self.model.geom_bodyid[geom])

    def _feel(self, steps: int, total: np.ndarray | None = None) -> None:
        mean = (self.data.sensordata if total is None else total) / steps
        for n, f in enumerate(self.felt):
            f.acceleration, f.turning = mean[6 * n : 6 * n + 3] / G, mean[6 * n + 3 : 6 * n + 6]

    # --- What a person does

    def restart(self) -> None:
        self.data.qpos[:], self.data.qvel[:] = self._home, 0.0
        self.broken.clear()
        self._touching.clear()

    def blow(self, x: float, y: float) -> None:
        self.air.wind = np.array([x, y, 0.0])

    # --- What it does

    def row(self) -> list[float]:
        return self.data.qpos.tolist()

    @property
    def height(self) -> float:
        """How far it is above where it began, in m."""
        return float(self.data.qpos[2])

    def distance(self, at: np.ndarray, way: np.ndarray) -> float:
        """How far the floor is from a sensor that looks this way, in m."""
        turn = self.data.xmat[self.body].reshape(3, 3)
        down = -float((turn @ way)[2])
        high = float((self.data.xpos[self.body] + turn @ at)[2]) - self.level
        return max(high, 0.0) / down if down > 0.05 else np.inf


def _cross(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    """As numpy's, which takes ten times as long for a single pair."""
    (x, y, z), (u, v, w) = a.tolist(), b.tolist()
    return np.array([y * w - z * v, z * u - x * w, x * v - y * u])


def _n(values: Sequence[float] | np.ndarray) -> str:
    return " ".join(f"{v:.7g}" for v in values)


def _disc(rotor: Rotor, corners: np.ndarray) -> np.ndarray:
    """The space that a turning propeller sweeps, so that it doesn't matter where its blades are."""
    along = (corners - rotor.at) @ rotor.axis
    other = np.eye(3)[int(np.argmin(np.abs(rotor.axis)))]
    a = np.cross(rotor.axis, other)
    a /= np.linalg.norm(a)
    b = np.cross(rotor.axis, a)
    wide = rotor.propeller.diameter / 2
    rim = [cos(2 * pi * k / _RIM) * a + sin(2 * pi * k / _RIM) * b for k in range(_RIM)]
    ends = (float(along.min()), float(along.max()))
    return np.array([rotor.at + wide * p + h * rotor.axis for h in ends for p in rim])


def tilt(quaternion: Sequence[float]) -> float:
    """How far it leans from upright, in degrees."""
    w, x, y, z = np.array(quaternion) / np.linalg.norm(quaternion)
    return degrees(acos(min(max(1 - 2 * (x * x + y * y), -1.0), 1.0)))


# --- Will it fly? ---------------------------------------------------------------------------------


@dataclass(frozen=True)
class MotorData:
    """A brushless motor on its battery."""

    k: float
    ohms: float
    idle: float
    """A, turning freely."""


@dataclass(frozen=True)
class Load:
    throttle: float
    """Share of the battery's voltage; above 1 it can't reach this speed."""
    current: float
    """A from the battery."""
    speed: float


def hover(motor: MotorData, propeller: Propeller, push: float, volts: float) -> Load:
    """What a motor needs for this push, at a battery that gives this voltage."""
    speed = (push / propeller.push) ** 0.5
    amps = propeller.drag * speed**2 / motor.k + motor.idle
    needed = motor.k * speed + motor.ohms * amps
    return Load(needed / volts, amps * needed / volts, speed)


def strongest(motor: MotorData, propeller: Propeller, volts: float) -> tuple[float, float]:
    """The push at full throttle in N, and its current in A."""
    a = motor.ohms * propeller.drag / motor.k
    c = motor.ohms * motor.idle - volts
    speed = (-motor.k + (motor.k**2 - 4 * a * c) ** 0.5) / (2 * a) if c < 0 else 0.0
    return propeller.push * speed**2, propeller.drag * speed**2 / motor.k + motor.idle


def shares(places: Sequence[tuple[float, float]], spins: Sequence[int], weight: float) -> list[float] | None:
    """How strongly each propeller has to push to hold the machine level without turning it round, with the
    least effort. `places` are x and y from the centre of mass, and `spins` which way each one twists the
    machine. None if that isn't possible."""
    rows = np.array([[1.0] * len(places), *zip(*places, strict=True), spins], dtype=float)
    target = np.array([weight, 0, 0, 0])
    found, *_ = np.linalg.lstsq(rows, target, rcond=None)
    if not np.allclose(rows @ found, target, atol=1e-6 * weight):
        return None
    return found.tolist() if min(found) > 0 else None


def drift(rows: np.ndarray) -> float:
    """How far it ended from where it began, seen from above, in m."""
    return hypot(rows[-1, 0] - rows[0, 0], rows[-1, 1] - rows[0, 1])
