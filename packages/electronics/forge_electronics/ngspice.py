"""Runs netlists in an isolated ngspice worker process, with progress and cancellation."""

import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

import numpy as np
from forge_core.errors import Cancelled, SimFailed

Array = np.ndarray[Any, np.dtype[Any]]

_WORKER = Path(__file__).with_name("_ngspice_worker.py")
# Return codes mean nothing, so these lines decide. A failed gmin step alone is fine: ngspice then
# tries other methods, and a run that really failed doesn't reach its end time.
_BAD = re.compile(
    r"\berror\b|singular matrix|ignored|can't find|unknown|not found|undefined|timestep too small|aborted"
    r"|no such|simulation interrupted",
    re.IGNORECASE,
)


def failure_lines(log: list[str]) -> list[str]:
    """Log lines that mean the run can't be trusted."""
    seen: dict[str, None] = {}
    for line in log:
        if _BAD.search(line):
            seen.setdefault(line.removeprefix("stderr ").removeprefix("stdout ").strip())
    return list(seen)


def run_ngspice(
    netlist: str,
    *,
    stop_time: float | None = None,
    on_progress: Callable[[float], None] | None = None,
    is_cancelled: Callable[[], bool] | None = None,
    timeout: float = 300.0,
) -> Mapping[str, Array]:
    """Run a netlist and return its vectors by lower-case name.

    Raises SimFailed unless the log is clean and, for a transient, the results reach `stop_time`.
    """
    with tempfile.TemporaryDirectory(prefix="forge-spice-") as folder:
        source, output = Path(folder, "in.cir"), Path(folder, "out.bin")
        source.write_text(netlist)
        process = subprocess.Popen(
            [sys.executable, "-I", str(_WORKER), str(source), str(output)],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            cwd=folder,
            # Results must not depend on the user's own .spiceinit. (ngSpice_nospiceinit crashes ngspice 47.)
            env={**os.environ, "HOME": folder},
        )
        messages: list[dict[str, Any]] = []
        errors: list[str] = []
        readers = [
            threading.Thread(target=_read_messages, args=(process.stdout, messages), daemon=True),
            threading.Thread(target=lambda: errors.append(process.stderr.read()), daemon=True),  # type: ignore[union-attr]
        ]
        for reader in readers:
            reader.start()
        deadline = time.monotonic() + timeout
        try:
            while process.poll() is None:
                if is_cancelled and is_cancelled():
                    raise Cancelled("the simulation was cancelled")
                if time.monotonic() > deadline:
                    raise SimFailed(
                        f"ngspice was stopped after {timeout:g} s; shorten the run or raise max_step"
                    )
                if on_progress and stop_time and messages and "t" in messages[-1]:
                    on_progress(min(1.0, messages[-1]["t"] / stop_time))
                time.sleep(0.02)
        finally:
            if process.poll() is None:
                process.kill()
            process.wait()
            for reader in readers:
                reader.join(timeout=5)
        final = messages[-1] if messages else {}
        if process.returncode != 0 or "log" not in final or not output.exists():
            detail = {"exit_code": process.returncode, "stderr": "".join(errors)[-2000:]}
            raise SimFailed("ngspice crashed", detail)
        problems = failure_lines(final["log"])
        vectors: dict[str, Array] = {}
        with open(output, "rb") as data:
            for name, length, is_complex in final["vectors"]:
                vectors[name] = np.fromfile(data, np.complex128 if is_complex else np.float64, length)
        if any("transient op started" in line.lower() for line in final["log"]):
            # ngspice's last resort: a short transient, whose end needn't be a steady state.
            raise SimFailed(
                "ngspice found no operating point; for a transient, set supply_rise_time to start from 0 V"
            )
        if problems:
            hint = ""
            if "timestep too small" in problems[0].lower():
                hint = (
                    ". The solver got stuck at a fast change; try a different supply_rise_time or a smaller "
                    "max_step, and check the parts on the net it names"
                )
            raise SimFailed(f"ngspice reported: {problems[0]}{hint}", {"log": problems[:20]})
        if not vectors:
            raise SimFailed("ngspice returned no results", {"log": final["log"][-20:]})
        if stop_time is not None:
            reached = float(vectors["time"][-1]) if "time" in vectors else 0.0
            if reached < stop_time * (1 - 1e-6):
                raise SimFailed(f"the simulation stopped at {reached:g} s of {stop_time:g} s")
        return vectors


def _read_messages(stream: Any, messages: list[dict[str, Any]]) -> None:
    for line in stream:
        try:
            messages.append(json.loads(line))
        except ValueError:
            continue
