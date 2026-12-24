"""A circuit that is simulated while somebody operates it, for as long as they like."""

import base64
import contextlib
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
from collections.abc import Mapping, Sequence
from pathlib import Path
from queue import Empty, Queue
from typing import Any

import numpy as np
from forge_core.errors import SimFailed
from forge_core.schemas import Circuit, ParamValue, PinId, Ref
from forge_core.units import q

from forge_electronics.netlist import Analysis, Builder, OpenSteps, Stimulus, word_of
from forge_electronics.ngspice import Array

SAMPLE_S = 0.005
MAX_S = 600.0
"""ngspice remembers every point, so a run can't go on for ever."""
_WORKER = Path(__file__).with_name("_ngspice_live.py")
_ANSWER_S = 30.0
STATES = ("off", "low", "high", "pullup")


class LiveCircuit:
    """Use it in a `with` block, or call `close`. It begins settled, with every pin in `pins` as an input."""

    def __init__(
        self,
        circuit: Circuit,
        changing: Mapping[tuple[Ref, str], ParamValue],
        pins: Sequence[tuple[Ref, PinId]],
    ) -> None:
        """`changing` are the parameters that may be changed, with their values now."""

        def states(ref: Ref, pin: PinId) -> tuple[Stimulus | None, ...]:
            kinds = ("low", "high", "pullup")
            return (None, *(Stimulus(ref=ref, pin=pin, kind=k) for k in kinds))

        self._steps = OpenSteps((), {k: (v,) for k, v in changing.items()}, {p: states(*p) for p in pins})
        # The models of a short run are the exact ones. The real length goes in below.
        analysis = Analysis(stop_time=q(0.5, "s"), averaged=False)
        self._builder = Builder(circuit, analysis, self._steps, unfinished=True)
        self.netlist = self._builder.build()
        self.channels = list(self.netlist.channels)
        used = [v.lower() for v in self.netlist.channels.values() if v is not None]
        self._vectors = list(dict.fromkeys(used))
        saved = " ".join(v if v.endswith("#branch") else f"v({v})" for v in self._vectors)
        # Several times fewer steps for PWM than usual, and the current of a motor still agrees within 3 %.
        loose = "reltol=5e-3 abstol=1e-8 vntol=1e-5 trtol=20"
        exact = self.netlist.text.replace("reltol=1e-3 abstol=1e-9 vntol=1e-6", loose)
        # A source that nothing hangs on, because ngspice only waits when it asks for a source.
        clock = "v_forge_clock forge_clock 0 dc 0 external\nr_forge_clock forge_clock 0 1k"
        run = f"\n{clock}\n.save {saved}\n.tran {SAMPLE_S} {MAX_S} 0 {SAMPLE_S}\n"
        text = re.sub(r"\n\.tran .*\n", lambda _: run, exact)
        self.t = 0.0
        self._folder = tempfile.TemporaryDirectory(prefix="forge-live-")
        self._process = subprocess.Popen(
            [sys.executable, "-I", str(_WORKER)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            cwd=self._folder.name,
            env={**os.environ, "HOME": self._folder.name},  # without the user's own .spiceinit
        )
        self._answers: Queue[bytes] = Queue()
        threading.Thread(target=self._listen, daemon=True).start()
        sources = {"v_forge_clock": 0.0} | {name: v[0] for name, v in self._steps.sources.items()}
        self._tell({"netlist": text, "vectors": self._vectors, "sources": sources, "dt": SAMPLE_S})
        self.changing = {k for k in changing if self._setting(k[0]) in sources}
        """The parameters that really can change. A sensor's reading means nothing to the circuit."""
        self.last = self._go(0.0, [])[1]
        """The value of every channel now."""

    def __enter__(self) -> "LiveCircuit":
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def close(self) -> None:
        self._process.kill()
        self._process.wait()
        for stream in (self._process.stdin, self._process.stdout):
            if stream:
                with contextlib.suppress(OSError):
                    stream.close()
        self._folder.cleanup()

    def _listen(self) -> None:
        assert self._process.stdout is not None
        with contextlib.suppress(ValueError):  # closed while reading
            for line in self._process.stdout:
                self._answers.put(line)
        self._answers.put(b"")

    def _tell(self, message: dict[str, Any]) -> None:
        assert self._process.stdin is not None
        with contextlib.suppress(BrokenPipeError, ValueError):  # the missing answer says it
            self._process.stdin.write(json.dumps(message).encode() + b"\n")
            self._process.stdin.flush()

    # --- Changes ---

    def pin_edges(self, t: float, ref: Ref, pin: PinId, state: str) -> list[list[Any]]:
        """What to pass to `step` when a pin becomes `off`, `low`, `high` or `pullup`."""
        word = f"{self._builder.words[ref]}_{word_of(pin)}"
        n = STATES.index(state)
        return [
            [t, f"v_{word}_{end}", self._steps.sources[f"v_{word}_{end}"][n], 1e-7] for end in ("en", "dc")
        ]

    def _setting(self, ref: Ref) -> str:
        return f"vx_{self._builder.words[ref]}_setting"

    def value_edges(self, t: float, ref: Ref, name: str, value: ParamValue) -> list[list[Any]]:
        """The same for a parameter, such as the position of a switch."""
        instance = next(c for c in self._builder.circuit.components if c.ref == ref)
        level = self._builder.level_of(instance, self._builder.parts[ref], name, value)
        return [[t, self._setting(ref), level, 1e-5]]

    # --- Time ---

    def step(self, until: float, edges: list[list[Any]]) -> Array:
        """Go on until this time. Returns the new samples: a row for each `SAMPLE_S`, a column per channel."""
        rows, self.last = self._go(until, edges)
        self.t = until
        return rows

    def _go(self, until: float, edges: list[list[Any]]) -> tuple[Array, dict[str, float]]:
        self._tell({"until": until, "edges": sorted(edges)})
        try:
            line = self._answers.get(timeout=_ANSWER_S)
        except Empty:
            raise SimFailed("the circuit took too long to calculate") from None
        said = json.loads(line) if line else {"error": "ngspice crashed"}
        if "error" in said:
            raise SimFailed(f"ngspice reported: {said['error']}")
        found = np.frombuffer(base64.b64decode(said["samples"]), "<f4").reshape(-1, len(self._vectors))
        column = {v: n for n, v in enumerate(self._vectors)}
        rows = np.zeros((len(found), len(self.channels)), dtype="<f4")
        last = {}
        for n, name in enumerate(self.channels):
            vector = self.netlist.channels[name]
            if vector is None:
                last[name] = 0.0
                continue
            rows[:, n] = found[:, column[vector.lower()]]
            last[name] = said["last"][column[vector.lower()]]
        return rows, last
