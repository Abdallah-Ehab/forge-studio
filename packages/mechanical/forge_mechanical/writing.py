"""Where letters lie on a face. Their shape stands on z=0, and they reach a little through the face."""

import numpy as np
from build123d import Axis, Vector
from build123d.topology import Shape
from forge_core.errors import ValidationFailed

from forge_mechanical.geometry import placed

BEYOND_MM = 0.2  # letters begin a little in the material, or end a little outside, so that no skin is left
BACK_MM = 0.4  # the least that is left behind engraved letters


def _volume(shape: Shape | None) -> float:
    return float(sum(s.volume for s in shape.solids())) if shape else 0.0


def on_face(shape: Shape, letters: Shape, place: np.ndarray, *, raised: bool) -> np.ndarray:
    """The place of the letters, moved straight out or in until they are on the face again, because the part
    may have another size now. Refuses it if not all of them have material around or below them."""
    box = letters.bounding_box()
    normal = place[:3, 2]
    level = BEYOND_MM if raised else box.max.Z - BEYOND_MM  # of the face, in the letters
    line = shape.intersect(Axis(Vector(*place[:3, 3]), Vector(*normal)))
    pieces = [e for e in line.edges()] if line else []
    tops = [max(float((np.array(tuple(v)) - place[:3, 3]) @ normal) for v in e.vertices()) for e in pieces]
    if not tops:
        raise ValidationFailed("there is no face any more below the letters")
    out = place.copy()
    out[:3, 3] += normal * (min(tops, key=lambda t: abs(t - level)) - level)

    whole = _volume(letters)
    share = level / box.max.Z
    fits = abs(_volume(placed(letters, out) & shape) - whole * share) <= 0.002 * whole
    if not fits:
        raise ValidationFailed(
            f"the text is {box.size.X:.0f} x {box.size.Y:.0f} mm and doesn't fit on the face here. Make it "
            "smaller or shorter, or choose another place"
        )
    if not raised:
        lower = out.copy()
        lower[:3, 3] -= normal * BACK_MM
        if _volume(placed(letters, lower) & shape) < 0.998 * whole:
            raise ValidationFailed(
                f"the letters would go in by {level:g} mm, and the part is hollow or ends right behind that. "
                "Make them less deep, or let them stand out"
            )
    return out
