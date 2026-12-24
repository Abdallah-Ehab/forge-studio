"""Parts from STEP models and SVG drawings."""

from math import pi
from pathlib import Path
from typing import Any

import pytest
from build123d import Box, Cylinder, Location, export_step
from build123d.topology import Compound
from forge_core.errors import ForgeError, NotFound, ValidationFailed
from forge_core.store import ProjectStore, Workspace
from forge_core.units import q
from forge_core.workflow import start_by_hand
from forge_mechanical.sandbox import bwrap_path
from forge_tools import ToolContext, call_tool
from forge_tools.copies import copy_project
from forge_tools.mechanical import mechanical_design_hash
from forge_tools.ownfiles import keep_file

pytestmark = pytest.mark.skipif(bwrap_path() is None, reason="needs bubblewrap")

SVG = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 60">{}</svg>'
BADGE = SVG.format(
    '<rect width="100" height="60" fill="white"/>'  # a page behind everything
    '<rect x="5" y="5" width="90" height="50" fill="black"/>'
    '<circle cx="30" cy="30" r="15" fill="white"/>'
    '<circle cx="30" cy="30" r="6" fill="#c00"/>'
)


@pytest.fixture
def store(tmp_path: Path) -> ProjectStore:
    made = Workspace(tmp_path / "projects").create("Files")
    start_by_hand(made, "mechanical", q("500 mm"))
    return made


def call(store: ProjectStore, tool: str, /, **args: Any) -> dict[str, Any]:
    return call_tool(tool, args, ToolContext(Workspace(store.root.parent), store.id, actor="user"))


def mm(value: float) -> dict[str, Any]:
    return {"value": value, "unit": "mm"}


def size(part: dict[str, Any]) -> list[float]:
    box = part["bounding_box"]
    return [h - w for h, w in zip(box["max"]["value"], box["min"]["value"], strict=True)]


def volume(store: ProjectStore, part_id: str) -> float:
    return call(store, "cad_get_part", part_id=part_id)["report"]["volume"]["value"]


def step(store: ProjectStore, tmp_path: Path, shape: Any) -> str:
    export_step(shape, tmp_path / "a.step")
    return keep_file(store, "From the maker.STP", (tmp_path / "a.step").read_bytes())


def test_a_step_model_is_a_part_like_any_other(store: ProjectStore, tmp_path: Path) -> None:
    file = step(store, tmp_path, (Box(40, 20, 10) - Cylinder(4, 10)).moved(Location((100, 50, 7))))
    part = call(store, "cad_import_file", part_id="motor", name="Motor", file=file)["part"]
    assert part["file"] == file and size(part) == pytest.approx([40, 20, 10], abs=1e-4)
    assert part["bounding_box"]["min"]["value"] == pytest.approx([-20, -10, 0], abs=1e-4)  # ready to place
    full = 40 * 20 * 10 - pi * 16 * 10
    assert volume(store, "motor") == pytest.approx(full, rel=1e-4)
    call(store, "assembly_add_part", id="motor", part_id="motor")
    before = mechanical_design_hash(store)

    call(store, "cad_drill_hole", part_id="motor", point={"value": [15, 0, 10], "unit": "mm"}, diameter=mm(3))
    out = call(store, "cad_set_dimensions", part_id="motor", values={"scale": 2.0})  # a file in other units
    assert [(d["name"], d["value"]) for d in out["dimensions"]] == [("scale", 2.0)] and out["fixed"] is None
    assert size(call(store, "cad_get_part", part_id="motor")["part"])[:2] == pytest.approx([80, 40], abs=1e-3)
    assert mechanical_design_hash(store) != before


def test_the_design_hash_covers_the_file(store: ProjectStore, tmp_path: Path) -> None:
    file = step(store, tmp_path, Box(10, 10, 10))
    call(store, "cad_import_file", part_id="a", name="A", file=file)
    call(store, "assembly_add_part", id="a", part_id="a")
    before = mechanical_design_hash(store)
    path = store.resolve(file)
    path.write_bytes(path.read_bytes() + b"\n")
    assert mechanical_design_hash(store) != before


def test_several_bodies_stay_together(store: ProjectStore, tmp_path: Path) -> None:
    pair = Compound(children=[Box(10, 10, 10), Box(10, 10, 10).moved(Location((30, 0, 0)))])
    call(store, "cad_import_file", part_id="pair", name="Pair", file=step(store, tmp_path, pair))
    assert volume(store, "pair") == pytest.approx(2000, rel=1e-4)


