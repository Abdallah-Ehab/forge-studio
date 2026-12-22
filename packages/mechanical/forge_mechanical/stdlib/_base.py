"""Generator registry and small sketch helpers."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Annotated, Any, cast

from build123d import Align, Axis, Box, Cylinder, Location, Part

Mm = Annotated[float, "mm"]
Deg = Annotated[float, "deg"]

XY_CENTRE = (Align.CENTER, Align.CENTER, Align.MIN)


@dataclass(frozen=True)
class Generator:
    name: str
    title: str
    category: str
    fn: Callable[..., Part]
    simplified: str = ""  # what the geometry leaves out
    default_material: str = "pla"

    @property
    def description(self) -> str:
        return " ".join((self.fn.__doc__ or "").split())


GENERATORS: dict[str, Generator] = {}


def generator[F: Callable[..., Any]](
    title: str, category: str, *, simplified: str = "", material: str = "pla"
) -> Callable[[F], F]:
    def register(fn: F) -> F:
        GENERATORS[fn.__name__] = Generator(fn.__name__, title, category, fn, simplified, material)
        return fn

    return register


def positive(**values: float) -> None:
    for name, value in values.items():
        if value <= 0:
            raise ValueError(f"{name} must be positive")


def solid(shape: Any) -> Part:
    """Wrap as a Part. build123d's operators are typed as returning any compound."""
    return cast(Part, Part() + shape)


def as_part(shape: Any) -> Part:
    """Normalise algebra results; a build that falls apart into several solids is a mistake."""
    solids = shape.solids()
    if len(solids) != 1:
        raise ValueError(f"these dimensions give {len(solids)} separate solids instead of one")
    return solid(solids[0])


def cyl(d: float, h: float, x: float = 0, y: float = 0, z: float = 0) -> Part:
    """Cylinder along +Z standing on (x, y, z)."""
    return solid(Cylinder(d / 2, h, align=XY_CENTRE).moved(Location((x, y, z))))


def cyl_y(d: float, h: float, x: float = 0, y: float = 0, z: float = 0) -> Part:
    """Cylinder along +Y starting at (x, y, z)."""
    return solid(Cylinder(d / 2, h, align=XY_CENTRE).rotate(Axis.X, -90).moved(Location((x, y, z))))


def slab(x: float, y: float, z: float, at: tuple[float, float, float] = (0, 0, 0)) -> Part:
    """Box centred in x and y, standing on `at`."""
    return solid(Box(x, y, z, align=XY_CENTRE).moved(Location(at)))


def corners(spacing: float) -> list[tuple[float, float]]:
    s = spacing / 2
    return [(-s, -s), (s, -s), (s, s), (-s, s)]
