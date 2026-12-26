"""A car on a floor: walls, boxes, bumps and what its distance sensor sees."""

from math import atan2, cos, hypot, inf, pi, radians, sin
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from forge_core.errors import Conflict, ValidationFailed
from forge_core.schemas import BoundingBox, Circuit, Inertia, Part, PinRef
from forge_core.store import Workspace
from forge_core.units import QuantityVec3, q
from forge_electronics.circuit import add_component
from forge_electronics.reference import wire
from forge_parts import get_part
from forge_tools import ToolContext, call_tool, livecode
from forge_tools.driving import CONE, Floor, Ground, Slab, _from_corner, _from_slab, course, ground_of, hull

RADIUS, HALF = 30.0, 60.0  # mm


def mm(value: float) -> dict[str, Any]:
    return {"value": value, "unit": "mm"}


def deg(value: float) -> dict[str, Any]:
    return {"value": value, "unit": "deg"}


def block(id: str, grams: float, size: tuple[float, float, float]) -> Part:
    x, y, z = (s / 2 for s in size)
    m = grams / 1000
    a, b, c = (s / 1000 for s in size)
    return Part(
        id=id, name=id, mass=q(grams, "g"), center_of_mass=QuantityVec3.of(0, 0, 0, "mm"),
        inertia=Inertia(
            ixx=m * (b * b + c * c) / 12, iyy=m * (a * a + c * c) / 12, izz=m * (a * a + b * b) / 12
        ),
        bounding_box=BoundingBox(min=QuantityVec3.of(-x, -y, -z, "mm"), max=QuantityVec3.of(x, y, z, "mm")),
    )  # fmt: skip


class Car:
    """Two wheels with the axle at the origin, a plate over it, a ball behind, and a sensor in front."""

    def __init__(self, folder: Path) -> None:
        self.workspace = Workspace(folder / "projects")
        self.store = self.workspace.create("Car")
        c = Circuit()
        for n in "12":
            add_component(c, "generic-dc-source", f"PS{n}", params={"output_voltage": q(6, "V")})
            add_component(c, "pololu-994", f"M{n}")
        add_component(c, "hc-sr04", "U3")
        wire(c, {"A": "PS1.V+ M1.M1", "B": "PS2.V+ M2.M1 U3.VCC", "GND": "PS1.V- M1.M2 PS2.V- M2.M2 U3.GND"})
        with self.store.edit_circuit() as target:
            target.components, target.nets = c.components, c.nets
        sizes = {
            "plate": (300, (160, 80, 10)), "left": (15, (60, 8, 60)), "right": (15, (60, 8, 60)),
            "ball": (5, (20, 20, 20)), "eye": (5, (10, 40, 20)),
        }  # fmt: skip
        places = {
            "plate": (-20, 0, 40), "left": (0, HALF, RADIUS), "right": (0, -HALF, RADIUS),
            "ball": (-80, 0, 10), "eye": (65, 0, 50),
        }  # fmt: skip
        for id, (grams, size) in sizes.items():
            self.store.save_part(block(id, grams, size))
        joints: list[dict[str, Any]] = [
            {"id": f"{x}_on", "kind": "fixed", "parent": "plate", "child": x} for x in ("ball", "eye")
        ]
        joints += [
            {"id": f"{side}_wheel", "kind": "revolute", "parent": "plate", "child": side, "axis": [0, 1, 0],
             "origin": {"value": places[side], "unit": "mm"}}
            for side in ("left", "right")
        ]  # fmt: skip
        with self.store.edit_assembly() as a:
            new = type(a).model_validate({
                "instances": [
                    {"id": x, "part_id": x, "transform": {"translation": {"value": at, "unit": "mm"}}}
                    for x, at in places.items()
                ],
                "joints": joints,
                "actuators": [
                    {"id": f"{side}-motor", "joint_id": f"{side}_wheel", "kind": "dc_brushed",
                     "component_id": "pololu-994", "circuit_ref": ref}
                    for side, ref in (("left", "M1"), ("right", "M2"))
                ],
            })  # fmt: skip
            a.instances, a.joints, a.actuators = new.instances, new.joints, new.actuators

    def __call__(self, name: str, /, **args: Any) -> dict[str, Any]:
        return call_tool(name, args, ToolContext(self.workspace, self.store.id, actor="user"))

    def floor(self, **more: Any) -> dict[str, Any]:
        wheels = [{"joint_id": "left_wheel"}, {"joint_id": "right_wheel"}]
        return self("machine_floor", floor={"wheels": wheels, "rests": ["ball"]} | more)

    def run(self, seconds: float, left: float = 6, right: float = 6, **more: Any) -> dict[str, Any]:
        volts = {"PS1.output_voltage": left, "PS2.output_voltage": right}
        before = [{"control": k, "value": v} for k, v in volts.items()]
        return self("machine_run", length={"value": seconds, "unit": "s"}, before=before, **more)

    def recorded(self, out: dict[str, Any], channel: str) -> Any:
        with np.load(self.store.root / out["run"]["results_ref"]) as file:
            return file["values"][list(file["names"]).index(channel)]


