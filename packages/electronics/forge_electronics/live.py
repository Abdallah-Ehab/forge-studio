"""A circuit that is simulated while somebody operates it, for as long as they like."""

import base64
import contextlib
import json
import math
import os
import re
import subprocess
import sys
import tempfile
import threading
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from queue import Empty, Queue
from typing import Any

import numpy as np
from forge_core.errors import SimFailed, ValidationFailed
from forge_core.schemas import Circuit, ParamValue, PinId, Ref
from forge_core.units import q
from forge_parts import get_part

from forge_electronics.circuit import quantity
from forge_electronics.netlist import Analysis, Builder, OpenSteps, Stimulus, word_of
from forge_electronics.ngspice import Array

SAMPLE_S = 0.005
MAX_S = 600.0
"""ngspice remembers every point, so a run can't go on for ever."""
_WORKER = Path(__file__).with_name("_ngspice_live.py")
_ANSWER_S = 30.0
STATES = ("off", "low", "high", "pullup")


@dataclass(frozen=True)
class ShaftMotor:
    """A motor of the circuit that turns a joint."""

    ref: Ref
    joint: int
    """Which of the joints that move by themselves."""
    ratio: float = 1.0
    """Turns of the motor's own output shaft for one of the joint."""
    efficiency: float = 1.0
    """Of what comes after the motor's own gearbox."""
    pulses: tuple[float, float] = (0.0, 0.0)
    """Servos: the shortest and the longest pulse, in seconds."""
    angles: tuple[float, float] = (0.0, 0.0)
    """Servos: where the joint is with these two, in rad."""
    esc: Ref | None = None
    """Brushless motors: their speed controller, from `esc_wires`."""


Frozen = dict[str, Any]
"""What holds for the joints during a short time, in SI units: `mass` and `damping` (matrices), and lists of
`load` (the torque that holds a joint against gravity), `friction`, `low` and `high`. `hands`, if somebody
pushes joints: rows of the joint, where to, and the highest speed and force. `heard`, for speed controllers
whose signal comes straight from the code: rows of the motor, the time, and 1 for up or 0 for down. `body`,
for a machine on wheels: see `Body` in `_shafts.py`."""


@dataclass
class ShaftState:
    """What the joints did until now. The lists follow the joints or the motors; energies are in J."""

    x: list[float] = field(default_factory=list)
    v: list[float] = field(default_factory=list)
    torque: list[float] = field(default_factory=list)
    """Of each motor before the losses in its gears, at its output shaft."""
    impulse: list[float] = field(default_factory=list)
    """The same torque times the time, added up."""
    electric: list[float] = field(default_factory=list)
    """What each motor has taken from the circuit without the heat of its winding."""
    slipped: list[int] = field(default_factory=list)
    """Steppers: how many cycles of four full steps the shaft has lost, against the way it should turn if
    negative."""
    target: list[float | None] = field(default_factory=list)
    """Where a servo wants to go."""
    throttle: list[float | None] = field(default_factory=list)
    """Speed controllers: the share of the battery's voltage that the motor gets."""
    armed: list[bool | None] = field(default_factory=list)
    """Speed controllers: whether they have heard pulses for no throttle long enough to start."""
    rubbed: float = 0.0
    """Lost in gears and friction."""
    stopped: float = 0.0
    """Lost in end stops."""
    hits: list[list[float]] = field(default_factory=list)
    """Since the step before: time, joint, and the speed with which it reached its end stop."""
    body: dict[str, Any] | None = None
    """Of a machine on wheels: `at` (x, y in m and the angle of the assembly's origin on the floor), its
    `speed` (forwards, sideways, turning), for each point on the floor how far it `slid` and how fast it
    `slips`, whether it `tips`, and the `hits` since the step before: time, thing, speed."""