def test_a_drawing_becomes_a_part_as_it_looks_on_paper(store: ProjectStore) -> None:
    sizes = {"width": mm(90), "thickness": mm(4)}
    out = call(store, "cad_import_file", part_id="badge", name="Badge", drawing=BADGE, parameters=sizes)
    assert size(out["part"]) == pytest.approx([90, 50, 4], abs=1e-3)
    area = 90 * 50 - pi * 15**2 + pi * 6**2
    assert volume(store, "badge") == pytest.approx(area * 4, rel=1e-3)
    dims = call(store, "cad_get_dimensions", part_id="badge")["dimensions"]
    assert {d["name"]: d["kind"] for d in dims} == dict.fromkeys(
        ("width", "thickness", "wall", "base"), "length"
    )
    call(store, "cad_set_dimensions", part_id="badge", values={"width": mm(45)})
    assert volume(store, "badge") == pytest.approx(area * 4 / 4, rel=1e-3)
    call(store, "cad_set_dimensions", part_id="badge", values={"base": mm(2)})  # a stamp: one solid again
    assert size(call(store, "cad_get_part", part_id="badge")["part"])[2] == pytest.approx(6, abs=0.02)


def test_lines_are_edges_and_a_line_inside_is_a_hole(store: ProjectStore) -> None:
    lines = SVG.format(
        '<g fill="none" stroke="black"><rect x="10" y="10" width="80" height="40"/>'
        '<circle cx="50" cy="30" r="10"/></g>'
    )
    call(store, "cad_import_file", part_id="a", name="A", drawing=lines, parameters={"width": mm(80)})
    assert volume(store, "a") == pytest.approx((80 * 40 - pi * 100) * 3, rel=1e-3)
    cutter = {"width": mm(80), "wall": mm(1), "thickness": mm(10)}
    square = SVG.format('<rect x="10" y="10" width="80" height="40"/>')
    call(store, "cad_import_file", part_id="cutter", name="Cutter", drawing=square, parameters=cutter)
    assert volume(store, "cutter") == pytest.approx((2 * 80 + 2 * 40 + pi) * 10, rel=0.02)


@pytest.mark.parametrize(
    ("name", "data", "words"),
    [
        ("a.stl", b"solid", "only triangles"),
        ("a.exe", b"MZ", "opens STEP"),
        ("a.step", b"hello", "isn't a STEP file"),
        ("a.svg", b"hello", "isn't an SVG"),
        ("a.svg", b"<svg" + b" " * 3_000_001, "larger than"),
    ],
)
def test_other_files_are_refused(store: ProjectStore, name: str, data: bytes, words: str) -> None:
    with pytest.raises(ValidationFailed, match=words):
        keep_file(store, name, data)


@pytest.mark.parametrize(
    ("drawing", "words"),
    [
        (SVG.format('<text x="10" y="30">Hello</text>'), "turned into paths"),
        (SVG.format('<path d="M0 0 L10 10" stroke="black" fill="none"/>'), "no closed line"),
        ("<svg <<<", "can't be used"),
    ],
)
def test_a_useless_drawing_leaves_nothing_behind(store: ProjectStore, drawing: str, words: str) -> None:
    with pytest.raises(ForgeError, match=words):
        call(store, "cad_import_file", part_id="x", name="X", drawing=drawing)
    assert not list((store.root / "mechanical" / "imports").iterdir())
    with pytest.raises(NotFound):
        store.load_part("x")


def test_a_drawing_cannot_read_other_files(store: ProjectStore, tmp_path: Path) -> None:
    secret = tmp_path / "secret.txt"
    secret.write_text('<rect width="50" height="50"/>')
    trick = (
        f'<!DOCTYPE svg [<!ENTITY x SYSTEM "file://{secret}">]>'
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 9 9">&x;</svg>'
    )
    with pytest.raises(ForgeError):
        call(store, "cad_import_file", part_id="x", name="X", drawing=trick)
    for outside in ("../../secret.step", "mechanical/parts/x.step", "circuit.svg"):
        with pytest.raises(ForgeError):
            call(store, "cad_import_file", part_id="x", name="X", file=outside)


def test_a_drawing_is_spun_like_on_a_potters_wheel(store: ProjectStore) -> None:
    # The right half of a bowl: a floor of 30 x 5 and a wall of 5 x 20 on top of its end.
    bowl = SVG.format('<path d="M0 25 L30 25 L30 0 L25 0 L25 20 L0 20 Z"/>')
    sizes = {"width": mm(30)}
    out = call(
        store, "cad_import_file", part_id="bowl", name="Bowl", drawing=bowl, spin=True, parameters=sizes
    )
    assert size(out["part"]) == pytest.approx([60, 60, 25], abs=0.01)
    assert out["part"]["bounding_box"]["min"]["value"][2] == pytest.approx(0, abs=1e-6)
    assert volume(store, "bowl") == pytest.approx(pi * 30**2 * 5 + pi * (30**2 - 25**2) * 20, rel=1e-4)
    assert out["part"]["center_of_mass"]["value"][2] < 12.5  # its floor is at the bottom
    # A ring: further away from the axis.
    ring = SVG.format('<rect x="7" y="7" width="4" height="4"/>')
    sizes = {"width": mm(4), "inner_radius": mm(10)}
    call(store, "cad_import_file", part_id="ring", name="Ring", drawing=ring, spin=True, parameters=sizes)
    assert volume(store, "ring") == pytest.approx(pi * (14**2 - 10**2) * 4, rel=1e-4)
    names = [d["name"] for d in call(store, "cad_get_dimensions", part_id="ring")["dimensions"]]
    assert names == ["width", "inner_radius"]
    copied = copy_project(Workspace(store.root.parent), store.id).project
    assert ProjectStore(store.root.parent / copied.id).load_part("ring").file


