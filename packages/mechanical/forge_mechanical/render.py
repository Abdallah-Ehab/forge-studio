"""Orthographic PNG views, drawn by a small software rasteriser, so no GPU or display is needed."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from math import cos, floor, log10, radians, sin
from pathlib import Path
from typing import Literal

import numpy as np
from build123d import Align, Box, Location
from build123d.topology import Shape
from forge_core.errors import ValidationFailed
from PIL import Image, ImageDraw, ImageFont

from forge_mechanical.geometry import PALETTE, Mesh, placed, tessellate

View = Literal["iso", "front", "back", "left", "right", "top", "bottom", "section"]
Axis = Literal["x", "y", "z"]

# For each view, the directions in Forge coordinates that point right and up on the page.
_VIEWS: dict[str, tuple[list[float], list[float]]] = {
    "front": ([1, 0, 0], [0, 0, 1]),  # seen from -Y
    "back": ([-1, 0, 0], [0, 0, 1]),
    "right": ([0, 1, 0], [0, 0, 1]),  # seen from +X
    "left": ([0, -1, 0], [0, 0, 1]),
    "top": ([1, 0, 0], [0, 1, 0]),
    "bottom": ([1, 0, 0], [0, -1, 0]),
}
_A, _E = radians(-45), radians(30)
_VIEWS["iso"] = (
    [cos(_A + np.pi / 2), sin(_A + np.pi / 2), 0],
    [-sin(_E) * cos(_A), -sin(_E) * sin(_A), cos(_E)],
)  # seen from +X, -Y, +Z
_SECTION_VIEW = {"x": "right", "y": "front", "z": "top"}

_BACKGROUND = (250, 250, 252)
_CUT = np.array([225, 90, 60]) / 255
_SCALE = 2  # supersampling
_CHUNK_PIXELS = 4_000_000


@dataclass(frozen=True)
class Body:
    id: str
    shape: Shape
    matrix: np.ndarray


@dataclass
class _Scene:
    vertices: np.ndarray
    normals: np.ndarray
    triangles: np.ndarray
    colors: np.ndarray  # per triangle
    faces: np.ndarray  # unique CAD face id per triangle


def _build(
    meshes: Mapping[int, Mesh],
    cut: tuple[int, float] | None,
    colors: Sequence[tuple[int, int, int]] = PALETTE,
) -> _Scene:
    """`meshes` is keyed by body index, so a body keeps its colour when others are cut away."""
    v, n, t, c, f = [], [], [], [], []
    vertex_offset = face_offset = 0
    for index, mesh in meshes.items():
        color = np.tile(np.array(colors[index % len(colors)]) / 255, (len(mesh.triangles), 1))
        if cut:
            axis, position = cut
            on_plane = np.all(np.abs(mesh.vertices[mesh.triangles][:, :, axis] - position) < 1e-4, axis=1)
            color[on_plane] = _CUT * 0.75 + color[on_plane] * 0.25
        v.append(mesh.vertices)
        n.append(mesh.normals)
        t.append(mesh.triangles + vertex_offset)
        c.append(color)
        f.append(mesh.faces + face_offset)
        vertex_offset += len(mesh.vertices)
        face_offset += int(mesh.faces.max()) + 1
    return _Scene(np.vstack(v), np.vstack(n), np.vstack(t), np.vstack(c), np.concatenate(f))


def _rasterise(scene: _Scene, points: np.ndarray, width: int, height: int) -> tuple[np.ndarray, ...]:
    """Z-buffer of triangle ids. `points` are pixel x, y and depth towards the viewer."""
    corners = points[scene.triangles]
    low = np.clip(np.floor(corners[:, :, :2].min(axis=1)).astype(int), 0, [width - 1, height - 1])
    high = np.clip(np.ceil(corners[:, :, :2].max(axis=1)).astype(int), 0, [width - 1, height - 1])
    a, b, c = corners[:, 0], corners[:, 1], corners[:, 2]
    area = (b[:, 0] - a[:, 0]) * (c[:, 1] - a[:, 1]) - (b[:, 1] - a[:, 1]) * (c[:, 0] - a[:, 0])
    size = (high - low + 1).prod(axis=1)
    usable = np.flatnonzero(np.abs(area) > 1e-9)
    depth = np.full(width * height, -np.inf)
    ids = np.full(width * height, -1)

    ends = np.cumsum(size[usable])
    start = 0
    while start < len(usable):
        base = ends[start - 1] if start else 0
        stop = max(start + 1, int(np.searchsorted(ends, base + _CHUNK_PIXELS)))
        tri = usable[start:stop]
        start = stop
        counts = size[tri]
        owner = np.repeat(tri, counts)
        local = np.arange(counts.sum()) - np.repeat(np.cumsum(counts) - counts, counts)
        columns = (high - low + 1)[owner, 0]
        x, y = low[owner, 0] + local % columns, low[owner, 1] + local // columns
        px, py = x + 0.5, y + 0.5
        pa, pb, pc = a[owner], b[owner], c[owner]
        w1 = (px - pa[:, 0]) * (pc[:, 1] - pa[:, 1]) - (py - pa[:, 1]) * (pc[:, 0] - pa[:, 0])
        w2 = (pb[:, 0] - pa[:, 0]) * (py - pa[:, 1]) - (pb[:, 1] - pa[:, 1]) * (px - pa[:, 0])
        w1, w2 = w1 / area[owner], w2 / area[owner]
        inside = (w1 >= -1e-9) & (w2 >= -1e-9) & (w1 + w2 <= 1 + 1e-9)
        z = (pa[:, 2] + w1 * (pb[:, 2] - pa[:, 2]) + w2 * (pc[:, 2] - pa[:, 2]))[inside]
        pixel, owner = (y * width + x)[inside], owner[inside]
        order = np.argsort(z, kind="stable")  # the nearest is written last
        pixel, z, owner = pixel[order], z[order], owner[order]
        nearest = np.full(width * height, -1)
        nearest[pixel] = np.arange(len(pixel))
        hit = np.flatnonzero(nearest >= 0)
        better = hit[z[nearest[hit]] > depth[hit]]
        depth[better] = z[nearest[better]]
        ids[better] = owner[nearest[better]]
    return ids.reshape(height, width), depth.reshape(height, width)


def _nice(length: float) -> float:
    base = 10 ** floor(log10(length))
    return max(m * base for m in (1, 2, 5) if m * base <= length)


def _draw(
    scene: _Scene, look: tuple[list[float], list[float]], title: str | None, size: tuple[int, int]
) -> Image.Image:
    right, up = (np.array(d, dtype=float) for d in look)
    towards = np.cross(right, up)
    basis = np.stack([right, up, towards])
    p = scene.vertices @ basis.T
    low, high = p.min(axis=0), p.max(axis=0)
    width, height = size[0] * _SCALE, size[1] * _SCALE
    margin = (70 if title is not None else 24) * _SCALE
    span = np.maximum(high - low, 1e-6)
    scale = min((width - 2 * margin) / span[0], (height - 2 * margin) / span[1])
    middle = (low + high) / 2
    points = np.empty_like(p)
    points[:, 0] = width / 2 + (p[:, 0] - middle[0]) * scale
    points[:, 1] = height / 2 - (p[:, 1] - middle[1]) * scale
    points[:, 2] = p[:, 2]
    ids, depth = _rasterise(scene, points, width, height)

    image = np.empty((height, width, 3))
    image[:] = np.array(_BACKGROUND) / 255
    seen = ids >= 0
    normals = scene.normals[scene.triangles].mean(axis=1) @ basis.T
    normals /= np.maximum(np.linalg.norm(normals, axis=1, keepdims=True), 1e-9)
    light = np.array([-0.35, 0.5, 0.8])
    shade = 0.45 + 0.55 * np.clip(normals @ (light / np.linalg.norm(light)), 0, 1)
    image[seen] = (scene.colors * shade[:, None])[ids[seen]]

    # Edges: where the CAD face changes between neighbouring pixels, or the depth jumps.
    face = np.where(seen, scene.faces[ids], -1)
    edge = np.zeros_like(seen)
    jump = 0.02 * float(np.linalg.norm(high - low))
    finite = np.where(seen, depth, low[2] - 10 * jump)
    for axis in (0, 1):
        change = np.diff(face, axis=axis) != 0
        change |= np.abs(np.diff(finite, axis=axis)) > jump
        first = [slice(None), slice(None)]
        first[axis] = slice(0, -1)
        edge[tuple(first)] |= change
    image[edge] = (0.13, 0.15, 0.2)

    picture = Image.fromarray((image * 255).astype(np.uint8)).resize(size, Image.Resampling.LANCZOS)
    if title is not None:
        _annotate(picture, basis, title, span, scale / _SCALE)
    return picture


def _annotate(picture: Image.Image, basis: np.ndarray, title: str, span: np.ndarray, scale: float) -> None:
    draw = ImageDraw.Draw(picture)
    font = ImageFont.load_default(size=16)
    ink = (30, 34, 45)
    draw.text((12, 10), title, fill=ink, font=font)
    width, height = picture.size
    bar = _nice(width / 4 / scale)
    x0, y0 = 16, height - 22
    draw.line([(x0, y0), (x0 + bar * scale, y0)], fill=ink, width=3)
    draw.text((x0, y0 - 24), f"{bar:g} mm", fill=ink, font=font)
    extents = f"{span[0]:.1f} x {span[1]:.1f} mm on page"
    draw.text((width - 12, height - 30), extents, fill=ink, font=font, anchor="ra")
    # Axis triad, top right.
    cx, cy = width - 50, 50
    for i, (name, color) in enumerate((("X", (200, 50, 50)), ("Y", (40, 150, 60)), ("Z", (50, 80, 210)))):
        dx, dy = basis[0, i] * 30, -basis[1, i] * 30
        if abs(dx) + abs(dy) > 2:
            draw.line([(cx, cy), (cx + dx, cy + dy)], fill=color, width=3)
            draw.text((cx + dx * 1.35, cy + dy * 1.35), name, fill=color, font=font, anchor="mm")


def _only(scene: _Scene, keep: np.ndarray) -> _Scene:
    """Some of the triangles. All points stay, so that a picture of them has the same frame."""
    return _Scene(scene.vertices, scene.normals, scene.triangles[keep], scene.colors[keep], scene.faces[keep])


def _facing(scene: _Scene, look: tuple[list[float], list[float]]) -> np.ndarray:
    """The triangles that a viewer can see at all: those of closed bodies that don't face away."""
    towards = np.cross(np.array(look[0]), np.array(look[1]))
    a, b, c = (scene.vertices[scene.triangles[:, k]] for k in range(3))
    return np.cross(b - a, c - a) @ towards > 0


