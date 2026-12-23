"""Estimates of how well a part prints in layers. Everything is measured on the STL that the user downloads.

These are simple geometric checks, not a slicer: they know nothing of temperature, speed, cooling or bridges.
"""

import tempfile
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from build123d.topology import Shape
from forge_core.errors import ValidationFailed

from forge_mechanical.geometry import write_stl

_STL = np.dtype([("normal", "<f4", 3), ("corners", "<f4", (3, 3)), ("attribute", "<u2")])
_WELD_MM = 1e-4
_ON_BED_MM = 0.05
_MAX_RAYS = 15_000
_LEAF = 4  # triangles per box at the bottom of the tree
_OPPOSITE = 0.82  # about 35 deg; steeper pairs of faces are an edge of the part, not a wall
_ANGLES = np.arange(180)


@dataclass(frozen=True)
class PrintMesh:
    """The triangles of an STL file, without empty ones. All in mm."""

    corners: np.ndarray  # (n, 3, 3)
    normals: np.ndarray  # (n, 3), pointing out of the part
    areas: np.ndarray  # (n,)
    open_edges: int  # edges that don't join exactly two sides; 0 for a closed mesh

    @property
    def volume(self) -> float:
        """In mm^3. Only meaningful for a closed mesh."""
        a, b, c = self.corners[:, 0], self.corners[:, 1], self.corners[:, 2]
        return float(np.einsum("ij,ij->i", a, np.cross(b, c)).sum() / 6)

    @property
    def size(self) -> np.ndarray:
        points = self.corners.reshape(-1, 3)
        return points.max(axis=0) - points.min(axis=0)


@dataclass(frozen=True)
class Wall:
    thickness: float  # mm
    position: np.ndarray  # the middle of the wall there


@dataclass(frozen=True)
class Resting:
    """The part lying on the bed with the side facing `down` at the bottom."""

    down: np.ndarray
    fits: bool | None  # None if no bed was given
    turn: int  # degrees around the vertical axis for the part to fit, 0 if none is needed
    height: float
    contact: float  # mm^2 that lies flat on the bed
    overhang: float  # mm^2 that is too flat to print without support


def mesh_from_triangles(corners: np.ndarray) -> PrintMesh:
    corners = np.asarray(corners, dtype=float)
    cross = np.cross(corners[:, 1] - corners[:, 0], corners[:, 2] - corners[:, 0])
    length = np.linalg.norm(cross, axis=1)
    # The shift keeps round numbers away from the border between two cells.
    cells = np.floor(corners.reshape(-1, 3) / _WELD_MM + 0.37).astype(np.int64)
    ids = np.unique(cells, axis=0, return_inverse=True)[1].reshape(-1, 3)
    solid = (ids[:, 0] != ids[:, 1]) & (ids[:, 1] != ids[:, 2]) & (ids[:, 2] != ids[:, 0])
    edges = np.concatenate([ids[solid][:, pair] for pair in ([0, 1], [1, 2], [2, 0])])
    count = int(ids.max()) + 1
    there, back = edges[:, 0] * count + edges[:, 1], edges[:, 1] * count + edges[:, 0]
    keys, number = np.unique(there, return_counts=True)
    other_keys, other_number = np.unique(back, return_counts=True)
    matched = np.zeros(len(keys), dtype=np.int64)
    at = np.minimum(np.searchsorted(other_keys, keys), len(other_keys) - 1)
    found = other_keys[at] == keys
    matched[found] = other_number[at][found]
    keep = solid & (length > 1e-12)
    return PrintMesh(
        corners=corners[keep],
        normals=cross[keep] / length[keep][:, None],
        areas=length[keep] / 2,
        open_edges=int(np.abs(number - matched).sum()),
    )


