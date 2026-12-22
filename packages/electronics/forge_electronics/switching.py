"""What averaged models leave out, worked out from what they do simulate.

A buck converter is always simulated as its average over a switching cycle, and so is a PWM-driven bridge in
long runs. Their waveforms therefore lack ripple, and a catch diode seems to carry no current. This module
estimates those quantities for the checks, or says that they are unknown.
"""

from collections.abc import Callable
from dataclasses import dataclass, field

import numpy as np
from forge_core.schemas import Circuit, Component, ComponentInstance
from forge_parts import get_part

from forge_electronics.circuit import net_of, quantity
from forge_electronics.netlist import Analysis
from forge_electronics.ngspice import Array

Pin = tuple[str, str]

RIPPLE = "switching ripple estimated and added"
CATCH = "estimated as inductor current x (1 - Vout/Vin), because the averaged converter leaves it out"


@dataclass
class Buck:
    """One averaged converter with the parts around it. Arrays cover the checked part of the run."""

    ref: str
    input_net: str
    switch_net: str
    output_net: str | None
    diodes: list[str]
    diode_mean: Array
    diode_peak: Array | None


@dataclass
class Switching:
    """Half the peak-to-peak ripple that is missing from a waveform; None where it can't be estimated."""

    bucks: list[Buck] = field(default_factory=list)
    pins: dict[Pin, Array | None] = field(default_factory=dict)
    nets: dict[str, Array | None] = field(default_factory=dict)
    average_pins: set[Pin] = field(default_factory=set)
    """Pins whose current is only right as an average."""
    average_nets: set[str] = field(default_factory=set)
    """Nets that really switch between levels, so only their average voltage is right."""
    notes: list[str] = field(default_factory=list)

    def catch_diode(self, ref: str) -> Buck | None:
        return next((b for b in self.bucks if ref in b.diodes), None)


def _letter(part: Component) -> str:
    return part.spice.name if part.spice and part.spice.kind == "primitive" else ""


def _other_pin(instance: ComponentInstance, pin: str) -> str:
    return next(p.id for p in instance.pins if p.id != pin)


def missing_ripple(
    circuit: Circuit,
    analysis: Analysis,
    volts: Callable[[str], Array],
    amps: Callable[[str, str], Array | None],
) -> Switching:
    found = Switching()
    parts = {c.ref: (c, get_part(c.component_id)) for c in circuit.components}
    for instance, part in parts.values():
        if part.params.get("regulator_type") == "buck":
            _add_buck(found, circuit, parts, instance, part, volts, amps)
    if analysis.is_averaged:
        _add_bridges(found, circuit, parts, analysis, volts)
    return found


def _capacitors(
    circuit: Circuit, parts: dict[str, tuple[ComponentInstance, Component]], net: str
) -> list[str]:
    pins = next(n.pins for n in circuit.nets if n.name == net)
    return [p.ref for p in pins if _letter(parts[p.ref][1]) == "C"]


