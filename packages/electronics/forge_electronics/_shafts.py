"""The shafts that the motors of a live circuit turn. `_ngspice_live.py` moves them on at every point in time
that ngspice calculates, because a small motor speeds up within a millisecond.

Who owns what, so that nothing counts twice:
- ngspice has the winding: its resistance, its inductance, and the voltage that the turning shaft makes in it.
- This file has the speed and position of the joints, the inertia of rotors and parts, and every friction.
- The caller works out what changes slowly with the pose (inertia, gravity), and sends it for each stretch.

The torque of a winding is k * current, and its voltage k * speed, with the same k. So what leaves the circuit
is exactly what arrives at the shaft. The torque constant that is published for a gearmotor is smaller than
its voltage constant. The difference is lost in its gears, and counts here as friction that grows with the
torque.

Only plain Python: the process that loads this has no numpy. SI units, angles in rad.
"""

from math import atan2, cos, hypot, inf, pi, remainder, sin
from typing import Any

_ROUNDS = 50
_LONGEST_S = 1e-3
_LIMP_S = 0.1
"""A servo without pulses for this long lets go."""
_BANDWIDTH = 40.0
"""Of a servo's own control, in rad/s. The same as for the moves of a motion run."""
_HAND = 20.0
"""How fast a hand comes to rest where it wants to go, in 1/s."""
_HAND_S = 5e-3
"""How long a hand needs to change its speed."""


class Motor:
    """A brushed DC motor. Everything is at its output shaft, `ratio` turns of which make one of the joint."""

    def __init__(self, job: dict[str, Any]) -> None:
        self.joint: int = job["joint"]
        self.ratio: float = job["ratio"]
        self.efficiency: float = job["efficiency"]  # of what comes after the motor
        self.k: float = job["k"]  # V*s/rad
        self.gears: float = job["gears"]  # efficiency of its own gears
        self.friction: float = job["friction"]
        self.ohms, self.henry = max(job["ohms"], 1e-3), max(job["henry"], 1e-9)
        self.current: str | None = job["current"]
        self.feels = [self.current]
        self.torque = 0.0
        self.electric = 0.0  # J that left the circuit

    def emf(self, source: int, angle: float, speed: float) -> float:
        return self.k * self.ratio * speed

    def longest(self, inverse: float, speed: float) -> float:
        """The longest step that follows the exchange between winding and inertia. Beyond twice this, the two
        would shake each other; at this length a disturbance halves with every other step."""
        k = self.k * self.ratio
        pull = k * k * inverse
        return 0.6 * max((self.henry / pull) ** 0.5, self.ohms / pull) if pull > 0 else inf

    def drive(self, h: float, angle: float, speed: float, old: dict, new: dict, emf: list, shafts: Any):
        amps = (old[self.current], new[self.current]) if self.current else (0.0, 0.0)
        self.electric += h * (emf[0][0] * amps[0] + emf[0][1] * amps[1]) / 2
        self.torque = self.k * (amps[0] + amps[1]) / 2
        return self._through(self.torque)

    def _through(self, torque: float) -> tuple[float, float, float]:
        """The torque at the joint, and how much friction can hold back motion towards + and towards -."""
        size = abs(torque)
        out = size * self.gears - self.friction
        along = size - (out * self.efficiency if out > 0 else out / self.efficiency)
        against = (size / self.gears + self.friction) / self.efficiency - size
        plus, minus = (along, against) if torque >= 0 else (against, along)
        return torque * self.ratio, plus * self.ratio, minus * self.ratio


