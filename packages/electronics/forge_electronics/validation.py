"""Static design-rule checks: what can be found wrong without simulating."""

from typing import Literal

from forge_core.schemas import Circuit, Component, ComponentInstance, Model, Net
from forge_core.units import Quantity, q
from forge_parts import get_part
from pydantic import Field

from forge_electronics.circuit import net_of, param, quantity


class CircuitIssue(Model):
    code: str = Field(description="Stable identifier, e.g. floating_pin")
    severity: Literal["error", "warning"]
    message: str
    refs: list[str] = Field(default_factory=list)
    nets: list[str] = Field(default_factory=list)


class RailBudget(Model):
    """Worst-case load on one supply or regulator output."""

    source: str = Field(description="Ref of the supply or regulator")
    net: str
    load: Quantity
    capacity: Quantity | None = None
    unknown_loads: list[str] = Field(
        default_factory=list, description="Refs on this rail whose current isn't known"
    )


class ValidationReport(Model):
    ok: bool = Field(description="True when there are no errors; warnings may remain")
    issues: list[CircuitIssue] = Field(default_factory=list)
    power_budget: list[RailBudget] = Field(default_factory=list)


class _Design:
    def __init__(self, circuit: Circuit) -> None:
        self.circuit = circuit
        self.instances = {c.ref: c for c in circuit.components}
        self.parts: dict[str, Component] = {c.ref: get_part(c.component_id) for c in circuit.components}
        self.nets = {(p.ref, p.pin): n for n in circuit.nets for p in n.pins}
        self.issues: list[CircuitIssue] = []

    def add(
        self,
        code: str,
        severity: Literal["error", "warning"],
        message: str,
        refs: list[str] | None = None,
        nets: list[str] | None = None,
    ) -> None:
        self.issues.append(
            CircuitIssue(code=code, severity=severity, message=message, refs=refs or [], nets=nets or [])
        )

    def items(self) -> list[tuple[ComponentInstance, Component]]:
        return [(c, self.parts[c.ref]) for c in self.circuit.components]

    def pin_kind(self, ref: str, pin: str) -> str:
        return next(p.kind for p in self.instances[ref].pins if p.id == pin)

    def is_supply(self, ref: str) -> bool:
        return self.parts[ref].params.get("supply_kind") == "source"


def _check_pins(d: _Design) -> None:
    for instance, part in d.items():
        connected = [p for p in instance.pins if (instance.ref, p.id) in d.nets]
        if not connected:
            d.add(
                "unconnected_component",
                "error",
                f"{instance.ref} isn't connected to anything",
                [instance.ref],
            )
            continue
        for pin in instance.pins:
            if (instance.ref, pin.id) in d.nets:
                continue
            name = f"{instance.ref}.{pin.id}"
            if pin.kind == "ground":
                d.add("floating_pin", "error", f"ground pin {name} isn't connected", [instance.ref])
            elif pin.kind == "power_in" and part.category != "mcu":
                d.add("floating_pin", "error", f"supply pin {name} isn't connected", [instance.ref])
            elif pin.kind == "passive" and part.category != "connector" and pin.id != "COM":
                if pin.id == "ILIM" or pin.id in ("AISEN", "BISEN"):
                    continue  # these have a safe default when open
                # An SPDT switch or a potentiometer can work with one end open, and so can parts that hold
                # several things, such as a keypad, a joystick with a button, or an LED with three colours.
                spare = (
                    len(instance.pins) > 2
                    and (
                        part.category in ("switch", "passive", "sensor", "display") or len(instance.pins) > 3
                    )
                    and pin.id not in ("CC", "K", "A1", "A2")
                )
                d.add(
                    "floating_pin", "warning" if spare else "error", f"{name} isn't connected", [instance.ref]
                )
            elif pin.kind == "input" and part.category == "semiconductor":
                d.add("floating_pin", "error", f"control pin {name} isn't connected", [instance.ref])
            elif pin.kind == "input" and part.category != "mcu":
                d.add("floating_input", "warning", f"input {name} isn't connected", [instance.ref])
        if part.category == "mcu" and not _mcu_powered(d, instance, part):
            d.add(
                "mcu_usb_powered",
                "warning",
                f"{instance.ref} has no supply connection, so it must be powered from its USB port",
                [instance.ref],
            )
    for net in d.circuit.nets:
        if len(net.pins) == 1:
            pin = net.pins[0]
            d.add(
                "dangling_net",
                "error",
                f"net {net.name!r} has only one connection ({pin.ref}.{pin.pin})",
                [pin.ref],
                [net.name],
            )


