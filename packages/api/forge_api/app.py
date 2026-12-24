"""REST and WebSocket API. Thin by design: every capability is a tool in `forge_tools`."""

import mimetypes
import threading
from collections.abc import AsyncIterator, Iterable
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from typing import Annotated, Any, Literal

import anyio
from fastapi import Body, FastAPI, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from forge_core import questions
from forge_core.errors import ForgeError, NotFound, ValidationFailed
from forge_core.event_types import UserMessage
from forge_core.schemas import Decision, Event, Gate, Id, Model, Project, Question
from forge_core.store import Workspace
from forge_core.units import Length, q
from forge_core.workflow import decide, reopen, start_by_hand
from forge_mechanical.imported import MAX_BYTES, file_kind
from forge_tools.copies import MAX_PACKED, SUFFIX, MadeProject, copy_project, open_project_file, pack_project
from forge_tools.ownfiles import keep_file
from forge_tools.registry import ToolContext, all_tools, call_tool, load_tools
from forge_tools.spots import SpotIn, find_spot
from pydantic import ValidationError
from starlette.exceptions import HTTPException
from starlette.websockets import WebSocketState

from forge_api.security import LocalOnlyMiddleware

STATUS = {
    "ValidationFailed": 422,
    "SimFailed": 422,
    "SandboxViolation": 422,
    "NotFound": 404,
    "Conflict": 409,
    "Cancelled": 409,
    "GateLocked": 423,
}
WS_NOT_FOUND = 4404

mimetypes.add_type("model/gltf-binary", ".glb")
mimetypes.add_type("model/stl", ".stl")
mimetypes.add_type("model/step", ".step")


class ProjectCreateBody(Model):
    name: str
    description: str = ""


class ByHandBody(Model):
    kind: Literal["circuit", "mechanical"]
    largest: Length | None = None


class DecisionBody(Model):
    decision: Literal["approve", "reject"]
    proposal_id: Id
    option_id: Id | None = None
    feedback: str | None = None


class MessageBody(Model):
    text: str
    spot: SpotIn | None = None


class AnswerBody(Model):
    option_id: Id | None = None
    text: str | None = None


class ReopenBody(Model):
    feedback: str | None = None


class WebState(Model):
    outdated: bool


def _content(page: Path) -> bytes | None:
    """The page names its scripts by their content, so it changes with every change of the UI."""
    try:
        return page.read_bytes()
    except OSError:
        return None  # it's being rebuilt


async def body_of(request: Request, most: int) -> bytes:
    """The file that a browser sends. Of one that is too large, enough to see that."""
    data = bytearray()
    async for chunk in request.stream():
        if len(data) <= most:  # the rest is thrown away, so that the browser gets an answer
            data += chunk
    return bytes(data)


def _error(status: int, code: str, message: str, details: dict[str, Any]) -> JSONResponse:
    return JSONResponse({"code": code, "message": message, "details": details}, status_code=status)


