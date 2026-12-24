"""Placing parts next to each other on a printer's bed, and writing them as a 3MF file that slicers open.

Parts are placed by their real outline from above, not by a box around them, so an L-shaped part leaves room
for a small one in its corner. One part is never put on top of or under another.
"""

import io
import zipfile
from dataclasses import dataclass, field
from xml.sax.saxutils import quoteattr

import numpy as np
from PIL import Image, ImageDraw

from forge_mechanical.printability import PrintMesh, Resting

CELL_MM = 1.0
_FINE = 4  # the outline is drawn this much finer, and each cell that it touches is taken
_TURNS = (0, 90, 180, 270)
_TIME = (1980, 1, 1, 0, 0, 0)  # the same parts always give the same file


@dataclass(frozen=True)
class Lying:
    """A part in the position in which it's printed. Its outline starts at x 0 and y 0."""

    corners: np.ndarray  # (n, 3, 3), with the lowest point at z 0
    width: float
    depth: float
    height: float


@dataclass(frozen=True)
class Placed:
    index: int  # which of the given parts
    x: float  # of the left edge, from the left edge of the bed
    y: float
    lying: Lying


@dataclass
class Bed:
    placed: list[Placed] = field(default_factory=list)


def lay(mesh: PrintMesh, position: Resting, extra_turn: int = 0) -> Lying:
    """The part with the side of `position` on the bed, turned as that needs to fit."""
    down = position.down
    # The same axes as in `printability._footprint`, or the turn would mean something else here.
    helper = np.eye(3)[0] if abs(down[0]) < 0.9 else np.eye(3)[1]
    x = helper - down * (helper @ down)
    x /= np.linalg.norm(x)
    y = np.cross(-down, x)
    angle = np.radians(position.turn + extra_turn)
    axes = np.stack([np.cos(angle) * x + np.sin(angle) * y, -np.sin(angle) * x + np.cos(angle) * y, -down])
    corners = mesh.corners @ axes.T
    corners = corners - corners.reshape(-1, 3).min(axis=0)
    width, depth, height = corners.reshape(-1, 3).max(axis=0)
    return Lying(corners, float(width), float(depth), float(height))


def _outline(lying: Lying, gap: float) -> np.ndarray:
    """The cells that the part takes, with half of `gap` around it. Rows are y."""
    margin = gap / 2
    cells = np.ceil(np.array([lying.depth, lying.width]) / CELL_MM + 2 * margin / CELL_MM).astype(int) + 1
    image = Image.new("1", (int(cells[1]) * _FINE, int(cells[0]) * _FINE))
    draw = ImageDraw.Draw(image)
    flat = (lying.corners[:, :, :2] + margin) / CELL_MM * _FINE
    for triangle in flat:
        draw.polygon([(float(px), float(py)) for px, py in triangle], fill=1, outline=1)
    fine = np.asarray(image, dtype=bool)
    # Widened by half the gap in every direction. One more fine step covers the rounding of the drawing.
    reach = int(np.ceil(margin / CELL_MM * _FINE)) + 1
    steps = np.arange(-reach, reach + 1)
    disc = steps[:, None] ** 2 + steps[None, :] ** 2 <= reach**2
    shape = (fine.shape[0] + 2 * reach, fine.shape[1] + 2 * reach)
    spread = np.fft.irfft2(np.fft.rfft2(fine, shape) * np.fft.rfft2(disc, shape), shape) > 0.5
    fine = spread[reach : reach + fine.shape[0], reach : reach + fine.shape[1]]
    return fine.reshape(int(cells[0]), _FINE, int(cells[1]), _FINE).any(axis=(1, 3))


def _first_free(taken: np.ndarray, outline: np.ndarray) -> tuple[int, int] | None:
    """The free place nearest to the front, and then to the left."""
    rows, columns = taken.shape[0] - outline.shape[0] + 1, taken.shape[1] - outline.shape[1] + 1
    if rows <= 0 or columns <= 0:
        return None
    shape = (taken.shape[0] + outline.shape[0], taken.shape[1] + outline.shape[1])
    touching = np.fft.irfft2(np.fft.rfft2(taken, shape) * np.fft.rfft2(outline[::-1, ::-1], shape), shape)
    start_row, start_column = outline.shape[0] - 1, outline.shape[1] - 1
    overlap = touching[start_row : start_row + rows, start_column : start_column + columns]
    free = np.argwhere(overlap < 0.5)
    return (int(free[0][0]), int(free[0][1])) if len(free) else None


