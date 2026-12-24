"""The parts that many people have at home: each gives the figures of its datasheet in ngspice, and its slider
or switch works in a recorded run and live."""

from collections.abc import Callable, Mapping

import numpy as np
import pytest
from forge_core.schemas import Circuit
from forge_core.units import Quantity, q
from forge_electronics.bench import controls, operate
from forge_electronics.checks import run_checks
from forge_electronics.circuit import add_component
from forge_electronics.live import LiveCircuit
from forge_electronics.netlist import Analysis, Steps, Stimulus, build_netlist
from forge_electronics.reference import wire
from forge_electronics.simulation import Waveforms, simulate

Run = Callable[..., Waveforms]
RESISTOR, SOURCE = "resistor-generic", "generic-dc-source"


def build(parts: Mapping[str, tuple[str, Mapping[str, object]] | str], nets: dict[str, str]) -> Circuit:
    c = Circuit()
    for ref, what in parts.items():
        if isinstance(what, str) and what.endswith("ohm"):
            add_component(c, RESISTOR, ref, q(what))
        elif isinstance(what, str) and what.endswith(" V"):
            add_component(c, SOURCE, ref, None, {"output_voltage": q(what), "max_current": q("50 A")})
        else:
            part, params = (what, {}) if isinstance(what, str) else what
            add_component(c, part, ref, None, dict(params))  # type: ignore[arg-type]
    wire(c, nets)
    return c


def last(waves: Waveforms, channel: str) -> float:
    return float(waves.channels[channel][-1])


def ohms_of(run: Run, part: str, **params: object) -> float:
    c = build({"PS1": "1 V", "X1": (part, params)}, {"A": "PS1.V+ X1.1", "GND": "PS1.V- X1.2"})
    waves = run(c)
    return last(waves, "V(A)") / last(waves, "I(X1)")


@pytest.mark.parametrize(
    ("lux", "low", "high"),
    [(10, 10e3, 20e3), (100, 2.5e3, 5.1e3), (1e-5, 0.9e6, 1.01e6), (10_000, 100, 320)],
)
def test_light_sensor(run: Run, lux: float, low: float, high: float) -> None:
    """At 10 lux the datasheet gives 10 to 20 kohm, and its slope makes the rest."""
    assert low < ohms_of(run, "photoresistor-gl5528", light=q(lux, "lx")) < high


@pytest.mark.parametrize(
    ("celsius", "kohm"), [(-10, 51.82), (0, 31.77), (25, 10.0), (50, 3.592), (85, 1.059), (100, 0.6744)]
)
def test_thermistor_follows_the_makers_table(run: Run, celsius: float, kohm: float) -> None:
    found = ohms_of(run, "thermistor-ntc-10k", temperature=q(celsius, "degC"))
    assert found == pytest.approx(kohm * 1e3, rel=0.13 if celsius < 0 else 0.06)


def test_a_battery_gets_weaker_with_a_load(run: Run) -> None:
    """The internal resistance decides how much of the voltage is left."""
    for part, volts, inner in (
        ("battery-9v-block", 9, 1.7),
        ("battery-4xaa", 6, 0.9),
        ("battery-cr2032", 3, 15),
        ("battery-18650-samsung-25r", 3.6, 0.02215),
    ):
        c = build({"BT1": part, "R1": "10 ohm"}, {"A": "BT1.V+ R1.1", "GND": "BT1.V- R1.2"})
        assert last(run(c), "V(A)") == pytest.approx(volts * 10 / (10 + inner), rel=0.001)


@pytest.mark.parametrize("part", ["kingbright-wp7113qbc-d", "kingbright-wp7113qwc-d"])
def test_blue_and_white_leds(run: Run, part: str) -> None:
    c = build(
        {"PS1": "10 V", "R1": "335 ohm", "D1": part},
        {"IN": "PS1.V+ R1.1", "A": "R1.2 D1.A", "GND": "D1.K PS1.V-"},
    )
    assert last(run(c), "V(A)") == pytest.approx(3.3, rel=0.02)


