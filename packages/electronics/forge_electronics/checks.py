"""Pass/fail checks on simulated waveforms: part ratings, rails, and requirements."""

import re
from collections.abc import Iterable
from typing import Annotated, Any, Literal, Self

import numpy as np
from forge_core.errors import ValidationFailed
from forge_core.schemas import (
    Circuit,
    Component,
    ComponentInstance,
    Id,
    Model,
    ParamValue,
    Requirement,
    SimCheck,
    SimKind,
)
from forge_core.units import Quantity, q
from forge_parts import get_part
from forge_parts.own import base_of
from pydantic import Field, FiniteFloat, model_validator

from forge_electronics.circuit import net_of, quantity
from forge_electronics.devices import SEEN
from forge_electronics.netlist import Analysis
from forge_electronics.ngspice import Array
from forge_electronics.simulation import Waveforms, time_mean
from forge_electronics.switching import CATCH, RIPPLE, missing_ripple
from forge_electronics.validation import logic_high_threshold, logic_low_threshold, supply_pins

RAIL_TOLERANCE = 0.05
POWER_DERATING = 0.6
VOLTAGE_DERATING = 0.8
SUSTAINED_S = 0.01
DEFAULT_TOLERANCE = q("5 %")
CYCLE_MEAN = "average over a switching cycle, without its ripple"

Statistic = Literal["min", "max", "mean", "rms", "peak", "ripple", "final", "at", "cutoff"]
_CHANNEL = re.compile(r"([VIP])\(([^\s()]+)\)")
_METRIC = re.compile(r"(?:(min|max|mean|rms|peak|ripple|final) )?([VIP]\([^\s()]+\))")


class Measurement(Model):
    """One number taken from a run and compared with a target."""

    channel: str = Field(
        description="V(<net>), V(<net>,<net>) for a difference, I(<ref>), I(<ref>.<pin>), or P(<ref>), "
        "the power a component takes in"
    )
    statistic: Statistic = Field(
        default="mean",
        description="Over the run after settle_time. peak: largest absolute value; ripple: max minus min; "
        "at: value at `at`; cutoff (ac): frequency where the response is 3 dB below its maximum",
    )
    at: Quantity | None = Field(default=None, description="Time (tran) or frequency (ac), for `at` only")
    comparator: Literal["eq", "ge", "le"] = "eq"
    target: Quantity | FiniteFloat | None = Field(
        default=None,
        description="Leave out for requirements with a target of their own, which is then used. "
        "ac voltages are gains, so plain numbers",
    )
    tolerance: Quantity | None = Field(
        default=None, description="For eq: absolute, or relative in %. Default 5 %"
    )
    requirement_ids: list[Id] = Field(default_factory=list, description="Requirements this checks")
    name: Annotated[str, Field(max_length=100)] = ""

    @model_validator(mode="after")
    def _shape(self) -> Self:
        if (self.statistic == "at") != (self.at is not None):
            raise ValueError("`at` goes with statistic `at`, and only with it")
        if self.target is None and not self.requirement_ids:
            raise ValueError("give a target, or a requirement that has one")
        return self


