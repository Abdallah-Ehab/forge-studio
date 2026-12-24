"""What a person can operate in a circuit: switches, knobs, supplies, motor loads, the pins of controllers and
the outputs of chips that they command, and what sensors measure."""

from collections.abc import Mapping
from typing import Annotated, Literal

from forge_core.errors import NotFound, ValidationFailed
from forge_core.schemas import Circuit, Component, ComponentInstance, Model, Params, PinId, Ref
from forge_core.units import Quantity
from forge_parts import get_part
from forge_parts.own import base_of
from pydantic import Field, FiniteFloat

from forge_electronics.circuit import find_component, net_of, param
from forge_electronics.devices import DEVICES, KNOBS, Reading, driven_pins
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
    kind: Literal["switch", "button", "slider", "keys", "pin"]
    value: bool | FiniteFloat | PinSetting | str = Field(description="keys: the pressed key, or nothing")
    minimum: FiniteFloat | None = None
    maximum: FiniteFloat | None = None
    unit: str = ""
    step: FiniteFloat | None = Field(default=None, description="slider: only whole steps make sense")
    logarithmic: bool = Field(default=False, description="slider: draw it with a logarithmic scale")
    names: tuple[str, str] | None = Field(default=None, description="Words for off and on")
    keys: list[str] = Field(default_factory=list, description="keys: all of them, row by row")
    reading: bool = Field(
        default=False, description="What a sensor measures. Only code notices it, not the circuit"
    )


ControlValue = bool | FiniteFloat | PinSetting | str


def _number(instance: ComponentInstance, part: Component, name: str, unit: str) -> float:
    value = param(instance, part, name)
    if isinstance(value, Quantity):
        return value.m_as(unit)
    return float(value) if isinstance(value, (int, float)) else 0.0


_NAMES = {
    "pushbutton-generic": ("Released", "Pressed"),
    "slide-switch-generic": ("COM to NC", "COM to NO"),
    "tilt-switch-generic": ("Upright", "Tilted"),
    "reed-switch-generic": ("No magnet", "Magnet near"),
    "drv5023bi": ("No magnet", "Magnet near"),
    "pir-hc-sr501": ("Nobody moves", "Somebody moves"),
}


def _part_controls(instance: ComponentInstance, part: Component) -> list[tuple[str, Control]]:
    """The parameters that a person can change, with their controls."""
    ref, own = instance.ref, part.params

    def slider(
        name: str, label: str, low: float, high: float, unit: str = "", more: Reading | None = None
    ) -> list[tuple[str, Control]]:
        value = _number(instance, part, name, unit)
        control = Control(
            id=f"{ref}.{name}", ref=ref, label=label, kind="slider", value=value,
            minimum=min(low, value), maximum=max(high, value), unit=unit,
            step=more.step if more else None, logarithmic=bool(more and more.logarithmic),
        )  # fmt: skip
        return [(name, control)]

    if isinstance(own.get("active"), bool):
        button = part.id.startswith("pushbutton")
        names = _NAMES.get(base_of(part.id), ("Released", "Pressed"))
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
    found: list[tuple[str, Control]] = []
    kind = base_of(part.id)  # an own part works like the one that it was made from
    emulated = kind in DEVICES
    for r in DEVICES[kind].readings if emulated else KNOBS.get(kind, ()):
        if r.kind == "slider":
            made = slider(r.name, r.label, r.low, r.high, r.unit, r)
        else:
            value = param(instance, part, r.name)
            made = [
                (
                    r.name,
                    Control(
                        id=f"{ref}.{r.name}", ref=ref, label=r.label, kind=r.kind, keys=list(r.keys),
                        value=value if isinstance(value, (bool, str)) else False,
                    ),
                )
            ]  # fmt: skip
        found += [(name, control.model_copy(update={"reading": emulated})) for name, control in made]
    return found


def controls(circuit: Circuit, pins: Mapping[str, PinSetting]) -> list[Control]:
    """Everything a person can operate, in the order of the circuit."""
    return [c for instance in circuit.components for c in _controls_of(circuit, instance, pins)]


def _controls_of(
    circuit: Circuit, instance: ComponentInstance, pins: Mapping[str, PinSetting]
) -> list[Control]:
    part = get_part(instance.component_id)
    found = [control for _, control in _part_controls(instance, part)]
    driven = driven_pins(part)
    for pin in instance.pins:
        net = net_of(circuit, instance.ref, pin.id) if pin.id in driven else None
        if net and len(net.pins) > 1:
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
    # Only of this component: a running machine does this for every sensor in every step.
    own = [i for i in circuit.components if control_id.startswith(f"{i.ref}.")]
    control = next((c for i in own for c in _controls_of(circuit, i, pins) if c.id == control_id), None)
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
    elif control.kind == "keys":
        if value is False:
            value = ""
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            value = f"{value:g}"  # 5 means the key "5"
        if not isinstance(value, str) or (value and value not in control.keys):
            raise ValidationFailed(
                f"{control_id} needs one of these keys, or nothing: {', '.join(control.keys)}"
            )
        new = value
    else:
        if isinstance(value, (bool, PinSetting, str)):
            raise ValidationFailed(f"{control_id} needs a number")
        assert control.minimum is not None and control.maximum is not None
        if not control.minimum <= value <= control.maximum:
            raise ValidationFailed(
                f"{control_id} goes from {control.minimum:g} to {control.maximum:g} {control.unit}".rstrip()
            )
        value = round(value / control.step) * control.step if control.step else value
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