def test_rgb_led_and_digit(run: Run) -> None:
    resistors = {"R1": "155 ohm", "R2": "85 ohm", "R3": "85 ohm"}
    c = build(
        {"PS1": "5 V", "D1": "kingbright-wp154a4", **resistors},
        {
            "5V": "PS1.V+ R1.1 R2.1 R3.1",
            "R": "R1.2 D1.R",
            "G": "R2.2 D1.G",
            "B": "R3.2 D1.B",
            "GND": "PS1.V- D1.K",
        },
    )
    waves = run(c)
    assert [last(waves, f"I(D1.{p})") for p in "RGB"] == pytest.approx([0.02] * 3, rel=0.03)
    failed = [k.name for k in run_checks(c, waves, Analysis(kind="op")) if not k.passed]
    assert failed == []
    for part in c.components[2:]:
        part.value = q("30 ohm")
    waves = run(c)
    assert {k.name for k in run_checks(c, waves, Analysis(kind="op")) if not k.passed} >= {
        "D1.R current",
        "D1.G current",
    }

    segments = "A B C D E F G DP".split()
    digit = build(
        {"PS1": "5 V", "DS1": "seven-segment-sc56-11ewa", **{f"R{p}": "310 ohm" for p in segments[:3]}},
        {
            "5V": "PS1.V+ RA.1 RB.1 RC.1",
            "GND": "PS1.V- DS1.CC",
            **{p: f"R{p}.2 DS1.{p}" for p in segments[:3]},
        },
    )
    waves = run(digit)
    assert last(waves, "I(DS1.A)") == pytest.approx(0.01, rel=0.02)
    assert abs(last(waves, "I(DS1.CC)")) == pytest.approx(0.03, rel=0.02)


def test_led_strip(run: Run) -> None:
    def amps(volts: str, length: str) -> float:
        strip = "led-strip-12v-5050-white", {"length": q(length)}
        c = build({"PS1": volts, "D1": strip}, {"A": "PS1.V+ D1.+", "GND": "PS1.V- D1.-"})
        return last(run(c), "I(D1)")

    assert amps("12 V", "1 m") == pytest.approx(1.2, rel=0.02)
    assert amps("12 V", "50 cm") == pytest.approx(0.6, rel=0.02)
    assert amps("5 V", "1 m") < 0.01  # dark


def test_buzzers(run: Run) -> None:
    def amps(part: str, volts: str) -> float:
        c = build({"PS1": volts, "BZ1": part}, {"A": "PS1.V+ BZ1.+", "GND": "PS1.V- BZ1.-"})
        return last(run(c), "I(BZ1)")

    assert amps("buzzer-active-tmb12a05", "5 V") == pytest.approx(0.03, rel=0.02)
    assert amps("buzzer-active-tmb12a05", "2 V") < 1e-4
    assert amps("buzzer-passive-cem-1203", "3.5 V") == pytest.approx(3.5 / 42, rel=0.01)


def test_tmp36_and_joystick(run: Run) -> None:
    for celsius, volts in ((-40, 0.1), (25, 0.75), (125, 1.75)):
        c = build(
            {"PS1": "5 V", "U1": ("tmp36", {"temperature": q(celsius, "degC")}), "R1": "100 kohm"},
            {"5V": "PS1.V+ U1.VS", "OUT": "U1.OUT R1.1", "GND": "PS1.V- U1.GND R1.2"},
        )
        assert last(run(c), "V(OUT)") == pytest.approx(volts, abs=0.01)
    stick = "joystick-ky-023", {"x": 0.25, "y": 1.0, "pressed": True}
    c = build(
        {"PS1": "5 V", "U1": stick, "R1": "10 kohm"},
        {
            "5V": "PS1.V+ U1.+5V R1.1",
            "X": "U1.VRX",
            "Y": "U1.VRY",
            "SW": "U1.SW R1.2",
            "GND": "PS1.V- U1.GND",
        },
    )
    waves = simulate(c, Analysis(kind="op"), build_netlist(c, Analysis(kind="op"), unfinished=True))
    assert [last(waves, f"V({n})") for n in ("X", "Y", "SW")] == pytest.approx([1.25, 5, 0], abs=0.02)