@pytest.fixture
def car(tmp_path: Path) -> Any:
    yield Car(tmp_path)
    assert not livecode._sessions


def moment(at: float, **values: Any) -> dict[str, Any]:
    changes = [{"control": k.replace("__", ":").replace("_", "."), "value": v} for k, v in values.items()]
    return {"at": {"value": at, "unit": "s"}, "changes": changes}


def test_it_drives_straight_and_as_far_as_its_wheels_roll(car: Car) -> None:
    made = car.floor(start={"x": mm(100), "y": mm(50), "turned": deg(90)})
    assert not made["problems"] and made["floor"]["works"]
    assert [w["diameter"]["value"] for w in made["floor"]["wheels"]] == [60, 60]
    out = car.run(2)
    drive = out["drive"]
    assert drive["path"][0] == {"x": mm(100), "y": mm(50), "turned": deg(90)}
    end = drive["path"][-1]
    assert end["x"]["value"] == pytest.approx(100, abs=0.2) and end["turned"]["value"] == 90
    gone = end["y"]["value"] - 50
    assert drive["distance"]["value"] == pytest.approx(gone, abs=0.2)
    slid = sum(s["distance"]["value"] for s in drive["slips"]) / 2
    turned = next(j for j in out["joints"] if j["joint_id"] == "left_wheel")["end"]["value"]
    assert gone + slid == pytest.approx(radians(turned) * RADIUS, rel=2e-3)
    free: Any = get_part("pololu-994").params["no_load_speed"]
    assert drive["top_speed"]["value"] == pytest.approx(free.m_as("rad/s") * RADIUS, rel=0.01)
    assert not drive["bumps"] and drive["tips_at"] is None
    assert any("slip beyond that" in a for a in out["assumptions"])


def test_two_voltages_drive_a_circle_to_the_side_of_the_slower_wheel(car: Car) -> None:
    car.floor()
    out = car.run(3, left=3, right=6)
    speeds = [np.mean(car.recorded(out, f"qd({side}_wheel)")[-100:]) for side in ("left", "right")]
    radius = HALF * sum(speeds) / (speeds[1] - speeds[0])
    x, y, turn = (car.recorded(out, f"floor({c})") for c in ("x", "y", "turn"))
    n = np.arange(200, len(x), 50)  # every place on it is `radius` away from the same middle
    middles = [(x[i] * 1000 - radius * sin(turn[i]), y[i] * 1000 + radius * cos(turn[i])) for i in n]
    assert np.ptp(np.array(middles), axis=0).max() < 0.02 * radius
    assert radius > 0 and out["drive"]["turned"]["value"] > 90