def _check_catch_diodes(d: _Design) -> None:
    """The averaged converter model works without its diode; the real one doesn't."""
    for instance, part in d.items():
        if part.params.get("regulator_type") != "buck":
            continue
        out = next(p.id for p in instance.pins if p.kind == "power_out")
        net = d.nets.get((instance.ref, out))
        if net is None:
            continue
        for pin in net.pins:
            anode = d.nets.get((pin.ref, "A")) if pin.pin == "K" else None
            if anode is not None and anode.kind == "ground":
                break
        else:
            d.add(
                "missing_catch_diode",
                "error",
                f"{instance.ref} needs a catch diode from ground (A) to {net.name} (K)",
                [instance.ref],
                [net.name],
            )


def _mcu_powered(d: _Design, instance: ComponentInstance, part: Component) -> bool:
    pins = (part.params.get("supply_input_pin"), part.params.get("logic_rail_pin"))
    return any((instance.ref, p) in d.nets for p in pins)


def _check_ground(d: _Design) -> None:
    grounds = [n for n in d.circuit.nets if n.kind == "ground"]
    if d.circuit.components and not grounds:
        d.add("missing_ground", "error", "the circuit has no ground net")
    if len(grounds) > 1:
        names = [n.name for n in grounds]
        d.add("split_ground", "error", f"ground nets aren't joined: {', '.join(names)}", nets=names)
    for net in d.circuit.nets:
        kinds = {(p.ref, d.pin_kind(p.ref, p.pin)) for p in net.pins}
        ground_refs = sorted(ref for ref, kind in kinds if kind == "ground")
        if net.kind != "ground" and ground_refs:
            d.add(
                "ground_pin_off_ground",
                "error",
                f"ground pins of {', '.join(ground_refs)} are on {net.name!r}, which isn't a ground net",
                ground_refs,
                [net.name],
            )
        live = sorted(ref for ref, kind in kinds if kind == "power_out")
        if net.kind == "ground" and live:
            d.add(
                "shorted_rail",
                "error",
                f"supply outputs of {', '.join(live)} are shorted to ground",
                live,
                [net.name],
            )


def _check_shorts(d: _Design) -> None:
    for net in d.circuit.nets:
        outputs = [p for p in net.pins if d.pin_kind(p.ref, p.pin) == "power_out"]
        refs = sorted({p.ref for p in outputs})
        if len(refs) > 1:
            d.add(
                "shorted_rail",
                "error",
                f"supply outputs of {', '.join(refs)} are tied together on {net.name!r}",
                refs,
                [net.name],
            )
        drivers = sorted({p.ref for p in net.pins if d.pin_kind(p.ref, p.pin) == "output"})
        open_drain = [r for r in drivers if d.parts[r].category in ("sensor",) or "uln" in d.parts[r].id]
        if len(drivers) - len(open_drain) > 1 or (outputs and len(drivers) > len(open_drain)):
            d.add(
                "output_conflict",
                "error",
                f"outputs of {', '.join(sorted({*drivers, *refs}))} drive the same net {net.name!r}",
                sorted({*drivers, *refs}),
                [net.name],
            )
    rails = {r.net: r for r in d.circuit.rails}
    for instance in d.circuit.components:
        if len(instance.pins) != 2:
            continue
        a, b = (d.nets.get((instance.ref, p.id)) for p in instance.pins)
        if a is None or b is None:
            continue
        if a.name == b.name:
            code = "shorted_rail" if d.is_supply(instance.ref) else "shorted_component"
            message = f"both ends of {instance.ref} are on {a.name!r}"
            d.add(code, "error", message, [instance.ref], [a.name])
        elif _is_wire(d, instance) and {a.kind, b.kind} == {"ground", "power"}:
            d.add(
                "shorted_rail",
                "error",
                f"{instance.ref} is a short circuit between {a.name!r} and {b.name!r}",
                [instance.ref],
                [a.name, b.name],
            )
    for net in d.circuit.nets:
        if net.kind == "ground" and net.name in rails and rails[net.name].voltage.m_as("V") != 0:
            d.add("shorted_rail", "error", f"rail {net.name!r} is a ground net", nets=[net.name])


