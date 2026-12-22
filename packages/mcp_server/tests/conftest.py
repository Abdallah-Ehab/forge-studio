import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

from stub_backend import StubBackend  # noqa: E402  # pyright: ignore[reportMissingImports]


@pytest.fixture
def backend(tmp_path: Path) -> StubBackend:
    return StubBackend(tmp_path)
