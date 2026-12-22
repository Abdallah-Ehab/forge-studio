import asyncio
import json
import os
import socket
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastmcp import Client
from fastmcp.client.transports import StdioTransport
from forge_cli.main import app
from forge_core.store import Workspace
from typer.testing import CliRunner
from websockets.sync.client import connect

FORGE = [sys.executable, "-c", "from forge_cli.main import main; main()"]
runner = CliRunner()


def test_new_and_replay() -> None:
    result = runner.invoke(app, ["new", "Pan Tilt", "-d", "camera"])
    assert result.exit_code == 0 and "Created pan-tilt" in result.output
    assert Workspace().open("pan-tilt").load_project().description == "camera"
    stored = [e.model_dump(mode="json") for e in Workspace().open("pan-tilt").events.read()]
    first, second = (runner.invoke(app, ["replay", "pan-tilt", "--speed", "0", "--json"]) for _ in "ab")
    assert first.output == second.output
    assert [json.loads(line) for line in first.output.splitlines()] == stored
    text = runner.invoke(app, ["replay", "pan-tilt", "--since", "1", "--speed", "0"])
    assert "project.created" not in text.output and "agent.tool_call" in text.output


def test_errors_exit_nonzero() -> None:
    assert runner.invoke(app, ["replay", "missing"]).exit_code == 1
    assert runner.invoke(app, ["new", ""]).exit_code == 1


def test_schemas_export(tmp_path: Path) -> None:
    result = runner.invoke(
        app, ["schemas", "export", "--out", str(tmp_path / "s"), "--ts", str(tmp_path / "t")]
    )
    assert result.exit_code == 0
    assert (tmp_path / "s" / "Circuit.json").exists() and (tmp_path / "t" / "forge.ts").exists()


def _program(folder: Path, name: str, script: str) -> None:
    path = folder / name
    path.write_text(f"#!/bin/sh\n{script}\n")
    path.chmod(0o755)


