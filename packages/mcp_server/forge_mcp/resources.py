"""Read-only context as MCP resources, and the playbook."""

import json
from collections.abc import Callable
from functools import partial
from typing import Any

from fastmcp import FastMCP
from fastmcp.exceptions import ResourceError
from forge_tools import playbook

from forge_mcp.backend import Backend
from forge_mcp.tool_adapter import error_payload

JSON = "application/json"


def _read(fn: Callable[..., dict[str, Any]], *args: Any) -> str:
    try:
        return json.dumps(fn(*args))
    except Exception as exc:
        raise ResourceError(json.dumps(error_payload(exc), default=str)) from exc


def add_resources(server: FastMCP, backend: Backend) -> None:
    root = "forge://projects/{project_id}"

    @server.resource(root, name="project", title="Project", mime_type=JSON)
    def project(project_id: str) -> str:
        """Project metadata, current stage and pending gate."""
        return _read(backend.read_project, project_id, "project")

    @server.resource(root + "/requirements", name="requirements", title="Requirements", mime_type=JSON)
    def requirements(project_id: str) -> str:
        """The project's measurable requirements."""
        return _read(backend.read_project, project_id, "requirements")

    @server.resource(root + "/circuit", name="circuit", title="Circuit", mime_type=JSON)
    def circuit(project_id: str) -> str:
        """The circuit model: components and nets."""
        return _read(backend.read_project, project_id, "circuit")

    @server.resource(root + "/assembly", name="assembly", title="Assembly", mime_type=JSON)
    def assembly(project_id: str) -> str:
        """The mechanical assembly: part instances, joints, actuators and loads."""
        return _read(backend.read_project, project_id, "assembly")

    @server.resource(root + "/simruns/{run_id}", name="simrun", title="Simulation run", mime_type=JSON)
    def simrun(project_id: str, run_id: str) -> str:
        """One simulation or calculation run, with its checks and assumptions."""
        return _read(backend.read_project, project_id, "simrun", run_id)

    @server.resource("forge://parts/{part_id}", name="part", title="Library part", mime_type=JSON)
    def part(part_id: str) -> str:
        """One parts-library component."""
        return _read(backend.read_part, part_id)

    @server.resource("forge://playbook", name="playbook_index", title="Playbook index", mime_type=JSON)
    def playbook_index() -> str:
        """Addresses and titles of the playbook pages."""
        pages = [{"uri": playbook.uri(p), "title": playbook.title(p)} for p in playbook.pages()]
        return json.dumps({"pages": pages})

    # Each page also has its own entry, because clients list resources but rarely show templates.
    for page in playbook.pages():
        server.resource(
            playbook.uri(page),
            name=f"playbook_{page}",
            title=f"Playbook: {playbook.title(page)}",
            description="The engineering process for this part of the work.",
            mime_type="text/markdown",
        )(partial(playbook.read, page))

    @server.resource(
        "forge://playbook/{page}", name="playbook", title="Playbook page", mime_type="text/markdown"
    )
    def playbook_page(page: str) -> str:
        """One playbook page: the engineering process for a stage."""
        try:
            return playbook.read(page)
        except KeyError as exc:
            raise ResourceError(f"No playbook page {page!r}. Pages: {', '.join(playbook.pages())}") from exc
