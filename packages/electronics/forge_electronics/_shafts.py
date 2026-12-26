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
_IDLE = 0.03
"""Below this share, a speed controller takes a pulse as no throttle at all."""
_DEAD_V = 5.0
"""A speed controller with less than this doesn't work."""
_BANDWIDTH = 40.0
"""Of a servo's own control, in rad/s. The same as for the moves of a motion run."""
_HAND = 20.0
"""How fast a hand comes to rest where it wants to go, in 1/s."""
_HAND_S = 5e-3
"""How long a hand needs to change its speed."""
_PUSHED = 0.2
"""How fast something that was put into a machine pushes it away, in m/s."""
_SLIPS = 2e-3
"""From this speed on, in m/s, a wheel counts as slipping."""
_OUT_S = 0.05
"""How long that takes if it is only a little way in. Faster would throw it back."""
_APART_S = 0.3
"""So long after touching something, it counts as a new bump."""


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


class Brushless(Motor):
    """A brushless motor with its speed controller, which turns the length of pulses into a share of the
    battery's voltage. Which way it turns follows from the order of its three wires."""

    def __init__(self, job: dict[str, Any]) -> None:
        super().__init__(job)
        self.way: float = job["way"]
        self.shape: list[float] = job["shape"]  # what each winding's voltage is of the whole
        self.signal, self.signal_minus = job["signal"], job["signal_minus"]
        self.plus, self.minus = job["plus"], job["minus"]
        self.feels = [self.current, self.signal, self.signal_minus, self.plus, self.minus]
        self.pulses: list[float] = job["pulses"]
        self.arming: float = job["arming"]
        self.high_since: float | None = None
        self.heard: float | None = None
        self.quiet_since: float | None = None
        """Since when it has heard only pulses for no throttle."""
        self.armed = False
        self.throttle = 0.0
        self.supply = _DEAD_V
        self.edges: list[list[float]] = []
        """Changes of its signal that come straight from the code, not through the circuit: time, and 1 for
        up. The circuit then has only the average voltage, and needn't calculate every pulse."""

    def emf(self, source: int, angle: float, speed: float) -> float:
        whole = self.k * self.ratio * speed
        if source < len(self.shape):
            return whole * self.shape[source]
        if self.throttle:
            return self.throttle
        # Off, it lets go of the motor: no current flows with the voltage that the motor itself makes.
        return min(max(whole * self.way, 0.0) / self.supply, 1.0) if self.supply > 1 else 0.0

    def listen(self, t0: float, t1: float, old: dict, new: dict) -> None:
        a, b = (v.get(self.signal, 0.0) - v.get(self.signal_minus, 0.0) for v in (old, new))
        half = 1.5
        if self.heard is not None and t1 - self.heard > _LIMP_S or self.supply < _DEAD_V:
            self.throttle, self.armed, self.heard, self.quiet_since = 0.0, False, None, None
        while self.edges and self.edges[0][0] <= t1:
            at, high = self.edges.pop(0)
            self.hears(at, high > 0)
        if (a < half) == (b < half):
            return
        self.hears(t0 + (t1 - t0) * (half - a) / (b - a), b > a)

    def hears(self, at: float, high: bool) -> None:
        """The signal went up or down."""
        if high:
            self.high_since = at
            return
        if self.high_since is None:
            return
        width, self.high_since = at - self.high_since, None
        none, full = self.pulses
        if not 0.8 * none <= width <= 1.2 * full:
            return
        self.heard = at
        share = min(max((width - none) / (full - none), 0.0), 1.0)
        if share < _IDLE:
            self.quiet_since = at if self.quiet_since is None else self.quiet_since
            self.armed = self.armed or at - self.quiet_since >= self.arming
        else:
            self.quiet_since = None
        self.throttle = share if self.armed and share >= _IDLE else 0.0

    def drive(self, h: float, angle: float, speed: float, old: dict, new: dict, emf: list, shafts: Any):
        self.supply = new.get(self.plus, 0.0) - new.get(self.minus, 0.0)
        amps = (old[self.current], new[self.current]) if self.current else (0.0, 0.0)
        self.electric += h * self.k * self.ratio * speed * self.way * (amps[0] + amps[1]) / 2
        self.torque = self.way * self.k * (amps[0] + amps[1]) / 2
        return self._through(self.torque)


