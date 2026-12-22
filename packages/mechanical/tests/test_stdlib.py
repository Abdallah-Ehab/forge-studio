from math import pi

import pytest
from build123d import Axis, Location
from forge_mechanical.stdlib import (
    GENERATORS,
    belt_loop,
    cap_screw,
    extrusion,
    gear_centre_distance,
    gear_mesh_angle,
    gt2_pulley,
    hex_nut,
    linear_bearing,
    motor_mount_bracket,
    motor_mount_plate,
    plate,
    radial_bearing,
    servo_horn,
    shaft,
    spur_gear,
    stepper_motor,
    u_bracket,
)


def size(part) -> list[float]:
    return list(part.bounding_box().size)


def overlap(a, b) -> float:
    common = a & b
    return sum(s.volume for s in common.solids()) if common else 0.0


@pytest.mark.parametrize("name", sorted(GENERATORS))
def test_defaults_build_one_valid_solid(name: str):
    part = GENERATORS[name].fn()
    assert len(part.solids()) == 1
    assert part.is_valid
    assert part.volume > 0
    assert GENERATORS[name].description


def test_plate():
    part = plate(80, 60, 5, hole_spacing_x=60, hole_spacing_y=40, hole_diameter=4, centre_hole=10)
    assert part.volume == pytest.approx(80 * 60 * 5 - 5 * pi * (4 * 2**2 + 5**2))
    assert size(part) == pytest.approx([80, 60, 5])
    rounded = plate(80, 60, 5, corner_radius=8)
    assert rounded.volume == pytest.approx(5 * (80 * 60 - (4 - pi) * 8**2))


def test_bought_part_envelopes():
    assert size(radial_bearing()) == pytest.approx([22, 22, 7])
    assert radial_bearing().volume == pytest.approx(pi * (11**2 - 4**2) * 7)
    assert size(linear_bearing()) == pytest.approx([15, 15, 24])
    assert size(stepper_motor("NEMA17", 40, 24)) == pytest.approx([42.3, 42.3, 64])


def test_fasteners():
    # M4 x 12: head 7 x 4, shank 4 x 12, hex socket 3 mm across flats and 2 mm deep.
    socket = 3**2 * 3**0.5 / 2 * 2
    assert cap_screw("M4", 12).volume == pytest.approx(pi * (3.5**2 * 4 + 2**2 * 12) - socket)
    assert hex_nut("M5").volume == pytest.approx((8**2 * 3**0.5 / 2 - pi * 2.5**2) * 4.7)
    with pytest.raises(ValueError, match="M3, M4, M5"):
        cap_screw("M6", 10)


@pytest.mark.parametrize("frame", ["NEMA14", "NEMA17", "NEMA23"])
def test_motor_fits_its_mounts(frame: str):
    motor = stepper_motor(frame, 40, 24)
    mount = motor_mount_plate(frame, 65, 65, 5)
    assert overlap(motor, mount) == pytest.approx(0, abs=1e-6)
    # Shifted by 1 mm the pilot no longer fits, so the zero above is meaningful.
    assert overlap(motor.moved(Location((1, 0, 0))), mount) > 0.1


def test_motor_bracket_axis():
    bracket = motor_mount_bracket("NEMA17", 50, 50, 5, axis_height=30)
    # The motor face sits on the wall at y=0, with the shaft passing through towards +Y.
    motor = stepper_motor("NEMA17").rotate(Axis.X, -90).moved(Location((0, 0, 30)))
    assert overlap(motor, bracket) == pytest.approx(0, abs=1e-6)
    assert overlap(motor.moved(Location((0, 0, 1))), bracket) > 0.1


def test_u_bracket_axis_takes_a_shaft():
    yoke = u_bracket(axis_height=45, axis_hole=8.2)
    rod = shaft(8, 80).rotate(Axis.X, -90).moved(Location((0, -40, 45)))
    assert overlap(rod, yoke) == pytest.approx(0, abs=1e-6)
    assert overlap(rod.moved(Location((0, 0, 0.5))), yoke) > 0


