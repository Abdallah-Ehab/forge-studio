"""A guide for building the design with one's own hands: what to buy and print, the wiring, and the assembly
step by step with pictures. It needs no AI: the app has a tab for it."""

import base64
import html
import os
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Literal

from forge_core.errors import NotFound, ValidationFailed
from forge_core.files import write_bytes_atomic, write_text_atomic
from forge_core.schemas import Circuit, Gate, Model, Part, Ref, RelPath, content_hash
from forge_core.store import ProjectStore
from forge_core.units import Quantity
from forge_core.workflow import has_gate
from forge_electronics.bench import keep_controls
from forge_electronics.breadboard import HOLES, BreadboardPlan
from forge_mechanical.assembly import pose
from forge_mechanical.fastening import Fastening
from forge_mechanical.steps import Pictures, Step, build_steps
from forge_parts import get_part
from pydantic import Field

from forge_tools.bench import shown_circuit
from forge_tools.breadboards import breadboard_for, section
from forge_tools.electronics import is_current
from forge_tools.fastenings import load_fastenings
from forge_tools.firmware import BOARDS, sketches
from forge_tools.mechanical import assembly_parts, mechanical_design_hash, part_shape
from forge_tools.pages import BOX, document
from forge_tools.printing import check_prints, current_parts, is_printed, quantities
from forge_tools.registry import ToolContext, tool

FOLDER = ("outputs", "guide")
MAX_PICTURES = 60
_COLORS = ("yellow", "green", "blue", "white", "purple", "grey", "brown")
_CLOSING = {
    "screw_in_plastic": "Turn {n} straight into the plastic. Stop as soon as it's tight, or the thread "
    "breaks out.",
    "screw_and_insert": "Press the inserts into their holes with a hot soldering iron and let them cool. "
    "Then turn in {n}.",
    "screw_and_nut": "Put {n} through and tighten the nuts on the other side.",
    "rivet": "Put {n} in the holes and pull them tight with a rivet tool.",
    "snap_fit": "Push the hooks into their slots until they click. To open it, press the noses back in "
    "through the slots.",
    "glue": "Glue these surfaces together. Clean them first, and keep them still until the glue is dry.",
}


class Need(Model):
    name: str
    quantity: int
    detail: str = ""
    link: str | None = None
    unverified: bool = False


class WireEnd(Model):
    ref: Ref
    part: str
    pin: str
    note: str = Field(default="", description="How to recognise the pin")


class Wire(Model):
    net: str
    color: str
    a: WireEnd
    b: WireEnd


class GuideStep(Model):
    title: str
    text: list[str]
    picture: RelPath | None = None


class CodeStep(Model):
    ref: Ref
    board: str
    path: RelPath


class Verdict(Model):
    requirement: str
    text: str
    state: Literal["passed", "failed", "not_checked"]


class Guide(Model):
    title: str
    description: str
    final: bool = Field(description="False for a draft, and while the design still waits for an approval")
    buy: list[Need]
    print: list[Need]
    wires: list[Wire]
    breadboard: BreadboardPlan | None = Field(
        default=None, description="Hole by hole, instead of `wires`, if a plan was made for this circuit"
    )
    steps: list[GuideStep]
    code: list[CodeStep]
    first_test: list[str]
    verdicts: list[Verdict]
    file: RelPath = Field(description="The whole guide as one page, to print or to open without Forge")


class NoArgs(Model):
    """No arguments."""


def _plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


# --- What is needed -------------------------------------------------------------------------------


def _needs(store: ProjectStore, circuit: Circuit, parts: list[Part]) -> tuple[list[Need], list[Need]]:
    buy: list[Need] = []

    def component(component_id: str, quantity: int, detail: str, name: str) -> Need:
        try:
            c = get_part(component_id)
        except NotFound:
            return Need(name=name, quantity=quantity, detail=detail, unverified=True)
        link = c.datasheet_url or next(iter(c.source_urls), None)
        return Need(
            name=c.name,
            quantity=quantity,
            detail=detail,
            link=link,
            unverified=c.verification == "unverified",
        )

    groups: dict[tuple[str, str], list[str]] = {}
    for item in circuit.components:
        value = f"{item.value.value:g} {item.value.unit}" if isinstance(item.value, Quantity) else ""
        groups.setdefault((item.component_id, value), []).append(item.ref)
    for (component_id, value), refs in groups.items():
        detail = " ".join(x for x in (value, f"({', '.join(refs)})") if x)
        buy.append(component(component_id, len(refs), detail, component_id))
    counts, plan = quantities(store, parts), store.load_print_plan()
    known = {item.component_id for item in circuit.components}
    for part in parts:
        n = counts[part.id]
        if not n or is_printed(plan, part) or (part.component_id and part.component_id in known):
            continue
        if part.component_id:
            buy.append(component(part.component_id, n, "", part.name))
        else:
            buy.append(Need(name=part.name, quantity=n, detail=part.material or ""))
    made: list[Need] = []
    printed = [p.id for p in parts if counts[p.id] and is_printed(plan, p)]
    for p in check_prints(store, printed, walls=False).parts if printed else []:
        how = [p.material.name if p.material else "", p.orientation.text if p.orientation else ""]
        problems = [c.text for c in p.checks if c.status == "problem"]
        made.append(
            Need(name=p.name, quantity=p.quantity, detail=" ".join(x for x in [*how, *problems] if x))
        )
    return buy, made


