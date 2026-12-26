"""Every behavioural model runs in ngspice and gives the figures its part's data promises."""

import math
import re
from collections.abc import Callable
from pathlib import Path

import numpy as np
import pytest
from forge_core.errors import ValidationFailed
from forge_core.schemas import Circuit
from forge_core.units import Quantity, q
from forge_electronics.circuit import add_component
from forge_electronics.netlist import Analysis, Stimulus, build_netlist
from forge_electronics.reference import dc_motor, wire
from forge_electronics.simulation import Waveforms
from forge_parts import all_parts, spice_library_path

Run = Callable[..., Waveforms]


def build(parts: dict[str, tuple[str, dict[str, object]]], nets: dict[str, str]) -> Circuit:
    c = Circuit()
    for ref, (part, options) in parts.items():
        value = options.pop("value", None)
        add_component(c, part, ref, value, options)  # type: ignore[arg-type]
    wire(c, nets)
    return c


def supply(volts: str) -> tuple[str, dict[str, object]]:
    return "generic-dc-source", {"output_voltage": q(volts), "max_current": q("50 A")}


def ohms(value: str) -> tuple[str, dict[str, object]]:
    return "resistor-generic", {"value": q(value)}


def last(waves: Waveforms, channel: str) -> float:
    return float(waves.channels[channel][-1])


def test_local_nodes_never_shadow_a_pin() -> None:
    """ngspice ignores case and turns GND into the global ground, so either would silently rewire a model."""
    text = spice_library_path("spice/forge_models.lib").read_text()
    for block in re.findall(r"(?ms)^\.subckt .*?^\.ends", text):
        header, *body = block.splitlines()
        pins = [w for w in header.split()[2:] if "=" not in w]
        assert not re.search(r"\bgnd\b", block, re.IGNORECASE), header
        words = set(re.findall(r"(?<![\w{])[A-Za-z]\w*", "\n".join(body)))
        clashes = {w for w in words for p in pins if w != p and w.lower() == p.lower()}
        assert not clashes, f"{header}: {clashes}"


def test_every_model_parameter_and_pin_is_used_in_order() -> None:
    """Number of nodes must match, or ngspice would connect pins wrongly."""
    text = spice_library_path("spice/forge_models.lib").read_text()
    pins = {m[1]: len(m[2].split()) for m in re.finditer(r"(?m)^\.subckt (\w+)((?: \w+(?!\w*=))+)", text)}
    for part in all_parts():
        if part.spice and part.spice.path:
            assert len(part.spice.pin_order) == pins[part.spice.name], part.id


@pytest.mark.parametrize(
    ("part", "gate", "limit"), [("irlz44n", "5 V", 0.025), ("ao3400a", "2.5 V", 0.048), ("2n7000", "10 V", 5)]
)
def test_mosfet_on_resistance(run: Run, part: str, gate: str, limit: float) -> None:
    c = build(
        {"PS1": supply("1 V"), "PS2": supply(gate), "R1": ohms("20 ohm"), "Q1": (part, {})},
        {"VDD": "PS1.V+ R1.1", "D": "R1.2 Q1.D", "G": "PS2.V+ Q1.G", "GND": "PS1.V- PS2.V- Q1.S"},
    )
    waves = run(c)
    assert last(waves, "V(D)") / last(waves, "I(Q1.D)") == pytest.approx(limit, rel=0.15)


@pytest.mark.parametrize(
    ("part", "amps", "volts"),
    [
        ("1n4007", 1.0, 0.93),
        ("1n5819", 1.0, 0.6),
        ("1n4148", 0.01, 1.0),
        ("kingbright-wp7113id", 0.01, 1.9),
        ("kingbright-wp7113gd", 0.01, 2.0),
        ("kingbright-wp7113gd", 0.02, 2.2),
        ("kingbright-wp7113yd", 0.01, 1.95),
    ],
)
def test_diode_forward_voltage(run: Run, part: str, amps: float, volts: float) -> None:
    c = build(
        {"PS1": supply("10 V"), "R1": ohms(f"{(10 - volts) / amps} ohm"), "D1": (part, {})},
        {"IN": "PS1.V+ R1.1", "A": "R1.2 D1.A", "GND": "D1.K PS1.V-"},
    )
    assert last(run(c), "V(A)") == pytest.approx(volts, rel=0.05)