class Body:
    """A machine that stands on wheels and moves over a flat floor: forwards, sideways and turning.

    Speeds are those of its centre of mass, along the axes of the assembly, which turn with it. In these axes
    the places of the wheels stay the same, and only the centrifugal force is added. Every point on the floor
    can hold with a force up to its grip, in any direction. Below that a wheel rolls, beyond it slips."""

    def __init__(self, job: dict[str, Any]) -> None:
        self.x, self.y, self.turn = job["at"]  # of the assembly's origin on the floor
        self.v = [0.0, 0.0, 0.0]
        self.centre = [0.0, 0.0]
        self.points: list[dict[str, Any]] = []
        self.forces: list[list[float]] = []
        """On the body, at each point on the floor: along the way it rolls, and across."""
        self.bumps: list[dict[str, Any]] = []
        self.rub: list[float] = []
        self.pushed = [0.0, 0.0, 0.0]  # the impulse of the floor since the last call, and the time
        self.slid: list[float] = []  # m that each point has slipped
        self.slips: list[float] = []  # m/s, now
        self.tips = False
        self.touched: dict[int, float] = {}
        self.hits: list[list[float]] = []  # time, obstacle, speed

    def frozen(self, now: dict[str, Any]) -> None:
        """`points` stand on the floor: `at`, `along` (the way it rolls), `joint` and `roll` (m for a rad, or
        joint -1 for one that only slides) and `friction`. `bumps` are places where it can touch something:
        `at`, `normal` (away from the obstacle), the `gap`, and which `thing`."""
        self.mass, self.inertia = now["mass"], now["inertia"]
        self.centre, height = now["centre"][:2], now["centre"][2]
        self.points = now["points"]
        self.bumps = [{**b, "row": self._row(b["at"], b["normal"], -1, 0.0)} for b in now["bumps"]]
        if len(self.forces) != len(self.points):
            self.forces = [[0.0, 0.0] for _ in self.points]
            self.slid, self.slips = [0.0] * len(self.points), [0.0] * len(self.points)
        self.rows = [
            (
                self._row(p["at"], p["along"], p["joint"], -p["roll"]),
                self._row(p["at"], [-p["along"][1], p["along"][0]], -1, 0.0),
            )
            for p in self.points
        ]
        if "speed" in now:
            self.v = list(now["speed"])
        if put := now.get("put"):
            self.x, self.y, self.turn = put
            self.v, self.pushed = [0.0, 0.0, 0.0], [0.0, 0.0, 0.0]
            self.forces = [[0.0, 0.0] for _ in self.points]
        self._weigh(height)

    def felt(self, inverse: list[list[float]]) -> list[float]:
        """How easily each joint turns while its wheel rolls, because it then moves the whole machine too."""
        n = len(inverse)
        weights = [1 / self.mass, 1 / self.mass, 1 / self.inertia]
        rows = [r for (j, *_), pair in ((p[0], p) for p in self.rows) if j >= 0 for r in pair]

        def meet(a: tuple[Any, ...], b: tuple[Any, ...]) -> float:
            out = sum(w * x * y for w, x, y in zip(weights, a[2:], b[2:], strict=True))
            return out + (a[1] * b[1] * inverse[a[0]][b[0]] if a[0] >= 0 and b[0] >= 0 else 0.0)

        table = [[meet(a, b) for b in rows] for a in rows]
        for k in range(len(rows)):  # two wheels on one axle hold sideways twice, so it needs a little give
            table[k][k] *= 1.001
        back = invert(table) if rows else []
        out = []
        for j in range(n):
            pull = [r[1] * inverse[j][r[0]] if r[0] >= 0 else 0.0 for r in rows]
            held = sum(a * back[i][k] * b for i, a in enumerate(pull) for k, b in enumerate(pull) if a and b)
            out.append(max(inverse[j][j] - held, 1e-3 * inverse[j][j]))
        return out

    def slipping(self, joint: int) -> bool:
        return any(s > _SLIPS and p["joint"] == joint for s, p in zip(self.slips, self.points, strict=True))

    def _row(self, at: list[float], way: list[float], joint: int, roll: float) -> tuple[Any, ...]:
        """How fast this point moves this way: factors for the speeds of the body and of one joint."""
        x, y = at[0] - self.centre[0], at[1] - self.centre[1]
        return joint, roll, way[0], way[1], x * way[1] - y * way[0]

    def _weigh(self, height: float) -> None:
        """How the weight rests on the points, as on equal springs. Speeding up moves it to the back."""
        px, py, time = self.pushed
        fx, fy = (px / time, py / time) if time else (0.0, 0.0)
        self.pushed = [0.0, 0.0, 0.0]
        at = [(p["at"][0] - self.centre[0], p["at"][1] - self.centre[1]) for p in self.points]
        sums = [[0.0] * 3 for _ in range(3)]
        for x, y in at:
            one = (1.0, x, y)
            for i in range(3):
                for k in range(3):
                    sums[i][k] += one[i] * one[k]
        weight = self.mass * 9.80665
        back = invert(sums)
        a, b, c = (r[0] * weight - r[1] * height * fx - r[2] * height * fy for r in back)
        loads = [a + b * x + c * y for x, y in at]
        self.tips = min(loads) < 0
        self.grips = [max(n, 0.0) * p["friction"] for n, p in zip(loads, self.points, strict=True)]

    def report(self) -> dict[str, Any]:
        hits, self.hits = self.hits, []
        u, v, w = self.v
        x, y = self.centre
        return {
            "at": [self.x, self.y, self.turn], "speed": [u + w * y, v - w * x, w], "slid": self.slid,
            "slips": self.slips, "tips": self.tips, "hits": hits,
        }  # fmt: skip