def test_small_switches(run: Run) -> None:
    for part, pressed, released in (("reed-switch-generic", 0, 5), ("tilt-switch-generic", 5, 0)):
        for active, volts in ((True, pressed), (False, released)):
            c = build(
                {"PS1": "5 V", "R1": "10 kohm", "SW1": (part, {"active": active})},
                {"5V": "PS1.V+ R1.1", "OUT": "R1.2 SW1.1", "GND": "PS1.V- SW1.2"},
            )
            assert last(run(c), "V(OUT)") == pytest.approx(volts, abs=0.02)
    c = build(
        {"PS1": "5 V", "R1": "1 kohm", "SW1": ("slide-switch-generic", {"active": True})},
        {"5V": "PS1.V+ SW1.COM", "OUT": "SW1.NO R1.1", "GND": "PS1.V- R1.2"},
    )
    assert last(simulate(c, Analysis(kind="op")), "V(OUT)") == pytest.approx(5, abs=0.01)


def relay(diode: bool, driver: str = "pn2222a", base: str = "1 kohm") -> Circuit:
    parts = {
        "PS1": "5 V",
        "PS2": "12 V",
        "U1": "arduino-uno-r3",
        "R1": base,
        "Q1": driver,
        "K1": "relay-songle-srd-05vdc",
        "R2": "100 ohm",
    }
    nets = {
        "5V": "PS1.V+ K1.A1",
        "12V": "PS2.V+ K1.COM",
        "PIN": "U1.D8 R1.1",
        "BASE": "R1.2 Q1.B",
        "COIL": "K1.A2 Q1.C",
        "LOAD": "K1.NO R2.1",
        "GND": "PS1.V- PS2.V- U1.GND Q1.E R2.2",
    }
    if diode:
        parts["D1"] = "1n4007"
        nets |= {"5V": nets["5V"] + " D1.K", "COIL": nets["COIL"] + " D1.A"}
    return build(parts, nets)


def pulsed(run: Run, c: Circuit) -> Waveforms:
    return run(
        c,
        "100 ms",
        kind="tran",
        max_step=q("0.1 ms"),
        stimuli=[{"ref": "U1", "pin": "D8", "kind": "pulse", "start": q("10 ms"), "stop": q("50 ms")}],
    )


@pytest.mark.parametrize(("driver", "base"), [("pn2222a", "1 kohm"), ("bc547b", "1 kohm")])
def test_relay_switches_after_its_coil(run: Run, driver: str, base: str) -> None:
    waves = pulsed(run, relay(True, driver, base))
    t, load = waves.axis, waves.channels["V(LOAD)"]
    at = lambda s: float(np.interp(s, t, load))  # noqa: E731
    assert at(0.009) < 0.1 and at(0.011) < 0.1 and at(0.025) == pytest.approx(12, abs=0.1)
    assert at(0.051) == pytest.approx(12, abs=0.1) and at(0.09) < 0.1  # it holds a little longer
    assert float(np.interp(0.045, t, waves.channels["I(K1.A1)"])) == pytest.approx(0.0714, rel=0.05)
    assert waves.channels["V(COIL)"].max() < 6.5  # the diode catches the coil's current


def test_a_relay_without_its_diode_fails_a_check(run: Run) -> None:
    c = relay(False)
    waves = pulsed(run, c)
    checks = {k.name: k.passed for k in run_checks(c, waves, Analysis(stop_time=q("100 ms")))}
    assert checks["Q1 voltage"] is False and checks["K1.COM current"] is True


