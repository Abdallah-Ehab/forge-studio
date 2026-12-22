import ast
import os
import subprocess
import sys
import sysconfig
import time
from pathlib import Path

import numpy as np
import pytest
from forge_core.errors import Cancelled, SandboxViolation, ValidationFailed
from forge_core.units import q
from forge_mechanical import sandbox
from forge_mechanical.sandbox import SandboxLimits, run_script

BOX = """
from build123d import Box

def build(width=10.0, height=5.0, count=1):
    print("hello")
    return Box(width, width, height)
"""


def isolated(source: str, limits: SandboxLimits | None = None):
    """Skip the import check, so that only the OS isolation is under test."""
    return sandbox._run_isolated(source, {}, limits or SandboxLimits(), lambda: False)


def test_builds_a_part_with_units_converted():
    result = run_script(BOX, {"width": q("2 cm"), "count": 3})
    assert sum(s.volume for s in result.shape.solids()) == pytest.approx(20 * 20 * 5)
    assert "hello" in result.stdout


def test_non_geometric_parameter_is_rejected():
    with pytest.raises(ValidationFailed, match="width"):
        run_script(BOX, {"width": q("2 kg")})


@pytest.mark.parametrize(
    "line",
    [
        "import os",
        "import socket",
        "from subprocess import run",
        "from . import x",
        "import numpy, sys",
        "import forge_mechanical.sandbox",
        "x = __import__('os')",
        "x = open('/etc/passwd')",
        "x = eval('1')",
        "x = ().__class__",
    ],
)
def test_import_check(line: str):
    with pytest.raises(SandboxViolation):
        run_script(f"{line}\n{BOX}")


def test_script_errors_are_reported_not_treated_as_violations():
    with pytest.raises(ValidationFailed, match="ZeroDivisionError") as info:
        run_script("def build():\n    return 1 / 0\n")
    assert "part.py" in info.value.details["traceback"]
    with pytest.raises(ValidationFailed, match="must define"):
        run_script("x = 1")
    with pytest.raises(ValidationFailed, match="must return a shape"):
        run_script("def build():\n    return 3\n")


# --- The isolation on its own, with the import check bypassed -------------------------------------


def test_network_is_unreachable():
    with pytest.raises(ValidationFailed, match="(?i)unreachable"):
        isolated("import socket\ndef build():\n    socket.create_connection(('1.1.1.1', 53), timeout=3)\n")


def test_host_loopback_is_unreachable():
    import socket

    with socket.socket() as server:
        server.bind(("127.0.0.1", 0))
        server.listen()
        port = server.getsockname()[1]
        with pytest.raises(ValidationFailed, match="ConnectionRefused"):
            isolated(f"import socket\ndef build():\n    socket.create_connection(('127.0.0.1', {port}))\n")


def seen_by_script(body: str) -> str:
    """What a script manages to print. It then fails on purpose, so build123d is never imported."""
    lines = "".join(f"    {line}\n" for line in body.splitlines())
    with pytest.raises(ValidationFailed, match="ZeroDivisionError") as info:
        isolated(f"import glob, os\ndef build():\n{lines}    1 / 0\n")
    return info.value.details["output"]


def test_host_files_are_invisible(tmp_path: Path):
    secret = tmp_path / "secret.txt"
    secret.write_text("secret")
    repo = Path(__file__).parents[3] / "pyproject.toml"
    hidden = [secret, repo, Path("/etc/passwd")]
    assert all(p.exists() for p in hidden)
    assert seen_by_script(f"print([os.path.exists(p) for p in {[str(p) for p in hidden]}])") == (
        "[False, False, False]\n"
    )


def test_home_directory_is_invisible():
    """API keys and Forge's signing key live here. Only the Python environment may show through."""
    home = Path.home().resolve()
    allowed = [Path(sys.base_prefix).resolve(), Path(sysconfig.get_path("purelib")).resolve()]
    out = seen_by_script(f"""\
allowed = {[str(p) for p in allowed]}
for folder, folders, files in os.walk({str(home)!r}):
    folders[:] = [f for f in folders if os.path.join(folder, f) not in allowed]
    for f in files:
        print("FILE", os.path.join(folder, f))
    if not folders and not files and not any(a.startswith(folder + "/") for a in allowed):
        print("FOLDER", folder)
print("done", os.path.expanduser("~"))""")
    assert out == "done /tmp\n"


def test_cannot_write_outside(tmp_path: Path):
    target = tmp_path / "x"
    with pytest.raises(ValidationFailed, match="FileNotFoundError"):
        isolated(f"def build():\n    open({str(target)!r}, 'w')\n")
    for path in ("/usr/x", "/forge/forge_mechanical/x", os.path.join(np.__path__[0], "x")):
        with pytest.raises(ValidationFailed, match="(?i)read-only"):
            isolated(f"def build():\n    open({path!r}, 'w')\n")


def test_environment_is_not_inherited(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("SECRET_API_KEY", "k3y-value")
    out = seen_by_script("""\
print(sorted(os.environ))
found = [open(p, "rb").read() for p in glob.glob("/proc/[0-9]*/environ")]
print(len(found) >= 2, any(b"SECRET" in e or b"k3y-value" in e for e in found))""")
    names, processes = out.splitlines()
    assert ast.literal_eval(names) == sorted(
        ["HOME", "LANG", "OPENBLAS_NUM_THREADS", "PATH", "PWD", "PYTHONDONTWRITEBYTECODE", "PYTHONPATH"]
    )
    assert processes == "True False"


def test_time_limit_ends_every_process():
    marker = "987654.25"
    start = time.monotonic()
    source = f"import subprocess\ndef build():\n    subprocess.run(['sleep', '{marker}'])\n"
    with pytest.raises(SandboxViolation, match="time limit") as info:
        isolated(source, SandboxLimits(wall_s=1))
    assert info.value.details["reason"] == "timeout"
    assert time.monotonic() - start < 5
    time.sleep(0.3)
    assert subprocess.run(["pgrep", "-f", marker], capture_output=True).returncode == 1


def test_memory_limit():
    with pytest.raises(SandboxViolation, match="memory limit") as info:
        run_script("def build():\n    return bytearray(6 * 1024**3)\n")
    assert info.value.details["reason"] == "memory"


def test_process_and_file_limits():
    forks = """
import subprocess
def build():
    keep = [subprocess.Popen(["sleep", "30"]) for _ in range(200)]
"""
    with pytest.raises(ValidationFailed, match="BlockingIOError"):
        isolated(forks)
    with pytest.raises(ValidationFailed, match="OSError"):
        isolated("def build():\n    open('/job/out.brep', 'wb').write(bytes(200 * 1024**2))\n")


def test_forged_output_is_rejected():
    source = """
import os
def build():
    open("/job/report.json", "w").write('{"status": "ok"}')
    open("/job/out.brep", "w").write("not a brep")
    os._exit(0)
"""
    with pytest.raises(ValidationFailed, match="readable geometry"):
        isolated(source)


def test_refuses_without_bwrap(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(sandbox, "bwrap_path", lambda: None)
    with pytest.raises(SandboxViolation, match="bwrap") as info:
        run_script(BOX)
    assert info.value.details["reason"] == "no_bwrap"


def test_cancel():
    with pytest.raises(Cancelled):
        run_script(BOX, cancelled=lambda: True)
