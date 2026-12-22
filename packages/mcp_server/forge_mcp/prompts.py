"""MCP prompts: the playbook entry points."""

from fastmcp import FastMCP
from forge_tools import playbook


def add_prompts(server: FastMCP) -> None:
    @server.prompt(name="forge_start_project", title="Start a Forge project")
    def start(description: str) -> str:
        """Start a new hardware project from a plain-language description."""
        return (
            f"{playbook.read('overview')}\n\n---\n\n"
            "Start a new Forge project following the process above. After each approval request, wait for "
            "the user's decision and continue by yourself. The user's description:\n\n"
            f"{description}"
        )

    @server.prompt(name="forge_resume", title="Resume a Forge project")
    def resume(project_id: str) -> str:
        """Continue an existing project from its current stage."""
        return (
            f"{playbook.read('overview')}\n\n---\n\n"
            f"Resume the Forge project with project_id `{project_id}`. Read its status and latest decision "
            "first. If a gate is pending, wait for the user's decision; then continue from the current stage."
        )
