"""How far a part bends under a load, and where the material is loaded the most.

The part is cut into small boxes of equal size (finite elements). Every box is an elastic brick, and all of
them together must be in balance with the load. That is one large set of equations, solved step by step.

The bricks are of the kind with "incompatible modes" (Wilson, Taylor), which bend like a real beam even if
only one or two lie across a wall. It is a linear calculation: small movements, and a material that springs
back.
"""

from collections.abc import Callable
from dataclasses import dataclass

import numpy as np
from build123d.topology import Face
from forge_core.errors import ValidationFailed
from scipy import ndimage, sparse
from scipy.sparse.linalg import splu
from scipy.spatial import KDTree

from forge_mechanical.printability import PrintMesh

Report = Callable[[float], None]

_CORNERS = np.array([(x, y, z) for z in (0, 1) for y in (0, 1) for x in (0, 1)])
_BLOCK = 4  # elements along the side of a block of the coarse grid
_TOLERANCE = 1e-6
_MAX_STEPS = 3000
_RAYS = 4  # along each side of a box
_LEAST = 0.15  # boxes with less material than this are left out
_DEPTH = 0.3  # how full the eight boxes around a node must be to trust its stress; 0.5 on a flat side
_NEAR = 0.75  # in elements; a node this close to a face counts as on it


@dataclass(frozen=True)
class Region:
    """Part of the surface, as points that lie close together on it."""

    points: np.ndarray  # (n, 3), in mm


@dataclass(frozen=True)
class Push:
    region: Region
    force: np.ndarray  # N, spread evenly over the region


@dataclass(frozen=True)
class Elastic:
    stiffness: float  # Young's modulus in MPa
    poisson: float


@dataclass
class Grid:
    low: np.ndarray
    cell: np.ndarray  # mm along x, y and z
    filled: np.ndarray  # (nx, ny, nz), the part of each box that is material, 0 to 1


@dataclass
class Bending:
    """All per node, in mm and MPa."""

    grid: Grid
    nodes: np.ndarray  # (n, 3) places
    moved: np.ndarray  # (n, 3)
    stress: np.ndarray  # (n, 6): xx, yy, zz, xy, yz, zx, the mean of the elements around the node
    judged: np.ndarray  # (n,) False right beside a support or a load, where the numbers mean little
    elements: int
    reaction: np.ndarray  # N, what the supports push back; the opposite of the load
    gave: list[float]  # mm, how far the place of each push gave way, in the direction of that push

    @property
    def von_mises(self) -> np.ndarray:
        x, y, z, xy, yz, zx = self.stress.T
        return np.sqrt(((x - y) ** 2 + (y - z) ** 2 + (z - x) ** 2) / 2 + 3 * (xy**2 + yz**2 + zx**2))

    def pull(self, direction: np.ndarray) -> np.ndarray:
        """The stress that pulls the material apart along a direction; 0 where it is pressed together."""
        x, y, z = direction / np.linalg.norm(direction)
        weights = np.array([x * x, y * y, z * z, 2 * x * y, 2 * y * z, 2 * z * x])
        return np.maximum(self.stress @ weights, 0)


# --- From a surface to boxes ----------------------------------------------------------------------