class Stepper(Motor):
    """A stepper with two windings, or with four halves that share one end. Each pulls its nearest poles."""

    def __init__(self, job: dict[str, Any]) -> None:
        super().__init__(job)
        self.currents: list[str | None] = job["currents"]
        self.feels = self.currents
        self.way: float = job["way"]  # -1 if the measured current is the one that leaves the winding
        self.poles: float = job["poles"]
        self.phase: float = job["phase"]
        self.offsets = [n * pi / 2 for n in range(len(self.currents))]
        self.amps = 0.0
        self.behind = 0.0  # how far the shaft is behind the field of the windings, in rad of their cycle
        self.slipped = 0  # whole cycles that it has lost

    def _shape(self, n: int, angle: float) -> float:
        return -sin(self.poles * self.ratio * angle + self.phase - self.offsets[n])

    def emf(self, source: int, angle: float, speed: float) -> float:
        return self.k * self.ratio * speed * self._shape(source, angle)

    def longest(self, inverse: float, speed: float) -> float:
        spring = self.k * self.poles * self.ratio**2 * inverse * self.amps
        turning = abs(self.poles * self.ratio * speed)
        steps = [super().longest(inverse, speed)]
        steps += [0.25 / spring**0.5] if spring > 0 else []
        steps += [0.15 / turning] if turning > 0 else []
        return min(steps)

    def drive(self, h: float, angle: float, speed: float, old: dict, new: dict, emf: list, shafts: Any):
        self.torque = across = along = 0.0
        for n, name in enumerate(self.currents):
            if name is None:
                continue
            a, b = self.way * old[name], self.way * new[name]
            along += b * cos(self.offsets[n])
            across += b * sin(self.offsets[n])
            self.electric += h * (emf[n][0] * a + emf[n][1] * b) / 2
            self.torque += self.k * (a + b) / 2 * self._shape(n, angle + speed * h / 2)
        self.amps = hypot(along, across)
        if self.amps * self.ohms > 0.01:
            turned = self.poles * self.ratio * angle + self.phase
            behind = remainder(atan2(across, along) - turned, 2 * pi)
            if abs(behind - self.behind) > pi:
                self.slipped += 1 if behind < 0 else -1
            self.behind = behind
        return self._through(self.torque)


class Servo:
    """A hobby servo. Its own control goes to the angle that the length of the pulses asks for, as fast as its
    motor can: a DC motor whose torque and speed fall with the supply."""

    def __init__(self, job: dict[str, Any]) -> None:
        self.joint: int = job["joint"]
        self.ratio: float = job["ratio"]
        self.efficiency: float = job["efficiency"]
        self.stall: float = job["stall"]
        self.fastest: float = job["speed"]
        self.volts: float = job["volts"]  # where stall and speed were measured
        self.pulses: list[float] = job["pulses"]  # the shortest and the longest, in s
        self.angles: list[float] = job["angles"]  # of the joint, for these two
        self.signal, self.plus, self.minus = job["signal"], job["plus"], job["minus"]
        self.feels = [self.signal, self.plus, self.minus]
        self.level: str = job["load"]  # the source that tells the circuit how hard it works
        self.rest: float = job.get("rest", 0.0)
        """What the source says at rest without a load. The model takes the running current at 0 and the stall
        current at 1, so this is below 0."""
        self.high_since: float | None = None
        self.heard: float | None = None
        self.width: float | None = None
        self.torque = 0.0
        self.electric = 0.0

    def emf(self, source: int, angle: float, speed: float) -> float:
        share = min(1.0, abs(self.torque) / self.stall)
        turning = min(1.0, abs(speed) * self.ratio / self.fastest)
        return share + (1 - share) * (1 - turning) * self.rest

    def longest(self, inverse: float, speed: float) -> float:
        return _LONGEST_S

    def listen(self, t0: float, t1: float, old: dict, new: dict) -> None:
        a, b = (v[self.signal] - v.get(self.minus, 0.0) for v in (old, new))
        half = 1.5
        if (a < half) == (b < half):
            return
        at = t0 + (t1 - t0) * (half - a) / (b - a)
        if b > a:
            self.high_since = at
        elif self.high_since is not None:
            width, self.high_since = at - self.high_since, None
            if 0.8 * self.pulses[0] <= width <= 1.2 * self.pulses[1]:
                self.width, self.heard = min(max(width, self.pulses[0]), self.pulses[1]), at

    @property
    def target(self) -> float | None:
        if self.width is None:
            return None
        share = (self.width - self.pulses[0]) / (self.pulses[1] - self.pulses[0])
        return self.angles[0] + share * (self.angles[1] - self.angles[0])

    def drive(self, h: float, angle: float, speed: float, old: dict, new: dict, emf: list, shafts: Any):
        t = shafts.t
        target = self.target
        if target is None or self.heard is None or t - self.heard > _LIMP_S:
            self.torque = 0.0
            return 0.0, 0.0, 0.0
        j = self.joint
        supply = new.get(self.plus, 0.0) - new.get(self.minus, 0.0)
        share = min(max(supply / self.volts, 0.0), 1.0)
        pull = _BANDWIDTH**2 * (target - angle) - 2 * _BANDWIDTH * speed
        wanted = pull / shafts.inverse[j][j] + shafts.load[j]
        # A real servo pushes until it is there, also against friction. Only the last 0.1 degrees are left.
        wanted += shafts.friction[j] * min(max(speed / 0.05 + (target - angle) / 0.002, -1.0), 1.0)
        # Its motor gets at most the whole supply, one way or the other, so the torque that it can give falls
        # with the speed. A load that pushes it faster than its own speed is braked along the same line. It is
        # the speed after this step that counts: a light arm reaches its speed within a step.
        strongest = self.stall * self.ratio * self.efficiency
        slope, gain = self.ratio / self.fastest, h * shafts.inverse[j][j]
        lost, less = slope * (speed - gain * shafts.load[j]), 1 + strongest * slope * gain
        most, least = (strongest * min(max((d - lost) / less, -share), share) for d in (share, -share))
        torque = min(max(wanted, least), most)
        self.torque = abs(torque) / (self.ratio * self.efficiency)
        return torque, 0.0, 0.0


