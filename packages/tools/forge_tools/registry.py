"""The tool registry: the single source of capabilities for the REST API, MCP server and orchestrator."""

import functools
import importlib
import json
import logging
import re
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, get_type_hints

from forge_core.errors import Cancelled, ForgeError, NotFound, ValidationFailed
from forge_core.event_types import AgentToolCall, AgentToolResult, ErrorInfo, SimProgress
from forge_core.schemas import Actor, Stage
from forge_core.store import ProjectStore, Workspace
from forge_core.units import UnitError
from forge_core.workflow import note_stage, stage_window
from pydantic import BaseModel, ValidationError

log = logging.getLogger(__name__)

TOOL_MODULES = (
    "project",
    "playbook",
    "parts",
    "electronics",
    "mechanical",
    "geometry",
    "fastenings",
    "cases",
    "physics",
    "guide",
    "handmade",
    "ownfiles",
    "combining",
    "repeating",
    "writing",
    "gears",
    "outputs",
    "bench",
    "whatif",
    "battery",
    "boards",
    "breadboards",
    "assess",
    "dimensions",
    "variants",
    "spots",
    "examples",
    "lessons",
    "firmware",
    "upload",
    "monitor",
    "livecode",
    "machine",
    "busparts",
    "coderuns",
    "questions",
    "messages",
    "printing",
    "plates",
    "splitting",
    "strength",
)
MAX_RESULT_EVENT_BYTES = 8 * 1024
_PROGRESS_EVENT_INTERVAL_S = 0.1
_NAME = re.compile(r"[a-z][a-z0-9]*(_[a-z0-9]+)+")


class InternalError(ForgeError):
    """A bug in a tool, not something the caller did wrong."""

    code = "InternalError"


class ToolContext:
    """What a tool gets to work with. Front doors build a new one for every call."""

    def __init__(
        self,
        workspace: Workspace,
        project_id: str | None = None,
        *,
        actor: Actor = "agent",
        on_progress: Callable[[float, str], None] | None = None,
        cancel: threading.Event | None = None,
    ) -> None:
        self.workspace = workspace
        self.actor: Actor = actor
        self.call_id = uuid.uuid4().hex
        self._store = workspace.open(project_id) if project_id is not None else None
        self._on_progress = on_progress
        self._cancel = cancel or threading.Event()
        self._last_progress = 0.0

    @property
    def has_project(self) -> bool:
        return self._store is not None

    @property
    def project(self) -> ProjectStore:
        if self._store is None:
            raise NotFound("this call has no project")
        return self._store

    def bind_project(self, store: ProjectStore) -> None:
        """Attach the project that this call just created."""
        self._store = store

    def release_project(self) -> None:
        """Forget a project that this call has made and thrown away again."""
        self._store = None

    def emit(self, type: str, data: BaseModel | dict[str, Any]) -> None:
        self.project.events.append(type, data, self.actor)

    def progress(self, fraction: float, message: str, *, record: bool = True) -> None:
        """Report progress. Call it as often as you like: events are rate-limited.

        With `record=False` only the caller hears of it, and nothing goes into the project's event log.
        """
        fraction = min(1.0, max(0.0, fraction))
        if self._on_progress:
            self._on_progress(fraction, message)
        if not record:
            return
        now = time.monotonic()
        if self._store and (fraction == 1.0 or now - self._last_progress >= _PROGRESS_EVENT_INTERVAL_S):
            self._last_progress = now
            self.emit("sim.progress", SimProgress(fraction=fraction, message=message, call_id=self.call_id))

    @property
    def cancelled(self) -> bool:
        return self._cancel.is_set()

    def check_cancelled(self) -> None:
        """Raise Cancelled if the caller asked to stop."""
        if self.cancelled:
            raise Cancelled("the call was cancelled")

    def sleep(self, seconds: float) -> None:
        """Pause, but raise Cancelled at once if the caller asks to stop."""
        self._cancel.wait(seconds)
        self.check_cancelled()

    def artifact_path(self, *parts: str) -> Path:
        return self.project.artifact_path(*parts)