def test_a_wall_stops_it_and_a_moved_box_lets_it_go(car: Car) -> None:
    box = {"id": "crate", "x": mm(300), "y": mm(0), "width": mm(100), "depth": mm(200)}
    car.floor(boxes=[box])
    assert "floor:crate.x" in car("machine_get")["floor"]["controls"]
    out = car.run(4, moments=[moment(2.5, floor__crate_y=600)])
    [bump, *_] = out["drive"]["bumps"]
    assert bump["thing"] == "crate" and 0.55 < bump["at"]["value"] < 0.75  # 180 mm at 31 cm/s
    assert any("bumps into crate" in p for p in out["problems"])
    x = car.recorded(out, "floor(x)") * 1000
    # Its nose is 70 mm in front of the axle, and the box begins at 250 mm.
    assert x[int(2.4 / 0.005)] == pytest.approx(180, abs=0.5) and x[: int(2.5 / 0.005)].max() < 180.5
    assert x[-1] > 400


def test_a_turned_wall_leads_it_along(car: Car) -> None:
    path = {"value": [[150, -150], [750, 250]], "unit": "mm"}
    car.floor(walls=[{"id": "fence", "path": path}])
    out = car.run(3)
    assert out["drive"]["bumps"][0]["thing"] == "fence"
    x, y, turn = (car.recorded(out, f"floor({c})") for c in ("x", "y", "turn"))
    # No corner of its outline ever gets through the wall.
    along = np.array([600, 400]) / hypot(600, 400)
    normal = np.array([-along[1], along[0]])
    outline = np.array(car("machine_get")["floor"]["outline"])
    for a, b, t in zip(x[::20] * 1000, y[::20] * 1000, turn[::20], strict=True):
        spots = outline @ np.array([[cos(t), sin(t)], [-sin(t), cos(t)]]) + (a, b)
        assert ((spots - (150, -150)) @ normal).min() > 5 - 0.5  # the wall is 10 mm thick
    # Its slanted side, between the wheel and the plate, comes to lie flat on the wall, and it slides along.
    assert turn[-1] == pytest.approx(atan2(400, 600) - atan2(64 - 40, 60 - 30), abs=2e-3)
    assert y[-1] - y[-201] > 0.01


def test_back_to_the_start(car: Car) -> None:
    car.floor()
    out = car.run(2, moments=[moment(1.5, floor__restart=True)])
    x = car.recorded(out, "floor(x)")
    # Being put back isn't driving.
    assert out["drive"]["top_speed"]["value"] < 330 and 450 < out["drive"]["distance"]["value"] < 620
    assert x[int(1.49 / 0.005)] > 0.3 and x[int(1.52 / 0.005)] < 0.02 and 0.05 < x[-1] < 0.2


def test_what_is_wrong_is_said(car: Car) -> None:
    wheels = [{"joint_id": "left_wheel"}, {"joint_id": "right_wheel"}]
    with pytest.raises(ValidationFailed, match="three places"):
        car("machine_floor", floor={"wheels": wheels})
    with pytest.raises(ValidationFailed, match="no turning joint 'middle'"):
        car("machine_floor", floor={"wheels": [{"joint_id": "middle"}]})
    made = car.floor(rests=["eye"])
    assert any("30.0 mm above" not in p and "above the floor" in p for p in made["problems"])
    assert any("tips over" in p for p in made["problems"])  # the ball no longer carries its back
    car.floor()
    with pytest.raises(ValidationFailed, match="nothing on the floor"):
        car.run(1, moments=[moment(0.5, floor__crate_x=3)])
    assert car("machine_floor", floor=None)["floor"] is None
    assert car.run(0.2)["drive"] is None


def test_a_sensor_needs_a_floor_and_a_level_look(car: Car) -> None:
    link = {"kind": "sight", "ref": "U3", "instance_id": "eye", "direction": [1, 0, 0]}
    with pytest.raises(ValidationFailed, match="up or down"):
        car("machine_link", links=[link | {"direction": [0, 0, 1]}])
    with pytest.raises(ValidationFailed, match="no part 'nose'"):
        car("machine_link", links=[link | {"instance_id": "nose"}])
    made = car("machine_link", links=[link])
    assert any("machine_floor" in p for p in made["problems"])
    made = car.floor()
    assert not made["problems"] and made["links"][0]["kind"] == "sight"
    assert "U3.distance" not in [c["id"] for c in made["controls"]]
    # One that looks down is good for a drone. On a car it is told, and the rest goes on working.
    made = car("machine_link", links=[link | {"direction": [0, 0, -1]}])
    assert any("up or down" in p for p in made["problems"]) and made["floor"]["works"]