KINDS = {"dc": Motor, "stepper": Stepper, "servo": Servo}


class Shafts:
    """Joints that move by themselves, with the motors on them. Others follow from these in the caller."""

    def __init__(self, job: dict[str, Any]) -> None:
        self.x: list[float] = job["x"]
        self.v = [0.0] * len(self.x)
        self.a = [0.0] * len(self.x)
        self.motors: list[Any] = [KINDS[m["kind"]](m) for m in job["motors"]]
        self.sources: dict[str, tuple[Any, int]] = {
            name: (motor, n)
            for motor, m in zip(self.motors, job["motors"], strict=True)
            for n, name in enumerate(m["sources"])
        }
        self.feels = sorted({name for m in self.motors for name in m.feels if name})
        """The values of the circuit that `go` needs."""
        self.impulse = [0.0] * len(self.motors)  # torque x time, at the shaft of each motor
        self.names = [list(m["sources"]) for m in job["motors"]]
        self.told = [[(self.level(n, 0.0),) * 2 for n in names] for names in self.names]
        self.t = 0.0
        self.rubbed = self.stopped = 0.0  # J
        self.hits: list[list[float]] = []  # time, joint, speed that it hit its end stop with
        self._hit = [False] * len(self.x)  # touching its end stop now
        self._came = [0.0] * len(self.x)  # speed at the first touch; the stop may brake it over two steps
        self.frozen(job["frozen"])

    def frozen(self, now: dict[str, Any]) -> None:
        """What holds until the next call. `load` is what gravity and other forces ask of each joint."""
        self.mass, self.damping = now["mass"], now["damping"]
        self.load, self.friction = now["load"], now["friction"]
        self.low, self.high = now["low"], now["high"]
        self.inverse = invert(self.mass)
        self.damped = any(any(row) for row in self.damping)
        self.hands: list[list[float]] = now.get("hands", [])
        """Joints that somebody pushes: which, where to, how fast at most, and how strongly at most."""

    # --- For ngspice

    def level(self, name: str, t: float) -> float:
        """What a source gives at a time after the last point."""
        motor, n = self.sources[name]
        j, later = motor.joint, t - (self.t if hasattr(self, "t") else 0.0)
        speed = self.v[j] + self.a[j] * later
        return motor.emf(n, self.x[j] + (self.v[j] + speed) / 2 * later, speed)

    def longest(self) -> float:
        out = _LONGEST_S
        for m in self.motors:
            j = m.joint
            if self.v[j] or self.a[j] or isinstance(m, Stepper):
                out = min(out, m.longest(self.inverse[j][j], self.v[j]))
        return max(out, 1e-6)

    def go(self, t: float, old: dict[str, float], new: dict[str, float]) -> None:
        """ngspice has gone on to `t`. The values are those of its vectors at both ends."""
        h = t - self.t
        if h <= 0:
            return
        count = range(len(self.x))
        torque = [0.0] * len(self.x)
        plus, minus = list(self.friction), list(self.friction)
        for n, (motor, names, told) in enumerate(zip(self.motors, self.names, self.told, strict=True)):
            j = motor.joint
            if isinstance(motor, Servo):
                motor.listen(self.t, t, old, new)
            felt = [(a[1], self.level(name, t)) for a, name in zip(told, names, strict=True)]
            force, towards, back = motor.drive(h, self.x[j], self.v[j], old, new, felt, self)
            torque[j] += force
            self.impulse[n] += h * force / motor.ratio
            plus[j] += towards
            minus[j] += back
        for hand in self.hands:
            torque[int(hand[0])] += self._push(h, *hand)
        before = self.v
        self._move(h, torque, plus, minus)
        self.t = t
        self.a = [(new_v - v) / h if new_v else 0.0 for v, new_v in zip(before, self.v, strict=True)]
        for j in count:
            if self._hit[j]:
                self.a[j] = 0.0
        for told, names in zip(self.told, self.names, strict=True):
            told[:] = [(self.level(name, t),) * 2 for name in names]

    # --- Mechanics

    def _push(self, h: float, joint: float, target: float, fastest: float, strongest: float) -> float:
        j = int(joint)
        wanted = min(max(_HAND * (target - self.x[j]), -fastest), fastest)
        force = (wanted - self.v[j]) / (max(h, _HAND_S) * self.inverse[j][j]) + self.load[j]
        force += self.friction[j] * ((wanted > 0) - (wanted < 0))
        return min(max(force, -strongest), strongest)

    def _move(self, h: float, torque: list[float], plus: list[float], minus: list[float]) -> None:
        """Constant forces over a short time. Friction and end stops are impulses, solved joint by joint until
        they agree, as in `Dynamics.step` of the motion runs."""
        n = len(self.x)
        count = range(n)
        inverse, v0 = self.inverse, self.v
        push = [h * (torque[j] - self.load[j]) for j in count]
        if self.damped:
            inverse = invert([[self.mass[i][j] + h * self.damping[i][j] for j in count] for i in count])
            push = [push[i] - h * sum(self.damping[i][j] * v0[j] for j in count) for i in count]
        v = [v0[i] + sum(inverse[i][j] * push[j] for j in count) for i in count]
        rub, stop = [0.0] * n, [0.0] * n
        if n == 1 and self.low[0] < self.x[0] + h * v[0] < self.high[0]:
            # Nearly always: one joint that turns between its end stops.
            before = v[0]
            v[0] += inverse[0][0] * min(max(-v[0] / inverse[0][0], -h * plus[0]), h * minus[0])
            rub[0] = (v[0] - before) / inverse[0][0]
            self._ended(h, v0, v, rub, stop)
            return
        for _ in range(_ROUNDS):
            change = 0.0
            for j in count:
                own = inverse[j][j]
                least, most = -h * plus[j], h * minus[j]
                new = min(max(rub[j] - v[j] / own, least), most)
                if new != rub[j]:
                    for i in count:
                        v[i] += inverse[i][j] * (new - rub[j])
                    change += abs(new - rub[j]) * own
                    rub[j] = new
                down, up = (self.low[j] - self.x[j]) / h, (self.high[j] - self.x[j]) / h
                free = v[j] - own * stop[j]
                new = (down - free) / own if free < down else (up - free) / own if free > up else 0.0
                if new != stop[j]:
                    for i in count:
                        v[i] += inverse[i][j] * (new - stop[j])
                    change += abs(new - stop[j]) * own
                    stop[j] = new
            if n == 1 and not stop[0] or change < 1e-9:
                break
        self._ended(h, v0, v, rub, stop)

    def _ended(self, h: float, v0: list, v: list, rub: list, stop: list) -> None:
        count = range(len(v))
        for j in count:
            if stop[j] and not self._hit[j]:
                self._came[j] = v0[j]
        self._hit = [bool(s) for s in stop]
        for j in count:
            if abs(v[j]) < 1e-12:
                v[j] = 0.0
            mean = (v0[j] + v[j]) / 2
            self.rubbed -= rub[j] * mean
            if self.damped:
                self.rubbed += h * mean * sum(self.damping[j][i] * v[i] for i in count)
            self.stopped -= stop[j] * mean
            came = self._came[j]
            if stop[j] and abs(came) > 1e-3 and abs(came) > 2 * abs(v[j]):
                self.hits.append([self.t + h, j, came])
                self._came[j] = 0.0
            self.x[j] = min(max(self.x[j] + h * mean, self.low[j]), self.high[j])
        self.v = v

    def report(self) -> dict[str, Any]:
        hits, self.hits = self.hits, []
        return {
            "x": self.x,
            "v": self.v,
            "torque": [m.torque for m in self.motors],
            "impulse": self.impulse,
            "electric": [m.electric for m in self.motors],
            "slipped": [getattr(m, "slipped", 0) for m in self.motors],
            "target": [getattr(m, "target", None) for m in self.motors],
            "rubbed": self.rubbed,
            "stopped": self.stopped,
            "hits": hits,
        }


def invert(m: list[list[float]]) -> list[list[float]]:
    n = len(m)
    if n == 1:
        return [[1 / m[0][0]]]
    rows = [[*row, *(float(i == j) for j in range(n))] for i, row in enumerate(m)]
    for i in range(n):  # a mass matrix is positive definite, so it needs no pivoting
        own = rows[i][i]
        rows[i] = [value / own for value in rows[i]]
        for k in range(n):
            if k != i and (factor := rows[k][i]):
                rows[k] = [a - factor * b for a, b in zip(rows[k], rows[i], strict=True)]
    return [row[n:] for row in rows]