def test_npn_gain(run: Run) -> None:
    c = build(
        {"PS1": supply("5 V"), "R1": ohms("43 kohm"), "R2": ohms("100 ohm"), "Q1": ("2n3904", {})},
        {"IN": "PS1.V+ R1.1 R2.1", "B": "R1.2 Q1.B", "C": "R2.2 Q1.C", "GND": "Q1.E PS1.V-"},
    )
    waves = run(c)
    assert 80 < last(waves, "I(Q1.C)") / last(waves, "I(Q1.B)") < 110


@pytest.mark.parametrize(("part", "vin", "vout"), [("ams1117-3.3", "5 V", 3.3), ("ams1117-5.0", "9 V", 5.0)])
def test_linear_regulator(run: Run, part: str, vin: str, vout: float) -> None:
    def loaded(volts: str, load: str) -> Waveforms:
        return run(
            build(
                {"PS1": supply(volts), "U1": (part, {}), "R1": ohms(load)},
                {"IN": "PS1.V+ U1.VIN", "OUT": "U1.OUT R1.1", "GND": "PS1.V- U1.GND R1.2"},
            )
        )

    assert last(loaded(vin, f"{vout / 0.5} ohm"), "V(OUT)") == pytest.approx(vout, rel=0.01)
    assert last(loaded(vin, "1 Mohm"), "V(OUT)") == pytest.approx(vout, rel=0.01)
    dropout = loaded("4 V", "100 ohm")  # not enough headroom: input minus 1.3 V
    assert last(dropout, "V(OUT)") == pytest.approx(2.7, abs=0.05)
    short = loaded(vin, "0.1 ohm")
    assert -last(short, "I(U1.OUT)") == pytest.approx(1.1, rel=0.02)


@pytest.mark.parametrize("kind", ["op", "start-up"])
@pytest.mark.parametrize("fixed", [True, False])
def test_buck_regulator(run: Run, fixed: bool, kind: str) -> None:
    parts = {
        "PS1": supply("12 V"),
        "U1": ("lm2596s-5.0" if fixed else "lm2596s-adj", {}),
        "D1": ("1n5819", {}),
        "L1": ("inductor-generic", {"value": q("33 uH")}),
        "C1": ("capacitor-electrolytic-generic", {"value": q("220 uF")}),
        "R1": ohms("5 ohm"),
    }
    nets = {"IN": "PS1.V+ U1.VIN", "SW": "U1.OUT D1.K L1.1", "OUT": "L1.2 C1.+ R1.1"}
    nets["GND"] = "PS1.V- U1.GND U1.ON_OFF D1.A C1.- R1.2"
    if fixed:
        nets["OUT"] += " U1.FB"
    else:  # 1.23 V x (1 + 3.07 k / 1 k) = 5 V
        parts |= {"R2": ohms("3.07 kohm"), "R3": ohms("1 kohm")}
        nets |= {"OUT": nets["OUT"] + " R2.1", "FB": "R2.2 R3.1 U1.FB", "GND": nets["GND"] + " R3.2"}
    c = build(parts, nets)
    waves = run(c) if kind == "op" else run(c, "10 ms", supply_rise_time=q("1 ms"))
    assert last(waves, "V(OUT)") == pytest.approx(5.0, rel=0.02)
    assert waves.channels["V(OUT)"].max() < 5.5
    # Power in is power out over the efficiency, plus the quiescent current.
    efficiency = 0.80 if fixed else 0.73
    assert last(waves, "I(U1.VIN)") == pytest.approx(5.0 / (12 * efficiency), rel=0.08)


