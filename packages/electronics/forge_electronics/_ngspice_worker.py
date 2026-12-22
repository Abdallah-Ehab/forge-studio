"""Runs one netlist in libngspice. Started as a separate process by `ngspice.py`.

Usage: python _ngspice_worker.py NETLIST OUTPUT. Prints one JSON object per line: {"t": seconds} while
running, then {"log": [...], "vectors": [[name, length, is_complex], ...]}. OUTPUT holds those vectors one
after another, as native doubles. No numpy or Forge imports here: they would take most of a small run's time.
"""

import json
import os
import sys
import threading
import time
from pathlib import Path
from typing import Any

import cffi

CDEF = """
typedef struct { double re, im; } ngcomplex_t;
typedef struct { char *v_name; int v_type; short v_flags; double *v_realdata; ngcomplex_t *v_compdata;
                 int v_length; } vector_info;
typedef int (SendChar)(char *, int, void *);
typedef int (SendStat)(char *, int, void *);
typedef int (ControlledExit)(int, _Bool, _Bool, int, void *);
typedef int (BGThreadRunning)(_Bool, int, void *);
int ngSpice_Init(SendChar *, SendStat *, ControlledExit *, void *, void *, BGThreadRunning *, void *);
int ngSpice_Command(char *);
int ngSpice_Circ(char **);
vector_info *ngGet_Vec_Info(char *);
char *ngSpice_CurPlot(void);
char **ngSpice_AllVecs(char *);
_Bool ngSpice_running(void);
int ngSpice_LockRealloc(void);
int ngSpice_UnlockRealloc(void);
"""


def _say(**data: Any) -> None:
    print(json.dumps(data), flush=True)


def _text(ffi: Any, pointer: Any) -> str:
    return ffi.string(pointer).decode(errors="replace")


def _load(ffi: Any) -> Any:
    """The loader knows where each Linux distribution keeps libraries. The name without a number is often
    only there with development packages."""
    try:
        return ffi.dlopen("libngspice.so.0")
    except OSError:
        return ffi.dlopen("libngspice.so")


def main(netlist: Path, output: Path) -> None:
    ffi = cffi.FFI()
    ffi.cdef(CDEF)
    lib = _load(ffi)
    log: list[str] = []

    def on_text(text: Any, _id: int, _user: Any) -> int:
        log.append(_text(ffi, text))
        return 0

    def on_exit(status: int, *_: Any) -> int:
        log.append(f"stderr Error: ngspice gave up with status {status}")
        return 0

    started = threading.Event()

    def on_thread(stopped: bool, _id: int, _user: Any) -> int:
        if not stopped:
            started.set()
        return 0

    callbacks = [
        ffi.callback("SendChar", on_text),
        ffi.callback("SendStat", lambda *_: 0),
        ffi.callback("ControlledExit", on_exit),
        ffi.callback("BGThreadRunning", on_thread),
    ]
    lib.ngSpice_Init(*callbacks[:3], ffi.NULL, ffi.NULL, callbacks[3], ffi.NULL)
    text = netlist.read_text().splitlines()
    transient = any(line.startswith(".tran") for line in text)
    lines = [ffi.new("char[]", line.encode()) for line in text if line.strip()]
    lib.ngSpice_Circ(ffi.new("char *[]", [*lines, ffi.NULL]))
    lib.ngSpice_Command(b"bg_run")
    started.wait(timeout=10)  # ngSpice_running is false until the thread is up
    said = time.monotonic()
    while lib.ngSpice_running():
        time.sleep(0.01)
        if not transient or time.monotonic() - said < 0.1:
            continue
        said = time.monotonic()
        lib.ngSpice_LockRealloc()
        info = lib.ngGet_Vec_Info(b"time")
        now = info.v_realdata[info.v_length - 1] if info != ffi.NULL and info.v_length > 0 else 0.0
        lib.ngSpice_UnlockRealloc()
        _say(t=now)

    plot = _text(ffi, lib.ngSpice_CurPlot())
    vectors: list[tuple[str, int, bool]] = []
    names = lib.ngSpice_AllVecs(plot.encode())
    index = 0
    with open(output, "wb") as handle:
        while plot != "const" and names[index] != ffi.NULL:
            name = _text(ffi, names[index])
            index += 1
            info = lib.ngGet_Vec_Info(f"{plot}.{name}".encode())
            if info == ffi.NULL or info.v_length <= 0:
                continue
            is_complex = info.v_realdata == ffi.NULL
            source = info.v_compdata if is_complex else info.v_realdata
            handle.write(ffi.buffer(source, (16 if is_complex else 8) * info.v_length))
            vectors.append((name.lower(), info.v_length, is_complex))
    _say(log=log, vectors=vectors)


if __name__ == "__main__":
    main(Path(sys.argv[1]), Path(sys.argv[2]))
    sys.stdout.flush()
    os._exit(0)  # a normal exit lets ngspice's own cleanup crash the process
