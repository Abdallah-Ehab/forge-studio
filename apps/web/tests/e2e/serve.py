"""The real `forge` command, except that `serve` uses the UI build in FORGE_E2E_DIST, not apps/web/dist.

With FORGE_E2E_AGENT set, the built-in agent is there too, and answers from a script instead of a model.
"""

import json
import os
import tempfile
from pathlib import Path

import forge_cli.main as cli
from forge_orchestrator import service
from forge_orchestrator.fake import ScriptedProvider, say


def assess():
    """Assess the draft as the playbook says: read, look, operate the button, put it back, answer."""
    seen = {}

    def operate(messages):
        opened, compared = (json.loads(r.text) for r in messages[-1].tool_results)
        seen["changes"] = compared["changes"]
        seen["button"] = next(c for c in opened["controls"] if c["kind"] == "button")
        return simulate(True)

    def simulate(value):
        return say("", ("bench_simulate", {"changes": [{"control": seen["button"]["id"], "value": value}]}))

    def put_back(messages):
        seen["problems"] = json.loads(messages[-1].tool_results[0].text)["problems"]
        return simulate(seen["button"]["value"])

    def answer(messages):
        return say(f"Wrong: {'; '.join(seen['problems'])}. You changed: {'; '.join(seen['changes'])}")

    yield say("", ("playbook_read", {"page": "assessment"}))
    yield say("", ("bench_open", {}), ("bench_compare", {}))
    yield operate
    yield put_back
    yield answer


if os.environ.get("FORGE_E2E_AGENT"):
    scripted = ScriptedProvider(assess())
    service.configured_provider = lambda role, choice: scripted

with tempfile.TemporaryDirectory(prefix="forge-e2e-root-") as root:
    web = Path(root) / "apps" / "web"
    web.mkdir(parents=True)
    (web / "dist").symlink_to(os.environ["FORGE_E2E_DIST"], target_is_directory=True)
    cli.REPO_ROOT = Path(root)
    cli.app()
