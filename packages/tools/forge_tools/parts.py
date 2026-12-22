"""Parts library tools."""

from typing import Annotated, Literal

from forge_core.schemas import Component, ComponentCategory, Id, Model, Params
from forge_parts import ParamConstraint, get_part, search_parts
from pydantic import Field

from forge_tools.registry import ToolContext, tool


class PartsSearchIn(Model):
    query: str = Field(default="", description="Words that must all appear, e.g. `stepper driver`")
    category: ComponentCategory | None = None
    constraints: list[ParamConstraint] = Field(
        default_factory=list, description="Limits on parameters; parts without the parameter don't match"
    )
    verified_only: bool = False
    limit: Annotated[int, Field(ge=1, le=100)] = 20


class PartSummary(Model):
    id: Id
    category: ComponentCategory
    name: str
    description: str
    params: Params
    verification: Literal["verified", "unverified"]
    can_simulate: bool = Field(description="Has a simulation model; some still need params to be set")


class PartsSearchOut(Model):
    parts: list[PartSummary]
    total: int = Field(description="Number of matches, including those over the limit")


def summarize(part: Component) -> PartSummary:
    return PartSummary(
        id=part.id,
        category=part.category,
        name=part.name,
        description=part.description,
        params=part.params,
        verification=part.verification,
        can_simulate=part.spice is not None or part.category is ComponentCategory.CONNECTOR,
    )


@tool(
    name="parts_search",
    title="Search parts library",
    read_only=True,
    destructive=False,
    requires_project=False,
)
def parts_search(ctx: ToolContext, inp: PartsSearchIn) -> PartsSearchOut:
    """Search the local parts library by words, category and parameter limits, for example stepper motors
    with a holding torque of at least 0.4 N*m. Returns ids, key parameters and whether the data was checked
    against a datasheet, verified parts first. It doesn't search online shops or check stock."""
    found = search_parts(inp.query, inp.category, inp.constraints, inp.verified_only)
    return PartsSearchOut(parts=[summarize(p) for p in found[: inp.limit]], total=len(found))


class PartsGetIn(Model):
    part_id: Id = Field(description="Id from parts_search")


class PartsGetOut(Model):
    part: Component


@tool(name="parts_get", title="Get part details", read_only=True, destructive=False, requires_project=False)
def parts_get(ctx: ToolContext, inp: PartsGetIn) -> PartsGetOut:
    """Get one part from the library: all parameters with units, pins, simulation model, datasheet and source
    links, price if known, and notes on assumptions and limits."""
    return PartsGetOut(part=get_part(inp.part_id))
