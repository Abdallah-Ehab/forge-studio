"""Reference circuits, used by the tests and to build `examples/`."""

from collections.abc import Mapping

from forge_core.schemas import Circuit, PinRef, PowerRail
from forge_core.units import q

from forge_electronics.circuit import add_component, connect


def wire(circuit: Circuit, nets: Mapping[str, str]) -> None:
    """`{"5V": "PS1.V+ R1.1"}` connects those pins."""
    for name, pins in nets.items():
        connect(circuit, name, [PinRef(ref=r, pin=p) for r, p in (x.split(".", 1) for x in pins.split())])


def rail(circuit: Circuit, net: str, volts: str) -> None:
    connect(circuit, net, [], rail=PowerRail(net=net, voltage=q(volts)))


def rc() -> Circuit:
    """5 V source, 1 kohm, 1 uF."""
    c = Circuit()
    add_component(c, "generic-dc-source", "PS1")
    add_component(c, "resistor-generic", "R1", q("1 kohm"))
    add_component(c, "capacitor-ceramic-generic", "C1", q("1 uF"))
    wire(c, {"IN": "PS1.V+ R1.1", "OUT": "R1.2 C1.1", "GND": "PS1.V- C1.2"})
    rail(c, "IN", "5 V")
    return c


def led_mosfet() -> Circuit:
    """ESP32 pin switching an LED through a MOSFET."""
    c = Circuit()
    add_component(c, "meanwell-gst25a05", "PS1")
    add_component(c, "esp32-devkitc-32e", "U1")
    add_component(c, "kingbright-wp7113id", "D1")
    add_component(c, "resistor-generic", "R1", q("220 ohm"))
    add_component(c, "resistor-generic", "R2", q("100 kohm"))
    add_component(c, "ao3400a", "Q1")
    wire(
        c,
        {
            "5V": "PS1.V+ U1.5V R1.1",
            "LED_A": "R1.2 D1.A",
            "LED_K": "D1.K Q1.D",
            "GATE": "U1.IO25 Q1.G R2.1",
            "GND": "PS1.V- U1.GND Q1.S R2.2",
        },
    )
    rail(c, "5V", "5 V")
    return c


def dc_motor() -> Circuit:
    """ESP32, DRV8833 and an N20 gearmotor on 6 V."""
    c = Circuit()
    add_component(c, "generic-dc-source", "PS1", params={"output_voltage": q("6 V"), "max_current": q("3 A")})
    add_component(c, "esp32-devkitc-32e", "U1")
    add_component(c, "pololu-drv8833-carrier", "U2")
    add_component(c, "pololu-1101", "M1")
    add_component(c, "capacitor-electrolytic-generic", "C1", q("100 uF"))
    wire(
        c,
        {
            "VM": "PS1.V+ U2.VIN C1.+",
            "MA": "U2.AOUT1 M1.M1",
            "MB": "U2.AOUT2 M1.M2",
            "IN1": "U1.IO25 U2.AIN1",
            "IN2": "U1.IO26 U2.AIN2",
            "GND": "PS1.V- U1.GND U2.GND C1.-",
        },
    )
    rail(c, "VM", "6 V")
    return c


def pan_tilt(tilt_driver: bool = True) -> Circuit:
    """Reference circuit: ESP32, two stepper drivers, 5 V buck, decoupling, 12 V input."""
    c = Circuit(name="pan-tilt")
    add_component(c, "meanwell-gst60a12", "PS1")
    add_component(c, "lm2596s-5.0", "U1")
    add_component(c, "1n5819", "D1")
    add_component(c, "inductor-generic", "L1", q("33 uH"))
    add_component(c, "capacitor-electrolytic-generic", "C1", q("470 uF"))
    add_component(c, "capacitor-electrolytic-generic", "C2", q("220 uF"))
    add_component(c, "esp32-devkitc-32e", "U2")
    add_component(c, "capacitor-ceramic-generic", "C3", q("100 nF"))
    nets = {
        "12V": "PS1.V+ U1.VIN C1.+",
        "SW": "U1.OUT D1.K L1.1",
        "5V": "L1.2 U1.FB C2.+ U2.5V",
        "3V3": "U2.3V3 C3.1",
        "GND": "PS1.V- U1.GND U1.ON_OFF D1.A C1.- C2.- C3.2 U2.GND",
    }
    axes = [("PAN", "U3", "M1", "C4", "IO25", "IO26")]
    if tilt_driver:
        axes.append(("TILT", "U4", "M2", "C5", "IO32", "IO33"))
    for axis, driver, motor, cap, step, direction in axes:
        add_component(c, "pololu-a4988-carrier", driver, params={"current_limit": q("1 A")})
        add_component(c, "pololu-1200", motor)
        add_component(c, "capacitor-electrolytic-generic", cap, q("100 uF"))
        nets["12V"] += f" {driver}.VMOT {cap}.+"
        nets["3V3"] += f" {driver}.VDD {driver}.MS1 {driver}.MS2 {driver}.MS3 {driver}.RESET {driver}.SLEEP"
        nets["GND"] += f" {driver}.GND {driver}.ENABLE {cap}.-"
        nets[f"{axis}_STEP"] = f"U2.{step} {driver}.STEP"
        nets[f"{axis}_DIR"] = f"U2.{direction} {driver}.DIR"
        for out, pin in (("1A", "A+"), ("1B", "A-"), ("2A", "B+"), ("2B", "B-")):
            nets[f"{axis}_{out}"] = f"{driver}.{out} {motor}.{pin}"
    wire(c, nets)
    for net, volts in (("12V", "12 V"), ("5V", "5 V"), ("3V3", "3.3 V")):
        rail(c, net, volts)
    return c
