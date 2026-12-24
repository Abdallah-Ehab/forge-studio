"""Editing operations on `forge_core.schemas.Circuit`. All of them change the circuit in place."""

import re
from collections.abc import Iterable

from forge_core.errors import Conflict, NotFound, ValidationFailed
from forge_core.schemas import (
    Circuit,
    Component,
    ComponentCategory,
    ComponentInstance,
    Net,
    Params,
    ParamValue,
    Pin,
    PinId,
    PinRef,
    PowerRail,
)
from forge_core.units import Quantity
from forge_parts import get_part
from pydantic import ValidationError

_PREFIX = {
    ComponentCategory.MCU: "U",
    ComponentCategory.DRIVER: "U",
    ComponentCategory.SENSOR: "U",
    ComponentCategory.POWER: "PS",
    ComponentCategory.MOTOR: "M",
    ComponentCategory.SEMICONDUCTOR: "Q",
    ComponentCategory.DISPLAY: "DS",
    ComponentCategory.SWITCH: "SW",
    ComponentCategory.CONNECTOR: "J",
    ComponentCategory.PASSIVE: "R",
}
# Parts whose usual letters are not those of their category.
_USUAL = {
    "battery-": "BT",
    "buzzer-": "BZ",
    "relay-": "K",
    "photoresistor-": "R",
    "thermistor-": "R",
    "kingbright-wp154a4": "D",
    "led-strip-": "D",
}
_GROUND_NAME = re.compile(r"(?:[ADP]?GND|VSS|0)", re.IGNORECASE)


def ref_prefix(part: Component) -> str:
    """Customary designator letter(s) for a part."""
    for name, letters in _USUAL.items():
        if part.id.startswith(name):
            return letters
    if part.spice and part.spice.kind == "primitive":
        return part.spice.name[0]
    if part.category is ComponentCategory.POWER and "regulator_type" in part.params:
        return "U"
    if {p.id for p in part.pins} == {"A", "K"}:
        return "D"
    return _PREFIX[part.category]


def next_ref(circuit: Circuit, prefix: str) -> str:
    used = {c.ref.upper() for c in circuit.components}
    number = 1
    while f"{prefix}{number}".upper() in used:
        number += 1
    return f"{prefix}{number}"


def find_component(circuit: Circuit, ref: str) -> ComponentInstance:
    for component in circuit.components:
        if component.ref == ref:
            return component
    raise NotFound(f"no component {ref!r} in the circuit", {"refs": [c.ref for c in circuit.components]})


def find_net(circuit: Circuit, name: str) -> Net | None:
    return next((n for n in circuit.nets if n.name == name), None)


def net_of(circuit: Circuit, ref: str, pin: str) -> Net | None:
    return next((n for n in circuit.nets if any((p.ref, p.pin) == (ref, pin) for p in n.pins)), None)


def bridge_of(pin: PinId) -> tuple[PinId, tuple[PinId, PinId]] | None:
    """The other input of the same H-bridge, and its two outputs, or None if the pin is no such input.
    For AIN2 these are AIN1 and AOUT1, AOUT2, for IN3 IN4 and OUT3, OUT4, and for A-IB A-IA and A-OA, A-OB."""
    if found := re.fullmatch(r"(\w?)IN(\d)", pin):
        first = int(found[2]) - 1 + int(found[2]) % 2
        partner = first + int(found[2]) % 2
        return f"{found[1]}IN{partner}", (f"{found[1]}OUT{first}", f"{found[1]}OUT{first + 1}")
    if found := re.fullmatch(r"(\w-)I([AB])", pin):
        return f"{found[1]}I{'B' if found[2] == 'A' else 'A'}", (f"{found[1]}OA", f"{found[1]}OB")
    return None


def param(instance: ComponentInstance, part: Component, name: str) -> ParamValue | None:
    """A parameter's value: the instance's own first, then the library's."""
    if name == "value" and instance.value is not None:
        return instance.value
    return instance.params.get(name, part.params.get(name))


def quantity(instance: ComponentInstance, part: Component, name: str, unit: str) -> float | None:
    """A physical parameter as a number in `unit`, or None if it isn't known."""
    value = param(instance, part, name)
    if value is None:
        return None
    if not isinstance(value, Quantity):
        raise ValidationFailed(f"{instance.ref}: {name} must be a quantity in {unit}")
    return value.m_as(unit)


def _check_override(part: Component, name: str, value: ParamValue) -> None:
    known = part.params.get(name)
    if isinstance(known, Quantity) and not (isinstance(value, Quantity) and value.is_compatible(known.unit)):
        raise ValidationFailed(f"{part.id}: {name} must be a quantity compatible with {known.unit}")
    if known is not None and not isinstance(known, Quantity) and isinstance(value, Quantity):
        raise ValidationFailed(f"{part.id}: {name} has no unit; give a plain value")


def _check_settings(part: Component, value: ParamValue | None, params: Params) -> None:
    if value is not None:
        if "value" not in part.params:
            raise ValidationFailed(f"{part.id} has a fixed value; override its params instead")
        _check_override(part, "value", value)
    for name, item in params.items():
        _check_override(part, name, item)