@pytest.mark.parametrize(("level", "closed"), [("low", True), ("high", False)])
def test_relay_module(run: Run, level: str, closed: bool) -> None:
    c = build(
        {"PS1": "5 V", "U1": "arduino-uno-r3", "K1": "relay-module-5v-1ch", "R1": "100 ohm"},
        {
            "5V": "PS1.V+ K1.VCC K1.COM",
            "IN": "U1.D7 K1.IN",
            "OUT": "K1.NO R1.1",
            "GND": "PS1.V- U1.GND K1.GND R1.2",
        },
    )
    waves = run(c, "50 ms", {"U1.D7": level})
    assert last(waves, "V(OUT)") == pytest.approx(5 if closed else 0, abs=0.1)
    assert last(waves, "I(K1.VCC)") == pytest.approx(0.0795 if closed else 0.005, rel=0.05)
    assert abs(last(waves, "I(U1.D7)")) < 0.005


@pytest.mark.parametrize("part", ["2n3906", "bc557b"])
def test_pnp_switches_the_plus_side(run: Run, part: str) -> None:
    c = build(
        {"PS1": "5 V", "U1": "arduino-uno-r3", "R1": "4.7 kohm", "R2": "220 ohm", "Q1": part},
        {
            "5V": "PS1.V+ Q1.E U1.5V",
            "PIN": "U1.D8 R1.1",
            "B": "R1.2 Q1.B",
            "OUT": "Q1.C R2.1",
            "GND": "PS1.V- U1.GND R2.2",
        },
    )
    assert last(run(c, pins={"U1.D8": "low"}), "V(OUT)") > 4.6
    assert last(run(c, pins={"U1.D8": "high"}), "V(OUT)") < 0.01


@pytest.mark.parametrize(
    ("part", "gate", "limit"),
    [
        ("irlb8721", "4.5 V", 0.016),
        ("irlb8721", "10 V", 0.0087),
        ("irfz44n", "10 V", 0.0175),
        ("irf520n", "10 V", 0.27),
    ],
)
def test_more_mosfets(run: Run, part: str, gate: str, limit: float) -> None:
    c = build(
        {"PS1": "1 V", "PS2": gate, "R1": "10 ohm", "Q1": part},
        {"VDD": "PS1.V+ R1.1", "D": "R1.2 Q1.D", "G": "PS2.V+ Q1.G", "GND": "PS1.V- PS2.V- Q1.S"},
    )
    waves = run(c)
    assert last(waves, "V(D)") / last(waves, "I(Q1.D)") == pytest.approx(limit, rel=0.03)


def test_an_irf520_at_5_volts_is_a_bad_switch(run: Run) -> None:
    c = build(
        {"PS1": "12 V", "PS2": "5 V", "R1": "6 ohm", "Q1": "irf520n"},
        {"VDD": "PS1.V+ R1.1", "D": "R1.2 Q1.D", "G": "PS2.V+ Q1.G", "GND": "PS1.V- PS2.V- Q1.S"},
    )
    assert last(run(c), "V(D)") > 8


@pytest.mark.parametrize(
    ("part", "supply", "amps"),
    [
        ("hc-sr04", "VCC", 0.015),
        ("dht22-am2302", "VCC", 0.0015),
        ("dht11-module-generic", "VCC", 0.0025),
        ("ds18b20", "VDD", 0.0015),
        ("ir-receiver-tsop38238", "VS", 0.00045),
        ("lcd-1602-i2c", "VCC", 0.03),
        ("mpu6050-gy-521", "VCC", 0.005),
        ("adafruit-815", "VCC", 0.01),
        ("at24c32", "VCC", 0.003),
        ("sn74hc595n", "VCC", 80e-6),
        ("tm1637-4-digit", "VCC", 0.08),
        ("ws2812b-strip-8", "5V", 0.48),
        ("ws2812b-ring-12", "5V", 0.72),
        ("rotary-encoder-ky-040", "+5V", 5e-6),
    ],
)
def test_module_supply_current(run: Run, part: str, supply: str, amps: float) -> None:
    c = build({"PS1": "5 V", "U1": part}, {"5V": f"PS1.V+ U1.{supply}", "GND": "PS1.V- U1.GND"})
    assert last(run(c), f"I(U1.{supply})") == pytest.approx(amps, rel=0.02)


