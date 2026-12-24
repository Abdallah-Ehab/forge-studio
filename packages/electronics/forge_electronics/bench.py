"""What a person can operate in a circuit: switches, knobs, supplies, motor loads, controller pins, and what
sensors measure."""

from collections.abc import Mapping
from typing import Annotated, Literal

from forge_core.errors import NotFound, ValidationFailed
from forge_core.schemas import Circuit, Component, ComponentInstance, Model, Params, PinId, Ref
from forge_core.units import Quantity
from forge_parts import get_part
from forge_parts.own import base_of
from pydantic import Field, FiniteFloat

from forge_electronics.circuit import find_component, net_of, param
from forge_electronics.devices import DEVICES
from forge_electronics.netlist import Stimulus

DEFAULT_PWM = Quantity(value=1000, unit="Hz")


class PinSetting(Model):
    """What a controller pin does. `off` leaves it an input, `pullup` an input with INPUT_PULLUP."""

    level: Literal["off", "low", "high", "pwm", "pullup"] = "off"
    duty: Annotated[FiniteFloat, Field(gt=0, lt=1)] = Field(default=0.5, description="pwm only")
    frequency: Quantity = Field(default=DEFAULT_PWM, description="pwm only")


class Control(Model):
    """Something to operate. `value` is in `unit`, and is what the circuit has now."""

    id: str
    ref: Ref
    label: str
    kind: Literal["switch", "button", "slider", "pin"]
    value: bool | FiniteFloat | PinSetting
    minimum: FiniteFloat | None = None
    maximum: FiniteFloat | None = None
    unit: str = ""
    names: tuple[str, str] | None = Field(default=None, description="Words for off and on")
    reading: bool = Field(
        default=False, description="What a sensor measures. Only code notices it, not the circuit"
    )


ControlValue = bool | FiniteFloat | PinSetting


def _number(instance: ComponentInstance, part: Component, name: str, unit: str) -> float:
    value = param(instance, part, name)
    if isinstance(value, Quantity):
        return value.m_as(unit)
    return float(value) if isinstance(value, (int, float)) else 0.0


def _part_controls(instance: ComponentInstance, part: Component) -> list[tuple[str, Control]]:
    """The parameters that a person can change, with their controls."""
    ref, own = instance.ref, part.params

    def slider(name: str, label: str, low: float, high: float, unit: str = "") -> list[tuple[str, Control]]:
        value = _number(instance, part, name, unit)
        control = Control(
            id=f"{ref}.{name}", ref=ref, label=label, kind="slider", value=value,
            minimum=min(low, value), maximum=max(high, value), unit=unit,
        )  # fmt: skip
        return [(name, control)]

    if isinstance(own.get("active"), bool):
        button = part.id.startswith("pushbutton")
        names = ("No magnet", "Magnet near") if part.category == "sensor" else ("Released", "Pressed")
        control = Control(
            id=f"{ref}.active", ref=ref, label=part.name, kind="button" if button else "switch",
            value=bool(param(instance, part, "active")), names=names,
        )  # fmt: skip
        return [("active", control)]
    if part.id.startswith("potentiometer"):
        return slider("position", "Position", 0, 1)
    if own.get("supply_kind") == "source":
        nominal = _number(instance.model_copy(update={"params": {}}), part, "output_voltage", "V")
        return slider("output_voltage", "Voltage", 0, max(1.5 * nominal, 12), "V")
    if own.get("motor_type") == "dc_brushed":
        stall = _number(instance, part, "stall_torque", "mN*m")
        free = _number(instance.model_copy(update={"params": {}}), part, "friction_torque", "mN*m")
        return slider("friction_torque", "Load, with its own friction", free, stall, "mN*m")
    if own.get("motor_type") == "hobby_servo":
        return slider("load_fraction", "Load, as a share of its strongest", 0, 1)
    device = DEVICES.get(base_of(part.id))
    readings = device.readings if device else ()
    return [
        (name, control.model_copy(update={"reading": True}))
        for r in readings
        for name, control in slider(r.name, r.label, r.low, r.high, r.unit)
    ]


