"""Compiles Arduino sketches with the user's own `arduino-cli`, if it's installed.

A sketch can `#include` any file that the compiler can read, and agents write sketches. So the compiler runs
in the same kind of sandbox as the scripts for 3D parts: no network, no home, no projects. It sees the sketch,
the installed boards and the user's Arduino libraries, all read-only.
"""

import json
import os
import shutil
import subprocess
import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal

from forge_core.errors import Cancelled, SandboxViolation, ValidationFailed
from forge_core.schemas import Model
from forge_mechanical.sandbox import bwrap_path, isolation
from pydantic import Field

from forge_tools.arduino_libraries import MissingLibrary, missing_libraries

WALL_S = 90
MEMORY = 4 * 1024**3
MAX_OUTPUT = 32 * 1024**2
MAX_PROBLEMS = 20
_BOX = "/job"


class CodeProblem(Model):
    severity: Literal["error", "warning"]
    message: str
    line: int | None = Field(description="In the sketch; None if the problem is in another file")
    column: int | None = None
    file: str | None = Field(default=None, description="The other file, such as a library")


class CodeCheck(Model):
    ok: bool = Field(description="True if the sketch compiles. That doesn't mean it does what it should")
    problems: list[CodeProblem]
    missing: list[MissingLibrary] = Field(
        default_factory=list,
        description="Libraries that the user has to install. Tell them the command; never run it yourself",
    )
    program_used: int | None = Field(default=None, description="Bytes of the board's program memory")
    program_max: int | None = None
    memory_used: int | None = Field(default=None, description="Bytes of variables that always exist")
    memory_max: int | None = None


def _folders(cli: str) -> tuple[Path, Path]:
    """Where the installed boards are, and the user's sketchbook."""

    def folder(name: str) -> Path:
        # One by one: with ARDUINO_DIRECTORIES_USER set, the answer for all of them has only that one.
        ask = [cli, "config", "get", f"directories.{name}", "--json"]
        return Path(json.loads(subprocess.run(ask, capture_output=True, text=True, timeout=20).stdout))

    try:
        return folder("data"), folder("user")
    except (OSError, subprocess.TimeoutExpired, ValueError, TypeError) as exc:
        raise ValidationFailed("arduino-cli doesn't answer as expected; try a newer version") from exc


def _command(bwrap: str, cli: str, data: Path, user: Path, sketch: Path, out: Path, board: str) -> list[str]:
    cmd = isolation(bwrap)
    # Not the whole folder: its settings can hold a password for a proxy.
    for name in ("packages", "package_index.json"):
        cmd += ["--ro-bind", str((data / name).resolve()), f"{_BOX}/data/{name}"]
    if (libraries := user / "libraries").is_dir():
        cmd += ["--ro-bind", str(libraries.resolve()), f"{_BOX}/user/libraries"]
    settings = {
        "HOME": "/tmp",
        "PATH": "/usr/bin",
        "LANG": "C.UTF-8",
        "ARDUINO_DIRECTORIES_DATA": f"{_BOX}/data",
        "ARDUINO_DIRECTORIES_USER": f"{_BOX}/user",
        "ARDUINO_DIRECTORIES_DOWNLOADS": "/tmp/downloads",
        "ARDUINO_UPDATER_ENABLE_NOTIFICATION": "false",
        "ARDUINO_METRICS_ENABLED": "false",
    }
    for name, value in settings.items():
        cmd += ["--setenv", name, value]
    return [
        *cmd,
        *("--ro-bind", str(Path(cli).resolve()), f"{_BOX}/arduino-cli"),
        *("--ro-bind", str(sketch), f"{_BOX}/sketch/{sketch.name}"),
        *("--bind", str(out), f"{_BOX}/out"),
        *("--chdir", "/tmp", "--", "/usr/bin/prlimit"),
        *(f"--as={MEMORY}", f"--cpu={WALL_S}", f"--fsize={MAX_OUTPUT}"),
        *(f"{_BOX}/arduino-cli", "compile", "-b", board, "--build-path", "/tmp/build"),
        *("--output-dir", f"{_BOX}/out"),
        *("--warnings", "default", "--json", f"{_BOX}/sketch/{sketch.name}"),
    ]


def compile_sketch(
    name: str, code: str, board: str, cancelled: Callable[[], bool] = lambda: False
) -> CodeCheck:
    """Compile a sketch for a board such as `arduino:avr:uno`. Nothing is kept."""
    return build_sketch(name, code, board, cancelled)[0]