def test_the_outputs_of_a_shift_register() -> None:
    """The typical voltages of the datasheet at 4.5 V and 6 mA, and an output that turns off."""
    nets = {
        "5V": "PS1.V+ U1.VCC U1.SRCLR R2.1", "GND": "PS1.V- U1.GND U1.OE R1.2 R3.2",
        "A": "U1.QA R1.1", "B": "U1.QB R2.2", "C": "U1.QC R3.1",
    }  # fmt: skip
    c = build(
        {"PS1": "4.5 V", "U1": "sn74hc595n", "R1": "717 ohm", "R2": "717 ohm", "R3": "10 kohm"},
        nets,
    )
    does = [Stimulus(ref="U1", pin="QA", kind="high"), Stimulus(ref="U1", pin="QB", kind="low")]
    waves = simulate(c, Analysis(stop_time=q("1 ms"), stimuli=does))
    assert last(waves, "V(A)") == pytest.approx(4.3, abs=0.01)
    assert last(waves, "V(B)") == pytest.approx(0.2, abs=0.01)  # 0.17 V typical; the larger resistance counts
    assert last(waves, "V(C)") == pytest.approx(0, abs=0.01)
    assert last(waves, "I(U1.VCC)") == pytest.approx(0.006 + 80e-6, rel=0.02)
    assert {x.id for x in controls(c, {}) if x.kind == "pin"} == {"U1.QA", "U1.QB", "U1.QC"}


def test_a_keypad_is_open(run: Run) -> None:
    c = build(
        {"PS1": "5 V", "R1": "1 kohm", "KP1": "keypad-4x4"},
        {"5V": "PS1.V+ R1.1", "ROW": "R1.2 KP1.R1", "GND": "PS1.V-"},
    )
    assert last(run(c), "V(ROW)") == pytest.approx(5, abs=0.001)


# --- Sliders ---


def divider(part: str) -> Circuit:
    return build(
        {"PS1": "5 V", "R1": "10 kohm", "X1": part},
        {"5V": "PS1.V+ R1.1", "OUT": "R1.2 X1.1", "GND": "PS1.V- X1.2"},
    )


def test_sliders_in_a_recorded_run_and_live() -> None:
    for part, name, before, after in (
        ("photoresistor-gl5528", "light", q("10 lx"), q("1000 lx")),
        ("thermistor-ntc-10k", "temperature", q("25 degC"), q("50 degC")),
    ):
        c = divider(part)
        settled = []
        for value in (before, after):
            c.components[2].params = {name: value}
            settled.append(last(simulate(c, Analysis(kind="op")), "V(OUT)"))
        c.components[2].params = {name: before}
        steps = Steps((0.01,), {("X1", name): (before, after)})
        a = Analysis(stop_time=q("20 ms"))
        volts = simulate(c, a, build_netlist(c, a, steps)).channels["V(OUT)"]
        assert [volts[0], volts[-1]] == pytest.approx(settled, abs=0.005)
        with LiveCircuit(c, {("X1", name): before}, []) as live:
            live.step(0.1, live.value_edges(0.05, "X1", name, after))
            assert live.last["V(OUT)"] == pytest.approx(settled[1], abs=0.01)


