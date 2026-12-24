from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def _own_key(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Never read or write the user's signing key."""
    monkeypatch.setenv("FORGE_CONFIG_DIR", str(tmp_path / "config"))