def test_what_a_sensor_sees(car: Car) -> None:
    from forge_physics.live import LiveJoints
    from forge_tools.driving import eye_of, ground_of
    from forge_tools.mechanical import assembly_parts

    assembly = car.store.load_assembly()
    parts = assembly_parts(car.store, assembly)
    joints = LiveJoints(assembly, parts)
    floor = Floor.model_validate(
        {
            "wheels": [{"joint_id": "left_wheel"}, {"joint_id": "right_wheel"}], "rests": ["ball"],
            "boxes": [
                {"id": "low", "x": mm(400), "y": mm(0), "width": mm(100), "depth": mm(100), "height": mm(30)}
            ],
            "room": {"width": mm(2000), "depth": mm(4000)},
        }
    )  # fmt: skip
    ground = ground_of(floor, assembly, parts, joints, [])
    eye = eye_of(assembly, "U3", "eye", QuantityVec3.of(5, 0, 0, "mm"), [1, 0, 0])
    # The front of the sensor is 70 mm ahead and 50 mm high, so it looks over the low box at the wall.
    assert ground.distance(eye) == pytest.approx(0.93, abs=1e-4)
    ground.things[0].height = 0.1
    ground.moved()
    assert ground.distance(eye) == pytest.approx(0.28, abs=1e-4)
    # Beside its way, the box is seen up to 7.5 degrees off. Its corner is at 0.28 m.
    for off, seen in ((0.05 + 0.28 * np.tan(radians(7)), True), (0.05 + 0.4 * np.tan(radians(8)), False)):
        ground.operate("floor:low.y", off * 1000)
        assert (ground.distance(eye) < 0.4) == seen
    ground.at = [0.0, 0.0, pi / 2]
    assert ground.distance(eye) == pytest.approx(2 - 0.07, abs=1e-4)
    ground.things.clear()
    ground.moved()
    assert ground.distance(eye) == inf


def test_a_line_sensor_sees_the_line_below_it(car: Car) -> None:
    from forge_physics.live import LiveJoints
    from forge_tools.driving import ground_of, spot_of
    from forge_tools.mechanical import assembly_parts

    assembly = car.store.load_assembly()
    parts = assembly_parts(car.store, assembly)
    corner = {"path": {"value": [[0, 100], [300, 100], [300, 400]], "unit": "mm"}, "width": mm(20)}
    wheels = [{"joint_id": "left_wheel"}, {"joint_id": "right_wheel"}]
    floor = Floor.model_validate({"wheels": wheels, "rests": ["ball"], "lines": [corner]})
    ground = ground_of(floor, assembly, parts, LiveJoints(assembly, parts), [])
    spot = spot_of(assembly, "U4", "eye", QuantityVec3.of(0, 0, -45, "mm"))  # 65 mm ahead of the axle
    assert ground.above(spot) == pytest.approx(0.005)
    # Straight ahead at y, the line lies from 90 to 110 mm. The spot is 4 mm wide.
    for y, seen in ((80, 0), (88, 0), (90, 0.5), (91, 0.8045), (92, 1), (100, 1), (110, 0.5), (113, 0)):
        ground.at = [0.05, y / 1000, 0.0]
        assert ground.darkness(spot) == pytest.approx(seen, abs=1e-4)
    ground.at = [0.3, 0.2, pi / 2]  # on the other part of the line, looking along it
    assert ground.darkness(spot) == 1
    ground.at = [0.3, 0.2, 0.0]  # now the sensor is 65 mm beside it
    assert ground.darkness(spot) == 0


