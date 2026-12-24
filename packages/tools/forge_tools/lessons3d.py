"""What the steps of a lesson in 3D ask for, measured on the user's own parts."""

from collections.abc import Callable
from itertools import product
from typing import NamedTuple

import numpy as np
from forge_core.schemas import Joint, Part, PartInstance
from forge_core.store import ProjectStore
from forge_core.units import Quantity
from scipy.spatial.transform import Rotation

_CLOSE_MM = 2.0  # what still counts as the same size or place
_OVERHANG_MM = 20.0
_DIP_MM = 6.0  # a hinge lies a little below or above the face that the lid lies on


class _Placed(NamedTuple):
    instance: PartInstance
    part: Part
    corners: np.ndarray  # 8 x 3, mm, in the assembly

    @property
    def low(self) -> np.ndarray:
        return self.corners.min(axis=0)

    @property
    def high(self) -> np.ndarray:
        return self.corners.max(axis=0)


def _placed(store: ProjectStore) -> list[_Placed]:
    parts = {p.id: p for p in store.list_parts()}
    found = []
    for i in store.load_assembly().instances:
        part = parts.get(i.part_id)
        if part is None or part.bounding_box is None:
            continue
        ends = np.array([part.bounding_box.min.m_as("mm"), part.bounding_box.max.m_as("mm")])
        corners = np.array([[ends[a, 0], ends[b, 1], ends[c, 2]] for a, b, c in product((0, 1), repeat=3)])
        turn = Rotation.from_quat(i.transform.rotation, scalar_first=True)
        found.append(_Placed(i, part, turn.apply(corners) + i.transform.translation.m_as("mm")))
    return found


def _box(store: ProjectStore) -> str | None:
    return None if any(p.part.generator == "tray" for p in _placed(store)) else "There is no tray yet."


def _walls(store: ProjectStore) -> str | None:
    walls = [
        w.m_as("mm")
        for p in _placed(store)
        if p.part.generator == "tray" and isinstance(w := p.part.parameters.get("wall"), Quantity)
    ]
    if not walls:
        return "There is no tray any more."
    return None if max(walls) >= 3 - 1e-6 else f"The wall is {max(walls):g} mm thick now."


def _lids(placed: list[_Placed]) -> tuple[list[tuple[_Placed, _Placed]], str]:
    """Each box with a part that lies on it as a lid, or what is wrong with the last one that was tried."""
    found, wrong = [], "There is no second part yet."
    for box in (p for p in placed if p.part.generator == "tray"):
        for lid in (p for p in placed if p.instance.id != box.instance.id):
            size, needed = lid.high - lid.low, box.high - box.low
            if np.any(size[:2] < needed[:2] - _CLOSE_MM) or np.any(size[:2] > needed[:2] + _OVERHANG_MM):
                wrong = (
                    f"{lid.part.name} is {size[0]:.4g} x {size[1]:.4g} mm, and the box is "
                    f"{needed[0]:.4g} x {needed[1]:.4g} mm."
                )
            elif abs(lid.low[2] - box.high[2]) > _CLOSE_MM / 2:
                wrong = (
                    f"The bottom of {lid.part.name} is {lid.low[2]:.4g} mm above the table, and the top of "
                    f"the box is at {box.high[2]:.4g} mm."
                )
            elif np.any(lid.low[:2] > box.low[:2] + _CLOSE_MM) or np.any(
                lid.high[:2] < box.high[:2] - _CLOSE_MM
            ):
                wrong = f"{lid.part.name} is at the right height, but it isn't over the box yet."
            else:
                found.append((box, lid))
    return found, wrong


def _lid(store: ProjectStore) -> str | None:
    found, wrong = _lids(_placed(store))
    return None if found else wrong


def _opens(box: _Placed, lid: _Placed, joint: Joint) -> str | None:
    if abs(joint.axis[2]) > 0.1:
        return "The hinge stands upright, so the lid would turn sideways. Let it turn around X or Y."
    if joint.limits is None:
        return "Say how far the lid may turn, so that it can't go through the box."
    ends = [joint.limits.lower.m_as("deg"), joint.limits.upper.m_as("deg")]
    far = max(ends, key=abs)
    if min(ends, key=abs) != 0 and ends[0] * ends[1] > 0:
        return "The way from … to must contain 0, which is the closed lid."
    if abs(far) < 80:
        return f"The lid opens only {abs(far):g} degrees. Let it open at least 80."
    axis, origin = np.array(joint.axis), np.array(joint.origin.m_as("mm"))
    away = axis if joint.child == lid.instance.id else -axis
    for angle in {*np.linspace(0, ends[0], 9), *np.linspace(0, ends[1], 9)}:
        now = Rotation.from_rotvec(away * np.radians(angle)).apply(lid.corners - origin) + origin
        if now[:, 2].min() < box.high[2] - _DIP_MM and abs(angle) <= 90:
            return (
                "The lid turns into the box. The axis must be at an edge of the lid. If it is, the lid turns "
                "the wrong way: swap the two numbers and their signs, such as -110 to 0 for 0 to 110."
            )
    return None


def _hinge(store: ProjectStore) -> str | None:
    pairs, wrong = _lids(_placed(store))
    said = wrong
    for box, lid in pairs:
        both = {box.instance.id, lid.instance.id}
        joints = [
            j for j in store.load_assembly().joints if j.kind == "revolute" and {j.parent, j.child} == both
        ]
        said = f"{lid.part.name} doesn't turn on the box yet."
        for joint in joints:
            if (said := _opens(box, lid, joint)) is None:
                return None
    return said


def _word(store: ProjectStore) -> str | None:
    pairs, wrong = _lids(_placed(store))
    if any(lid.part.combined and lid.part.combined.written for _, lid in pairs):
        return None
    return "Nothing is written on the lid yet." if pairs else wrong


CHECKS: dict[str, Callable[[ProjectStore], str | None]] = {
    "box": _box, "walls": _walls, "lid": _lid, "hinge": _hinge, "word": _word,
}  # fmt: skip
