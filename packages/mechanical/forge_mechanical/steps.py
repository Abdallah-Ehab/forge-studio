"""The order in which a person can put an assembly together, and a picture of each step."""

import io
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from math import cos, radians, sin

import numpy as np
from build123d.topology import Shape
from forge_core.schemas import Assembly

from forge_mechanical.fastening import Fastening
from forge_mechanical.geometry import Mesh, placed, tessellate
from forge_mechanical.render import StepScene

COUPLINGS = {"gear", "screw", "belt"}
_NEW, _OLD = (240, 150, 60), (176, 190, 204)
_HARDWARE = ("screw", "insert", "nut", "rivet")


@dataclass
class Step:
    add: list[str]  # instances of one part
    onto: str | None  # the instance that holds them
    joints: list[str] = field(default_factory=list)  # ways in which the added part can move
    fasten: list[str] = field(default_factory=list)  # ids of fastenings to close now
    hardware: list[str] = field(default_factory=list)  # instances of the screws and such


def hardware_of(assembly: Assembly, fastening: Fastening) -> list[str]:
    starts = tuple(f"{fastening.id}-{kind}-" for kind in _HARDWARE)
    return [i.id for i in assembly.instances if i.id.startswith(starts)]


def build_steps(assembly: Assembly, fastenings: Sequence[Fastening]) -> list[Step]:
    """From what stands on the ground outwards, along the joints. Equal parts on the same part go in one step,
    and a fastening comes as soon as all its parts are there."""
    hardware = {f.id: hardware_of(assembly, f) for f in fastenings}
    loose = {i for ids in hardware.values() for i in ids}
    part_of = {i.id: i.part_id for i in assembly.instances if i.id not in loose}
    held_by: dict[str, tuple[str, str, str]] = {}
    children: dict[str, list[str]] = {}
    for j in assembly.joints:
        if j.kind in COUPLINGS or j.child not in part_of or j.parent not in part_of:
            continue
        assert j.child is not None and j.parent is not None
        held_by.setdefault(j.child, (j.parent, j.id, j.kind))
        children.setdefault(j.parent, []).append(j.child)
    # Without a joint, a part that is fastened to another one still follows it.
    for f in fastenings:
        known = [i for i in f.instances if i in part_of]
        for a, b in zip(known, known[1:], strict=False):
            children.setdefault(a, []).append(b)
            children.setdefault(b, []).append(a)
    order: list[str] = []
    starts = [i for i in part_of if i not in held_by]
    for start in [*starts, *part_of]:  # what a loop keeps out of reach comes last
        queue = [start]
        while queue:
            one = queue.pop(0)
            if one in order:
                continue
            order.append(one)
            queue += children.get(one, [])
    steps: list[Step] = []
    there: set[str] = set()
    waiting = list(fastenings)
    done: set[str] = set()
    for one in order:
        if one in done:
            continue
        parent, joint, kind = held_by.get(one, (None, "", ""))
        moves = kind in ("revolute", "prismatic")
        same = [one]
        if not moves and parent is not None:
            same += [
                i
                for i in order
                if i != one and i not in done and part_of[i] == part_of[one]
                and held_by.get(i, (None,))[0] == parent and held_by[i][2] == "fixed"
            ]  # fmt: skip
        done |= set(same)
        there |= set(same)
        step = Step(add=same, onto=parent if parent in there else None, joints=[joint] if moves else [])
        ready = [f for f in waiting if set(f.instances) <= there]
        waiting = [f for f in waiting if f not in ready]
        step.fasten = [f.id for f in ready]
        step.hardware = [i for f in ready for i in hardware[f.id]]
        steps.append(step)
    return steps


class Pictures:
    """Draws the steps. What was added is orange, and what was there already is grey."""

    def __init__(self, shapes: Mapping[str, Shape], poses: Mapping[str, np.ndarray]) -> None:
        self._shapes, self._poses = shapes, poses
        self._meshes: dict[str, Mesh] = {}

    def _mesh(self, instance: str) -> Mesh:
        if instance not in self._meshes:
            solid = placed(self._shapes[instance], self._poses[instance])
            self._meshes[instance] = tessellate(solid, 0.15, 0.4)
        return self._meshes[instance]

    def prepare(self) -> None:
        """Do what must not run in several threads, so that `draw` can."""
        for instance in self._shapes:
            self._mesh(instance)

    def draw(self, before: Sequence[str], new: Sequence[str], size: tuple[int, int] = (640, 480)) -> bytes:
        bodies = [(self._mesh(i), _OLD) for i in before] + [(self._mesh(i), _NEW) for i in new]
        scene = StepScene(bodies, len(before))
        # From the front right if the new part is seen well there, and from below only if nothing else helps.
        best = max(_LOOKS, key=lambda look: scene.new_seen(look)[0] * _LIKED[_LOOKS.index(look)])
        picture = scene.draw(best, size)
        data = io.BytesIO()
        picture.quantize(64).save(data, "PNG", optimize=True)
        return data.getvalue()


def _look(around: float, up: float) -> tuple[list[float], list[float]]:
    a, e = radians(around), radians(up)
    return [cos(a + np.pi / 2), sin(a + np.pi / 2), 0], [-sin(e) * cos(a), -sin(e) * sin(a), cos(e)]


_LOOKS = [_look(-45, 30), _look(-135, 30), _look(45, 30), _look(135, 30), _look(-45, -30), _look(135, -30)]
_LIKED = [1.35, 1.1, 1.1, 1.1, 1.0, 1.0]
