"""Simple solids, and things that people often print: trays, wheels, knobs, handles, hooks and name plates.
All stand on z=0, the way they are printed best."""

from math import cos, pi, radians, sin, tan
from pathlib import Path

import build123d
from build123d import (
    Axis,
    Box,
    Cone,
    Face,
    Location,
    Part,
    Polyline,
    Sphere,
    Text,
    Wire,
    extrude,
    fillet,
)
from fontTools.ttLib import TTFont

from forge_mechanical.stdlib._base import (
    XY_CENTRE,
    Deg,
    Mm,
    as_part,
    cyl,
    cyl_y,
    generator,
    positive,
    slab,
    solid,
)

# Comes with build123d, so the letters look the same on every computer. Its strokes have one thickness.
_FONT = Path(build123d.__file__).parent / "data/fonts/reliefsinglelineclean/ReliefSingleLineClean-Regular.otf"


def _letters(text: str) -> Text:
    """Flat letters, about 7 mm high."""
    for stroke in (1.2, 0.8):  # tight curves, as in a sharp s, only work with a thin one
        try:
            return Text(text, font_size=10, font_path=str(_FONT), single_line_width=stroke)
        except RuntimeError:
            continue
    raise ValueError(f"the letters of {text!r} can't be drawn")


def _missing(text: str) -> str:
    """The letters that the font doesn't have. Without this check, they come out as empty boxes."""
    known = TTFont(_FONT).getBestCmap() or {}
    return "".join(c for c in dict.fromkeys(text) if ord(c) not in known)


def _rounded(length: float, width: float, height: float, radius: float) -> Part:
    """A slab with round corners, seen from above."""
    body = slab(length, width, height)
    return solid(fillet(body.edges().filter_by(Axis.Z), radius)) if radius else body


def _shaft_hole(bore: float, flat: float, height: float, flat_sides: int = 1) -> Part:
    """A round hole, or a D when `flat` is the size from the flat side to the round one. With two flat sides
    it is the size between them."""
    hole = cyl(bore, height)
    if flat_sides not in (1, 2):
        raise ValueError("a shaft has 1 or 2 flat_sides; give flat=0 for a round one")
    if not flat:
        return hole
    if flat_sides == 2:
        if not 0 < flat < bore:
            raise ValueError(f"flat must be below {bore:g} mm, or 0 for a round shaft")
        return solid(hole & slab(flat, bore, height))
    if not bore / 2 < flat < bore:
        raise ValueError(f"flat must be between {bore / 2:g} and {bore:g} mm, or 0 for a round shaft")
    return solid(hole - slab(bore, bore, height, (flat, 0, 0)))


@generator("Cylinder", "structure")
def cylinder(diameter: Mm = 20, height: Mm = 20) -> Part:
    """Upright cylinder."""
    positive(diameter=diameter, height=height)
    return as_part(cyl(diameter, height))


@generator("Ball", "structure")
def ball(diameter: Mm = 20, flat_diameter: Mm = 0) -> Part:
    """Ball. With a flat_diameter it's cut off below, so that it stands and can be printed."""
    positive(diameter=diameter)
    if not 0 <= flat_diameter < diameter:
        raise ValueError("flat_diameter must be smaller than the diameter")
    r = diameter / 2
    low = (r**2 - (flat_diameter / 2) ** 2) ** 0.5  # the cut, below the centre
    body = solid(Sphere(r).moved(Location((0, 0, low))))
    if flat_diameter:
        body = solid(body - slab(2 * diameter, 2 * diameter, diameter, (0, 0, -diameter)))
    return as_part(body)


@generator("Cone", "structure")
def cone(bottom_diameter: Mm = 30, top_diameter: Mm = 10, height: Mm = 20) -> Part:
    """Upright cone, or a cut one. A top_diameter of 0 gives a point."""
    positive(bottom_diameter=bottom_diameter, height=height)
    if top_diameter < 0 or top_diameter == bottom_diameter:
        raise ValueError("top_diameter must be 0 or more, and differ from the bottom")
    return as_part(solid(Cone(bottom_diameter / 2, top_diameter / 2, height, align=XY_CENTRE)))


@generator("Wedge or ramp", "structure")
def wedge(length: Mm = 40, width: Mm = 20, height: Mm = 15) -> Part:
    """Ramp that rises along +X, from nothing to its full height."""
    positive(length=length, width=width, height=height)
    side = Polyline((-length / 2, 0, 0), (length / 2, 0, 0), (length / 2, 0, height), close=True)
    return as_part(extrude(Face(Wire(side.edges())), amount=width / 2, dir=(0, 1, 0), both=True))


