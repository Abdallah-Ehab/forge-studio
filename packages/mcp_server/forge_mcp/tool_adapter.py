"""Expose one registry tool as one MCP tool."""

import asyncio
import base64
import copy
import json
import logging
import re
import threading
from functools import partial
from pathlib import Path
from typing import Any

import anyio.to_thread
import mcp.types as mt
from fastmcp.server.context import Context
from fastmcp.server.dependencies import get_context
from fastmcp.tools import Tool, ToolResult
from pydantic import PrivateAttr

from forge_mcp.backend import Backend, ToolSpecLike

logger = logging.getLogger(__name__)

NAME_PATTERN = re.compile(r"[A-Za-z0-9_-]{1,64}")
MAX_IMAGE_BYTES = 5 * 1024 * 1024
PROJECT_ID_SCHEMA = {"type": "string", "minLength": 1, "description": "Id of the Forge project."}


def exposed_schema(spec: ToolSpecLike) -> dict[str, Any]:
    """The tool's input schema, plus `project_id` when the tool works on a project."""
    schema = copy.deepcopy(spec.input_schema)
    schema.setdefault("type", "object")
    properties = schema.setdefault("properties", {})
    if spec.requires_project:
        if "project_id" in properties:
            raise ValueError(f"tool {spec.name!r}: input models must not contain project_id")
        schema["properties"] = {"project_id": dict(PROJECT_ID_SCHEMA), **properties}
        schema["required"] = ["project_id", *schema.get("required", [])]
    return schema


def error_payload(exc: Exception) -> dict[str, Any]:
    """Serialise a ForgeError; any other exception becomes InternalError."""
    code = getattr(exc, "code", None)
    if isinstance(code, str):
        message = getattr(exc, "message", None) or str(exc)
        return {"code": code, "message": message, "details": getattr(exc, "details", None) or {}}
    return {"code": "InternalError", "message": f"{type(exc).__name__}: {exc}", "details": {}}


def error_result(payload: dict[str, Any]) -> ToolResult:
    text = json.dumps(payload, default=str)
    return ToolResult(
        content=[mt.TextContent(type="text", text=text)], structured_content=json.loads(text), is_error=True
    )


def image_blocks(images: Any, root: Path) -> list[mt.ContentBlock]:
    """Load the images a tool returned. Refused images are replaced by a note saying why."""
    blocks: list[mt.ContentBlock] = []
    root = root.resolve()
    for image in images or []:
        rel, mime = str(image["path"]), str(image["mime_type"])
        path = (root / rel).resolve()
        problem = None
        if not path.is_relative_to(root):
            problem = "path is outside the project folder"
        elif not mime.startswith("image/"):
            problem = f"{mime} is not an image type"
        elif not path.is_file():
            problem = "file not found"
        elif path.stat().st_size > MAX_IMAGE_BYTES:
            problem = f"larger than {MAX_IMAGE_BYTES} bytes"
        if problem:
            blocks.append(mt.TextContent(type="text", text=f"Image {rel} omitted: {problem}."))
            continue
        if image.get("caption"):
            blocks.append(mt.TextContent(type="text", text=str(image["caption"])))
        data = base64.b64encode(path.read_bytes()).decode("ascii")
        blocks.append(mt.ImageContent(type="image", data=data, mimeType=mime))
    return blocks


async def _forward_progress(ctx: Context, queue: asyncio.Queue[tuple[float, str] | None]) -> None:
    last = -1.0
    while (item := await queue.get()) is not None:
        fraction, message = item
        if fraction <= last:  # MCP requires progress to increase with every notification
            continue
        last = fraction
        try:
            await ctx.report_progress(fraction, 1.0, message)
        except Exception:
            logger.debug("could not deliver progress", exc_info=True)


class RegistryTool(Tool):
    """Runs a registry tool in a worker thread, with progress and cancellation."""

    _backend: Backend = PrivateAttr()
    _requires_project: bool = PrivateAttr()

    @classmethod
    def from_spec(cls, spec: ToolSpecLike, backend: Backend) -> "RegistryTool":
        if not NAME_PATTERN.fullmatch(spec.name):
            raise ValueError(f"invalid MCP tool name {spec.name!r}: use 1-64 of [A-Za-z0-9_-]")
        tool = cls(
            name=spec.name,
            title=spec.title,
            description=spec.description,
            parameters=exposed_schema(spec),
            output_schema=spec.output_schema,
            annotations=mt.ToolAnnotations(
                title=spec.title,
                readOnlyHint=spec.read_only,
                destructiveHint=spec.destructive,
                openWorldHint=False,
            ),
        )
        tool._backend = backend
        tool._requires_project = spec.requires_project
        return tool

    async def run(self, arguments: dict[str, Any]) -> ToolResult:
        args = dict(arguments)
        project_id: str | None = None
        if self._requires_project:
            project_id = args.pop("project_id", None)
            if not isinstance(project_id, str) or not project_id:
                return error_result(
                    {
                        "code": "ValidationFailed",
                        "message": "project_id is required and must be a non-empty string",
                        "details": {"field": "project_id"},
                    }
                )

        loop = asyncio.get_running_loop()
        queue: asyncio.Queue[tuple[float, str] | None] = asyncio.Queue()
        cancel = threading.Event()

        def on_progress(fraction: float, message: str) -> None:
            if not cancel.is_set():
                loop.call_soon_threadsafe(queue.put_nowait, (fraction, message))

        def work() -> tuple[dict[str, Any], list[mt.ContentBlock]]:
            call = partial(self._backend.call_tool, self.name, args, project_id=project_id)
            result = call(on_progress=on_progress, cancel=cancel)
            images = result.get("images")
            blocks = (
                image_blocks(images, self._backend.project_dir(project_id)) if images and project_id else []
            )
            return result, blocks

        forwarder = asyncio.create_task(_forward_progress(get_context(), queue))
        try:
            # The thread is abandoned on cancel; the tool sees `cancel` and stops at its next poll.
            result, blocks = await anyio.to_thread.run_sync(work, abandon_on_cancel=True)
        except asyncio.CancelledError:
            cancel.set()
            forwarder.cancel()
            raise
        except Exception as exc:
            payload = error_payload(exc)
            if payload["code"] == "InternalError":
                logger.exception("tool %s failed", self.name)
            return error_result(payload)
        else:
            text = mt.TextContent(type="text", text=json.dumps(result))
            return ToolResult(content=[text, *blocks], structured_content=result)
        finally:
            queue.put_nowait(None)
            if not cancel.is_set():
                await forwarder  # progress must not arrive after the result
