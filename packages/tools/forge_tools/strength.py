"""Pushing on a part on the computer: how far it bends, and whether it would break."""

import base64
import functools
import json
import uuid
from dataclasses import replace
from pathlib import Path
from typing import Annotated

import numpy as np
import yaml
from build123d.topology import Shape
from forge_core.errors import ValidationFailed
from forge_core.files import write_text_atomic
from forge_core.schemas import Id, Model, RelPath, SimCheck, SimKind, SimRun, Vec3, content_hash
from forge_core.units import Length, LengthVec3, Quantity, q
from forge_mechanical.geometry import mm_vector
from forge_mechanical.printability import print_mesh, resting_positions, suggest, thinnest_wall
from forge_mechanical.spot import faces_at, surface_spot
from forge_mechanical.strength import (
    Bending,
    Elastic,
    Push,
    Region,
    at_points,
    bend,
    blow,
    face_region,
    grid_of,
    highest,
    surface_view,
)
from pydantic import Field, field_validator

from forge_tools.mechanical import part_shape
from forge_tools.printing import is_printed, side_name
from forge_tools.registry import ToolContext, tool
from forge_tools.runs import recorded

FINE, ROUGH = 25_000, 6_000  # elements
CAUTION = 1.15  # in the tests against formulas, the highest stress came out 4 to 15 % too low
POISSON = 0.35  # typical for these plastics; it hardly changes the result
_FILE = Path(__file__).with_name("material_strength.yaml")
SOLID = "The part is calculated as solid. Print it with 100 % infill, or with many walls, or it's weaker."
SLOW = (
    "It is one slow push. A load that comes back thousands of times, heat, and sagging under a load that "
    "stays for months aren't checked. Plastics do sag: keep far below the limit for those."
)
FALL = (
    "A blow: something hard falls once, and the part takes up its whole energy by bending. That is rather "
    "too strict, because some energy goes elsewhere. But plastics, PLA above all, break more easily when "
    "they are hit fast or are cold, and Forge has only their strength for slow loads. Many small blows "
    "aren't checked."
)
NOTES = [
    "This is an estimate. Compared with formulas for simple shapes, the highest stress came out up to 15 % "
    "too low, so Forge adds 15 %. A real print also depends on the printer, the settings and the filament.",
    SOLID,
    SLOW,
    "What holds the part is taken as completely stiff. Screws, glue and the parts next to it aren't checked.",
]


class MaterialStrength(Model):
    """Numbers of a material that Forge doesn't know, such as a metal. Take them from a data sheet."""

    stiffness: Quantity = Field(description="Young's modulus, e.g. 69 GPa for aluminium")
    strength: Quantity = Field(description="Tensile strength at which it stays bent (yield) or breaks")
    across_layers: Quantity | None = Field(default=None, description="Printed parts: tensile strength in Z")
    source: str = Field(min_length=3, description="Where the numbers come from")

    @field_validator("stiffness", "strength", "across_layers")
    @classmethod
    def _pressure(cls, value: Quantity | None) -> Quantity | None:
        if value is not None and (not value.is_compatible("MPa") or value.value <= 0):
            raise ValueError("needs a positive value in MPa or GPa")
        return value


class _Known(Model):
    stiffness: Quantity
    along: Quantity
    across: Quantity
    softens: Quantity | None = None
    source: str
    title: str


@functools.cache
def _known() -> dict[str, _Known]:
    raw = yaml.safe_load(_FILE.read_text(encoding="utf-8"))
    numbers = ("stiffness", "along", "across", "softens")
    return {
        name: _Known.model_validate({k: q(v) if k in numbers else v for k, v in entry.items()})
        for name, entry in raw.items()
    }


class Place(Model):
    """A place on the part's surface: the whole face at a point, or the whole hole."""

    point: LengthVec3 = Field(description="On the surface, in the coordinates of the part")
    around: Length | None = Field(
        default=None, description="Only the part of the face within this distance of the point"
    )