class LiveCircuit:
    """Use it in a `with` block, or call `close`. It begins settled, with every pin in `pins` as an input."""

    def __init__(
        self,
        circuit: Circuit,
        changing: Mapping[tuple[Ref, str], ParamValue],
        pins: Sequence[tuple[Ref, PinId]],
        motors: Sequence[ShaftMotor] = (),
        positions: Sequence[float] = (),
        frozen: Frozen | None = None,
        at: Sequence[float] | None = None,
    ) -> None:
        """`changing` are the parameters that may be changed, with their values now. The `motors` move joints
        that begin at `positions`, at rest. `at` is where a machine on wheels begins: x, y and its angle."""

        def states(ref: Ref, pin: PinId) -> tuple[Stimulus | None, ...]:
            kinds = ("low", "high", "pullup")
            return (None, *(Stimulus(ref=ref, pin=pin, kind=k) for k in kinds))

        self._steps = OpenSteps((), {k: (v,) for k, v in changing.items()}, {p: states(*p) for p in pins})
        # The models of a short run are the exact ones. The real length goes in below.
        analysis = Analysis(stop_time=q(0.5, "s"), averaged=False)
        driven = {ref for m in motors for ref in (m.ref, m.esc) if ref}
        self._builder = Builder(circuit, analysis, self._steps, unfinished=True, driven=driven)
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
        told = [shaft_job(self._builder, m) for m in motors]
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
        self.shafts = ShaftState()
        job = {"netlist": text, "vectors": self._vectors, "sources": sources, "dt": SAMPLE_S}
        if frozen is not None:
            job["shafts"] = {"x": list(positions), "motors": told, "frozen": _finite(frozen)}
            if at is not None:
                job["shafts"]["body"] = {"at": list(at)}
        self._tell(job)
        self.changing = {k for k in changing if self._setting(*k) in sources}
        """The parameters that really can change. A sensor's reading means nothing to the circuit."""
        try:
            self.last = self._go(0.0, [])[1]
            """The value of every channel now."""
        except BaseException:
            self.close()
            raise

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

    def pin_edges(self, t: float, ref: Ref, pin: PinId, state: str, over: float = 1e-7) -> list[list[Any]]:
        """What to pass to `step` when a pin becomes `off`, `low`, `high` or `pullup`. A slower change, `over`
        more seconds, takes ngspice fewer steps."""
        word = f"{self._builder.words[ref]}_{word_of(pin)}"
        n = STATES.index(state)
        return [
            [t, f"v_{word}_{end}", self._steps.sources[f"v_{word}_{end}"][n], over] for end in ("en", "dc")
        ]

    def mean_edges(self, t: float, ref: Ref, pin: PinId, share: float) -> list[list[Any]]:
        """The same for a pin with pulses that nobody has to see one by one: its average voltage, when it is
        high for this share of the time."""
        source = f"v_{self._builder.words[ref]}_{word_of(pin)}_dc"
        levels = self._steps.sources[source]
        low, high = levels[STATES.index("low")], levels[STATES.index("high")]
        return [[t, source, low + (high - low) * share, 1e-4]]

    def _setting(self, ref: Ref, name: str) -> str:
        return f"vx_{self._builder.setting_word(ref, name)}"

    def value_edges(self, t: float, ref: Ref, name: str, value: ParamValue) -> list[list[Any]]:
        """The same for a parameter, such as the position of a switch."""
        instance = next(c for c in self._builder.circuit.components if c.ref == ref)
        level = self._builder.level_of(instance, self._builder.parts[ref], name, value)
        return [[t, self._setting(ref, name), level, 1e-5]]

    # --- Time ---

    def step(self, until: float, edges: list[list[Any]], frozen: Frozen | None = None) -> Array:
        """Go on until this time. Returns the new samples: a row for each `SAMPLE_S`, a column per channel."""
        rows, self.last = self._go(until, edges, frozen)
        self.t = until
        return rows

    def _go(
        self, until: float, edges: list[list[Any]], frozen: Frozen | None = None
    ) -> tuple[Array, dict[str, float]]:
        # Only by time: of two changes at the same moment, the one that was made last has to count.
        message = {"until": until, "edges": sorted(edges, key=lambda e: e[0])}
        self._tell(message | ({"frozen": _finite(frozen)} if frozen else {}))
        try:
            line = self._answers.get(timeout=_ANSWER_S)
        except Empty:
            raise SimFailed("the circuit took too long to calculate") from None
        said: dict[str, Any] = json.loads(line) if line else {"error": "ngspice crashed"}
        if "error" in said:
            raise SimFailed(f"ngspice reported: {said['error']}")
        if "shafts" in said:
            self.shafts = ShaftState(**said["shafts"])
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


def _finite(frozen: Frozen) -> Frozen:
    """JSON has no infinity, for joints without limits."""
    return frozen | {k: [min(max(x, -1e30), 1e30) for x in frozen[k]] for k in ("low", "high")}


def esc_wires(circuit: Circuit, ref: Ref) -> tuple[Ref, tuple[PinId, ...]]:
    """The speed controller of a brushless motor, and the pins of the motor at its outputs A, B and C.
    Raises ValidationFailed if it has none, or not all three wires lead to the same one."""
    nets = {(p.ref, p.pin): n for n in circuit.nets for p in n.pins}
    found: dict[Ref, dict[PinId, PinId]] = {}
    for pin in ("U", "V", "W"):
        net = nets.get((ref, pin))
        for p in net.pins if net else ():
            if p.pin in ("A", "B", "C") and _is_esc(circuit, p.ref):
                found.setdefault(p.ref, {})[p.pin] = pin
    for esc, wires in found.items():
        if len(wires) == 3:
            return esc, (wires["A"], wires["B"], wires["C"])
    if found:
        raise ValidationFailed(f"{ref} needs all three wires at A, B and C of the same speed controller")
    raise ValidationFailed(f"{ref} is brushless, so it only turns with a speed controller (ESC) at its wires")


def _is_esc(circuit: Circuit, ref: Ref) -> bool:
    instance = next(c for c in circuit.components if c.ref == ref)
    spice = get_part(instance.component_id).spice
    return bool(spice and spice.name == "forge_esc")