@generator("Box with round edges", "structure")
def rounded_box(length: Mm = 40, width: Mm = 30, height: Mm = 20, radius: Mm = 3) -> Part:
    """Box that is pleasant to hold. Its bottom edges stay sharp, so that it prints without support."""
    positive(length=length, width=width, height=height, radius=radius)
    if radius >= min(length, width) / 2 or radius >= height:
        raise ValueError("radius must be below half the smaller side, and below the height")
    body = slab(length, width, height)
    sharp = body.faces().sort_by(Axis.Z)[0].edges()
    return as_part(fillet([e for e in body.edges() if e not in sharp], radius))


@generator("Tray or open box", "everyday")
def tray(
    length: Mm = 100,
    width: Mm = 70,
    height: Mm = 25,
    wall: Mm = 2,
    floor: Mm = 2,
    columns: int = 1,
    rows: int = 1,
    corner_radius: Mm = 4,
) -> Part:
    """Open box for screws, pens or parts. More columns and rows divide it into equal spaces."""
    positive(length=length, width=width, height=height, wall=wall, floor=floor)
    if not (1 <= columns <= 12 and 1 <= rows <= 12):
        raise ValueError("columns and rows go from 1 to 12")
    if not 0 <= corner_radius < min(length, width) / 2 or floor >= height:
        raise ValueError("corner_radius must be below half the smaller side, and the floor below the height")
    space_x, space_y = (length - wall * (columns + 1)) / columns, (width - wall * (rows + 1)) / rows
    if min(space_x, space_y) < 3:
        raise ValueError("the spaces would be narrower than 3 mm")
    body = _rounded(length, width, height, corner_radius)
    inner = _rounded(
        length - 2 * wall, width - 2 * wall, height, max(0.0, corner_radius - wall)
    ).moved(Location((0, 0, floor)))  # fmt: skip
    body = solid(body - inner)
    for n in range(1, columns):
        x = -length / 2 + n * (space_x + wall) + wall / 2
        body += slab(wall, width - wall, height, (x, 0, 0))
    for n in range(1, rows):
        y = -width / 2 + n * (space_y + wall) + wall / 2
        body += slab(length - wall, wall, height, (0, y, 0))
    return as_part(body)


@generator("Wheel", "everyday")
def wheel(
    diameter: Mm = 65,
    width: Mm = 12,
    shaft_diameter: Mm = 3.2,
    flat: Mm = 2.7,
    spokes: int = 5,
    tyre_groove: Mm = 1.5,
    flat_sides: int = 1,
) -> Part:
    """Wheel to push onto a motor shaft. `flat` is the size of a D-shaped shaft from its flat side to the
    round one, 0 for a round shaft. For the yellow TT motor, whose shaft has two flat sides, set flat_sides 2,
    shaft_diameter 5.6 and flat 3.8, the size between them. Make the hole about 0.2 mm larger than the shaft
    for a tight printed fit. A rubber band or an O-ring in the tyre_groove gives it grip."""
    positive(diameter=diameter, width=width, shaft_diameter=shaft_diameter)
    rim, hub = max(4.0, diameter * 0.08) + tyre_groove, shaft_diameter + 8
    inside = diameter - 2 * rim
    if tyre_groove < 0 or (spokes and not 3 <= spokes <= 12):
        raise ValueError("a wheel has 3 to 12 spokes, or 0 for a full disc, and no negative groove")
    if inside <= hub + 4:
        raise ValueError("the wheel is too small for this shaft")
    body = cyl(diameter, width)
    if tyre_groove:
        band = solid(cyl(diameter + 1, width * 0.6) - cyl(diameter - 2 * tyre_groove, width * 0.6))
        body = solid(body - band.moved(Location((0, 0, width * 0.2))))
    if spokes:
        body = solid(body - (cyl(inside, width) - cyl(hub, width)))
        reach = (inside + rim) / 2
        thick = max(3.0, diameter * 0.07)
        for n in range(spokes):
            spoke = solid(Box(reach, thick, width * 0.6, align=XY_CENTRE).moved(Location((reach / 2, 0, 0))))
            body += spoke.rotate(Axis.Z, 360 / spokes * n)
    return as_part(solid(body) - _shaft_hole(shaft_diameter, flat, width, flat_sides))


