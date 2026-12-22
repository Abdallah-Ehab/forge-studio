from math import cos, pi, sin

import pytest
from forge_core.errors import NotFound, ValidationFailed
from forge_core.schemas import Assembly, Joint, JointLimits, Load, Params, Part, PartInstance, Transform
from forge_core.units import QuantityVec3, q
from forge_mechanical.assembly import (
    assembly_mass,
    check_interference,
    pose,
    resolve_positions,
    sweep_positions,
    validate_joints,
)
from forge_mechanical.geometry import density_of, mass_properties
from forge_mechanical.library import generate, list_generators
from forge_mechanical.stdlib import box, gear_mesh_angle, spur_gear, tube


def at(x: float = 0, y: float = 0, z: float = 0, about_z: float = 0) -> Transform:
    a = about_z * pi / 360
    return Transform(translation=QuantityVec3.of(x, y, z, "mm"), rotation=[cos(a), 0, 0, sin(a)])


def instance(name: str, part: str, *where: float) -> PartInstance:
    return PartInstance(id=name, part_id=part, transform=at(*where))


def part_of(name: str, shape, material: str = "pla") -> Part:
    m = mass_properties(shape, density_of(material))
    return Part(id=name, name=name, mass=m.mass, center_of_mass=m.center_of_mass, inertia=m.inertia)


def test_mass_properties_of_a_box():
    m = mass_properties(box(20, 40, 60), density_of("steel"))
    kg = 0.02 * 0.04 * 0.06 * 7850
    assert m.mass.m_as("kg") == pytest.approx(kg)
    assert m.center_of_mass.value == pytest.approx([0, 0, 30])
    assert m.inertia.ixx == pytest.approx(kg * (0.04**2 + 0.06**2) / 12)
    assert m.inertia.izz == pytest.approx(kg * (0.02**2 + 0.04**2) / 12)
    known = mass_properties(box(20, 40, 60), density_of("steel"), q("100 g"))
    assert known.mass.m_as("g") == pytest.approx(100)
    assert known.inertia.ixx == pytest.approx(0.1 * (0.04**2 + 0.06**2) / 12)


def test_products_of_inertia_are_tensor_elements():
    # Two cubes placed along the x=y diagonal: the tensor element ixy = -sum(m x y) is negative.
    diagonal = box(10, 10, 10).moved(_loc(-20, -20)) + box(10, 10, 10).moved(_loc(20, 20))
    m = mass_properties(diagonal, density_of("pla"))
    kg = m.mass.m_as("kg")
    assert m.inertia.ixy == pytest.approx(-kg * 0.02 * 0.02)


def _loc(x: float, y: float):
    from build123d import Location

    return Location((x, y, 0))


def test_collision_is_caught_and_clean_assembly_passes():
    shapes = {"cube": box(20, 20, 20)}
    clean = Assembly(instances=[instance("a", "cube"), instance("b", "cube", 20)])  # touching faces
    assert check_interference(clean, shapes).ok
    clash = Assembly(instances=[instance("a", "cube"), instance("b", "cube", 18)])
    report = check_interference(clash, shapes)
    assert not report.ok
    (hit,) = report.interferences
    assert (hit.a, hit.b) == ("a", "b")
    assert hit.volume.m_as("mm^3") == pytest.approx(2 * 20 * 20)
    assert hit.center.value == pytest.approx([9, 0, 10])
    assert check_interference(clash, shapes, ignore=[("b", "a")]).ok
    with pytest.raises(NotFound):
        check_interference(clash, shapes, ignore=[("a", "zzz")])


def test_clearance():
    shapes = {"cube": box(20, 20, 20)}
    near = Assembly(instances=[instance("a", "cube"), instance("b", "cube", 20.4)])
    report = check_interference(near, shapes, min_clearance=q("1 mm"))
    assert report.ok
    assert report.close_pairs[0].distance.m_as("mm") == pytest.approx(0.4)
    assert not check_interference(near, shapes, min_clearance=q("0.2 mm")).close_pairs


def test_a_nested_part_counts_as_a_collision():
    shapes = {"big": box(40, 40, 40), "pin": box(4, 4, 4), "tube": tube(30, 20, 40)}
    inside = Assembly(instances=[instance("a", "big"), instance("b", "pin", 0, 0, 10)])
    assert not check_interference(inside, shapes).ok
    hollow = Assembly(instances=[instance("a", "tube"), instance("b", "pin", 0, 0, 10)])
    assert check_interference(hollow, shapes).ok


def swing_arm() -> Assembly:
    """An arm along +X that turns about Z at the origin, and a post it hits at 90 degrees."""
    return Assembly(
        instances=[instance("arm", "arm", 30), instance("post", "post", 0, 40)],
        joints=[
            Joint(
                id="swing",
                kind="revolute",
                child="arm",
                limits=JointLimits(lower=q("0 deg"), upper=q("90 deg")),
            )
        ],
    )


