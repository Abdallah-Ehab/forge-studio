"""Gears, pulleys, screws, bearings and shafts. Rotation axes are Z and parts stand on z=0."""

from math import acos, cos, floor, pi, radians, sin, sqrt, tan

from build123d import (
    Circle,
    Edge,
    Face,
    Line,
    Location,
    Part,
    Spline,
    ThreePointArc,
    Wire,
    extrude,
    make_hull,
)

from forge_mechanical.stdlib._base import Deg, Mm, as_part, cyl, generator, positive, slab, solid

GT2_PITCH = 2.0
GT2_PLD = 0.254  # pitch line above the pulley's outside diameter
GT2_GROOVE_DEPTH, GT2_GROOVE_R = 0.75, 0.555


def _polar(r: float, a: float) -> tuple[float, float]:
    return r * cos(a), r * sin(a)


def gear_centre_distance(module: float, teeth_a: int, teeth_b: int) -> float:
    """Centre distance (mm) at which two standard spur gears mesh."""
    return module * (teeth_a + teeth_b) / 2


def gear_mesh_angle(teeth: int) -> float:
    """Rotation about Z (degrees) that lets a gear at +X mesh with an unrotated one at the origin.

    Every gear has a tooth centred on its +X axis, so its mate needs a gap facing -X.
    """
    return 180 / teeth if teeth % 2 == 0 else 0.0


@generator("Involute spur gear", "motion", simplified="root fillets and tip relief")
def spur_gear(
    module: Mm = 1,
    teeth: int = 20,
    width: Mm = 8,
    bore: Mm = 5,
    pressure_angle: Deg = 20,
    backlash: Mm = 0.1,
    hub_diameter: Mm = 0,
    hub_height: Mm = 0,
) -> Part:
    """Spur gear with standard proportions (addendum 1 module, dedendum 1.25 modules).

    `backlash` is the gap at the pitch circle between a pair of gears that both use this value. Gears mesh
    when module and pressure angle are equal. Tooth counts that need undercutting are refused.
    """
    positive(module=module, teeth=teeth, width=width)
    alpha = radians(pressure_angle)
    if not radians(14) < alpha < radians(31):
        raise ValueError("pressure_angle must be between 14.5 and 30 degrees")
    minimum = floor(2 / sin(alpha) ** 2)
    if teeth < minimum:
        raise ValueError(
            f"{teeth} teeth would need undercutting, which is not modelled; use at least {minimum}, "
            "or a larger pressure angle"
        )
    r = module * teeth / 2
    ra, rf, rb = r + module, r - 1.25 * module, r * cos(alpha)
    if bore < 0 or bore / 2 > rf - module:
        raise ValueError(f"bore must be at most {2 * (rf - module):g} mm")

    # Half the angular tooth thickness, at the pitch circle and extrapolated to the base circle.
    half_pitch = (pi * module / 2 - backlash / 2) / (2 * r)
    half_base = half_pitch + tan(alpha) - alpha

    def half_angle(radius: float) -> float:
        a = acos(min(1.0, rb / radius))
        return half_base - (tan(a) - a)

    if half_angle(ra) <= 0:
        raise ValueError("teeth come to a point; use more teeth or a smaller pressure angle")

    start = max(rb, rf)
    # Even steps in roll angle put more points near the base circle, where curvature is highest.
    roll0, roll1 = sqrt((start / rb) ** 2 - 1), sqrt((ra / rb) ** 2 - 1)
    radii = [rb * sqrt(1 + (roll0 + (roll1 - roll0) * i / 7) ** 2) for i in range(8)]
    edges: list[Edge] = []
    step = 2 * pi / teeth
    for i in range(teeth):
        c = i * step
        rising = [_polar(rad, c - half_angle(rad)) for rad in radii]
        falling = [_polar(rad, c + half_angle(rad)) for rad in reversed(radii)]
        root = half_angle(start)
        if start > rf:
            edges.append(Line(_polar(rf, c - root), rising[0]))
        edges.append(Spline(*rising))
        edges.append(ThreePointArc(rising[-1], _polar(ra, c), falling[0]))
        edges.append(Spline(*falling))
        if start > rf:
            edges.append(Line(falling[-1], _polar(rf, c + root)))
        gap = c + step / 2
        edges.append(ThreePointArc(_polar(rf, c + root), _polar(rf, gap), _polar(rf, c + step - root)))
    body = Part() + extrude(Face(Wire(edges)), amount=width, dir=(0, 0, 1))
    if hub_height > 0:
        if not bore < hub_diameter <= 2 * rf:
            raise ValueError(f"hub_diameter must be between the bore and {2 * rf:g} mm")
        body += cyl(hub_diameter, hub_height, z=width)
    if bore:
        body -= cyl(bore, width + hub_height)
    return as_part(body)


