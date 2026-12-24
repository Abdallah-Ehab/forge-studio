"""Breadboard plans from the user's circuit: where each leg and each wire goes, hole by hole.

A plan follows the circuit that the user sees, which is their draft or the design. Making one changes neither,
so it may happen in any stage, and it is never evidence for a gate.
"""

import html
import json
from pathlib import Path
from typing import Literal

from forge_core.errors import NotFound, ValidationFailed
from forge_core.event_types import BreadboardChanged
from forge_core.files import write_text_atomic
from forge_core.schemas import Circuit, Model, RelPath
from forge_core.store import ProjectStore
from forge_electronics.board import SAFE_SOURCE, SAFE_VOLTS, fingerprint
from forge_electronics.breadboard import (
    AMPS_SOURCE,
    BANDS_SOURCE,
    BOARD_SOURCE,
    BoardSize,
    BreadboardPlan,
)
from forge_electronics.breadboard_check import BreadboardReport, compare
from forge_electronics.breadboard_draw import draw
from forge_electronics.breadboard_place import NoRoom
from forge_electronics.breadboard_steps import board_name, make_plan, part_sources, too_dangerous
from forge_electronics.sketch import differences
from pydantic import Field

from forge_tools.bench import shown_circuit
from forge_tools.pages import BOX, document
from forge_tools.registry import ToolContext, tool

MAX_PARTS = 60
NOT_CHECKED = [
    "Forge compares the plan with your circuit, not what you build. Compare every wire once more before you "
    "switch on.",
    "Contacts of a breadboard can be loose, and long wires pick up noise. If something works only sometimes, "
    "press the wires in first.",
    "Sizes of generic parts, such as capacitors and buttons, are typical ones. Yours may differ.",
]
SOURCES = [BOARD_SOURCE, AMPS_SOURCE, BANDS_SOURCE]


class Saved(Model):
    """Saved in `electronics/breadboard.json`."""

    circuit: Circuit = Field(description="The circuit it was made from")
    plan: BreadboardPlan


class BreadboardOut(Model):
    exists: bool
    from_draft: bool = Field(default=False, description="It follows the user's draft, not the design")
    stale: bool = Field(default=False, description="The circuit has changed since; call breadboard_make")
    changes: list[str] = Field(default_factory=list, description="What changed in the circuit since")
    board: str = Field(default="", description="What to buy, in words")
    plan: BreadboardPlan | None = None
    check: BreadboardReport | None = Field(
        default=None, description="The plan compared with the circuit, by the strips of a real breadboard"
    )
    not_checked: list[str] = Field(default_factory=lambda: list(NOT_CHECKED))
    sources: list[str] = Field(default_factory=lambda: list(SOURCES))
    drawing: str | None = Field(default=None, description="SVG from above; only with `drawing`")


def _path(store: ProjectStore) -> Path:
    return store.artifact_path("electronics", "breadboard.json")


def load_breadboard(store: ProjectStore) -> Saved | None:
    try:
        return Saved.model_validate(json.loads(_path(store).read_text()))
    except FileNotFoundError:
        return None
    except ValueError as exc:
        raise ValidationFailed(
            "the breadboard plan can't be read: it is damaged, or a newer version of Forge saved it. "
            "breadboard_make makes a new one"
        ) from exc


def breadboard_for(store: ProjectStore, circuit: Circuit) -> Saved | None:
    """The project's plan, if it belongs to exactly this circuit and is right."""
    try:
        saved = load_breadboard(store)
    except ValidationFailed:
        return None
    if saved is None or fingerprint(saved.circuit) != fingerprint(circuit):
        return None
    return saved if compare(saved.plan, circuit).ok else None


def _describe(store: ProjectStore, saved: Saved | None, drawing: bool) -> BreadboardOut:
    shown = shown_circuit(store)
    from_draft = fingerprint(shown) != fingerprint(store.load_circuit())
    if saved is None:
        return BreadboardOut(exists=False, from_draft=from_draft)
    stale = fingerprint(shown) != fingerprint(saved.circuit)
    return BreadboardOut(
        exists=True,
        from_draft=from_draft,
        stale=stale,
        changes=differences(saved.circuit, shown) or ["The supplies have changed."] if stale else [],
        board=board_name(saved.plan),
        plan=saved.plan,
        check=compare(saved.plan, saved.circuit),
        sources=[*SOURCES, *part_sources(saved.plan)],
        drawing=draw(saved.plan) if drawing else None,
    )


class BreadboardMakeIn(Model):
    size: BoardSize | Literal["auto"] = Field(
        default="auto",
        description="half: 400 holes. full: 830 holes, one or two boards. auto: the smallest that is enough",
    )
    drawing: bool = Field(default=False, description="Also return the drawing as SVG, for a page")


