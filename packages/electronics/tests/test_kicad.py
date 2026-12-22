"""What KiCad itself reads from the export must be the circuit."""

import shutil
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest
from forge_core.schemas import Circuit, SchematicPosition
from forge_electronics.circuit import add_component
from forge_electronics.kicad import export_kicad, kicad_cli, run_erc
from forge_electronics.reference import dc_motor, led_mosfet, pan_tilt, rc, wire

needs_kicad = pytest.mark.skipif(shutil.which("kicad-cli") is None, reason="kicad-cli isn't installed")


def nets_seen_by_kicad(schematic: Path) -> dict[str, set[tuple[str, str]]]:
    out = schematic.with_suffix(".xml")
    done = kicad_cli("sch", "export", "netlist", "--format", "kicadxml", "-o", str(out), str(schematic))
    assert done.returncode == 0, done.stderr
    nets = {}
    for net in ET.parse(out).getroot().iter("net"):
        # KiCad 10 writes the pin's name as <name>_<number>
        pins = {
            (n.attrib["ref"], n.attrib["pinfunction"].removesuffix("_" + n.attrib["pin"]))
            for n in net.iter("node")
        }
        nets[net.attrib["name"].removeprefix("/")] = pins
    return {name: pins for name, pins in nets.items() if not name.startswith("unconnected-")}


def as_nets(circuit: Circuit) -> dict[str, set[tuple[str, str]]]:
    return {n.name: {(p.ref, p.pin) for p in n.pins} for n in circuit.nets}


def rotated() -> Circuit:
    """Every orientation of a part whose pins differ."""
    c = Circuit()
    add_component(c, "generic-dc-source", "PS1")
    nets = {"IN": "PS1.V+", "GND": "PS1.V-"}
    turns = [(r, m) for r in (0, 90, 180, 270) for m in (False, True)]
    for i, (rotation, mirrored) in enumerate(turns, 1):
        part = add_component(c, "drv5023bi", f"U{i}")
        part.position = SchematicPosition.model_validate(
            {"x": 20 + 12 * i, "y": 5, "rotation": rotation, "mirrored": mirrored}
        )
        nets["IN"] += f" U{i}.VCC"
        nets["GND"] += f" U{i}.GND"
        nets[f"OUT{i}"] = f"U{i}.OUT"
    wire(c, nets)
    return c


@needs_kicad
@pytest.mark.parametrize("build", [rc, led_mosfet, dc_motor, pan_tilt, rotated])
def test_kicad_reads_the_same_nets(build, tmp_path: Path) -> None:
    circuit = build()
    schematic = export_kicad(circuit, tmp_path, "demo")[0]
    assert nets_seen_by_kicad(schematic) == as_nets(circuit)


@needs_kicad
def test_erc_is_clean_for_the_reference_circuit(tmp_path: Path) -> None:
    report = run_erc(export_kicad(pan_tilt(), tmp_path, "pan-tilt")[0])
    assert report.ran and report.violations == []


@needs_kicad
def test_erc_reports_open_inputs(tmp_path: Path) -> None:
    report = run_erc(export_kicad(dc_motor(), tmp_path, "demo")[0])
    assert any(v.severity == "error" and "BIN1" in " ".join(v.items) for v in report.violations)


def test_missing_kicad_is_reported(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("shutil.which", lambda _: None)
    report = run_erc(export_kicad(rc(), tmp_path, "demo")[0])
    assert not report.ran and "installed" in report.reason


def test_export_is_deterministic_and_leaves_the_circuit_alone(tmp_path: Path) -> None:
    circuit = pan_tilt()
    before = circuit.model_dump()
    first, second = export_kicad(circuit, tmp_path / "a", "x"), export_kicad(circuit, tmp_path / "b", "x")
    assert [f.read_text() for f in first] == [f.read_text() for f in second]
    assert circuit.model_dump() == before
