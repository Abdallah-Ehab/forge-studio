"""Put a program on a real Arduino that hangs on a USB cable. Only a person can do this, from the Code tab:
it is the one place where Forge changes something outside the computer."""

import json
import os
import shutil
import subprocess
import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from forge_core.errors import Cancelled, ValidationFailed
from forge_core.schemas import Model, Ref
from pydantic import Field

from forge_tools.arduino import program_of
from forge_tools.firmware import code_for
from forge_tools.registry import ToolContext, tool

_LIST_S, _UPLOAD_S = 20, 90
_SILENT = "attempt 2 of"
"""avrdude says this after about 12 s without any answer. It would go on for a minute."""
_OLD_NANO = "arduino:avr:nano:cpu=atmega328old"


class ConnectedBoard(Model):
    port: str = Field(description="Such as /dev/ttyACM0 or COM3")
    name: str | None = Field(description="What the board says it is. Many cheap ones don't say")
    board: str | None = Field(description="The same for the compiler, such as arduino:avr:uno")
    problem: str | None = Field(default=None, description="Why Forge can't use it yet, and what to do")


class UploadPortsIn(Model):
    pass


class UploadPortsOut(Model):
    boards: list[ConnectedBoard]


class FirmwareUploadIn(Model):
    ref: Ref = Field(description="The board in the circuit, such as U1")
    port: str = Field(description="Where the real one is, from firmware_ports", max_length=200)
    revision: str = Field(description="Of the code that the person saw, so that nothing newer is uploaded")


class FirmwareUploadOut(Model):
    port: str
    message: str


def _cli() -> str:
    cli = shutil.which("arduino-cli")
    if cli is None:
        raise ValidationFailed(
            "uploading needs the free program arduino-cli, which isn't installed. Get it from "
            "https://arduino.github.io/arduino-cli, then restart Forge",
            {"reason": "no_compiler"},
        )
    return cli


def _closed(port: str) -> str | None:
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
    ask = [_cli(), "board", "list", "--json"]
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
                    port=address, name=match.get("name"), board=match.get("fqbn"), problem=_closed(address)
                )
            )
    except (OSError, subprocess.TimeoutExpired, ValueError, KeyError, TypeError, AttributeError) as exc:
        raise ValidationFailed("arduino-cli couldn't look for boards; try a newer version of it") from exc
    return out


def _send(program: str, name: str, board: str, port: str, cancelled: Callable[[], bool]) -> str | None:
    """Upload a program in Intel HEX. Returns what went wrong, or None."""
    with tempfile.TemporaryDirectory(prefix="forge-upload-") as tmp:
        file, log = Path(tmp) / f"{name}.ino.hex", Path(tmp) / "log.txt"
        file.write_text(program, encoding="ascii")
        command = [_cli(), "upload", "-b", board, "-p", port, "--input-file", str(file), "--verify"]
        start = time.monotonic()
        with log.open("wb") as sink:
            # A group of its own, because arduino-cli starts another program that holds the port.
            process = subprocess.Popen(
                command, stdin=subprocess.DEVNULL, stdout=sink, stderr=subprocess.STDOUT,
                start_new_session=True,
            )  # fmt: skip
            try:
                while process.poll() is None:
                    if cancelled():
                        raise Cancelled("the upload was stopped. Upload again before you use the board")
                    if time.monotonic() - start > _UPLOAD_S:
                        return "timeout"
                    if _SILENT in log.read_text(encoding="utf-8", errors="replace"):
                        return "no answer"
                    time.sleep(0.1)
            finally:
                if process.poll() is None:
                    _stop(process)
        said = log.read_text(encoding="utf-8", errors="replace")
        return None if process.returncode == 0 else said.strip()[-1500:] or "no answer"


def _stop(process: "subprocess.Popen[bytes]") -> None:
    if os.name == "posix":
        import signal

        os.killpg(process.pid, signal.SIGKILL)
    else:
        process.kill()
    process.wait()


def _explain(said: str, port: str) -> str:
    low = said.lower()
    if "permission denied" in low or "access is denied" in low:
        return (
            _closed(port) or f"The computer doesn't let Forge use {port}. Close other programs that use it."
        )
    if "busy" in low:
        return f"Another program uses {port}. Close the Serial Monitor of the Arduino IDE, then try again."
    if "signature" in low and ("expected" in low or "mismatch" in low or "wrong" in low):
        return "The chip on this board isn't the one that the code was made for."
    if "no such file" in low or "cannot find the file" in low:
        return f"Nothing is on {port} any more. Is the cable still plugged in?"
    if "verif" in low and ("mismatch" in low or "error" in low):
        return "The board didn't keep the program correctly. Try again, and try another cable."
    return (
        "The board doesn't answer. Try another USB cable, because some only charge. Disconnect the wires on "
        "pins 0 and 1. Then press the board's reset button and try again."
    )


@tool(
    name="firmware_ports",
    title="Look for boards",
    read_only=True,
    destructive=False,
    long_running=True,
    recorded=False,
    for_app=True,
)
def firmware_ports(ctx: ToolContext, inp: UploadPortsIn) -> UploadPortsOut:
    """The boards that hang on this computer's USB cables."""
    return UploadPortsOut(boards=connected_boards())


@tool(
    name="firmware_upload",
    title="Upload to the board",
    read_only=False,
    destructive=True,
    any_stage=True,  # it changes nothing in the project, and only a person can start it
    long_running=True,
    for_app=True,
)
def firmware_upload(ctx: ToolContext, inp: FirmwareUploadIn) -> FirmwareUploadOut:
    """Put the saved program on a real board. It replaces the one that is there, and starts at once."""
    if ctx.actor != "user":
        raise ValidationFailed("only the user can upload to a real board, with the button in the Code tab")
    code = code_for(ctx.project, inp.ref)
    if code.revision != inp.revision:
        raise ValidationFailed("the code has changed since you looked at it. Read it, then upload again")
    there = next((b for b in connected_boards() if b.port == inp.port), None)
    if there is None:
        raise ValidationFailed(f"nothing is on {inp.port} any more. Is the cable still plugged in?")
    if there.problem:
        raise ValidationFailed(there.problem)
    if there.board and there.board != code.board:
        raise ValidationFailed(
            f"the board on {inp.port} is an {there.name}, but {inp.ref} in the circuit is another kind. "
            "Nothing was uploaded"
        )
    ctx.progress(0.1, "compiling", record=False)
    program = program_of(inp.ref, code.text, code.board, lambda: ctx.cancelled)
    said: str | None = None
    # Older Nanos and most copies listen at another speed, and nothing tells which one this is.
    for board in (code.board, *([_OLD_NANO] if code.board == "arduino:avr:nano" else [])):
        ctx.progress(0.5, "uploading", record=False)
        said = _send(program, inp.ref, board, inp.port, lambda: ctx.cancelled)
        if said is None:
            break
    if said is not None:
        raise ValidationFailed(_explain(said, inp.port), {"output": said})
    return FirmwareUploadOut(
        port=inp.port, message=f"The program is on the board at {inp.port}, and it runs now."
    )
