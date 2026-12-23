"""Recording a check of the 3D model as a run, whatever way it ends."""

from collections.abc import Iterator
from contextlib import contextmanager

from forge_core.errors import Cancelled, ForgeError
from forge_core.event_types import SimStarted
from forge_core.schemas import SimRun, utcnow

from forge_tools.registry import ToolContext


@contextmanager
def recorded(ctx: ToolContext, run: SimRun) -> Iterator[None]:
    """Save and announce the run, before and after the block. The block fills in the checks; the verdict
    follows from them."""
    store = ctx.project
    store.save_run(run)
    ctx.emit("sim.started", SimStarted(run_id=run.id, kind=run.kind, title=run.title))
    try:
        yield
        bad = [c for c in run.checks if not c.passed]
        run.status = "completed"
        run.verdict = "fail" if any(c.severity == "error" for c in bad) else "warn" if bad else "pass"
    except BaseException as exc:
        run.status = "cancelled" if isinstance(exc, Cancelled) else "failed"
        run.error = exc.message if isinstance(exc, ForgeError) else f"{type(exc).__name__}: {exc}"
        raise
    finally:
        run.completed_at = utcnow()
        store.save_run(run)
        ctx.emit("sim.completed", run)