def add_component(
    circuit: Circuit,
    part_id: str,
    ref: str | None = None,
    value: ParamValue | None = None,
    params: Params | None = None,
) -> ComponentInstance:
    """Place a library part. The ref is assigned if it isn't given."""
    part = get_part(part_id)
    if not part.pins:
        raise ValidationFailed(f"{part.id} has no electrical pins, so it can't go in a circuit")
    ref = ref or next_ref(circuit, ref_prefix(part))
    if any(c.ref.lower() == ref.lower() for c in circuit.components):
        raise Conflict(f"ref {ref!r} is already in use")
    _check_settings(part, value, params or {})
    try:
        instance = ComponentInstance(
            ref=ref,
            component_id=part.id,
            category=part.category,
            value=value,
            params=params or {},
            pins=part.pins,
        )
    except ValidationError as exc:
        raise ValidationFailed(f"invalid ref {ref!r}: no spaces, parentheses or dots") from exc
    circuit.components.append(instance)
    return instance


def update_component(
    circuit: Circuit, ref: str, value: ParamValue | None = None, params: Params | None = None
) -> ComponentInstance:
    """Change a component's value or add to its parameter overrides."""
    instance = find_component(circuit, ref)
    part = get_part(instance.component_id)
    _check_settings(part, value, params or {})
    if value is not None:
        instance.value = value
    instance.params = {**instance.params, **(params or {})}
    return instance


def _find_pin(circuit: Circuit, target: PinRef) -> Pin:
    component = find_component(circuit, target.ref)
    for pin in component.pins:
        if pin.id == target.pin:
            return pin
    raise NotFound(
        f"{target.ref} has no pin {target.pin!r}",
        {"pins": [p.id for p in component.pins]},
    )


def connect(
    circuit: Circuit,
    net_name: str,
    pins: Iterable[PinRef],
    kind: str | None = None,
    rail: PowerRail | None = None,
) -> Net:
    """Connect pins to a net, creating it if needed. Pins already on this net are left alone.

    A pin on another net is refused, because silently moving or merging would hide a wiring mistake.
    """
    targets = list(pins)
    for target in targets:
        _find_pin(circuit, target)
        other = net_of(circuit, target.ref, target.pin)
        if other and other.name != net_name:
            raise Conflict(
                f"{target.ref}.{target.pin} is already on net {other.name!r}; disconnect it first",
                {"net": other.name},
            )
    clash = next((n for n in circuit.nets if n.name.lower() == net_name.lower() and n.name != net_name), None)
    if clash:
        raise Conflict(f"net {clash.name!r} differs from {net_name!r} only in case")
    net = find_net(circuit, net_name)
    if net is None:
        default = "ground" if _GROUND_NAME.fullmatch(net_name) else "power" if rail else "signal"
        try:
            net = Net.model_validate({"name": net_name, "kind": kind or default})
        except ValidationError as exc:
            raise ValidationFailed(f"invalid net {net_name!r}: no spaces or parentheses") from exc
        circuit.nets.append(net)
    elif kind:
        net.kind = Net.model_validate({"name": net_name, "kind": kind}).kind
    present = {(p.ref, p.pin) for p in net.pins}
    for target in targets:
        if (target.ref, target.pin) not in present:
            net.pins.append(target)
            present.add((target.ref, target.pin))
    net.route = []
    if rail:
        circuit.rails = [r for r in circuit.rails if r.net != net_name] + [rail]
        if net.kind == "signal":
            net.kind = "power"
    return net


def disconnect(circuit: Circuit, pins: Iterable[PinRef]) -> list[Net]:
    """Take pins off their nets. Nets left without pins are removed. Returns the nets that changed."""
    changed: dict[str, Net] = {}
    for target in pins:
        _find_pin(circuit, target)
        net = net_of(circuit, target.ref, target.pin)
        if net is None:
            raise NotFound(f"{target.ref}.{target.pin} is not connected")
        net.pins = [p for p in net.pins if (p.ref, p.pin) != (target.ref, target.pin)]
        net.route = []
        changed[net.name] = net
    _drop_empty_nets(circuit)
    return list(changed.values())


def remove_component(circuit: Circuit, ref: str) -> list[Net]:
    """Remove a component and its connections. Returns the nets that changed."""
    component = find_component(circuit, ref)
    changed = [n for n in circuit.nets if any(p.ref == ref for p in n.pins)]
    for net in changed:
        net.pins = [p for p in net.pins if p.ref != ref]
        net.route = []
    circuit.components.remove(component)
    for sub in circuit.subcircuits:
        sub.refs = [r for r in sub.refs if r != ref]
    _drop_empty_nets(circuit)
    return changed


def _drop_empty_nets(circuit: Circuit) -> None:
    circuit.nets = [n for n in circuit.nets if n.pins]
    names = {n.name for n in circuit.nets}
    circuit.rails = [r for r in circuit.rails if r.net in names]
