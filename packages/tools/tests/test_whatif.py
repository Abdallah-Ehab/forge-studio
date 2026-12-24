"""Many runs of the draft with other values, compared with what can be calculated by hand."""

from pathlib import Path
from typing import Any

import pytest
from forge_core.errors import ForgeError, NotFound, ValidationFailed
from forge_core.schemas import Circuit
from forge_core.store import ProjectStore, Workspace
from forge_core.units import q
from forge_electronics.circuit import add_component
from forge_electronics.reference import wire
from forge_tools import ToolContext, call_tool


@pytest.fixture
def store(tmp_path: Path) -> ProjectStore:
    return Workspace(tmp_path / "projects").create("What if")


def fill(store: ProjectStore, circuit: Circuit) -> None:
    with store.edit_circuit() as target:
        target.components, target.nets, target.rails = circuit.components, circuit.nets, circuit.rails


def call(store: ProjectStore, name: str, **args: Any) -> dict[str, Any]:
    return call_tool(name, args, ToolContext(Workspace(store.root.parent), store.id, actor="user"))


def divider() -> Circuit:
    c = Circuit()
    add_component(c, "generic-dc-source", "PS1", params={"output_voltage": q("10 V")})
    add_component(c, "resistor-generic", "R1", q("1 kohm"))
    add_component(c, "resistor-generic", "R2", q("3 kohm"))
    wire(c, {"IN": "PS1.V+ R1.1", "OUT": "R1.2 R2.1", "GND": "PS1.V- R2.2"})
    return c


def led() -> Circuit:
    c = Circuit()
    add_component(c, "generic-dc-source", "PS1", params={"output_voltage": q("5 V")})
    add_component(c, "resistor-generic", "R1", q("220 ohm"))
    add_component(c, "kingbright-wp7113id", "D1")
    wire(c, {"5V": "PS1.V+ R1.1", "LED": "R1.2 D1.A", "GND": "PS1.V- D1.K"})
    return c


def test_other_values_follow_the_formula(store: ProjectStore) -> None:
    fill(store, divider())
    draft = call(store, "bench_open")
    out = call(store, "bench_try_values", vary="R2", low=1, high=9, unit="kohm", count=3, watch=["V(OUT)"])
    assert (out["now"], out["unit"], out["logarithmic"]) == (3, "kohm", True)
    assert [t["value"] for t in out["tried"]] == [1, 3, 9]
    for t in out["tried"]:
        assert t["seen"][0]["average"] == pytest.approx(10 * t["value"] / (1 + t["value"]), rel=1e-3)
    assert call(store, "bench_open") == draft and not list((store.root / "simulations").glob("*"))


def test_which_resistor_an_led_needs(store: ProjectStore) -> None:
    fill(store, led())
    out = call(store, "bench_try_values", vary="R1", low=10, high=1000, unit="ohm", count=5)
    assert out["tried"][0]["seen"][0]["channel"] == "I(D1)"  # the likely signal, without asking
    currents = [t["seen"][0]["average"] for t in out["tried"]]
    assert currents == sorted(currents, reverse=True)
    assert any("D1" in p for p in out["tried"][0]["problems"])  # 10 ohm is far too little
    assert 1000 in out["fine"] and 10 not in out["fine"]


def test_a_slider_and_what_cannot_be_tried(store: ProjectStore) -> None:
    fill(store, led())
    out = call(store, "bench_try_values", vary="PS1.output_voltage", low=0, high=5, count=2)
    assert (out["now"], out["unit"], out["logarithmic"]) == (5, "V", False)
    assert out["tried"][0]["seen"][0]["average"] == pytest.approx(0, abs=1e-6)
    for wrong, error in (
        ({"vary": "D1"}, ValidationFailed),
        ({"vary": "R9"}, NotFound),
        ({"vary": "R1", "low": 0}, ValidationFailed),
        ({"vary": "R1", "low": 20}, ValidationFailed),
        ({"vary": "R1", "unit": "V"}, ValidationFailed),
        ({"vary": "PS1.output_voltage", "unit": "ohm"}, ValidationFailed),
        ({"vary": "R1", "watch": ["V(NOWHERE)"]}, NotFound),
    ):
        with pytest.raises(error):
            call(store, "bench_try_values", **{"low": 1, "high": 10, "count": 2, **wrong})
    with pytest.raises(ForgeError):
        call(store, "bench_try_values", vary="PS1.output_voltage", low=0, high=500)


def test_the_worst_case_of_a_divider(store: ProjectStore) -> None:
    fill(store, divider())
    out = call(store, "bench_try_spread", resistors=10, supplies=5, watch=["V(OUT)"])
    s = out["signals"][0]
    assert s["normal"] == pytest.approx(7.5, rel=1e-3)
    assert s["lowest"] == pytest.approx(
        9.5 * 2.7 / (1.1 + 2.7), rel=1e-3
    )  # every part in its worst direction
    assert s["highest"] == pytest.approx(10.5 * 3.3 / (0.9 + 3.3), rel=1e-3)
    assert s["most"] == "PS1" and 0.4 < s["share"] < 0.6
    assert out["runs"] == 1 + 2 * 3 + 2 and len(out["varied"]) == 3
    assert out["always"] == [] and out["sometimes"] == []


def test_a_problem_that_exact_values_hide(store: ProjectStore) -> None:
    circuit = led()
    limits = call_for_limit(store, circuit)
    fill(store, circuit)
    out = call(store, "bench_try_spread", resistors=10, supplies=10)
    assert limits["always"] == [] and out["always"] == []
    assert out["sometimes"] and "D1" in out["sometimes"][0] and "With " in out["sometimes"][0]
    assert call(store, "bench_try_spread", resistors=0, supplies=0.1)["sometimes"] == []


def call_for_limit(store: ProjectStore, circuit: Circuit) -> dict[str, Any]:
    """Give the LED the smallest resistor that is still fine."""
    fill(store, circuit)
    tried = call(store, "bench_try_values", vary="R1", low=80, high=220, unit="ohm", count=25)
    next(c for c in circuit.components if c.ref == "R1").value = q(f"{min(tried['fine'])} ohm")
    fill(store, circuit)
    return call(store, "bench_try_spread", resistors=0.01, supplies=0.01)


def test_nothing_to_vary(store: ProjectStore) -> None:
    with pytest.raises(ValidationFailed, match="nothing|no resistor"):
        call(store, "bench_try_spread")
    fill(store, led())
    with pytest.raises(ValidationFailed, match="no resistor"):
        call(store, "bench_try_spread", resistors=0, capacitors=0, supplies=0)


def test_rounding_is_no_movement(store: ProjectStore) -> None:
    # Nothing connects to the far end of R2, so its voltage is that of the supply, whatever R2 is.
    circuit = divider()
    add_component(circuit, "resistor-generic", "R9", q("1 kohm"))
    add_component(circuit, "capacitor-ceramic-generic", "C9", q("1 nF"))
    wire(circuit, {"FAR": "R9.2 C9.1", "GND": "R9.1 C9.2"})
    fill(store, circuit)
    out = call(store, "bench_try_spread", watch=["V(FAR)"])
    assert out["signals"][0]["most"] is None and out["signals"][0]["share"] == 0
