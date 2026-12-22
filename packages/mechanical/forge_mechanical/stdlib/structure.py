"""Plates, brackets, mounts and extrusions."""

from build123d import Axis, Location, Part, Rectangle, Rot, extrude, fillet

from forge_mechanical.stdlib._base import Mm, as_part, corners, cyl, cyl_y, generator, positive, slab
from forge_mechanical.stdlib.fasteners import CLEARANCE
from forge_mechanical.stdlib.motors import nema


@generator("Solid box", "structure")
def box(length: Mm = 20, width: Mm = 20, height: Mm = 20) -> Part:
    """Box centred in x and y, standing on z=0. Useful as a payload stand-in."""
    positive(length=length, width=width, height=height)
    return as_part(slab(length, width, height))


@generator("Round tube or spacer", "structure")
def tube(outer_diameter: Mm = 10, inner_diameter: Mm = 5, length: Mm = 10) -> Part:
    """Tube along +Z. An inner_diameter of 0 gives a solid disc."""
    positive(outer_diameter=outer_diameter, length=length)
    if not 0 <= inner_diameter < outer_diameter:
        raise ValueError("inner_diameter must be smaller than outer_diameter")
    body = cyl(outer_diameter, length)
    return as_part(body - cyl(inner_diameter, length) if inner_diameter else body)


@generator("Flat plate", "structure")
def plate(
    length: Mm = 80,
    width: Mm = 60,
    thickness: Mm = 5,
    corner_radius: Mm = 0,
    hole_spacing_x: Mm = 0,
    hole_spacing_y: Mm = 0,
    hole_diameter: Mm = 3.4,
    centre_hole: Mm = 0,
) -> Part:
    """Plate centred on the origin, standing on z=0, with an optional centre hole and four corner holes."""
    positive(length=length, width=width, thickness=thickness)
    body = slab(length, width, thickness)
    if corner_radius:
        if corner_radius >= min(length, width) / 2:
            raise ValueError("corner_radius must be below half the smaller side")
        body = Part() + fillet(body.edges().filter_by(Axis.Z), corner_radius)
    if hole_spacing_x and hole_spacing_y:
        for sx, sy in corners(1):
            body -= cyl(hole_diameter, thickness, 2 * sx * hole_spacing_x / 2, 2 * sy * hole_spacing_y / 2)
    if centre_hole:
        body -= cyl(centre_hole, thickness)
    return as_part(body)


@generator("L bracket", "structure")
def l_bracket(
    width: Mm = 40,
    base_depth: Mm = 30,
    height: Mm = 30,
    thickness: Mm = 4,
    hole_diameter: Mm = 3.4,
) -> Part:
    """Base on z=0 reaching to +Y, wall at y=0..thickness. Two holes in each leg."""
    positive(width=width, thickness=thickness, hole_diameter=hole_diameter)
    if min(base_depth, height) <= thickness + hole_diameter:
        raise ValueError("base_depth and height must leave room for the holes")
    body = slab(width, base_depth, thickness, (0, base_depth / 2, 0))
    body += slab(width, thickness, height, (0, thickness / 2, 0))
    for x in (-width / 4, width / 4):
        body -= cyl(hole_diameter, thickness, x, (thickness + base_depth) / 2)
        body -= cyl_y(hole_diameter, thickness, x, 0, (thickness + height) / 2)
    return as_part(body)


@generator("U bracket (yoke)", "structure")
def u_bracket(
    inner_width: Mm = 60,
    depth: Mm = 40,
    height: Mm = 60,
    thickness: Mm = 5,
    axis_height: Mm = 45,
    axis_hole: Mm = 8.2,
    base_hole: Mm = 5.2,
) -> Part:
    """Yoke for a tilt axis along Y. Base on z=0; arms at y=+-inner_width/2, with aligned axis holes."""
    positive(inner_width=inner_width, depth=depth, thickness=thickness, axis_hole=axis_hole)
    if not thickness + axis_hole / 2 < axis_height < height - axis_hole / 2:
        raise ValueError("axis_height must keep the axis hole inside the arms")
    if axis_hole >= depth:
        raise ValueError("axis_hole must be smaller than depth")
    outer = inner_width + 2 * thickness
    body = slab(depth, outer, thickness)
    for side in (-1, 1):
        body += slab(depth, thickness, height, (0, side * (inner_width + thickness) / 2, 0))
    body -= cyl_y(axis_hole, outer, 0, -outer / 2, axis_height)
    if base_hole:
        body -= cyl(base_hole, thickness)
    return as_part(body)