@generator(
    "GT2 timing pulley", "motion", simplified="round-bottom grooves approximate GT2", material="aluminium"
)
def gt2_pulley(teeth: int = 20, belt_width: Mm = 6, bore: Mm = 5, flange: Mm = 1, hub_height: Mm = 6) -> Part:
    """2 mm pitch pulley: hub at the bottom, then flange, toothed section and flange.

    Pitch diameter is teeth x 2 mm / pi; the outside diameter is 0.508 mm smaller.
    """
    positive(teeth=teeth, belt_width=belt_width, flange=flange)
    if teeth < 12:
        raise ValueError("teeth must be at least 12")
    od = teeth * GT2_PITCH / pi - 2 * GT2_PLD
    if not 0 < bore < od - 2 * GT2_GROOVE_DEPTH - 1:
        raise ValueError(f"bore must be below {od - 2 * GT2_GROOVE_DEPTH - 1:.1f} mm")
    section = Circle(od / 2)
    centre = od / 2 - GT2_GROOVE_DEPTH + GT2_GROOVE_R
    grooves = [
        Circle(GT2_GROOVE_R).moved(Location((*_polar(centre, 2 * pi * i / teeth), 0))) for i in range(teeth)
    ]
    toothed = belt_width + 1  # 0.5 mm side clearance to each flange
    z0 = hub_height + flange
    body = Part() + extrude(section - grooves, amount=toothed).moved(Location((0, 0, z0)))
    body += cyl(od + 4, flange, z=hub_height) + cyl(od + 4, flange, z=z0 + toothed)
    if hub_height > 0:
        body += cyl(od + 4, hub_height)
    return as_part(body - cyl(bore, z0 + toothed + flange))


@generator("GT2 belt loop", "motion", simplified="smooth band, no teeth", material="rubber")
def belt_loop(teeth_a: int = 20, teeth_b: int = 20, centre_distance: Mm = 100, width: Mm = 6) -> Part:
    """Closed belt around a pulley at the origin and one at x=centre_distance.

    The band runs from the pulleys' outside diameter to the belt back (1.38 mm belt, 0.75 mm teeth left out).
    """
    positive(teeth_a=teeth_a, teeth_b=teeth_b, centre_distance=centre_distance, width=width)
    ra, rb = (t * GT2_PITCH / pi / 2 - GT2_PLD for t in (teeth_a, teeth_b))
    if centre_distance <= ra + rb:
        raise ValueError("the pulleys would overlap at this centre_distance")

    def hull(extra: float) -> Part:
        a = Circle(ra + extra).edges()
        b = Circle(rb + extra).moved(Location((centre_distance, 0, 0))).edges()
        return solid(extrude(make_hull([*a, *b]), amount=width, dir=(0, 0, 1)))

    return as_part(hull(1.38 - 0.75) - hull(0))


@generator("T8 lead screw", "motion", simplified="plain cylinder, no thread", material="steel")
def lead_screw(length: Mm = 200, diameter: Mm = 8) -> Part:
    """Lead screw along +Z, drawn at its major diameter, so its mass is slightly overestimated."""
    positive(length=length, diameter=diameter)
    return as_part(cyl(diameter, length))


@generator("Flanged lead screw nut", "motion", simplified="plain bore, no thread", material="brass")
def lead_screw_nut(
    screw_diameter: Mm = 8,
    body_diameter: Mm = 10.2,
    flange_diameter: Mm = 22,
    flange_thickness: Mm = 3.5,
    length: Mm = 15,
    hole_circle: Mm = 16,
    hole_diameter: Mm = 3.5,
) -> Part:
    """Round flanged nut with four mounting holes. Defaults are typical T8 nut sizes; check yours."""
    positive(screw_diameter=screw_diameter, flange_thickness=flange_thickness, hole_diameter=hole_diameter)
    body = cyl(flange_diameter, flange_thickness) + cyl(body_diameter, length)
    body -= cyl(screw_diameter, length)
    for i in range(4):
        x, y = _polar(hole_circle / 2, i * pi / 2)
        body -= cyl(hole_diameter, flange_thickness, x, y)
    return as_part(body)


@generator("Radial ball bearing", "motion", simplified="one solid ring, no balls", material="steel")
def radial_bearing(bore: Mm = 8, outer_diameter: Mm = 22, width: Mm = 7) -> Part:
    """Ball bearing envelope. Defaults are a 608 (8 x 22 x 7 mm). Solid, so mass is overestimated."""
    positive(bore=bore, width=width)
    return as_part(cyl(outer_diameter, width) - cyl(bore, width))


@generator("Linear ball bearing", "motion", simplified="one solid sleeve", material="steel")
def linear_bearing(bore: Mm = 8, outer_diameter: Mm = 15, length: Mm = 24) -> Part:
    """Linear bearing envelope. Defaults are an LM8UU (8 x 15 x 24 mm). Mass is overestimated."""
    positive(bore=bore, length=length)
    return as_part(cyl(outer_diameter, length) - cyl(bore, length))


@generator("Shaft or rod", "motion", material="steel")
def shaft(diameter: Mm = 5, length: Mm = 50, flat_depth: Mm = 0) -> Part:
    """Round shaft along +Z, with an optional D flat on the +X side."""
    positive(diameter=diameter, length=length)
    body = cyl(diameter, length)
    if flat_depth:
        if not 0 < flat_depth < diameter / 2:
            raise ValueError("flat_depth must be below the shaft radius")
        body -= slab(diameter, diameter * 2, length, (diameter - flat_depth, 0, 0))
    return as_part(body)


@generator("Rigid shaft coupler", "motion", simplified="no clamp screws", material="aluminium")
def shaft_coupler(bore_a: Mm = 5, bore_b: Mm = 8, outer_diameter: Mm = 19, length: Mm = 25) -> Part:
    """Coupler along +Z; bore_a enters from the bottom, bore_b from the top."""
    positive(bore_a=bore_a, bore_b=bore_b, length=length)
    if max(bore_a, bore_b) >= outer_diameter - 2:
        raise ValueError("outer_diameter leaves less than 1 mm of wall")
    body = cyl(outer_diameter, length) - cyl(bore_a, length / 2)
    return as_part(body - cyl(bore_b, length / 2, z=length / 2))