def test_sweep_finds_a_collision_that_the_home_pose_hides():
    shapes = {"arm": box(60, 10, 10), "post": box(10, 10, 30)}
    assembly = swing_arm()
    assert check_interference(assembly, shapes).ok
    report = check_interference(assembly, shapes, poses=sweep_positions(assembly, 4))
    assert report.poses_checked == 4  # home, 30, 60 and 90 degrees
    assert report.interferences[0].joint_positions["swing"].m_as("deg") == pytest.approx(90)


def test_forward_kinematics_with_nested_joints():
    assembly = Assembly(
        instances=[instance("pan", "p", 0, 0, 10), instance("tilt", "p", 0, 0, 50)],
        joints=[
            Joint(id="pan_j", kind="revolute", child="pan"),
            Joint(
                id="tilt_j",
                kind="revolute",
                parent="pan",
                child="tilt",
                origin=QuantityVec3.of(0, 0, 40, "mm"),
                axis=[0, 1, 0],
            ),
        ],
    )
    positions = resolve_positions(assembly, {"pan_j": q("90 deg"), "tilt_j": q("90 deg")})
    # Tilting about +Y takes the point 10 mm above the axis to +X, then panning takes +X to +Y.
    assert pose(assembly, positions)["tilt"][:3, 3] == pytest.approx([0, 10, 40], abs=1e-9)


def test_couplings_follow_their_driver():
    assembly = Assembly(
        instances=[instance(n, "p") for n in ("pinion", "gear", "carriage")],
        joints=[
            Joint(id="in", kind="revolute", child="pinion"),
            Joint(id="out", kind="revolute", child="gear"),
            Joint(id="slide", kind="prismatic", child="carriage"),
            Joint(id="screw", kind="screw", driver_joint_id="out", driven_joint_id="slide", lead=q("8 mm")),
            Joint(id="mesh", kind="gear", driver_joint_id="in", driven_joint_id="out", ratio=-3),
        ],
    )
    validate_joints(assembly)
    got = resolve_positions(assembly, {"in": q("-3 turn")})
    assert got["out"] == pytest.approx(2 * pi)
    assert got["slide"] == pytest.approx(8)
    assembly.joints[-1].driven_joint_id = "slide"
    with pytest.raises(ValidationFailed, match="revolute to revolute"):
        validate_joints(assembly)


def test_loops_are_refused():
    loop = Assembly(
        instances=[instance("a", "p"), instance("b", "p")],
        joints=[
            Joint(id="1", kind="fixed", parent="a", child="b"),
            Joint(id="2", kind="fixed", parent="b", child="a"),
        ],
    )
    with pytest.raises(ValidationFailed, match="loop"):
        validate_joints(loop)


def test_assembly_mass_matches_hand_calculation():
    parts = {"cube": part_of("cube", box(20, 20, 20)), "slab": part_of("slab", box(100, 100, 10), "steel")}
    assembly = Assembly(
        instances=[instance("s", "slab"), instance("c", "cube", 30, 0, 10, 45)],
        loads=[
            Load(
                id="cam",
                instance_id="c",
                kind="payload",
                magnitude=q("300 g"),
                point=QuantityVec3.of(0, 0, 20, "mm"),
            )
        ],
    )
    slab, cube = 100 * 100 * 10 * 7.85e-3, 20**3 * 1.24e-3
    result = assembly_mass(assembly, parts)
    assert result.mass.m_as("g") == pytest.approx(slab + cube)
    expected = [30 * cube / (slab + cube), 0, (5 * slab + 20 * cube) / (slab + cube)]
    assert result.center_of_mass.value == pytest.approx(expected, abs=1e-9)
    total = slab + cube + 300
    with_load = [(30 * cube + 30 * 300) / total, 0, (5 * slab + 20 * cube + 30 * 300) / total]
    assert result.center_of_mass_with_payload.value == pytest.approx(with_load, abs=1e-9)


def test_meshing_gears_in_an_assembly():
    shapes = {"pinion": spur_gear(1, 20, 6), "gear": spur_gear(1, 60, 6)}
    good = Assembly(instances=[instance("p", "pinion"), instance("g", "gear", 40, 0, 0, gear_mesh_angle(60))])
    assert check_interference(good, shapes).ok
    bad = Assembly(instances=[instance("p", "pinion"), instance("g", "gear", 40)])
    assert not check_interference(bad, shapes).ok


def test_generate_validates_units():
    shape, full = generate("spur_gear", {"module": q("1 mm"), "teeth": 30, "width": q("0.5 cm")})
    assert shape.bounding_box().size.Z == pytest.approx(5)
    assert full["bore"] == q("5 mm")
    bad: list[Params] = [{"module": 1}, {"teeth": q("3 mm")}, {"teeth": 12}, {"nope": 1}, {"width": q("1 N")}]
    for params in bad:
        with pytest.raises(ValidationFailed):
            generate("spur_gear", params)
    with pytest.raises(NotFound):
        generate("warp_drive", {})
    assert {"length", "angle", "integer"} <= {p.kind for g in list_generators() for p in g.params}
    assert all(g.params for g in list_generators())
