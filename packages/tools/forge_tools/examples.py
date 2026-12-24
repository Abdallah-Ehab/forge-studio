"""Ready-made circuits with code, to start from without any AI. They arrive as the user's draft, so nothing is
approved or proven by them."""

import functools
from pathlib import Path

import yaml
from forge_core.errors import NotFound
from forge_core.event_types import FirmwareChanged
from forge_core.files import write_text_atomic
from forge_core.schemas import Circuit, Id, Model, Net, Params, PinRef, Project, Ref, SchematicPosition
from forge_core.units import q
from forge_electronics.circuit import add_component
from pydantic import Field

from forge_tools.bench import start_draft
from forge_tools.firmware import code_path
from forge_tools.registry import ToolContext, tool

_FILE = Path(__file__).with_name("examples.yaml")
_CODE = Path(__file__).with_name("example_code")


class _Part(Model):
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
    parts: dict[Ref, _Part]
    nets: dict[str, str]
    code: dict[Ref, str] = Field(default_factory=dict)
    code_from: dict[Ref, str] = Field(default_factory=dict, description="Files for longer sketches")


@functools.cache
def _examples() -> dict[str, _Example]:
    raw = yaml.safe_load(_FILE.read_text(encoding="utf-8"))
    found = [_Example.model_validate(entry) for entry in raw]
    for e in found:
        e.code |= {ref: _CODE.joinpath(name).read_text(encoding="utf-8") for ref, name in e.code_from.items()}
    return {e.id: e for e in found}


def build(example: _Example) -> Circuit:
    circuit = Circuit()
    for ref, p in example.parts.items():
        settings: Params = {name: q(v) for name, v in p.set.items()}
        item = add_component(circuit, p.part, ref, q(p.value) if p.value else None, settings)
        item.position = SchematicPosition(x=p.at[0], y=p.at[1])
    for name, text in example.nets.items():
        pins = [PinRef(ref=ref, pin=pin) for ref, _, pin in (end.partition(".") for end in text.split())]
        kind = "ground" if name == "GND" else "power" if name.endswith("V") else "signal"
        circuit.nets.append(Net(name=name, pins=pins, kind=kind))
    return Circuit.model_validate(circuit.model_dump())


class ExampleOut(Model):
    id: Id
    title: str
    level: int = Field(description="1 easy, 2 with code, 3 with motors")
    summary: str
    has_code: bool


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
    """List small ready-made circuits, some with Arduino code, from which a new project can start. They
    are for learning and trying things out."""
    return ExampleListOut(
        examples=[
            ExampleOut(id=e.id, title=e.title, level=e.level, summary=e.summary, has_code=bool(e.code))
            for e in _examples().values()
        ]
    )


class StartExampleIn(Model):
    example_id: Id
    name: str | None = Field(default=None, min_length=1, max_length=100, description="Of the new project")


class ExampleProjectOut(Model):
    project: Project


@tool(
    name="project_start_example",
    title="Start from an example",
    read_only=False,
    destructive=False,
    requires_project=False,
)
def project_start_example(ctx: ToolContext, inp: StartExampleIn) -> ExampleProjectOut:
    """Create a new project from a ready-made example of project_list_examples. Its circuit is put in the
    user's draft and its code in the Code tab, so they can try and change it at once. It approves nothing: to
    make a design of it, go through the stages as usual."""
    example = _examples().get(inp.example_id)
    if example is None:
        raise NotFound(f"no example {inp.example_id!r}", {"known": list(_examples())})
    tips = "\n".join(f"- {tip}" for tip in example.tips)
    store = ctx.workspace.create(
        inp.name or example.title, f"{example.summary}\n\nTry this:\n{tips}", ctx.actor
    )
    ctx.bind_project(store)
    start_draft(ctx, build(example))
    for ref, code in example.code.items():
        store.artifact_path("firmware", ref, "x")  # makes the folder
        write_text_atomic(code_path(store, ref), code)
        ctx.emit("firmware.changed", FirmwareChanged(ref=ref, exists=True))
    return ExampleProjectOut(project=store.load_project())
