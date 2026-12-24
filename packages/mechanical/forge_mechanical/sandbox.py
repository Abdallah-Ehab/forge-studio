"""Runs AI-written build123d scripts in an isolated subprocess.

A script defines ``build(...)`` with keyword parameters and returns one shape. Lengths arrive as floats in
mm and angles as floats in degrees; dimensionless values arrive unchanged.

What contains the script is bubblewrap (``bwrap``): new user, mount, PID, IPC, UTS and network namespaces.
Without ``bwrap`` scripts are refused.

Contained:
- Network: there is no interface other than an isolated loopback.
- Files: it sees read-only ``/usr``, the Python environment and this package. Home, project folders and
  environment variables are not visible. It can write to a size-limited tmpfs and to two output files.
- Resources: wall time, CPU time, address space per process, process count and file size.

Not contained:
- There is no seccomp filter, so a kernel vulnerability reachable from a user namespace could be exploited.
- The memory limit is per process, not per group; up to ``MAX_PROCESSES`` processes could each use it.
- Installed Python packages are readable. Don't store secrets among them.
- The output BREP is parsed by OpenCascade outside the sandbox, so it is untrusted input to that parser.

The import allowlist gives early, readable errors. It is not a security boundary: Python can bypass it.
"""

import ast
import json
import os
import shutil
import subprocess
import sys
import sysconfig
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import forge_core
from build123d import import_brep
from build123d.topology import Shape
from forge_core.errors import Cancelled, SandboxViolation, ValidationFailed
from forge_core.schemas import Params
from forge_core.units import Quantity

ALLOWED_IMPORTS = {
    "build123d",
    "collections",
    "dataclasses",
    "enum",
    "forge_mechanical.stdlib",
    "functools",
    "itertools",
    "math",
    "numpy",
    "typing",
}
FORBIDDEN_NAMES = {
    "__builtins__", "__import__", "breakpoint", "compile", "delattr", "eval", "exec", "getattr", "globals",
    "input", "locals", "open", "setattr", "vars",
}  # fmt: skip
MAX_PROCESSES = 32
_OUTPUT_TAIL = 4000


@dataclass(frozen=True)
class SandboxLimits:
    """Process limits, in seconds and MiB."""

    wall_s: float = 60
    memory_mb: int = 4096
    file_mb: int = 128


@dataclass(frozen=True)
class ScriptResult:
    shape: Shape
    stdout: str
    duration_s: float


def bwrap_path() -> str | None:
    return shutil.which("bwrap")


def check_script(source: str) -> None:
    """Reject syntax errors, imports outside the allowlist and obvious escape hatches."""
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError) as exc:
        raise ValidationFailed(f"script does not parse: {exc}") from exc

    problems: list[str] = []
    for node in ast.walk(tree):
        line = getattr(node, "lineno", 0)
        if isinstance(node, ast.Import):
            modules = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            modules = ["." * node.level + (node.module or "")]
        else:
            modules = []
            if isinstance(node, ast.Name) and node.id in FORBIDDEN_NAMES:
                problems.append(f"line {line}: {node.id!r} is not allowed")
            elif isinstance(node, ast.Attribute) and node.attr.startswith("__"):
                problems.append(f"line {line}: attribute {node.attr!r} is not allowed")
        problems += [f"line {line}: import of {m!r} is not allowed" for m in modules if not _allowed(m)]
    if problems:
        raise SandboxViolation(
            "script uses something the sandbox does not allow: " + "; ".join(problems),
            {"problems": problems, "allowed_imports": sorted(ALLOWED_IMPORTS)},
        )
    if not any(isinstance(n, ast.FunctionDef) and n.name == "build" for n in tree.body):
        raise ValidationFailed("script must define a top-level function build(...) that returns a shape")


def _allowed(module: str) -> bool:
    return any(module == name or module.startswith(name + ".") for name in ALLOWED_IMPORTS)


def plain_params(params: Params) -> dict[str, Any]:
    """Convert quantities to the plain numbers build123d uses: mm and degrees."""
    out: dict[str, Any] = {}
    for name, value in params.items():
        if not isinstance(value, Quantity):
            out[name] = value
        elif value.is_compatible("mm"):
            out[name] = value.m_as("mm")
        elif value.is_compatible("deg"):
            out[name] = value.m_as("deg")
        else:
            raise ValidationFailed(f"parameter {name!r} must be a length, an angle or dimensionless")
    return out


def run_script(
    source: str,
    params: Params | None = None,
    limits: SandboxLimits | None = None,
    cancelled: Callable[[], bool] = lambda: False,
) -> ScriptResult:
    """Check the script, run it isolated and return the shape it built."""
    check_script(source)
    return _run_isolated(source, plain_params(params or {}), limits or SandboxLimits(), cancelled)


def open_untrusted(
    source: str,
    file: Path,
    params: Params | None = None,
    limits: SandboxLimits | None = None,
    cancelled: Callable[[], bool] = lambda: False,
) -> ScriptResult:
    """Run one of Forge's own scripts on a file that anybody may have made. The script reads it as /job/input.
    The shape that it returns was measured inside, so that nothing in it can stop Forge itself."""
    return _run_isolated(source, plain_params(params or {}), limits or SandboxLimits(), cancelled, file)


