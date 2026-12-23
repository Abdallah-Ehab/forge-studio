"""The MCP server against a stub registry, over every transport."""

# pyright: reportAttributeAccessIssue=false, reportOptionalSubscript=false

import asyncio
import json
import socket
import sys
import threading
import time
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import httpx
import pytest
import uvicorn
from fastmcp import Client
from fastmcp.client.transports import PythonStdioTransport
from fastmcp.exceptions import ToolError
from forge_mcp import create_server, mount_http
from forge_mcp.tool_adapter import RegistryTool
from starlette.applications import Starlette
from starlette.responses import PlainTextResponse
from starlette.routing import Route
from stub_backend import Spec, StubBackend, obj  # pyright: ignore[reportMissingImports]

STUB = Path(__file__).parent / "stub_backend.py"


@pytest.fixture
def http_url(backend: StubBackend) -> Iterator[str]:
    """MCP mounted in a host app, on a real port, the way `forge serve` does it."""
    app = Starlette(routes=[Route("/api/ping", lambda _: PlainTextResponse("pong"))])
    mount_http(app, create_server(backend))
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started and time.monotonic() < deadline:
        time.sleep(0.02)
    assert server.started
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    thread.join(timeout=10)


@pytest.fixture(params=["memory", "stdio", "http"])
async def client(
    request: pytest.FixtureRequest, backend: StubBackend, tmp_path: Path
) -> AsyncIterator[Client]:
    if request.param == "memory":
        target = create_server(backend)
    elif request.param == "stdio":
        target = PythonStdioTransport(STUB, args=[str(tmp_path)], python_cmd=sys.executable, keep_alive=False)
    else:
        target = request.getfixturevalue("http_url") + "/mcp"
    async with Client(target) as connected:
        yield connected


async def test_every_registry_tool_is_listed(client: Client, backend: StubBackend) -> None:
    listed = {tool.name: tool for tool in await client.list_tools()}
    specs = {spec.name: spec for spec in backend.all_tools()}
    assert listed.keys() == specs.keys()
    for name, spec in specs.items():
        tool = listed[name]
        assert len(name) <= 64
        assert (tool.title, tool.description) == (spec.title, spec.description)
        assert tool.outputSchema == spec.output_schema
        assert tool.annotations is not None
        assert tool.annotations.readOnlyHint is spec.read_only
        assert tool.annotations.destructiveHint is spec.destructive
        assert ("project_id" in tool.inputSchema["properties"]) is spec.requires_project
        assert ("project_id" in tool.inputSchema["required"]) is spec.requires_project


async def test_no_approval_tool(client: Client) -> None:
    names = [tool.name for tool in await client.list_tools()]
    assert not [
        n for n in names if any(word in n for word in ("approve", "decide", "decision_set", "answer"))
    ]


async def test_call_progress_and_images(client: Client) -> None:
    created = await client.call_tool("project_create", {"name": "p1"})
    assert created.structured_content == {"project_id": "p1"}

    seen: list[tuple[float, str | None]] = []

    async def on_progress(progress: float, total: float | None, message: str | None) -> None:
        seen.append((progress, message))

    slow = await client.call_tool("sim_run_slow", {"project_id": "p1"}, progress_handler=on_progress)
    assert slow.structured_content == {"ok": True}
    assert seen == [(0.25, "step 1"), (0.5, "step 2"), (0.75, "step 3"), (1.0, "step 4")]

    render = await client.call_tool("cad_render_views", {"project_id": "p1"})
    assert [block.type for block in render.content] == ["text", "text", "image"]
    assert render.content[2].mimeType == "image/png"


async def test_errors_are_structured(client: Client) -> None:
    locked = await client.call_tool("gate_locked_tool", {"project_id": "p1"}, raise_on_error=False)
    assert locked.is_error
    assert locked.structured_content == {
        "code": "GateLocked",
        "message": "Gate G1 is not approved",
        "details": {"gate": "G1"},
    }
    crash = await client.call_tool("crash_tool", {"project_id": "p1"}, raise_on_error=False)
    assert crash.is_error and crash.structured_content["code"] == "InternalError"
    with pytest.raises(ToolError, match="GateLocked"):
        await client.call_tool("gate_locked_tool", {"project_id": "p1"})