def grid_of(mesh: PrintMesh, elements: int) -> Grid:
    """Boxes that fill the part, about `elements` of them. Their sides lie in the outer faces of the part."""
    points = mesh.corners.reshape(-1, 3)
    low, high = points.min(axis=0), points.max(axis=0)
    size = high - low
    side = (max(mesh.volume, 1e-9) / elements) ** (1 / 3)
    number = np.maximum(np.round(size / side), 1).astype(int)
    cell = size / number
    nx, ny, nz = (int(n) for n in number)
    # Rays go up through every column of boxes, a few through each. Where one meets the surface, it goes in or
    # out, so the length inside tells how full a box is. The rays lie a tiny bit beside even places, so that
    # none runs along an edge.
    fine = cell[:2] / _RAYS
    x = low[0] + (np.arange(nx * _RAYS) + 0.5 + 1.7e-4) * fine[0]
    y = low[1] + (np.arange(ny * _RAYS) + 0.5 + 2.3e-4) * fine[1]
    above = np.zeros((nx, ny, nz + 1))  # change of the filled height, summed up from below
    a, b, c = mesh.corners[:, 0], mesh.corners[:, 1], mesh.corners[:, 2]
    twice = (b[:, 0] - a[:, 0]) * (c[:, 1] - a[:, 1]) - (b[:, 1] - a[:, 1]) * (c[:, 0] - a[:, 0])
    flat = mesh.corners[:, :, :2]
    first = np.ceil((flat.min(axis=1) - low[:2]) / fine - 0.51).astype(int).clip(0)
    last = np.floor((flat.max(axis=1) - low[:2]) / fine - 0.49).astype(int)
    last = np.minimum(last, [nx * _RAYS - 1, ny * _RAYS - 1])
    for t in np.flatnonzero((np.abs(twice) > 1e-12) & (first <= last).all(axis=1)):
        i, j = np.arange(first[t, 0], last[t, 0] + 1), np.arange(first[t, 1], last[t, 1] + 1)
        px, py = x[i][:, None], y[j][None, :]
        u = ((b[t, 0] - px) * (c[t, 1] - py) - (b[t, 1] - py) * (c[t, 0] - px)) / twice[t]
        v = ((c[t, 0] - px) * (a[t, 1] - py) - (c[t, 1] - py) * (a[t, 0] - px)) / twice[t]
        w = 1 - u - v
        ii, jj = np.nonzero((u >= 0) & (v >= 0) & (w >= 0))
        z = u[ii, jj] * a[t, 2] + v[ii, jj] * b[t, 2] + w[ii, jj] * c[t, 2]
        height = ((z - low[2]) / cell[2]).clip(0, nz)
        k = np.minimum(height.astype(int), nz - 1)
        # A surface that faces down starts the material, one that faces up ends it.
        sign = -1 if twice[t] > 0 else 1
        np.add.at(above, (i[ii] // _RAYS, j[jj] // _RAYS, k), sign * (k + 1 - height))
        np.add.at(above, (i[ii] // _RAYS, j[jj] // _RAYS, k + 1), sign * (height - k))
    filled = np.cumsum(above, axis=2)[:, :, :nz] / _RAYS**2
    return Grid(low, cell, np.where(filled < _LEAST, 0.0, filled.clip(0, 1)))


def face_region(face: Face, spacing: float, around: tuple[np.ndarray, float] | None = None) -> Region:
    """Points on a face, or only on the part of it within some distance of a point."""
    vertices, triangles = face.tessellate(0.05)
    corners = np.array([tuple(v) for v in vertices])[np.array(triangles)]
    out = []
    for a, b, c in corners:
        longest = max(np.linalg.norm(b - a), np.linalg.norm(c - a), np.linalg.norm(c - b))
        n = int(min(np.ceil(longest / spacing), 300)) + 1
        i, j = np.meshgrid(np.arange(n + 1), np.arange(n + 1), indexing="ij")
        keep = i + j <= n
        u, v = i[keep][:, None] / n, j[keep][:, None] / n
        out.append(a + u * (b - a) + v * (c - a))
    points = np.concatenate(out)
    if around is not None:
        points = points[np.linalg.norm(points - around[0], axis=1) <= around[1]]
        points = np.concatenate([points, around[0][None]])
    return Region(points)


# --- One element ----------------------------------------------------------------------------------


def _elasticity(material: Elastic) -> np.ndarray:
    e, v = material.stiffness, material.poisson
    d = np.zeros((6, 6))
    d[:3, :3] = v
    d[range(3), range(3)] = 1 - v
    d[range(3, 6), range(3, 6)] = (1 - 2 * v) / 2
    return d * e / ((1 + v) * (1 - 2 * v))


def _strain(gradient: np.ndarray) -> np.ndarray:
    """The matrix from movements to strain, from the slopes of each shape: (n, 3) to (6, 3n)."""
    out = np.zeros((6, 3 * len(gradient)))
    x, y, z = gradient.T
    out[0, 0::3], out[1, 1::3], out[2, 2::3] = x, y, z
    out[3, 0::3], out[3, 1::3] = y, x
    out[4, 1::3], out[4, 2::3] = z, y
    out[5, 0::3], out[5, 2::3] = z, x
    return out


def _slopes(at: np.ndarray, cell: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    signs = 2 * _CORNERS - 1
    ends = 1 + signs * at
    corners = np.stack(
        [
            signs[:, 0] * ends[:, 1] * ends[:, 2],
            signs[:, 1] * ends[:, 0] * ends[:, 2],
            signs[:, 2] * ends[:, 0] * ends[:, 1],
        ],
        axis=1,
    )
    scale = 2 / cell
    return _strain(corners / 8 * scale), _strain(np.diag(-2 * at) * scale)


def _element(material: Elastic, cell: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """The stiffness of one box, and the matrix from its movements to the stress at each corner (8, 6, 24)."""
    d = _elasticity(material)
    g = 1 / np.sqrt(3)
    uu, ua, aa = np.zeros((24, 24)), np.zeros((24, 9)), np.zeros((9, 9))
    for corner in _CORNERS:
        plain, extra = _slopes((2 * corner - 1) * g, cell)
        weight = cell.prod() / 8
        uu += plain.T @ d @ plain * weight
        ua += plain.T @ d @ extra * weight
        aa += extra.T @ d @ extra * weight
    inner = np.linalg.solve(aa, ua.T)  # the extra shapes follow from the movements of the corners
    stress = []
    for corner in _CORNERS:
        plain, extra = _slopes((2 * corner - 1).astype(float), cell)
        stress.append(d @ (plain - extra @ inner))
    return uu - ua @ inner, np.array(stress)


# --- Solving --------------------------------------------------------------------------------------


def _assemble(
    connected: np.ndarray, filled: np.ndarray, stiffness: np.ndarray, count: int
) -> sparse.csr_matrix:
    total: sparse.csr_matrix | None = None
    for start in range(0, len(connected), 12_000):  # in parts, to save memory
        some = connected[start : start + 12_000]
        dofs = (some[:, :, None] * 3 + np.arange(3)).reshape(len(some), 24).astype(np.int32)
        rows = np.repeat(dofs, 24, axis=1).ravel()
        columns = np.tile(dofs, (1, 24)).ravel()
        values = np.outer(filled[start : start + 12_000], stiffness.ravel()).ravel()
        piece = sparse.coo_matrix((values, (rows, columns)), shape=(3 * count, 3 * count)).tocsr()
        total = piece if total is None else total + piece
    assert total is not None
    return total


def _coarse(places: np.ndarray, corner: np.ndarray, free: np.ndarray) -> sparse.csr_matrix:
    """Blocks of nodes that move and turn as one: the slow, long bending that the fine steps are bad at."""
    block = corner // _BLOCK
    keys = np.ravel_multi_index(tuple(block.T), tuple(block.max(axis=0) + 1))
    _, owner = np.unique(keys, return_inverse=True)
    middle = np.stack([np.bincount(owner, places[:, k]) for k in range(3)], axis=1)
    middle /= np.bincount(owner)[:, None]
    arm = places - middle[owner]
    n = len(places)
    rows, columns, values = [], [], []
    turning = [(0, 5, -arm[:, 1]), (1, 5, arm[:, 0]), (1, 3, -arm[:, 2]), (2, 3, arm[:, 1])]
    turning += [(2, 4, -arm[:, 0]), (0, 4, arm[:, 2])]
    for axis, mode, value in [*((k, k, np.ones(n)) for k in range(3)), *turning]:
        rows.append(3 * np.arange(n) + axis)
        columns.append(6 * owner + mode)
        values.append(value)
    size = (3 * n, 6 * (int(owner.max()) + 1))
    full = sparse.coo_matrix((np.concatenate(values), (np.concatenate(rows), np.concatenate(columns))), size)
    return full.tocsr()[free]


def _smoothed(coarse: sparse.csr_matrix, k: sparse.csr_matrix) -> sparse.csr_matrix:
    """The same blocks with soft borders, which fits real bending much better."""
    return (coarse - sparse.diags_array(0.5 / k.diagonal()) @ (k @ coarse)).tocsr()


def _solve(k: sparse.csr_matrix, load: np.ndarray, coarse: sparse.csr_matrix, report: Report) -> np.ndarray:
    """Conjugate gradients, helped by an exact solution for the coarse blocks in every step."""
    down = coarse.T.tocsr()
    small = (down @ k @ coarse).tocsc()
    # Blocks that can't move alone (a single node has no way to turn) would make this matrix unsolvable.
    diagonal = small.diagonal()
    small = small + sparse.diags_array(np.where(diagonal > 0, diagonal, 1) * 1e-9 + (diagonal <= 0))
    solve_small = splu(sparse.csc_matrix(small)).solve
    smooth = 0.5 / k.diagonal()

    def helped(r: np.ndarray) -> np.ndarray:
        z = smooth * r
        z += coarse @ solve_small(down @ (r - k @ z))
        return z + smooth * (r - k @ z)

    u, r = np.zeros_like(load), load.copy()
    z = helped(r)
    p = z.copy()
    size = float(np.linalg.norm(load))
    rz = float(r @ z)
    for _ in range(_MAX_STEPS):
        kp = k @ p
        step = rz / float(p @ kp)
        u += step * p
        r -= step * kp
        left = float(np.linalg.norm(r)) / size
        report(min(1.0, np.log(max(left, 1e-12)) / np.log(_TOLERANCE)) if left < 1 else 0.0)
        if left < _TOLERANCE:
            return u
        z = helped(r)
        rz, old = float(r @ z), rz
        p = z + rz / old * p
    raise ValidationFailed("the calculation didn't come to an end; try a simpler part or other supports")


def bend(
    grid: Grid, held: list[Region], pushes: list[Push], material: Elastic, report: Report = lambda _: None
) -> Bending:
    """Hold some regions still, push on others, and find the balance."""
    solid_boxes = grid.filled > 0
    pieces: np.ndarray = ndimage.label(solid_boxes)[0]  # type: ignore[index]
    shape = np.array(solid_boxes.shape) + 1

    def number(solid: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
        cells = np.argwhere(solid)
        flat = np.ravel_multi_index(tuple((cells[:, None] + _CORNERS).reshape(-1, 3).T), tuple(shape))
        used, connected = np.unique(flat, return_inverse=True)
        corner = np.stack(np.unravel_index(used, tuple(shape)), axis=1)
        return cells, connected.reshape(-1, 8), corner, used

    def on(region: Region, places: np.ndarray) -> np.ndarray:
        distance, _ = KDTree(region.points).query(places, distance_upper_bound=2 * float(grid.cell.max()))
        return distance <= _NEAR * float(grid.cell.max())

    cells, connected, corner, _ = number(solid_boxes)
    if not len(cells):
        raise ValidationFailed("the part is too thin to calculate")
    places = grid.low + corner * grid.cell
    is_held = np.any([on(r, places) for r in held], axis=0) if held else np.zeros(len(places), dtype=bool)
    # Loose bits have no place to stand on: thin spots that the boxes missed, or a second body.
    piece = pieces[tuple(cells.T)]
    standing = np.unique(piece[is_held[connected].sum(axis=1) >= 3])
    if not len(standing):
        raise ValidationFailed("the part isn't held anywhere")
    keep = np.isin(pieces, standing)
    if not keep[solid_boxes].all():
        cells, connected, corner, _ = number(keep)
        places = grid.low + corner * grid.cell
        is_held = np.any([on(r, places) for r in held], axis=0)

    filled = grid.filled[tuple(cells.T)]
    # The outer sides of the boxes, to spread each load by area.
    solid = np.pad(keep, 1)
    load = np.zeros((len(places), 3))
    pushed = np.zeros(len(places), dtype=bool)
    shares = []
    sides = []
    for axis in range(3):
        for end in (0, 1):
            step = np.zeros(3, dtype=int)
            step[axis] = 2 * end - 1
            bare = ~solid[tuple((cells + 1 + step).T)]
            sides.append((connected[bare][:, _CORNERS[:, axis] == end], np.delete(grid.cell, axis).prod()))
    for push in pushes:
        there = on(push.region, places) & ~is_held
        share = np.zeros(len(places))
        for nodes, area in sides:
            whole = nodes[there[nodes].all(axis=1)]
            np.add.at(share, whole.ravel(), area / 4)
        if not share.any():
            share = there.astype(float)
        if not share.any():
            raise ValidationFailed("a load is on a place that is held, or on a loose or very thin bit")
        load += share[:, None] / share.sum() * push.force
        pushed |= share > 0
        shares.append(share / share.sum())
    if not np.linalg.norm(load):
        raise ValidationFailed("the loads cancel each other out exactly")

    stiffness, to_stress = _element(material, grid.cell)
    k = _assemble(connected, filled, stiffness, len(places))
    free = np.flatnonzero(np.repeat(~is_held, 3))
    inside = k[free][:, free].tocsr()
    solved = _solve(inside, load.ravel()[free], _smoothed(_coarse(places, corner, free), inside), report)
    u = np.zeros(3 * len(places))
    u[free] = solved
    moved = u.reshape(-1, 3)
    reaction = (k @ u).reshape(-1, 3)[is_held].sum(axis=0)

    at_corners = np.einsum("cij,ej->eci", to_stress, moved[connected].reshape(-1, 24))
    weight = np.repeat(filled, 8)  # a nearly empty box says little about the material around it
    around = np.bincount(connected.ravel(), weight, len(places))
    stress = np.stack(
        [np.bincount(connected.ravel(), at_corners[:, :, i].ravel() * weight, len(places)) for i in range(6)],
        axis=1,
    )
    beside = np.zeros(len(places), dtype=bool)
    beside[connected[(is_held | pushed)[connected].any(axis=1)]] = True
    # The outer corners of boxes that are hardly filled lie beside the real part; their stress is too high.
    deep = around / 8 >= _DEPTH
    judged = ~beside & deep if (~beside & deep).any() else ~beside
    gave = [
        float(s @ moved @ p.force / max(np.linalg.norm(p.force), 1e-12))
        for s, p in zip(shares, pushes, strict=True)
    ]
    return Bending(grid, places, moved, stress / around[:, None], judged, len(cells), reaction, gave)


def blow(gave: float, height: float) -> float:
    """How many times its own weight something pushes for a moment, when it falls onto a springy part from
    `height`. The part gives way by `gave` under the same thing at rest; both lengths have the same unit.

    All the energy of the fall goes into bending the part, as in textbooks (Shigley's Mechanical Engineering
    Design, shock and impact): W * (h + d) = k * d^2 / 2."""
    return 1 + float(np.sqrt(1 + 2 * height / gave))


def highest(values: np.ndarray, judged: np.ndarray) -> tuple[float, int]:
    """The highest value and its node, without the few single points where the steps of the grid make a peak
    that isn't in the real part."""
    kept = np.flatnonzero(judged) if judged.any() else np.arange(len(values))
    order = kept[np.argsort(values[kept])]
    n = order[-1 - len(order) // 5000]
    return float(values[n]), int(n)


def surface_view(mesh: PrintMesh, side: float, most: int = 60_000) -> tuple[np.ndarray, np.ndarray]:
    """The surface of the part in triangles that are small enough to show how it bends: places and corners."""
    corners = mesh.corners
    while True:
        done, todo = [], corners
        total = 0
        while len(todo) and total <= most:
            sides = np.linalg.norm(np.roll(todo, -1, axis=1) - todo, axis=2)
            start = sides.argmax(axis=1)
            rows = np.arange(len(todo))
            small = sides[rows, start] <= side
            done.append(todo[small])
            total += int(small.sum())
            rows, start = rows[~small], start[~small]
            a, b, c = (todo[rows, (start + i) % 3] for i in range(3))
            middle = (a + b) / 2  # the longest side is cut on both sides alike, so no gaps open
            todo = np.concatenate([np.stack([a, middle, c], axis=1), np.stack([middle, b, c], axis=1)])
        if not len(todo):
            break
        side *= 1.4
    points, index = np.unique(np.round(np.concatenate(done).reshape(-1, 3), 4), axis=0, return_inverse=True)
    return points, index.reshape(-1, 3)


def at_points(result: Bending, values: np.ndarray, points: np.ndarray) -> np.ndarray:
    """Values of the nodes at other places, mixed from the nearest ones."""
    distance, near = KDTree(result.nodes).query(points, k=min(4, len(result.nodes)))
    share = 1 / np.maximum(distance, 1e-6)
    share /= share.sum(axis=1, keepdims=True)
    return np.einsum("nk,nk...->n...", share, values[near])