def _compact(schema: Any, names: bool = False) -> Any:
    """A schema without the titles that pydantic makes of every name. They say nothing new, and every agent
    has to read all of them. `names` is true where the keys are names of fields, which may be "title" too."""
    if isinstance(schema, dict):
        return {
            key: _compact(value, key in ("properties", "$defs"))
            for key, value in schema.items()
            if names or key != "title" or not isinstance(value, str)
        }
    return [_compact(item) for item in schema] if isinstance(schema, list) else schema


@dataclass(frozen=True)
class ToolSpec:
    name: str
    title: str
    description: str
    input_model: type[BaseModel]
    output_model: type[BaseModel]
    read_only: bool
    destructive: bool
    stage: Stage | None
    long_running: bool
    requires_project: bool
    recorded: bool
    for_app: bool
    fn: Callable[[ToolContext, Any], BaseModel]

    @functools.cached_property
    def input_schema(self) -> dict[str, Any]:
        return _compact(self.input_model.model_json_schema(mode="validation"))

    @functools.cached_property
    def output_schema(self) -> dict[str, Any]:
        return _compact(self.output_model.model_json_schema(mode="serialization"))

    def to_dict(self) -> dict[str, Any]:
        """The public description, as served by `GET /api/tools`."""
        return {
            "name": self.name,
            "title": self.title,
            "description": self.description,
            "input_schema": self.input_schema,
            "output_schema": self.output_schema,
            "read_only": self.read_only,
            "destructive": self.destructive,
            "stage": self.stage,
            "long_running": self.long_running,
            "requires_project": self.requires_project,
        }


_tools: dict[str, ToolSpec] = {}


def tool[I: BaseModel, O: BaseModel](
    *,
    name: str,
    title: str,
    read_only: bool,
    destructive: bool,
    stage: Stage | None = None,
    long_running: bool = False,
    requires_project: bool = True,
    any_stage: bool = False,
    recorded: bool = True,
    for_app: bool = False,
) -> Callable[[Callable[[ToolContext, I], O]], Callable[[ToolContext, I], O]]:
    """Register `fn(ctx: ToolContext, inp: InModel) -> OutModel`. Its docstring is the description.

    A write tool on a project needs a `stage`, or it would escape the gates. `any_stage=True` opts out,
    for tools that do their own workflow checks. `recorded=False` keeps calls out of the event log, for tools
    that the user calls many times in a row by clicking and dragging. `for_app=True` is for tools that only
    make sense for a page that somebody watches. Agents don't get to see them.
    """

    def register(fn: Callable[[ToolContext, I], O]) -> Callable[[ToolContext, I], O]:
        hints = get_type_hints(fn)
        result = hints.pop("return", None)
        models = [h for h in hints.values() if isinstance(h, type) and issubclass(h, BaseModel)]
        if len(models) != 1 or not (isinstance(result, type) and issubclass(result, BaseModel)):
            raise TypeError(f"{name}: annotate one pydantic input model and a pydantic return model")
        if not _NAME.fullmatch(name) or len(name) > 64:
            raise ValueError(f"{name!r} is not a <domain>_<verb>_<noun> name of at most 64 characters")
        if not fn.__doc__:
            raise ValueError(f"{name}: write a docstring; it is the tool's description")
        if read_only and destructive:
            raise ValueError(f"{name}: a read-only tool can't be destructive")
        if stage is Stage.AWAITING_APPROVAL:
            raise ValueError(f"{name}: no tool can belong to AWAITING_APPROVAL")
        if not read_only and requires_project and stage is None and not any_stage:
            raise ValueError(f"{name}: a write tool needs a stage")
        if stage is not None and not requires_project:
            raise ValueError(f"{name}: a tool without a project can't have a stage")
        old = _tools.get(name)
        if old and (old.fn.__module__, old.fn.__qualname__) != (fn.__module__, fn.__qualname__):
            raise ValueError(f"{name}: already registered by {old.fn.__module__}")
        _tools[name] = ToolSpec(
            name=name,
            title=title,
            description=" ".join(fn.__doc__.split()),
            input_model=models[0],
            output_model=result,
            read_only=read_only,
            destructive=destructive,
            stage=stage,
            long_running=long_running,
            requires_project=requires_project,
            recorded=recorded,
            for_app=for_app,
            fn=fn,
        )
        return fn

    return register