# --- Wires ----------------------------------------------------------------------------------------


def _end(circuit: Circuit, ref: str, pin: str) -> WireEnd:
    item = next(c for c in circuit.components if c.ref == ref)
    try:
        name = get_part(item.component_id).name
    except NotFound:
        name = item.component_id
    note = ""
    if {p.id for p in item.pins} == {"A", "K"}:
        if "LED" in name.upper().split() or "led" in item.component_id.split("-"):
            note = "the long leg" if pin == "A" else "the short leg, on the flat side"
        else:
            note = "the side with the stripe" if pin == "K" else "the side without the stripe"
    return WireEnd(ref=ref, part=name, pin=pin, note=note)


def wires(circuit: Circuit) -> list[Wire]:
    """Each connection as single wires. Ground comes first and power last, so that nothing is live by accident
    while someone still works on it."""
    size = {c.ref: len(c.pins) for c in circuit.components}
    kinds = {"ground": 0, "signal": 1, "power": 2}
    rails = {r.net for r in circuit.rails}
    out: list[Wire] = []
    signals = 0
    for net in sorted(circuit.nets, key=lambda n: 2 if n.name in rails else kinds[n.kind]):
        if len(net.pins) < 2:
            continue
        if net.kind == "ground":
            color = "black"
        elif net.kind == "power" or net.name in rails:
            color = "red"
        else:
            color = _COLORS[signals % len(_COLORS)]
            signals += 1
        # From the part with the most pins, usually the board that everything leads to.
        hub, *rest = sorted(net.pins, key=lambda p: -size[p.ref])
        out += [
            Wire(net=net.name, color=color, a=_end(circuit, hub.ref, hub.pin), b=_end(circuit, p.ref, p.pin))
            for p in rest
        ]
    return out


# --- Assembly -------------------------------------------------------------------------------------


def _step_text(
    step: Step, names: dict[str, str], fastenings: dict[str, Fastening], kinds: dict[str, str]
) -> list[str]:
    text = []
    many = len(step.add) > 1
    if step.onto:
        text.append(f"Put {'them' if many else 'it'} on the {names[step.onto]}, as in the picture.")
    if step.joints:
        way = "turn" if kinds[step.joints[0]] == "revolute" else "slide"
        text.append(f"It must {way} freely, so don't fix it there.")
    for one in step.fasten:
        f = fastenings[one]
        screws = f"{f.size} x {f.length.m_as('mm'):g} mm" if f.size and f.length else ""
        what = _plural(max(1, len(f.points)), "rivet" if f.method == "rivet" else f"{screws} screw".strip())
        joined = " and ".join(dict.fromkeys(names[i] for i in f.instances))
        text.append(f"{joined}: " + _CLOSING.get(f.method, "Join them.").format(n=what))
    return text


def _assembly_steps(ctx: ToolContext, wired: bool) -> list[GuideStep]:
    store = ctx.project
    assembly = store.load_assembly()
    if not assembly.instances:
        return []
    parts = assembly_parts(store, assembly)
    names = {i.id: parts[i.part_id].name for i in assembly.instances}
    fastenings = load_fastenings(store)
    steps = build_steps(assembly, fastenings)
    shapes = {part_id: part_shape(store, part_id) for part_id in parts}
    pictures = Pictures({i.id: shapes[i.part_id] for i in assembly.instances}, pose(assembly))
    # The pictures of an unchanged design are used again.
    mark = content_hash([mechanical_design_hash(store), 1])[:12]
    out: list[GuideStep] = []
    before: list[str] = []
    drawing: list[tuple[Path, list[str], list[str]]] = []
    for n, step in enumerate(steps):
        counted = Counter(names[i] for i in step.add)
        title = ", ".join(f"{k} × {name}" if k > 1 else name for name, k in counted.items())
        path = None
        new = [*step.add, *step.hardware]
        if n < MAX_PICTURES:
            target = ctx.artifact_path(*FOLDER, f"{mark}-{n + 1}.png")
            if not target.exists():
                drawing.append((target, list(before), new))
            path = store.relative(target)
        before += new
        text = _step_text(step, names, {f.id: f for f in fastenings}, {j.id: j.kind for j in assembly.joints})
        if n == 0 and wired and len(steps) > 1:
            text.append("Read all steps and wires first. Some wires must be in before a part covers them.")
        out.append(GuideStep(title=title, text=text, picture=path))
    if drawing:
        pictures.prepare()
    with ThreadPoolExecutor(max_workers=min(4, os.cpu_count() or 1)) as pool:
        jobs = {pool.submit(pictures.draw, old, new): target for target, old, new in drawing}
        try:
            for n, job in enumerate(as_completed(jobs), 1):
                write_bytes_atomic(jobs[job], job.result())
                ctx.progress(0.1 + 0.85 * n / len(jobs), f"{n} of {len(jobs)} steps drawn", record=False)
                ctx.check_cancelled()
        except BaseException:
            pool.shutdown(wait=False, cancel_futures=True)
            raise
    for old in store.resolve(*FOLDER).glob("*.png"):
        if not old.name.startswith(mark):
            old.unlink(missing_ok=True)
    return out