def print_mesh(shape: Shape) -> PrintMesh:
    """The mesh exactly as it is exported."""
    with tempfile.TemporaryDirectory(prefix="forge-print-") as folder:
        path = Path(folder, "part.stl")
        write_stl(shape, path)
        data = np.frombuffer(path.read_bytes(), dtype=_STL, offset=84)
    if not len(data):
        raise ValidationFailed("the part has no surface to print")
    return mesh_from_triangles(data["corners"])


# --- Walls ----------------------------------------------------------------------------------------


def _samples(mesh: PrintMesh) -> tuple[np.ndarray, np.ndarray]:
    """Points on the triangles, and the triangle of each. Long triangles get points along their length,
    because two round holes that cross come closest in the middle of theirs."""
    corners = mesh.corners
    sides = np.linalg.norm(np.roll(corners, -1, axis=1) - corners, axis=2)
    start = sides.argmax(axis=1)
    rows = np.arange(len(corners))
    a, b, c = (corners[rows, (start + k) % 3] for k in range(3))
    longest = sides[rows, start]
    spacing = 1.0
    while True:
        number = np.minimum(np.ceil(longest / spacing), 400).astype(int) + 1
        owner = np.repeat(rows, number)
        first = np.repeat(np.cumsum(number) - number, number)
        along = ((np.arange(len(owner)) - first) / (number[owner] - 1) * 0.98 + 0.01)[:, None]
        line = a[owner] * (1 - along) + b[owner] * along
        points = np.concatenate(
            [c * 0.98 + (a + b) * 0.01, *(line * (1 - part) + c[owner] * part for part in (0.02, 0.4))]
        )
        owners = np.concatenate([rows, owner, owner])
        # Thin triangles lie close together, so one point per small cube and direction is enough.
        cell = np.concatenate([np.floor(points / spacing), np.round(mesh.normals[owners] * 4)], axis=1)
        one_each = np.unique(cell.astype(np.int32), axis=0, return_index=True)[1]
        if len(one_each) <= _MAX_RAYS or spacing > 1e4:
            return points[one_each], owners[one_each]
        spacing *= 1.5


