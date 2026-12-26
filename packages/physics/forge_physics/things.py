# pyright: reportAttributeAccessIssue=false
"""Loose things that a machine can push, hold and lift.

They live in a small world of their own, which MuJoCo works out: the machine as it is now, a table, and the
things. For each short time, the machine tells where its joints are, how fast they are and how strongly its
motors pull. The answer is how strongly the things push back on the joints. The world knows the real
inertia of the machine, so a push is only as strong as it takes to stop a finger. (With a machine that can't
give way, the pushes were far too strong, and everything shook.)
"""

import xml.etree.ElementTree as ET
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from math import cos, sin
from typing import Annotated, Any, Literal

import mujoco
import numpy as np
from forge_core.errors import ValidationFailed
from forge_core.schemas import Assembly, Id, Model
from forge_core.units import Length, Mass, Quantity
from pydantic import Field, model_validator

from forge_physics.mjcf import MechModel, to_assembly

STEP = 0.0005  # s
MOST = 12
_DEEP = 0.001  # m; a thing that begins further inside a part than this can't stand there
_CONTACT: dict[str, Any] = {"solref": "0.004 1", "solimp": "0.95 0.99 0.0005", "condim": "4"}
_LIFTED = 0.003  # m
_FIRST = int(mujoco.mjtConstraint.mjCNSTR_CONTACT_FRICTIONLESS)


class Thing(Model):
    """Something loose that stands on the table: a box, a ball, or a can that stands upright."""

    id: Id
    shape: Literal["box", "ball", "can"] = "box"
    width: Length = Field(description="Along x before it is turned; of a ball or can, its diameter")
    depth: Length | None = Field(default=None, description="Box: along y. Default: as its width")
    height: Length | None = Field(default=None, description="Box and can. Default: as its width")
    mass: Mass
    x: Length = Field(description="Its middle, in assembly coordinates")
    y: Length
    above: Length = Field(
        default=Quantity(value=0, unit="mm"), description="Height of its bottom above the table"
    )
    turned: Quantity = Field(default=Quantity(value=0, unit="deg"), description="Around the vertical")
    grip: Annotated[float, Field(ge=0.05, le=2)] = Field(
        default=0.5, description="Friction coefficient: about 0.3 smooth plastic, 0.5 wood, 1 rubber"
    )

    @model_validator(mode="after")
    def _sizes(self) -> "Thing":
        if any(not 0.002 <= v <= 2 for v in self.sizes()):
            raise ValueError("each side must be between 2 mm and 2 m")
        if not 0.0001 <= self.mass.m_as("kg") <= 50:
            raise ValueError("the mass must be between 0.1 g and 50 kg")
        if not self.turned.is_compatible("deg") or self.above.value < 0:
            raise ValueError("turned needs an angle, and above can't be below 0")
        return self

    def sizes(self) -> tuple[float, float, float]:
        """Along x, y and z, in m."""
        wide = self.width.m_as("m")
        deep = self.depth.m_as("m") if self.depth and self.shape == "box" else wide
        return wide, deep, self.height.m_as("m") if self.height and self.shape != "ball" else wide


@dataclass(frozen=True)
class ThingFacts:
    id: str
    start: tuple[float, float, float]
    end: tuple[float, float, float]
    highest: float
    lifted: bool
    """Off the table at the end."""


CHANNELS = ("x", "y", "z", "qw", "qx", "qy", "qz")


def thing_channels(things: Sequence[Thing]) -> list[str]:
    return [f"thing:{t.id}({c})" for t in things for c in CHANNELS]


def _n(values: Sequence[float] | np.ndarray) -> str:
    return " ".join(f"{v:.7g}" for v in values)