@generator("Knob", "everyday")
def knob(
    diameter: Mm = 24,
    height: Mm = 15,
    shaft_diameter: Mm = 6.2,
    flat: Mm = 4.7,
    shaft_depth: Mm = 10,
    ridges: int = 16,
) -> Part:
    """Knob for a potentiometer or a rotary encoder, with a pointer line on top. It stands on its open side.
    `flat` is the size of a D-shaped shaft from its flat side to the round one, 0 for a round shaft."""
    positive(diameter=diameter, height=height, shaft_diameter=shaft_diameter, shaft_depth=shaft_depth)
    if shaft_diameter + 4 > diameter * 0.9 or shaft_depth > height - 1.5:
        raise ValueError("the shaft hole must leave 2 mm around it and 1.5 mm above it")
    if ridges and not 6 <= ridges <= 60:
        raise ValueError("a knob has 6 to 60 ridges, or 0")
    body = cyl(diameter, height)
    if ridges:
        size = min(pi * diameter / ridges * 0.55, diameter * 0.1)
        for n in range(ridges):
            a = 2 * pi * (n + 0.5) / ridges
            body -= cyl(size, height, diameter / 2 * cos(a), diameter / 2 * sin(a))
    body = solid(body) - slab(diameter * 0.35, 1.2, 1, (diameter * 0.25, 0, height - 0.6))
    return as_part(body - _shaft_hole(shaft_diameter, flat, shaft_depth))


@generator("Handle", "everyday")
def handle(
    length: Mm = 100, height: Mm = 35, thickness: Mm = 10, width: Mm = 12, hole_diameter: Mm = 4.4
) -> Part:
    """Handle for a drawer or a box, with a screw hole in the middle of each foot. The fingers go below."""
    positive(length=length, height=height, thickness=thickness, width=width, hole_diameter=hole_diameter)
    foot = 2 * thickness
    if length <= 2 * foot + 15 or height <= thickness + 10:
        raise ValueError("there must be room for a finger: a larger length or height, or less thickness")
    if hole_diameter > min(width, foot) - 3:
        raise ValueError("the screw holes must leave 1.5 mm around them")
    body = slab(length, width, height)
    body = solid(fillet(body.edges().filter_by(Axis.Y).group_by(Axis.Z)[-1], thickness))
    gap = slab(length - 2 * foot, 2 * width, height - thickness)
    gap = solid(fillet(gap.edges().filter_by(Axis.Y).group_by(Axis.Z)[-1], thickness / 2))
    body = solid(body - gap)
    for x in (-(length - foot) / 2, (length - foot) / 2):
        body -= cyl(hole_diameter, height, x)
    return as_part(body)


@generator("Wall hook", "everyday")
def hook(width: Mm = 20, height: Mm = 60, reach: Mm = 30, thickness: Mm = 6, hole_diameter: Mm = 4.4) -> Part:
    """Hook with two screw holes. It lies on its side, so that the layers don't split under a load."""
    positive(width=width, height=height, reach=reach, thickness=thickness, hole_diameter=hole_diameter)
    if reach <= 2 * thickness + 5 or height < 2 * thickness + 4 * hole_diameter + 10:
        raise ValueError("the hook needs more reach or height for this thickness")
    if hole_diameter > width - 4:
        raise ValueError("the screw holes must leave 2 mm at each side")
    tip = thickness + max(10.0, height * 0.25)
    outline = Polyline(
        (0, 0), (reach, 0), (reach, tip), (reach - thickness, tip), (reach - thickness, thickness),
        (thickness, thickness), (thickness, height), (0, height), close=True,
    )  # fmt: skip
    body = solid(extrude(Face(Wire(outline.edges())), amount=width, dir=(0, 0, 1)))
    inner = [
        e for e in body.edges().filter_by(Axis.Z)
        if abs(e.center().Y - thickness) < 1e-6 and thickness - 1e-6 < e.center().X < reach - 1e-6
    ]  # fmt: skip
    body = solid(fillet(inner, min(thickness, (reach - 2 * thickness) / 2.5)))
    rod = cyl_y(hole_diameter, 3 * thickness).rotate(Axis.Z, -90)  # along +X
    for y in (height - 1.5 * hole_diameter, height - 1.5 * hole_diameter - max(12.0, height * 0.25)):
        body = solid(body - rod.moved(Location((-thickness, y, width / 2))))
    return as_part(body)