def full_drive(driver: str, on: str, off: str, nets: dict[str, str]) -> Circuit:
    """An ESP32 driving one N20 motor through `driver`."""
    c = build(
        {
            "PS1": supply("6 V" if driver != "drv8871" else "7 V"),
            "U1": ("esp32-devkitc-32e", {}),
            "U2": (driver, {}),
            "M1": ("pololu-1101", {}),
        },
        {
            "GND": f"PS1.V- U1.GND {nets['GND']}",
            "VM": f"PS1.V+ {nets['VM']}",
            "A": f"M1.M1 {nets['A']}",
            "B": f"M1.M2 {nets['B']}",
            "IN1": f"U1.IO25 U2.{on}",
            "IN2": f"U1.IO26 U2.{off}",
        },
    )
    if "VDD" in nets:
        c.components.append(add_component(Circuit(), "generic-dc-source", "PS2"))
        wire(c, {"VDD": f"PS2.V+ {nets['VDD']}", "GND": "PS2.V-"})
    return c


DRIVERS = {
    "pololu-drv8833-carrier": (
        "AIN1",
        "AIN2",
        {"GND": "U2.GND", "VM": "U2.VIN", "A": "U2.AOUT1", "B": "U2.AOUT2"},
    ),
    "drv8871": ("IN1", "IN2", {"GND": "U2.GND U2.PGND", "VM": "U2.VM", "A": "U2.OUT1", "B": "U2.OUT2"}),
    "l298n": (
        "IN1",
        "IN2",
        {
            "GND": "U2.GND U2.SENSE_A U2.SENSE_B",
            "VM": "U2.VS",
            "A": "U2.OUT1",
            "B": "U2.OUT2",
            "VDD": "U2.VSS U2.EN_A",
        },
    ),
    "l298n-module": ("IN1", "IN2", {"GND": "U2.GND", "VM": "U2.+12V", "A": "U2.OUT1", "B": "U2.OUT2"}),
    "l9110s-module": ("B-IA", "B-IB", {"GND": "U2.GND", "VM": "U2.VCC", "A": "U2.B-OA", "B": "U2.B-OB"}),
}


@pytest.mark.parametrize("driver", DRIVERS)
def test_dc_driver_runs_a_motor_both_ways(run: Run, driver: str) -> None:
    c = full_drive(driver, *DRIVERS[driver])
    for forward in (True, False):
        pins = {"U1.IO25": "high" if forward else "low", "U1.IO26": "low" if forward else "high"}
        waves = run(c, "300 ms", pins)
        current = waves.channels["I(M1)"] * (1 if forward else -1)
        # Once up to speed the motor takes its no-load current, 0.1 A.
        assert float(current[-1]) == pytest.approx(0.1, rel=0.05)
        assert (last(waves, "V(A)") - last(waves, "V(B)")) * (1 if forward else -1) > 4


@pytest.mark.parametrize(
    ("volts", "amps", "rpm"), [("3 V", 0.15, 120), ("4.5 V", 0.155, 185), ("6 V", 0.16, 250)]
)
def test_tt_motor_runs_as_adafruit_measured(run: Run, volts: str, amps: float, rpm: float) -> None:
    c = build(
        {"PS1": supply(volts), "M1": ("tt-motor-1-48", {})}, {"A": "PS1.V+ M1.M1", "GND": "PS1.V- M1.M2"}
    )
    waves = run(c, "1 s", supply_rise_time=q("1 us"))
    current = last(waves, "I(M1)")
    assert current == pytest.approx(amps, rel=0.08)
    speed = (last(waves, "V(A)") - 4 * current) / 0.2047
    assert speed * 30 / np.pi == pytest.approx(rpm, rel=0.1)


def test_motor_starts_at_stall_current(run: Run) -> None:
    c = build({"PS1": supply("6 V"), "M1": ("pololu-1101", {})}, {"A": "PS1.V+ M1.M1", "GND": "PS1.V- M1.M2"})
    waves = run(c, "300 ms", supply_rise_time=q("1 us"))
    assert (
        1.2 < waves.channels["I(M1)"].max() < 1.6
    )  # the rotor is light, so it moves before 1.6 A is reached
    assert last(waves, "I(M1)") == pytest.approx(0.1, rel=0.02)