def test_doctor(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("uv", "node", "pnpm", "ngspice", "bwrap"):
        _program(tmp_path, name, f"echo {name} 1.2.3")
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.setattr("ctypes.util.find_library", lambda name: "libngspice.so.0")
    good = runner.invoke(app, ["doctor"])
    assert good.exit_code == 0, good.output  # kicad-cli is missing, but optional
    assert "node 1.2.3" in good.output and "libngspice.so.0" in good.output and "optional" in good.output
    _program(tmp_path, "bwrap", '[ "$1" = --version ] || { echo no namespaces; exit 1; }; echo bwrap 1')
    blocked = runner.invoke(app, ["doctor"])
    assert blocked.exit_code == 1 and "no namespaces" in blocked.output
    (tmp_path / "ngspice").unlink()
    assert "not found on PATH" in runner.invoke(app, ["doctor"]).output


def test_serve_on_a_taken_port() -> None:
    with socket.socket() as other:
        other.bind(("127.0.0.1", 0))
        other.listen()
        port = other.getsockname()[1]
        result = runner.invoke(app, ["serve", "--port", str(port)])
    assert result.exit_code == 1
    expected = f"Port {port} is already used by another program. Try: forge serve --port 8770\n"
    assert result.output == expected


@pytest.fixture(scope="module")
def shared_server(tmp_path_factory: pytest.TempPathFactory) -> Iterator[tuple[str, dict[str, str]]]:
    """One `forge serve` process for this module, because starting it takes seconds."""
    root = tmp_path_factory.mktemp("server")
    env = {"FORGE_PROJECTS_DIR": str(root / "projects"), "FORGE_CONFIG_DIR": str(root / "config")}
    # A project whose agent was running when an earlier server crashed.
    crashed = Workspace(root / "projects").create("Crashed")
    crashed.events.append("agent.status", {"state": "running"}, "agent")
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    output = root / "output.txt"
    with output.open("w") as stdout:
        process = subprocess.Popen(
            [*FORGE, "serve", "--port", str(port)], env=os.environ | env, stdout=stdout
        )
    try:
        for _ in range(600):
            assert process.poll() is None, "the server exited"
            if f"Forge: http://127.0.0.1:{port} " in output.read_text():
                break
            time.sleep(0.1)
        else:
            pytest.fail("the server never printed its address")
        # The address is printed only once the server answers, so no retries here.
        assert httpx.get(f"http://127.0.0.1:{port}/api/projects").status_code == 200
        yield f"127.0.0.1:{port}", env
    finally:
        process.terminate()
        process.wait(15)


@pytest.fixture
def server(shared_server: tuple[str, dict[str, str]], monkeypatch: pytest.MonkeyPatch) -> str:
    """The server's address, with this test pointed at the server's folders. Use a new project name."""
    address, env = shared_server
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    return address


async def test_agent_over_stdio_is_seen_live_by_the_server(server: str) -> None:
    """The M0 demo: an MCP agent in its own process creates a project and the WebSocket shows it."""
    transport = StdioTransport(FORGE[0], [*FORGE[1:], "mcp"], env=dict(os.environ))
    async with Client(transport) as agent:
        names = {t.name for t in await agent.list_tools()}
        assert "project_create" in names
        await agent.call_tool("project_create", {"name": "Live"})
        with connect(f"ws://{server}/ws/projects/live?since=3") as stream:
            await agent.call_tool("project_get_status", {"project_id": "live"})
            event = json.loads(stream.recv(10))
    assert (event["type"], event["actor"], event["data"]["name"]) == (
        "agent.tool_call", "agent", "project_get_status",
    )  # fmt: skip


def test_slow_reader_does_not_block_others(server: str) -> None:
    events = Workspace().create("Big").events
    for _ in range(120):
        events.append("agent.message", {"text": "x" * 60_000}, "agent")
    url = f"ws://{server}/ws/projects/big?since=1"
    with connect(url, max_queue=1) as slow, connect(url) as fast:
        assert [json.loads(fast.recv(10))["seq"] for _ in range(120)] == list(range(2, 122))
        assert httpx.get(f"http://{server}/api/projects/big").status_code == 200
        assert [json.loads(slow.recv(10))["seq"] for _ in range(120)] == list(range(2, 122))


def test_serve_corrects_a_stale_agent_status(server: str) -> None:
    """A crash left "running" behind; nothing is running after a restart."""
    events = Workspace().open("crashed").events
    states: list[str] = []
    for _ in range(200):
        states = [e.data["state"] for e in events.read() if e.type == "agent.status"]
        if len(states) > 1:
            break
        time.sleep(0.05)
    assert states == ["running", "stopped"]


async def test_mcp_over_http(server: str) -> None:
    async with Client(f"http://{server}/mcp") as agent:
        await agent.call_tool("project_create", {"name": "Via HTTP"})
    assert "via-http" in [p["id"] for p in httpx.get(f"http://{server}/api/projects").json()]
    attack = httpx.post(f"http://{server}/mcp", json={}, headers={"origin": "https://evil.example"})
    assert attack.status_code == 403


async def test_waiting_agent_sees_the_decision_made_in_the_browser(server: str) -> None:
    """The user approves over REST while an MCP agent waits; other calls go on meanwhile."""
    options = [{"id": "a", "title": "A"}, {"id": "b", "title": "B"}]
    here = {"project_id": "gated"}
    waiting = asyncio.Event()

    async def on_progress(progress: float, total: float | None, message: str | None) -> None:
        waiting.set()

    async def call(name: str, /, **args: Any) -> dict[str, Any]:
        result = await agent.call_tool(name, args, progress_handler=on_progress)
        assert result.structured_content is not None
        return result.structured_content

    async with Client(f"http://{server}/mcp") as agent, httpx.AsyncClient() as browser:
        await call("project_create", name="Gated")
        made = await call("proposal_create", **here, title="t", options=options, recommended_option_id="a")
        proposal_id = made["proposal"]["id"]
        await call("workflow_request_approval", **here, proposal_id=proposal_id)
        wait = asyncio.create_task(call("decision_wait", **here))
        await asyncio.wait_for(waiting.wait(), 20)
        status = await call("project_get_status", **here)
        assert status["project"]["pending_gate"] == "G1" and not wait.done()
        body = {"decision": "approve", "proposal_id": proposal_id, "option_id": "b"}
        url = f"http://{server}/api/projects/gated/gates/G1/decision"
        assert (await browser.post(url, json=body)).status_code == 200
        result = await asyncio.wait_for(wait, 20)
        assert result["waiting"] is False and result["proposal"]["id"] == proposal_id
        assert (result["decision"]["decision"], result["decision"]["option_id"]) == ("approve", "b")
