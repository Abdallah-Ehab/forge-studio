"""Circuit to SPICE netlist.

Every component pin that matters is fed through a 0 V source, so ngspice reports the current into it.
Behavioural models live in the parts library; microcontrollers and chips that they command are built here,
because their pins depend on the stimuli.
"""

import math
import re
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Annotated, Literal, Self

from forge_core.errors import ValidationFailed
from forge_core.schemas import (
    Circuit,
    Component,
    ComponentInstance,
    Model,
    Net,
    ParamValue,
    PinId,
    PinRef,
    Ref,
)
from forge_core.units import Duration, Quantity
from forge_parts import get_part, spice_library_path
from forge_parts.own import base_of
from pydantic import Field, FiniteFloat, model_validator

from forge_electronics.circuit import bridge_of, param, quantity
from forge_electronics.devices import DEVICES, driven_pins

AVERAGED_FROM_S = 1.0
PULL_UP_OHM = 36e3
"""The ATmega328P datasheet gives 20 to 50 kohm. Other chips are of the same order."""
_INPUT_OHM = 1e7
_NOT_WORD = re.compile(r"[^a-z0-9]+")
_ASSUMED = "Assumed: "
_SHAFT_SOURCES = {
    "forge_dc_motor": 1, "forge_stepper": 2, "forge_unipolar_stepper": 4, "forge_servo": 1, "forge_bldc": 3,
    "forge_esc": 1,
}  # fmt: skip
"""How many values a `_driven` model takes from its shaft: voltages that turning makes, or how hard it
works."""


class Stimulus(Model):
    """What firmware does with one microcontroller pin, or with an output of a chip that it commands, such as
    a shift register. Pins without a stimulus are high-impedance inputs."""

    ref: Ref = Field(description="The microcontroller or chip, e.g. U1")
    pin: PinId
    kind: Literal["high", "low", "pwm", "pulse", "pullup"] = Field(
        description="pullup: an input with INPUT_PULLUP; "
        "high: on from `start`; pulse: on from `start` to `stop`; pwm: square wave from `start`"
    )
    frequency: Quantity | None = Field(default=None, description="pwm only, e.g. 20 kHz")
    duty: Annotated[FiniteFloat, Field(gt=0, lt=1)] | None = Field(
        default=None, description="pwm only, 0 to 1"
    )
    start: Duration | None = Field(
        default=None,
        description="When it begins. `high` without a start is already on, and settled, when the run begins",
    )
    stop: Duration | None = Field(default=None, description="pulse only")

    @model_validator(mode="after")
    def _shape(self) -> Self:
        if self.kind == "pwm":
            if self.frequency is None or self.duty is None:
                raise ValueError("pwm needs frequency and duty")
            if self.frequency.m_as("Hz") <= 0:
                raise ValueError("frequency must be positive")
        elif self.frequency is not None or self.duty is not None:
            raise ValueError("frequency and duty are for pwm only")
        if (self.kind == "pulse") != (self.stop is not None):
            raise ValueError("a pulse needs stop, and only a pulse has one")
        start = self.start.m_as("s") if self.start else 0.0
        if start < 0 or (self.stop and self.stop.m_as("s") <= start):
            raise ValueError("start must not be negative and stop must come after it")
        return self


