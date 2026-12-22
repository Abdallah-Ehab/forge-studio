from typing import Any

import numpy as np
import pytest
from forge_core.errors import ValidationFailed
from forge_core.schemas import Circuit, Requirement, SimCheck
from forge_core.units import Quantity, q
from forge_electronics.checks import Measurement, check_assumptions, compare, run_checks, unchecked, verdict
from forge_electronics.circuit import add_component
from forge_electronics.netlist import Analysis, Stimulus
from forge_electronics.reference import dc_motor, pan_tilt, rail, rc, wire
from forge_electronics.simulation import simulate

OP = Analysis(kind="op")
STEP = Analysis(stop_time=q("10 ms"), supply_rise_time=q("1 us"), settle_time=q("0 s"))


def check(circuit: Circuit, analysis: Analysis = OP, **options: Any) -> dict[str, SimCheck]:
    checks = run_checks(circuit, simulate(circuit, analysis), analysis, **options)
    names = [c.name for c in checks]
    assert len(set(names)) == len(names)
    return {c.name: c for c in checks}


def number(check: SimCheck) -> float:
    assert isinstance(check.actual, Quantity)
    return check.actual.value


def measured(channel: str, statistic: Any) -> Measurement:
    unit = {"V": "V", "I": "A", "P": "W"}[channel[0]]
    return Measurement(channel=channel, statistic=statistic, target=q(1, unit))


def load(volts: str, part: str, plus: str, minus: str, ohms: str | None = None, **params: Any) -> Circuit:
    """A supply across one part, through a resistor if `ohms` is given."""
    c = Circuit()
    add_component(c, "generic-dc-source", "PS1", params={"output_voltage": q(volts), "max_current": q("1 A")})
    value = params.pop("value", None)
    add_component(c, part, "X1", value, params)
    nets = {"IN": "PS1.V+", "GND": f"PS1.V- X1.{minus}"}
    if ohms:
        add_component(c, "resistor-generic", "R9", q(ohms), {"power_rating": q("100 W")})
        nets |= {"IN": "PS1.V+ R9.1", "A": f"R9.2 X1.{plus}"}
    else:
        nets["IN"] += f" X1.{plus}"
    wire(c, nets)
    return c


def resistor(ohms: str) -> Circuit:
    return load("5 V", "resistor-generic", "1", "2", value=q(ohms))


def with_rail(volts: str) -> Circuit:
    c = resistor("1 kohm")
    rail(c, "IN", volts)
    return c


def mosfet(gate: str) -> Circuit:
    c = load("5 V", "ao3400a", "D", "S", "1 kohm")
    add_component(c, "generic-dc-source", "PS2", params={"output_voltage": q(gate)})
    wire(c, {"G": "PS2.V+ X1.G", "GND": "PS2.V-"})
    return c


def gpio(ohms: str) -> tuple[Circuit, Analysis]:
    c = Circuit()
    add_component(c, "esp32-devkitc-32e", "U1")
    add_component(c, "resistor-generic", "R1", q(ohms))
    wire(c, {"OUT": "U1.IO25 R1.1", "GND": "U1.GND R1.2"})
    return c, Analysis(kind="op", stimuli=[Stimulus(ref="U1", pin="IO25", kind="high")])


def pico(ohms: str) -> Circuit:
    c = load("5 V", "raspberry-pi-pico", "VSYS", "GND")
    add_component(c, "resistor-generic", "R1", q(ohms))
    wire(c, {"3V3": "X1.3V3 R1.1", "GND": "R1.2"})
    return c


def stepper(limit: str) -> Circuit:
    """With a 1 A motor, which the driver can overload."""
    c = pan_tilt()
    next(x for x in c.components if x.ref == "M1").component_id = "pololu-1209"
    next(x for x in c.components if x.ref == "U3").params["current_limit"] = q(limit)
    return c


def step_input(logic_rail: str) -> tuple[Circuit, Analysis]:
    """A 3.3 V controller driving an A4988, whose thresholds follow its logic supply."""
    c = load("5 V", "pololu-a4988-carrier", "VDD", "GND")
    c.components[0].params["output_voltage"] = q(logic_rail)
    add_component(c, "generic-dc-source", "PS2", params={"output_voltage": q("12 V")})
    add_component(c, "esp32-devkitc-32e", "U1")
    wire(c, {"VM": "PS2.V+ X1.VMOT", "GND": "PS2.V- U1.GND", "STEP": "U1.IO25 X1.STEP"})
    rail(c, "IN", logic_rail)
    return c, Analysis(kind="op", stimuli=[Stimulus(ref="U1", pin="IO25", kind="high")])