@tool(
    name="breadboard_make", title="Plan the breadboard", read_only=True, destructive=False, long_running=True
)
def breadboard_make(ctx: ToolContext, inp: BreadboardMakeIn) -> BreadboardOut:
    """Plan how to build the circuit on a solderless breadboard, hole by hole, for the circuit that the user
    sees: their draft or the design. `plan.steps` tells a beginner in the order of building where each leg and
    each wire goes, such as `e12` or `+ rail`, with the power last. Parts that don't fit, such as motors,
    supplies and an Arduino Uno, stay beside it and get wires (`plan.beside`). The plan is compared with the
    circuit by the strips of a real breadboard before it is saved. Read `plan.warnings` to the user: too much
    current, too much voltage, chips that need an adapter. It refuses more than 60 V and mains. A plan is no
    evidence for a gate and doesn't change the circuit. The user sees it in the Circuit tab, under
    Breadboard."""
    store = ctx.project
    circuit = shown_circuit(store)
    if not circuit.components:
        raise ValidationFailed("there is no circuit yet to plan a breadboard for")
    if found := too_dangerous(circuit):
        raise ValidationFailed(
            f"Forge plans no breadboard for mains or more than {SAFE_VOLTS:g} V, because that can kill. Use "
            "a finished supply with a low voltage",
            {"problems": found, "source": SAFE_SOURCE},
        )
    if len(circuit.components) > MAX_PARTS:
        raise ValidationFailed(
            f"Forge plans breadboards with {MAX_PARTS} parts at most. Build and test one half of the circuit "
            "first, or make a circuit board"
        )
    ctx.progress(0.1, "finding places for the parts")
    size = None if inp.size == "auto" else inp.size
    try:
        plan = make_plan(circuit, size, ctx.check_cancelled)
    except NoRoom:
        many = "a breadboard with 400 holes" if size == "half" else "two breadboards with 830 holes"
        raise ValidationFailed(
            f"the circuit doesn't fit on {many}. "
            + ("Leave the size to Forge" if size == "half" else "Build one half of it first, or make a board")
        ) from None
    if not plan.parts:
        raise ValidationFailed(
            "no part of this circuit goes on a breadboard, so connect the parts directly",
            {"parts": [f"{b.ref}: {b.why}" for b in plan.beside]},
        )
    report = compare(plan, circuit)
    if not report.ok:  # a mistake in Forge: say so instead of showing it
        problems = [*report.mistakes, *report.shorts, *report.missing]
        raise ValidationFailed(
            "Forge made a plan that doesn't match the circuit, so it isn't shown. That is a mistake in "
            "Forge. Try another size",
            {"problems": problems},
        )
    saved = Saved(circuit=circuit.model_copy(deep=True), plan=plan)
    with store.lock("breadboard"):
        write_text_atomic(_path(store), saved.model_dump_json() + "\n")
    ctx.emit("breadboard.changed", BreadboardChanged(what="made"))
    return _describe(store, saved, inp.drawing)


class BreadboardGetIn(Model):
    drawing: bool = Field(default=False, description="Also return the drawing as SVG, for a page")


@tool(name="breadboard_get", title="Read breadboard plan", read_only=True, destructive=False, recorded=False)
def breadboard_get(ctx: ToolContext, inp: BreadboardGetIn) -> BreadboardOut:
    """Read the breadboard plan: the steps with the hole of every leg and wire, what stays beside the board,
    warnings, whether the plan still matches the circuit (`check`), and whether the circuit has changed since
    (`stale`)."""
    return _describe(ctx.project, load_breadboard(ctx.project), inp.drawing)


# --- To print -------------------------------------------------------------------------------------


def section(plan: BreadboardPlan) -> str:
    """The drawing and the steps, as a part of a page."""
    e = html.escape
    warnings = "".join(f'<p class="note">{e(w)}</p>' for w in plan.warnings)
    notes = "".join(f"<li>{e(n)}</li>" for n in plan.notes)
    beside = "".join(
        f"<li><b>{e(b.ref)}</b> {e(b.name)}. {e(b.why)} {e(b.how)}</li>" for b in plan.beside if b.pins
    )
    rows = []
    for n, step in enumerate(plan.steps, 1):
        dot = ""
        if step.wire is not None:
            dot = f'<span class="dot" style="background:{plan.wires[step.wire].color}"></span>'
        text = "<br>".join(e(t) for t in step.text)
        rows.append(f"<tr><td>{BOX}</td><td>{n}</td><td><b>{dot}{e(step.title)}</b><br>{text}</td></tr>")
    return (
        f"<p>You need {e(board_name(plan))} and {len(plan.wires)} jumper wires.</p>{warnings}{draw(plan)}"
        f"<ul>{notes}</ul>"
        + (f"<p>These parts stay beside the breadboard:</p><ul>{beside}</ul>" if beside else "")
        + f"<table>{''.join(rows)}</table>"
    )


def breadboard_page(title: str, plan: BreadboardPlan) -> str:
    last = "".join(f"<li>{html.escape(t)}</li>" for t in NOT_CHECKED)
    head = f"<h1>{html.escape(title)}: breadboard</h1>"
    end = f"<h2>Before you switch on</h2><ul>{last}</ul>"
    return document(f"{title}: breadboard", f"{head}{section(plan)}{end}")


class NoArgs(Model):
    """No arguments."""


class BreadboardPrintOut(Model):
    path: RelPath = Field(description="An HTML page with the drawing and all steps, to print")


@tool(
    name="breadboard_print",
    title="Breadboard plan to print",
    read_only=True,
    destructive=False,
    recorded=False,
)
def breadboard_print(ctx: ToolContext, inp: NoArgs) -> BreadboardPrintOut:
    """Write the breadboard plan as one page to print: the drawing from above and every step with a box to
    tick. Refused while the plan doesn't match the circuit."""
    store = ctx.project
    saved = load_breadboard(store)
    if saved is None:
        raise NotFound("there is no breadboard plan yet; make one with breadboard_make")
    if fingerprint(saved.circuit) != fingerprint(shown_circuit(store)):
        raise ValidationFailed("the circuit has changed since the plan was made; call breadboard_make first")
    if not compare(saved.plan, saved.circuit).ok:
        raise ValidationFailed("the plan doesn't match its circuit; call breadboard_make to make a new one")
    target = ctx.artifact_path("outputs", f"{store.id}-breadboard.html")
    write_text_atomic(target, breadboard_page(store.load_project().name, saved.plan))
    return BreadboardPrintOut(path=store.relative(target))
