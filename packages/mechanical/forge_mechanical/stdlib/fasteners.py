"""Metric fasteners, M2 to M8, inserts and rivets. Threads are not modelled."""

from math import cos, pi

from build123d import Location, Part, RegularPolygon, extrude

from forge_mechanical.stdlib._base import Mm, as_part, cyl, generator, positive, solid

# Nominal (maximum) dimensions in mm, as published in suppliers' tables of these standards.
CAP_SCREW = {
    "M2": (2, 3.8, 2, 1.5), "M2.5": (2.5, 4.5, 2.5, 2), "M3": (3, 5.5, 3, 2.5), "M4": (4, 7, 4, 3),
    "M5": (5, 8.5, 5, 4), "M6": (6, 10, 6, 5), "M8": (8, 13, 8, 6),
}  # ISO 4762: d, dk, k, s  # fmt: skip
NUT = {
    "M2": (2, 4, 1.6), "M2.5": (2.5, 5, 2), "M3": (3, 5.5, 2.4), "M4": (4, 7, 3.2), "M5": (5, 8, 4.7),
    "M6": (6, 10, 5.2), "M8": (8, 13, 6.8),
}  # ISO 4032: d, s, m  # fmt: skip
WASHER = {
    "M2": (2.2, 5, 0.3), "M2.5": (2.7, 6, 0.5), "M3": (3.2, 7, 0.5), "M4": (4.3, 9, 0.8), "M5": (5.3, 10, 1),
    "M6": (6.4, 12, 1.6), "M8": (8.4, 16, 1.6),
}  # ISO 7089: d1, d2, h  # fmt: skip
CLEARANCE = {
    "M2": 2.4, "M2.5": 2.9, "M3": 3.4, "M4": 4.5, "M5": 5.5, "M6": 6.6, "M8": 9.0,
}  # ISO 273, medium  # fmt: skip


def _size[T](table: dict[str, T], size: str) -> T:
    if size not in table:
        raise ValueError(f"size must be one of {', '.join(table)}")
    return table[size]


def hexagon(across_flats: float, height: float) -> Part:
    return solid(extrude(RegularPolygon(across_flats / 2 / cos(pi / 6), 6), amount=height))


@generator("Socket head cap screw", "fastener", simplified="plain shank, no thread", material="steel")
def cap_screw(size: str = "M3", length: Mm = 10, core_diameter: Mm = 0, core_length: Mm = 0) -> Part:
    """ISO 4762 cap screw. The head's underside is at z=0, the shank points to -Z. In plastic, the last
    core_length has cut its thread and is drawn with core_diameter."""
    positive(length=length)
    d, dk, k, s = _size(CAP_SCREW, size)
    head = cyl(dk, k) - hexagon(s, k / 2).moved(Location((0, 0, k / 2)))
    if not (0 <= core_length <= length and 0 <= core_diameter <= d):
        raise ValueError("the core can't be larger than the screw")
    if not (core_length and core_diameter):
        return as_part(head + cyl(d, length, z=-length))
    shank = cyl(core_diameter, length, z=-length)
    if core_length < length:
        shank += cyl(d, length - core_length, z=core_length - length)
    return as_part(head + shank)


@generator("Straight pin", "fastener", material="steel")
def straight_pin(diameter: Mm = 4, length: Mm = 20) -> Part:
    """Plain pin around the origin, along Z. It lines up two parts that are glued."""
    positive(diameter=diameter, length=length)
    return as_part(cyl(diameter, length, z=-length / 2))


@generator("Hex nut", "fastener", simplified="plain bore, no thread", material="steel")
def hex_nut(size: str = "M3") -> Part:
    """ISO 4032 nut standing on z=0."""
    d, s, m = _size(NUT, size)
    return as_part(hexagon(s, m) - cyl(d, m))


@generator("Plain washer", "fastener", material="steel")
def washer(size: str = "M3") -> Part:
    """ISO 7089 washer standing on z=0."""
    d1, d2, h = _size(WASHER, size)
    return as_part(cyl(d2, h) - cyl(d1, h))


@generator("Heat-set insert", "fastener", simplified="plain outside and bore, no thread", material="brass")
def heat_set_insert(thread_diameter: Mm = 3, outer_diameter: Mm = 4, length: Mm = 5.7) -> Part:
    """Brass insert standing on z=0. Makers differ: take the dimensions from the package."""
    positive(thread_diameter=thread_diameter, length=length)
    if outer_diameter <= thread_diameter:
        raise ValueError("outer_diameter must be larger than thread_diameter")
    return as_part(cyl(outer_diameter, length) - cyl(thread_diameter, length))


@generator("Blind rivet", "fastener", simplified="as set, with a plain body", material="aluminium")
def blind_rivet(diameter: Mm = 3.2, head_diameter: Mm = 6.5, grip: Mm = 4) -> Part:
    """Set rivet. The head's underside is at z=0; it holds grip mm along -Z, with the formed end below."""
    positive(diameter=diameter, grip=grip)
    if head_diameter <= diameter:
        raise ValueError("head_diameter must be larger than diameter")
    body = cyl(head_diameter, 0.3 * diameter) + cyl(diameter, grip + 0.1, z=-grip - 0.1)
    return as_part(body + cyl(1.4 * diameter, diameter, z=-grip - diameter))
