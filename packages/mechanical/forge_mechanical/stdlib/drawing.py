"""What an SVG drawing shows, as flat areas. For the scripts that make parts from drawings, which run in the
sandbox; see forge_mechanical/imported.py."""

import re
from io import StringIO
from pathlib import Path
from typing import Any
from xml.etree import ElementTree

from build123d import Face, Sketch, Wire, import_svg

_MOST_SHAPES = 1500


def _is_white(shape: Any) -> bool:
    return shape.color is not None and min(tuple(shape.color)[:3]) > 0.95


def _painted(faces: list[Any]) -> Any:
    """The dark areas, as on paper: what comes later covers what came before, and white is no material."""
    area: Any = Sketch()
    for face in faces:
        if not _is_white(face):
            area = area + face
        elif area.faces():
            area = area - face
    return area


def _outlined(wires: list[Any]) -> Any:
    """For drawings with lines only: a closed line is an edge of the part, and one inside it is a hole."""
    area: Any = Sketch()
    for face in sorted((Face(w) for w in wires if w.is_closed), key=lambda f: -f.area):
        inside = area.faces() and any(f.is_inside(face.center()) for f in area.faces())
        area = area - face if inside else area + face
    return area


def _is_zero(value: str) -> bool:
    try:
        return float(value.strip().removesuffix("%")) == 0
    except ValueError:
        return False


def _visible(data: bytes) -> StringIO:
    """The drawing without what nobody can see. The reader of build123d would take that for black."""
    root = ElementTree.fromstring(data)
    for parent in list(root.iter()):
        for child in list(parent):
            look = {k: v.strip() for k, v in child.attrib.items()}
            style = [s.split(":", 1) for s in look.pop("style", "").split(";") if ":" in s]
            look |= {k.strip(): v.replace("!important", "").strip() for k, v in style}
            leaf = not len(child)  # inside a hidden group, something can be visible again
            if (
                look.get("display") == "none"
                or _is_zero(look.get("opacity", "1"))
                or (leaf and look.get("visibility") in ("hidden", "collapse"))
            ):
                parent.remove(child)
            elif (
                look.get("fill", "").replace(" ", "").lower() == "transparent"
                or re.fullmatch(r"#(?:[0-9a-fA-F]{6}00|[0-9a-fA-F]{3}0)", look.get("fill", ""))
                or re.fullmatch(r"(?:rgb|hsl)a\(.*[,/]\s*0*\.?0+%?\s*\)", look.get("fill", ""))
                or _is_zero(look.get("fill-opacity", "1"))
            ):
                child.attrib["fill"] = "none"
                kept = [f"{k}:{v}" for k, v in style if k.strip() not in ("fill", "fill-opacity")]
                child.attrib["style"] = ";".join(kept)
    return StringIO(ElementTree.tostring(root, encoding="unicode"))


def drawn_area(path: str | Path) -> Any:
    shapes = import_svg(_visible(Path(path).read_bytes()))
    if len(shapes) > _MOST_SHAPES:
        raise ValueError(f"the drawing has {len(shapes)} shapes, and {_MOST_SHAPES} is the most")
    faces = [s for s in shapes if isinstance(s, Face)]
    area = _painted(faces) if faces else _outlined([s for s in shapes if isinstance(s, Wire)])
    if not area.faces():
        raise ValueError(
            "there is no filled shape and no closed line in this drawing. Letters must be turned into paths "
            "first, in the drawing program"
        )
    return area