def _checked(text: str) -> str:
    if not text.strip() or len(text) > 60:
        raise ValueError("write 1 to 60 letters")
    if missing := _missing(text):
        raise ValueError(f"there are no letters for {missing}, only Latin ones, digits and common signs")
    return text.strip()


@generator("Letters", "everyday")
def letters(text: str = "Forge", size: Mm = 8, height: Mm = 2) -> Part:
    """Separate letters, without a plate, to join to another part or to cut out of it. The size is that of a
    capital H. cad_write_on_part puts them on a face. Latin letters, digits and common signs only."""
    positive(height=height)
    if not 2 <= size <= 200:
        raise ValueError("the size goes from 2 to 200 mm")
    flat = _letters(_checked(text))
    flat = flat.scale(size / _letters("H").bounding_box().size.Y)
    middle = flat.bounding_box().center()
    return solid(extrude(flat.moved(Location((-middle.X, -middle.Y, 0))), amount=height))


@generator("Name plate", "everyday")
def name_plate(
    text: str = "Forge",
    length: Mm = 80,
    width: Mm = 25,
    thickness: Mm = 3,
    letter_height: Mm = 1,
    hole_diameter: Mm = 0,
) -> Part:
    """Plate with raised letters that fill it as well as they can. A hole_diameter above 0 adds a hole at the
    left for a key ring or a screw. Latin letters, digits and common signs only."""
    positive(length=length, width=width, thickness=thickness, letter_height=letter_height)
    text = _checked(text)
    edge = min(3.0, width * 0.12)
    room = hole_diameter + 2 * edge if hole_diameter else 0
    space_x, space_y = length - 2 * edge - room, width - 2 * edge
    if min(space_x, space_y) < 4 or hole_diameter > width - 2 * edge:
        raise ValueError("there is no room for letters")
    flat = _letters(text)
    box = flat.bounding_box()
    factor = min(space_x / box.size.X, space_y / box.size.Y)
    placed = flat.scale(factor)  # before moving, because it scales around the place of the text
    middle = placed.bounding_box().center()
    placed = placed.moved(Location((-middle.X, -middle.Y, 0)))
    raised = extrude(placed, amount=letter_height + 0.2)
    body = _rounded(length, width, thickness, edge)
    body = solid(body + raised.moved(Location((room / 2, 0, thickness - 0.2))))
    if hole_diameter:
        body = solid(body - cyl(hole_diameter, thickness, -length / 2 + edge + hole_diameter / 2))
    return as_part(body)


@generator("Gear rack", "motion", simplified="root fillets and tip relief")
def gear_rack(
    module: Mm = 1,
    teeth: int = 20,
    width: Mm = 8,
    back: Mm = 5,
    pressure_angle: Deg = 20,
    backlash: Mm = 0.1,
) -> Part:
    """Straight gear along X, with its teeth towards +Y. A spur gear with the same module, standing beside it,
    pushes it by module x teeth x pi for each turn. The pitch line is at y=0: put the gear's axis at
    y = module x teeth of the gear / 2. At x=0 is a gap
    for a tooth that points to -Y if `teeth` is even. If it's odd, a tooth is there."""
    positive(module=module, width=width, back=back)
    alpha = radians(pressure_angle)
    if not radians(14) < alpha < radians(31):
        raise ValueError("pressure_angle must be between 14.5 and 30 degrees")
    if not 2 <= teeth <= 300:
        raise ValueError("a rack has 2 to 300 teeth")
    if not 0 <= backlash <= module / 2:
        raise ValueError(f"backlash goes from 0 to {module / 2:g} mm, half the module")
    pitch, top, root = pi * module, module, -1.25 * module
    half = pitch / 4 - backlash / 4  # of a tooth, at the pitch line; the gear leaves the rest
    left = -pitch * teeth / 2
    points = [(left, root)]
    for n in range(teeth):
        c = left + (n + 0.5) * pitch
        low, high = half - root * tan(alpha), half - top * tan(alpha)
        points += [(c - low, root), (c - high, top), (c + high, top), (c + low, root)]
    points += [(-left, root), (-left, root - back), (left, root - back)]
    face = Face(Wire(Polyline(*points, close=True).edges()))
    return as_part(extrude(face, amount=width, dir=(0, 0, 1)))
