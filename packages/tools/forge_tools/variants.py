"""Versions of a part: an agent offers them, and only the user picks one."""

import json
import time
import uuid
from typing import Annotated

from forge_core.errors import Conflict, ForgeError, GateLocked, NotFound, ValidationFailed
from forge_core.files import write_text_atomic
from forge_core.schemas import Id, Model, Params, Part, PartVariant, PartVariants, Stage, content_hash
from forge_core.store import ProjectStore
from forge_core.units import Duration, Mass
from forge_core.workflow import stage_window
from forge_mechanical.geometry import bounding_box
from pydantic import Field, field_validator

from forge_tools.dimensions import parts_lock
from forge_tools.mechanical import (
    PartSource,
    Source,
    UpdatePartIn,
    build_shape,
    changed_source,
    part_data,
    rebuild,
    refuse_piece,
    write_part_glb,
)
from forge_tools.registry import ToolContext, tool

MAX_WAIT_S = 300.0
_POLL_S = 0.5
_PROGRESS_S = 5.0


class _Saved(Model):
    """The newest offer for a part, in `mechanical/variants/<part id>.json`."""

    offer: PartVariants
    sources: dict[Id, PartSource]
    based_on: str = Field(description="Hash of the part when the versions were made")


def _path(store: ProjectStore, part_id: str):
    return store.artifact_path("mechanical", "variants", f"{part_id}.json")


def _load(store: ProjectStore, part_id: str) -> _Saved | None:
    path = _path(store, part_id)
    return _Saved.model_validate(json.loads(path.read_text())) if path.exists() else None


def _save(ctx: ToolContext, saved: _Saved) -> None:
    write_text_atomic(_path(ctx.project, saved.offer.part_id), saved.model_dump_json(indent=2) + "\n")
    ctx.emit("variants.changed", saved.offer)


def _hash(store: ProjectStore, part: Part) -> str:
    return content_hash(part_data(store, part))


class VariantIn(Model):
    id: Id
    title: str = Field(description="Short, in the user's words, such as 'Light' or 'Two screws'")
    summary: str = Field(default="", description="What is different, in one sentence")
    pros: list[str] = Field(default_factory=list, description="What speaks for it")
    cons: list[str] = Field(default_factory=list, description="What it costs")
    parameters: Params = Field(
        default_factory=dict, description="Merged into the part's own, unless the version has its own source"
    )
    generator: str | None = Field(default=None, description="Only for another shape than the part has now")
    script: Source = None
    material: str | None = None
    mass: Mass | None = None


class OfferIn(Model):
    part_id: Id
    question: str = Field(default="", description="What the user decides, such as 'How stiff should it be?'")
    variants: Annotated[list[VariantIn], Field(min_length=2, max_length=3)]
    recommended_id: Id | None = None


class VariantsOut(Model):
    offer: PartVariants | None = Field(description="Null if nothing was ever offered for this part")


@tool(
    name="cad_offer_variants",
    title="Offer versions of a part",
    read_only=False,
    destructive=False,
    stage=Stage.MECH_DESIGN,
    long_running=True,
)
def cad_offer_variants(ctx: ToolContext, inp: OfferIn) -> VariantsOut:
    """Offer the user two or three versions of an existing part, with what speaks for and against each. Every
    version is built first, so that the user can look at it in 3D and compare size and mass. The part itself
    changes only when the user picks one in the Forge UI. Replaces an earlier offer for the same part."""
    store = ctx.project
    part = store.load_part(inp.part_id)
    if part.component_id:
        raise ValidationFailed(f"{part.name} is a bought part, so it has no versions to make")
    refuse_piece(store, part)
    based_on = _hash(store, part)
    offer_id = f"offer-{uuid.uuid4().hex[:12]}"
    variants: list[PartVariant] = []
    sources: dict[str, PartSource] = {}
    if len({v.id for v in inp.variants}) != len(inp.variants):
        raise ValidationFailed("every version needs its own id")
    if inp.recommended_id not in {None, *(v.id for v in inp.variants)}:
        raise ValidationFailed("recommended_id names none of the versions")
    for number, v in enumerate(inp.variants):
        ctx.check_cancelled()
        ctx.progress(number / len(inp.variants), f"making {v.title}")
        if v.generator or v.script:
            source = PartSource(
                generator=v.generator,
                script=v.script,
                parameters=v.parameters,
                material=v.material or part.material,
                mass=v.mass,
                holes=part.holes,
                snaps=part.snaps,
                mirrored=part.mirrored,
                edges=part.edges,
                hollow=part.hollow,
            )
        else:
            change = UpdatePartIn(part_id=part.id, parameters=v.parameters, material=v.material, mass=v.mass)
            source = changed_source(store, part, change)
        try:
            built = build_shape(ctx, source)
        except ForgeError as exc:
            raise type(exc)(f"version {v.id!r} can't be made: {exc.message}", exc.details) from exc
        if built.source in sources.values():
            raise ValidationFailed(f"version {v.id!r} is the same as an earlier one")
        glb = store.artifact_path("mechanical", "variants", offer_id, f"{v.id}.glb")
        write_part_glb(built.shape, part.id, glb)
        sources[v.id] = built.source
        variants.append(
            PartVariant(
                id=v.id,
                title=v.title,
                summary=v.summary,
                pros=v.pros,
                cons=v.cons,
                parameters=built.source.parameters,
                material=built.source.material,
                mass=built.properties.mass,
                bounding_box=bounding_box(built.shape),
                glb=store.relative(glb),
            )
        )
    offer = PartVariants(
        id=offer_id,
        part_id=part.id,
        question=inp.question,
        variants=variants,
        recommended_id=inp.recommended_id,
    )
    with store.lock("variants"):
        _save(ctx, _Saved(offer=offer, sources=sources, based_on=based_on))
    return VariantsOut(offer=offer)