def create_app(workspace: Workspace | None = None, *, allowed_origins: Iterable[str] = ()) -> FastAPI:
    projects = workspace or Workspace()
    load_tools()  # also registers the evidence validators that gate decisions need
    running: set[threading.Event] = set()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        yield
        for cancel in list(running):
            cancel.set()

    app = FastAPI(title="Forge", lifespan=lifespan)
    app.add_middleware(LocalOnlyMiddleware, extra_origins=allowed_origins)

    @app.exception_handler(ForgeError)
    async def forge_error(request: Request, exc: ForgeError) -> JSONResponse:
        return JSONResponse(exc.to_dict(), status_code=STATUS.get(exc.code, 500))

    @app.exception_handler(RequestValidationError)
    async def invalid_request(request: Request, exc: RequestValidationError) -> JSONResponse:
        errors = [{"loc": e["loc"], "msg": e["msg"], "type": e["type"]} for e in exc.errors()]
        return _error(422, "ValidationFailed", "invalid request", {"errors": errors})

    @app.exception_handler(HTTPException)
    async def http_error(request: Request, exc: HTTPException) -> JSONResponse:
        return _error(
            exc.status_code, "NotFound" if exc.status_code == 404 else "HttpError", str(exc.detail), {}
        )

    @app.get("/api/web")
    def web_state() -> WebState:
        """Whether the page on disk has been rebuilt since this server started. The page then expects newer
        answers than this server gives."""
        page: Path | None = getattr(app.state, "web_page", None)
        return WebState(outdated=page is not None and _content(page) != app.state.web_content)

    def run_tool(name: str, args: dict[str, Any], project_id: str | None) -> dict[str, Any]:
        cancel = threading.Event()
        running.add(cancel)
        try:
            return call_tool(name, args, ToolContext(projects, project_id, actor="user", cancel=cancel))
        finally:
            running.discard(cancel)

    # Plain `def` routes run in a worker thread, because tools and file access block.

    @app.get("/api/projects")
    def list_projects() -> list[Project]:
        return projects.list()

    @app.post("/api/projects", status_code=201)
    def create_project(body: ProjectCreateBody) -> Project:
        return Project.model_validate(run_tool("project_create", body.model_dump(), None)["project"])

    @app.get("/api/examples")
    def list_examples() -> dict[str, Any]:
        return run_tool("project_list_examples", {}, None)

    @app.post("/api/examples/{example_id}", status_code=201)
    def start_example(example_id: str) -> Project:
        made = run_tool("project_start_example", {"example_id": example_id}, None)
        return Project.model_validate(made["project"])

    @app.get("/api/lessons")
    def list_lessons() -> dict[str, Any]:
        return run_tool("lesson_list", {}, None)

    @app.post("/api/lessons/{lesson_id}", status_code=201)
    def start_lesson(lesson_id: str) -> Project:
        made = Project.model_validate(run_tool("lesson_start", {"lesson_id": lesson_id}, None)["project"])
        if not next(x["in_3d"] for x in list_lessons()["lessons"] if x["id"] == lesson_id):
            return made
        # Whoever starts a lesson in 3D designs it themselves, as with "Start by hand" below.
        store = projects.open(made.id)
        start_by_hand(store, "mechanical", q(300, "mm"))
        return store.load_project()

    @app.get("/api/projects/{project_id}")
    def get_project(project_id: str) -> Project:
        return projects.open(project_id).load_project()

    @app.post("/api/projects/{project_id}/copy", status_code=201)
    def make_copy(project_id: str) -> MadeProject:
        """Like opening a project file, this is only for the user: there is no tool for it."""
        return copy_project(projects, project_id)

    @app.get("/api/projects/{project_id}/project-file")
    def save_project_file(project_id: str) -> Response:
        store = projects.open(project_id)
        headers = {"Content-Disposition": f'attachment; filename="{store.id}{SUFFIX}"'}
        return Response(pack_project(store), media_type="application/octet-stream", headers=headers)

    @app.post("/api/project-files", status_code=201)
    async def open_file(request: Request) -> MadeProject:
        """The body is the file itself."""
        return await anyio.to_thread.run_sync(open_project_file, projects, await body_of(request, MAX_PACKED))

    @app.post("/api/projects/{project_id}/imports", status_code=201)
    async def keep_import(
        project_id: str, request: Request, name: Annotated[str, Query(max_length=300)]
    ) -> dict[str, str]:
        """Keep a STEP model or a drawing, for the tool `cad_import_file`. The body is the file itself."""
        store = projects.open(project_id)
        kind = file_kind(name)
        data = await body_of(request, MAX_BYTES[kind])
        return {"file": await anyio.to_thread.run_sync(keep_file, store, name, data)}

    @app.get("/api/tools")
    def list_tools() -> list[dict[str, Any]]:
        return [spec.to_dict() for spec in all_tools()]

    @app.post("/api/projects/{project_id}/tools/{name}")
    def run_project_tool(
        project_id: str, name: str, args: Annotated[dict[str, Any] | None, Body()] = None
    ) -> dict[str, Any]:
        return run_tool(name, args or {}, project_id)

    @app.post("/api/projects/{project_id}/gates/{gate}/decision")
    def decide_gate(project_id: str, gate: Gate, body: DecisionBody) -> Decision:
        """The user's approval or rejection. The only way past a gate."""
        return decide(projects.open(project_id), gate, **body.model_dump())

    @app.post("/api/projects/{project_id}/start-by-hand")
    def begin_by_hand(project_id: str, body: ByHandBody) -> Decision:
        """The user designs it without an agent. Pressing this is their approval of the concept."""
        return start_by_hand(projects.open(project_id), body.kind, body.largest)

    @app.post("/api/projects/{project_id}/gates/{gate}/reopen")
    def reopen_gate(project_id: str, gate: Gate, body: ReopenBody | None = None) -> Decision:
        """The user goes back to before an approved gate."""
        return reopen(projects.open(project_id), gate, body.feedback if body else None)

    @app.post("/api/projects/{project_id}/questions/{question_id}/answer")
    def answer_question(project_id: str, question_id: str, body: AnswerBody) -> Question:
        """The user's answer to a question from the agent. No tool can give one."""
        return questions.answer(projects.open(project_id), question_id, body.option_id, body.text)

    @app.post("/api/projects/{project_id}/messages", status_code=201)
    def send_message(project_id: str, body: MessageBody) -> Event:
        """What is at the spot is measured here, on the part as it is now."""
        store = projects.open(project_id)
        spot = find_spot(store, body.spot) if body.spot else None
        try:
            message = UserMessage(text=body.text, spot=spot)
        except ValidationError as exc:
            raise ValidationFailed("write a message first") from exc
        return store.events.append("user.message", message, "user")

    @app.get("/api/projects/{project_id}/files/{path:path}")
    def get_file(project_id: str, path: str) -> Response:
        store = projects.open(project_id)
        file = store.resolve(path)
        if not file.is_file() or any(p.startswith(".") for p in file.relative_to(store.root).parts):
            raise NotFound("file not found", {"path": path})
        media_type = mimetypes.guess_type(file.name)[0] or "application/octet-stream"
        # Project files are AI-written. Without the sandbox, a script in an HTML or SVG file would run on
        # this origin and could approve a gate.
        headers = {
            "Content-Security-Policy": "sandbox; default-src 'none'; style-src 'unsafe-inline'",
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "no-cache",
        }
        # Read at once: a part that is made anew meanwhile replaces its file, and half of each would arrive.
        return Response(file.read_bytes(), media_type=media_type, headers=headers)

    @app.websocket("/ws/projects/{project_id}")
    async def stream(socket: WebSocket, project_id: str, since: Annotated[int, Query(ge=0)] = 0) -> None:
        await socket.accept()
        try:
            store = projects.open(project_id)
        except NotFound as exc:
            await socket.close(WS_NOT_FOUND, exc.message)
            return

        async with anyio.create_task_group() as tasks:

            async def cancel_on_disconnect() -> None:
                with suppress(WebSocketDisconnect):
                    while True:
                        await socket.receive()
                        if socket.client_state is WebSocketState.DISCONNECTED:
                            break
                tasks.cancel_scope.cancel()

            tasks.start_soon(cancel_on_disconnect)
            with suppress(WebSocketDisconnect):
                async for event in store.events.follow(since):
                    await socket.send_text(event.model_dump_json())
            tasks.cancel_scope.cancel()

    return app


def mount_web(app: FastAPI, web_dir: Path) -> None:
    """Serve a built UI at `/`. Call it last: it catches every path that isn't a route yet."""
    app.state.web_page = web_dir / "index.html"
    app.state.web_content = _content(app.state.web_page)
    app.mount("/", StaticFiles(directory=web_dir, html=True), name="web")