KINDS = {"dc": Motor, "stepper": Stepper, "servo": Servo, "brushless": Brushless}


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
        self.body = Body(job["body"]) if job.get("body") else None
        self.frozen(job["frozen"])

    def frozen(self, now: dict[str, Any]) -> None:
        """What holds until the next call. `load` is what gravity and other forces ask of each joint."""
        self.mass, self.damping = now["mass"], now["damping"]
        self.load, self.friction = now["load"], now["friction"]
        self.low, self.high = now["low"], now["high"]
        self.inverse = invert(self.mass) if self.mass else []
        if self.body and now.get("body"):
            self.body.frozen(now["body"])
            self.easy = self.body.felt(self.inverse)
            if now["body"].get("put"):
                self.v, self.a = [0.0] * len(self.x), [0.0] * len(self.x)
        self.damped = any(any(row) for row in self.damping)
        for n, at, high in now.get("heard", ()):
            self.motors[int(n)].edges.append([at, high])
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
                rolls = self.body and not self.body.slipping(j)
                out = min(out, m.longest(self.easy[j] if rolls else self.inverse[j][j], self.v[j]))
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
            if isinstance(motor, Servo | Brushless):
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
        (self._roll if self.body else self._move)(h, torque, plus, minus)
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

    def _roll(self, h: float, torque: list[float], plus: list[float], minus: list[float]) -> None:
        """The same for a machine on wheels. What the wheels, the floor and obstacles do to each other are
        impulses too. They begin with those of the step before, which are nearly right already."""
        body = self.body
        assert body
        n = len(self.x)
        count = range(n)
        inverse, v0 = self.inverse, self.v
        push = [h * (torque[j] - self.load[j]) for j in count]
        if self.damped:
            inverse = invert([[self.mass[i][j] + h * self.damping[i][j] for j in count] for i in count])
            push = [push[i] - h * sum(self.damping[i][j] * v0[j] for j in count) for i in count]
        light, easy = 1 / body.mass, 1 / body.inertia
        b0 = body.v
        b = [b0[0] + h * b0[2] * b0[1], b0[1] - h * b0[2] * b0[0], b0[2]]
        if len(body.rub) != n:
            body.rub = [0.0] * n
        rub = [min(max(h * f, -h * p), h * m) for f, p, m in zip(body.rub, plus, minus, strict=True)]
        stop = [0.0] * n
        v = [v0[i] + sum(inverse[i][j] * (push[j] + rub[j]) for j in count) for i in count]

        def give(row: tuple[Any, ...], much: float) -> None:
            j, roll, x, y, turn = row
            b[0] += light * x * much
            b[1] += light * y * much
            b[2] += easy * turn * much
            if j >= 0:
                for i in count:
                    v[i] += inverse[i][j] * roll * much

        def speed(row: tuple[Any, ...]) -> float:
            j, roll, x, y, turn = row
            out = x * b[0] + y * b[1] + turn * b[2]
            return out + roll * v[j] if j >= 0 else out

        def ease(row: tuple[Any, ...]) -> float:
            j, roll, x, y, turn = row
            out = light * (x * x + y * y) + easy * turn * turn
            return out + roll * roll * inverse[j][j] if j >= 0 else out

        eases = [(ease(along), ease(across)) for along, across in body.rows]
        held = []
        for rows, force, grip in zip(body.rows, body.forces, body.grips, strict=True):
            size = hypot(*force)
            share = h * min(1.0, grip / size) if size else 0.0
            held.append([force[0] * share, force[1] * share])
            if share:
                give(rows[0], held[-1][0])
                give(rows[1], held[-1][1])
        walls = [0.0] * len(body.bumps)
        came = [-speed(b["row"]) for b in body.bumps]
        for _ in range(_ROUNDS):
            change = 0.0
            for j in count:
                own = inverse[j][j]
                new = min(max(rub[j] - v[j] / own, -h * plus[j]), h * minus[j])
                down, up = (self.low[j] - self.x[j]) / h, (self.high[j] - self.x[j]) / h
                if new != rub[j]:
                    change = max(change, abs(new - rub[j]) * own * 0.03)
                    for i in count:
                        v[i] += inverse[i][j] * (new - rub[j])
                    rub[j] = new
                free = v[j] - own * stop[j]
                new = (down - free) / own if free < down else (up - free) / own if free > up else 0.0
                if new != stop[j]:
                    change = max(change, abs(new - stop[j]) * own * 0.03)
                    for i in count:
                        v[i] += inverse[i][j] * (new - stop[j])
                    stop[j] = new
            for rows, (own, other), has, grip in zip(body.rows, eases, held, body.grips, strict=True):
                along, across = has[0] - speed(rows[0]) / own, has[1] - speed(rows[1]) / other
                size = hypot(along, across)
                if size > h * grip:
                    along, across = along * h * grip / size, across * h * grip / size
                change = max(change, abs(along - has[0]) * own, abs(across - has[1]) * other)
                give(rows[0], along - has[0])
                give(rows[1], across - has[1])
                has[0], has[1] = along, across
            for k, bump in enumerate(body.bumps):
                own = ease(bump["row"])
                gap = bump["gap"]
                least = -gap / h if gap > 0 else min(-gap / _OUT_S, _PUSHED)
                new = max(walls[k] + (least - speed(bump["row"])) / own, 0.0)
                change = max(change, abs(new - walls[k]) * own)
                give(bump["row"], new - walls[k])
                walls[k] = new
            if change < 1e-6:
                break
        for k, bump in enumerate(body.bumps):
            bump["gap"] += h * speed(bump["row"])
            if walls[k]:
                before = body.touched.get(bump["thing"])
                if (before is None or self.t - before > _APART_S) and came[k] > 0.01:
                    body.hits.append([self.t + h, bump["thing"], came[k]])
                body.touched[bump["thing"]] = self.t
        for k, (rows, has) in enumerate(zip(body.rows, held, strict=True)):
            slip = speed(rows[0]), speed(rows[1])
            body.slips[k] = hypot(*slip)
            if body.slips[k] > 1e-4:
                body.slid[k] += h * body.slips[k]
                self.rubbed -= has[0] * slip[0] + has[1] * slip[1]
            for along, much in zip(rows, has, strict=True):
                body.pushed[0] += along[2] * much
                body.pushed[1] += along[3] * much
            body.forces[k] = [has[0] / h, has[1] / h]
        body.pushed[2] += h
        body.rub = [r / h for r in rub]
        self._ended(h, v0, v, rub, stop)
        u, across, turn = ((old + new) / 2 for old, new in zip(b0, b, strict=True))
        x, y = body.centre
        u, across = u + turn * y, across - turn * x  # of the assembly's origin
        middle = body.turn + h * turn / 2
        body.x += h * (u * cos(middle) - across * sin(middle))
        body.y += h * (u * sin(middle) + across * cos(middle))
        body.turn += h * turn
        body.v = [0.0 if abs(s) < 1e-9 else s for s in b]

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
            "throttle": [getattr(m, "throttle", None) for m in self.motors],
            "armed": [getattr(m, "armed", None) for m in self.motors],
            "rubbed": self.rubbed,
            "stopped": self.stopped,
            "hits": hits,
            **({"body": self.body.report()} if self.body else {}),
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