class PushIn(Place):
    force: Quantity = Field(description="In N. The weight of 1 kg is 9.81 N")
    direction: Vec3 | None = Field(
        default=None, description="In the part's coordinates. Default: straight into a flat face"
    )

    falls_from: Length | None = Field(
        default=None,
        description="Something with this weight falls onto the place from this height, instead of pushing "
        "slowly. Only with a single push",
    )

    @field_validator("falls_from")
    @classmethod
    def _height(cls, value: Quantity | None) -> Quantity | None:
        if value is not None and not 0 <= value.m_as("m") <= 10:
            raise ValueError("needs a height from 0 to 10 m")
        return value

    @field_validator("force")
    @classmethod
    def _force(cls, value: Quantity) -> Quantity:
        if not value.is_compatible("N") or value.value <= 0:
            raise ValueError("needs a force above 0, in N")
        return value


class TestStrengthIn(Model):
    part_id: Id
    title: str = ""
    held: Annotated[list[Place], Field(min_length=1, max_length=20)] = Field(
        description="Where the part is held still: screw holes, or the side that lies on something"
    )
    pushes: Annotated[list[PushIn], Field(min_length=1, max_length=20)]
    safety: Annotated[float, Field(ge=1, le=20)] = Field(
        default=2, description="It must hold this many times the load. 2 is a common start for a steady load"
    )
    max_bend: Length | None = Field(default=None, description="Fail if any place moves further than this")
    material: MaterialStrength | None = Field(
        default=None, description="Left out for pla, petg, abs, asa and nylon, which Forge knows"
    )
    build_direction: Vec3 | None = Field(
        default=None,
        description="Printed parts: the way that the layers grow, in the part's coordinates. Default: as in "
        "the position that Forge suggests for printing",
    )


class TestStrengthOut(Model):
    run: SimRun
    holds: float = Field(description="How many times the load it holds before it breaks or stays bent")
    breaks_at: Quantity = Field(description="All pushes together at that point")
    moved: Length = Field(description="How far the place that moves most does so, under the given load")
    blow: float | None = Field(
        default=None, description="Something falls: how many times its weight it pushes with for a moment"
    )
    weakest: LengthVec3 = Field(description="Where it gives way first")
    layers_part_first: bool = Field(description="The layers come apart before the plastic itself gives")
    advice: list[str]
    view: RelPath = Field(description="For the 3D view")


def _numbers(material: str, inp: TestStrengthIn) -> tuple[_Known, bool]:
    """The numbers to use, and whether the part has layers."""
    if own := inp.material:
        across = own.across_layers or own.strength
        known = _Known(
            stiffness=own.stiffness, along=own.strength, across=across, source=own.source, title=own.source
        )
        return known, own.across_layers is not None
    if material not in _known():
        raise ValidationFailed(
            f"Forge has no strength numbers for {material}. Give them in `material`, from a data sheet",
            {"known": sorted(_known())},
        )
    return _known()[material], True


def _regions(shape: Shape, place: Place, spacing: float) -> Region:
    point = np.array(place.point.m_as("mm"))
    around = (point, place.around.m_as("mm")) if place.around else None
    parts = [face_region(f, spacing, around).points for f in faces_at(shape, point)]
    return Region(np.concatenate(parts))


def _force(shape: Shape, push: PushIn) -> np.ndarray:
    if push.direction is not None:
        way = np.array(push.direction, dtype=float)
        if not np.linalg.norm(way):
            raise ValidationFailed("the direction of a push can't be 0, 0, 0")
    else:
        spot = surface_spot(shape, np.array(push.point.m_as("mm")))
        if spot.kind != "flat":
            raise ValidationFailed("give a direction for a push on a hole or a round face")
        way = -spot.normal
    return way / np.linalg.norm(way) * push.force.m_as("N")


def _fallen(slow: Bending, height: float) -> tuple[Bending, float]:
    """The same bending at the worst moment of a blow. Everything grows in the same proportion."""
    if slow.gave[0] <= 1e-9:
        raise ValidationFailed("the place that is hit doesn't give way at all; choose another place or way")
    times = blow(slow.gave[0], height)
    return replace(slow, moved=slow.moved * times, stress=slow.stress * times), times


def _packed(values: np.ndarray, kind: str) -> str:
    return base64.b64encode(values.astype(kind).tobytes()).decode()


