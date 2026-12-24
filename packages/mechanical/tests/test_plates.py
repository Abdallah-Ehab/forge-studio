import io
import zipfile
from collections import Counter
from pathlib import Path
from xml.etree import ElementTree

import numpy as np
import pytest
from build123d import Box, Cylinder, Mesher, Pos, Rot
from forge_mechanical.plates import Bed, arrange, silhouette, write_3mf
from forge_mechanical.printability import PrintMesh, Resting, print_mesh, resting_positions, suggest
from PIL import Image, ImageDraw


def ready(shape: object, bed: tuple[float, float, float] = (200, 200, 200)) -> tuple[PrintMesh, Resting]:
    mesh = print_mesh(shape)  # type: ignore[arg-type]
    return mesh, suggest(mesh, resting_positions(mesh, 45, bed))


def check(beds: list[Bed], size: tuple[float, float], gap: float) -> None:
    """Every part lies on the bed, and none comes closer to another than the gap, measured on the outlines."""
    fine = 5
    for bed in beds:
        seen = []
        for p in bed.placed:
            assert p.x >= -1e-6 and p.y >= -1e-6
            assert p.x + p.lying.width <= size[0] + 2e-3 and p.y + p.lying.depth <= size[1] + 2e-3
            assert p.lying.corners[:, :, 2].min() == pytest.approx(0)
            image = Image.new("1", (int(size[0]) * fine + 9, int(size[1]) * fine + 9))
            draw = ImageDraw.Draw(image)
            for t in (p.lying.corners[:, :, :2] + (p.x, p.y)) * fine:
                draw.polygon([(float(x), float(y)) for x, y in t], fill=1, outline=1)
            seen.append(np.argwhere(np.asarray(image)))
        for i, a in enumerate(seen):
            for b in seen[i + 1 :]:
                a_, b_ = a[:: max(1, len(a) // 1500)], b[:: max(1, len(b) // 1500)]
                nearest = np.sqrt(((a_[:, None] - b_[None]) ** 2).sum(axis=2)).min() / fine
                assert nearest >= gap - 1


def test_parts_lie_apart_on_one_bed() -> None:
    cube, tube, bar = ready(Box(40, 40, 10)), ready(Cylinder(20, 30)), ready(Box(150, 10, 8))
    beds, left = arrange([cube, cube, tube, bar, tube], (200, 200), 5, 9)
    assert len(beds) == 1 and not left
    assert sorted(p.index for p in beds[0].placed) == [0, 1, 2, 3, 4]
    check(beds, (200, 200), 5)


def test_a_small_part_uses_the_corner_of_an_l_shape() -> None:
    corner = ready(Pos(0, -40, 0) * Box(100, 20, 10) + Pos(-40, 0, 0) * Box(20, 100, 10))
    small = ready(Box(70, 70, 10))
    beds, _ = arrange([corner, small], (105, 105), 5, 9)
    assert len(beds) == 1  # two boxes around them would need 175 mm
    check(beds, (105, 105), 5)


def test_more_beds_are_used_and_a_limit_is_kept() -> None:
    plate = ready(Box(90, 90, 5), (100, 100, 100))
    beds, left = arrange([plate] * 5, (100, 100), 5, 3)
    assert [len(b.placed) for b in beds] == [1, 1, 1] and len(left) == 2
    p = beds[0].placed[0]
    assert (p.x, p.y) == pytest.approx((5, 5))  # in the middle


@pytest.mark.parametrize("size", [(100, 100, 5), (99.7, 100, 5), (120, 10, 5)])
def test_a_part_that_only_just_fits(size: tuple[float, float, float]) -> None:
    part = ready(Box(*size), (100, 100, 100))
    assert part[1].fits
    beds, left = arrange([part], (100, 100), 6, 1)
    assert not left
    check(beds, (100, 100), 6)


def test_the_outline_goes_around_the_part() -> None:
    mesh, position = ready(Box(30, 20, 5))
    beds, _ = arrange([(mesh, position)], (100, 100), 5, 1)
    corners = {(round(x), round(y)) for x, y in silhouette(beds[0].placed[0].lying)}
    assert len(corners) == 4 and corners <= {(a, b) for a in (0, 20, 30) for b in (0, 20, 30)}


def test_the_3mf_file_holds_every_part_in_its_place(tmp_path: Path) -> None:
    box, ring = ready(Box(30, 20, 5)), ready(Rot(33, 20, 0) * (Cylinder(10, 5) - Cylinder(5, 5)))
    beds, _ = arrange([box, box, ring], (200, 200), 5, 1)
    data = write_3mf(beds[0], ['Lid "A" & <B>', 'Lid "A" & <B>', "Ring"])
    assert data == write_3mf(beds[0], ['Lid "A" & <B>', 'Lid "A" & <B>', "Ring"])
    path = tmp_path / "bed.3mf"
    path.write_bytes(data)
    shapes = Mesher().read(path)  # lib3mf, the reference reader
    assert len(shapes) >= 2
    total = {round(sum(b.volume for b in s.solids())) for s in shapes}
    assert 3000 in total and any(abs(v - 1178) < 25 for v in total)
    model = ElementTree.fromstring(zipfile.ZipFile(io.BytesIO(data)).read("3D/3dmodel.model"))
    core = "{http://schemas.microsoft.com/3dmanufacturing/core/2015/02}"
    assert len(list(model.iter(f"{core}item"))) == 3
    assert {o.get("name") for o in model.iter(f"{core}object")} == {'Lid "A" & <B>', "Ring"}
    for solid in model.iter(f"{core}object"):  # closed: every edge is used once in each direction
        faces = [[int(f.get(k, "")) for k in ("v1", "v2", "v3")] for f in solid.iter(f"{core}triangle")]
        edges = Counter((f[i], f[(i + 1) % 3]) for f in faces for i in range(3))
        assert set(edges.values()) == {1} and all((b, a) in edges for a, b in edges)