def test_a_line_sensor_needs_a_floor_right_below_it(car: Car) -> None:
    with car.store.edit_circuit() as c:
        add_component(c, "tcrt5000-module", "U4")
        next(n for n in c.nets if n.name == "GND").pins.append(PinRef(ref="U4", pin="GND"))
        next(n for n in c.nets if n.name == "B").pins.append(PinRef(ref="U4", pin="VCC"))
    link: dict[str, Any] = {"kind": "line", "ref": "U4", "instance_id": "eye"}
    with pytest.raises(ValidationFailed, match="not a TCRT5000"):
        car("machine_link", links=[link | {"ref": "U3"}])
    assert any("nothing to look at" in p for p in car("machine_link", links=[link])["problems"])
    made = car.floor(lines=[{"path": {"value": [[200, -300], [200, 300]], "unit": "mm"}}])
    assert any("U4 is 50.0 mm above the floor" in p for p in made["problems"])
    link["point"] = {"value": [0, 0, -46], "unit": "mm"}
    made = car("machine_link", links=[link])
    assert not made["problems"]
    names = [c["id"] for c in made["controls"]]
    assert "U4.darkness" not in names and "U4.threshold" in names


def test_a_smooth_line_goes_through_its_places() -> None:
    square = [(0.0, 0.0), (0.1, 0.0), (0.1, 0.1), (0.0, 0.1)]
    assert course(square, False, False) == square
    assert course(square, False, True) == [*square, square[0]]
    ring = course(square, True, True)
    # Each side is 100 mm, so it gets 5 steps. The same numbers are in the page's track.test.ts.
    assert len(ring) == 21 and ring[0] == ring[-1] == (0, 0)
    assert ring[5] == pytest.approx((0.1, 0)) and ring[10] == pytest.approx((0.1, 0.1))
    assert ring[1] == pytest.approx((0.0152, -0.008)) and ring[2] == pytest.approx((0.0376, -0.012))
    bow = course(square[:3], True, False)
    assert (
        len(bow) == 11 and bow[-1] == pytest.approx((0.1, 0.1)) and bow[1] == pytest.approx((0.0152, -0.0016))
    )


def test_nobody_loses_the_floor_of_somebody_else(car: Car) -> None:
    empty = car("machine_get")
    assert empty["floor_revision"] == "none" and empty["floor"] is None
    first = car.floor()
    with pytest.raises(Conflict, match="has changed"):
        car("machine_floor", floor=first["floor"]["floor"], revision="none")
    moved = first["floor"]["floor"] | {"room": {"width": mm(900), "depth": mm(800)}}
    second = car("machine_floor", floor=moved, revision=first["floor_revision"])
    assert second["floor_revision"] != first["floor_revision"]
    with pytest.raises(Conflict):
        car("machine_floor", floor=None, revision=first["floor_revision"])
    assert car("machine_get")["floor"]["floor"]["room"]["width"] == mm(900)


def test_a_recording_keeps_the_floor_it_was_made_on(car: Car) -> None:
    car.floor(boxes=[{"id": "crate", "x": mm(300), "y": mm(0), "width": mm(100), "depth": mm(200)}])
    put = [{"control": "floor:crate.x", "value": 450.0}, {"control": "floor:crate.y", "value": -80.0}]
    run = car.run(0.1, moments=[{"at": {"value": 50, "unit": "ms"}, "changes": put}])["run"]["id"]
    car.floor()
    [event] = [e for e in car.store.events.of_type("sim.started") if e.data["run_id"] == run]
    kept = event.data["floor"]
    assert kept["works"] and [b["id"] for b in kept["floor"]["boxes"]] == ["crate"]
    x, y = kept["moves"]
    assert x == {"at": 0.05, "id": "crate", "axis": "x", "to": 0.45} and (y["axis"], y["to"]) == ("y", -0.08)


def test_the_way_out_of_a_box() -> None:
    slab = Slab("a", 0, 0, 0.1, 0.05, 0, 0.1)
    assert _from_slab((0.15, 0), slab)[1:] == ((1, 0), pytest.approx(0.05))
    assert _from_slab((0.13, 0.09), slab)[2] == pytest.approx(0.05)
    assert _from_slab((0, 0.04), slab)[1:] == ((0, 1), pytest.approx(-0.01))
    outline = hull([(0, 0), (1, 0), (1, 1), (0, 1), (0.5, 0.5)])
    assert len(outline) == 4
    way, gap = _from_corner((1.2, 0.5), outline)[1:]
    assert gap == pytest.approx(0.2) and way == pytest.approx((-1, 0))
    way, gap = _from_corner((0.5, 0.1), outline)[1:]
    assert gap == pytest.approx(-0.1) and way == pytest.approx((0, 1))


