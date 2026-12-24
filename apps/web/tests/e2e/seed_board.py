"""Temporary projects for the board test: a button with an LED, and a traffic light with an Arduino Nano."""

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from forge_core.schemas import Circuit  # noqa: E402
from forge_core.store import Workspace  # noqa: E402
from forge_core.units import q  # noqa: E402
from forge_electronics.circuit import add_component  # noqa: E402
from forge_electronics.reference import rail, wire  # noqa: E402
from forge_tools import ToolContext, call_tool  # noqa: E402
from seed import add_design, button_led  # noqa: E402


def traffic_light() -> Circuit:
    c = Circuit()
    add_component(c, "arduino-nano", "U1")
    add_component(c, "meanwell-gst60a12", "PS1")
    add_component(c, "pushbutton-generic", "SW1")
    add_component(c, "capacitor-electrolytic-generic", "C1", q("47 uF"))
    add_component(c, "capacitor-ceramic-generic", "C2", q("100 nF"))
    nets = {
        "12V": "PS1.V+ U1.VIN C1.+",
        "5V": "U1.5V C2.1",
        "BTN": "SW1.1 U1.D5",
        "GND": "PS1.V- U1.GND C1.- SW1.2 C2.2",
    }
    for n, pin in enumerate(("D2", "D3", "D4"), 1):
        add_component(c, "resistor-generic", f"R{n}", q("330 ohm"))
        add_component(c, "kingbright-wp7113id", f"D{n}")
        nets |= {f"OUT{n}": f"U1.{pin} R{n}.1", f"LED{n}": f"R{n}.2 D{n}.A"}
        nets["GND"] += f" D{n}.K"
    wire(c, nets)
    rail(c, "12V", "12 V")
    return c


def main() -> None:
    assert "FORGE_PROJECTS_DIR" in os.environ and "FORGE_CONFIG_DIR" in os.environ, "use temporary folders"
    workspace = Workspace()
    add_design(workspace.create("Lamp board"), button_led())
    traffic = workspace.create("Traffic light")
    add_design(traffic, traffic_light())
    for name in ("board_make", "board_route", "board_check"):
        call_tool(name, {}, ToolContext(workspace, traffic.id))


if __name__ == "__main__":
    main()