class _Window:
    """The settled part of a run."""

    def __init__(self, circuit: Circuit, waves: Waveforms, analysis: Analysis) -> None:
        self.circuit, self.waves, self.analysis = circuit, waves, analysis
        self.nets = {n.name for n in circuit.nets}
        self.refs = {c.ref: c for c in circuit.components}
        self.mask = waves.axis >= (analysis.settled_from if waves.kind is SimKind.SPICE_TRAN else -np.inf)
        self.t = waves.axis[self.mask]
        self.hidden = missing_ripple(circuit, analysis, self.volts, self.amps)

    def cut(self, values: Array) -> Array:
        return values[self.mask]

    def volts(self, net: str) -> Array:
        return self.cut(self.waves.channels[f"V({net})"])

    def amps(self, ref: str, pin: str) -> Array | None:
        """Current into a pin; None if it isn't connected or isn't simulated."""
        if (ref, pin) not in self.waves.netlist.pin_channels:
            return None
        return self.cut(self.waves.pin_current(ref, pin))

    def between(self, ref: str, high: str, low: str) -> Array | None:
        a, b = net_of(self.circuit, ref, high), net_of(self.circuit, ref, low)
        return self.volts(a.name) - self.volts(b.name) if a and b else None

    def range(self, net: str) -> tuple[float, float, str] | None:
        """Lowest and highest voltage with ripple, and how that was obtained. None if it isn't known."""
        volts, half = self.volts(net), self.hidden.nets.get(net, 0.0)
        if half is None or net in self.hidden.average_nets:
            return None
        how = f"; {RIPPLE}" if net in self.hidden.nets else ""
        return float(np.min(volts - half)), float(np.max(volts + half)), how

    def extremes(self, ref: str, high: str, low: str) -> tuple[float, float, str] | None:
        """Like `range`, for the voltage across a part."""
        a, b = net_of(self.circuit, ref, high), net_of(self.circuit, ref, low)
        if a is None or b is None:
            return None
        halves = [self.hidden.nets.get(n.name, 0.0) for n in (a, b)]
        if any(h is None for h in halves) or {a.name, b.name} & self.hidden.average_nets:
            return None
        volts, half = self.volts(a.name) - self.volts(b.name), sum(h for h in halves if h is not None)
        how = f"; {RIPPLE}" if {a.name, b.name} & self.hidden.nets.keys() else ""
        return float(np.min(volts - half)), float(np.max(volts + half)), how

    def rms_peak(self, ref: str, pin: str) -> tuple[float, float, str] | None:
        """RMS over the worst 10 ms and peak, with ripple, and how. None if either isn't known."""
        amps, half = self.amps(ref, pin), self.hidden.pins.get((ref, pin), 0.0)
        if amps is None or half is None or (ref, pin) in self.hidden.average_pins:
            return None
        rms = self.sustained(amps**2 + np.square(half) / 3) ** 0.5  # the ripple is a triangle
        how = f"; {RIPPLE}" if (ref, pin) in self.hidden.pins else ""
        return rms, float(np.max(np.abs(amps) + half)), how

    def sustained(self, values: Array) -> float:
        """Highest mean over any 10 ms, or over the whole window if that is shorter."""
        if len(self.t) < 2 or self.t[-1] - self.t[0] <= SUSTAINED_S:
            return time_mean(self.t, values)
        area = np.concatenate(([0.0], np.cumsum(np.diff(self.t) * (values[1:] + values[:-1]) / 2)))
        starts = np.append(self.t[self.t <= self.t[-1] - SUSTAINED_S], self.t[-1] - SUSTAINED_S)
        return float(
            np.max(np.interp(starts + SUSTAINED_S, self.t, area) - np.interp(starts, self.t, area))
            / SUSTAINED_S
        )

    def series(self, channel: str) -> tuple[Array, str]:
        """A channel by name, with its unit."""
        match = _CHANNEL.fullmatch(channel)
        if match is None:
            raise ValidationFailed(
                f"{channel!r} isn't a channel; use V(<net>), I(<ref>), I(<ref>.<pin>), P(<ref>)"
            )
        kind, inside = match[1], match[2]
        if kind == "P":
            if inside not in self.refs:
                raise ValidationFailed(f"no component {inside!r} in the circuit")
            if self.waves.kind is SimKind.SPICE_AC:
                raise ValidationFailed("power isn't defined for a frequency sweep")
            return self.cut(self.waves.power(self.circuit, inside)), "W"
        if kind == "V" and "," in inside and inside not in self.nets:
            first, _, second = inside.partition(",")
            if {first, second} <= self.nets:
                return self.volts(first) - self.volts(second), "V"
        if channel not in self.waves.channels:
            raise ValidationFailed(
                f"the run has no channel {channel!r}", {"channels": list(self.waves.channels)}
            )
        return self.cut(self.waves.channels[channel]), "V" if kind == "V" else "A"