def driver(ohms: str) -> tuple[Circuit, Analysis]:
    c = dc_motor()
    c.components = [x for x in c.components if x.ref != "M1"]
    for net in c.nets:
        net.pins = [p for p in net.pins if p.ref != "M1"]
    add_component(c, "resistor-generic", "R1", q(ohms), {"power_rating": q("100 W")})
    wire(c, {"MA": "R1.1", "MB": "R1.2"})
    return c, Analysis(kind="op", stimuli=[Stimulus(ref="U1", pin="IO25", kind="high")])


CASES: dict[str, tuple[Any, Any]] = {
    "IN rail": (with_rail("5.1 V"), with_rail("5.5 V")),
    "PS1 output current": (resistor("10 ohm"), resistor("4 ohm")),
    "X1 power": (resistor("200 ohm"), resistor("100 ohm")),
    "X1.VIN maximum supply": (
        load("9 V", "pololu-drv8833-carrier", "VIN", "GND"),
        load("12 V", "pololu-drv8833-carrier", "VIN", "GND"),
    ),
    "X1.VIN minimum supply": (
        load("5 V", "ams1117-3.3", "VIN", "GND"),
        load("4 V", "ams1117-3.3", "VIN", "GND"),
    ),
    "X1 current": (
        load("5 V", "kingbright-wp7113id", "A", "K", "220 ohm"),
        load("5 V", "kingbright-wp7113id", "A", "K", "47 ohm"),
    ),
    "X1 voltage": (load("30 V", "1n5819", "K", "A"), load("50 V", "1n5819", "K", "A")),
    "X1 gate voltage": (mosfet("10 V"), mosfet("15 V")),
    "X1 polarity": (
        load("5 V", "capacitor-electrolytic-generic", "+", "-"),
        load("5 V", "capacitor-electrolytic-generic", "-", "+"),
    ),
    "U1.IO25 current sourced": (gpio("330 ohm"), gpio("47 ohm")),
    "X1.3V3 current": (pico("33 ohm"), pico("10 ohm")),
    "M1.A+ current": (stepper("1 A"), stepper("2 A")),
    "U2.AOUT1 current": (driver("10 ohm"), driver("3 ohm")),
    "U2.AOUT1 current peak": (driver("10 ohm"), driver("2 ohm")),
    "X1.STEP high level": (step_input("3.3 V"), step_input("5 V")),
    "X1.1 current": (
        load("5 V", "pushbutton-generic", "1", "2", "1 kohm", active=True),
        load("5 V", "pushbutton-generic", "1", "2", "50 ohm", active=True),
    ),
}


@pytest.mark.parametrize("name", CASES)
def test_automatic_check_passes_and_fails(name: str) -> None:
    for case, expected in zip(CASES[name], (True, False), strict=True):
        circuit, analysis = case if isinstance(case, tuple) else (case, OP)
        found = check(circuit, analysis)[name]
        assert found.passed is expected, f"{found.actual} against {found.expected}"


def test_capacitor_voltage_is_derated() -> None:
    def rated(volts: str) -> bool:
        return check(load("15 V", "capacitor-ceramic-generic", "1", "2", voltage_rating=q(volts)))[
            "X1 voltage"
        ].passed

    assert rated("25 V") and not rated("16 V")


def test_inductor_saturation_counts_the_peak() -> None:
    c = load("5 V", "inductor-generic", "1", "2", "10 ohm", value=q("1 mH"), max_current=q("0.4 A"))
    assert not check(c, STEP)["X1 current"].passed


def test_settle_time_hides_start_up_and_says_so() -> None:
    c = rc()
    rail(c, "OUT", "5 V")
    assert not check(c, STEP)["OUT rail"].passed
    settled = STEP.model_copy(update={"settle_time": q("6 ms")})
    assert check(c, settled)["OUT rail"].passed
    assert "first 6 ms" in " ".join(check_assumptions(settled))


def test_measurements_match_theory() -> None:
    def value(channel: str, statistic: str, target: str, **more: Any) -> float:
        m = Measurement.model_validate(
            {"channel": channel, "statistic": statistic, "target": q(target), **more}
        )
        actual = next(iter(check(rc(), STEP, measurements=[m]).values())).actual
        assert isinstance(actual, Quantity)
        return actual.value

    assert value("V(OUT)", "at", "1 V", at=q("1 ms")) == pytest.approx(5 * (1 - np.exp(-1)), rel=0.003)
    assert value("V(IN,OUT)", "at", "1 V", at=q("1 ms")) == pytest.approx(5 * np.exp(-1), rel=0.003)
    assert value("I(PS1)", "peak", "1 A") == pytest.approx(5e-3, rel=0.01)
    assert value("P(R1)", "max", "1 W") == pytest.approx(0.025, rel=0.01)
    assert value("V(OUT)", "ripple", "1 V") == pytest.approx(5, rel=0.001)
    assert value("V(OUT)", "mean", "1 V") == pytest.approx(4.5, rel=0.003)