# --- First test and results -----------------------------------------------------------------------


def _first_test(circuit: Circuit, moving: bool, code: bool) -> list[str]:
    out = []
    if circuit.components:
        out += [
            "Compare every wire with the list once more, with the power off.",
            "Measure with a multimeter that plus and ground of the supply aren't connected to each other.",
        ]
        for rail in circuit.rails:
            most = f", with the current limited to {rail.max_current}" if rail.max_current else ""
            out.append(f"Set the supply of {rail.net} to {rail.voltage}{most}, before you connect it.")
        if not circuit.rails:
            out.append("Set the right voltage at the supply before you connect it.")
        out.append(
            "Switch on for a second and off again. If something gets hot, smells or buzzes, look for the "
            "mistake first."
        )
    if code:
        out.append("Upload the code with the motors or other large loads still disconnected.")
    if moving:
        out.append(
            "Move everything by hand through its whole way before a motor does it. Nothing may rub or hit."
        )
        if circuit.components:
            out.append("Let the motors run without a load first, then with the real one.")
    return out


def _verdicts(store: ProjectStore, circuit: Circuit) -> list[Verdict]:
    """What Forge found out about the design as it is now. Older results don't count."""
    moving = mechanical_design_hash(store)
    runs = [
        r
        for r in store.list_runs()
        if r.status == "completed" and (r.design_hash == moving or is_current(r, circuit))
    ]
    found: dict[str, bool] = {}
    for run in sorted(runs, key=lambda r: r.created_at):
        by_need: dict[str, bool] = {}
        for check in run.checks:
            for need in check.requirement_ids:
                by_need[need] = by_need.get(need, True) and check.passed
        found |= by_need  # the newest run counts
    out = []
    for need in store.load_requirements():
        passed = found.get(need.id)
        state = "not_checked" if passed is None else "passed" if passed else "failed"
        out.append(Verdict(requirement=need.id, text=need.text, state=state))
    return out


# --- The page -------------------------------------------------------------------------------------


def page(store: ProjectStore, guide: Guide) -> str:
    """Everything in one file, pictures included, without scripts."""
    e = html.escape
    out = [f"<h1>{e(guide.title)}</h1><p>{e(guide.description)}</p>"]
    if not guide.final:
        out.append('<p class="note">This is a draft that nobody approved yet, so it may still change.</p>')

    def needs(title: str, items: list[Need]) -> None:
        if not items:
            return
        rows = "".join(
            f"<tr><td>{BOX}</td><td>{n.quantity} ×</td><td>{e(n.name)}"
            + (" <small>(data not confirmed)</small>" if n.unverified else "")
            + f"</td><td>{e(n.detail)}</td></tr>"
            for n in items
        )
        out.append(f"<h2>{title}</h2><table>{rows}</table>")

    needs("Buy", guide.buy)
    needs("Print", guide.print)
    if guide.steps:
        out.append("<h2>Put it together</h2>")
        for n, step in enumerate(guide.steps, 1):
            picture = ""
            if step.picture:
                data = base64.b64encode(store.resolve(step.picture).read_bytes()).decode()
                picture = f'<img alt="Step {n}" src="data:image/png;base64,{data}">'
            text = "".join(f"<li>{e(t)}</li>" for t in step.text)
            out.append(f'<div class="step"><b>{BOX} {n}. {e(step.title)}</b><ul>{text}</ul>{picture}</div>')
    if guide.breadboard:
        out.append(f"<h2>Build the circuit on a breadboard</h2>{section(guide.breadboard)}")
    if guide.wires:

        def end(w: WireEnd) -> str:
            note = f" <small>({e(w.note)})</small>" if w.note else ""
            return f"<b>{e(w.ref)}</b> pin <b>{e(w.pin)}</b>{note}<br><small>{e(w.part)}</small>"

        rows = "".join(
            f'<tr><td>{BOX}</td><td><span class="dot" style="background:{w.color}"></span>{w.color}</td>'
            f"<td>{end(w.a)}</td><td>{end(w.b)}</td></tr>"
            for w in guide.wires
        )
        out.append(
            f"<h2>{'All connections as a list' if guide.breadboard else 'Wires'}</h2><p>"
            + (
                "These are the same connections from part to part, for example to solder them later."
                if guide.breadboard
                else "Work with the power off. The colours are only a suggestion."
            )
            + f"</p><table><tr><th></th><th>Colour</th><th>From</th><th>To</th></tr>{rows}</table>"
        )
    if guide.code:
        rows = "".join(
            f"<li>{BOX} {e(c.ref)}: open <code>{e(c.path)}</code> in the Arduino IDE, choose the board "
            f"<b>{e(c.board)}</b> and upload it.</li>"
            for c in guide.code
        )
        out.append(f"<h2>Code</h2><ul>{rows}</ul>")
    if guide.first_test:
        rows = "".join(f"<li>{BOX} {e(t)}</li>" for t in guide.first_test)
        out.append(f"<h2>First test</h2><ul>{rows}</ul>")
    if guide.verdicts:
        words = {"passed": "passed", "failed": "NOT met", "not_checked": "not checked, test it yourself"}
        rows = "".join(f"<tr><td>{e(v.text)}</td><td>{words[v.state]}</td></tr>" for v in guide.verdicts)
        out.append(
            "<h2>What Forge checked</h2><p>These are calculations and simulations, not measurements of the "
            f"real thing.</p><table>{rows}</table>"
        )
    return document(guide.title, "".join(out))


