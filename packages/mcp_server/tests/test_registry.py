"""The MCP server over the real registry and project store."""

# pyright: reportAttributeAccessIssue=false, reportOptionalSubscript=false, reportOptionalMemberAccess=false

import json
import os
import re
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
    assert listed.keys() == {spec.name for spec in all_tools()}
    for spec in all_tools():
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


async def test_no_tool_can_get_past_a_pending_gate(workspace: Workspace) -> None:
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