def arrange(
    parts: list[tuple[PrintMesh, Resting]], bed: tuple[float, float], gap: float, max_beds: int
) -> tuple[list[Bed], list[int]]:
    """Place every part on as few beds as this simple method finds: the largest first, each at the first free
    place. Also returns the parts for which `max_beds` weren't enough. Every part must fit the bed."""
    # The gap is only needed between parts, so the grid reaches half a gap over each edge of the bed.
    rows, columns = (int(np.floor((side + gap) / CELL_MM)) for side in (bed[1], bed[0]))
    ways: dict[tuple[int, int], list[tuple[Lying, np.ndarray]]] = {}
    order: list[tuple[float, int, tuple[int, int]]] = []
    for index, (mesh, position) in enumerate(parts):
        key = (id(mesh), id(position))
        if key not in ways:
            turned = [lay(mesh, position, turn) for turn in _TURNS]
            fitting = [w for w in turned if w.width <= bed[0] + 1e-3 and w.depth <= bed[1] + 1e-3]
            ways[key] = [(w, _outline(w, gap)) for w in fitting]
        size = min((float(outline.sum()) for _, outline in ways[key]), default=0.0)
        order.append((-size, index, key))
    beds: list[tuple[Bed, np.ndarray]] = []
    left_out = []
    for _, index, key in sorted(order):
        for number in range(max_beds):
            if number == len(beds):
                beds.append((Bed(), np.zeros((rows, columns), dtype=bool)))
            bed_, taken = beds[number]
            found = []
            for way, (lying, outline) in enumerate(ways[key]):
                # A part as large as the bed takes a cell more than there is, because of rounding.
                cut = outline[:rows, :columns] if not bed_.placed else outline
                if place := _first_free(taken, cut):
                    found.append(((place[0] + cut.shape[0], place[1], way), place, lying, cut))
            if found:
                _, (row, column), lying, cut = min(found, key=lambda f: f[0])
                taken[row : row + cut.shape[0], column : column + cut.shape[1]] |= cut
                x = min(column * CELL_MM, bed[0] - lying.width)
                y = min(row * CELL_MM, bed[1] - lying.depth)
                bed_.placed.append(Placed(index, max(x, 0.0), max(y, 0.0), lying))
                break
        else:
            left_out.append(index)
    used = [b for b, _ in beds if b.placed]
    for b in used:
        _centre(b, bed)
    return used, left_out


def _centre(b: Bed, bed: tuple[float, float]) -> None:
    """Move everything together to the middle, where beds are the most even."""
    right, back = max(p.x + p.lying.width for p in b.placed), max(p.y + p.lying.depth for p in b.placed)
    dx = (bed[0] - right - min(p.x for p in b.placed)) / 2
    dy = (bed[1] - back - min(p.y for p in b.placed)) / 2
    b.placed = [Placed(p.index, p.x + dx, p.y + dy, p.lying) for p in b.placed]


def silhouette(lying: Lying) -> list[tuple[float, float]]:
    """The convex outline from above, to draw it."""
    points = np.unique(np.round(lying.corners[:, :, :2].reshape(-1, 2), 3), axis=0)
    if len(points) < 3:
        return [(float(px), float(py)) for px, py in points]

    def half(ordered: np.ndarray) -> list[np.ndarray]:
        out: list[np.ndarray] = []
        for p in ordered:
            while len(out) > 1:
                (ax, ay), (bx, by) = out[-1] - out[-2], p - out[-2]
                if ax * by - ay * bx > 0:
                    break
                out.pop()
            out.append(p)
        return out[:-1]

    return [(float(px), float(py)) for px, py in half(points) + half(points[::-1])]


# --- 3MF ------------------------------------------------------------------------------------------

_TYPES = (
    '<?xml version="1.0" encoding="UTF-8"?>\n'
    '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
    '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
    '<Default Extension="model" ContentType="application/vnd.ms-package.3dmanufacturing-3dmodel+xml"/>'
    "</Types>"
)
_RELATIONS = (
    '<?xml version="1.0" encoding="UTF-8"?>\n'
    '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
    '<Relationship Target="/3D/3dmodel.model" Id="rel0" '
    'Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"/></Relationships>'
)


def write_3mf(bed: Bed, names: list[str]) -> bytes:
    """One bed as a 3MF file, in mm. Equal parts that lie the same way share one shape."""
    known: dict[int, int] = {}
    objects, items = [], []
    for p in bed.placed:
        key = id(p.lying)
        if key not in known:
            known[key] = len(known) + 1
            corners = np.round(p.lying.corners.reshape(-1, 3), 5)
            points, index = np.unique(corners, axis=0, return_inverse=True)
            triangles = index.reshape(-1, 3)
            a, b, c = triangles.T
            triangles = triangles[(a != b) & (b != c) & (c != a)]
            vertices = "".join(f'<vertex x="{x:.7g}" y="{y:.7g}" z="{z:.7g}"/>' for x, y, z in points)
            faces = "".join(f'<triangle v1="{i}" v2="{j}" v3="{k}"/>' for i, j, k in triangles)
            objects.append(
                f'<object id="{known[key]}" type="model" name={quoteattr(names[p.index])}><mesh>'
                f"<vertices>{vertices}</vertices><triangles>{faces}</triangles></mesh></object>"
            )
        items.append(f'<item objectid="{known[key]}" transform="1 0 0 0 1 0 0 0 1 {p.x:.4f} {p.y:.4f} 0"/>')
    model = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<model unit="millimeter" xml:lang="en-US" '
        'xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02">'
        f"<resources>{''.join(objects)}</resources><build>{''.join(items)}</build></model>"
    )
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, text in (
            ("[Content_Types].xml", _TYPES),
            ("_rels/.rels", _RELATIONS),
            ("3D/3dmodel.model", model),
        ):
            info = zipfile.ZipInfo(name, _TIME)
            info.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(info, text)
    return data.getvalue()