@functools.cache
def load_tools() -> None:
    """Import every tool module, which also registers their evidence validators."""
    for module in TOOL_MODULES:
        importlib.import_module(f"forge_tools.{module}")


def all_tools() -> list[ToolSpec]:
    load_tools()
    return sorted(_tools.values(), key=lambda spec: spec.name)


def get_tool(name: str) -> ToolSpec:
    load_tools()
    if name not in _tools:
        raise NotFound(f"no tool named {name!r}")
    return _tools[name]


def _invalid(message: str, exc: ValidationError) -> ValidationFailed:
    errors = exc.errors(include_url=False, include_context=False, include_input=False)
    return ValidationFailed(message, {"errors": errors})


def _run(spec: ToolSpec, args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    try:
        inp = spec.input_model.model_validate(args)
    except ValidationError as exc:
        raise _invalid(f"invalid arguments for {spec.name}", exc) from exc
    ctx.check_cancelled()
    try:
        if spec.stage is None:
            result = spec.fn(ctx, inp)
        elif spec.read_only:  # doesn't change the design, so it may run at any time
            result = spec.fn(ctx, inp)
            note_stage(ctx.project, spec.stage, ctx.actor)
        else:
            with stage_window(ctx.project, spec.stage, ctx.actor):
                result = spec.fn(ctx, inp)
        return spec.output_model.model_validate(result).model_dump(mode="json")
    except ForgeError:
        raise
    except ValidationError as exc:
        raise _invalid(f"{spec.name} produced or received invalid data", exc) from exc
    except UnitError as exc:
        raise ValidationFailed(str(exc)) from exc
    except Exception as exc:
        log.exception("tool %s failed", spec.name)
        raise InternalError(f"{spec.name} failed: {type(exc).__name__}: {exc}") from exc


def call_tool(name: str, args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    """Run a tool and return its output as JSON data. Raises ForgeError, and nothing else.

    Emits `agent.tool_call` and `agent.tool_result`. If the call creates the project, both are emitted
    once it exists.
    """
    spec = get_tool(name)
    if spec.requires_project:
        _ = ctx.project
    looked_up = ctx.actor == "user" and spec.read_only and not spec.requires_project  # not about the design
    if not spec.recorded or looked_up:
        return _run(spec, args, ctx)
    call = AgentToolCall(call_id=ctx.call_id, name=name, title=spec.title, args=args)
    announced = ctx.has_project
    if announced:
        ctx.emit("agent.tool_call", call)
    start = time.monotonic()
    result: dict[str, Any] | None = None
    error: ErrorInfo | None = None
    try:
        result = _run(spec, args, ctx)
        return result
    except ForgeError as exc:
        error = ErrorInfo(**exc.to_dict(), call_id=ctx.call_id)
        raise
    finally:
        if ctx.has_project:
            if not announced:
                ctx.emit("agent.tool_call", call)
            truncated = result is not None and len(json.dumps(result)) > MAX_RESULT_EVENT_BYTES
            outcome = AgentToolResult(
                call_id=ctx.call_id,
                name=name,
                title=spec.title,
                ok=error is None and result is not None,
                duration_s=round(time.monotonic() - start, 4),
                result=None if truncated else result,
                truncated=truncated,
                error=error,
            )
            ctx.emit("agent.tool_result", outcome)
