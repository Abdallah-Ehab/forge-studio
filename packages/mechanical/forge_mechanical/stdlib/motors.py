"""Motor and servo envelopes for fit, clearance and mass. Use the real mass of the chosen motor."""

from build123d import Axis, Part

from forge_mechanical.stdlib._base import Mm, as_part, corners, cyl, generator, positive, slab

# frame: body width, hole spacing, pilot diameter, pilot height, screw, shaft (mm).
# Hole spacing and pilot follow NEMA ICS 16; body width and shaft are the common values.
NEMA = {
    "NEMA14": (35.2, 26.0, 22.0, 2.0, 3.0, 5.0),
    "NEMA17": (42.3, 31.0, 22.0, 2.0, 3.0, 5.0),
    "NEMA23": (56.4, 47.14, 38.1, 1.6, 5.0, 6.35),
}


def nema(frame: str) -> tuple[float, float, float, float, float, float]:
    if frame not in NEMA:
        raise ValueError(f"frame must be one of {', '.join(NEMA)}")
    return NEMA[frame]


@generator("Stepper motor envelope", "motor", simplified="solid body, no wires", material="steel")
def stepper_motor(frame: str = "NEMA17", body_length: Mm = 40, shaft_length: Mm = 24) -> Part:
    """Stepper with its mounting face at z=0, shaft towards +Z and body towards -Z."""
    positive(body_length=body_length, shaft_length=shaft_length)
    width, spacing, pilot, pilot_h, screw, shaft_d = nema(frame)
    body = slab(width, width, body_length, (0, 0, -body_length))
    body += cyl(pilot, pilot_h) + cyl(shaft_d, shaft_length)
    for x, y in corners(spacing):
        body -= cyl(screw, 4.5, x, y, -4.5)
    return as_part(body)


@generator("Hobby servo envelope", "motor", simplified="solid case, plain output shaft", material="nylon")
def hobby_servo(
    length: Mm = 40.7,
    width: Mm = 19.7,
    height: Mm = 36,
    tab_span: Mm = 54,
    tab_thickness: Mm = 2.5,
    tab_z: Mm = 27,
    shaft_offset: Mm = 10,
    shaft_diameter: Mm = 5.8,
    shaft_height: Mm = 5,
    hole_spacing_x: Mm = 49.5,
    hole_spacing_y: Mm = 10,
    hole_diameter: Mm = 4.4,
) -> Part:
    """Servo with its output axis on Z. The case spans z=-height..0 and the shaft points to +Z.

    `tab_z` is the height of the tabs' underside above the case bottom. The case centre lies at
    x = -(length/2 - shaft_offset). Defaults are typical of standard-size servos; measure yours.
    """
    positive(length=length, width=width, height=height, shaft_height=shaft_height)
    cx = -(length / 2 - shaft_offset)
    body = slab(length, width, height, (cx, 0, -height)) + cyl(shaft_diameter, shaft_height)
    body += slab(tab_span, width, tab_thickness, (cx, 0, tab_z - height))
    for sx in (-1, 1):
        for sy in (-1, 1):
            x, y = cx + sx * hole_spacing_x / 2, sy * hole_spacing_y / 2
            body -= cyl(hole_diameter, tab_thickness, x, y, tab_z - height)
    return as_part(body)


@generator(
    "TT gear motor envelope",
    "motor",
    simplified="solid case; the shaft is as thin as between its flat sides, so that a wheel can turn on it",
    material="nylon",
)
def tt_motor(both_shafts: int = 1) -> Part:
    """Yellow 1:48 gear motor of robot car kits, after DAGU's drawing of the DG01D. Its output axis is Z and
    the case is centred on z=0, 18.8 mm thick. It reaches from x=11.2 to x=-53, with a small tab in front, and
    the ends of its shaft to z=18.8 and z=-18.8. The two 3 mm screw holes are at x=-20.6, y=8.75 and y=-8.75.
    With `both_shafts` 0 the end at -Z is cut off."""
    if both_shafts not in (0, 1):
        raise ValueError("both_shafts is 1 or 0")
    front, thick = 11.2, 18.8
    body = slab(64.2, 22.5, thick, (front - 32.1, 0, -thick / 2))
    body += slab(5, 5.2, 2.4, (front + 2.5, 0, -1.2)) - cyl(2.8, 2.4, front + 2.5, 0, -1.2)
    body += slab(22, 12, 22.5, (front - 48.4, 0, -11.25))  # the strap around the motor
    for side in (-1, 1) if both_shafts else (1,):
        body += cyl(5.4, 1.5, z=thick / 2 if side > 0 else -thick / 2 - 1.5)
        body += cyl(3.6, 9.4, z=thick / 2 if side > 0 else -thick / 2 - 9.4)
    for y in (-8.75, 8.75):
        body -= cyl(3, thick, front - 31.8, y, -thick / 2)
    return as_part(body)


@generator("Servo horn", "motor", simplified="plain bore, no spline", material="nylon")
def servo_horn(
    arms: int = 2,
    arm_length: Mm = 16,
    hub_diameter: Mm = 9,
    tip_diameter: Mm = 5,
    thickness: Mm = 2,
    hub_height: Mm = 4,
    bore: Mm = 5.8,
    hole_diameter: Mm = 1.6,
) -> Part:
    """Horn on z=0 with `arms` evenly spaced arms, the first along +X, each with a hole at its tip."""
    positive(arms=arms, arm_length=arm_length, thickness=thickness, hole_diameter=hole_diameter)
    if arms > 8 or not bore < hub_diameter or not hole_diameter < tip_diameter:
        raise ValueError("need arms <= 8, bore < hub_diameter and hole_diameter < tip_diameter")
    body = cyl(hub_diameter, max(hub_height, thickness))
    for i in range(arms):
        arm = slab(arm_length, tip_diameter, thickness, (arm_length / 2, 0, 0))
        arm += cyl(tip_diameter, thickness, arm_length)
        arm -= cyl(hole_diameter, thickness, arm_length)
        body += (Part() + arm).rotate(Axis.Z, 360 * i / arms)
    return as_part(body - cyl(bore, max(hub_height, thickness)))