@pytest.mark.parametrize("driver", ["pololu-drv8833-carrier", "drv8871"])
def test_averaged_driver_follows_the_duty(run: Run, driver: str) -> None:
    c = full_drive(driver, *DRIVERS[driver])
    waves = run(c, "1 s", {"U1.IO25": "high", "U1.IO26": ("20 kHz", 0.4)})
    supply_volts = last(waves, "V(VM)")
    assert last(waves, "V(A)") - last(waves, "V(B)") == pytest.approx(0.6 * supply_volts, abs=0.1)
    assert "PWM" in " ".join(waves.netlist.assumptions)
    with pytest.raises(ValidationFailed, match="held high"):
        run(c, "1 s", {"U1.IO25": ("20 kHz", 0.6), "U1.IO26": "low"})


@pytest.mark.parametrize(
    ("driver", "supply_pin", "pins", "ohms_", "drop"),
    [
        # ST, typical, both transistors together: 2.55 V at 1 A and 3.7 V at 2 A.
        ("l298n-module", "+12V", ("OUT3", "OUT4", "IN3", "IN4"), 9.45, 2.55),
        ("l298n-module", "+12V", ("OUT1", "OUT2", "IN1", "IN2"), 4.15, 3.7),
        # 9 V: 7.60 V and 0.45 V at 750 mA.
        ("l9110s-module", "VCC", ("A-OA", "A-OB", "A-IA", "A-IB"), 7.15 / 0.75, 1.85),
        ("l9110s-module", "VCC", ("B-OA", "B-OB", "B-IA", "B-IB"), 7.15 / 0.75, 1.85),
    ],
)
def test_a_driver_module_loses_what_its_data_sheet_says(
    run: Run, driver: str, supply_pin: str, pins: tuple[str, str, str, str], ohms_: float, drop: float
) -> None:
    volts = 12 if "298" in driver else 9
    c = build(
        {
            "PS1": supply(f"{volts} V"),
            "U1": ("arduino-uno-r3", {}),
            "U2": (driver, {}),
            "R1": ohms(f"{ohms_} ohm"),
        },
        {
            "VM": f"PS1.V+ U2.{supply_pin}", "GND": "PS1.V- U2.GND U1.GND",
            "A": f"U2.{pins[0]} R1.1", "B": f"U2.{pins[1]} R1.2",
            "I1": f"U1.D5 U2.{pins[2]}", "I2": f"U1.D6 U2.{pins[3]}",
        },
    )  # fmt: skip
    for high, low, sign in (("D5", "D6", 1), ("D6", "D5", -1)):
        waves = run(c, "20 ms", {f"U1.{high}": "high", f"U1.{low}": "low"})
        across = sign * (last(waves, "V(A)") - last(waves, "V(B)"))
        assert volts - across == pytest.approx(drop, abs=0.06)
    waves = run(c, "20 ms", {"U1.D5": "low", "U1.D6": "low"})
    assert last(waves, "V(A)") - last(waves, "V(B)") == pytest.approx(0, abs=0.01)


def test_the_l298n_module_makes_5_volts_with_its_jumper(run: Run) -> None:
    def on(volts: str, jumper: bool) -> Waveforms:
        c = build(
            {"PS1": supply(volts), "U2": ("l298n-module", {"regulator_jumper": jumper}), "R1": ohms("50 ohm"),
             "M1": ("tt-motor-1-48", {}), "R2": ohms("1 kohm")},
            {"VM": "PS1.V+ U2.+12V R2.1", "GND": "PS1.V- U2.GND R1.2 U2.IN2", "5V": "U2.+5V R1.1",
             "I": "R2.2 U2.IN1", "A": "U2.OUT1 M1.M1", "B": "U2.OUT2 M1.M2"},
        )  # fmt: skip
        return run(c, "500 ms")

    waves = on("6 V", True)
    assert last(waves, "V(5V)") == pytest.approx(4, abs=0.1)
    assert last(waves, "V(A)") - last(waves, "V(B)") == pytest.approx(4.4, abs=0.1)
    assert last(on("9 V", True), "V(5V)") == pytest.approx(5, abs=0.05)
    without = on("9 V", False)  # nothing feeds the logic, so the outputs stay off
    assert last(without, "V(5V)") < 0.1 and abs(last(without, "I(M1)")) < 1e-3


