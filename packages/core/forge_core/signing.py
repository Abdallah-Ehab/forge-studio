"""HMAC signatures for human decisions.

The key lives outside project folders, so an edited project file can't fake an approval. Known limit: a
local agent with shell access could read the key or call the REST endpoint itself.
"""

import hashlib
import hmac
import json
import os
import secrets
from pathlib import Path

from forge_core.schemas import Decision


def config_dir() -> Path:
    """`$FORGE_CONFIG_DIR`, or `~/.config/forge`."""
    return Path(os.environ.get("FORGE_CONFIG_DIR") or "~/.config/forge").expanduser()


def _key() -> bytes:
    path = config_dir() / "decision.key"
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f".{path.name}.{secrets.token_hex(4)}")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as handle:
            handle.write(secrets.token_bytes(32))
        try:
            os.link(tmp, path)  # fails if another process created the key first
        except FileExistsError:
            pass
        finally:
            tmp.unlink()
    return path.read_bytes()


def _signature(project_id: str, decision: Decision) -> str:
    fields = decision.model_dump(mode="json", exclude={"signature"})
    if decision.kind is None:
        del fields["kind"]  # decisions from before this field existed stay valid
    data = {"project_id": project_id, "decision": fields}
    return hmac.new(_key(), json.dumps(data, sort_keys=True).encode(), hashlib.sha256).hexdigest()


def sign(project_id: str, decision: Decision) -> Decision:
    return decision.model_copy(update={"signature": _signature(project_id, decision)})


def verify(project_id: str, decision: Decision) -> bool:
    return hmac.compare_digest(decision.signature, _signature(project_id, decision))
