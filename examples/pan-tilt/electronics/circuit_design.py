"""The pan-tilt reference circuit as a list of Forge tool calls.

12 V adaptor, 5 V buck, ESP32. Pan (M1) is a NEMA 17 stepper with a DRV8825, because a hobby servo can't turn
+/-90 degrees; tilt (M2) is an MG996R servo on the 5 V rail.
"""

from collections.abc import Callable
from typing import Any

Call = Callable[..., dict[str, Any]]


def qty(value: float, unit: str) -> dict[str, Any]:
    return {"value": value, "unit": unit}


def _electrical(id: str, text: str, metric: str, comparator: str, target: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": id,
        "text": text,
        "category": "performance",
        "metric": metric,
        "comparator": comparator,
        "target": target,
        "tags": ["electrical"],
    }


# The metrics are simulation channels, so every run measures them without being told.
REQUIREMENTS = [
    _electrical("E-1", "The 5 V rail stays within 5 %", "mean V(5V)", "eq", qty(5, "V")),
    _electrical("E-2", "A stalled servo doesn't starve itself", "min V(5V)", "ge", qty(4.8, "V")),
    _electrical("E-3", "The adaptor isn't overloaded", "peak I(PS1)", "le", qty(5, "A")),
    _electrical("E-4", "The pan motor gets at least 0.9 A", "peak I(M1)", "ge", qty(0.9, "A")),
]

COMPONENTS: list[dict[str, Any]] = [
    {"ref": "PS1", "part_id": "meanwell-gst60a12"},
    {"ref": "C1", "part_id": "capacitor-electrolytic-generic", "value": qty(470, "uF")},
    {"ref": "U1", "part_id": "lm2596s-5.0"},
    {"ref": "D1", "part_id": "1n5822"},
    {"ref": "L1", "part_id": "inductor-generic", "value": qty(33, "uH")},
    {"ref": "C2", "part_id": "capacitor-electrolytic-generic", "value": qty(220, "uF")},
    {"ref": "U2", "part_id": "esp32-devkitc-32e"},
    {"ref": "C3", "part_id": "capacitor-ceramic-generic", "value": qty(100, "nF")},
    {"ref": "U3", "part_id": "pololu-drv8825-carrier", "params": {"current_limit": qty(1, "A")}},
    {"ref": "C4", "part_id": "capacitor-electrolytic-generic", "value": qty(100, "uF")},
    {"ref": "M1", "part_id": "stepperonline-17hs19-2004s1"},
    {"ref": "M2", "part_id": "towerpro-mg996r"},
    {"ref": "C5", "part_id": "capacitor-electrolytic-generic", "value": qty(470, "uF")},
]

# net, pins, rail voltage
NETS: list[tuple[str, str, float | None]] = [
    ("12V", "PS1.V+ U1.VIN C1.+ U3.VMOT C4.+", 12),
    ("SW", "U1.OUT D1.K L1.1", None),
    ("5V", "L1.2 U1.FB C2.+ U2.5V M2.VCC C5.+", 5),
    ("3V3", "U2.3V3 C3.1 U3.MODE0 U3.MODE1 U3.RESET U3.SLEEP", 3.3),
    ("GND", "PS1.V- U1.GND U1.ON_OFF D1.A C1.- C2.- C3.2 U2.GND", None),
    ("GND", "U3.GND U3.ENBL U3.MODE2 C4.- M2.GND C5.-", None),
    ("PAN_STEP", "U2.IO25 U3.STEP", None),
    ("PAN_DIR", "U2.IO26 U3.DIR", None),
    ("PAN_A1", "U3.A1 M1.A+", None),
    ("PAN_A2", "U3.A2 M1.A-", None),
    ("PAN_B1", "U3.B1 M1.B+", None),
    ("PAN_B2", "U3.B2 M1.B-", None),
    ("TILT_SIG", "U2.IO27 M2.SIG", None),
]

# Both axes at once: pan at 1000 microsteps per second (225 deg/s), and the servo at its stall current.
RUN: dict[str, Any] = {
    "title": "Start-up, then both axes at full load",
    "analysis": {
        "kind": "tran",
        "stop_time": qty(40, "ms"),
        "supply_rise_time": qty(2, "ms"),
        "stimuli": [
            {"ref": "U2", "pin": "IO25", "kind": "pwm", "frequency": qty(1, "kHz"), "duty": 0.5},
            {"ref": "U2", "pin": "IO26", "kind": "high"},
            {"ref": "U2", "pin": "IO27", "kind": "pwm", "frequency": qty(50, "Hz"), "duty": 0.075},
        ],
    },
}


def build(call: Call) -> None:
    """Create the circuit. `call(tool_name, **arguments)` runs one tool."""
    for component in COMPONENTS:
        call("circuit_add_component", **component)
    for net, pins, volts in NETS:
        rail = {"voltage": qty(volts, "V")} if volts else {}
        call("circuit_connect", net=net, pins=pins.split(), **rail)
    call("circuit_arrange")


def simulate(call: Call) -> dict[str, Any]:
    """Run the evidence simulation and return its output."""
    return call("spice_run", **RUN)
