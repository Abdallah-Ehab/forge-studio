"""Entry point inside the sandbox. Runs as a plain file; see sandbox.py."""

import json
import resource
import shutil
import sys
import traceback
from typing import Any


def _limit(kind: int, value: int) -> None:
    resource.setrlimit(kind, (value, value))


def _is_memory(exc: BaseException) -> bool:
    return isinstance(exc, MemoryError) or "bad_alloc" in str(exc) or "OutOfMemory" in type(exc).__name__


def main() -> int:
    with open("/job/job.json") as f:
        job: dict[str, Any] = json.load(f)
    limits = job["limits"]
    _limit(resource.RLIMIT_AS, limits["memory"])
    _limit(resource.RLIMIT_CPU, limits["cpu_s"])
    _limit(resource.RLIMIT_FSIZE, limits["file"])
    _limit(resource.RLIMIT_NPROC, limits["processes"])
    _limit(resource.RLIMIT_CORE, 0)

    report: dict[str, Any]
    try:
        scope: dict[str, Any] = {"__name__": "forge_part"}
        exec(compile(job["source"], "part.py", "exec"), scope)
        shape = scope["build"](**job["params"])

        # Imported late because it takes seconds, and a script that fails doesn't need it.
        from build123d import Compound, export_brep
        from build123d.topology import Shape

        shape = getattr(shape, "part", shape)  # accept a BuildPart
        if isinstance(shape, (list, tuple)):
            shape = Compound(children=list(shape))
        if not isinstance(shape, Shape):
            raise TypeError(f"build() must return a shape, not {type(shape).__name__}")
        if not shape.solids():
            raise ValueError("build() returned a shape without any solid")
        if job.get("measure"):
            from forge_mechanical.trial import try_out

            try_out(shape)
        export_brep(shape, "/tmp/out.brep")
        # The output is a bind-mounted file, so its content is replaced rather than the file itself.
        with open("/tmp/out.brep", "rb") as src, open("/job/out.brep", "wb") as dst:
            shutil.copyfileobj(src, dst)
        report = {"status": "ok"}
    except BaseException as exc:  # SystemExit from the script counts as a failure too
        report = {
            "status": "memory" if _is_memory(exc) else "error",
            "message": f"{type(exc).__name__}: {exc}",
            "traceback": traceback.format_exc()[-8000:],
        }
    with open("/job/report.json", "w") as f:
        json.dump(report, f)
    return 0 if report["status"] == "ok" else 1


if __name__ == "__main__":
    sys.exit(main())
