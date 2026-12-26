# pyright: reportAttributeAccessIssue=false
"""What the world around a machine does to it: air, rubbing joints, and motors that get warm.

These are estimates from simple shapes and typical numbers, and each run says which ones it used.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from math import sqrt

import mujoco
import numpy as np
from forge_core.schemas import Assembly, Component, Part, Transform
from forge_core.units import Quantity

AIR_DENSITY = 1.2  # kg/m^3, at 20 degC and sea level
DRAG = 1.2  # a flat plate that faces the wind; a cube has about 1.05 and a ball about 0.5
_ACROSS = 3  # patches along each side of a part's box, so that the tip of an arm feels more than its root

DRY_FRICTION = 0.3  # friction coefficient of plastic that rubs on plastic or steel without grease
SHAFT_RADIUS = 0.0025  # m

ROOM = 25.0  # degC
COOLING = 10.0  # W/(m^2*K) from a warm body to still air, radiation included; 5 to 15 is common
HOT = 80.0  # degC on the case of a motor
SOFT = 55.0  # degC at which printed PLA goes soft; see material_strength.yaml
_FRAMES = {"NEMA14": 0.0352, "NEMA17": 0.0423, "NEMA23": 0.0564}  # m, width of the body


def _turned(transform: Transform) -> np.ndarray:
    out = np.zeros(9)
    mujoco.mju_quat2Mat(out, np.array(transform.rotation) / np.linalg.norm(transform.rotation))
    return out.reshape(3, 3)


# --- Air ------------------------------------------------------------------------------------------


class Air:
    """Drag on the moving parts. Each part counts as its bounding box, cut into small plates that the air
    pushes on squarely. Parts don't shelter each other."""

    def __init__(
        self,
        assembly: Assembly,
        parts: Mapping[str, Part],
        model: mujoco.MjModel,
        wind: np.ndarray | None = None,
    ) -> None:
        self.model = model
        self.wind = np.zeros(3) if wind is None else wind
        self.bodies: list[int] = []
        self.unknown: list[str] = []
        points, normals, areas = [], [], []
        for i in assembly.instances:
            body = mujoco.mj_name2id(model, mujoco.mjtObj.mjOBJ_BODY, i.id)
            if model.body_weldid[body] == 0:
                continue  # it stands still
            box = parts[i.part_id].bounding_box
            if box is None:
                self.unknown.append(i.id)
                continue
            low, high = np.array(box.min.m_as("m")), np.array(box.max.m_as("m"))
            turn, middle, size = _turned(i.transform), (low + high) / 2, high - low
            at, way, area = [], [], []
            steps = (np.arange(_ACROSS) + 0.5) / _ACROSS - 0.5
            for axis in range(3):
                a, b = (axis + 1) % 3, (axis + 2) % 3
                for s in steps:
                    for t in steps:
                        p = middle.copy()
                        p[a] += s * size[a]
                        p[b] += t * size[b]
                        at.append(turn @ p + np.array(i.transform.translation.m_as("m")))
                        way.append(turn[:, axis])
                        area.append(size[a] * size[b] / _ACROSS**2)
            self.bodies.append(body)
            points.append(at)
            normals.append(way)
            areas.append(area)
        self.ids = np.array(self.bodies, dtype=int)
        if not self.bodies:
            return
        # In the frame of a body, how fast the air hits each plate squarely is linear in the body's motion.
        # So these matrices, worked out once, give the speeds and also add up the pushes.
        way = np.array(normals)
        self.plates = np.concatenate([way, np.cross(np.array(points), way)], axis=2)
        self.weights = 0.5 * AIR_DENSITY * DRAG * np.array(areas)[..., None]
        self.roots = model.body_rootid[self.ids]

    def apply(self, data: mujoco.MjData) -> np.ndarray:
        """The generalised force of the air. Needs the position and speed of every body."""
        out = np.zeros(self.model.nv)
        if not self.bodies or not (self.wind.any() or data.qvel.any()):
            return out
        turn = data.xmat[self.ids].reshape(-1, 3, 3)
        moving = data.cvel[self.ids]  # turning, then the speed at the centre of mass of the whole chain
        spin = moving[:, :3]
        x, y, z = (data.xpos[self.ids] - data.subtree_com[self.roots]).T
        a, b, c = spin.T
        origin = moving[:, 3:] + np.stack([b * z - c * y, c * x - a * z, a * y - b * x], axis=1)
        air = np.concatenate([(self.wind - origin)[:, None] @ turn, -spin[:, None] @ turn], axis=2)
        square = self.plates @ air.transpose(0, 2, 1)
        push = (self.weights * np.abs(square) * square).transpose(0, 2, 1) @ self.plates
        force = (turn @ push[:, 0, :3, None])[..., 0]
        torque = (turn @ push[:, 0, 3:, None])[..., 0]
        for n, body in enumerate(self.bodies):
            mujoco.mj_applyFT(self.model, data, force[n], torque[n], data.xpos[body], body, out)
        return out