def _is_wire(d: _Design, instance: ComponentInstance) -> bool:
    """True for a resistor or inductor that carries DC with almost no resistance."""
    part = d.parts[instance.ref]
    if part.spice is None or part.spice.kind != "primitive":
        return False
    if part.spice.name == "L":
        return True
    ohms = quantity(instance, part, "value", "ohm") if part.spice.name == "R" else None
    return ohms is not None and ohms < 0.01


def _check_voltages(d: _Design) -> None:
    """Compare declared rails and fixed outputs with what each supply pin accepts."""
    levels: dict[str, float] = {r.net: r.voltage.m_as("V") for r in d.circuit.rails}
    for instance, part in d.items():
        volts = quantity(instance, part, "output_voltage", "V")
        if volts is None:
            continue
        for pin in instance.pins:
            net = d.nets.get((instance.ref, pin.id))
            if pin.kind != "power_out" or net is None:
                continue
            if (
                d.is_supply(instance.ref)
                and net.name in levels
                and abs(levels[net.name] - volts) > 0.05 * volts
            ):
                d.add(
                    "rail_mismatch",
                    "error",
                    f"rail {net.name!r} is {levels[net.name]:g} V but {instance.ref} gives {volts:g} V",
                    [instance.ref],
                    [net.name],
                )
            if d.is_supply(instance.ref) or part.params.get("regulator_type") == "linear":
                levels.setdefault(net.name, volts)
    for instance, part in d.items():
        for prefix, pin_id in supply_pins(instance, part):
            net = d.nets.get((instance.ref, pin_id))
            volts = levels.get(net.name) if net else None
            if net is None or volts is None:
                continue
            low = quantity(instance, part, f"{prefix}_min", "V")
            high = quantity(instance, part, f"{prefix}_max", "V")
            if (low is not None and volts < low * 0.999) or (high is not None and volts > high * 1.001):
                span = f"{low if low is not None else 0:g} to {high:g} V" if high else f"at least {low:g} V"
                d.add(
                    "supply_out_of_range",
                    "error",
                    f"{instance.ref}.{pin_id} is on {net.name!r} at {volts:g} V but accepts {span}",
                    [instance.ref],
                    [net.name],
                )


def supply_pins(instance: ComponentInstance, part: Component) -> list[tuple[str, str]]:
    """(parameter prefix, pin id) for every supply input with known limits."""
    pins = []
    motor, logic = part.params.get("motor_supply_pin"), part.params.get("logic_supply_pin")
    if part.category == "mcu":
        pins.append(("input_voltage", str(part.params.get("supply_input_pin"))))
        if instance.params.get("supply_voltage_max") or "supply_voltage_max" in part.params:
            pins.append(("supply_voltage", str(part.params.get("logic_rail_pin"))))
        return pins
    if logic:
        pins.append(("logic_supply", str(logic)))
    if motor:
        pins.append(("supply_voltage", str(motor)))
    else:
        inputs = [p.id for p in instance.pins if p.kind == "power_in"]
        pins += [("supply_voltage", p) for p in inputs]
    return pins


def _load_current(instance: ComponentInstance, part: Component) -> float | None:
    """Worst-case DC current a part draws from its supply pin, in A. None if unknown."""

    def amps(name: str) -> float | None:
        return quantity(instance, part, name, "A")

    if part.params.get("motor_type") in ("hobby_servo", "smart_servo"):
        return amps("stall_current")
    return amps("supply_current")


def _driven_motors(d: _Design, ref: str) -> list[str]:
    """Motors wired to the outputs of a driver."""
    nets = {n.name for (r, pin), n in d.nets.items() if r == ref and d.pin_kind(r, pin) == "output"}
    return sorted(
        {
            p.ref
            for n in d.circuit.nets
            if n.name in nets
            for p in n.pins
            if d.parts[p.ref].category == "motor" and p.ref != ref
        }
    )