@pytest.mark.parametrize("driver", ["l298n-module", "l9110s-module"])
def test_a_module_that_brakes_when_both_inputs_are_low(run: Run, driver: str) -> None:
    c = full_drive(driver, *DRIVERS[driver])
    c.components[3] = add_component(Circuit(), "tt-motor-1-48", "M1")
    pins = {"U1.IO25": ("20 kHz", 0.7), "U1.IO26": "low"}
    fast, slow = run(c, "20 ms", pins, averaged=False), run(c, "20 ms", pins, averaged=True)
    late = [w.axis > 0.01 for w in (fast, slow)]
    means = [np.trapezoid(w.channels["I(M1)"][k], w.axis[k]) for w, k in zip((fast, slow), late, strict=True)]
    assert means[0] == pytest.approx(means[1], rel=0.05)
    waves = run(c, "1 s", pins)
    assert 1 < last(waves, "V(A)") - last(waves, "V(B)") < 0.7 * 6
    with pytest.raises(ValidationFailed, match="held low or high"):
        run(c, "1 s", {"U1.IO25": ("20 kHz", 0.7)})


def test_pwm_at_an_enable_pin_has_no_average(run: Run) -> None:
    c = full_drive("l298n-module", *DRIVERS["l298n-module"])
    wire(c, {"EN": "U1.IO27 U2.ENA"})
    pins = {"U1.IO25": "high", "U1.IO26": "low", "U1.IO27": ("20 kHz", 0.5)}
    with pytest.raises(ValidationFailed, match="switches the outputs off between"):
        run(c, "1 s", pins)
    waves = run(c, "50 ms", pins)
    assert 0.02 < np.trapezoid(waves.channels["I(M1)"], waves.axis) / 0.05 < 0.5


def test_averaged_and_switching_models_agree(run: Run) -> None:
    c = dc_motor()
    pins = {"U1.IO25": "high", "U1.IO26": ("20 kHz", 0.4)}
    fast, slow = run(c, "10 ms", pins, averaged=False), run(c, "10 ms", pins, averaged=True)
    means = [np.trapezoid(w.channels["I(M1)"], w.axis) for w in (fast, slow)]
    assert means[0] == pytest.approx(means[1], rel=0.03)


@pytest.mark.parametrize(
    ("driver", "modes", "steps", "motor_id"),
    [
        ("pololu-a4988-carrier", "", 1, "pololu-1209"),
        ("pololu-a4988-carrier", "MS1 MS2", 8, "pololu-1209"),
        ("pololu-drv8825-carrier", "", 1, "pololu-1474"),
        ("pololu-drv8825-carrier", "MODE0 MODE1", 8, "stepperonline-17hs19-2004s1"),
    ],
)
def test_stepper_driver_steps(run: Run, driver: str, modes: str, steps: int, motor_id: str) -> None:
    """After 2 full steps the phase currents have turned half a cycle, whatever the microstepping."""
    a4988 = "a4988" in driver
    motor = {"A+": "1A", "A-": "1B", "B+": "2A", "B-": "2B"}
    if not a4988:
        motor = {"A+": "A1", "A-": "A2", "B+": "B1", "B-": "B2"}
    high = [f"U2.{m}" for m in modes.split()] + ["U2.RESET", "U2.SLEEP"] + (["U2.VDD"] if a4988 else [])
    c = build(
        {
            "PS1": supply("12 V"),
            "PS2": supply("3.3 V"),
            "U1": ("esp32-devkitc-32e", {}),
            "U2": (driver, {"current_limit": q("1 A")}),
            "M1": (motor_id, {}),
        },
        {
            "GND": f"PS1.V- PS2.V- U1.GND U2.GND U2.{'ENABLE' if a4988 else 'ENBL'}",
            "VM": "PS1.V+ U2.VMOT",
            "3V3": f"PS2.V+ {' '.join(high)}",
            "STEP": "U1.IO25 U2.STEP",
            "DIR": "U1.IO26 U2.DIR",
            **{pin: f"M1.{pin} U2.{out}" for pin, out in motor.items()},
        },
    )
    rate = 200 * steps  # pulses per second; 2 full steps in 10 ms
    waves = run(c, "12 ms", {"U1.IO25": (f"{rate} Hz", 0.5), "U1.IO26": "high"})
    for t, sign in ((0.0, 1), (0.0099, -1)):
        a, b = (float(np.interp(t, waves.axis, waves.channels[f"I(M1.{p})"])) for p in ("A+", "B+"))
        assert math.hypot(a, b) == pytest.approx(1.0, rel=0.05)
        assert (a, b) == pytest.approx((sign * math.sqrt(0.5), sign * math.sqrt(0.5)), abs=0.05)