def build_sketch(
    name: str, code: str, board: str, cancelled: Callable[[], bool] = lambda: False
) -> tuple[CodeCheck, str | None]:
    """The same, with the program as Intel HEX if it compiles."""
    cli = shutil.which("arduino-cli")
    if cli is None:
        raise ValidationFailed(
            "checking code needs the free program arduino-cli, which isn't installed. Get it from "
            "https://arduino.github.io/arduino-cli, then restart Forge",
            {"reason": "no_compiler"},
        )
    bwrap = bwrap_path()
    if bwrap is None:
        raise SandboxViolation("bwrap (bubblewrap) isn't installed, so code can't be compiled safely")
    core = ":".join(board.split(":")[:2])
    data, user = _folders(cli)
    if (
        not (data / "packages" / Path(*core.split(":")[:1]) / "hardware" / core.split(":")[1]).is_dir()
        or not (data / "package_index.json").is_file()
    ):
        raise ValidationFailed(
            f"arduino-cli doesn't know this board yet. Run once: arduino-cli core install {core}",
            {"reason": "no_board"},
        )
    with tempfile.TemporaryDirectory(prefix="forge-sketch-") as tmp:
        sketch, answer, out = Path(tmp) / name, Path(tmp) / "answer.json", Path(tmp) / ".out"
        sketch.mkdir()
        out.mkdir()
        (sketch / f"{name}.ino").write_text(code, encoding="utf-8")
        start = time.monotonic()
        with answer.open("wb") as sink:
            process = subprocess.Popen(
                _command(bwrap, cli, data, user, sketch, out, board),
                stdin=subprocess.DEVNULL, stdout=sink, stderr=subprocess.STDOUT, env={},
            )  # fmt: skip
            try:
                while process.poll() is None:
                    if cancelled():
                        raise Cancelled("checking the code was cancelled")
                    if time.monotonic() - start > WALL_S:
                        raise ValidationFailed(f"compiling took longer than {WALL_S} s, so it was stopped")
                    time.sleep(0.02)
            finally:
                if process.poll() is None:
                    process.kill()  # --die-with-parent ends everything in the sandbox
                    process.wait()
        text = answer.read_text(encoding="utf-8", errors="replace")
        check, program = _read(text, f"{name}.ino"), out / f"{name}.ino.hex"
        for problem in check.problems:
            check.missing += missing_libraries(problem.message, code, user / "libraries")
        # The sandbox could write here, so don't follow a link out of it.
        if not check.ok or program.is_symlink() or not program.is_file():
            return check, None
        return check, program.read_text(encoding="ascii", errors="replace")


def program_of(name: str, code: str, board: str, cancelled: Callable[[], bool] = lambda: False) -> str:
    """The program of a sketch, to run it. Raises ValidationFailed if it doesn't compile."""
    check, program = build_sketch(name, code, board, cancelled)
    if program is not None:
        return program
    why = " ".join(m.help for m in check.missing)
    raise ValidationFailed(
        why or "the code has mistakes, so it can't run; firmware_check lists them",
        {"problems": [p.model_dump() for p in check.problems]},
    )


def _read(text: str, sketch: str) -> CodeCheck:
    try:
        said: dict[str, Any] = json.loads(text)
        result = said.get("builder_result") or {}
        problems = [_problem(d, sketch) for d in result.get("diagnostics") or []]
        sizes = {s["name"]: s for s in result.get("executable_sections_size") or []}
        ok = said["success"] is True
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        raise ValidationFailed("the compiler stopped unexpectedly", {"output": text[-2000:]}) from exc
    if not ok and not any(p.severity == "error" for p in problems):
        # Such as a program that is too large, or a missing function that only the last step notices.
        why = str(said.get("compiler_err") or said.get("error") or "").strip()
        problems.append(CodeProblem(severity="error", message=why[-1000:] or "It can't be built.", line=None))
    problems.sort(key=lambda p: p.severity)
    program, memory = sizes.get("text", {}), sizes.get("data", {})
    return CodeCheck(
        ok=ok,
        problems=problems[:MAX_PROBLEMS],
        program_used=program.get("size"),
        program_max=program.get("max_size"),
        memory_used=memory.get("size"),
        memory_max=memory.get("max_size"),
    )


def _problem(found: dict[str, Any], sketch: str) -> CodeProblem:
    file = os.path.basename(str(found.get("file", "")))
    here = file == sketch
    return CodeProblem(
        severity="warning" if found.get("severity") == "WARNING" else "error",
        message=str(found.get("message", "")).split("\n")[0][:500],
        line=found.get("line") if here else None,
        column=found.get("column") if here else None,
        file=None if here else file or None,
    )