def _only_average(m: Measurement, where: str) -> ValidationFailed:
    return ValidationFailed(
        f"{m.statistic} {m.channel} can't be measured: this run simulates {where} only as an average over a "
        "switching cycle; use statistic mean"
    )


def _hidden_part(window: _Window, m: Measurement, values: Array) -> tuple[Array, Array | float, str]:
    """(waveform, half its missing ripple, how they were obtained). Refuses what can't be known."""
    hidden, inside = window.hidden, m.channel[2:-1]
    steady = m.statistic in ("mean", "final", "at")  # a value at one moment is that cycle's average
    ref, _, pin = inside.partition(".") if inside not in window.refs else (inside, "", "")
    if m.channel[0] == "V":
        first, _, second = (inside, "", "") if inside in window.nets else inside.partition(",")
        nets = [n for n in (first, second) if n]
        halves = [hidden.nets.get(n, 0.0) for n in nets]
        if steady:
            missing = m.statistic != "mean" and set(nets) & (hidden.nets.keys() | hidden.average_nets)
            return values, 0.0, CYCLE_MEAN if missing else ""
        if any(h is None for h in halves) or set(nets) & hidden.average_nets:
            raise _only_average(m, " and ".join(nets))
        how = RIPPLE if set(nets) & hidden.nets.keys() else ""
        return values, sum(h for h in halves if h is not None), how
    buck = hidden.catch_diode(ref)
    if buck is not None:
        if m.channel[0] == "I" and steady:
            return buck.diode_mean, 0.0, CATCH
        if m.channel[0] == "I" and m.statistic in ("max", "peak") and buck.diode_peak is not None:
            return buck.diode_peak, 0.0, f"inductor current; {RIPPLE}"
        raise ValidationFailed(
            f"{m.statistic} {m.channel} can't be measured: the averaged converter leaves the catch diode's "
            f"current out. mean, max and peak of I({ref}) are estimated"
        )
    pins = [p.id for p in window.refs[ref].pins]
    if steady:
        touched = [(ref, pin or p) in hidden.pins.keys() | hidden.average_pins for p in pins]
        return values, 0.0, CYCLE_MEAN if m.statistic != "mean" and any(touched) else ""
    if m.channel[0] == "P":
        if any((ref, p) in hidden.pins or (ref, p) in hidden.average_pins for p in pins):
            raise _only_average(m, ref)
        return values, 0.0, ""
    pin = pin or pins[0]
    half = hidden.pins.get((ref, pin), 0.0)
    if half is None or (ref, pin) in hidden.average_pins:
        raise _only_average(m, f"the current of {ref}")
    return values, half, RIPPLE if (ref, pin) in hidden.pins else ""