def test_uln2003_drives_a_unipolar_stepper(run: Run) -> None:
    c = build(
        {
            "PS1": supply("5 V"),
            "U1": ("arduino-nano", {}),
            "U2": ("uln2003a", {}),
            "M1": ("28byj-48-5v", {}),
        },
        {
            "5V": "PS1.V+ U2.COM M1.COM",
            "GND": "PS1.V- U1.GND U2.E",
            **{f"IN{k}": f"U1.D{7 + k} U2.{k}B" for k in range(1, 5)},
            **{f"OUT{k}": f"U2.{k}C M1.{'ABCD'[k - 1]}" for k in range(1, 5)},
        },
    )
    waves = run(c, "10 ms", {"U1.D8": "high", "U1.D9": "low", "U1.D10": "low", "U1.D11": "low"})
    assert -last(waves, "I(M1.A)") == pytest.approx(5 / 55, rel=0.03)
    assert abs(last(waves, "I(M1.B)")) < 1e-5


def servo(part: str, **params: Quantity | float) -> Circuit:
    return build(
        {"PS1": supply("6 V"), "U1": ("esp32-devkitc-32e", {}), "M1": (part, dict(params))},
        {"6V": "PS1.V+ M1.VCC", "SIG": "U1.IO25 M1.SIG", "GND": "PS1.V- M1.GND U1.GND"},
    )


def test_servo_current(run: Run) -> None:
    pins = {"U1.IO25": ("50 Hz", 0.075)}
    assert last(run(servo("towerpro-mg996r"), pins=pins), "I(M1.VCC)") == pytest.approx(2.5, rel=0.02)
    running = run(servo("towerpro-mg996r", load_fraction=0.0), "40 ms", pins)
    assert last(running, "I(M1.VCC)") == pytest.approx(0.9, rel=0.02)
    measured = servo("towerpro-sg90", running_current=q("0.2 A"), stall_current=q("0.7 A"))
    assert last(run(measured), "I(M1.VCC)") == pytest.approx(0.7 * 6 / 4.8, rel=0.02)
    # Without a measurement, Forge takes the high end of what sources say.
    assert last(run(servo("towerpro-sg90")), "I(M1.VCC)") == pytest.approx(0.75 * 6 / 4.8, rel=0.02)


def test_parts_without_data_say_what_is_missing() -> None:
    op = Analysis(kind="op")
    c = build(
        {"PS1": supply("12 V"), "U1": ("tmc2209-stepstick", {})},
        {"VM": "PS1.V+ U1.VM", "GND": "PS1.V- U1.GND"},
    )
    for motor in ("robotis-xl430-w250-t", "iflight-gm4108h-120t", "actuonix-l16-100-63-12-p"):
        with pytest.raises(ValidationFailed, match=f"{motor}.*no simulation model"):
            build_netlist(build({"PS1": supply("12 V"), "M1": (motor, {})}, {"GND": "PS1.V-"}), op)
    six_leads = build(
        {"PS1": supply("12 V"), "M1": ("pololu-1200", {})},
        {"VM": "PS1.V+ M1.A+ M1.B+", "GND": "PS1.V- M1.A- M1.B-"},
    )
    with pytest.raises(ValidationFailed, match="pololu-1200.*winding_inductance"):
        build_netlist(six_leads, op)
    with pytest.raises(ValidationFailed, match="tmc2209-stepstick.*no simulation model"):
        build_netlist(c, op)