def _add_buck(
    found: Switching,
    circuit: Circuit,
    parts: dict[str, tuple[ComponentInstance, Component]],
    instance: ComponentInstance,
    part: Component,
    volts: Callable[[str], Array],
    amps: Callable[[str, str], Array | None],
) -> None:
    ref = instance.ref
    vin_pin = next(p.id for p in instance.pins if p.kind == "power_in")
    out_pin = next(p.id for p in instance.pins if p.kind == "power_out")
    source, switch = net_of(circuit, ref, vin_pin), net_of(circuit, ref, out_pin)
    into = amps(ref, out_pin)
    if source is None or switch is None or into is None:
        return
    current, vin, vsw = np.maximum(-into, 0), volts(source.name), volts(switch.name)
    duty = np.clip(vsw / np.maximum(vin, 0.1), 0, 1)

    inductor = next((p for p in switch.pins if _letter(parts[p.ref][1]) == "L"), None)
    frequency = quantity(instance, part, "switching_frequency", "Hz")
    half: Array | None = None
    output = None
    if inductor is not None:
        coil, coil_part = parts[inductor.ref]
        output = net_of(circuit, inductor.ref, _other_pin(coil, inductor.pin))
        henry = quantity(coil, coil_part, "value", "H")
        if henry and frequency:
            half = np.maximum(vsw, 0) * (1 - duty) / (2 * henry * frequency)
        for pin in coil.pins:
            found.pins[inductor.ref, pin.id] = half
    found.pins[ref, out_pin] = half
    found.average_pins |= {(ref, p.id) for p in instance.pins if p.kind in ("power_in", "ground")}
    found.average_nets.add(switch.name)

    diodes = [
        p.ref for p in switch.pins if p.pin == "K" and {x.id for x in parts[p.ref][0].pins} == {"A", "K"}
    ]
    buck = Buck(
        ref=ref,
        input_net=source.name,
        switch_net=switch.name,
        output_net=output.name if output else None,
        diodes=diodes,
        diode_mean=current * (1 - duty),
        diode_peak=None if half is None else current + half,
    )
    found.bucks.append(buck)

    def capacitor_ripple(net: str, step: Array | None, charge: Array) -> Array | None:
        """Half the ripple voltage with the best single capacitor on a net. The others only reduce it."""
        halves = []
        for name in _capacitors(circuit, parts, net):
            c, c_part = parts[name]
            farad, esr = quantity(c, c_part, "value", "F"), quantity(c, c_part, "series_resistance", "ohm")
            found.average_pins |= {(name, p.id) for p in c.pins}
            if farad and esr is not None and step is not None:
                halves.append((step * esr + charge / farad) / 2)
        return min(halves, key=lambda h: float(h.max())) if halves else None

    if output is not None:
        swing = None if half is None else 2 * half
        charge = np.zeros_like(vin) if half is None or not frequency else half / (4 * frequency)
        found.nets[output.name] = capacitor_ripple(output.name, swing, charge)
    charge = current * duty * (1 - duty) / frequency if frequency else np.zeros_like(vin)
    found.nets[source.name] = capacitor_ripple(source.name, buck.diode_peak, charge)

    rms_in = float(np.max(current * np.sqrt(duty * (1 - duty))))
    rms_out = (
        "" if half is None else f" and about {float(half.max()) / 3**0.5:.2g} A in its output capacitors"
    )
    found.notes.append(
        f"Not checked: capacitor ripple current at {ref}. It is about {rms_in:.2g} A RMS in its input "
        f"capacitors{rms_out}; compare that with their datasheets"
    )


def _add_bridges(
    found: Switching,
    circuit: Circuit,
    parts: dict[str, tuple[ComponentInstance, Component]],
    analysis: Analysis,
    volts: Callable[[str], Array],
) -> None:
    """Drivers whose PWM inputs were replaced by an average."""
    unknown = []
    for s in analysis.stimuli:
        signal = net_of(circuit, s.ref, s.pin) if s.kind == "pwm" and s.frequency else None
        if signal is None or s.frequency is None:
            continue
        found.average_nets.add(signal.name)
        found.average_pins |= {(p.ref, p.pin) for p in signal.pins}
        for ref in sorted({p.ref for p in signal.pins}):
            instance, part = parts[ref]
            supply = part.params.get("motor_supply_pin")
            source = net_of(circuit, ref, str(supply)) if supply else None
            if part.category != "driver" or source is None:
                continue
            found.average_pins |= {(ref, p.id) for p in instance.pins if p.kind in ("power_in", "ground")}
            pin = next(p.pin for p in signal.pins if p.ref == ref)
            bridge = pin.partition("IN")[0] + "OUT"  # AIN2 drives AOUT1 and AOUT2; IN2 drives OUT1 and OUT2
            nets = [net_of(circuit, ref, p.id) for p in instance.pins if p.id.startswith(bridge)]
            outputs = [n for n in nets if n is not None]
            loads = {p.ref for n in outputs for p in n.pins if p.ref != ref}
            henries = [quantity(*parts[r], "winding_inductance", "H") for r in loads]
            half: Array | None = None
            if not outputs:
                continue
            if len(henries) == 1 and henries[0]:
                # Largest at 50 % duty; the real duty gives less.
                half = np.abs(volts(source.name)) / (8 * henries[0] * s.frequency.m_as("Hz"))
            else:
                unknown.append(ref)
            for net in outputs:
                found.average_nets.add(net.name)
                for p in net.pins:
                    found.pins[p.ref, p.pin] = half
    if unknown:
        found.notes.append(
            f"Not checked: output currents of {', '.join(sorted(set(unknown)))}. PWM is averaged in this run "
            "and the load's inductance isn't known, so their ripple isn't either; use a run shorter than 1 s"
        )
