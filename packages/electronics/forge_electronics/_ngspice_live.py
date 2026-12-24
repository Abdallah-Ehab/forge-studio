"""Keeps one simulation going, step by step. Started as a separate process by `live.py`.

ngspice asks for the value of every "external" source at each point in time that it calculates. If it asks for
a time that isn't allowed yet, the answer waits. So the simulation stands still until the next step is known,
without being stopped or started again, and capacitors and motors keep their state.

Every line on stdin and stdout is a JSON object.
First:  {"netlist": text, "vectors": [name], "sources": {name: level}, "dt": seconds per sample}  (no answer)
Then:   {"until": time, "edges": [[time, source, level, how long the change takes], ...]}
Answer: {"t": time, "samples": base64 of 32-bit floats, row by row, "last": [the value of each vector now]}
        or {"error": what ngspice said}
A sample is the mean over the time around it, so that fast signals show their average.

With "shafts" in the first line, motors turn joints meanwhile; `_shafts.py` describes them. Then every message
may have "frozen", what holds for the joints from now on, and every answer has "shafts", what they did.
No numpy or Forge imports here.
"""

import base64
import importlib.util
import json
import os
import re
import signal
import sys
import threading
from array import array
from pathlib import Path
from queue import SimpleQueue
from typing import Any

import cffi

CDEF = """
typedef struct { char *name; double creal, cimag; _Bool is_scale, is_complex; } vecvalues;
typedef struct { int veccount, vecindex; vecvalues **vecsa; } vecvaluesall;
typedef int (SendChar)(char *, int, void *);
typedef int (SendStat)(char *, int, void *);
typedef int (ControlledExit)(int, _Bool, _Bool, int, void *);
typedef int (SendData)(vecvaluesall *, int, int, void *);
typedef int (SendInitData)(void *, int, void *);
typedef int (BGThreadRunning)(_Bool, int, void *);
typedef int (GetVSRCData)(double *, double, char *, int, void *);
typedef int (GetISRCData)(double *, double, char *, int, void *);
typedef int (GetSyncData)(double, double *, double, int, int, int, void *);
int ngSpice_Init(SendChar *, SendStat *, ControlledExit *, SendData *, SendInitData *,
                 BGThreadRunning *, void *);
int ngSpice_Init_Sync(GetVSRCData *, GetISRCData *, GetSyncData *, int *, void *);
int ngSpice_Command(char *);
int ngSpice_Circ(char **);
"""
_TINY = 1e-12
_BAD = re.compile(
    r"\berror\b|singular matrix|unknown|not found|undefined|timestep too small|no such", re.IGNORECASE
)


class Source:
    """A level that changes along straight lines."""

    def __init__(self, level: float) -> None:
        self.points = [(0.0, level)]  # time, level; before and between them straight lines

    def change(self, t: float, level: float, over: float) -> None:
        old = self.points[-1][1]
        t = max(t, self.points[-1][0] + _TINY)
        self.points += [(t, old), (t + over, level)]

    def at(self, t: float) -> float:
        points = self.points
        if t >= points[-1][0]:
            return points[-1][1]
        for (t0, v0), (t1, v1) in zip(points, points[1:], strict=False):
            if t < t1:
                return v0 + (v1 - v0) * max(0.0, t - t0) / (t1 - t0)
        return points[-1][1]

    def forget(self, t: float) -> None:
        """Drop what lies before the point just before t."""
        while len(self.points) > 1 and self.points[1][0] < t:
            del self.points[0]