@pytest.mark.parametrize(
    ("part", "pin", "drop"),
    # Each is loaded with its rated GPIO current; the drop is what the datasheet allows.
    [("esp32-devkitc-32e", "IO25", 0.04 * 17.7), ("raspberry-pi-pico", "GP2", 0.004 * 170)]
    + [("arduino-uno-r3", "D9", 0.02 * 45), ("arduino-nano", "D9", 0.02 * 45)],
)
def test_mcu_output(run: Run, part: str, pin: str, drop: float) -> None:
    volts, amps = (5.0, 0.02) if "arduino" in part else (3.3, 0.04 if "esp32" in part else 0.004)
    c = build(
        {"U1": (part, {}), "R1": ohms(f"{(volts - drop) / amps} ohm")},
        {"OUT": f"U1.{pin} R1.1", "GND": "U1.GND R1.2"},
    )
    waves = run(c, pins={f"U1.{pin}": "high"})
    assert last(waves, "V(OUT)") == pytest.approx(volts - drop, rel=0.01)
    assert last(waves, f"I(U1.{pin})") == pytest.approx(-amps, rel=0.01)
    assert "USB" in " ".join(waves.netlist.assumptions)
    assert last(run(c, pins={f"U1.{pin}": "low"}), "V(OUT)") == pytest.approx(0, abs=1e-3)


@pytest.mark.parametrize(
    ("part", "vin", "rail", "volts"),
    [
        ("esp32-devkitc-32e", "5V", "3V3", 3.3),
        ("raspberry-pi-pico", "VSYS", "3V3", 3.3),
        ("arduino-nano", "VIN", "5V", 5.0),
    ],
)
def test_mcu_regulator_supplies_the_rail(run: Run, part: str, vin: str, rail: str, volts: float) -> None:
    c = build(
        {"PS1": supply("9 V" if volts == 5 else "5 V"), "U1": (part, {}), "R1": ohms("100 ohm")},
        {"IN": f"PS1.V+ U1.{vin}", "RAIL": f"U1.{rail} R1.1", "GND": "PS1.V- U1.GND R1.2"},
    )
    assert last(run(c), "V(RAIL)") == pytest.approx(volts, rel=0.02)


def test_potentiometer(run: Run) -> None:
    c = build(
        {"PS1": supply("5 V"), "RV1": ("potentiometer-generic", {"position": 0.25})},
        {"A": "PS1.V+ RV1.1", "W": "RV1.W", "GND": "PS1.V- RV1.2"},
    )
    assert last(run(c), "V(W)") == pytest.approx(3.75, rel=0.01)


@pytest.mark.parametrize("active", [True, False])
def test_switches_and_sensor(run: Run, active: bool) -> None:
    on = {"active": active}
    c = build(
        {
            "PS1": supply("5 V"),
            "U1": ("drv5023bi", dict(on)),
            "SW1": ("omron-ss-5gl", dict(on)),
            "SW2": ("pushbutton-generic", dict(on)),
            **{f"R{k}": ohms("10 kohm") for k in range(1, 5)},
        },
        {
            "5V": "PS1.V+ U1.VCC R1.1 R2.1 R3.1 R4.1",
            "HALL": "R1.2 U1.OUT",
            "NO": "R2.2 SW1.NO",
            "NC": "R3.2 SW1.NC",
            "BTN": "R4.2 SW2.1",
            "GND": "PS1.V- U1.GND SW1.COM SW2.2",
        },
    )
    waves = run(c)
    low, high = pytest.approx(0, abs=0.02), pytest.approx(5, abs=0.02)
    assert [last(waves, f"V({n})") for n in ("HALL", "NO", "BTN")] == [low if active else high] * 3
    assert last(waves, "V(NC)") == (high if active else low)


