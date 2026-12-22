"""Metric fasteners, M3 to M5. Threads are not modelled."""

from math import cos, pi

from build123d import Location, Part, RegularPolygon, extrude

from forge_mechanical.stdlib._base import Mm, as_part, cyl, generator, positive, solid

# Nominal (maximum) dimensions in mm.
_CAP_SCREW = {"M3": (3, 5.5, 3, 2.5), "M4": (4, 7, 4, 3), "M5": (5, 8.5, 5, 4)}  # ISO 4762: d, dk, k, s
_NUT = {"M3": (3, 5.5, 2.4), "M4": (4, 7, 3.2), "M5": (5, 8, 4.7)}  # ISO 4032: d, s, m
_WASHER = {"M3": (3.2, 7, 0.5), "M4": (4.3, 9, 0.8), "M5": (5.3, 10, 1)}  # ISO 7089: d1, d2, h
CLEARANCE = {"M3": 3.4, "M4": 4.5, "M5": 5.5}  # ISO 273, medium


def _size[T](table: dict[str, T], size: str) -> T:
    if size not in table:
        raise ValueError(f"size must be one of {', '.join(table)}")
    return table[size]


def hexagon(across_flats: float, height: float) -> Part:
    return solid(extrude(RegularPolygon(across_flats / 2 / cos(pi / 6), 6), amount=height))


@generator("Socket head cap screw", "fastener", simplified="plain shank, no thread", material="steel")
def cap_screw(size: str = "M3", length: Mm = 10) -> Part:
    """ISO 4762 cap screw. The head's underside is at z=0, the shank points to -Z."""
    positive(length=length)
    d, dk, k, s = _size(_CAP_SCREW, size)
    head = cyl(dk, k) - hexagon(s, k / 2).moved(Location((0, 0, k / 2)))
    return as_part(head + cyl(d, length, z=-length))


@generator("Hex nut", "fastener", simplified="plain bore, no thread", material="steel")
def hex_nut(size: str = "M3") -> Part:
    """ISO 4032 nut standing on z=0."""
    d, s, m = _size(_NUT, size)
    return as_part(hexagon(s, m) - cyl(d, m))


@generator("Plain washer", "fastener", material="steel")
def washer(size: str = "M3") -> Part:
    """ISO 7089 washer standing on z=0."""
    d1, d2, h = _size(_WASHER, size)
    return as_part(cyl(d2, h) - cyl(d1, h))