def test_a_file_can_be_spun_too_but_not_a_model(store: ProjectStore, tmp_path: Path) -> None:
    file = keep_file(store, "logo.svg", BADGE.encode())
    part = call(store, "cad_import_file", part_id="a", name="A", file=file, spin=True)["part"]
    assert part["file"].endswith(".spun.svg") and not store.resolve(file).exists()
    model = step(store, tmp_path, Box(10, 10, 10))
    with pytest.raises(ValidationFailed, match="only a drawing"):
        call(store, "cad_import_file", part_id="b", name="B", file=model, spin=True)


def test_a_failed_import_keeps_the_file_of_another_part(store: ProjectStore, tmp_path: Path) -> None:
    file = step(store, tmp_path, Box(20, 20, 20))
    call(store, "cad_import_file", part_id="motor", name="Motor", file=file)
    with pytest.raises(ForgeError, match="scale must be"):
        call(store, "cad_import_file", part_id="motor-big", name="Big", file=file, parameters={"scale": 5000})
    assert store.resolve(file).is_file()
    call(store, "cad_set_dimensions", part_id="motor", values={"scale": 2.0})
    assert volume(store, "motor") == pytest.approx(40**3, rel=1e-3)


@pytest.mark.parametrize(
    "look",
    [
        'fill="transparent"', 'opacity="0"', 'fill="black" fill-opacity="0"', 'fill="#00000000"',
        'style="fill:#000;opacity:0"', 'style="fill: rgba(0, 0, 0, 0)"', 'display="none"',
        'visibility="hidden"',
    ],
)  # fmt: skip
def test_what_nobody_sees_is_no_material(store: ProjectStore, look: str) -> None:
    drawing = SVG.format(f'<rect width="100" height="60" {look}/><circle cx="20" cy="30" r="20"/>')
    made = call(
        store, "cad_import_file", part_id="dot", name="Dot", drawing=drawing, parameters={"width": mm(20)}
    )
    assert volume(store, "dot") == pytest.approx(pi * 10**2 * 3, rel=1e-3)
    box = made["part"]["bounding_box"]
    assert [a + b for a, b in zip(box["min"]["value"], box["max"]["value"], strict=True)][:2] == (
        pytest.approx([0, 0], abs=1e-3)
    )


def test_a_smooth_bowl_touches_its_axis(store: ProjectStore) -> None:
    """As the page draws it: the curve goes on along the axis, and doesn't bulge over it."""
    line = (
        "M0 50 C10 50 23.333 56.667 30 50 C36.667 43.333 39 16.667 40 10 C41 3.333 38.333 4.333 36 10 "
        "C33.667 15.667 32 38.333 26 44 C20 49.667 8.667 44 0 44 Z"
    )
    drawing = SVG.format(f'<path fill="black" d="{line}"/>')
    sizes = {"width": mm(40.6), "inner_radius": mm(0)}
    call(store, "cad_import_file", part_id="b", name="B", drawing=drawing, spin=True, parameters=sizes)
    assert volume(store, "b") == pytest.approx(65887, rel=1e-3)
    call(store, "cad_set_dimensions", part_id="b", values={"width": mm(20.3)})
    assert volume(store, "b") == pytest.approx(65887 / 8, rel=1e-3)
    call(store, "cad_set_dimensions", part_id="b", values={"inner_radius": mm(5)})
    assert size(store.load_part("b").model_dump(mode="json"))[0] == pytest.approx(2 * 25.3, abs=0.01)


def test_a_hole_at_the_edge_keeps_the_scale(store: ProjectStore) -> None:
    drawing = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100" data-width="80" data-left="10">'
        '<path fill="black" d="M10 90 L90 90 L90 10 L10 10 Z"/>'
        '<path fill="white" d="M5 95 L20 95 L20 5 L5 5 Z"/></svg>'
    )
    sizes = {"width": mm(80), "thickness": mm(3)}
    out = call(store, "cad_import_file", part_id="p", name="P", drawing=drawing, parameters=sizes)
    assert size(out["part"]) == pytest.approx([70, 80, 3], abs=0.01)


def test_lines_that_overlap_in_a_drawing_with_lines_only(store: ProjectStore) -> None:
    lines = [
        "M10 10 h80 v80 h-80 Z", "M20 20 h40 v40 h-40 Z", "M30 30 h45 v25 h-45 Z",
        "M65 65 h20 v20 h-20 Z", "M70 70 h5 v5 h-5 Z",
    ]  # fmt: skip
    paths = "".join(f'<path fill="none" stroke="black" d="{x}"/>' for x in lines)
    sizes = {"width": mm(80), "thickness": mm(1)}
    call(store, "cad_import_file", part_id="p", name="P", drawing=SVG.format(paths), parameters=sizes)
    assert volume(store, "p") == pytest.approx(4425 - 400 + 25, rel=1e-4)