@pytest.mark.parametrize(
    ("part", "pin", "amps"),
    [
        ("as5600", "VDD3V3", 0.0065),
        ("ina219", "VS", 0.001),
        ("adafruit-2652", "VIN", 0.000714),
        ("adafruit-3013", "VIN", 0.00065),
        ("oled-ssd1306-128x64-generic", "VCC", 0.02),
        ("led-matrix-max7219-8x8-generic", "VCC", 0.33),
    ],
)
def test_sensor_supply_current(run: Run, part: str, pin: str, amps: float) -> None:
    c = build({"PS1": supply("3.3 V"), "U1": (part, {})}, {"3V3": f"PS1.V+ U1.{pin}", "GND": "PS1.V- U1.GND"})
    assert last(run(c), f"I(U1.{pin})") == pytest.approx(amps, rel=0.02)


@pytest.mark.parametrize("part", [p.id for p in all_parts() if p.params.get("supply_kind") == "source"])
def test_supplies(run: Run, part: str) -> None:
    c = build({"PS1": (part, {}), "R1": ohms("100 ohm")}, {"A": "PS1.V+ R1.1", "GND": "PS1.V- R1.2"})
    params = next(p for p in all_parts() if p.id == part).params
    volts, inner = params["output_voltage"], params.get("internal_resistance", q("10 mohm"))
    assert isinstance(volts, Quantity) and isinstance(inner, Quantity)
    share = 100 / (100 + inner.m_as("ohm"))
    assert last(run(c), "V(A)") == pytest.approx(volts.m_as("V") * share, rel=0.001)


def test_a_speed_controller_with_a_motor_that_is_held(run: Run) -> None:
    """How they behave while the motor turns is in test_brushless.py. At rest, only the winding limits it."""
    parts = {
        "V1": supply("11.1 V"),
        "U1": ("tmotor-air-20a", {"throttle": 0.1}),
        "M1": ("tmotor-air2216ii-kv920", {}),
    }
    nets = {
        "P": "V1.V+ U1.BAT+", "GND": "V1.V- U1.BAT- U1.GND",
        "A": "U1.A M1.U", "B": "U1.B M1.V", "C": "U1.C M1.W",
    }  # fmt: skip
    waves = run(build(parts, nets))
    amps = 0.1 * 11.1 / (0.253 + 2e-3)
    assert last(waves, "I(M1.U)") == pytest.approx(amps, rel=0.01)
    assert last(waves, "I(M1.W)") == pytest.approx(0, abs=0.01)
    assert last(waves, "I(U1.BAT+)") == pytest.approx(0.1 * amps, rel=0.02)  # the power stays the same


def test_library_models_are_all_covered() -> None:
    """A new model must be added to this file or the one for everyday parts."""
    used = {p.spice.name for p in all_parts() if p.spice and p.spice.path}
    here = "".join(
        Path(__file__).with_name(f"{n}.py").read_text() for n in ("test_models", "test_everyday_models")
    )
    for name in used - {"forge_supply", "forge_stepper"}:  # covered by the parametrised and stepper tests
        ids = [p.id for p in all_parts() if p.spice and p.spice.name == name]
        assert any(i in here for i in ids), name


def test_averaged_pwm_is_refused_where_the_pulses_matter() -> None:
    pin = Stimulus(ref="U1", pin="IO25", kind="pwm", frequency=q("1 kHz"), duty=0.5)
    parts = {
        "U1": ("esp32-devkitc-32e", {}),
        "R1": ("resistor-generic", {}),
        "D1": ("kingbright-wp7113id", {}),
    }
    led = build(parts, {"P": "U1.IO25 R1.1", "A": "R1.2 D1.A", "GND": "U1.GND D1.K"})
    with pytest.raises(ValidationFailed, match="U1.IO25 drives D1 with PWM through R1"):
        build_netlist(led, Analysis(kind="op", stimuli=[pin]))
    parts["C1"] = ("capacitor-ceramic-generic", {})
    del parts["D1"]
    filtered = build(parts, {"P": "U1.IO25 R1.1", "A": "R1.2 C1.1", "GND": "U1.GND C1.2"})
    build_netlist(filtered, Analysis(kind="op", stimuli=[pin]))