@tool(
    name="cad_test_strength",
    title="Test strength",
    read_only=True,
    destructive=False,
    long_running=True,
)
def cad_test_strength(ctx: ToolContext, inp: TestStrengthIn) -> TestStrengthOut:
    """Hold one part still at some places, push on others, and calculate how far it bends, where the material
    is loaded the most, and how many times the load it holds. For printed parts it also looks whether the
    layers come apart, and in which position it would print stronger. With `falls_from`, the push is something
    that falls onto the part. Think first about the real use: what
    holds the part, what pushes on it, and how hard at worst. It's an estimate, and no evidence for a gate:
    never tell the user that a part is safe for people because of it. The user can do the same in the 3D
    view."""
    falls = inp.pushes[0].falls_from
    if len(inp.pushes) > 1 and any(p.falls_from for p in inp.pushes):
        raise ValidationFailed("test one thing that falls at a time, without other pushes")
    store = ctx.project
    part = store.load_part(inp.part_id)
    plan = store.load_print_plan()
    own = plan.parts.get(part.id)
    chosen = ((own and own.material) or plan.material) if is_printed(plan, part) else None
    material = (chosen.material if chosen else part.material or "pla").lower()
    numbers, layered = _numbers(material, inp)
    shape = part_shape(store, part.id)
    along, across = numbers.along.m_as("MPa"), numbers.across.m_as("MPa")
    elastic = Elastic(numbers.stiffness.m_as("MPa"), POISSON)
    title = inp.title or f"Strength of {part.name}"
    run = SimRun(
        id=f"strength-{uuid.uuid4().hex[:10]}",
        kind=SimKind.STRENGTH,
        title=title,
        inputs_hash=content_hash([part, inp, numbers]),
        status="running",
        parameters={"part_id": part.id, "material": material},
    )
    with recorded(ctx, run):
        mesh = print_mesh(shape)
        if mesh.open_edges:
            raise ValidationFailed("the surface of the part has gaps, so it can't be calculated")
        total = sum(p.force.m_as("N") for p in inp.pushes)

        def solve(elements: int, start: float, end: float) -> Bending:
            grid = grid_of(mesh, elements)
            spacing = float(grid.cell.min()) / 3

            def report(done: float) -> None:
                ctx.check_cancelled()
                ctx.progress(start + (end - start) * done, "bending the part", record=False)

            held = [_regions(shape, p, spacing) for p in inp.held]
            pushes = [Push(_regions(shape, p, spacing), _force(shape, p)) for p in inp.pushes]
            return bend(grid, held, pushes, elastic, report)

        rough = solve(ROUGH, 0, 0.2)
        fine = solve(FINE, 0.2, 0.9)
        times = None
        if falls is not None:
            height = falls.m_as("mm")
            rough, _ = _fallen(rough, height)
            fine, times = _fallen(fine, height)
            total *= times

        bed = None
        if plan.printer and layered:
            sides = [s.m_as("mm") for s in (plan.printer.bed_x, plan.printer.bed_y, plan.printer.height)]
            bed = (sides[0], sides[1], sides[2])
        steepest = chosen.max_overhang.m_as("deg") if chosen else 45
        positions = resting_positions(mesh, steepest, bed) if layered else []
        if inp.build_direction is not None:
            up = np.array(inp.build_direction, dtype=float)
            if not np.linalg.norm(up):
                raise ValidationFailed("the build direction can't be 0, 0, 0")
            up /= np.linalg.norm(up)
        else:
            up = -suggest(mesh, positions).down if positions else None

        plastic = CAUTION * fine.von_mises / along

        def used(way: np.ndarray | None) -> np.ndarray:
            """How much of what the material holds is used, at every node. It gives way at 1."""
            return plastic if way is None else np.maximum(plastic, CAUTION * fine.pull(way) / across)

        use = used(up)
        most, at = highest(use, fine.judged)
        holds = 1 / max(most, 1e-9)
        parts_first = up is not None and CAUTION * fine.pull(up)[at] / across > plastic[at]
        moved = float(np.linalg.norm(fine.moved, axis=1).max())
        spot = fine.nodes[at]
        advice = []
        if up is not None:
            better = [(1 / max(highest(used(p.down), fine.judged)[0], 1e-9), p) for p in positions]
            best, position = max(((h, p) for h, p in better if p.fits is not False), key=lambda b: b[0])
            if best > 1.25 * holds:
                advice.append(
                    f"Its layers are the weak point. Printed standing on its {side_name(position.down)}, it "
                    f"would hold {best / holds:.1f} times as much. That may need more support."
                )
        rough_most, _ = highest(CAUTION * rough.von_mises / along, rough.judged)
        fine_most, _ = highest(plastic, fine.judged)
        if fine_most > 1.3 * rough_most:
            advice.append(
                "The highest stress sits in a sharp inside corner, where the true value is hard to say. A "
                "rounding there makes the part stronger."
            )
        wall = thinnest_wall(mesh)
        if wall and wall.thickness < 0.8 * float(fine.grid.cell.max()):
            advice.append(
                f"Some walls are thinner ({wall.thickness:.2g} mm) than the pieces that it was cut into "
                f"({float(fine.grid.cell.max()):.2g} mm), so they are only roughly in the calculation."
            )
        if moved > 0.1 * float(mesh.size.max()):
            advice.append("It bends so far that the calculation, which is made for small bends, is off.")
        if times is not None:
            advice.append(
                f"For a moment it pushes with about {times:.2g} times its weight. A part that gives way "
                "more, or something soft on top, makes the blow weaker."
            )
        if holds < inp.safety:
            advice.append(
                "To make it stronger: thicker where it is red, a rib in the direction of the push, or a "
                "support closer to the push. Twice as thick holds about four times as much."
            )

        run.checks.append(
            SimCheck(
                name="Holds the load",
                expected=inp.safety,
                actual=round(holds, 2),
                passed=holds >= inp.safety,
                message=f"Must hold at least {inp.safety:g} times the load.",
            )
        )
        if inp.max_bend is not None:
            run.checks.append(
                SimCheck(
                    name="Bends little enough",
                    expected=inp.max_bend,
                    actual=q(round(moved, 3), "mm"),
                    passed=moved <= inp.max_bend.m_as("mm"),
                    message=f"May bend at most {inp.max_bend}.",
                )
            )
        run.assumptions = [
            f"{material}: stiffness {numbers.stiffness}, strength {numbers.along}"
            + (f", {numbers.across} between the layers" if layered else "")
            + f". From: {numbers.title}.",
            *([f"It goes soft at about {numbers.softens.m_as('degC'):.0f} °C."] if numbers.softens else []),
            *(n for n in NOTES if (layered or n is not SOLID) and (times is None or n is not SLOW)),
            *([FALL] if times is not None else []),
        ]
        ctx.progress(0.95, "drawing", record=False)
        points, triangles = surface_view(mesh, 1.5 * float(fine.grid.cell.max()))
        path = ctx.artifact_path("mechanical", "sim", f"{run.id}.json")
        write_text_atomic(
            path,
            json.dumps(
                {
                    "part_id": part.id,
                    "points": _packed(points, "<f4"),
                    "triangles": _packed(triangles, "<u4"),
                    "moved": _packed(at_points(fine, fine.moved, points), "<f4"),
                    "used": _packed(at_points(fine, use, points), "<f4"),
                    "safety": inp.safety,
                    "holds": round(holds, 3),
                    "most_moved": round(moved, 4),
                    "weakest": [round(float(v), 3) for v in spot],
                    "force": round(total, 3),
                    "blow": None if times is None else round(times, 2),
                    "layers": layered,
                    "layers_part_first": bool(parts_first),
                    "advice": advice,
                }
            ),
        )
        run.results_ref = store.relative(path)
    return TestStrengthOut(
        run=run,
        holds=round(holds, 3),
        breaks_at=q(round(total * holds, 2), "N"),
        moved=q(round(moved, 4), "mm"),
        weakest=mm_vector(np.round(spot, 2)),
        blow=None if times is None else round(times, 2),
        layers_part_first=bool(parts_first),
        advice=advice,
        view=run.results_ref,
    )
