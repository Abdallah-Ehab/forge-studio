"""Ready-made circuits with code, some with the 3D parts that they move, to start from without any AI. The
circuit arrives as the user's draft, and nothing is approved or proven by them."""

import functools
import shutil
from collections.abc import Iterable
from pathlib import Path
from typing import Any

import yaml
from forge_core.errors import NotFound
from forge_core.event_types import FirmwareChanged
from forge_core.files import write_text_atomic
from forge_core.schemas import Circuit, Id, Model, Net, Params, PinRef, Project, Ref, SchematicPosition
from forge_core.store import ProjectStore
from forge_core.units import q
from forge_electronics.circuit import add_component
from pydantic import BaseModel, Field

from forge_tools.bench import start_draft
from forge_tools.firmware import code_path
from forge_tools.mechanical import scripts_ahead
from forge_tools.registry import ToolContext, get_tool, tool

_FILE = Path(__file__).with_name("examples.yaml")
_CODE = Path(__file__).with_name("example_code")
_MACHINES = Path(__file__).with_name("example_machines")


class PartAt(Model):
    part: Id
    at: tuple[float, float]
    value: str | None = None
    set: dict[str, str] = Field(default_factory=dict)


class _Example(Model):
    id: Id
    title: str
    level: int = Field(ge=1, le=3)
    summary: str
    tips: list[str]
    parts: dict[Ref, PartAt] = Field(default_factory=dict, description="None for something to print")
    nets: dict[str, str] = Field(default_factory=dict)
    code: dict[Ref, str] = Field(default_factory=dict)
    code_from: dict[Ref, str] = Field(default_factory=dict, description="Files for longer sketches")
    machine_from: str | None = Field(default=None, description="File with the calls that build its 3D parts")
    things: list[dict[str, Any]] = Field(
        default_factory=list, description="Loose things beside the machine, for machine_things"
    )


@functools.cache
def _examples() -> dict[str, _Example]:
    raw = yaml.safe_load(_FILE.read_text(encoding="utf-8"))
    found = [_Example.model_validate(entry) for entry in raw]
    for e in found:
        e.code |= {ref: _CODE.joinpath(name).read_text(encoding="utf-8") for ref, name in e.code_from.items()}
    return {e.id: e for e in found}


def find_example(example_id: str) -> _Example:
    found = _examples().get(example_id)
    if found is None:
        raise NotFound(f"no example {example_id!r}", {"known": list(_examples())})
    return found


def build(parts: dict[Ref, PartAt], nets: dict[str, str]) -> Circuit:
    circuit = Circuit()
    for ref, p in parts.items():
        settings: Params = {name: q(v) for name, v in p.set.items()}
        item = add_component(circuit, p.part, ref, q(p.value) if p.value else None, settings)
        item.position = SchematicPosition(x=p.at[0], y=p.at[1])
    for name, text in nets.items():
        pins = [PinRef(ref=ref, pin=pin) for ref, _, pin in (end.partition(".") for end in text.split())]
        kind = "ground" if name == "GND" else "power" if name.endswith("V") else "signal"
        circuit.nets.append(Net(name=name, pins=pins, kind=kind))
    return Circuit.model_validate(circuit.model_dump())


def build_machine(ctx: ToolContext, example: _Example) -> None:
    """Make the 3D parts, joints and links of an example in its new project. The calls come from Forge's own
    file, never from the caller. That is why they may come before the gates: nobody designs anything here, and
    the same tools still wait for the user's approval when somebody wants to change the parts."""
    if example.machine_from is None:
        return
    calls: list[dict[str, Any]] = yaml.safe_load(
        _MACHINES.joinpath(example.machine_from).read_text(encoding="utf-8")
    )
    parts = [args for call in calls for name, args in call.items() if name == "cad_create_part"]
    with scripts_ahead(ctx, [p["script"] for p in parts if p.get("script") and not p.get("parameters")]):
        for call in calls:
            for name, args in call.items():
                ctx.check_cancelled()
                spec = get_tool(name)
                spec.fn(ctx, spec.input_model.model_validate(args))
    if example.things:
        spec = get_tool("machine_things")
        spec.fn(ctx, spec.input_model.model_validate({"things": example.things}))


class ExampleOut(Model):
    id: Id
    title: str
    level: int = Field(description="1 easy, 2 with code, 3 more advanced")
    summary: str
    has_code: bool
    has_machine: bool = Field(description="With 3D parts that the circuit moves")
    to_print: bool = Field(description="Only 3D parts, without a circuit")


class NoArgs(Model):
    """No arguments."""


class ExampleListOut(Model):
    examples: list[ExampleOut]


@tool(
    name="project_list_examples",
    title="List examples",
    read_only=True,
    destructive=False,
    requires_project=False,
    recorded=False,
)
def project_list_examples(ctx: ToolContext, inp: NoArgs) -> ExampleListOut:
    """List small ready-made circuits, some with Arduino code, and things to print, from which a new project
    can start. They are for learning and trying things out."""
    return ExampleListOut(
        examples=[
            ExampleOut(
                id=e.id,
                title=e.title,
                level=e.level,
                summary=e.summary,
                has_code=bool(e.code),
                has_machine=bool(e.parts) and e.machine_from is not None,
                to_print=not e.parts,
            )  # fmt: skip
            for e in _examples().values()
        ]
    )


class StartExampleIn(Model):
    example_id: Id
    name: str | None = Field(default=None, min_length=1, max_length=100, description="Of the new project")


class ExampleProjectOut(Model):
    project: Project


def _only_print(store: ProjectStore, project: Project) -> Iterable[tuple[str, BaseModel]]:
    """The page then shows no circuit. What the project really is, the user's approval still decides."""
    project.kind = "mechanical"
    return ()


@tool(
    name="project_start_example",
    title="Start from an example",
    read_only=False,
    destructive=False,
    requires_project=False,
)
def project_start_example(ctx: ToolContext, inp: StartExampleIn) -> ExampleProjectOut:
    """Create a new project from a ready-made example of project_list_examples. Its circuit is put in the
    user's draft and its code in the Code tab, so they can try and change it at once. If it has a machine, its
    3D parts and joints are there too, for machine_run and the live view. It approves nothing: to make a
    design of it, go through the stages as usual."""
    example = find_example(inp.example_id)
    tips = "\n".join(f"- {tip}" for tip in example.tips)
    store = ctx.workspace.create(
        inp.name or example.title, f"{example.summary}\n\nTry this:\n{tips}", ctx.actor,
        None if example.parts else _only_print,
    )  # fmt: skip
    ctx.bind_project(store)
    try:
        if example.parts:
            start_draft(ctx, build(example.parts, example.nets))
        for ref, code in example.code.items():
            store.artifact_path("firmware", ref, "x")  # makes the folder
            write_text_atomic(code_path(store, ref), code)
            ctx.emit("firmware.changed", FirmwareChanged(ref=ref, exists=True))
        build_machine(ctx, example)
    except BaseException:
        ctx.release_project()
        shutil.rmtree(store.root, ignore_errors=True)  # made a moment ago, and useless without its parts
        raise
    return ExampleProjectOut(project=store.load_project())