class Analysis(Model):
    """What to simulate."""

    kind: Literal["op", "tran", "ac"] = "tran"
    stop_time: Duration | None = Field(default=None, description="tran: simulated time, e.g. 5 ms")
    max_step: Duration | None = Field(
        default=None, description="tran: largest time step; default stop_time/1000"
    )
    start_frequency: Quantity | None = Field(default=None, description="ac")
    stop_frequency: Quantity | None = Field(default=None, description="ac")
    points_per_decade: Annotated[int, Field(ge=1, le=1000)] = 20
    settle_time: Duration | None = Field(
        default=None,
        description="tran: checks ignore everything before this. Default 0; half the run if supplies ramp",
    )
    ac_source: Ref | None = Field(default=None, description="ac: the supply that carries the 1 V test signal")
    stimuli: list[Stimulus] = Field(default_factory=list)
    supply_rise_time: Duration | None = Field(
        default=None, description="tran: ramp all supplies up from 0 V in this time, to see power-up"
    )
    averaged: bool | None = Field(
        default=None,
        description="Replace PWM by its average. Default: only for runs of 1 s or more, where it is required",
    )

    @model_validator(mode="after")
    def _shape(self) -> Self:
        if self.kind == "tran":
            if self.stop_time is None or self.stop_time.m_as("s") <= 0:
                raise ValueError("tran needs a positive stop_time")
            if self.max_step is not None and not 0 < self.max_step.m_as("s") <= self.stop_time.m_as("s"):
                raise ValueError("max_step must be positive and at most stop_time")
            if self.averaged is False and self.stop_time.m_as("s") >= AVERAGED_FROM_S:
                raise ValueError("runs of 1 s or more need averaged models")
        if self.kind == "ac":
            if self.start_frequency is None or self.stop_frequency is None or self.ac_source is None:
                raise ValueError("ac needs start_frequency, stop_frequency and ac_source")
            if not 0 < self.start_frequency.m_as("Hz") < self.stop_frequency.m_as("Hz"):
                raise ValueError("ac needs 0 < start_frequency < stop_frequency")
        if self.settle_time is not None and (
            self.stop_time is None or not 0 <= self.settle_time.m_as("s") < self.stop_time.m_as("s")
        ):
            raise ValueError("settle_time must be at least 0 and before stop_time")
        if self.supply_rise_time is not None and self.supply_rise_time.m_as("s") <= 0:
            raise ValueError("supply_rise_time must be positive")
        pins = [(s.ref, s.pin) for s in self.stimuli]
        if len(set(pins)) != len(pins):
            raise ValueError("more than one stimulus for the same pin")
        return self

    @property
    def is_averaged(self) -> bool:
        if self.averaged is not None:
            return self.averaged
        if self.kind != "tran":  # no time axis, so a PWM pin can only be its average
            return any(s.kind == "pwm" for s in self.stimuli)
        return self.stop_time is not None and self.stop_time.m_as("s") >= AVERAGED_FROM_S

    @property
    def settled_from(self) -> float:
        """Start of the time window that checks look at, in seconds."""
        if self.settle_time is not None:
            return self.settle_time.m_as("s")
        if self.kind == "tran" and self.supply_rise_time is not None and self.stop_time is not None:
            return self.stop_time.m_as("s") / 2
        return 0.0


BOARD_REGULATOR_A = 0.005  # what the regulator on an Arduino uses itself
MIN_GAP_S = 2e-5
"""Changes need this much time between them, because each one is a short ramp."""


@dataclass(frozen=True)
class Steps:
    """Settings that change during a transient. The run starts settled with the first ones."""

    at: tuple[float, ...]
    """When they change, in seconds, in order and at least `MIN_GAP_S` apart."""
    values: Mapping[tuple[Ref, str], tuple[ParamValue, ...]]
    """Every value of a changed parameter, by ref and name: at the start, and after each moment."""
    pins: Mapping[tuple[Ref, PinId], tuple[Stimulus | None, ...]] = field(default_factory=dict)
    """The same for changed controller pins. None is an input."""

    def source(self, name: str, levels: Sequence[float], over: float) -> str:
        """What source `name` does: go from level to level. There is one more level than moments."""
        points = [f"0 {_num(levels[0])}"]
        for at, old, new in zip(self.at, levels, levels[1:], strict=False):
            if new != old:
                points += [f"{_num(at)} {_num(old)}", f"{_num(at + over)} {_num(new)}"]
        return f"PWL({' '.join(points)})"


@dataclass(frozen=True)
class OpenSteps(Steps):
    """Settings that somebody changes while the simulation runs, so nobody knows them yet. `values` and `pins`
    hold every state that a pin can have, and the first value of everything else."""

    sources: dict[str, list[float]] = field(default_factory=dict)
    """Filled while the netlist is made: the level of each source for each of those states."""

    def source(self, name: str, levels: Sequence[float], over: float) -> str:
        self.sources[name] = list(levels)
        return "dc 0 external"  # a value here would be added to the one from outside


@dataclass
class Netlist:
    text: str
    channels: dict[str, str | None]
    """Channel name to ngspice vector, in display order. None means the channel is always 0."""
    pin_channels: dict[tuple[str, str], tuple[str, float]]
    """(ref, pin) to the channel with its current, and the sign to apply. Covers every connected pin."""
    ground: str
    assumptions: list[str] = field(default_factory=list)


def _num(value: float) -> str:
    return f"{value:.10g}"


def word_of(text: str) -> str:
    text = text.lower().replace("+", "p").replace("-", "n")
    return _NOT_WORD.sub("_", text) or "x"


class _Names:
    """Unique, ngspice-safe names."""

    def __init__(self) -> None:
        self.used: set[str] = set()

    def take(self, wanted: str) -> str:
        name, number = wanted, 2
        while name in self.used:
            name, number = f"{wanted}_{number}", number + 1
        self.used.add(name)
        return name


