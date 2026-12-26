"""The mechanical side of a live run: what the joints of an assembly ask of whoever turns them.

Something else moves the joints, in steps far shorter than those here. It needs what changes slowly with the
pose: the inertia that each joint feels, gravity and other loads, friction, and the end stops.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import numpy as np
from forge_core.errors import ValidationFailed
from forge_core.schemas import Assembly, Joint, Part

from forge_physics.mjcf import COUPLINGS, build_model
from forge_physics.scenario import Dynamics


@dataclass(frozen=True)
class _Coupling:
    loss: float
    """How much of the force that it passes on is lost, on top of that force."""
    after: np.ndarray
    """Movement of each joint behind it, for one unit of the joint that drives it. Zero for all others."""
    joint: int


class LiveJoints:
    def __init__(self, assembly: Assembly, parts: Mapping[str, Part]) -> None:
        """Raises ValidationFailed if the assembly can't be simulated."""
        bare = assembly.model_copy(update={"actuators": []})
        self.mech = build_model(bare, parts)
        self.dynamics = Dynamics(bare, self.mech, parts)
        self.joints: list[Joint] = self.mech.joints
        self.independent = self.mech.independent
        count = len(self.independent)
        self.rotors = np.zeros(count)
        """Inertia of the rotors, as each joint feels it. To be filled in."""
        self.low, self.high = self.dynamics.low.copy(), self.dynamics.high.copy()
        names = [j.id for j in self.joints]
        by_driven = {c.driven_joint_id: c for c in assembly.joints if c.kind in COUPLINGS}
        self._couplings = []
        for c in by_driven.values():
            if c.efficiency == 1:
                continue
            behind = np.array([c.id in self._path(n, by_driven) for n in names])
            row = names.index(c.driven_joint_id or "")
            self._couplings.append(
                _Coupling(
                    1 / c.efficiency - 1,
                    np.where(behind[:, None], self.mech.coupling, 0.0),
                    int(np.flatnonzero(self.mech.coupling[row])[0]),
                )
            )

    @staticmethod
    def _path(joint: str | None, by_driven: Mapping[str | None, Joint]) -> list[str]:
        """The couplings between a joint and the one that moves it."""
        out = []
        while c := by_driven.get(joint):
            out.append(c.id)
            joint = c.driver_joint_id
        return out

    def start(self, positions: Mapping[str, float]) -> list[float]:
        """Where the independent joints begin, in rad or m: at home if nothing else is given."""
        out = []
        for n, name in enumerate(self.independent):
            x = positions.get(name, 0.0)
            if name in positions and not self.low[n] - 1e-9 <= x <= self.high[n] + 1e-9:
                raise ValidationFailed(f"the start position of joint {name!r} is outside its limits")
            out.append(float(np.clip(x, self.low[n], self.high[n])))
        return out

    def lock(self, joint: str, at: float) -> None:
        """Keep a joint where it is."""
        n = self.independent.index(joint)
        self.low[n] = self.high[n] = at

    def frozen(self, x: Sequence[float], v: Sequence[float], ahead: float) -> dict[str, Any]:
        """What holds during the next `ahead` seconds. It is worked out for the pose in the middle of them,
        which keeps the energy of a swinging part right."""
        speed = np.array(v)
        pose = np.clip(np.array(x) + speed * ahead / 2, self.low, self.high)
        d = self.dynamics
        mass, load = d.at(pose, speed)
        friction = d.friction.copy()
        for c in self._couplings:
            passed = abs(float(c.after[:, c.joint] @ d.each))
            dry = float(np.abs(c.after[:, c.joint]) @ d.model.dof_frictionloss)
            friction[c.joint] += c.loss * (passed + dry)
        return {
            "mass": (mass + np.diag(self.rotors)).tolist(),
            "damping": d.damping.tolist(),
            "load": (load - d.damping @ speed).tolist(),
            "friction": friction.tolist(),
            "low": self.low.tolist(),
            "high": self.high.tolist(),
        }

    # --- For a machine that moves as a whole. All of this is for the pose of the last `frozen`.

    def whole(self) -> tuple[float, list[float], float]:
        """Mass, centre of mass, and the inertia around a vertical line through it."""
        model, data = self.dynamics.model, self.dynamics.data
        masses = np.asarray(model.body_mass)
        total = float(masses.sum())
        centre = masses @ data.xipos / total
        turned = data.ximat.reshape(-1, 3, 3)[:, 2, :]  # the vertical, along the main axes of each body
        own = float((turned**2 * model.body_inertia).sum())
        away = ((data.xipos - centre)[:, :2] ** 2).sum(axis=1)
        return total, centre.tolist(), own + float(masses @ away)

    def axle(self, joint: str) -> tuple[np.ndarray, np.ndarray]:
        """A point on the axis of a joint, and its direction."""
        n = [j.id for j in self.joints].index(joint)
        return self.dynamics.data.xanchor[n].copy(), self.dynamics.data.xaxis[n].copy()

    def carried(self, instance: str, point: np.ndarray, way: bool = False) -> np.ndarray:
        """Where a point of an instance is now, or how a direction has turned. Both are given for the pose at
        home, in m and in the coordinates of the assembly."""
        n = self.dynamics.model.body(instance).id
        out = self.dynamics.data.xmat[n].reshape(3, 3) @ point
        return out if way else out + self.dynamics.data.xpos[n]

    def positions(self, x: Sequence[float]) -> np.ndarray:
        """Of all joints, also the coupled ones, in rad or m. Speeds work the same way."""
        return self.mech.coupling @ np.array(x)