async def test_resources_and_prompts(client: Client) -> None:
    templates = {t.uriTemplate for t in await client.list_resource_templates()}
    root = "forge://projects/{project_id}"
    assert templates == {
        root,
        root + "/requirements",
        root + "/circuit",
        root + "/assembly",
        root + "/simruns/{run_id}",
        "forge://parts/{part_id}",
        "forge://playbook/{page}",
    }
    run = await client.read_resource("forge://projects/p1/simruns/r7")
    assert json.loads(run[0].text) == {"project_id": "p1", "section": "simrun", "item_id": "r7"}
    with pytest.raises(Exception, match="NotFound"):
        await client.read_resource("forge://projects/nope/circuit")

    pages = json.loads((await client.read_resource("forge://playbook"))[0].text)["pages"]
    listed = {str(r.uri) for r in await client.list_resources()}
    assert "forge://playbook/electronics" in listed
    assert listed == {"forge://playbook"} | {p["uri"] for p in pages}
    assert client.initialize_result
    told = client.initialize_result.instructions or ""
    for page in pages:
        text = (await client.read_resource(page["uri"]))[0].text
        assert text.startswith(f"# {page['title']}\n")
        assert page["uri"] in told
    assert len(told) < 2000  # some clients cut longer instructions
    assert "playbook_read" in told

    assert {p.name for p in await client.list_prompts()} == {
        "forge_start_project",
        "forge_resume",
        "forge_assess_circuit",
    }
    prompt = await client.get_prompt("forge_start_project", {"description": "a pan-tilt mount"})
    assert "a pan-tilt mount" in prompt.messages[0].content.text
    prompt = await client.get_prompt("forge_assess_circuit", {"project_id": "p1"})
    text = prompt.messages[0].content.text
    assert text.startswith("# Assessing") and "`p1`" in text and "Don't change my draft" in text


async def test_project_id_is_stripped_and_checked(backend: StubBackend) -> None:
    async with Client(create_server(backend)) as client:
        await client.call_tool("echo_get", {"project_id": "p1", "text": "hi"})
        assert backend.calls == [("echo_get", {"text": "hi"}, "p1")]
        for args in ({"text": "hi"}, {"project_id": "", "text": "hi"}, {"project_id": 3, "text": "hi"}):
            result = await client.call_tool("echo_get", args, raise_on_error=False)
            assert result.is_error and result.structured_content["code"] == "ValidationFailed"
        assert len(backend.calls) == 1


@pytest.mark.parametrize("path", ["../secret.png", "/etc/hostname", "missing.png"])
async def test_images_outside_the_project_are_refused(backend: StubBackend, path: str) -> None:
    async with Client(create_server(backend)) as client:
        result = await client.call_tool("cad_render_views", {"project_id": "p1", "path": path})
    assert not [block for block in result.content if block.type == "image"]
    assert "omitted" in result.content[1].text


async def _wait_for(path: Path) -> None:
    async with asyncio.timeout(5):
        while not path.exists():
            await asyncio.sleep(0.01)


async def test_cancel_stops_the_tool(client: Client, tmp_path: Path) -> None:
    request_id = client.session._request_id
    call = asyncio.create_task(client.call_tool("sim_run_wait", {"project_id": "p1"}))
    await _wait_for(tmp_path / "started")
    await client.cancel(request_id, "test")
    with pytest.raises(Exception, match="cancelled"):
        await asyncio.wait_for(call, 5)
    await _wait_for(tmp_path / "stopped")


INIT = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-06-18",
        "capabilities": {},
        "clientInfo": {"name": "test", "version": "0"},
    },
}


@pytest.mark.parametrize(
    ("headers", "ok"),
    [
        ({}, True),
        ({"origin": "http://localhost:5173"}, True),
        ({"host": "evil.example"}, False),
        ({"host": "evil.example", "origin": "http://evil.example"}, False),
        ({"origin": "https://evil.example"}, False),
        ({"origin": "http://localhost.evil.example"}, False),
        ({"origin": "null"}, False),
    ],
)
async def test_http_rejects_foreign_host_and_origin(http_url: str, headers: dict[str, str], ok: bool) -> None:
    async with httpx.AsyncClient() as http:
        accept = {"accept": "application/json, text/event-stream"}
        response = await http.post(http_url + "/mcp", json=INIT, headers=accept | headers)
        assert (await http.get(http_url + "/api/ping")).text == "pong"
    assert response.status_code == 200 if ok else response.status_code in (403, 421)


def test_bad_specs_fail_at_startup(backend: StubBackend) -> None:
    with pytest.raises(ValueError, match="invalid MCP tool name"):
        RegistryTool.from_spec(Spec("x" * 65, "T", "D", obj()), backend)
    with pytest.raises(ValueError, match="must not contain project_id"):
        RegistryTool.from_spec(Spec("a_b", "T", "D", obj(project_id={"type": "string"})), backend)