def test_extrusion():
    single, double = extrusion("2020", 100), extrusion("2040", 100)
    assert size(single) == pytest.approx([20, 20, 100])
    assert size(double) == pytest.approx([20, 40, 100])
    # Slot area: 6 x 6 plus the parts of the 11 x 2.5 pocket beyond the 6 mm opening.
    slot = 6 * 6 + (11 - 6) * 2.5
    corners = single.volume / 100 - (400 - 4 * slot - pi * 2.1**2)
    assert 0 <= corners < 8  # neighbouring slots overlap near the centre


# --- Gears ----------------------------------------------------------------------------------------


@pytest.mark.parametrize(("module", "teeth"), [(1.0, 20), (1.0, 60), (0.5, 40), (2.0, 17)])
def test_gear_dimensions(module: float, teeth: int):
    gear = spur_gear(module, teeth, width=6, bore=4, backlash=0)
    ra = module * teeth / 2 + module
    rf = module * teeth / 2 - 1.25 * module
    radii = [abs(complex(v.X, v.Y)) for v in gear.vertices()]
    assert max(radii) == pytest.approx(ra)
    assert min(r for r in radii if r > 2.01) == pytest.approx(rf)
    assert pi * rf**2 * 6 < gear.volume + pi * 4 * 6 < pi * ra**2 * 6


def test_tooth_thickness_at_pitch_circle():
    module, teeth, backlash = 2.0, 30, 0.2
    gear = spur_gear(module, teeth, width=4, bore=5, backlash=backlash)
    r = module * teeth / 2
    ring = shaft(2 * r + 1e-3, 4) - shaft(2 * r - 1e-3, 4)
    arc = overlap(gear, ring) / (4 * 1e-3) / teeth
    assert arc == pytest.approx(pi * module / 2 - backlash / 2, rel=2e-3)


@pytest.mark.parametrize(("za", "zb"), [(18, 45), (20, 60), (17, 17)])
def test_gears_mesh_at_centre_distance(za: int, zb: int):
    module = 1.0
    a, b = spur_gear(module, za, 5), spur_gear(module, zb, 5, bore=8)
    distance = gear_centre_distance(module, za, zb)
    step = 360 / za / 4

    def pair(turn: float, centre: float, extra: float = 0.0) -> float:
        first = a.rotate(Axis.Z, turn)
        second = b.rotate(Axis.Z, gear_mesh_angle(zb) - turn * za / zb + extra)
        return overlap(first, second.moved(Location((centre, 0, 0))))

    for i in range(4):  # one tooth pitch, rolling
        assert pair(i * step, distance) == pytest.approx(0, abs=1e-3)
    # They are really engaged: turning only one gear by a quarter pitch, or closing up, collides.
    assert pair(0, distance, extra=360 / zb / 4) > 0.1
    assert pair(0, distance - 0.5 * module) > 0.1


def test_gear_refuses_undercut_and_oversized_bore():
    with pytest.raises(ValueError, match="at least 17"):
        spur_gear(1, 12)
    assert spur_gear(1, 12, bore=3, pressure_angle=25).volume > 0
    with pytest.raises(ValueError, match="bore"):
        spur_gear(1, 20, bore=17)


def test_gt2_pulley_and_belt():
    pulley = gt2_pulley(20, belt_width=6, bore=5)
    pitch_d = 20 * 2 / pi
    assert size(pulley)[:2] == pytest.approx([pitch_d - 0.508 + 4] * 2)
    assert size(pulley)[2] == pytest.approx(6 + 1 + 7 + 1)
    belt = belt_loop(20, 20, 100)
    r = pitch_d / 2 - 0.254
    area = 2 * 100 * 0.63 + pi * ((r + 0.63) ** 2 - r**2)
    assert belt.volume == pytest.approx(area * 6, rel=1e-4)
    seated = belt.moved(Location((0, 0, 7.5)))
    assert overlap(seated, pulley) == pytest.approx(0, abs=1e-3)


def test_servo_horn_reach():
    horn = servo_horn(arms=4, arm_length=16, tip_diameter=5)
    assert size(horn)[:2] == pytest.approx([2 * (16 + 2.5)] * 2)