def _mount_cut(frame: str, thickness: float) -> Part:
    _, spacing, pilot, _, screw, _ = nema(frame)
    cut = cyl(pilot + 0.5, thickness)
    for x, y in corners(spacing):
        cut += cyl(CLEARANCE[f"M{screw:g}"], thickness, x, y)
    return cut


@generator("NEMA motor mount plate", "structure")
def motor_mount_plate(frame: str = "NEMA17", width: Mm = 50, height: Mm = 50, thickness: Mm = 5) -> Part:
    """Flat plate on z=0 with the frame's hole pattern and pilot hole centred on the origin."""
    positive(thickness=thickness)
    if min(width, height) < nema(frame)[1] + 8:
        raise ValueError(f"the plate is too small for the {frame} hole pattern")
    return as_part(slab(width, height, thickness) - _mount_cut(frame, thickness))


@generator("NEMA motor mount bracket", "structure")
def motor_mount_bracket(
    frame: str = "NEMA17", width: Mm = 50, base_depth: Mm = 50, thickness: Mm = 5, axis_height: Mm = 30
) -> Part:
    """L bracket. Base on z=0 reaching to +Y; the motor axis is along Y at z=axis_height."""
    positive(thickness=thickness, base_depth=base_depth)
    body_width, spacing, *_ = nema(frame)
    if width < spacing + 8:
        raise ValueError(f"width is too small for the {frame} hole pattern")
    if axis_height < thickness + body_width / 2:
        raise ValueError(f"axis_height must be at least {thickness + body_width / 2:g} mm to clear the base")
    height = axis_height + width / 2
    body = slab(width, base_depth, thickness, (0, base_depth / 2, 0))
    body += slab(width, thickness, height, (0, thickness / 2, 0))
    cut = _mount_cut(frame, thickness).moved(Location((0, 0, axis_height)) * Rot(-90, 0, 0))
    body -= cut
    for x in (-width / 2 + 7, width / 2 - 7):
        body -= cyl(CLEARANCE["M4"], thickness, x, base_depth - 7)
    return as_part(body)


@generator("Bearing block", "structure")
def bearing_block(
    bearing_diameter: Mm = 22,
    bearing_width: Mm = 7,
    width: Mm = 34,
    height: Mm = 34,
    back_wall: Mm = 3,
    shaft_clearance: Mm = 12,
    fit_clearance: Mm = 0.1,
) -> Part:
    """Housing standing on z=0, centred in x and y. The bearing seat opens upwards; defaults fit a 608."""
    positive(bearing_diameter=bearing_diameter, bearing_width=bearing_width, back_wall=back_wall)
    seat = bearing_diameter + fit_clearance
    if min(width, height) < seat + 4 or shaft_clearance >= bearing_diameter:
        raise ValueError("the block needs at least 2 mm of wall and shaft_clearance below bearing_diameter")
    body = slab(width, height, back_wall + bearing_width)
    body -= cyl(seat, bearing_width, z=back_wall) + cyl(shaft_clearance, back_wall)
    return as_part(body)


@generator("Aluminium extrusion", "structure", simplified="simplified slot shape", material="aluminium")
def extrusion(profile: str = "2020", length: Mm = 200) -> Part:
    """2020 or 2040 T-slot profile along +Z with 6 mm slots. Slot details vary between makers."""
    positive(length=length)
    if profile not in ("2020", "2040"):
        raise ValueError("profile must be 2020 or 2040")
    cells = [-10.0, 10.0] if profile == "2040" else [0.0]
    section = Rectangle(20, 20 * len(cells))
    # A slot at the -Y face: 6 mm opening through a 1.8 mm lip, then an 11 mm wide pocket.
    slot = Rectangle(6, 6).moved(Location((0, -7))) + Rectangle(11, 2.5).moved(Location((0, -6.95)))
    for cy in cells:
        for angle in (0, 90, 180, 270):
            inner_face = len(cells) == 2 and ((cy < 0 and angle == 180) or (cy > 0 and angle == 0))
            if not inner_face:
                section -= Location((0, cy)) * (Rot(0, 0, angle) * slot)
    body = Part() + extrude(section, amount=length)
    for cy in cells:
        body -= cyl(4.2, length, 0, cy)
    return as_part(body)
