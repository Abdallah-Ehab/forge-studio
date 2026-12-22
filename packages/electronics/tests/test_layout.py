from itertools import combinations

import pytest
from forge_core.schemas import Circuit, SchematicPosition
from forge_electronics.circuit import add_component
from forge_electronics.layout import arrange, outline, pin_positions
from forge_electronics.reference import dc_motor, led_mosfet, pan_tilt, rc

BUILDERS = [rc, led_mosfet, dc_motor, pan_tilt]


def assert_no_overlap(circuit: Circuit) -> None:
    for a, b in combinations(circuit.components, 2):
        assert not outline(a).overlaps(outline(b)), f"{a.ref} and {b.ref}"


@pytest.mark.parametrize("build", BUILDERS)
def test_no_overlaps_and_deterministic(build) -> None:
    first, second = build(), build()
    assert len(arrange(first)) == len(first.components)
    arrange(second)
    assert first == second
    assert_no_overlap(first)
    assert arrange(first) == []


@pytest.mark.parametrize("build", BUILDERS)
def test_pins_sit_on_the_grid_and_never_coincide(build) -> None:
    circuit = build()
    arrange(circuit)
    points = [xy for c in circuit.components for xy in pin_positions(c).values()]
    assert all(v * 2 == round(v * 2) for xy in points for v in xy)
    assert len(set(points)) == len(points)


def test_flow_runs_left_to_right_and_ground_is_down() -> None:
    circuit = pan_tilt()
    arrange(circuit)
    at = {c.ref: c for c in circuit.components}
    x = [outline(at[r]).x0 for r in ("PS1", "U1", "U2", "U3", "M1")]
    assert x == sorted(x)
    for ref in ("C1", "C2", "C3", "D1"):  # the grounded end points down
        ground = next(p.pin for n in circuit.nets if n.kind == "ground" for p in n.pins if p.ref == ref)
        pins = pin_positions(at[ref])
        assert pins[ground][1] == max(y for _, y in pins.values())


def test_hints_are_kept_and_avoided() -> None:
    circuit = pan_tilt()
    hint = SchematicPosition(x=10, y=4)
    circuit.components[6].position = hint
    moved = arrange(circuit)
    assert circuit.components[6].position == hint and len(moved) == len(circuit.components) - 1
    assert_no_overlap(circuit)
    assert arrange(circuit, keep=False)


def test_placement_does_not_change_the_design() -> None:
    circuit = pan_tilt()
    before = circuit.design_hash()
    arrange(circuit)
    assert circuit.design_hash() == before


def test_unconnected_parts_and_many_parts() -> None:
    circuit = Circuit()
    for _ in range(40):
        add_component(circuit, "resistor-generic")
        add_component(circuit, "ina219")
    arrange(circuit)
    assert_no_overlap(circuit)