def _measure(window: _Window, m: Measurement) -> tuple[ParamValue, str]:
    """The value, and how it was obtained if it isn't simply simulated."""
    values, unit = window.series(m.channel)
    half: Array | float = 0.0
    how = ""
    if window.waves.kind is SimKind.SPICE_AC:
        gain = np.abs(values)
        if m.statistic == "cutoff":
            below = np.nonzero(gain[int(np.argmax(gain)) :] < gain.max() / np.sqrt(2))[0]
            if not len(below):
                raise ValidationFailed(f"{m.channel} never falls 3 dB below its maximum in this sweep")
            k = int(np.argmax(gain)) + int(below[0])
            limit = np.log(gain.max() / np.sqrt(2))
            log_f = np.interp(-limit, -np.log(gain[k - 1 : k + 1]), np.log(window.t[k - 1 : k + 1]))
            return _round(float(np.exp(log_f)), "Hz"), ""
        values, unit = gain, "" if unit == "V" else "A"
        if m.statistic in ("mean", "rms", "ripple", "final"):
            raise ValidationFailed(f"statistic {m.statistic} makes no sense for a frequency sweep")
    elif m.statistic == "cutoff":
        raise ValidationFailed("cutoff needs an ac run")
    else:
        values, half, how = _hidden_part(window, m, values)
    if m.at is not None:
        axis = "Hz" if window.waves.kind is SimKind.SPICE_AC else "s"
        if not m.at.is_compatible(axis):
            raise ValidationFailed(f"`at` must be in {axis} for this run")
        where = m.at.m_as(axis)
        if not window.t[0] <= where <= window.t[-1]:
            raise ValidationFailed(f"{m.at} is outside the checked part of the run")
        result = float(np.interp(where, window.t, values))
    else:
        result = {
            "min": lambda: float(np.min(values - half)),
            "max": lambda: float(np.max(values + half)),
            "peak": lambda: float(np.max(np.abs(values) + half)),
            "ripple": lambda: float(np.max(values + half) - np.min(values - half)),
            "final": lambda: float(values[-1]),
            "mean": lambda: time_mean(window.t, values),
            "rms": lambda: time_mean(window.t, values**2 + np.square(half) / 3) ** 0.5,
        }[m.statistic]()
    return _round(result, unit), how


def _round(value: float, unit: str) -> ParamValue:
    value = float(f"{value:.6g}")
    return q(value, unit) if unit else value


def compare(
    actual: ParamValue, target: ParamValue, comparator: str, tolerance: Quantity | None
) -> tuple[bool, str]:
    """(passed, the rule in words). Raises ValidationFailed if the two can't be compared."""
    if isinstance(target, Quantity) and isinstance(actual, Quantity) and actual.is_compatible(target.unit):
        a, b, unit = actual.m_as(target.unit), target.value, target.unit
    elif isinstance(target, (int, float)) and isinstance(actual, (int, float)):
        a, b, unit = float(actual), float(target), ""
    else:
        raise ValidationFailed(f"can't compare a measured {actual} with a target of {target}")
    if comparator != "eq":
        words = "at least" if comparator == "ge" else "at most"
        slack = 1e-9 * abs(b)
        return (a >= b - slack if comparator == "ge" else a <= b + slack), f"{words} {target}"
    tolerance = tolerance or DEFAULT_TOLERANCE
    if tolerance.unit in ("%", "percent"):
        band = abs(b) * tolerance.value / 100
    elif unit and tolerance.is_compatible(unit):
        # Differences only, so that offsets such as degC can't creep in.
        band = abs(tolerance.m_as(unit))
    else:
        raise ValidationFailed(f"tolerance {tolerance} doesn't fit a target of {target}")
    return abs(a - b) <= band * (1 + 1e-9), f"{target} within {tolerance}"


def _measured_checks(
    window: _Window, measurements: Iterable[Measurement], requirements: Iterable[Requirement]
) -> list[SimCheck]:
    known = {r.id: r for r in requirements}
    checks = []
    for m in measurements:
        actual, how = _measure(window, m)
        how = f"; {how}" if how else ""
        what = f"{m.statistic} {m.channel}" + (f" {m.at}" if m.at else "")
        own: list[Id] = []
        for requirement_id in m.requirement_ids:
            requirement = known.get(requirement_id)
            if requirement is None:
                raise ValidationFailed(f"no requirement {requirement_id!r}", {"requirement_ids": list(known)})
            if isinstance(requirement.target, (bool, str)) or requirement.target is None:
                own.append(requirement_id)
                continue
            passed, rule = compare(actual, requirement.target, requirement.comparator, requirement.tolerance)
            checks.append(
                SimCheck(
                    name=f"{requirement_id}: {m.name or what}",
                    expected=requirement.target,
                    actual=actual,
                    passed=passed,
                    severity="error" if requirement.priority == "must" else "warning",
                    message=f"{what} must be {rule}{how}",
                    requirement_ids=[requirement_id],
                )
            )
        if m.target is None:
            if own:
                raise ValidationFailed(f"requirement {own[0]!r} has no numeric target, so give one here")
            continue
        if m.requirement_ids and not own:
            raise ValidationFailed(
                "these requirements have their own targets, which are always used; leave out `target`",
                {"requirement_ids": m.requirement_ids},
            )
        passed, rule = compare(actual, m.target, m.comparator, m.tolerance)
        checks.append(
            SimCheck(
                name=m.name or what,
                expected=m.target,
                actual=actual,
                passed=passed,
                message=f"{what} must be {rule}{how}",
                requirement_ids=own,
            )
        )
    return checks


