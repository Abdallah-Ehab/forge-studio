"""A stand-in for the registry, so the server is tested on its own.

Run as a script, it serves over stdio.
"""

import asyncio
import base64
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
)


class StubError(Exception):
    def __init__(self, code: str, message: str, details: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.code, self.message, self.details = code, message, details or {}


@dataclass
class Spec:
    name: str
    title: str
    description: str
    input_schema: dict[str, Any]
    output_schema: dict[str, Any] | None = None
    read_only: bool = True
    destructive: bool = False
    requires_project: bool = True


def obj(required: list[str] | None = None, **properties: Any) -> dict[str, Any]:
    return {"type": "object", "properties": properties, "required": required or []}


STR = {"type": "string"}


class StubBackend:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.calls: list[tuple[str, dict[str, Any], str | None]] = []

    def all_tools(self) -> list[Spec]:
        return [
            Spec(
                "project_create",
                "Create project",
                "Creates a project and returns its id.",
                obj(["name"], name=STR),
                obj(["project_id"], project_id=STR),
                read_only=False,
                requires_project=False,
            ),
            Spec("echo_get", "Echo", "Returns its input.", obj(["text"], text=STR), obj(["text"], text=STR)),
            Spec("circuit_remove", "Remove", "Removes a part.", obj(), read_only=False, destructive=True),
            Spec("cad_render_views", "Render", "Renders PNG views.", obj(path=STR)),
            Spec("sim_run_slow", "Slow run", "Runs for a while.", obj(), obj(["ok"], ok={"type": "boolean"})),
            Spec("sim_run_wait", "Endless run", "Runs until cancelled.", obj()),
            Spec("gate_locked_tool", "Locked", "Always locked.", obj(), obj(["ok"], ok={"type": "boolean"})),
            Spec("crash_tool", "Crash", "Always crashes.", obj()),
        ]

    def call_tool(self, name, args, *, project_id, on_progress, cancel) -> dict[str, Any]:  # type: ignore[no-untyped-def]
        self.calls.append((name, args, project_id))
        match name:
            case "project_create":
                (self.root / args["name"]).mkdir(parents=True, exist_ok=True)
                return {"project_id": args["name"]}
            case "echo_get":
                return {"text": args["text"]}
            case "cad_render_views":
                folder = self.project_dir(project_id)
                folder.mkdir(parents=True, exist_ok=True)
                (folder / "iso.png").write_bytes(PNG)
                (self.root / "secret.png").write_bytes(PNG)
                path = args.get("path", "iso.png")
                return {"images": [{"path": path, "mime_type": "image/png", "caption": "Iso view"}]}
            case "sim_run_slow":
                for i in range(1, 5):
                    on_progress(i / 4, f"step {i}")
                    on_progress(i / 4, "duplicate")
                return {"ok": True}
            case "sim_run_wait":
                (self.root / "started").touch()
                for _ in range(1000):
                    if cancel.is_set():
                        (self.root / "stopped").touch()
                        raise StubError("Cancelled", "cancelled")
                    time.sleep(0.01)
                return {}
            case "gate_locked_tool":
                raise StubError("GateLocked", "Gate G1 is not approved", {"gate": "G1"})
            case "crash_tool":
                raise RuntimeError("boom")
        raise AssertionError(name)

    def project_dir(self, project_id: str) -> Path:
        return self.root / project_id

    def read_project(self, project_id: str, section: str, item_id: str | None = None) -> dict[str, Any]:
        if project_id != "p1":
            raise StubError("NotFound", f"no project {project_id}")
        return {"project_id": project_id, "section": section, "item_id": item_id}

    def read_part(self, part_id: str) -> dict[str, Any]:
        return {"id": part_id}


if __name__ == "__main__":
    import sys

    from forge_mcp import create_server, run_stdio

    asyncio.run(run_stdio(create_server(StubBackend(Path(sys.argv[1])))))