class StepScene:
    """Closed bodies that are already in place, each in its own colour. Those from `first_new` on are new."""

    def __init__(self, bodies: Sequence[tuple[Mesh, tuple[int, int, int]]], first_new: int) -> None:
        self._scene = _build({n: mesh for n, (mesh, _) in enumerate(bodies)}, None, [c for _, c in bodies])
        self._new = np.concatenate(
            [np.full(len(m.triangles), n >= first_new) for n, (m, _) in enumerate(bodies)]
        )
        self._first = first_new

    def new_seen(self, look: tuple[list[float], list[float]]) -> tuple[float, float]:
        """How much of the picture the new bodies take, and how much they would take without the others."""
        size = 160
        right, up = (np.array(d, dtype=float) for d in look)
        points = self._scene.vertices @ np.stack([right, up, np.cross(right, up)]).T
        low, high = points.min(axis=0), points.max(axis=0)
        points[:, :2] = (points[:, :2] - low[:2]) * (size - 1) / max(float((high - low)[:2].max()), 1e-6)
        front = _facing(self._scene, look)
        ids, _ = _rasterise(_only(self._scene, front), points, size, size)
        seen = float(((ids >= 0) & self._new[front][ids]).mean())
        alone, _ = _rasterise(_only(self._scene, front & self._new), points, size, size)
        return seen, float((alone >= 0).mean())

    def draw(self, look: tuple[list[float], list[float]], size: tuple[int, int]) -> Image.Image:
        """Without any writing on the picture. New bodies that are mostly hidden shine through."""
        front = _facing(self._scene, look)
        picture = _draw(_only(self._scene, front), look, None, size)
        seen, alone = self.new_seen(look)
        if not self._first or seen > 0.35 * alone:
            return picture
        through = _draw(_only(self._scene, front & self._new), look, None, size)
        drawn = np.abs(np.asarray(through, dtype=int) - _BACKGROUND).sum(axis=2) > 30
        return Image.composite(Image.blend(picture, through, 0.6), picture, Image.fromarray(drawn))


