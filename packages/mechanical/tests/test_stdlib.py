from math import pi

import pytest
from build123d import Align, Axis, Box, Location, Rot
from forge_mechanical.stdlib import (
    GENERATORS,
    ball,
    belt_loop,
    big_nut,
    big_screw,
    box,
    cap_screw,
    cone,
    cylinder,
    extrusion,
    gear_centre_distance,
    gear_mesh_angle,
    gear_rack,
    gt2_pulley,
    handle,
    hex_nut,
    hook,
    jar,
    knob,
    linear_bearing,
    motor_mount_bracket,
    motor_mount_plate,
    name_plate,
    plate,
    radial_bearing,
    rounded_box,
    screw_lid,
    servo_horn,
    shaft,
    spur_gear,
    stepper_motor,
    tray,
    tt_motor,
    u_bracket,
    wedge,
    wheel,
)


def size(part) -> list[float]:
    return list(part.bounding_box().size)


def overlap(a, b) -> float:
    common = a & b
    return sum(s.volume for s in common.solids()) if common else 0.0


@pytest.mark.parametrize("name", sorted(GENERATORS))
def test_defaults_build_one_valid_solid(name: str):
    part = GENERATORS[name].fn()
    assert len(part.solids()) == (5 if name == "letters" else 1)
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
    with pytest.raises(ValueError, match="M5, M6, M8"):
        cap_screw("M7", 10)


@pytest.mark.parametrize("frame", ["NEMA14", "NEMA17", "NEMA23"])
def test_motor_fits_its_mounts(frame: str):
    motor = stepper_motor(frame, 40, 24)
    mount = motor_mount_plate(frame, 65, 65, 5)
    assert overlap(motor, mount) == pytest.approx(0, abs=1e-6)
    # Shifted by 1 mm the pilot no longer fits, so the zero above is meaningful.
    assert overlap(motor.moved(Location((1, 0, 0))), mount) > 0.1


def test_tt_motor_and_its_wheel():
    motor = tt_motor()
    box = motor.bounding_box()
    assert (box.max.Z, box.min.Z) == pytest.approx((18.8, -18.8))  # 37.6 mm from end to end
    assert (box.max.X, box.min.X, box.size.Y) == pytest.approx((16.2, -53, 22.5))
    assert tt_motor(0).bounding_box().min.Z == pytest.approx(-11.25)
    on_shaft = wheel(65, 26, 5.6, 3.8, flat_sides=2).moved(Location((0, 0, 11.3)))
    for angle in (0, 30, 90):
        assert overlap(motor, on_shaft.rotate(Axis.Z, angle)) == pytest.approx(0, abs=1e-6)
    d_shaped = wheel(65, 26, 5.6, 4.7).volume  # the same cut on one side only
    round_hole = wheel(65, 26, 5.6, 0).volume
    assert wheel(65, 26, 5.6, 3.8, flat_sides=2).volume - round_hole == pytest.approx(
        2 * (d_shaped - round_hole)
    )
    with pytest.raises(ValueError, match="1 or 2 flat_sides"):
        wheel(flat_sides=3)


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


# --- Everyday things ------------------------------------------------------------------------------


def test_simple_solids():
    assert cylinder(20, 10).volume == pytest.approx(pi * 100 * 10)
    assert ball(20).volume == pytest.approx(4 / 3 * pi * 1000)
    standing = ball(20, flat_diameter=12)
    assert size(standing) == pytest.approx([20, 20, 18], abs=1e-3)  # the cut is 8 mm below the centre
    assert standing.bounding_box().min.Z == pytest.approx(0, abs=1e-6)
    assert cone(20, 0, 30).volume == pytest.approx(pi * 100 * 30 / 3)
    ramp = wedge(40, 20, 10)
    assert ramp.volume == pytest.approx(40 * 20 * 10 / 2) and size(ramp) == pytest.approx([40, 20, 10])
    assert ramp.center().X > 0  # it rises along +X
    assert size(rounded_box(40, 30, 20, 3)) == pytest.approx([40, 30, 20])


def test_tray_has_equal_spaces():
    made = tray(100, 60, 20, wall=2, floor=2, columns=3, rows=2, corner_radius=0)
    space_x, space_y = (100 - 4 * 2) / 3, (60 - 3 * 2) / 2
    assert made.volume == pytest.approx(100 * 60 * 20 - 6 * space_x * space_y * 18)
    with pytest.raises(ValueError, match="narrower"):
        tray(30, 30, columns=12)


def test_a_d_shaped_shaft_fits_and_cannot_turn():
    cut = box(3, 3, 12).moved(Location((1.0 + 1.5, 0, 0)))  # 2.5 mm from the flat to the round side
    rod = shaft(3, 12) - cut
    part = wheel(shaft_diameter=3.2, flat=2.7)
    assert overlap(rod, part) == pytest.approx(0, abs=1e-6)
    assert overlap(rod.rotate(Axis.Z, 40), part) > 0.1
    turning = knob(shaft_diameter=6.2, flat=0)
    assert overlap(shaft(6, 10), turning) == pytest.approx(0, abs=1e-6)
    with pytest.raises(ValueError, match="flat"):
        wheel(shaft_diameter=3.2, flat=1)


def test_handle_and_hook_take_screws():
    grip = handle(100, 35, 10, 12, hole_diameter=4.4)
    assert size(grip) == pytest.approx([100, 12, 35])
    assert overlap(shaft(4, 60).moved(Location((40, 0, -5))), grip) == pytest.approx(0, abs=1e-6)
    wall = hook(20, 60, 30, 6, hole_diameter=4.4)
    assert size(wall) == pytest.approx([30, 60, 20])
    screw = shaft(4, 20).rotate(Axis.Y, 90).moved(Location((-5, 60 - 6.6, 10)))
    assert overlap(screw, wall) == pytest.approx(0, abs=1e-6)


