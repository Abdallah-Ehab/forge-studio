"""Checks that the programs Forge relies on are installed and work."""

import ctypes.util
import shutil
import subprocess
from collections.abc import Callable
from dataclasses import dataclass


@dataclass(frozen=True)
class Check:
    name: str
    purpose: str
    required: bool
    ok: bool
    detail: str


def _output(*command: str) -> tuple[bool, str]:
    """Whether the command succeeded, and its first line of output or the reason it failed."""
    if shutil.which(command[0]) is None:
        return False, "not found on PATH"
    try:
        done = subprocess.run(command, capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, str(exc)
    lines = [line.strip(" *") for line in (done.stdout + done.stderr).splitlines()]
    first = next((line for line in lines if line), "")
    return done.returncode == 0, first or f"exit code {done.returncode}"


def _version(command: str) -> Callable[[], tuple[bool, str]]:
    return lambda: _output(command, "--version")


def _libngspice() -> tuple[bool, str]:
    found = ctypes.util.find_library("ngspice")
    return found is not None, found or "shared library not found"


def _bwrap() -> tuple[bool, str]:
    """Being installed isn't enough: some systems forbid the user namespaces it needs."""
    ok, version = _output("bwrap", "--version")
    if not ok:
        return ok, version
    works, reason = _output("bwrap", "--unshare-all", "--ro-bind", "/", "/", "true")
    return works, version if works else f"installed but can't create a sandbox: {reason}"


CHECKS: tuple[tuple[str, str, bool, Callable[[], tuple[bool, str]]], ...] = (
    ("uv", "Python environment", True, _version("uv")),
    ("node", "web UI", True, _version("node")),
    ("pnpm", "web UI", True, _version("pnpm")),
    ("ngspice", "circuit simulation", True, _version("ngspice")),
    ("libngspice", "circuit simulation", True, _libngspice),
    ("bwrap", "sandbox for generated code", True, _bwrap),
    ("arduino-cli", "checking Arduino code", False, lambda: _output("arduino-cli", "version")),
    ("kicad-cli", "KiCad checks and files for circuit boards", False, _version("kicad-cli")),
)


def run_checks() -> list[Check]:
    return [Check(name, purpose, required, *probe()) for name, purpose, required, probe in CHECKS]
