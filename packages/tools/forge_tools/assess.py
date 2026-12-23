"""Judging the user's circuit draft. The judging itself is done by whoever calls these tools."""

from forge_core.schemas import Model
from pydantic import Field

from forge_tools.bench import BenchOpenIn, NoArgs, bench_open
from forge_tools.registry import ToolContext, tool

ASSESS_REQUEST = (
    "Assess my circuit draft{where}. First read the playbook page `assessment` with playbook_read. Then use "
    "bench_open, bench_compare and bench_simulate, and tell me what is good, what is wrong, what is "
    "dangerous and what you would change. Don't change my draft, and don't make it the design."
)
"""What the user asks for. The web app has the same words in `lib/assess.ts`; a test compares them."""


class BenchCompareOut(Model):
    changes: list[str] = Field(description="How the draft differs from the design, in words")
    design_changed: bool = Field(description="The design is newer than the draft, so both have changed")
    design_is_empty: bool = Field(description="There is no design yet: everything in the draft is new")
    draft_is_empty: bool


@tool(name="bench_compare", title="Compare draft with design", read_only=True, destructive=False)
def bench_compare(ctx: ToolContext, inp: NoArgs) -> BenchCompareOut:
    """List how the user's circuit draft differs from the project's circuit, in words. Moved parts and the
    settings of switches, knobs and loads don't count. It changes nothing."""
    draft = bench_open(ctx, BenchOpenIn())
    return BenchCompareOut(
        changes=draft.changes,
        design_changed=draft.design_changed,
        design_is_empty=not ctx.project.load_circuit().components,
        draft_is_empty=not draft.circuit.components,
    )