@pytest.mark.parametrize(
    "wrong",
    [
        {"boxes": [{"id": "room", "x": mm(0), "y": mm(0), "width": mm(9), "depth": mm(9)}]},
        {"boxes": [{"id": "a", "x": mm(0), "y": mm(0), "width": mm(0), "depth": mm(9)}]},
        {"walls": [{"id": "a", "path": {"value": [[0, 0], [1, 1]], "unit": "s"}}]},
        {"room": {"width": {"value": 1, "unit": "km"}, "depth": mm(100)}},
    ],
)
def test_floors_that_make_no_sense(car: Car, wrong: dict[str, Any]) -> None:
    with pytest.raises(ValidationFailed):
        car.floor(**wrong)


def standing(car: Car, **more: Any) -> Ground:
    from forge_physics.live import LiveJoints
    from forge_tools.mechanical import assembly_parts

    assembly = car.store.load_assembly()
    parts = assembly_parts(car.store, assembly)
    wheels = [{"joint_id": "left_wheel"}, {"joint_id": "right_wheel"}]
    floor = Floor.model_validate({"wheels": wheels, "rests": ["ball"]} | more)
    return ground_of(floor, assembly, parts, LiveJoints(assembly, parts), [])


def test_a_wheel_keeps_its_size_however_it_was_put_on(car: Car) -> None:
    before = standing(car)
    with car.store.edit_assembly() as a:
        for i in a.instances:
            if i.id in ("left", "right"):
                i.transform.rotation = [cos(pi / 8), 0, sin(pi / 8), 0]  # 45 degrees around its axle
    made = standing(car)
    assert [w.radius for w in made.wheels] == pytest.approx([0.03, 0.03, 0]) and not made.problems
    assert made.level == pytest.approx(before.level, abs=1e-9)
    assert np.allclose(sorted(made.outline), sorted(before.outline), atol=1e-6)


def test_a_box_around_or_onto_the_machine(car: Car) -> None:
    box = {"id": "b", "x": mm(0), "y": mm(0), "width": mm(400), "depth": mm(400)}
    assert any("starts inside b" in p for p in car.floor(boxes=[box])["problems"])
    out = car.run(1, 0, 0)
    way = np.array([car.recorded(out, f"floor({c})") for c in "xy"])
    speed = np.hypot(*np.diff(way)) / 0.005
    assert speed.max() < 0.3 and abs(out["drive"]["turned"]["value"]) < 1  # pushed, and not thrown
    # A wall right across it has no corner inside, and the machine has none in the wall.
    across = {"id": "w", "path": {"value": [[0, -500], [0, 500]], "unit": "mm"}}
    assert any("starts inside w" in p for p in car.floor(walls=[across])["problems"])

    car.floor(boxes=[box | {"x": mm(1000), "width": mm(200), "depth": mm(200)}])
    out = car.run(1, 0, 0, moments=[moment(0.2, floor__b_x=100)])
    assert out["drive"]["put_onto"] == ["b"] and any("b and the machine" in p for p in out["problems"])
    assert car.recorded(out, "floor(x)")[-1] < -0.05
    # Also when the machine is put back to a start where a box stands now.
    out = car.run(1, 6, 6, moments=[moment(0.5, floor__b_x=0), moment(0.6, floor__restart=True)])
    assert out["drive"]["put_onto"] == ["b"]
    out = car.run(1, 6, 6, moments=[moment(0.5, floor__restart=True, floor__b_x=0)])
    assert out["drive"]["put_onto"] == ["b"]


