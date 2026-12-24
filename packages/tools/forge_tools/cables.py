"""The boards on this computer's USB cables."""

import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

from forge_core.errors import ValidationFailed
from forge_core.schemas import Model
from pydantic import Field

_LIST_S = 20


class ConnectedBoard(Model):
    port: str = Field(description="Such as /dev/ttyACM0 or COM3")
    name: str | None = Field(description="What the board says it is. Many cheap ones don't say")
    board: str | None = Field(description="The same for the compiler, such as arduino:avr:uno")
    problem: str | None = Field(default=None, description="Why Forge can't use it yet, and what to do")


def arduino_cli() -> str:
    cli = shutil.which("arduino-cli")
    if cli is None:
        raise ValidationFailed(
            "uploading needs the free program arduino-cli, which isn't installed. Get it from "
            "https://arduino.github.io/arduino-cli, then restart Forge",
            {"reason": "no_compiler"},
        )
    return cli


def closed_port(port: str) -> str | None:
    """Why this user can't open the port. On Linux it belongs to a group, whose name differs."""
    path = Path(port)
    if os.name != "posix" or not path.exists() or os.access(path, os.R_OK | os.W_OK):
        return None
    try:
        group = path.group()
    except (KeyError, OSError):
        group = None
    if group in (None, "root"):
        return f"Your user account may not use {port}."
    return (
        f"Your user account may not use {port} yet. Type this in a terminal, once, then log out and in "
        f'again: sudo usermod -aG {group} "$USER"'
    )


def connected_boards() -> list[ConnectedBoard]:
    ask = [arduino_cli(), "board", "list", "--json"]
    try:
        done = subprocess.run(ask, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=_LIST_S)
        found: list[dict[str, Any]] = json.loads(done.stdout).get("detected_ports") or []
        out: list[ConnectedBoard] = []
        for item in found:
            port = item["port"]
            # Without a USB number it is a socket of the computer itself, not something on a cable.
            if port.get("protocol") != "serial" or not (port.get("properties") or {}).get("vid"):
                continue
            match = next(iter(item.get("matching_boards") or []), {})
            address = port["address"]
            out.append(
                ConnectedBoard(
                    port=address,
                    name=match.get("name"),
                    board=match.get("fqbn"),
                    problem=closed_port(address),
                )
            )
    except (OSError, subprocess.TimeoutExpired, ValueError, KeyError, TypeError, AttributeError) as exc:
        raise ValidationFailed("arduino-cli couldn't look for boards; try a newer version of it") from exc
    return out