def _driver_load(d: _Design, instance: ComponentInstance, part: Component) -> tuple[float, list[str]]:
    """Worst-case motor-supply current of a driver: stalled DC motors, or both stepper phases at the limit."""
    total, unknown = _load_current(instance, part) or 0.0, []
    limit = quantity(instance, part, "current_limit", "A")
    for motor in _driven_motors(d, instance.ref):
        m_instance, m_part = d.instances[motor], d.parts[motor]
        stall = quantity(m_instance, m_part, "stall_current", "A")
        if stall is not None:
            total += stall
        elif limit is not None:  # the two phases are 90 degrees apart: sin + cos peaks at sqrt(2)
            total += 2**0.5 * limit
        else:
            unknown.append(motor)
    return total, unknown


def _power_budget(d: _Design) -> list[RailBudget]:
    """Worst-case current on every supply and regulator output, regulators' inputs included."""
    budgets: dict[str, RailBudget] = {}
    visiting: set[str] = set()

    def source_net(ref: str) -> tuple[Net | None, str]:
        part = d.parts[ref]
        out = [p for p in d.instances[ref].pins if p.kind == "power_out"]
        net = d.nets.get((ref, out[0].id)) if out else None
        if net and part.params.get("regulator_type") == "buck":
            net = _after_inductor(d, net) or net
        return net, out[0].id if out else ""

    def budget(ref: str) -> RailBudget | None:
        if ref in budgets:
            return budgets[ref]
        net, _ = source_net(ref)
        if net is None or ref in visiting:
            return None
        visiting.add(ref)
        total, unknown = 0.0, []
        for pin in net.pins:
            if pin.ref == ref or d.pin_kind(pin.ref, pin.pin) != "power_in":
                continue
            amps, missing = consumer(pin.ref, pin.pin)
            total += amps
            unknown += missing
        capacity = quantity(d.instances[ref], d.parts[ref], "max_current", "A")
        rail = next((r for r in d.circuit.rails if r.net == net.name and r.max_current), None)
        if rail and rail.max_current:
            capacity = min(capacity or float("inf"), rail.max_current.m_as("A"))
        result = RailBudget(
            source=ref,
            net=net.name,
            load=q(round(total, 6), "A"),
            capacity=None if capacity is None else q(capacity, "A"),
            unknown_loads=sorted(set(unknown)),
        )
        budgets[ref] = result
        visiting.discard(ref)
        return result

    def consumer(ref: str, pin: str) -> tuple[float, list[str]]:
        instance, part = d.instances[ref], d.parts[ref]
        if part.params.get("regulator_type"):
            own = _load_current(instance, part) or 0.0
            downstream = budget(ref)
            if downstream is None:
                return own, []
            amps = downstream.load.m_as("A")
            if part.params["regulator_type"] == "buck":
                amps *= _buck_ratio(d, instance, part, pin, downstream.net)
            return own + amps, downstream.unknown_loads
        if part.category == "driver":
            if pin == part.params.get("logic_supply_pin") and pin != part.params.get("motor_supply_pin"):
                return 0.0, []
            return _driver_load(d, instance, part)
        amps = _load_current(instance, part)
        return (0.0, [ref]) if amps is None else (amps, [])

    for instance, part in d.items():
        if d.is_supply(instance.ref) or part.params.get("regulator_type"):
            budget(instance.ref)
    return [budgets[r] for r in sorted(budgets)]


def _after_inductor(d: _Design, net: Net) -> Net | None:
    for pin in net.pins:
        spice = d.parts[pin.ref].spice
        if spice and spice.kind == "primitive" and spice.name == "L":
            other = next(p.id for p in d.instances[pin.ref].pins if p.id != pin.pin)
            return d.nets.get((pin.ref, other))
    return None


def _rail_volts(d: _Design, net: str) -> float | None:
    for rail in d.circuit.rails:
        if rail.net == net:
            return rail.voltage.m_as("V")
    for instance, part in d.items():
        for pin in instance.pins:
            found = d.nets.get((instance.ref, pin.id))
            if pin.kind == "power_out" and found and found.name == net:
                return quantity(instance, part, "output_voltage", "V")
    return None