def _pieces(corners: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Large triangles cut in smaller ones, and the triangle that each is a piece of. The box around a long,
    slanted one is mostly empty, but every ray through that box would have to be tried."""
    points = corners.reshape(-1, 3)
    allowed = float((points.max(axis=0) - points.min(axis=0)).max()) / 20
    done, owners, owner = [], [], np.arange(len(corners))
    while len(corners):
        sides = np.linalg.norm(np.roll(corners, -1, axis=1) - corners, axis=2)
        start = sides.argmax(axis=1)
        rows = np.arange(len(corners))
        small = np.sort(np.ptp(corners, axis=1), axis=1)[:, 1] <= allowed
        done.append(corners[small])
        owners.append(owner[small])
        rows, start, owner = rows[~small], start[~small], np.tile(owner[~small], 2)
        a, b, c = (corners[rows, (start + k) % 3] for k in range(3))
        middle = (a + b) / 2
        corners = np.concatenate([np.stack([a, middle, c], axis=1), np.stack([middle, b, c], axis=1)])
    return np.concatenate(done), np.concatenate(owners)


class _Tree:
    """Boxes around boxes around triangles, to find what a ray hits without trying every triangle."""

    def __init__(self, corners: np.ndarray) -> None:
        corners, self.owner = _pieces(corners)
        centre = corners.mean(axis=1)
        low = centre.min(axis=0)
        cell = ((centre - low) / max(float((centre.max(axis=0) - low).max()), 1e-9) * 1023).astype(np.int64)
        code = np.zeros(len(corners), dtype=np.int64)
        for bit in range(10):  # neighbours in space become neighbours in the list
            for axis in range(3):
                code |= ((cell[:, axis] >> bit) & 1) << (3 * bit + axis)
        self.order = np.argsort(code, kind="stable")
        leaves = 1
        while leaves * _LEAF < len(corners):
            leaves *= 2
        slots = np.full(leaves * _LEAF, -1)
        slots[: len(corners)] = self.order
        self.slots = slots.reshape(leaves, _LEAF)
        lows = np.full((leaves * _LEAF, 3), np.inf)
        highs = np.full((leaves * _LEAF, 3), -np.inf)
        lows[: len(corners)] = corners[self.order].min(axis=1)
        highs[: len(corners)] = corners[self.order].max(axis=1)
        low, high = lows.reshape(leaves, _LEAF, 3).min(axis=1), highs.reshape(leaves, _LEAF, 3).max(axis=1)
        self.levels = [(low, high)]
        while len(low) > 1:
            low, high = low.reshape(-1, 2, 3).min(axis=1), high.reshape(-1, 2, 3).max(axis=1)
            self.levels.append((low, high))
        self.levels.reverse()
        self.a = corners[:, 0]
        self.ab, self.ac = corners[:, 1] - corners[:, 0], corners[:, 2] - corners[:, 0]

    def first_hits(
        self, origins: np.ndarray, directions: np.ndarray, limit: float
    ) -> tuple[np.ndarray, np.ndarray]:
        """Distance to the first triangle and its index, or infinity and -1."""
        with np.errstate(divide="ignore"):
            inverse = 1 / np.where(np.abs(directions) < 1e-12, 1e-12, directions)
        rays, boxes = np.arange(len(origins)), np.zeros(len(origins), dtype=np.int64)
        for level, (low, high) in enumerate(self.levels):
            if level:
                rays = np.repeat(rays, 2)
                boxes = np.repeat(boxes * 2, 2)
                boxes[1::2] += 1
            one = (low[boxes] - 1e-6 - origins[rays]) * inverse[rays]
            two = (high[boxes] + 1e-6 - origins[rays]) * inverse[rays]
            enter, leave = np.minimum(one, two).max(axis=1), np.maximum(one, two).min(axis=1)
            hit = (enter <= leave) & (leave >= 0) & (enter <= limit)
            rays, boxes = rays[hit], boxes[hit]
        rays = np.repeat(rays, _LEAF)
        triangles = self.slots[boxes].reshape(-1)
        rays, triangles = rays[triangles >= 0], triangles[triangles >= 0]
        d, ab, ac = directions[rays], self.ab[triangles], self.ac[triangles]
        p = np.cross(d, ac)
        det = np.einsum("ij,ij->i", ab, p)
        with np.errstate(divide="ignore", invalid="ignore"):
            s = origins[rays] - self.a[triangles]
            u = np.einsum("ij,ij->i", s, p) / det
            k = np.cross(s, ab)
            v = np.einsum("ij,ij->i", d, k) / det
            t = np.einsum("ij,ij->i", ac, k) / det
            good = (np.abs(det) > 1e-12) & (u >= -1e-7) & (v >= -1e-7) & (u + v <= 1 + 1e-7)
            good &= (t > 1e-3) & (t <= limit)
        rays, triangles, t = rays[good], triangles[good], t[good]
        distance, index = np.full(len(origins), np.inf), np.full(len(origins), -1)
        order = np.argsort(-t)  # the nearest is written last
        distance[rays[order]], index[rays[order]] = t[order], self.owner[triangles[order]]
        return distance, index


def thinnest_wall(mesh: PrintMesh) -> Wall | None:
    """The shortest way through material between two sides that face away from each other. It looks from many
    points on the surface, so a very small thin spot between them can be missed."""
    points, owner = _samples(mesh)
    # In mixed order, a thin spot is soon found. From then on only shorter rays matter, and those are fast.
    order = np.random.default_rng(0).permutation(len(points))
    points, owner = points[order], owner[order]
    inward = -mesh.normals[owner]
    tree = _Tree(mesh.corners)
    best: Wall | None = None
    for first in (10.0, np.inf):  # nearly every part has a wall under 10 mm
        at = 0
        while at < len(points):
            part = slice(at, at + (4096 if best else 512))
            at = part.stop
            limit = best.thickness if best else first
            distance, index = tree.first_hits(points[part], inward[part], limit)
            facing = np.einsum("ij,ij->i", mesh.normals[index], inward[part]) > _OPPOSITE
            distance = np.where((index >= 0) & facing, distance, np.inf)
            n = int(distance.argmin())
            if distance[n] < limit:
                middle = points[part][n] + inward[part][n] * distance[n] / 2
                best = Wall(float(distance[n]), middle)
        if best:
            break
    return best


# --- Orientation ----------------------------------------------------------------------------------


def _sides(mesh: PrintMesh) -> list[np.ndarray]:
    """Directions that may point down: as drawn first, then the other axes, then the largest flat sides."""
    out = [
        np.array(v, dtype=float)
        for v in ([0, 0, -1], [0, 0, 1], [0, -1, 0], [0, 1, 0], [-1, 0, 0], [1, 0, 0])
    ]
    rounded, inverse = np.unique(np.round(mesh.normals, 3), axis=0, return_inverse=True)
    area = np.bincount(inverse.reshape(-1), weights=mesh.areas)
    for n in np.argsort(-area)[:12]:
        side = rounded[n] / np.linalg.norm(rounded[n])
        if area[n] > 0.02 * mesh.areas.sum() and all(side @ other < 0.999 for other in out):
            out.append(side)
    return out


def _footprint(points: np.ndarray, down: np.ndarray) -> np.ndarray:
    """Width of the part on the bed for each angle in `_ANGLES`; the depth is the width 90 degrees on."""
    # As drawn, and for the other axes too, the bed's x and y are axes of the drawing.
    helper = np.eye(3)[0] if abs(down[0]) < 0.9 else np.eye(3)[1]
    x = helper - down * (helper @ down)
    x /= np.linalg.norm(x)
    flat = np.stack([points @ x, points @ np.cross(-down, x)], axis=1)
    radians = np.radians(_ANGLES)
    seen = flat @ np.stack([np.cos(radians), np.sin(radians)])
    return seen.max(axis=0) - seen.min(axis=0)


def resting_positions(
    mesh: PrintMesh, max_overhang_deg: float, bed: tuple[float, float, float] | None
) -> list[Resting]:
    """Every orientation that was tried, the one as drawn first. An overhang of 0 deg is a vertical wall, and
    90 deg a flat ceiling."""
    points = np.unique(mesh.corners.reshape(-1, 3), axis=0)
    limit = np.sin(np.radians(min(max_overhang_deg + 0.5, 90)))
    out = []
    for down in _sides(mesh):
        depth = mesh.corners @ down
        bottom = depth.max()
        height = float(bottom - depth.min())
        facing = mesh.normals @ down
        lying = depth.min(axis=1) > bottom - _ON_BED_MM
        contact = float(mesh.areas[lying & (facing > 0.999)].sum())
        overhang = float(mesh.areas[~lying & (facing > limit)].sum())
        fits, turn = None, 0
        if bed is not None:
            width = _footprint(points, down)
            good = (width <= bed[0] + 1e-3) & (np.roll(width, -90) <= bed[1] + 1e-3)
            fits = bool(good.any()) and height <= bed[2] + 1e-3
            if good.any():
                turn = next((a for a in (0, 90) if good[a]), int(good.argmax()))
        out.append(Resting(down, fits, turn, height, contact, overhang))
    return out


def suggest(mesh: PrintMesh, positions: list[Resting]) -> Resting:
    """One that fits, with little to support, then the largest flat side on the bed, then the lowest."""
    step = max(10.0, 0.02 * float(mesh.areas.sum()))  # smaller differences in support don't matter
    return min(
        positions,
        key=lambda p: (p.fits is False, int(p.overhang / step), -round(p.contact, 1), round(p.height, 1)),
    )