def make_guide(ctx: ToolContext, circuit: Circuit) -> Guide:
    store = ctx.project
    project, parts = store.load_project(), current_parts(store)
    # Where somebody left the switches and knobs of the draft doesn't make it another design.
    design, settled = store.load_circuit(), circuit.model_copy(deep=True)
    keep_controls(settled, design)
    if not circuit.components and not parts:
        raise ValidationFailed("there is nothing to build yet")
    last = next((g for g in reversed(Gate) if has_gate(store, g)), Gate.G1)
    buy, made = _needs(store, circuit, parts)
    saved = breadboard_for(store, circuit)
    if saved:
        plan = saved.plan
        name = f"Breadboard with {HOLES[plan.size]} holes"
        buy.append(Need(name=name, quantity=plan.boards, detail="for the circuit"))
        buy.append(Need(name="Jumper wires", quantity=len(plan.wires), detail="for the breadboard"))
    code = []
    boards = {c.ref: c.component_id for c in circuit.components}
    for ref, path in sketches(store).items():
        if ref in boards:
            board = BOARDS.get(boards[ref])
            code.append(CodeStep(ref=ref, board=board.ide_name if board else ref, path=store.relative(path)))
    moving = any(j.kind in ("revolute", "prismatic") for j in store.load_assembly().joints)
    target = ctx.artifact_path("outputs", f"{store.id}-build-guide.html")
    return Guide(
        title=project.name,
        description=project.description.split("\n\nTry this:")[0],
        final=last in project.approved_gates and settled.design_hash() == design.design_hash(),
        buy=buy,
        print=made,
        wires=wires(circuit),
        breadboard=saved.plan if saved else None,
        steps=_assembly_steps(ctx, bool(circuit.components)),
        code=code,
        first_test=_first_test(circuit, moving, bool(code)),
        verdicts=_verdicts(store, settled),
        file=store.relative(target),
    )


class GuideOut(Model):
    guide: Guide


@tool(
    name="outputs_build_guide",
    title="Make the build guide",
    read_only=True,
    destructive=False,
    long_running=True,
    recorded=False,  # the page calls it whenever something changes
)
def outputs_build_guide(ctx: ToolContext, inp: NoArgs) -> GuideOut:
    """Make a guide for building the design by hand: what to buy and what to print, the assembly step by step
    with a picture each, every wire, which code goes on which board, what to do before switching on, and which
    requirements were checked. If breadboard_make made a plan for this circuit, the guide shows the
    wiring hole by hole. The order follows the joints of the assembly, starting with what stands on the
    ground. Check that a person can really work in that order, and tell the user where not. The user finds the
    same guide in the Build guide tab, and as one page to print."""
    guide = make_guide(ctx, shown_circuit(ctx.project))
    write_text_atomic(ctx.project.root / guide.file, page(ctx.project, guide))
    return GuideOut(guide=guide)


def guide_page(ctx: ToolContext) -> bytes:
    """The page for the ZIP, which holds the design and no draft. The code lies in another folder there."""
    guide = make_guide(ctx, ctx.project.load_circuit())
    guide.code = [c.model_copy(update={"path": f"code/{c.ref}/{c.ref}.ino"}) for c in guide.code]
    return page(ctx.project, guide).encode()