def requirement_measurements(requirements: Iterable[Requirement]) -> list[Measurement]:
    """Requirements whose metric is a channel, e.g. `V(5V)` or `max I(PS1)`, need no explicit measurement."""
    found = []
    for requirement in requirements:
        match = _METRIC.fullmatch((requirement.metric or "").strip())
        target = requirement.target
        if match and target is not None and not isinstance(target, (bool, str)):
            statistic: Any = match[1] or "mean"
            found.append(Measurement(channel=match[2], statistic=statistic, requirement_ids=[requirement.id]))
    return found


class _Auto:
    """Checks that follow from the circuit alone."""

    def __init__(self, window: _Window) -> None:
        self.w = window
        self.circuit = window.circuit
        self.checks: list[SimCheck] = []
        self.skipped: list[str] = []
        """What has a rating but can't be judged from this run."""

    def limit(
        self,
        name: str,
        actual: float,
        limit: float,
        unit: str,
        message: str,
        refs: list[str],
        low: bool = False,
    ) -> None:
        self.checks.append(
            SimCheck(
                name=name,
                expected=_round(limit, unit),
                actual=_round(actual, unit),
                passed=actual >= limit * (1 - 1e-6) if low else actual <= limit * (1 + 1e-6),
                message=message,
                refs=refs,
            )
        )

    def run(self) -> list[SimCheck]:
        for rail in self.circuit.rails:
            found, wanted = self.w.range(rail.net), rail.voltage.m_as("V")
            if found is None:
                self.skipped.append(f"{rail.net} rail")
                continue
            worst = max(found[:2], key=lambda volts: abs(volts - wanted))
            self.checks.append(
                SimCheck(
                    name=f"{rail.net} rail",
                    expected=rail.voltage,
                    actual=_round(worst, "V"),
                    passed=abs(worst - wanted) <= RAIL_TOLERANCE * abs(wanted),
                    message=f"worst value; must stay within {RAIL_TOLERANCE:.0%}{found[2]}",
                )
            )
        for instance in self.circuit.components:
            part = get_part(instance.component_id)
            self.supply_range(instance, part)
            self.ratings(instance, part)
        self.converters()
        self.logic_levels()
        return self.checks

    def supply_range(self, instance: ComponentInstance, part: Component) -> None:
        for prefix, pin in supply_pins(instance, part):
            net = net_of(self.circuit, instance.ref, pin)
            if net is None:
                continue
            found, name = self.w.range(net.name), f"{instance.ref}.{pin}"
            if found is None:
                self.skipped.append(f"{name} supply range")
                continue
            lowest, highest, how = found
            low = quantity(instance, part, f"{prefix}_min", "V")
            high = quantity(instance, part, f"{prefix}_max", "V")
            if low is not None:
                message = "lowest supply voltage the part works at" + how
                self.limit(f"{name} minimum supply", lowest, low, "V", message, [instance.ref], low=True)
            if high is not None:
                message = "highest supply voltage the part allows" + how
                self.limit(f"{name} maximum supply", highest, high, "V", message, [instance.ref])

    def ratings(self, instance: ComponentInstance, part: Component) -> None:
        ref, refs = instance.ref, [instance.ref]

        def rating(name: str, unit: str) -> float | None:
            return quantity(instance, part, name, unit)

        def rms(pin: str) -> float | None:
            amps = self.w.amps(ref, pin)
            return None if amps is None else self.w.sustained(amps**2) ** 0.5

        def outputs(kind: str) -> list[tuple[str, Array]]:
            pins = [(p.id, self.w.amps(ref, p.id)) for p in instance.pins if p.kind == kind]
            return [(pin, amps) for pin, amps in pins if amps is not None]

        category, letter = part.category, part.spice.name if part.spice else ""
        most, pins = rating("max_current", "A"), [p.id for p in instance.pins]
        if category == "power" and most is not None:
            for _, amps in outputs("power_out"):
                message = "highest 10 ms average output current"
                self.limit(f"{ref} output current", self.w.sustained(-amps), most, "A", message, refs)
        elif category == "driver":
            peak = rating("peak_current", "A")
            for pin, _ in outputs("output"):
                name, found = f"{ref}.{pin} current", self.w.rms_peak(ref, pin)
                if found is None:
                    self.skipped.append(name)
                    continue
                if most is not None:
                    self.limit(name, found[0], most, "A", "RMS over the worst 10 ms" + found[2], refs)
                if peak is not None:
                    self.limit(f"{name} peak", found[1], peak, "A", "peak" + found[2], refs)
            total = rating("total_current", "A")
            for pin in (p for p in instance.pins if p.kind in ("power_in", "ground")):
                amps = self.w.amps(ref, pin.id)
                if total is not None and amps is not None:
                    message = "all outputs together, highest 10 ms average"
                    self.limit(
                        f"{ref}.{pin.id} current", self.w.sustained(np.abs(amps)), total, "A", message, refs
                    )
        elif category == "motor":
            rated = rating("rated_current", "A")
            for pin in pins if rated is not None else []:
                found = self.w.rms_peak(ref, pin)
                if found is not None and rated is not None:
                    message = "RMS phase current over the worst 10 ms" + found[2]
                    self.limit(f"{ref}.{pin} current", found[0], rated, "A", message, refs)
                elif self.w.amps(ref, pin) is not None:
                    self.skipped.append(f"{ref}.{pin} current")
        elif category == "mcu":
            source, sink = rating("gpio_source_current", "A"), rating("gpio_sink_current", "A")
            for pin, amps in outputs("bidirectional"):
                if (ref, pin) in self.w.hidden.average_pins:
                    self.skipped.append(f"{ref}.{pin} current")
                    continue
                for limit, value, what in ((source, -amps, "sourced"), (sink, amps, "sunk")):
                    worst = self.w.sustained(np.maximum(value, 0) ** 2) ** 0.5
                    if limit is not None and worst > 1e-5:
                        message = f"RMS current {what} over the worst 10 ms"
                        self.limit(f"{ref}.{pin} current {what}", worst, limit, "A", message, refs)
            rail_limit, rail = rating("rail_max_current", "A"), str(part.params.get("logic_rail_pin"))
            amps = self.w.amps(ref, rail)
            if rail_limit is not None and amps is not None:
                self.limit(
                    f"{ref}.{rail} current", self.w.sustained(-amps), rail_limit, "A", "10 ms average", refs
                )
        elif letter == "L" and most is not None:
            found = self.w.rms_peak(ref, pins[0])
            if found is not None:
                self.limit(f"{ref} current", found[1], most, "A", "peak; saturation" + found[2], refs)
            elif self.w.amps(ref, pins[0]) is not None:
                self.skipped.append(f"{ref} current")
        elif base_of(part.id) in SEEN and most is not None:
            for pin in SEEN[base_of(part.id)].pins:
                amps = self.w.amps(ref, pin)
                if amps is not None:
                    value, message = self.w.sustained(np.abs(amps)), "highest 10 ms average"
                    self.limit(f"{ref}.{pin} current", value, most, "A", message, refs)
        elif category == "semiconductor" and most is not None:
            pin = next(p for p in ("D", "C", "A") if p in pins)
            amps, buck = self.w.amps(ref, pin), self.w.hidden.catch_diode(ref)
            switched = {n.name for n in self.circuit.nets if any(p.ref == ref for p in n.pins)}
            if buck is not None:
                message = f"highest 10 ms average; {CATCH}"
                self.limit(f"{ref} current", self.w.sustained(buck.diode_mean), most, "A", message, refs)
            elif switched & self.w.hidden.average_nets:
                self.skipped.append(f"{ref} current")
            elif amps is not None:
                value = self.w.sustained(np.abs(amps))
                self.limit(f"{ref} current", value, most, "A", "highest 10 ms average", refs)
            allowed = rating("max_voltage", "V")
            if buck is not None:
                found = self.w.range(buck.input_net)
                message = f"peak blocking voltage: the input of {buck.ref}, while its switch is on"
            else:
                found = self.w.extremes(
                    ref, *(("K", "A") if pin == "A" else (pin, "S" if pin == "D" else "E"))
                )
                message = "peak blocking voltage"
            if found is not None and allowed is not None:
                self.limit(f"{ref} voltage", found[1], allowed, "V", message + found[2], refs)
            elif allowed is not None and len(switched) > 1:
                self.skipped.append(f"{ref} voltage")
            gate, gate_max = (
                self.w.between(ref, "G", "S") if "G" in pins else None,
                rating("gate_voltage_max", "V"),
            )
            if gate is not None and gate_max is not None:
                self.limit(f"{ref} gate voltage", float(np.abs(gate).max()), gate_max, "V", "peak", refs)
        elif category in ("switch", "sensor") and most is not None:
            for pin in pins:
                value = rms(pin)
                kind = next(p.kind for p in instance.pins if p.id == pin)
                if value is not None and kind in ("passive", "output") and value > 1e-5:
                    self.limit(f"{ref}.{pin} current", value, most, "A", "RMS over the worst 10 ms", refs)
        watts = rating("power_rating", "W")
        if watts is not None:
            heat = self.w.sustained(self.w.cut(self.w.waves.power(self.circuit, ref)))
            message = f"highest 10 ms average; {POWER_DERATING:.0%} of the {watts:g} W rating"
            self.limit(f"{ref} power", heat, watts * POWER_DERATING, "W", message, refs)
        volts = rating("voltage_rating", "V")
        found = self.w.extremes(ref, pins[0], pins[1]) if volts is not None else None
        if volts is not None and found is None and self.w.between(ref, pins[0], pins[1]) is not None:
            self.skipped.append(f"{ref} voltage")
        if volts is not None and found is not None:
            message = f"peak; {VOLTAGE_DERATING:.0%} of the {volts:g} V rating" + found[2]
            highest = max(abs(found[0]), abs(found[1]))
            self.limit(f"{ref} voltage", highest, volts * VOLTAGE_DERATING, "V", message, refs)
            if pins[0] == "+":
                message = "a polarised capacitor must not be reversed"
                self.limit(f"{ref} polarity", found[0], -0.5, "V", message, refs, low=True)

    def converters(self) -> None:
        """The switch carries the inductor's peak current, which the averaged converter doesn't show."""
        for buck in self.w.hidden.bucks:
            instance = self.w.refs[buck.ref]
            limit = quantity(instance, get_part(instance.component_id), "current_limit", "A")
            if limit is None:
                continue
            if buck.diode_peak is None:
                self.skipped.append(f"{buck.ref} switch current")
                continue
            message = f"peak, against the typical current limit; {RIPPLE}"
            self.limit(
                f"{buck.ref} switch current", float(buck.diode_peak.max()), limit, "A", message, [buck.ref]
            )

    def logic_levels(self) -> None:
        """Do the inputs driven by the controller see valid highs and lows?"""
        if self.w.analysis.is_averaged:
            return
        length = float(self.w.t[-1] - self.w.t[0])
        for s in self.w.analysis.stimuli:
            net = net_of(self.circuit, s.ref, s.pin)
            if net is None or s.start is not None or s.kind in ("pulse", "pullup"):
                continue
            if s.kind == "pwm" and s.frequency and length < 1 / s.frequency.m_as("Hz"):
                continue
            volts = self.w.volts(net.name)
            for pin in net.pins:
                instance = self.w.refs[pin.ref]
                if next(p.kind for p in instance.pins if p.id == pin.pin) != "input":
                    continue
                part, name = get_part(instance.component_id), f"{pin.ref}.{pin.pin}"
                high = logic_high_threshold(self.circuit, instance, part)
                low = logic_low_threshold(self.circuit, instance, part)
                if high is not None and s.kind != "low":
                    message = "lowest voltage read as high"
                    self.limit(
                        f"{name} high level", float(volts.max()), high, "V", message, [pin.ref], low=True
                    )
                if low is not None and s.kind != "high":
                    message = "highest voltage read as low"
                    self.limit(f"{name} low level", float(volts.min()), low, "V", message, [pin.ref])


