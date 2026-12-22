"""The real `forge` command, except that `serve` uses the UI build in FORGE_E2E_DIST, not apps/web/dist."""

import os
import tempfile
from pathlib import Path

import forge_cli.main as cli

with tempfile.TemporaryDirectory(prefix="forge-e2e-root-") as root:
    web = Path(root) / "apps" / "web"
    web.mkdir(parents=True)
    (web / "dist").symlink_to(os.environ["FORGE_E2E_DIST"], target_is_directory=True)
    cli.REPO_ROOT = Path(root)
    cli.app()
