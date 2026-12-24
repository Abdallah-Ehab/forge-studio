"""Parts library tools."""

from typing import Annotated, Literal, Self

from forge_core.errors import Conflict, ValidationFailed
from forge_core.schemas import Component, ComponentCategory, Gate, Id, Model, Params, Pin, PinId
from forge_core.units import Current, Voltage
from forge_parts import ParamConstraint, get_part, other_words, search_parts
from forge_parts.own import MODULE, base_of, is_own, like, module, remove_own, save_own
from pydantic import Field, model_validator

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
    words: str = Field(description="Other words that people use for it")
    params: Params
    verification: Literal["verified", "unverified"]
    own: bool = Field(description="Added by the user, for their own projects")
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
        words=other_words(part.id),
        params=part.params,
        verification=part.verification,
        own=is_own(part.id),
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
    with a holding torque of at least 0.4 N*m. Everyday words work too, such as `light sensor` or `beeper`.
    Returns ids, key parameters and whether the data was checked against a datasheet, verified parts first. It
    doesn't search online shops or check stock."""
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


# --- The user's own parts -------------------------------------------------------------------------

_SOURCES, _NO_SOURCE = "Its numbers come from: ", "nobody said where"
PinKind = Literal["power_in", "power_out", "ground", "input", "output", "bidirectional", "passive"]


class OwnPin(Model):
    id: PinId = Field(description="As printed on the part, such as VCC")
    kind: PinKind = "bidirectional"


class OwnModule(Model):
    """A board or chip that Forge doesn't know."""

    category: Literal["sensor", "driver", "display", "power", "switch", "connector"] = "sensor"
    pins: Annotated[list[OwnPin], Field(min_length=2, max_length=60)] = Field(
        description="In the order in which they lie on the part. One is power_in and one is ground"
    )
    supply_voltage_min: Voltage
    supply_voltage_max: Voltage
    supply_current: Current = Field(description="What it draws at most")
    description: str = Field(default="", max_length=300)


def _not_approved(ctx: ToolContext, part_id: str) -> None:
    """Refuse to change a part under an approved circuit, because the user approved it with these numbers."""
    used = []
    for project in ctx.workspace.list():
        if Gate.G2 in project.approved_gates:
            circuit = ctx.workspace.open(project.id).load_circuit()
            if any(c.component_id == part_id for c in circuit.components):
                used.append(project.name)
    if used:
        raise Conflict(
            f"this part is in the approved circuit of {', '.join(used)}. Save it under another name, or let "
            "the user reopen that circuit first"
        )


class SaveOwnIn(Model):
    name: Annotated[str, Field(min_length=1, max_length=60, pattern=r"^[^\n\r]+$")]
    like: Id | None = Field(default=None, description="A part of the library that works the same way")
    params: Params = Field(
        default_factory=dict, description="With `like`: the numbers that differ, by the names of that part"
    )
    module: OwnModule | None = Field(default=None, description="For a part that no other one is like")
    sources: list[Annotated[str, Field(min_length=3, max_length=500)]] = Field(
        default_factory=list,
        description="Where the numbers come from: a datasheet, or 'measured by the user'",
    )
    replace: bool = Field(default=False, description="Change the own part that already has this name")

    @model_validator(mode="after")
    def _one_way(self) -> Self:
        if (self.like is None) == (self.module is None):
            raise ValueError("give either `like` or `module`")
        if self.module and self.params:
            raise ValueError("`params` go with `like`")
        return self


def make_own(inp: SaveOwnIn) -> Component:
    """The part that these numbers describe. It isn't saved."""
    if inp.like:
        base = get_part(inp.like)
        if base.category in (ComponentCategory.MCU, ComponentCategory.MECHANICAL):
            raise ValidationFailed(f"an own part can't be like {base.name}")
        part = like(base, inp.name, inp.params)
    else:
        m = inp.module
        assert m is not None
        if (
            not 0 <= m.supply_voltage_min.m_as("V") <= m.supply_voltage_max.m_as("V")
            or m.supply_current.value < 0
        ):
            raise ValidationFailed(
                "the lowest supply voltage can't be above the highest, nor a value below 0"
            )
        numbers: Params = {
            "supply_voltage_min": m.supply_voltage_min,
            "supply_voltage_max": m.supply_voltage_max,
            "supply_current": m.supply_current,
        }
        pins = [Pin(id=p.id, kind=p.kind) for p in m.pins]
        part = module(inp.name, ComponentCategory(m.category), pins, numbers, m.description)
    part.verification = "unverified"
    part.manufacturer = part.mpn = part.datasheet_url = part.price = None
    part.suppliers = []
    part.source_urls = [s for s in inp.sources if s.startswith(("http://", "https://"))]
    told = [s for s in inp.sources if s not in part.source_urls]
    part.notes.append(f"{_SOURCES}{'; '.join(told + part.source_urls) or _NO_SOURCE}.")
    return part


def described(part: Component) -> SaveOwnIn:
    """What to give `make_own` for such a part. Raises NotFound if this library lacks the part it is like."""
    note = next((n for n in reversed(part.notes) if n.startswith(_SOURCES)), f"{_SOURCES}{_NO_SOURCE}.")
    told = note.removeprefix(_SOURCES).removesuffix(".").removesuffix("; ".join(part.source_urls))
    told = told.removesuffix("; ")
    sources = [told[:500], *part.source_urls] if told and told != _NO_SOURCE else part.source_urls
    if base_of(part.id) != base_of(MODULE):
        base = get_part(base_of(part.id))
        params = {k: v for k, v in part.params.items() if k in base.params and v != base.params[k]}
        return SaveOwnIn(name=part.name, like=base.id, params=params, sources=sources)
    numbers = {k: part.params[k] for k in ("supply_voltage_min", "supply_voltage_max", "supply_current")}
    pins = [{"id": p.id, "kind": p.kind} for p in part.pins]
    about = {"category": part.category, "pins": pins, "description": part.description[:300], **numbers}
    return SaveOwnIn(name=part.name, module=OwnModule.model_validate(about), sources=sources)


@tool(
    name="parts_save_own",
    title="Save an own part",
    read_only=False,
    destructive=True,
    requires_project=False,
)
def parts_save_own(ctx: ToolContext, inp: SaveOwnIn) -> PartsGetOut:
    """Add a part that the library lacks to the user's own parts, for all their projects. If a library part
    works the same way, name it in `like` and give the numbers that differ, such as another motor's voltage
    and stall current, or another LED's forward voltage. Otherwise describe it as a `module`: Forge then only
    knows its pins and what it draws, says so, and gives it a labelled pin header on a circuit board. Take
    the numbers from a datasheet and name it in `sources`; never guess them. The part stays unverified."""
    part = make_own(inp)
    if inp.replace:
        _not_approved(ctx, part.id)
    return PartsGetOut(part=save_own(part, inp.replace))


class RemoveOwnIn(Model):
    part_id: Id


class RemoveOwnOut(Model):
    removed: Id


@tool(
    name="parts_remove_own",
    title="Remove an own part",
    read_only=False,
    destructive=True,
    requires_project=False,
)
def parts_remove_own(ctx: ToolContext, inp: RemoveOwnIn) -> RemoveOwnOut:
    """Remove one of the user's own parts. Circuits that use it can't be simulated any more until it is added
    again under the same name, so ask first. Library parts can't be removed."""
    _not_approved(ctx, inp.part_id)
    remove_own(inp.part_id)
    return RemoveOwnOut(removed=inp.part_id)