def controls(circuit: Circuit, pins: Mapping[str, PinSetting]) -> list[Control]:
    """Everything a person can operate, in the order of the circuit."""
    found: list[Control] = []
    for instance in circuit.components:
        part = get_part(instance.component_id)
        found += [control for _, control in _part_controls(instance, part)]
        if part.category != "mcu":
            continue
        for pin in instance.pins:
            net = net_of(circuit, instance.ref, pin.id)
            if pin.kind == "bidirectional" and net and len(net.pins) > 1:
                key = f"{instance.ref}.{pin.id}"
                found.append(
                    Control(
                        id=key, ref=instance.ref, label=f"{pin.name or pin.id} ({net.name})", kind="pin",
                        value=pins.get(key, PinSetting()),
                    )
                )  # fmt: skip
    return found


def operate(
    circuit: Circuit, pins: dict[str, PinSetting], control_id: str, value: ControlValue
) -> tuple[Ref, Params]:
    """Set one control, in place. Returns the component and its old parameters, empty for a pin."""
    control = next((c for c in controls(circuit, pins) if c.id == control_id), None)
    if control is None:
        raise NotFound(f"no control {control_id!r}", {"controls": [c.id for c in controls(circuit, pins)]})
    if control.kind == "pin":
        if not isinstance(value, PinSetting):
            raise ValidationFailed(f"{control_id} needs a pin setting, such as {{'level': 'high'}}")
        pins[control_id] = value
        return control.ref, {}
    instance = find_component(circuit, control.ref)
    name = control_id.removeprefix(f"{control.ref}.")
    old = param(instance, get_part(instance.component_id), name)
    assert old is not None
    if control.kind in ("switch", "button"):
        if not isinstance(value, bool):
            raise ValidationFailed(f"{control_id} is a switch, so it needs true or false")
        new = value
    else:
        if isinstance(value, (bool, PinSetting)):
            raise ValidationFailed(f"{control_id} needs a number")
        assert control.minimum is not None and control.maximum is not None
        if not control.minimum <= value <= control.maximum:
            raise ValidationFailed(
                f"{control_id} goes from {control.minimum:g} to {control.maximum:g} {control.unit}".rstrip()
            )
        new = Quantity(value=value, unit=control.unit) if control.unit else value
    instance.params = {**instance.params, name: new}
    return control.ref, {name: old}


def stimuli(circuit: Circuit, pins: Mapping[str, PinSetting]) -> dict[tuple[Ref, PinId], Stimulus | None]:
    """What every connected controller pin does with these settings. None is an input."""
    out: dict[tuple[Ref, PinId], Stimulus | None] = {}
    for control in controls(circuit, pins):
        if not isinstance(control.value, PinSetting):
            continue
        pin, s = control.id.removeprefix(f"{control.ref}."), control.value
        wave = {"duty": s.duty, "frequency": s.frequency} if s.level == "pwm" else {}
        out[control.ref, pin] = (
            None if s.level == "off" else Stimulus(ref=control.ref, pin=pin, kind=s.level, **wave)
        )
    return out


def keep_controls(circuit: Circuit, current: Circuit) -> None:
    """Give the parts of `circuit` the switch and knob positions they have in `current`, in place."""
    now = {c.ref: c for c in current.components}
    for instance in circuit.components:
        other, part = now.get(instance.ref), get_part(instance.component_id)
        if other is None or other.component_id != instance.component_id:
            continue
        for name, _ in _part_controls(instance, part):
            value = param(other, part, name)
            if value is not None and value != param(instance, part, name):
                instance.params = {**instance.params, name: value}


def without_trials(circuit: Circuit, design: Circuit) -> Circuit:
    """A copy of `circuit` as a design: switches, knobs and loads stand as in `design`, because operating a
    circuit doesn't redesign it. The voltage of a supply is a design choice, so that one stays."""
    out = circuit.model_copy(deep=True)
    originals = {c.ref: c for c in design.components}
    for instance in out.components:
        part = get_part(instance.component_id)
        original = originals.get(instance.ref)
        if original is None or original.component_id != instance.component_id:
            original = instance.model_copy(update={"params": {}})
        for name, _ in _part_controls(instance, part):
            if name == "output_voltage" and param(instance, part, name) != param(original, part, name):
                continue
            params = {k: v for k, v in instance.params.items() if k != name}
            if name in original.params:
                params[name] = original.params[name]
            instance.params = params
    return out
