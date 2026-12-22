"""The playbook covers every stage and only names tools that exist."""

import re

from fastmcp import Client
from forge_core.schemas import Stage
from forge_core.store import Workspace
from forge_mcp import build_server
from forge_orchestrator.agent import STAGE_PAGES
from forge_tools import all_tools, playbook

# The complete tool set. Not every tool exists yet.
PLANNED = set(
    """
    project_create project_get_status requirements_set proposal_create workflow_request_approval
    decision_get_latest parts_search parts_get calc_load_torque calc_motor_sizing calc_drivetrain
    calc_power_budget mechanism_list_options actuator_list_options circuit_add_component circuit_connect
    circuit_remove circuit_get circuit_validate spice_run spice_get_results kicad_export cad_create_part
    cad_update_part cad_get_part cad_render_views assembly_add_part assembly_add_joint
    assembly_check_interference cad_export mjsim_build_model mjsim_run_scenario mjsim_get_results
    outputs_generate_bom outputs_generate_guide outputs_bundle
    """.split()
)
# Not made yet.
M5 = {"outputs_generate_bom", "outputs_generate_guide", "outputs_bundle"}


def parameters() -> set[str]:
    """Every field name in the tools' inputs."""
    schemas = [spec.input_schema for spec in all_tools()]
    models = [model for s in schemas for model in (s, *s.get("$defs", {}).values())]
    return {name for model in models for name in model.get("properties", {})}


def named_tools() -> set[str]:
    """Everything the pages name in snake_case, except real tool parameters."""
    text = "\n".join(playbook.read(page) for page in playbook.pages())
    return set(re.findall(r"`([a-z][a-z0-9]*(?:_[a-z0-9]+)+)`", text)) - parameters()


def test_every_stage_has_pages() -> None:
    assert set(STAGE_PAGES) == set(Stage) - {Stage.AWAITING_APPROVAL}
    used = {page for pages in STAGE_PAGES.values() for page in pages}
    assert used | {"overview"} == set(playbook.pages())
    for page in playbook.pages():
        assert len(playbook.read(page)) > 500, f"{page} is a stub"


def test_named_tools_are_planned_or_exist() -> None:
    assert named_tools() <= PLANNED | {spec.name for spec in all_tools()}


def test_named_tools_exist() -> None:
    assert named_tools() - M5 <= {spec.name for spec in all_tools()}


async def test_served_over_mcp(tmp_path) -> None:  # type: ignore[no-untyped-def]
    async with Client(build_server(Workspace(tmp_path))) as client:
        for page in playbook.pages():
            content = await client.read_resource(f"forge://playbook/{page}")
            assert content[0].text == playbook.read(page)  # pyright: ignore[reportAttributeAccessIssue]
            result = await client.call_tool("playbook_read", {"page": page})
            assert result.structured_content and result.structured_content["text"] == playbook.read(page)