class Builder:
    def __init__(
        self,
        circuit: Circuit,
        analysis: Analysis,
        steps: Steps | None = None,
        unfinished: bool = False,
        driven: Collection[Ref] = (),
    ) -> None:
        """`driven` are motors whose shaft somebody else moves. They need live `steps`."""
        self.driven: dict[Ref, list[str]] = {ref: [] for ref in driven}
        """The sources that this somebody sets, such as the speed of the shaft."""
        self.circuit = circuit
        self.unfinished = unfinished
        self.steps = steps
        self.analysis = analysis
        self.names = _Names()
        self.lines: list[str] = []
        self.models: dict[str, str] = {}
        self.libraries: set[str] = set()
        self.assumptions: list[str] = []
        self.pin_channels: dict[tuple[str, str], tuple[str, float]] = {}
        self.currents: dict[str, str | None] = {}
        words = _Names()
        self.words = {c.ref: words.take(word_of(c.ref)) for c in circuit.components}
        self.parts = {c.ref: get_part(c.component_id) for c in circuit.components}
        self.nets = {(p.ref, p.pin): n for n in circuit.nets for p in n.pins}
        grounds = [n for n in circuit.nets if n.kind == "ground"]
        if not grounds:
            raise ValidationFailed("the circuit needs a ground net before it can be simulated")
        self.ground = grounds[0].name
        self.nodes = {
            n.name: "0" if n.name == self.ground else self.names.take(f"n_{word_of(n.name)}")
            for n in circuit.nets
        }
        self.stimuli = {(s.ref, s.pin): s for s in analysis.stimuli}
        self.logic_voltage = self._logic_voltage()

    # --- Shared helpers ---

    def _logic_voltage(self) -> float:
        for component in self.circuit.components:
            volts = quantity(component, self.parts[component.ref], "logic_voltage", "V")
            if volts is not None:
                return volts
        return 3.3

    def assume(self, text: str) -> None:
        if text not in self.assumptions:
            self.assumptions.append(text)

    def sense(self, instance: ComponentInstance, pin: str) -> str:
        """The node inside the 0 V source of a pin. Unconnected pins get a node of their own."""
        net = self.nets.get((instance.ref, pin))
        base = f"{self.words[instance.ref]}_{word_of(pin)}"
        inner = self.names.take(f"x_{base}")
        if net is None:
            self.lines.append(f"r{self.names.take(f'nc_{base}')} {inner} 0 1g")
            return inner
        source = self.names.take(f"vs_{base}")
        self.lines.append(f"{source} {self.nodes[net.name]} {inner} 0")
        channel = f"I({instance.ref}.{pin})"
        self.currents[channel] = f"{source}#branch"
        self.pin_channels[instance.ref, pin] = (channel, 1.0)
        return inner

    def two_pin(self, instance: ComponentInstance) -> tuple[str, str]:
        """Nodes of a two-pin part. One source is enough: the second pin's current is the opposite."""
        first, second = (p.id for p in instance.pins)
        channel = f"I({instance.ref})"
        if any((instance.ref, p) not in self.nets for p in (first, second)):
            nodes = self.sense(instance, first), self.sense(instance, second)
            for pin in (first, second):
                self.currents.pop(f"I({instance.ref}.{pin})", None)
                if (instance.ref, pin) in self.nets:
                    self.pin_channels[instance.ref, pin] = (channel, 1.0)
            self.currents[channel] = None
            return nodes
        inner = self.sense(instance, first)
        self.currents[channel] = self.currents.pop(f"I({instance.ref}.{first})")
        self.pin_channels[instance.ref, first] = (channel, 1.0)
        self.pin_channels[instance.ref, second] = (channel, -1.0)
        return inner, self.nodes[self.nets[instance.ref, second].name]

    def alias_first_pin(self, instance: ComponentInstance) -> None:
        """`I(<ref>)` equals the current into the first pin."""
        first = instance.pins[0].id if instance.pins else ""
        self.currents[f"I({instance.ref})"] = self.currents.get(f"I({instance.ref}.{first})")

    def number(self, instance: ComponentInstance, part: Component, name: str) -> float:
        value = param(instance, part, name)
        if value is None:
            raise ValidationFailed(
                f"{instance.ref} ({part.id}) can't be simulated without {name}; "
                "set it in the instance's params",
                {"ref": instance.ref, "param": name, "notes": part.notes},
            )
        if isinstance(value, Quantity):
            return _si(value)
        if isinstance(value, bool):
            return float(value)
        if isinstance(value, str):
            raise ValidationFailed(f"{instance.ref}: {name} must be a number, not {value!r}")
        return float(value)

    # --- Components ---

    def build(self) -> Netlist:
        for ref, pin in self.stimuli:
            self._check_stimulus(ref, pin)
        for instance in self.circuit.components:
            self.lines.append(f"* {instance.ref} {instance.component_id}")
            self._component(instance)
        if self.unfinished:
            loose = [n for n in self.nodes.values() if n != "0"]
            self.lines += [f"r{self.names.take(f'loose_{n}')} {n} 0 1g" for n in loose]
        if self.analysis.is_averaged and self.stimuli:
            self.assume(
                "PWM signals are replaced by their average, so ripple and switching losses aren't simulated"
            )
            self._check_averaged()
        return Netlist(
            text=self._text(),
            channels=self._channels(),
            pin_channels=self.pin_channels,
            ground=self.ground,
            assumptions=self.assumptions,
        )

    def _component(self, instance: ComponentInstance) -> None:
        part = self.parts[instance.ref]
        for note in part.notes:
            if note.startswith(_ASSUMED):
                self.assume(f"{part.id}: {note.removeprefix(_ASSUMED)}")
        if part.verification == "unverified":
            self.assume(f"{part.id}: library data is unverified")
        if part.spice is None:
            if part.category != "connector":
                raise ValidationFailed(
                    f"{instance.ref} ({part.id}) has no simulation model",
                    {"ref": instance.ref, "notes": part.notes},
                )
            self._connector(instance)
        elif part.spice.kind == "primitive":
            self._primitive(instance, part, part.spice.name)
        elif part.spice.name == "forge_mcu":
            self._mcu(instance, part)
        elif part.spice.name == "forge_chip":
            self._chip(instance, part)
        else:
            self._modelled(instance, part)

    def _connector(self, instance: ComponentInstance) -> None:
        """Connectors are ideal and stand for whatever is plugged in, so they carry no current here."""
        for pin in instance.pins:
            if (instance.ref, pin.id) in self.nets:
                self.currents[f"I({instance.ref}.{pin.id})"] = None
                self.pin_channels[instance.ref, pin.id] = (f"I({instance.ref}.{pin.id})", 1.0)
        self.currents[f"I({instance.ref})"] = None
        self.assume(f"{instance.ref}: the connector is ideal and its current isn't simulated")

    def _primitive(self, instance: ComponentInstance, part: Component, letter: str) -> None:
        a, b = self.two_pin(instance)
        value = self.number(instance, part, "value")
        if value <= 0:
            raise ValidationFailed(f"{instance.ref}: value must be positive")
        name = self.words[instance.ref]
        if letter == "R":
            self.lines.append(f"{self.names.take(f'r_{name}')} {a} {b} {_num(value)}")
            return
        middle = self.names.take(f"x_{name}_esr")
        esr = self.number(instance, part, "series_resistance")
        self.lines.append(f"{self.names.take(f'{letter.lower()}_{name}')} {a} {middle} {_num(value)}")
        self.lines.append(f"{self.names.take(f'r_{name}_esr')} {middle} {b} {_num(max(esr, 1e-6))}")

    def _modelled(self, instance: ComponentInstance, part: Component) -> None:
        spice = part.spice
        assert spice is not None
        order = spice.pin_order or [p.id for p in instance.pins]
        if len(instance.pins) == 2:
            nodes = dict(zip((p.id for p in instance.pins), self.two_pin(instance), strict=True))
        else:
            nodes = {p.id: self.sense(instance, p.id) for p in instance.pins}
            self.alias_first_pin(instance)
            for pin in instance.pins:
                if pin.id not in order and (instance.ref, pin.id) in self.nets:
                    self.lines.append(
                        f"r{self.names.take(f'open_{self.words[instance.ref]}')} {nodes[pin.id]} 0 1g"
                    )
                    self.assume(f"{instance.ref}.{pin.id} isn't simulated; it is treated as open")
        ordered = " ".join(nodes[p] for p in order)
        name = self.words[instance.ref]
        if spice.kind == "model":
            text = spice.text or ""
            self.models[spice.name] = text
            letter = {"D": "d", "NPN": "q", "PNP": "q"}[re.split(r"[\s(]+", text)[2].upper()]
            self.lines.append(f"{self.names.take(f'{letter}_{name}')} {ordered} {spice.name}")
            return
        model = spice.name
        values = {
            key: self.number(instance, part, str(source).removeprefix("$"))
            for key, source in spice.params.items()
        }
        if spice.path:
            self.libraries.add(spice.path)
        if model == "forge_supply" and self.analysis.supply_rise_time and self.analysis.kind == "tran":
            model = "forge_supply_ramp"
            values["TRISE"] = self.analysis.supply_rise_time.m_as("s")
        if model == "forge_supply" and self.analysis.kind == "ac":
            values["ACMAG"] = float(instance.ref == self.analysis.ac_source)
        if self.analysis.is_averaged and self._has_model(spice.path, f"{model}_avg"):
            model = f"{model}_avg"
            values["VLOGIC"] = self.logic_voltage
        steps = self.steps
        if instance.ref in self.driven:
            if model not in _SHAFT_SOURCES:
                raise ValidationFailed(f"{instance.ref} ({part.id}) is no motor that can turn a joint")
            for n in range(_SHAFT_SOURCES[model]):
                node = self.names.take(f"x_{name}_shaft{n}")
                self.lines.append(f"v{node} {node} 0 dc 0 external")
                self.driven[instance.ref].append(f"v{node}")
                ordered += f" {node}"
            model, steps = f"{model}_driven", None
        names = {key: str(source).removeprefix("$") for key, source in spice.params.items()}
        moving = {k: v for k, v in names.items() if steps and (instance.ref, v) in steps.values}
        pins = self._setting_pins(spice.path, model, len(order)) if moving else []
        # One pin `C` for the only setting that can change, or a pin `C_<key>` for each of them.
        for key in list(moving)[:1] if pins == ["C"] else [p[2:] for p in pins]:
            assert steps is not None
            setting = self.names.take(f"x_{self.setting_word(instance.ref, names[key])}")
            source = _num(values[key])
            if key in moving:
                states = steps.values[instance.ref, names[key]]
                levels = [self.level_of(instance, part, names[key], v) for v in states]
                source = steps.source(f"v{setting}", levels, 1e-5)
            self.lines.append(f"v{setting} {setting} 0 {source}")
            ordered = f"{ordered} {setting}"
        if pins:
            model = f"{model}_live"
        settings = "".join(f" {k}={_num(v)}" for k, v in values.items())
        self.lines.append(f"{self.names.take(f'x_{name}_model')} {ordered} {model}{settings}")

    def setting_word(self, ref: Ref, parameter: str) -> str:
        return f"{self.words[ref]}_{word_of(parameter)}_setting"

    @staticmethod
    def _setting_pins(path: str | None, model: str, count: int) -> list[str]:
        """The pins that the `_live` variant of a model has besides those of the part, if there is one."""
        if path is None:
            return []
        text = spice_library_path(path).read_text()
        found = re.search(rf"(?m)^\.subckt {re.escape(model)}_live (.*)$", text)
        return [w for w in found[1].split() if "=" not in w][count:] if found else []

    def level_of(self, instance: ComponentInstance, part: Component, name: str, value: ParamValue) -> float:
        return self.number(
            instance.model_copy(update={"params": {**instance.params, name: value}}), part, name
        )

    @staticmethod
    def _has_model(path: str | None, name: str) -> bool:
        return path is not None and f".subckt {name} " in spice_library_path(path).read_text()

    # --- Microcontrollers ---

    def _mcu(self, instance: ComponentInstance, part: Component) -> None:
        name = self.words[instance.ref]
        nodes = {p.id: self.sense(instance, p.id) for p in instance.pins if (instance.ref, p.id) in self.nets}
        self.alias_first_pin(instance)
        ground = next((nodes[p.id] for p in instance.pins if p.kind == "ground" and p.id in nodes), "0")
        rail = self._mcu_rail(instance, part, nodes, ground)
        own = quantity(instance, part, "supply_current", "A")
        self.libraries.add("spice/forge_models.lib")
        if own is None:
            self.assume(f"{instance.ref}: the board's own supply current is unknown and left out")
        else:
            self.lines.append(f"x_{name}_load {rail} {ground} forge_load IQ={_num(own)}")
        done = {str(part.params.get("logic_rail_pin")), str(part.params.get("supply_input_pin"))}
        self._pins(instance, part, {k: v for k, v in nodes.items() if k not in done}, ground, rail)

    def _chip(self, instance: ComponentInstance, part: Component) -> None:
        """A chip whose outputs are high or low as somebody says, such as a shift register."""
        device, name = DEVICES[base_of(part.id)], self.words[instance.ref]
        nodes = {p.id: self.sense(instance, p.id) for p in instance.pins}
        self.alias_first_pin(instance)
        supply = next(iter(device.supplies))
        rail, ground = nodes.pop(supply), nodes[device.ground]
        self.libraries.add("spice/forge_models.lib")
        own = _num(self.number(instance, part, "supply_current"))
        self.lines.append(f"x_{name}_load {rail} {ground} forge_load IQ={own}")
        if pull_up := quantity(instance, part, "bus_pull_up", "ohm"):
            self.lines += [
                f"r_{name}_{p.lower()}_up {rail} {nodes[p]} {_num(pull_up)}" for p in (device.sda, device.scl)
            ]
        self._pins(instance, part, nodes, ground, rail)

    def _pins(
        self, instance: ComponentInstance, part: Component, nodes: Mapping[str, str], ground: str, rail: str
    ) -> None:
        """What each pin does: outputs between `ground` and `rail` as the stimuli say; the others nothing."""
        name = self.words[instance.ref]
        r_high = self.number(instance, part, "output_resistance_high")
        r_low = self.number(instance, part, "output_resistance_low")
        for pin in instance.pins:
            if pin.id not in nodes or pin.kind == "ground":
                continue
            stimulus = self.stimuli.get((instance.ref, pin.id))
            node, word = nodes[pin.id], f"{name}_{word_of(pin.id)}"
            if self.steps and (instance.ref, pin.id) in self.steps.pins:
                self._changing_pin(word, node, ground, rail, max(r_high, r_low), instance.ref, pin.id)
                continue
            if stimulus is None:
                self.lines.append(f"r_{word}_in {node} {ground} 10meg")
                if pin.kind == "power_out":
                    self.assume(f"{instance.ref}.{pin.id} isn't simulated as a supply; it is treated as open")
                continue
            ohms = PULL_UP_OHM if stimulus.kind == "pullup" else max(r_high, r_low)
            self.lines += [
                f"v_{word}_lvl {word}_lvl 0 {self._level(stimulus)}",
                f"b_{word} {word}_drv {ground} V=V({word}_lvl)*V({rail},{ground})",
                f"v_{word}_i {word}_drv {word}_out 0",
                f"b_{word}_sup {rail} {ground} I=V({word}_lvl)*I(v_{word}_i)",
                f"r_{word}_out {word}_out {node} {_num(ohms)}",
            ]

    def _changing_pin(
        self, word: str, node: str, ground: str, rail: str, ohms: float, ref: Ref, pin: PinId
    ) -> None:
        """A pin that does one thing after another. As an input it has 10 Mohm to ground."""
        assert self.steps is not None
        states = self.steps.pins[ref, pin]
        steady = [float(s is not None and s.kind in ("high", "pullup")) for s in states]
        # How strongly it drives: 0 is an input, 1 an output, and a pull-up lies between them.
        weak = math.log(PULL_UP_OHM / _INPUT_OHM) / math.log(ohms / _INPUT_OHM)
        drive = [0.0 if s is None else weak if s.kind == "pullup" else 1.0 for s in states]
        self.lines += [
            f"v_{word}_en {word}_en 0 {self.steps.source(f'v_{word}_en', drive, 1e-7)}",
            f"v_{word}_dc {word}_dc 0 {self.steps.source(f'v_{word}_dc', steady, 1e-7)}",
        ]
        level = f"V({word}_dc)"
        waves: list[Stimulus] = []
        for s in states:
            if s and s.kind not in ("high", "low", "pullup") and s not in waves:
                waves.append(s)
        for n, wave in enumerate(waves):
            used = self.steps.source(f"v_{word}_use{n}", [float(s == wave) for s in states], 1e-7)
            self.lines += [
                f"v_{word}_wave{n} {word}_wave{n} 0 {self._level(wave)}",
                f"v_{word}_use{n} {word}_use{n} 0 {used}",
            ]
            level += f"+V({word}_wave{n})*V({word}_use{n})"
        self.lines += [
            f"b_{word}_lvl {word}_lvl 0 V={level}",
            f"b_{word} {word}_drv {ground} V=V({word}_lvl)*V({rail},{ground})",
            f"v_{word}_i {word}_drv {word}_out 0",
            f"b_{word}_sup {rail} {ground} I=V({word}_lvl)*I(v_{word}_i)",
            f"r_{word}_out {word}_out {node} R='1e7*exp(ln({_num(ohms)}/1e7)*V({word}_en))'",
        ]

    def _mcu_rail(
        self, instance: ComponentInstance, part: Component, nodes: dict[str, str], ground: str
    ) -> str:
        """The logic supply node: an external rail, the on-board regulator, or USB."""
        name, volts = self.words[instance.ref], self.number(instance, part, "logic_voltage")
        rail_pin, input_pin = part.params.get("logic_rail_pin"), part.params.get("supply_input_pin")
        rail = nodes.get(str(rail_pin), f"x_{name}_rail")
        if input_pin in nodes:
            rated = quantity(instance, part, "rail_max_current", "A")
            limit = 0.8
            if rated is not None:  # the model must be able to exceed the rating, or no check could see it
                limit = 1.5 * rated
                self.assume(
                    f"{instance.ref}: its regulator is assumed to limit at 1.5 times the rated current"
                )
            pico = part.id == "raspberry-pi-pico"
            drop, own = (0.1, 0.001) if pico else (1.3, BOARD_REGULATOR_A)
            self.lines.append(
                f"x_{name}_reg {nodes[str(input_pin)]} {ground} {rail} forge_ldo"
                f" VNOM={_num(volts)} VDROP={_num(drop)} ILIM={_num(limit)} IQ={_num(own)}"
            )
            return rail
        net = self.nets.get((instance.ref, str(rail_pin)))
        if net is not None and self._externally_supplied(net, instance.ref):
            return rail
        self.lines.append(f"v_{name}_usb {rail} {ground} {_num(volts)}")
        self.assume(f"{instance.ref} is powered from its USB port, whose current isn't counted")
        return rail

    def _externally_supplied(self, net: Net, ref: str) -> bool:
        """Does anything other than `ref` feed this net, directly or through an inductor?"""
        for pin in net.pins:
            if pin.ref == ref:
                continue
            component = next(c for c in self.circuit.components if c.ref == pin.ref)
            spice = self.parts[pin.ref].spice
            if spice and spice.kind == "primitive" and spice.name == "L":
                return True
            if any(p.id == pin.pin and p.kind == "power_out" for p in component.pins):
                return True
        return False

    def _level(self, s: Stimulus) -> str:
        """Logic level of a pin, 0 to 1, as the value of a voltage source."""
        start = s.start.m_as("s") if s.start else 0.0
        if self.analysis.kind != "tran":
            return "1" if s.kind in ("high", "pullup") else _num(s.duty or 0.0) if s.kind == "pwm" else "0"
        if s.kind == "low":
            return "0"
        if s.kind in ("high", "pullup"):
            return "1" if start == 0 else f"PWL(0 0 {_num(start)} 0 {_num(start + 1e-7)} 1)"
        if s.kind == "pulse":
            assert s.stop is not None
            stop, edge = s.stop.m_as("s"), min(1e-7, (s.stop.m_as("s") - start) / 10)
            begin = max(start, 1e-9)
            return f"PWL(0 0 {_num(begin)} 0 {_num(begin + edge)} 1 {_num(stop)} 1 {_num(stop + edge)} 0)"
        assert s.frequency is not None and s.duty is not None
        if self.analysis.is_averaged:
            begin = max(start, 1e-9)
            return f"PWL(0 0 {_num(begin)} 0 {_num(begin + 1e-6)} {_num(s.duty)})"
        period = 1 / s.frequency.m_as("Hz")
        edge = min(1e-7, period * min(s.duty, 1 - s.duty) / 10)
        times = (start, edge, edge, s.duty * period - edge, period)
        return f"PULSE(0 1 {' '.join(_num(t) for t in times)})"

    def _check_stimulus(self, ref: str, pin_id: str) -> None:
        part = self.parts.get(ref)
        if part is None or not driven_pins(part):
            raise ValidationFailed(
                f"stimulus for {ref}.{pin_id}: {ref!r} isn't a microcontroller or a chip with outputs in "
                "this circuit"
            )
        pin = next((p for p in part.pins if p.id == pin_id), None)
        if pin is None or pin.id not in driven_pins(part):
            raise ValidationFailed(f"{ref}.{pin_id} isn't an output-capable pin")
        if (ref, pin_id) not in self.nets:
            raise ValidationFailed(f"{ref}.{pin_id} has a stimulus but isn't connected")

    def _check_averaged(self) -> None:
        """An averaged PWM level only makes sense on inputs whose model reads it as a duty cycle."""
        for (ref, pin), stimulus in self.stimuli.items():
            if stimulus.kind != "pwm":
                continue
            for other in self.nets[ref, pin].pins:
                part = self.parts[other.ref]
                if other.ref == ref or part.params.get("motor_type") == "hobby_servo":
                    continue
                if part.spice and part.spice.kind == "behavioral" and part.category == "driver":
                    if self._has_model(part.spice.path, f"{part.spice.name}_avg"):
                        self._check_slow_decay(other.ref, other.pin)
                        continue
                elif part.spice and part.spice.kind == "primitive":
                    self._check_filtered(ref, pin, other)
                    continue
                raise ValidationFailed(
                    f"{ref}.{pin} drives {other.ref} with PWM, and {part.id} has no averaged model; "
                    "use a transient shorter than 1 s"
                )

    def _check_filtered(self, ref: str, pin: str, part_pin: PinRef) -> None:
        """Behind a resistor, an average level only suits a filter. A gate or an LED sees the pulses."""
        behind = [n for (r, p), n in self.nets.items() if r == part_pin.ref and p != part_pin.pin]
        for net in behind:
            spices = {p.ref: self.parts[p.ref].spice for p in net.pins if p.ref != part_pin.ref}
            letters = {s.name if s and s.kind == "primitive" else "" for s in spices.values()}
            if net.kind == "signal" and "C" not in letters and "" in letters:
                loads = ", ".join(r for r, s in spices.items() if not s or s.kind != "primitive")
                raise ValidationFailed(
                    f"{ref}.{pin} drives {loads} with PWM through {part_pin.ref}, which the average level "
                    "doesn't describe; use a transient shorter than 1 s"
                )

    def _check_slow_decay(self, ref: str, pin: str) -> None:
        """The averaged bridge is only right while the motor is braked, not coasting, between pulses."""
        bridge = bridge_of(pin)
        if bridge is None:
            raise ValidationFailed(
                f"{ref}.{pin} switches the outputs off between the pulses, so the motor coasts and its "
                "average voltage depends on its inductance. Simulate that with a transient shorter than 1 s, "
                "or give the PWM to one of the two direction inputs"
            )
        partner = bridge[0]
        net = self.nets.get((ref, partner))
        levels = {"power"} if net is not None and net.kind == "power" else set[str]()
        if net is not None:
            stimuli = [s for p in net.pins if (s := self.stimuli.get((p.ref, p.pin)))]
            levels |= {s.kind for s in stimuli if s.start is None} | ({"ground"} & {net.kind})
        if self.parts[ref].params.get("brakes_when_low") is True:
            if not levels & {"power", "high", "ground", "low"}:
                raise ValidationFailed(
                    f"an averaged run needs {ref}.{partner} held low or high while {ref}.{pin} gets the PWM; "
                    "use a transient shorter than 1 s for anything else"
                )
        elif not levels & {"power", "high"}:
            raise ValidationFailed(
                f"an averaged run needs {ref}.{partner} held high while {ref}.{pin} gets the PWM "
                f"(slow decay; the motor sees 1 - duty). With {partner} low the motor coasts between pulses, "
                "and its average voltage depends on its inductance; simulate that with a transient shorter "
                "than 1 s"
            )

    # --- Output ---

    def _channels(self) -> dict[str, str | None]:
        channels: dict[str, str | None] = {
            f"V({n.name})": None if n.name == self.ground else self.nodes[n.name] for n in self.circuit.nets
        }
        for component in self.circuit.components:
            channels[f"I({component.ref})"] = self.currents[f"I({component.ref})"]
            for pin in component.pins:
                name = f"I({component.ref}.{pin.id})"
                if len(component.pins) > 2 and name in self.currents:
                    channels[name] = self.currents[name]
        return channels

    def _text(self) -> str:
        a = self.analysis
        out = ["* Forge netlist", *self.lines]
        out += [self.models[k] for k in sorted(self.models)]
        for library in sorted(self.libraries):
            out.append(f"* --- {library}")
            out.append(_used_models(spice_library_path(library).read_text(), "\n".join(self.lines)))
        out.append(".options method=gear reltol=1e-3 abstol=1e-9 vntol=1e-6")
        if a.kind == "op":
            out.append(".op")
        elif a.kind == "tran":
            assert a.stop_time is not None
            stop = a.stop_time.m_as("s")
            step = a.max_step.m_as("s") if a.max_step else stop / 1000
            out.append(f".tran {_num(step)} {_num(stop)} 0 {_num(step)}")
        else:
            assert a.start_frequency is not None and a.stop_frequency is not None
            low, high = a.start_frequency.m_as("Hz"), a.stop_frequency.m_as("Hz")
            out.append(f".ac dec {a.points_per_decade} {_num(low)} {_num(high)}")
            source = next((c for c in self.circuit.components if c.ref == a.ac_source), None)
            if source is None or self.parts[source.ref].params.get("supply_kind") != "source":
                raise ValidationFailed(f"ac_source {a.ac_source!r} isn't a supply in this circuit")
        out.append(".end")
        return "\n".join(out) + "\n"