def _buck_ratio(d: _Design, instance: ComponentInstance, part: Component, pin: str, out: str) -> float:
    """Input current per ampere of output current. 1 (the worst case) if a voltage isn't known."""
    source = d.nets.get((instance.ref, pin))
    v_in = _rail_volts(d, source.name) if source else None
    v_out = quantity(instance, part, "output_voltage", "V") or _rail_volts(d, out)
    efficiency = param(instance, part, "efficiency")
    if not v_in or not v_out or not isinstance(efficiency, float):
        return 1.0
    return min(1.0, v_out / (v_in * efficiency))


def _check_budget(d: _Design, budgets: list[RailBudget]) -> None:
    for item in budgets:
        if item.capacity and item.load.m_as("A") > item.capacity.m_as("A") * 1.0001:
            d.add(
                "power_over_budget",
                "error",
                f"{item.source} can supply {item.capacity} on {item.net!r} but the worst-case load is"
                f" {item.load.value:.3g} A",
                [item.source],
                [item.net],
            )
        if item.unknown_loads:
            d.add(
                "unknown_load",
                "warning",
                f"the budget of {item.net!r} leaves out {', '.join(item.unknown_loads)}: current not known",
                item.unknown_loads,
                [item.net],
            )


def _check_logic(d: _Design) -> None:
    """Can each MCU's high level be read by the inputs it drives?"""
    for net in d.circuit.nets:
        mcus = [p.ref for p in net.pins if d.parts[p.ref].category == "mcu"]
        gpio = [
            r for r in mcus if any(p.ref == r and d.pin_kind(r, p.pin) == "bidirectional" for p in net.pins)
        ]
        for ref in gpio:
            volts = quantity(d.instances[ref], d.parts[ref], "logic_voltage", "V")
            for pin in net.pins:
                if pin.ref == ref or d.pin_kind(pin.ref, pin.pin) != "input" or volts is None:
                    continue
                need = logic_high_threshold(d.circuit, d.instances[pin.ref], d.parts[pin.ref])
                if need is not None and volts < need:
                    d.add(
                        "logic_level",
                        "error",
                        f"{ref} drives {pin.ref}.{pin.pin} with {volts:g} V but a high needs {need:g} V",
                        [ref, pin.ref],
                        [net.name],
                    )


def logic_high_threshold(circuit: Circuit, instance: ComponentInstance, part: Component) -> float | None:
    """Lowest voltage the part reads as high. Ratio-based parts need a declared rail on their logic supply."""
    return _threshold(circuit, instance, part, "logic_high_min")


def logic_low_threshold(circuit: Circuit, instance: ComponentInstance, part: Component) -> float | None:
    """Highest voltage the part reads as low."""
    return _threshold(circuit, instance, part, "logic_low_max")


def _threshold(circuit: Circuit, instance: ComponentInstance, part: Component, name: str) -> float | None:
    fixed = quantity(instance, part, f"{name}_in", "V")
    ratio = param(instance, part, f"{name}_ratio")
    if fixed is not None or not isinstance(ratio, float):
        return fixed
    net = net_of(circuit, instance.ref, str(part.params.get("logic_supply_pin")))
    rail = next((r for r in circuit.rails if net and r.net == net.name), None)
    return ratio * rail.voltage.m_as("V") if rail else None


def _check_parts(d: _Design) -> None:
    unverified = [c.ref for c, part in d.items() if part.verification == "unverified"]
    if unverified:
        d.add(
            "unverified_part",
            "warning",
            f"library data of {', '.join(unverified)} hasn't been checked against a datasheet",
            unverified,
        )


def validate_circuit(circuit: Circuit) -> ValidationReport:
    """Run every static check. Errors come first."""
    d = _Design(circuit)
    if not circuit.components:
        d.add("empty_circuit", "error", "the circuit has no components")
    _check_pins(d)
    _check_ground(d)
    _check_catch_diodes(d)
    _check_shorts(d)
    _check_voltages(d)
    _check_logic(d)
    _check_parts(d)
    budgets = _power_budget(d)
    _check_budget(d, budgets)
    issues = sorted(d.issues, key=lambda i: i.severity != "error")
    return ValidationReport(
        ok=not any(i.severity == "error" for i in issues), issues=issues, power_budget=budgets
    )