def test_cutoff_frequency() -> None:
    sweep = Analysis(kind="ac", start_frequency=q("1 Hz"), stop_frequency=q("100 kHz"), ac_source="PS1")
    m = Measurement(channel="V(OUT)", statistic="cutoff", target=q("159 Hz"), tolerance=q("1 %"))
    checks = check(rc(), sweep, measurements=[m])
    assert [c.passed for c in checks.values()] == [True]  # and no automatic checks


def requirement(**fields: Any) -> Requirement:
    return Requirement.model_validate(
        {"id": "R-1", "text": "t", "category": "performance", "tags": ["electrical"], **fields}
    )


def test_requirement_target_always_wins() -> None:
    strict = requirement(target=q("4.9 V"), comparator="ge")
    m = Measurement(channel="V(IN)", requirement_ids=["R-1"])
    found = check(rc(), measurements=[m], requirements=[strict])["R-1: mean V(IN)"]
    assert found.passed and found.requirement_ids == ["R-1"] and found.expected == strict.target
    strict.target = q("5.1 V")
    assert not check(rc(), measurements=[m], requirements=[strict])["R-1: mean V(IN)"].passed
    easier = Measurement(channel="V(IN)", target=q("1 V"), comparator="ge", requirement_ids=["R-1"])
    with pytest.raises(ValidationFailed, match="own targets"):
        check(rc(), measurements=[easier], requirements=[strict])


def test_requirement_without_a_number_needs_a_target() -> None:
    vague = requirement()
    with pytest.raises(ValidationFailed, match="no numeric target"):
        check(
            rc(), measurements=[Measurement(channel="V(IN)", requirement_ids=["R-1"])], requirements=[vague]
        )
    given = Measurement(channel="V(IN)", target=q("5 V"), requirement_ids=["R-1"])
    assert check(rc(), measurements=[given], requirements=[vague])["mean V(IN)"].requirement_ids == ["R-1"]


def test_requirement_metric_can_name_a_channel() -> None:
    wanted = requirement(metric="max V(IN)", target=q("5.2 V"), comparator="le")
    assert check(rc(), requirements=[wanted])["R-1: max V(IN)"].passed


@pytest.mark.parametrize(
    "fields",
    [
        {"channel": "V(NOPE)", "target": q("1 V")},
        {"channel": "voltage", "target": q("1 V")},
        {"channel": "V(IN)", "target": q("1 A")},
        {"channel": "V(IN)", "target": 5.0},
        {"channel": "V(IN)", "target": q("5 V"), "tolerance": q("1 A")},
        {"channel": "V(IN)", "target": q("5 V"), "requirement_ids": ["R-9"]},
        {"channel": "V(IN)", "statistic": "cutoff", "target": q("5 Hz")},
    ],
)
def test_bad_measurements_are_refused(fields: dict[str, Any]) -> None:
    with pytest.raises(ValidationFailed):
        check(rc(), measurements=[Measurement.model_validate(fields)])


def test_compare() -> None:
    assert compare(q("5.2 V"), q("5 V"), "eq", None)[0]
    assert not compare(q("5.2 V"), q("5 V"), "eq", q("100 mV"))[0]
    assert compare(q("4900 mV"), q("5 V"), "le", None)[0]
    assert not compare(0.5, 0.7, "ge", None)[0]


def test_verdict() -> None:
    good = SimCheck(name="a", expected=1, passed=True)
    warning = SimCheck(name="b", expected=1, passed=False, severity="warning")
    bad = SimCheck(name="c", expected=1, passed=False)
    assert [verdict(x) for x in ([], [good], [good, warning], [good, warning, bad])] == [
        None,
        "pass",
        "warn",
        "fail",
    ]


# --- What averaged models leave out ---------------------------------------------------------


def with_diode(part_id: str) -> Circuit:
    c = pan_tilt()
    next(x for x in c.components if x.ref == "D1").component_id = part_id
    return c


def test_catch_diode_is_judged_by_its_estimated_current() -> None:
    small, large = check(with_diode("1n5819"), OP), check(pan_tilt(), OP)
    assert not small["D1 current"].passed and large["D1 current"].passed
    found, coil = large["D1 current"], check(pan_tilt(), OP, measurements=[measured("I(L1)", "mean")])
    load = number(coil["mean I(L1)"])
    # ESP32 and servo at their simulated load; 5 V from 12 V, so the diode conducts 58 % of the time.
    assert number(found) == pytest.approx(load * (1 - 5 / 12), rel=0.03)
    assert "inductor current x (1 - Vout/Vin)" in found.message