class Live:
    def __init__(self, job: dict[str, Any]) -> None:
        self.names: list[str] = job["vectors"]
        self.sources = {name: Source(level) for name, level in job["sources"].items()}
        self.known: dict[bytes, Any] = {name.encode(): s.at for name, s in self.sources.items()}
        self.at: dict[Any, Any] = {}  # the same by the address of the name, which stays
        self.asked = -1.0
        self.level: dict[Any, float] = {}  # of each source at the time `asked`
        self.shafts: Any = None
        if job.get("shafts"):
            self.shafts = shafts_of(job["shafts"])
            self.felt = [(name, self.names.index(name)) for name in self.shafts.feels]
            self.before: dict[str, float] = {}
            for name in self.shafts.sources:
                self.known[name.encode()] = lambda t, name=name: self.shafts.level(name, t)
        self.dt: float = job["dt"]
        self.state = threading.Condition()
        self.until = 0.0
        self.waiting = False
        self.ended = False
        self.corners: list[float] = []  # moments that a step must not jump over
        self.log: list[str] = []
        self.order: list[int] | None = None
        self.t = 0.0
        self.now: list[float] = []
        self.sums = [0.0] * len(self.names)
        self.count = 0  # finished samples
        self.samples = array("f")

    # --- Called by ngspice, in its own thread

    def value(self, out: Any, t: float, name: Any, *_: Any) -> int:
        """ngspice asks some 50 times for every step that it takes, so this has to be short."""
        if t != self.asked:
            if t > self.until + _TINY:
                self.rest(t)
            self.asked = t
            self.level.clear()
        level = self.level.get(name)
        if level is None:
            at = self.at.get(name)
            if at is None:
                at = self.at[name] = self.known[FFI.string(name).lower()]
            level = self.level[name] = at(t)
        out[0] = level
        return 0

    def rest(self, t: float) -> None:
        """Wait until it may go beyond `until`, as far as t."""
        with self.state:
            while t > self.until + _TINY / 2:
                # Again after every wake-up: the next step may end before this time too.
                self.waiting = True
                self.state.notify_all()
                self.state.wait()
            self.waiting = False

    def limit(self, t: float, delta: Any, _old: float, _redo: int, _id: int, place: int, _user: Any) -> int:
        """Make the next step end exactly at the next corner, or where it has to wait. ngspice asks before
        every step (`place` 0), and again when it has worked one out. Before the step is the best time to wait
        for what comes next: its length can still follow from that, so it needn't begin with a tiny one."""
        if t >= self.until - _TINY:
            if place:
                return 0  # it asks again before the step
            self.rest(t + 2 * _TINY)  # also if it ended a rounding error too early
        if self.shafts:
            delta[0] = min(delta[0], self.shafts.longest())
        end = self.until
        for corner in self.corners:
            if corner > t + _TINY:
                end = min(end, corner)
                break
        left = end - t
        if delta[0] >= left:
            delta[0] = left
        elif 2 * delta[0] > left:  # no tiny step at the end, because the next ones grow from it
            delta[0] = left / 2
        return 0

    def data(self, values: Any, *_: Any) -> int:
        found = values.vecsa
        if self.order is None:
            index = {FFI.string(found[k].name).decode().lower(): k for k in range(values.veccount)}
            self.order = [index["time"], *(index[n] for n in self.names)]
        t, *new = (found[k].creal for k in self.order)
        if not self.now:
            self.now = new
            if self.shafts:
                self.before = {name: new[n] for name, n in self.felt}
            return 0
        t0, old = self.t, self.now
        if self.shafts and t > t0:
            self.asked = -1.0
            felt = {name: new[n] for name, n in self.felt}
            self.shafts.go(t, self.before or felt, felt)
            self.before = felt
        while t > (edge := (self.count + 0.5) * self.dt):
            part = (edge - t0) / (t - t0)
            there = [a + (b - a) * part for a, b in zip(old, new, strict=True)]
            half = (edge - t0) / 2
            width = self.dt if self.count else self.dt / 2
            self.samples.extend(
                (s + (a + b) * half) / width for s, a, b in zip(self.sums, old, there, strict=True)
            )
            self.sums = [0.0] * len(self.names)
            self.count += 1
            t0, old = edge, there
        half = (t - t0) / 2
        self.sums = [s + (a + b) * half for s, a, b in zip(self.sums, old, new, strict=True)]
        self.t, self.now = t, new
        return 0

    def text(self, line: Any, *_: Any) -> int:
        self.log.append(FFI.string(line).decode(errors="replace"))
        del self.log[:-200]
        return 0

    def thread(self, stopped: bool, *_: Any) -> int:
        if stopped:
            with self.state:
                self.ended = True
                self.state.notify_all()
        return 0

    # --- Called by the main thread

    def step(self, until: float, edges: list[list[Any]], frozen: Any = None) -> Any:
        with self.state:
            if frozen:
                self.shafts.frozen(frozen)
            for t, name, level, over in edges:
                self.sources[name].change(t, level, over)
                self.corners += [t, t + over]
            self.corners = sorted(c for c in self.corners if c > self.t)
            for source in self.sources.values():
                source.forget(self.t - 1e-3)
            self.until = until
            self.asked = -1.0
            self.waiting = False
            self.state.notify_all()
            self.state.wait_for(lambda: self.waiting or self.ended)
        if self.ended:
            said = [line.removeprefix("stderr ").strip() for line in self.log if _BAD.search(line)]
            return {"error": said[0] if said else "ngspice stopped"}
        samples, self.samples = self.samples, array("f")
        out = {"t": until, "samples": base64.b64encode(samples.tobytes()).decode(), "last": self.now}
        return {**out, "shafts": self.shafts.report()} if self.shafts else out


def shafts_of(job: dict[str, Any]) -> Any:
    """`python -I` doesn't find the file next to this one by itself."""
    path = Path(__file__).with_name("_shafts.py")
    spec = importlib.util.spec_from_file_location("_shafts", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.Shafts(job)


FFI: Any = cffi.FFI()


def read(lines: "SimpleQueue[str]") -> None:
    """In its own thread, so that this process ends when Forge is gone, whatever it's waiting for."""
    for line in sys.stdin:
        lines.put(line)
    os._exit(0)


def main() -> None:
    signal.signal(signal.SIGINT, signal.SIG_IGN)  # Ctrl+C is for Forge, and Forge ends this process
    FFI.cdef(CDEF)
    try:
        lib = FFI.dlopen("libngspice.so.0")
    except OSError:
        lib = FFI.dlopen("libngspice.so")
    said: SimpleQueue[str] = SimpleQueue()
    threading.Thread(target=read, args=(said,), daemon=True).start()
    job = json.loads(said.get())
    live = Live(job)
    callbacks = [
        FFI.callback("SendChar", live.text),
        FFI.callback("SendStat", lambda *_: 0),
        FFI.callback("ControlledExit", lambda *_: live.thread(True)),
        FFI.callback("SendData", live.data),
        FFI.callback("SendInitData", lambda *_: 0),
        FFI.callback("BGThreadRunning", live.thread),
    ]
    lib.ngSpice_Init(*callbacks, FFI.NULL)
    number = FFI.new("int *", 0)
    more = [
        FFI.callback("GetVSRCData", live.value),
        FFI.callback("GetISRCData", lambda *_: 0),
        FFI.callback("GetSyncData", live.limit),
    ]
    lib.ngSpice_Init_Sync(*more, number, FFI.NULL)
    lines = [FFI.new("char[]", line.encode()) for line in job["netlist"].splitlines() if line.strip()]
    lib.ngSpice_Circ(FFI.new("char *[]", [*lines, FFI.NULL]))
    lib.ngSpice_Command(b"bg_run")
    while True:
        print(json.dumps(live.step(**json.loads(said.get()))), flush=True)


if __name__ == "__main__":
    try:
        main()
    finally:  # nobody reads the answers any more, or something is wrong
        os._exit(1)  # a normal exit waits for ngspice forever, or lets its own cleanup crash the process
