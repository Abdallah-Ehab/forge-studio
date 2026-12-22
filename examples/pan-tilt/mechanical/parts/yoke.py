"""Pan yoke. The tilt axis runs along Y at z=axis_height.

The +Y arm holds the tilt servo in a pocket, with its tabs on the outside. The -Y arm holds a bearing.
"""

from build123d import Align, Axis, Box, Cylinder, Location, Part

FLOOR = (Align.CENTER, Align.CENTER, Align.MIN)


def block(x, y, z, cx, cy, cz):
    return Box(x, y, z).moved(Location((cx, cy, cz)))


def build(
    inner_width=80.0,
    depth=44.0,
    base_thickness=6.0,
    arm_thickness=7.0,
    axis_height=52.0,
    top_margin=22.0,
    bearing_diameter=22.1,
    pocket_length=41.3,
    pocket_width=20.3,
    pocket_offset=10.35,
    screw_spacing_z=49.5,
    screw_spacing_x=10.0,
    screw_diameter=4.4,
    centre_hole=8.0,
):
    height = axis_height + top_margin
    arm_y = (inner_width + arm_thickness) / 2
    outer = inner_width + 2 * arm_thickness

    body = Part() + Box(depth, outer, base_thickness, align=FLOOR)
    for side in (-1, 1):
        body += Box(depth, arm_thickness, height, align=FLOOR).moved(Location((0, side * arm_y, 0)))

    def across(diameter, side, x, z):
        hole = Cylinder(diameter / 2, arm_thickness).rotate(Axis.X, 90)
        return hole.moved(Location((x, side * arm_y, z)))

    body -= across(bearing_diameter, -1, 0, axis_height)
    pocket_z = axis_height - pocket_offset
    body -= block(pocket_width, arm_thickness, pocket_length, 0, arm_y, pocket_z)
    for sx in (-1, 1):
        for sz in (-1, 1):
            x, z = sx * screw_spacing_x / 2, pocket_z + sz * screw_spacing_z / 2
            body -= across(screw_diameter, 1, x, z)
    body -= Cylinder(centre_hole / 2, base_thickness, align=FLOOR)
    return body