def run_checks(
    circuit: Circuit,
    waves: Waveforms,
    analysis: Analysis,
    measurements: Iterable[Measurement] = (),
    requirements: Iterable[Requirement] = (),
) -> list[SimCheck]:
    """Every check for a run, requirements first. Names are unique. A sweep gets no rating checks."""
    window, wanted = _Window(circuit, waves, analysis), list(requirements)
    asked = list(measurements)
    covered = {r for m in asked for r in m.requirement_ids}
    if waves.kind is not SimKind.SPICE_AC:
        known = {f"V({n.name})" for n in circuit.nets} | {f"P({c.ref})" for c in circuit.components}
        known |= set(waves.channels)
        implied = requirement_measurements(r for r in wanted if r.id not in covered)
        asked += [m for m in implied if m.channel in known]
    checks = _measured_checks(window, asked, wanted)
    if waves.kind is not SimKind.SPICE_AC:
        checks += _Auto(window).run()
    seen: dict[str, int] = {}
    for check in checks:
        seen[check.name] = seen.get(check.name, 0) + 1
        if seen[check.name] > 1:
            check.name = f"{check.name} ({seen[check.name]})"
    return checks


def unchecked(circuit: Circuit, waves: Waveforms, analysis: Analysis) -> list[str]:
    """What the checks can't tell, because the models leave it out."""
    if waves.kind is SimKind.SPICE_AC:
        return []
    auto = _Auto(_Window(circuit, waves, analysis))
    auto.run()
    notes = list(auto.w.hidden.notes)
    if auto.skipped:
        names = ", ".join(dict.fromkeys(auto.skipped))
        notes.append(f"Not checked, because this run only simulates an average there: {names}")
    return notes


def verdict(checks: Iterable[SimCheck]) -> Literal["pass", "fail", "warn"] | None:
    """None when nothing was checked."""
    found = list(checks)
    failed = {c.severity for c in found if not c.passed}
    if not found:
        return None
    return "fail" if "error" in failed else "warn" if failed else "pass"


def check_assumptions(analysis: Analysis) -> list[str]:
    """How the automatic checks read the waveforms."""
    if analysis.kind == "ac":
        return []
    notes = [
        f"Limits used: rails within {RAIL_TOLERANCE:.0%}, power at most {POWER_DERATING:.0%} and capacitor "
        f"voltage at most {VOLTAGE_DERATING:.0%} of the rating. Heating of parts isn't simulated"
    ]
    if analysis.settled_from > 0:
        notes.append(f"Checks ignore the first {analysis.settled_from * 1e3:g} ms, start-up included")
    return notes
