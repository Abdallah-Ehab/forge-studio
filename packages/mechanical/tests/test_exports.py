import json
import struct
from pathlib import Path

import numpy as np
import pytest
import trimesh
from build123d import import_step
from forge_core.errors import ValidationFailed
from forge_core.schemas import Assembly, PartInstance, Transform
from forge_core.units import QuantityVec3
from forge_mechanical.geometry import to_matrix, write_assembly_glb, write_step, write_stl
from forge_mechanical.render import Body, render_views
from forge_mechanical.report import geometry_report
from forge_mechanical.stdlib import box, l_bracket, motor_mount_plate, plate, shaft
from PIL import Image


def test_step_and_stl_are_in_mm(tmp_path: Path):
    part = l_bracket(40, 30, 25, 4)
    write_step(part, tmp_path / "a.step")
    write_stl(part, tmp_path / "a.stl")
    assert sum(s.volume for s in import_step(str(tmp_path / "a.step")).solids()) == pytest.approx(part.volume)
    mesh = trimesh.load_mesh(tmp_path / "a.stl")
    assert mesh.is_watertight
    assert mesh.extents == pytest.approx([40, 30, 25], abs=1e-3)


def test_assembly_glb_keeps_ids_and_follows_the_axis_convention(tmp_path: Path):
    r = 0.5**0.5
    assembly = Assembly(
        instances=[
            PartInstance(id="one", part_id="b"),
            PartInstance(
                id="two",
                part_id="b",
                transform=Transform(translation=QuantityVec3.of(100, 50, 10, "mm"), rotation=[r, 0, 0, r]),
            ),
        ]
    )
    path = tmp_path / "a.glb"
    write_assembly_glb(assembly, {"b": box(10, 20, 30)}, path)
    raw = path.read_bytes()
    assert struct.unpack("<4sII", raw[:12]) == (b"glTF", 2, len(raw))
    doc = json.loads(raw[20 : 20 + struct.unpack("<I", raw[12:16])[0]])
    assert [n["extras"] for n in doc["nodes"]] == [
        {"part_id": "b", "instance_id": "one"},
        {"part_id": "b", "instance_id": "two"},
    ]
    assert len(doc["meshes"]) == 1
    scene = trimesh.load_scene(path)
    matrix, name = scene.graph["two"]
    bounds = scene.geometry[name].copy().apply_transform(matrix).bounds
    # Forge box: x 90..110, y 45..55, z 10..40 mm. glTF is (x, z, -y) in metres.
    assert bounds == pytest.approx(np.array([[0.09, 0.01, -0.055], [0.11, 0.04, -0.045]]), abs=1e-6)


def _colored(path: Path) -> np.ndarray:
    """Pixels that belong to a body rather than to the light background or its grey labels."""
    image = np.asarray(Image.open(path).convert("RGB")).astype(int)
    area = image[70:-70, 70:-70]
    return area.max(axis=2) - area.min(axis=2) > 30


def test_render_views(tmp_path: Path):
    body = Body("p", plate(80, 40, 10, centre_hole=20), np.eye(4))
    paths = render_views([body], ["iso", "front", "top", "section"], tmp_path, "part")
    assert set(paths) == {"iso", "front", "top", "section"}
    top, front = _colored(paths["top"]), _colored(paths["front"])
    middle = tuple(n // 2 for n in top.shape)
    assert not top[middle]  # looking through the hole
    assert front[middle]
    rows, columns = np.flatnonzero(top.any(axis=1)), np.flatnonzero(top.any(axis=0))
    assert len(columns) / len(rows) == pytest.approx(80 / 40, rel=0.03)

    red = np.asarray(Image.open(paths["section"]).convert("RGB")).astype(int)[70:-70, 70:-70]
    cut = (red[:, :, 0] > 150) & (red[:, :, 0] > red[:, :, 2] + 50)
    # Cut at x=0: the plate is 40 mm wide there, with a 20 mm gap for the hole.
    row = cut[cut.shape[0] // 2]
    filled = np.flatnonzero(row)
    assert row.sum() / (filled[-1] - filled[0] + 1) == pytest.approx(0.5, abs=0.03)
    with pytest.raises(ValidationFailed, match="section plane"):
        render_views([body], ["section"], tmp_path, "part", section_at=-500)


def test_nearest_body_wins(tmp_path: Path):
    def move(y: float) -> np.ndarray:
        return to_matrix(Transform(translation=QuantityVec3.of(0, y, 0, "mm")))

    cube = box(20, 20, 20)
    colors = []
    for near, far in ((-40, 0), (0, -40)):
        bodies = [Body("a", cube, move(near)), Body("b", cube, move(far))]
        path = render_views(bodies, ["front"], tmp_path, "two", size=(450, 350))["front"]
        colors.append(np.asarray(Image.open(path).convert("RGB"))[175, 225])
    blue_first, orange_first = colors
    assert blue_first[2] > blue_first[0]
    assert orange_first[0] > orange_first[2]


def test_geometry_report():
    report = geometry_report(motor_mount_plate("NEMA17", 50, 50, 5))
    assert report.size.value == pytest.approx([50, 50, 5])
    holes = {round(h.diameter.value, 2): h for h in report.hole_groups}
    assert holes[3.4].count == 4
    assert holes[22.5].count == 1
    centers = sorted(tuple(np.round(c.value[:2], 3)) for c in holes[3.4].centers)
    assert centers == [(-15.5, -15.5), (-15.5, 15.5), (15.5, -15.5), (15.5, 15.5)]
    assert report.symmetric_about == ["x", "y", "z"]
    assert "4 hole(s) of diameter 3.40 mm along Z" in report.summary

    rod = geometry_report(shaft(8, 50))
    assert [c.kind for c in rod.cylinders] == ["boss"]
    assert rod.cylinders[0].length.value == pytest.approx(50)
    assert "z" not in geometry_report(l_bracket()).symmetric_about