def test_a_swivel_caster_is_not_a_wheel(car: Car) -> None:
    for id in ("fork", "small"):
        car.store.save_part(block(id, 5, (20, 5, 20)))
    with car.store.edit_assembly() as a:
        spots = {"fork": [-80, 0, 10], "small": [-100, 0, 10]}
        old = a.model_dump()
        old["instances"] += [
            {"id": x, "part_id": x, "transform": {"translation": {"value": at, "unit": "mm"}}}
            for x, at in spots.items()
        ]
        old["joints"] += [
            {"id": id, "kind": "revolute", "parent": parent, "child": child, "axis": axis,
             "origin": {"value": spots[child], "unit": "mm"}}
            for id, parent, child, axis in (
                ("swivel", "plate", "fork", [0, 0, 1]), ("caster", "fork", "small", [0, 1, 0])
            )
        ]  # fmt: skip
        new = type(a).model_validate(old)
        a.instances, a.joints = new.instances, new.joints
    wheels = [{"joint_id": x} for x in ("left_wheel", "right_wheel", "caster")]
    found = car("machine_floor", floor={"wheels": wheels})["problems"]
    assert [p for p in found if "wheel on caster hangs on swivel" in p]


def test_a_sensor_misses_nothing_in_its_cone(car: Car) -> None:
    from forge_tools.driving import eye_of

    post = {"id": "post", "x": mm(1000), "y": mm(0), "width": mm(30), "depth": mm(30)}
    ground = standing(car, boxes=[post])
    eye = eye_of(car.store.load_assembly(), "U3", "eye", QuantityVec3.of(5, 0, 0, "mm"), [1, 0, 0])
    rays = np.linspace(-CONE, CONE, 4001)
    for far, turned in ((400, 0.0), (1000, 0.3), (3000, 1.0)):
        for y in range(-450, 451, 25):
            [slab] = ground.things
            slab.x, slab.y, slab.turned = far / 1000, y / 1000, turned
            ground.moved()
            # The same by 4001 rays against the four sides.
            best = inf
            for (ax, ay), (bx, by) in zip(
                slab.corners(), [*slab.corners()[1:], slab.corners()[0]], strict=True
            ):
                ex, ey = bx - ax, by - ay
                cross = np.cos(rays) * ey - np.sin(rays) * ex
                t = ((ax - 0.07) * ey - ay * ex) / cross
                u = ((ax - 0.07) * np.sin(rays) - ay * np.cos(rays)) / cross
                hit = t[(u >= 0) & (u <= 1) & (t > 0)]
                best = min(best, hit.min() if len(hit) else inf)
            seen = ground.distance(eye)
            assert seen == best or seen == pytest.approx(best, abs=2e-3), (far, y)
    ground.at = [3.0 - 0.07, 0.0, 0.0]
    ground.operate("floor:post.x", 3000)
    ground.operate("floor:post.y", 0)
    assert ground.distance(eye) == 0


def test_a_thin_line_is_only_a_little_dark(car: Car) -> None:
    from forge_tools.driving import spot_of

    spot = spot_of(car.store.load_assembly(), "U4", "eye", QuantityVec3.of(0, 0, -45, "mm"))
    for wide, dark in ((0.1, 0.0318), (0.5, 0.1586), (1, 0.3149), (2, 0.6090), (4, 1), (20, 1)):
        path = {"value": [[-500, 0], [500, 0]], "unit": "mm"}
        assert standing(car, lines=[{"path": path, "width": mm(wide)}]).darkness(spot) == pytest.approx(
            dark, abs=2e-3
        )


def test_many_walls_take_no_longer(car: Car) -> None:
    from time import perf_counter

    from forge_tools.driving import eye_of

    wave = [[x * 100, 5000 + 200 * (x % 2)] for x in range(200)]
    walls = [{"id": f"w{n}", "path": {"value": wave, "unit": "mm"}} for n in range(30)]
    ground = standing(car, walls=walls)
    eye = eye_of(car.store.load_assembly(), "U3", "eye", QuantityVec3.of(5, 0, 0, "mm"), [1, 0, 0])
    ground.joints.frozen(ground.joints.start({}), [0.0] * 2, 0)
    begin = perf_counter()
    for _ in range(50):
        ground.distance(eye)
        ground._near()
    assert (perf_counter() - begin) / 50 < 0.05