def test_a_joystick_has_three_controls_that_move_on_their_own() -> None:
    c = build(
        {"PS1": "5 V", "U1": "joystick-ky-023", "R1": "10 kohm"},
        {
            "5V": "PS1.V+ U1.+5V R1.1",
            "X": "U1.VRX",
            "Y": "U1.VRY",
            "SW": "U1.SW R1.2",
            "GND": "PS1.V- U1.GND",
        },
    )
    found = {k.id: k for k in controls(c, {})}
    assert (found["U1.x"].kind, found["U1.pressed"].kind, found["U1.x"].reading) == (
        "slider",
        "button",
        False,
    )
    with LiveCircuit(c, {("U1", "x"): 0.5, ("U1", "y"): 0.5, ("U1", "pressed"): False}, []) as live:
        assert live.changing == {("U1", "x"), ("U1", "y"), ("U1", "pressed")}
        live.step(0.1, live.value_edges(0.05, "U1", "y", 0.9))
        assert [live.last[f"V({n})"] for n in ("X", "Y", "SW")] == pytest.approx([2.5, 4.5, 5], abs=0.03)
        live.step(0.2, live.value_edges(0.15, "U1", "pressed", True))
        assert live.last["V(SW)"] == pytest.approx(0, abs=0.01)
    # Only one of them changes in this run.
    steps, a = Steps((0.01,), {("U1", "pressed"): (False, True)}), Analysis(stop_time=q("20 ms"))
    waves = simulate(c, a, build_netlist(c, a, steps, unfinished=True))
    assert last(waves, "V(SW)") < 0.01 and last(waves, "V(X)") == pytest.approx(2.5, abs=0.01)


def test_a_motion_sensor_holds_its_output() -> None:
    c = build(
        {"PS1": "5 V", "U1": ("pir-hc-sr501", {"hold_time": q("0.5 s")}), "R1": "100 kohm"},
        {"5V": "PS1.V+ U1.VCC", "OUT": "U1.OUT R1.1", "GND": "PS1.V- U1.GND R1.2"},
    )
    steps = Steps((0.1, 0.2), {("U1", "active"): (False, True, False)})
    a = Analysis(stop_time=q("1 s"), max_step=q("1 ms"))
    waves = simulate(c, a, build_netlist(c, a, steps))
    at = lambda s: float(np.interp(s, waves.axis, waves.channels["V(OUT)"]))  # noqa: E731
    assert at(0.05) < 0.05 and at(0.11) == pytest.approx(3.27, abs=0.05)
    assert at(0.65) > 3 and at(0.75) < 0.1  # 0.5 s after the last movement


@pytest.mark.parametrize(("volts", "amps"), [(3, 0.13), (5, 0.19), (6, 0.22), (-6, -0.22)])
def test_a_water_pump_takes_what_its_sellers_say(run: Run, volts: float, amps: float) -> None:
    c = build(
        {"PS1": f"{abs(volts)} V", "M1": "water-pump-mini-3-6v"},
        {"A": f"PS1.V+ M1.{'M1' if volts > 0 else 'M2'}", "GND": f"PS1.V- M1.{'M2' if volts > 0 else 'M1'}"},
    )
    assert last(run(c), "I(M1)") == pytest.approx(amps, rel=0.02)


def test_a_mosfet_module_switches_a_pump(run: Run) -> None:
    """Fully on at 10 V, as in the data sheet of the IRF520, and with a loss at 5 V."""
    for gate, drop in (("0 V", None), ("5 V", 0.31), ("10 V", 0.05)):
        c = build(
            {"PS1": "6 V", "PS2": gate, "Q1": "mosfet-module-irf520", "M1": "water-pump-mini-3-6v"},
            {"6V": "PS1.V+ Q1.VIN", "GND": "PS1.V- PS2.V- Q1.GND", "S": "PS2.V+ Q1.SIG",
             "P": "Q1.V+ M1.M1", "N": "Q1.V- M1.M2"},
        )  # fmt: skip
        waves = run(c)
        if drop is None:
            assert abs(last(waves, "I(M1)")) < 1e-3
        else:
            assert last(waves, "V(N)") == pytest.approx(drop, abs=0.06)
            assert last(waves, "I(M1)") > 0.2


