"""Runs one netlist in libngspice. Started as a separate process by `ngspice.py`.

Usage: python _ngspice_worker.py NETLIST OUTPUT.npz. Prints one JSON object per line: {"t": seconds}
while running, then {"log": [...], "plot": name}. Keep this file free of Forge imports so that it starts fast.
"""

import json
import os
import sys
import time
from pathlib import Path
from typing import Any

import cffi
import numpy as np

CDEF = """
typedef struct { double re, im; } ngcomplex_t;
typedef struct { char *v_name; int v_type; short v_flags; double *v_realdata; ngcomplex_t *v_compdata;
                 int v_length; } vector_info;
typedef int (SendChar)(char *, int, void *);
typedef int (SendStat)(char *, int, void *);
typedef int (ControlledExit)(int, _Bool, _Bool, int, void *);
typedef int (BGThreadRunning)(_Bool, int, void *);
int ngSpice_Init(SendChar *, SendStat *, ControlledExit *, void *, void *, BGThreadRunning *, void *);
int ngSpice_nospiceinit(void);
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


def main(netlist: Path, output: Path) -> None:
    ffi = cffi.FFI()
    ffi.cdef(CDEF)
    lib: Any = ffi.dlopen("libngspice.so.0" if Path("/usr/lib/libngspice.so.0").exists() else "libngspice.so")
    log: list[str] = []

    def on_text(text: Any, _id: int, _user: Any) -> int:
        log.append(ffi.string(text).decode(errors="replace"))
        return 0

    def on_exit(status: int, *_: Any) -> int:
        log.append(f"stderr Error: ngspice gave up with status {status}")
        return 0

    callbacks = [
        ffi.callback("SendChar", on_text),
        ffi.callback("SendStat", lambda *_: 0),
        ffi.callback("ControlledExit", on_exit),
        ffi.callback("BGThreadRunning", lambda *_: 0),
    ]
    lib.ngSpice_nospiceinit()  # results must not depend on the user's own ngspice settings
    lib.ngSpice_Init(*callbacks[:3], ffi.NULL, ffi.NULL, callbacks[3], ffi.NULL)
    lines = [ffi.new("char[]", line.encode()) for line in netlist.read_text().splitlines()]
    lib.ngSpice_Circ(ffi.new("char *[]", [*lines, ffi.NULL]))
    lib.ngSpice_Command(b"bg_run")
    time.sleep(0.01)
    said = time.monotonic()
    while lib.ngSpice_running():
        time.sleep(0.01)
        if time.monotonic() - said < 0.1:
            continue
        said = time.monotonic()
        lib.ngSpice_LockRealloc()
        info = lib.ngGet_Vec_Info(b"time")
        now = info.v_realdata[info.v_length - 1] if info != ffi.NULL and info.v_length > 0 else 0.0
        lib.ngSpice_UnlockRealloc()
        _say(t=now)

    plot = ffi.string(lib.ngSpice_CurPlot()).decode()
    vectors: dict[str, Any] = {}
    names = lib.ngSpice_AllVecs(plot.encode())
    index = 0
    while plot != "const" and names[index] != ffi.NULL:
        name = ffi.string(names[index]).decode()
        index += 1
        info = lib.ngGet_Vec_Info(f"{plot}.{name}".encode())
        if info == ffi.NULL or info.v_length <= 0:
            continue
        if info.v_realdata != ffi.NULL:
            raw = ffi.buffer(info.v_realdata, 8 * info.v_length)
            vectors[name.lower()] = np.frombuffer(raw, dtype=np.float64).copy()
        else:
            raw = ffi.buffer(info.v_compdata, 16 * info.v_length)
            vectors[name.lower()] = np.frombuffer(raw, dtype=np.complex128).copy()
    with open(output, "wb") as handle:
        np.savez(handle, **vectors)
    _say(log=log, plot=plot)


if __name__ == "__main__":
    main(Path(sys.argv[1]), Path(sys.argv[2]))
    sys.stdout.flush()
    os._exit(0)  # a normal exit lets ngspice's own cleanup crash the process