def render_views(
    bodies: list[Body],
    views: list[View],
    folder: Path,
    prefix: str,
    *,
    size: tuple[int, int] = (900, 700),
    section_axis: Axis = "x",
    section_at: float | None = None,
) -> Mapping[View, Path]:
    """Write one PNG per view. The section keeps the half behind the plane, with cut faces in red."""
    if not bodies:
        raise ValidationFailed("there is nothing to render")
    solids = [placed(b.shape, b.matrix) for b in bodies]
    scene = _build({i: tessellate(s, 0.1, 0.35) for i, s in enumerate(solids)}, None)
    folder.mkdir(parents=True, exist_ok=True)
    out: dict[View, Path] = {}
    for view in dict.fromkeys(views):
        path = folder / f"{prefix}_{view}.png"
        if view == "section":
            axis = "xyz".index(section_axis)
            low, high = scene.vertices[:, axis].min(), scene.vertices[:, axis].max()
            at = float((low + high) / 2 if section_at is None else section_at)
            cut = _section(solids, axis, at)
            if not cut:
                raise ValidationFailed(f"nothing remains behind the section plane at {at:g} mm")
            name = _SECTION_VIEW[section_axis]
            title = f"section at {section_axis}={at:g} mm, {name} view"
            image = _draw(_build(cut, (axis, at)), _VIEWS[name], title, size)
        else:
            image = _draw(scene, _VIEWS[view], f"{view} view", size)
        image.save(path)
        out[view] = path
    return out


def _section(solids: list[Shape], axis: int, at: float) -> dict[int, Mesh]:
    """Meshes of the material behind the plane, as seen by the section's view."""
    # The front view looks along +Y, so it keeps y > at; the right and top views keep the lower side.
    keep_upper = axis == 1
    big = 1e4
    where = [0.0, 0.0, 0.0]
    where[axis] = at + (big / 2 if keep_upper else -big / 2)
    half = Box(big, big, big, align=Align.CENTER).moved(Location((where[0], where[1], where[2])))
    meshes = {}
    for index, solid in enumerate(solids):
        rest = solid & half
        if rest and rest.solids():
            meshes[index] = tessellate(rest, 0.1, 0.35)
    return meshes
