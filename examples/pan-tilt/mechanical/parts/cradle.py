"""Camera cradle. The tilt axis is Y through the origin; the camera stands on the floor above it."""

from build123d import Axis, Box, Cylinder, Location, Part


def build(width=71.0, depth=50.0, wall=5.0, wall_height=24.0, floor=5.0, floor_top=8.0, shaft_bore=8.0):
    body = Part() + Box(depth, width, floor).moved(Location((0, 0, floor_top - floor / 2)))
    side_y = (width - wall) / 2
    for side in (-1, 1):
        body += Box(depth, wall, wall_height).moved(Location((0, side * side_y, 0)))
    # The idler shaft is pressed into the -Y wall only.
    body -= Cylinder(shaft_bore / 2, wall).rotate(Axis.X, 90).moved(Location((0, -side_y, 0)))
    # Room for the servo's shaft end and horn screw in the +Y wall.
    body -= Cylinder(3.5, wall).rotate(Axis.X, 90).moved(Location((0, side_y, 0)))
    return body