def test_a_soil_sensor_falls_when_it_gets_wet() -> None:
    c = build(
        {"PS1": "5 V", "U1": ("soil-moisture-v1.2", {"moisture": q("0 percent")})},
        {"5V": "PS1.V+ U1.VCC", "A": "U1.AOUT", "GND": "PS1.V- U1.GND"},
    )
    waves = simulate(c, Analysis(kind="op"))
    assert last(waves, "V(A)") == pytest.approx(3.0, abs=0.01)
    assert last(waves, "I(U1.VCC)") == pytest.approx(0.005, rel=0.05)
    assert [k.id for k in controls(c, {}) if k.ref == "U1"] == ["U1.moisture"]
    with LiveCircuit(c, {("U1", "moisture"): q("0 percent")}, []) as live:
        live.step(0.1, live.value_edges(0.05, "U1", "moisture", q("100 percent")))
        assert live.last["V(A)"] == pytest.approx(1.5, abs=0.01)


def line_sensor(supply: str = "5 V", **params: object) -> Circuit:
    return build(
        {"PS1": supply, "U1": ("tcrt5000-module", params)},
        {"5V": "PS1.V+ U1.VCC", "A": "U1.AO", "D": "U1.DO", "GND": "PS1.V- U1.GND"},
    )


@pytest.mark.parametrize("volts", [3.3, 5])
def test_a_line_sensor_sees_black_and_white(run: Run, volts: float) -> None:
    for darkness, reading, high in ((0, 50, False), (100, 930, True), (45, 447, False), (55, 535, True)):
        waves = run(line_sensor(f"{volts} V", darkness=q(darkness, "percent")))
        assert last(waves, "V(A)") / volts * 1023 == pytest.approx(reading, abs=12)
        assert last(waves, "V(D)") == pytest.approx(volts if high else 0, abs=0.05)
        assert last(waves, "I(U1.VCC)") == pytest.approx(0.02, abs=0.0015)


def test_a_line_sensor_has_a_slider_for_the_floor_and_one_for_its_screw() -> None:
    c = line_sensor(darkness=q("40 percent"))
    assert [k.id for k in controls(c, {}) if k.ref == "U1"] == ["U1.darkness", "U1.threshold"]
    start = {("U1", "darkness"): q("40 percent"), ("U1", "threshold"): q("50 percent")}
    with LiveCircuit(c, start, []) as live:
        live.step(0.1, live.value_edges(0.05, "U1", "darkness", q("100 percent")))
        assert [live.last["V(A)"], live.last["V(D)"]] == pytest.approx([4.55, 5], abs=0.05)
        live.step(0.2, live.value_edges(0.15, "U1", "darkness", q("40 percent")))
        assert live.last["V(D)"] < 0.05
        live.step(0.3, live.value_edges(0.25, "U1", "threshold", q("30 percent")))
        assert live.last["V(D)"] == pytest.approx(5, abs=0.05)


def test_controls_of_keys_and_steps() -> None:
    c = build({"KP1": "keypad-4x4", "EN1": "rotary-encoder-ky-040", "E2": "photoresistor-gl5528"}, {})
    found = {k.id: k for k in controls(c, {})}
    assert found["KP1.key"].kind == "keys" and len(found["KP1.key"].keys) == 16
    assert found["EN1.position"].step == 1 and found["E2.light"].logarithmic
    operate(c, {}, "KP1.key", 5)
    assert c.components[0].params["key"] == "5"
    operate(c, {}, "KP1.key", "")
    operate(c, {}, "EN1.position", 3.4)
    assert (c.components[0].params["key"], c.components[1].params["position"]) == ("", 3)
    with pytest.raises(Exception, match="one of these keys"):
        operate(c, {}, "KP1.key", "E")
    operate(c, {}, "E2.light", 500)
    assert c.components[2].params["light"] == Quantity(value=500, unit="lx")