def test_catch_diode_blocks_the_input_voltage() -> None:
    found = check(pan_tilt(), OP)["D1 voltage"]
    assert number(found) == pytest.approx(12, rel=0.03)


def test_converter_ripple_matches_theory() -> None:
    c = pan_tilt()
    runs = [measured(ch, st) for ch in ("I(L1)", "V(5V)") for st in ("ripple", "mean")]
    found = check(c, OP, measurements=runs)
    swing = 5 * (1 - 5 / 12) / (33e-6 * 150e3)  # Vout (1 - D) / (L f)
    assert number(found["ripple I(L1)"]) == pytest.approx(swing, rel=0.03)
    assert number(found["L1 current"]) == pytest.approx(number(found["mean I(L1)"]) + swing / 2, rel=0.02)
    assert number(found["U1 switch current"]) == pytest.approx(number(found["L1 current"]), rel=0.01)
    esr, farad = 0.1, 470e-6  # the better one of the two output capacitors
    assert number(found["ripple V(5V)"]) == pytest.approx(swing * (esr + 1 / (8 * 150e3 * farad)), rel=0.03)
    assert "ripple" in found["5V rail"].message
    assert number(found["5V rail"]) < number(found["mean V(5V)"])


def test_ripple_can_fail_a_converter() -> None:
    c = pan_tilt()
    next(x for x in c.components if x.ref == "L1").value = q("4.7 uH")
    for ref in ("C2", "C5"):
        next(x for x in c.components if x.ref == ref).params["series_resistance"] = q("300 mohm")
    found = check(c, OP)
    assert not found["5V rail"].passed and not found["L1 current"].passed


@pytest.mark.parametrize(
    "channel, statistic",
    [("V(SW)", "max"), ("I(U1.VIN)", "peak"), ("I(C2)", "rms"), ("I(D1)", "min"), ("P(D1)", "mean")],
)
def test_quantities_that_are_left_out_cannot_be_measured(channel: str, statistic: str) -> None:
    with pytest.raises(ValidationFailed, match="can't be measured"):
        check(pan_tilt(), OP, measurements=[measured(channel, statistic)])


def test_diode_can_be_measured_by_its_estimate() -> None:
    found = check(pan_tilt(), OP, measurements=[measured("I(D1)", "mean"), measured("I(D1)", "peak")])
    assert number(found["mean I(D1)"]) == number(found["D1 current"])
    assert number(found["peak I(D1)"]) == pytest.approx(number(found["L1 current"]), rel=0.01)


def test_capacitor_ripple_current_is_reported_as_not_checked() -> None:
    waves = simulate(pan_tilt(), OP)
    assert any(
        n.startswith("Not checked: capacitor ripple current at U1") for n in unchecked(pan_tilt(), waves, OP)
    )


def test_averaged_bridge_counts_its_ripple_or_says_it_cannot() -> None:
    pins = [
        Stimulus(ref="U1", pin="IO25", kind="high"),
        Stimulus(ref="U1", pin="IO26", kind="pwm", frequency=q("1 kHz"), duty=0.5),
    ]
    c, averaged = dc_motor(), Analysis(kind="op", stimuli=pins)
    found = check(c, averaged, measurements=[measured("I(M1)", "ripple")])
    volts = number(found["VM rail"]) if "VM rail" in found else 6.0
    assert number(found["ripple I(M1)"]) == pytest.approx(volts / (4 * 1e-3 * 1e3), rel=0.05)
    assert "ripple" in found["U2.AOUT1 current peak"].message

    c, _ = driver("10 ohm")
    waves = simulate(c, averaged)
    names = {x.name for x in run_checks(c, waves, averaged)}
    assert not any(n.startswith("U2.AOUT") for n in names)
    assert "U2.AOUT1 current" in " ".join(unchecked(c, waves, averaged))


def test_transient_and_operating_point_agree_on_a_converter() -> None:
    tran = Analysis(stop_time=q("20 ms"), supply_rise_time=q("2 ms"), settle_time=q("15 ms"))
    wanted = [measured("V(5V)", "ripple"), measured("V(5V,GND)", "min"), measured("I(D1)", "peak")]
    steady, moving = (check(pan_tilt(), a, measurements=wanted) for a in (OP, tran))
    for name in (
        *list(steady)[:3],
        "5V rail",
        "12V rail",
        "D1 current",
        "D1 voltage",
        "L1 current",
        "C5 voltage",
    ):
        assert number(moving[name]) == pytest.approx(number(steady[name]), rel=0.02), name