# --- Rubbing --------------------------------------------------------------------------------------


def rubbing(mass: float, down: np.ndarray, axis: np.ndarray, turning: bool) -> float:
    """Dry friction, in N*m or N, of a joint for which nobody gave any: a plain thin shaft or a plain slide
    that carries the weight of `mass` (kg). `down` is gravity in m/s^2."""
    if turning:
        return DRY_FRICTION * mass * float(np.linalg.norm(down)) * SHAFT_RADIUS
    across = np.cross(down, axis / np.linalg.norm(axis))  # what pulls along a slide doesn't press on it
    return DRY_FRICTION * mass * float(np.linalg.norm(across))


# --- Warmth ---------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Warming:
    """How a motor turns current into heat, and how large the surface is that gives it to the air."""

    constant: float  # W, always there: a stepper's driver keeps its current up, also at standstill
    stalled: float  # W, at the stall torque; it grows with the square of the torque
    stall_torque: float  # N*m at the motor's own shaft
    surface: float | None  # m^2

    def watts(self, torque: np.ndarray) -> float:
        """The mean over a run."""
        if not self.stalled:
            return self.constant
        return self.constant + self.stalled * float(np.mean((torque / self.stall_torque) ** 2))

    def temperature(self, watts: float) -> float | None:
        """Temperature of the case, in degC, after the same motion has been repeated for a long time."""
        return ROOM + watts / (COOLING * self.surface) if self.surface else None


def _number(component: Component, name: str, unit: str) -> float | None:
    value = component.params.get(name)
    return value.m_as(unit) if isinstance(value, Quantity) else None


def _surface(component: Component) -> float | None:
    length = _number(component, "body_length", "m")
    frame = _FRAMES.get(str(component.params.get("frame")))
    width = _number(component, "body_width", "m") or frame
    thick = _number(component, "body_thickness", "m") or frame
    if not (length and width and thick):
        return None
    return 2 * (length * width + length * thick + width * thick)


def warming(component: Component, standstill: float) -> Warming | None:
    """None if the library doesn't say enough. `standstill` is the torque that the actuator's curve gives at
    zero speed; for a stepper it shows how much current its driver is set to."""
    if component.params.get("motor_type") == "stepper_bipolar":
        rated, ohms = (
            _number(component, "rated_current", "A"),
            _number(component, "winding_resistance", "ohm"),
        )
        holding = _number(component, "holding_torque", "N*m")
        if not (rated and ohms and holding):
            return None
        # Two windings with a sine current each: together they lose I^2 * R, with I the peak.
        amps = min(rated, standstill * sqrt(2) * rated / holding)
        return Warming(amps**2 * ohms, 0.0, holding, _surface(component))
    volts = _number(component, "rated_voltage", "V")
    amps, stall = _number(component, "stall_current", "A"), _number(component, "stall_torque", "N*m")
    if not (volts and amps and stall):
        return None
    return Warming(0.0, volts * amps, stall, _surface(component))