class Things:
    """`pieces` has the shapes of each part, without hollows, in mm (forge_mechanical.convex)."""

    def __init__(
        self,
        things: Sequence[Thing],
        assembly: Assembly,
        mech: MechModel,
        pieces: Mapping[str, Sequence[np.ndarray]],
        rotors: np.ndarray,
        level: float,
    ) -> None:
        self.things, self.level = list(things), level
        self.coupling = mech.coupling
        self.count = len(mech.joints)
        names = [j.id for j in mech.joints]
        self.moved = [names.index(n) for n in mech.independent]
        self.model = self._model(assembly, mech, pieces, rotors)
        self.data = mujoco.MjData(self.model)
        self._home = self.data.qpos[self.count :].copy()
        self.push = np.zeros(self.count)
        """What the things did to each joint in the last short time, in N*m or N."""

    def _model(
        self,
        assembly: Assembly,
        mech: MechModel,
        pieces: Mapping[str, Sequence[np.ndarray]],
        rotors: np.ndarray,
    ) -> mujoco.MjModel:
        root = ET.fromstring(mech.xml)
        if (actuator := root.find("actuator")) is not None:
            root.remove(actuator)
        option = root.find("option")
        world = root.find("worldbody")
        assert option is not None and world is not None
        # Friction with a round cone and some extra rounds, or a held thing slowly slides out of the hand.
        option.attrib |= {"timestep": str(STEP), "cone": "elliptic", "impratio": "10"}
        option.attrib |= {"noslip_iterations": "5"}
        rotor = dict(zip(mech.independent, rotors.tolist(), strict=True))
        for joint in root.iter("joint"):
            if (name := joint.get("name") or "") in rotor and joint.get("joint1") is None:
                joint.set("armature", f"{max(rotor[name], 1e-9):.6g}")
        assets = ET.SubElement(root, "asset")
        instances = {i.id: i for i in assembly.instances}
        for body in list(root.iter("body")):
            i = instances[body.get("name") or ""]
            for n, corners in enumerate(pieces.get(i.part_id, ())):
                at = np.array([to_assembly(i.transform, p) for p in corners / 1000])
                name = f"{i.id}#{n}"
                ET.SubElement(assets, "mesh", name=name, vertex=_n(at.ravel()), inertia="shell")
                # Parts touch only things: 1 is the machine, 2 a thing, and 4 the table.
                ET.SubElement(
                    body, "geom", type="mesh", mesh=name, contype="1", conaffinity="0", mass="0",
                    friction="0.05 0.002 0.0001", **_CONTACT,
                )  # fmt: skip
        ET.SubElement(
            world, "geom", type="plane", size="0 0 1", pos=f"0 0 {self.level:.7g}", contype="4",
            conaffinity="0", friction="0.05 0.002 0.0001", **_CONTACT,
        )  # fmt: skip
        for t in self.things:
            wide, deep, high = t.sizes()
            half = t.turned.m_as("rad") / 2
            middle = (t.x.m_as("m"), t.y.m_as("m"), self.level + t.above.m_as("m") + high / 2)
            body = ET.SubElement(
                world, "body", name=f"thing:{t.id}", pos=_n(middle), quat=_n((cos(half), 0, 0, sin(half)))
            )
            ET.SubElement(body, "freejoint")
            kind, size = {
                "box": ("box", (wide / 2, deep / 2, high / 2)),
                "ball": ("sphere", (wide / 2,)),
                "can": ("cylinder", (wide / 2, high / 2)),
            }[t.shape]
            ET.SubElement(
                body, "geom", type=kind, size=_n(size), mass=f"{t.mass.m_as('kg'):.6g}", contype="2",
                conaffinity="7", friction=f"{t.grip:g} 0.002 0.0001", **_CONTACT,
            )  # fmt: skip
        try:
            return mujoco.MjModel.from_xml_string(ET.tostring(root, encoding="unicode"))
        except ValueError as exc:
            raise ValidationFailed(f"the loose things can't be simulated: {exc}") from exc

    def inside(self, x: Sequence[float]) -> list[str]:
        """Things that begin inside a part or in each other, in words."""
        self.data.qpos[: self.count] = self.coupling @ np.array(x)
        mujoco.mj_forward(self.model, self.data)
        out = []
        for c in self.data.contact[: self.data.ncon]:
            if c.dist < -_DEEP:
                a, b = (self.model.body(int(self.model.geom_bodyid[g])).name for g in (c.geom1, c.geom2))
                names = sorted((a, b), key=lambda n: not n.startswith("thing:"))
                who = [n.removeprefix("thing:") if n != "world" else "the table" for n in names]
                out.append(f"{who[0]} begins {-c.dist * 1000:.0f} mm inside {who[1]}; move it")
        return list(dict.fromkeys(out))

    def restart(self) -> None:
        """Everything goes back to where it stood at first."""
        self.data.qpos[self.count :] = self._home
        self.data.qvel[self.count :] = 0

    def on(self, x: Sequence[float], v: Sequence[float], torque: np.ndarray, ahead: float) -> np.ndarray:
        """Go on by `ahead` seconds from these joints, moved by this torque. Returns what the things do to
        each independent joint, in N*m or N."""
        d, n = self.data, self.count
        if ahead <= 0:
            return np.zeros(self.coupling.shape[1])
        d.qpos[:n], d.qvel[:n] = self.coupling @ np.array(x), self.coupling @ np.array(v)
        d.qfrc_applied[:n] = 0
        d.qfrc_applied[self.moved] = torque
        steps = max(round(ahead / STEP), 1)
        total, one = np.zeros(self.model.nv), np.zeros(self.model.nv)
        for _ in range(steps):
            mujoco.mj_step(self.model, d)
            if d.ncon:
                force = np.where(d.efc_type >= _FIRST, d.efc_force, 0.0)
                mujoco.mj_mulJacTVec(self.model, d, one, force)
                total += one
        if not np.isfinite(d.qpos).all():
            raise ValidationFailed("the loose things became unstable; try heavier things or a slower machine")
        self.push = total[:n] / steps
        return self.coupling.T @ self.push

    def row(self) -> list[float]:
        """Place and turn of each thing, as `thing_channels`."""
        return self.data.qpos[self.count :].tolist()

    def facts(self, rows: np.ndarray) -> list[ThingFacts]:
        """From the rows of a run."""
        out = []
        for k, t in enumerate(self.things):
            at = rows[:, 7 * k : 7 * k + 7]
            low = [self._bottom(t, r) for r in at[[0, -1]]]
            ends = [(float(r[0]), float(r[1]), low[n]) for n, r in enumerate(at[[0, -1]])]
            highest = float(max(self._bottom(t, r) for r in at[:: max(len(at) // 400, 1)]))
            out.append(ThingFacts(t.id, ends[0], ends[1], max(highest, *low), low[1] > _LIFTED))
        return out

    def _bottom(self, t: Thing, row: np.ndarray) -> float:
        """Height of its lowest point above the table."""
        wide, deep, high = t.sizes()
        if t.shape == "ball":
            return float(row[2] - self.level - wide / 2)
        w, x, y, z = row[3:7] / np.linalg.norm(row[3:7])
        up = np.array([2 * (x * z - w * y), 2 * (y * z + w * x), 1 - 2 * (x * x + y * y)])
        if t.shape == "can":
            reach = wide / 2 * float(np.hypot(up[0], up[1])) + high / 2 * abs(float(up[2]))
        else:
            reach = float(np.abs(up) @ np.array([wide, deep, high])) / 2
        return float(row[2] - self.level - reach)
