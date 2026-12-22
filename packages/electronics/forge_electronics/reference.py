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


def pan_tilt() -> Circuit:
    """Reference circuit: ESP32, stepper and driver for pan, servo for tilt, 5 V buck."""
    c = Circuit(name="pan-tilt")
    add_component(c, "meanwell-gst60a12", "PS1")
    add_component(c, "lm2596s-5.0", "U1")
    add_component(c, "1n5819", "D1")
    add_component(c, "inductor-generic", "L1", q("33 uH"))
    add_component(c, "capacitor-electrolytic-generic", "C1", q("470 uF"))
    add_component(c, "capacitor-electrolytic-generic", "C2", q("220 uF"))
    add_component(c, "esp32-devkitc-32e", "U2")
    add_component(c, "capacitor-ceramic-generic", "C3", q("100 nF"))
    add_component(c, "pololu-drv8825-carrier", "U3", params={"current_limit": q("1 A")})
    add_component(c, "capacitor-electrolytic-generic", "C4", q("100 uF"))
    add_component(c, "stepperonline-17hs19-2004s1", "M1")
    add_component(c, "towerpro-mg996r", "M2")
    add_component(c, "capacitor-electrolytic-generic", "C5", q("470 uF"))
    wire(
        c,
        {
            "12V": "PS1.V+ U1.VIN C1.+ U3.VMOT C4.+",
            "SW": "U1.OUT D1.K L1.1",
            "5V": "L1.2 U1.FB C2.+ U2.5V M2.VCC C5.+",
            "3V3": "U2.3V3 C3.1 U3.MODE0 U3.MODE1 U3.RESET U3.SLEEP",
            "GND": "PS1.V- U1.GND U1.ON_OFF D1.A C1.- C2.- C3.2 U2.GND"
            " U3.GND U3.ENBL U3.MODE2 C4.- M2.GND C5.-",
            "PAN_STEP": "U2.IO25 U3.STEP",
            "PAN_DIR": "U2.IO26 U3.DIR",
            "PAN_A1": "U3.A1 M1.A+",
            "PAN_A2": "U3.A2 M1.A-",
            "PAN_B1": "U3.B1 M1.B+",
            "PAN_B2": "U3.B2 M1.B-",
            "TILT_SIG": "U2.IO27 M2.SIG",
        },
    )
    for net, volts in (("12V", "12 V"), ("5V", "5 V"), ("3V3", "3.3 V")):
        rail(c, net, volts)
    return c
