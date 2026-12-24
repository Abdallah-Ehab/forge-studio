import io

import numpy as np
from build123d import Box, Pos
from forge_core.schemas import Assembly, Joint, PartInstance
from forge_core.units import q
from forge_mechanical.fastening import Fastening
from forge_mechanical.geometry import mm_vector
from forge_mechanical.steps import Pictures, build_steps
from PIL import Image


def assembly(*joints: tuple[str, str, str], parts: str = "base leg leg2 top wheel") -> Assembly:
    names = [*parts.split(), "s-screw-1", "s-screw-2"]
    same = {"leg2": "leg"}
    return Assembly(
        instances=[PartInstance(id=n, part_id=same.get(n, n)) for n in names],
        joints=[Joint(id=f"j{i}", kind=k, parent=a, child=b) for i, (a, b, k) in enumerate(joints)],  # type: ignore[arg-type]
    )


SCREWS = Fastening(
    id="s", method="screw_in_plastic", instances=["top", "leg"], size="M3", length=q("8 mm"),
    points=[mm_vector((0, 0, 0)), mm_vector((5, 0, 0))],
)  # fmt: skip


def test_the_order_goes_from_the_ground_outwards() -> None:
    a = assembly(
        ("top", "wheel", "revolute"),
        ("leg", "top", "fixed"),
        ("base", "leg", "fixed"),
        ("base", "leg2", "fixed"),
    )
    steps = build_steps(a, [SCREWS])
    assert [s.add for s in steps] == [["base"], ["leg", "leg2"], ["top"], ["wheel"]]
    assert [s.onto for s in steps] == [None, "base", "leg", "top"]
    assert steps[2].fasten == ["s"] and steps[2].hardware == ["s-screw-1", "s-screw-2"]
    assert steps[3].joints == ["j0"] and not steps[2].joints


def test_every_part_appears_once_even_in_a_loop_or_without_joints() -> None:
    loop = assembly(("top", "leg", "fixed"), ("leg", "top", "fixed"))
    for a in (loop, assembly()):
        added = [i for s in build_steps(a, [SCREWS]) for i in s.add]
        assert sorted(added) == ["base", "leg", "leg2", "top", "wheel"]
        assert [s.fasten for s in build_steps(a, [SCREWS]) if s.fasten] == [["s"]]


def _orange(data: bytes) -> float:
    pixels = np.asarray(Image.open(io.BytesIO(data)).convert("RGB"), dtype=int)
    return float((pixels[:, :, 0] - pixels[:, :, 2] > 40).mean())


def test_a_new_part_is_seen_even_behind_or_inside_another() -> None:
    shapes = {"box": Box(40, 40, 40), "behind": Pos(-30, 25, -10) * Box(8, 8, 8), "inside": Box(20, 20, 20)}
    pictures = Pictures(shapes, {name: np.eye(4) for name in shapes})
    assert _orange(pictures.draw([], ["box"])) > 0.3
    assert _orange(pictures.draw(["box"], ["behind"])) > 0.005
    assert _orange(pictures.draw(["box"], ["inside"])) > 0.03  # it shines through
