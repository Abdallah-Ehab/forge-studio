"""The MCP server over the real registry and project store."""

# pyright: reportAttributeAccessIssue=false, reportOptionalSubscript=false, reportOptionalMemberAccess=false

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
from fastmcp import Client
from fastmcp.client.transports import StdioTransport
from forge_core.store import Workspace
from forge_mcp import build_server
from forge_tools import all_tools


@pytest.fixture
def workspace(tmp_path: Path) -> Workspace:
    return Workspace(tmp_path / "projects")


async def test_exposes_the_whole_registry(workspace: Workspace) -> None:
    async with Client(build_server(workspace)) as client:
        listed = {tool.name: tool for tool in await client.list_tools()}
    assert listed.keys() == {spec.name for spec in all_tools() if not spec.for_app}
    for spec in (s for s in all_tools() if not s.for_app):
        tool = listed[spec.name]
        assert tool.title and tool.description
        assert tool.annotations.readOnlyHint is spec.read_only
        assert tool.annotations.destructiveHint is spec.destructive
        # Descriptions state facts. Instructions to the agent belong in the playbook.
        assert not re.search(
            r"\b(you must|you should|always call|never call|important:)", tool.description, re.I
        )


async def test_real_stdio_session_creates_a_project(workspace: Workspace) -> None:
    env = {**os.environ, "FORGE_PROJECTS_DIR": str(workspace.root)}
    transport = StdioTransport(sys.executable, ["-m", "forge_mcp"], env=env, keep_alive=False)
    async with Client(transport) as client:
        created = await client.call_tool("project_create", {"name": "Pan tilt"})
        project_id = created.structured_content["project"]["id"]
        status = await client.call_tool("project_get_status", {"project_id": project_id})
        assert status.structured_content["project"]["stage"] == "INTAKE"
        read = await client.read_resource(f"forge://projects/{project_id}")
        assert json.loads(read[0].text)["name"] == "Pan tilt"
        missing = await client.call_tool("project_get_status", {"project_id": "nope"}, raise_on_error=False)
        assert missing.structured_content["code"] == "NotFound"

    events = list(workspace.open(project_id).events.read())
    assert {e.type for e in events} >= {"project.created", "agent.tool_call", "agent.tool_result"}
    assert {e.actor for e in events} == {"agent"}


NOISY_SERVER = """
import os
from forge_mcp import RegistryBackend, serve_stdio

real = RegistryBackend.call_tool

def noisy(*args, **kwargs):
    print("from Python")
    os.write(1, b"from a C library\\n")
    os.system("echo from a child process")
    return real(*args, **kwargs)

RegistryBackend.call_tool = noisy
serve_stdio()
"""


def test_only_the_protocol_reaches_stdout(workspace: Workspace) -> None:
    """Includes what native libraries print at exit, such as nanobind's leak report."""
    hello = {
        "protocolVersion": "2025-06-18",
        "capabilities": {},
        "clientInfo": {"name": "test", "version": "1"},
    }
    messages = [
        {"id": 1, "method": "initialize", "params": hello},
        {"method": "notifications/initialized"},
        {"id": 2, "method": "tools/call", "params": {"name": "project_list", "arguments": {}}},
    ]
    server = subprocess.Popen(
        [sys.executable, "-c", NOISY_SERVER],
        env={**os.environ, "FORGE_PROJECTS_DIR": str(workspace.root)},
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    assert server.stdin and server.stdout
    for message in messages:
        server.stdin.write(json.dumps({"jsonrpc": "2.0", **message}) + "\n")
    server.stdin.flush()
    lines = []
    while not lines or json.loads(lines[-1]).get("id") != 2:
        lines.append(server.stdout.readline())  # an empty or stray line fails to parse
    rest, errors = server.communicate(timeout=30)  # closes stdin, which ends the server
    for line in rest.splitlines():
        json.loads(line)
    assert server.returncode == 0
    for source in ("from Python", "from a C library", "from a child process"):
        assert source in errors


async def test_no_tool_can_get_past_a_pending_gate(
    workspace: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("forge_tools.project.DECISION_WAIT_S", 0.01)
    async with Client(build_server(workspace)) as client:
        created = await client.call_tool("project_create", {"name": "gate"})
        project_id = created.structured_content["project"]["id"]
        proposal = {
            "title": "Concepts",
            "options": [{"id": "a", "title": "A"}, {"id": "b", "title": "B"}],
            "recommended_option_id": "a",
        }
        made = await client.call_tool("proposal_create", {"project_id": project_id, **proposal})
        proposal_id = made.structured_content["proposal"]["id"]
        await client.call_tool(
            "workflow_request_approval", {"project_id": project_id, "proposal_id": proposal_id}
        )
        store = workspace.open(project_id)
        assert store.load_project().pending_gate == "G1"

        guesses = {
            "proposal_id": proposal_id,
            "gate": "G1",
            "decision": "approve",
            "option_id": "a",
            **proposal,
        }
        for tool in await client.list_tools():
            accepted = {k: v for k, v in guesses.items() if k in tool.inputSchema["properties"]}
            if "project_id" in tool.inputSchema["properties"]:
                accepted["project_id"] = project_id
            for args in (accepted, {**guesses, "project_id": project_id}):
                await client.call_tool(tool.name, args, raise_on_error=False)

        project = store.load_project()
        assert (project.stage, project.pending_gate) == ("AWAITING_APPROVAL", "G1")
        assert project.approved_gates == {} and store.list_decisions() == []