def _brushless(
    builder: Builder, motor: ShaftMotor, instance: Any, part: Any, number: Any, current: Any
) -> dict[str, Any]:
    ref, esc = motor.ref, motor.esc
    if esc is None:
        raise ValidationFailed(f"{ref} has no speed controller")
    _, wires = esc_wires(builder.circuit, ref)
    own, its = next(c for c in builder.circuit.components if c.ref == esc), builder.parts[esc]

    def node(pin: PinId) -> str | None:
        net = builder.nets.get((esc, pin))
        name = builder.nodes[net.name] if net else "0"
        return None if name == "0" else name.lower()

    # U, V, W at A, B, C turns it one way, and swapping any two wires the other way.
    way = 1.0 if wires in (("U", "V", "W"), ("V", "W", "U"), ("W", "U", "V")) else -1.0
    half = {wires[0]: way / 2, wires[1]: -way / 2, wires[2]: 0.0}
    k = number("back_emf_constant")
    return {
        "kind": "brushless", "k": k, "gears": 1.0, "friction": number("idle_current") * k,
        "ohms": number("winding_resistance"), "henry": number("winding_inductance"), "way": way,
        "shape": [half[p] for p in ("U", "V", "W")], "current": current(wires[0]),
        "sources": [*builder.driven[ref], *builder.driven[esc]],
        "signal": node("SIG"), "signal_minus": node("GND"), "plus": node("BAT+"), "minus": node("BAT-"),
        "pulses": [quantity(own, its, n, "s") for n in ("pulse_off", "pulse_full")],
        "arming": quantity(own, its, "arming_time", "s"),
    }  # fmt: skip


def shaft_job(builder: Builder, motor: ShaftMotor) -> dict[str, Any]:
    """What `_shafts.py` has to know about a motor. Raises ValidationFailed if the library lacks a value."""
    ref = motor.ref
    instance = next(c for c in builder.circuit.components if c.ref == ref)
    part = builder.parts[ref]

    def number(name: str) -> float:
        return builder.number(instance, part, name)

    def current(pin: PinId) -> str | None:
        found = builder.currents.get(f"I({ref}.{pin})", builder.currents.get(f"I({ref})"))
        return found.lower() if found else None

    def node(pin: PinId) -> str | None:
        net = builder.nets.get((ref, pin))
        name = builder.nodes[net.name] if net else "0"
        return None if name == "0" else name.lower()

    job = {
        "joint": motor.joint, "ratio": motor.ratio, "efficiency": motor.efficiency,
        "sources": builder.driven[ref],
    }  # fmt: skip
    kind = part.params.get("motor_type")
    if kind == "bldc":
        return job | _brushless(builder, motor, instance, part, number, current)
    if kind == "dc_brushed":
        volts, amps = number("back_emf_constant"), number("torque_constant")
        return job | {
            "kind": "dc", "k": volts, "gears": min(1.0, amps / volts), "friction": number("friction_torque"),
            "ohms": number("winding_resistance"), "henry": number("winding_inductance"),
            "current": current(part.pins[0].id),
        }  # fmt: skip
    if kind == "hobby_servo":
        turning = quantity(instance, part, "speed", "rad/s")
        measured = quantity(instance, part, "torque_voltage", "V") or number("rated_voltage")
        if not turning:
            raise ValidationFailed(f"{ref} ({part.id}) has no speed in the library")
        run, most = number("running_current"), number("stall_current")
        rest = quantity(instance, part, "resting_current", "A")
        return job | {
            "rest": (rest - run) / (most - run) if rest is not None and most > run else 0.0,
            "kind": "servo", "stall": number("stall_torque"), "speed": turning, "volts": measured,
            "pulses": motor.pulses, "angles": motor.angles, "signal": node("SIG"), "plus": node("VCC"),
            "minus": node("GND"), "load": builder.driven[ref][0],
        }  # fmt: skip
    if kind in ("stepper_bipolar", "stepper_unipolar"):
        step = quantity(instance, part, "step_angle", "rad")
        if not step:
            raise ValidationFailed(f"{ref} ({part.id}) has no step_angle in the library")
        windings = {
            "gears": 1.0, "friction": 0.0, "ohms": number("winding_resistance"), "current": None,
            "henry": number("winding_inductance"), "kind": "stepper",
        }  # fmt: skip
        if kind == "stepper_bipolar":
            # Holding torque is with the rated current in both windings, which is sqrt(2) times that of one.
            return job | windings | {
                "k": number("holding_torque") / (math.sqrt(2) * number("rated_current")),
                "poles": math.pi / 2 / step, "phase": math.pi / 4,
                "currents": [current("A+"), current("B+")], "way": 1.0,
            }  # fmt: skip
        # Its step_angle is a half step at the motor, before its gears; the torque is at the output.
        amps = number("rated_voltage") / number("winding_resistance")
        return job | windings | {
            "k": number("pull_in_torque") / amps, "poles": math.pi / 4 / step * number("gear_ratio"),
            "phase": 0.0, "currents": [current(p) for p in "ABCD"], "way": -1.0,
        }  # fmt: skip
    raise ValidationFailed(f"{ref} ({part.id}) can't move a joint in a live run")