def _used_models(library: str, text: str) -> str:
    """Only the subcircuits that `text` needs, directly or through others, so netlists stay readable."""
    blocks: dict[str, str] = {}
    shared: list[str] = []
    current: list[str] = []
    for line in library.splitlines():
        if current or line.lower().startswith(".subckt"):
            current.append(line)
            if line.lower().startswith(".ends"):
                blocks[current[0].split()[1].lower()] = "\n".join(current)
                current = []
        elif line.lower().startswith(".model"):
            shared.append(line)
    needed: set[str] = set()
    queue = [text]
    while queue:
        words = set(re.findall(r"forge_\w+", queue.pop().lower()))
        for name in sorted(words & blocks.keys() - needed):
            needed.add(name)
            queue.append(blocks[name])
    return "\n".join(shared + [block for name, block in blocks.items() if name in needed])


_SI_UNITS = (
    "V", "A", "ohm", "F", "H", "s", "Hz", "W", "N*m", "V*s/rad", "N*m/A", "kg*m^2", "A/V^2", "K", "lx", "m",
    "dimensionless",
)  # fmt: skip


def _si(value: Quantity) -> float:
    for unit in _SI_UNITS:
        if value.is_compatible(unit):
            return value.m_as(unit)
    raise ValidationFailed(f"no SPICE unit for {value}")


def build_netlist(
    circuit: Circuit, analysis: Analysis, steps: Steps | None = None, unfinished: bool = False
) -> Netlist:
    """Generate the netlist. With `unfinished`, nets may float: each gets 1 Gohm to ground.

    Raises ValidationFailed, naming what is missing, if a part can't be simulated.
    """
    return Builder(circuit, analysis, steps, unfinished).build()