def isolation(bwrap: str) -> list[str]:
    """The start of a command that runs without network, home, projects or environment variables."""
    cmd = [
        bwrap,
        *("--unshare-all", "--unshare-user", "--disable-userns", "--die-with-parent", "--new-session"),
        *("--cap-drop", "ALL", "--clearenv"),
        *("--ro-bind", "/usr", "/usr"),
    ]
    for link in ("/lib", "/lib64", "/bin", "/sbin"):
        if os.path.islink(link):
            cmd += ["--symlink", os.readlink(link), link]
        elif os.path.isdir(link):
            cmd += ["--ro-bind", link, link]
    return [
        *cmd,
        *("--ro-bind-try", "/etc/ld.so.cache", "/etc/ld.so.cache"),
        *("--proc", "/proc", "--dev", "/dev"),
        *("--size", str(256 * 1024 * 1024), "--tmpfs", "/tmp"),
    ]


def _command(bwrap: str, job: Path, brep: Path, report: Path, file: Path | None) -> list[str]:
    runner = Path(__file__).with_name("_sandbox_runner.py")
    package = Path(__file__).parent
    # The base interpreter is used directly: a virtual environment's python is a chain of symlinks.
    base = Path(sys.base_prefix).resolve()
    python = base / "bin" / f"python{sys.version_info.major}.{sys.version_info.minor}"
    site = Path(sysconfig.get_path("purelib")).resolve()
    cmd = [*isolation(bwrap), "--ro-bind-try", "/etc/fonts", "/etc/fonts"]
    for folder in (base, site):
        if not folder.is_relative_to("/usr"):
            cmd += ["--ro-bind", str(folder), str(folder)]
    own = []
    if file:  # one of Forge's own scripts, which measures as Forge does
        core = Path(forge_core.__file__).parent
        own = ["--ro-bind", str(file.resolve()), "/job/input", "--ro-bind", str(core), "/forge/forge_core"]
    cmd += [
        *("--ro-bind", str(package), "/forge/forge_mechanical"),
        *("--ro-bind", str(runner), "/job/runner.py"),
        *("--ro-bind", str(job), "/job/job.json"),
        *own,
        *("--bind", str(brep), "/job/out.brep"),
        *("--bind", str(report), "/job/report.json"),
        *("--chdir", "/tmp"),
        *("--setenv", "HOME", "/tmp", "--setenv", "PATH", "/usr/bin", "--setenv", "LANG", "C.UTF-8"),
        *("--setenv", "OPENBLAS_NUM_THREADS", "1", "--setenv", "PYTHONDONTWRITEBYTECODE", "1"),
        # -S skips .pth files, which would otherwise add the editable workspace packages.
        *("--setenv", "PYTHONPATH", f"{site}:/forge"),
        *("--", str(python), "-S", "/job/runner.py"),
    ]
    return cmd


def _run_isolated(
    source: str,
    params: dict[str, Any],
    limits: SandboxLimits,
    cancelled: Callable[[], bool],
    file: Path | None = None,
) -> ScriptResult:
    """Run without the import check. Tests call this directly, to prove that the isolation holds alone."""
    bwrap = bwrap_path()
    if bwrap is None:
        raise SandboxViolation(
            "bwrap (bubblewrap) is not installed, so scripts can't be isolated and won't be run",
            {"reason": "no_bwrap"},
        )
    with tempfile.TemporaryDirectory(prefix="forge-sandbox-") as tmp:
        folder = Path(tmp)
        job, brep, report, log = (folder / n for n in ("job.json", "out.brep", "report.json", "log"))
        settings = {
            "cpu_s": int(limits.wall_s) + 1,
            "memory": limits.memory_mb * 1024 * 1024,
            "file": limits.file_mb * 1024 * 1024,
            "processes": MAX_PROCESSES,
        }
        job.write_text(
            json.dumps({"source": source, "params": params, "limits": settings, "measure": file is not None})
        )
        brep.touch()
        report.touch()

        start = time.monotonic()
        with log.open("wb") as sink:
            process = subprocess.Popen(
                _command(bwrap, job, brep, report, file),
                stdin=subprocess.DEVNULL,
                stdout=sink,
                stderr=subprocess.STDOUT,
                env={},
            )
            try:
                while process.poll() is None:
                    if cancelled():
                        raise Cancelled("script run was cancelled")
                    if time.monotonic() - start > limits.wall_s:
                        raise SandboxViolation(
                            f"script exceeded the time limit of {limits.wall_s:g} s", {"reason": "timeout"}
                        )
                    time.sleep(0.05)
            finally:
                if process.poll() is None:
                    process.kill()  # bwrap is PID 1's parent; --die-with-parent ends the whole namespace
                    process.wait()
        duration = time.monotonic() - start
        output = _tail(log)
        _raise_for(_read_report(report), process.returncode, output, limits)
        try:
            shape = import_brep(str(brep))
        except Exception as exc:
            raise ValidationFailed("the script did not produce readable geometry") from exc
        return ScriptResult(shape, output, duration)


def _tail(path: Path) -> str:
    with path.open("rb") as f:
        f.seek(max(0, path.stat().st_size - _OUTPUT_TAIL))
        return f.read().decode(errors="replace")


def _read_report(path: Path) -> dict[str, Any]:
    # The script could have written this file itself, so its content is untrusted.
    if path.stat().st_size > 100_000:
        return {}
    try:
        data = json.loads(path.read_text(errors="replace"))
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def _raise_for(report: dict[str, Any], returncode: int, output: str, limits: SandboxLimits) -> None:
    status = report.get("status")
    if status == "ok" and returncode == 0:
        return
    details = {"output": output, "traceback": str(report.get("traceback", ""))[-_OUTPUT_TAIL:]}
    if status == "memory":
        raise SandboxViolation(
            f"script exceeded the memory limit of {limits.memory_mb} MiB", details | {"reason": "memory"}
        )
    if status == "error":
        raise ValidationFailed(f"script failed: {str(report.get('message', ''))[:1000]}", details)
    raise SandboxViolation(
        f"script process ended abnormally (exit status {returncode})", details | {"reason": "crash"}
    )