class GetVariantsIn(Model):
    part_id: Id
    timeout: Duration | None = Field(
        default=None, description="Wait this long for the user to pick, at most 5 min. Default: don't wait"
    )

    @field_validator("timeout")
    @classmethod
    def _range(cls, value: Duration | None) -> Duration | None:
        if value is not None and not 0 <= value.m_as("s") <= MAX_WAIT_S:
            raise ValueError("timeout must be between 0 and 5 min")
        return value


@tool(
    name="cad_get_variants",
    title="Get versions of a part",
    read_only=True,
    destructive=False,
    long_running=True,
)
def cad_get_variants(ctx: ToolContext, inp: GetVariantsIn) -> VariantsOut:
    """Return the newest offer for a part and what became of it: `open` while the user hasn't chosen, `picked`
    with `picked_id` once the part has been changed to that version, or `declined`, with the user's comment.
    With a `timeout` it waits for the user, and can be called again while the offer is still open. It can't
    pick."""
    store = ctx.project
    store.load_part(inp.part_id)
    limit = inp.timeout.m_as("s") if inp.timeout else 0.0
    start, next_report = time.monotonic(), 0.0
    while True:
        saved = _load(store, inp.part_id)
        elapsed = time.monotonic() - start
        if saved is None or saved.offer.status != "open" or elapsed >= limit:
            return VariantsOut(offer=saved.offer if saved else None)
        if elapsed >= next_report:
            ctx.progress(elapsed / limit, "waiting for the user to pick a version", record=False)
            next_report = elapsed + _PROGRESS_S
        ctx.sleep(min(_POLL_S, limit - elapsed))


class PickIn(Model):
    variant_id: Id | None = Field(description="Null for none of them")
    part_id: Id
    offer_id: Id
    comment: str | None = None
    replace_newer: bool = Field(
        default=False, description="Pick it even though the part has changed since it was offered"
    )


@tool(
    name="cad_pick_variant",
    title="Pick a version",
    read_only=False,
    destructive=True,
    any_stage=True,
    long_running=True,
)
def cad_pick_variant(ctx: ToolContext, inp: PickIn) -> VariantsOut:
    """Only for the user, in the Forge UI: agents are refused, and wait with cad_get_variants instead. Changes
    the part to one of the offered versions, or declines them all. It approves no gate."""
    if ctx.actor != "user":
        raise ValidationFailed(
            "only the user can pick a version, in the Forge UI; wait for it with cad_get_variants"
        )
    store = ctx.project
    with store.lock("variants"):
        saved = _load(store, inp.part_id)
        if saved is None:
            raise NotFound("no versions were offered for this part")
        offer = saved.offer
        if offer.id != inp.offer_id or offer.status != "open":
            raise Conflict("these versions were already decided on or replaced by newer ones")
        offer.comment = (inp.comment or "").strip() or None
        if inp.variant_id is None:
            offer.status = "declined"
            _save(ctx, saved)
            return VariantsOut(offer=offer)
        if inp.variant_id not in saved.sources:
            raise NotFound(f"no version {inp.variant_id!r}", {"known": sorted(saved.sources)})
        try:
            with stage_window(store, Stage.MECH_DESIGN, ctx.actor), store.lock("parts"):
                part = store.load_part(inp.part_id)
                if _hash(store, part) != saved.based_on and not inp.replace_newer:
                    raise Conflict(
                        f"{part.name} has changed since these versions were made. "
                        "Picking one undoes the newer changes.",
                        {"part_changed": True},
                    )
                # The holes of the joints as they are now, not as they were when the versions were made.
                source = saved.sources[inp.variant_id].model_copy(
                    update={
                        "edges": part.edges,
                        "hollow": part.hollow,
                        "holes": part.holes,
                        "snaps": part.snaps,
                    }
                )
                rebuild(ctx, part, source)
                offer.status, offer.picked_id = "picked", inp.variant_id
                _save(ctx, saved)
        except GateLocked as exc:
            lock = parts_lock(store)
            raise GateLocked(lock.reason if lock else exc.message, exc.details) from exc
    return VariantsOut(offer=offer)
