"""Rounding and bevelling the edges of a finished shape. All numbers are in mm."""

from collections.abc import Sequence
from math import radians

import numpy as np
from build123d import Compound, GeomType, Part, chamfer, fillet
from build123d.topology import Edge, Shape
from forge_core.errors import ValidationFailed
from forge_core.schemas import EdgeWork, WhichEdges

_FLAT = 1e-4
_SHARP = radians(8)  # less of a bend is a smooth surface, such as where a rounding begins
MOST = 400


def _is_sharp(shape: Shape, edge: Edge) -> bool:
    faces = [f for f in shape.faces() if any(e.is_same(edge) for e in f.edges())]
    if len(faces) != 2:
        return False  # the seam of a cylinder has one
    middle = edge.position_at(0.5)
    a, b = (np.array(tuple(f.normal_at(middle))) for f in faces)
    return float(np.arccos(np.clip(a @ b, -1, 1))) > _SHARP


def _chosen(shape: Shape, which: WhichEdges) -> list[Edge]:
    box = shape.bounding_box()
    out = []
    for edge in shape.edges():
        ends = edge.bounding_box()
        low, high = ends.min.Z, ends.max.Z
        flat = high - low < _FLAT
        upright = edge.geom_type == GeomType.LINE and abs(edge.tangent_at(0).Z) > 1 - 1e-6
        fits = {
            "all": True,
            "top": flat and box.max.Z - high < _FLAT,
            "bottom": flat and low - box.min.Z < _FLAT,
            "upright": upright,
        }[which]
        if fits:
            out.append(edge)
    if len(out) > MOST:
        raise ValidationFailed(f"it has {len(out)} such edges, and {MOST} is the most. Choose fewer")
    return [e for e in out if _is_sharp(shape, e)]


_WORDS = {
    "all": "edges",
    "top": "edges at its top",
    "bottom": "edges at its bottom",
    "upright": "upright edges",
}


def _worked(shape: Shape, edges: list[Edge], work: EdgeWork, size: float) -> Shape | None:
    try:
        out = fillet(edges, size) if work.kind == "round" else chamfer(edges, size)
    except Exception:  # OpenCascade raises many types when there is no room
        return None
    solids = out.solids()
    if not solids or not out.is_valid or len(solids) != len(shape.solids()):
        return None
    return solids[0] if len(solids) == 1 else Part() + Compound(children=list(solids))


def work_edges(shape: Shape, works: Sequence[EdgeWork]) -> Shape:
    for work in works:
        size = work.size.m_as("mm")
        edges = _chosen(shape, work.which)
        if not edges:
            raise ValidationFailed(f"there are no sharp {_WORDS[work.which]} left")
        done = _worked(shape, edges, work, size)
        if done is None:
            smaller = (float(f"{size * f:.2g}") for f in (0.8, 0.6, 0.4, 0.2, 0.1))
            fits = next((s for s in smaller if _worked(shape, edges, work, s)), None)
            hint = f"; {fits:g} mm works" if fits else ""
            raise ValidationFailed(f"there is no room for {size:g} mm at its {_WORDS[work.which]}{hint}")
        shape = done
    return shape
