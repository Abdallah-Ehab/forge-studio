"""What Forge does with every part, all at once. A damaged shape can make OpenCascade calculate forever, so
this runs in the sandbox on shapes from files that somebody else made."""

from build123d.topology import Shape

from forge_mechanical.geometry import bounding_box, density_of, mass_properties, tessellate
from forge_mechanical.report import geometry_report


def try_out(shape: Shape) -> None:
    bounding_box(shape)
    mass_properties(shape, density_of("pla"))
    tessellate(shape)
    geometry_report(shape)