def test_name_plate_says_what_it_should():
    plain, named = name_plate("I", 80, 25, 3, 1), name_plate("HELLO", 80, 25, 3, 1)
    assert size(named) == pytest.approx([80, 25, 4])
    assert named.volume > plain.volume > 80 * 25 * 3 - 30
    assert name_plate("HELLO", hole_diameter=4).volume < name_plate("HELLO").volume
    assert name_plate("Zoë Groß").is_valid
    with pytest.raises(ValueError, match="电"):
        name_plate("电 ok")
    with pytest.raises(ValueError, match="letters"):
        name_plate("   ")


@pytest.mark.parametrize("teeth", [20, 32])
def test_a_gear_runs_along_a_rack(teeth: int):
    module, track = 1.0, gear_rack(1, 30, 8)
    gear = spur_gear(module, teeth, width=8).rotate(Axis.Z, -90)  # with a tooth towards -Y
    axis = module * teeth / 2
    turned = 7.0  # degrees; the gear rolls, so it moves along by as much as its pitch circle turns
    for angle in (0.0, turned):
        along = axis * angle * pi / 180
        rolled = gear.rotate(Axis.Z, angle).moved(Location((-along, axis, 0)))
        assert overlap(rolled, track) < 0.02
        assert overlap(rolled.moved(Location((0, -0.3, 0))), track) > 0.5  # so it was close
    assert overlap(gear.moved(Location((pi / 2, axis, 0))), track) > 5  # tooth on tooth


@pytest.mark.parametrize("text", ["...", "_", "gyp", "Forge", "^"])
def test_letters_stay_in_the_middle_of_a_name_plate(text: str):
    plate = name_plate(text, 80, 25, 3, 1)
    assert plate.is_valid and len(plate.solids()) == 1
    letters = (plate & Box(200, 200, 1).moved(Location((0, 0, 4)))).bounding_box()
    assert (letters.center().X, letters.center().Y) == pytest.approx((0, 0), abs=0.2)


def test_a_rack_has_no_impossible_play():
    with pytest.raises(ValueError, match="backlash"):
        gear_rack(1, 20, backlash=3)


@pytest.mark.parametrize(
    "sizes",
    [
        {},
        {"diameter": 80, "pitch": 6, "neck_height": 16, "wall": 3},
        {"pitch": 5, "neck_height": 12, "clearance": 0.75},
    ],
)
def test_a_lid_screws_onto_its_jar(sizes: dict[str, float]):
    pot, height = jar(**sizes), 60
    lid = screw_lid(**sizes, ribs=0)
    neck, pitch = sizes.get("neck_height", 10), sizes.get("pitch", 4)
    assert size(lid)[0] == pytest.approx(size(pot)[0]) == sizes.get("diameter", 50)

    def left(turn: float, up: float = 0) -> float:
        """What overlaps, for a closed lid that is turned by some degrees and lifted by some mm."""
        placed = Location((0, 0, height + 2 + up)) * Rot(0, 0, turn) * Rot(180, 0, 0) * lid
        return overlap(pot, placed)

    # Somewhere on its last turn, the closed lid is free.
    free = [turn for turn in range(0, 360, 30) if left(turn) < 1e-3]
    assert free
    turn = free[len(free) // 2]
    # Turned to the left it rises by its pitch, and nowhere on the way do the threads collide.
    for part in (0.25, 0.5, 1.0):
        assert left(turn + 360 * part, pitch * part) < 1e-3, part
    # Pulled without turning, it holds.
    assert left(turn, pitch / 2) > 1
    assert neck - 0.5 + 2 == pytest.approx(size(lid)[2])


def test_a_large_nut_turns_along_its_screw():
    bolt, nut = big_screw(), big_nut()
    assert size(bolt)[2] == pytest.approx(38, abs=1e-3) and size(nut)[2] == pytest.approx(12, abs=1e-3)
    # Its thread is as wide as it says: something is left outside 15.9 mm, and nothing outside 16 mm.
    above = bolt & Location((0, 0, 9)) * Box(40, 40, 60, align=(Align.CENTER, Align.CENTER, Align.MIN))
    assert size(above)[:2] == pytest.approx([16, 16], abs=0.1)
    free = [t for t in range(0, 360, 60) if overlap(bolt, Location((0, 0, 14)) * Rot(0, 0, t) * nut) < 1e-3]
    assert free
    turn = free[len(free) // 2]
    for part in (0.3, 1.0, 2.5):
        assert overlap(bolt, Location((0, 0, 14 + 3 * part)) * Rot(0, 0, turn + 360 * part) * nut) < 1e-3
    assert overlap(bolt, Location((0, 0, 15.5)) * Rot(0, 0, turn) * nut) > 5


@pytest.mark.parametrize(
    ("make", "sizes"),
    [(jar, {"height": 14}), (jar, {"diameter": 14}), (jar, {"neck_height": 4}), (jar, {"pitch": 1}),
     (screw_lid, {"ribs": 2}), (screw_lid, {"clearance": 0}), (jar, {"pitch": 2, "clearance": 0.4}),
     (jar, {"wall": 0.5}), (big_nut, {"pitch": 1.5}), (big_screw, {"diameter": 5}),
     (big_screw, {"head_width": 16}), (big_nut, {"width": 18}), (big_nut, {"height": 3}),
     (big_screw, {"length": 300})],
)  # fmt: skip
def test_threads_that_can_not_be_made(make, sizes: dict[str, float]):
    with pytest.raises(ValueError):
        make(**sizes)
