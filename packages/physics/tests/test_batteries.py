import pytest
from forge_core.errors import ValidationFailed
from forge_core.units import Quantity, q
from forge_physics.batteries import (
    BatteryLife,
    BatteryLifeIn,
    BatteryPhase,
    battery_life,
    capacity_at,
    life_in_words,
)


def phase(name: str, current: str, seconds: float) -> BatteryPhase:
    return BatteryPhase(name=name, current=q(current), duration=q(seconds, "s"))


def value(out: BatteryLife, name: str, unit: str) -> float:
    found = out.result.outputs[name]
    assert isinstance(found, Quantity)
    return found.m_as(unit)


def test_awake_and_asleep_with_a_printed_capacity():
    # (2 s * 45 mA + 58 s * 6 mA) / 60 s = 438 / 60 = 7.3 mA. 1000 mAh / 7.3 mA = 137 h.
    phases = [phase("awake", "45 mA", 2), phase("asleep", "6 mA", 58)]
    out = battery_life(BatteryLifeIn(capacity=q("1000 mA*h"), phases=phases))
    assert value(out, "average_current", "mA") == pytest.approx(7.3)
    assert value(out, "charge_per_day", "mA*h") == pytest.approx(7.3 * 24)
    assert out.shortest is None and out.longest.m_as("h") == pytest.approx(1000 / 7.3)
    assert [p.share_of_charge for p in out.phases] == pytest.approx([90 / 438, 348 / 438])
    # Half as much while asleep: (90 + 174) / 60 = 4.4 mA.
    assert out.phases[1].longest_if_halved.m_as("h") == pytest.approx(1000 / 4.4)
    assert "upper limit" in out.result.assumptions[0]


def test_two_side_by_side_last_twice_as_long():
    one = BatteryLifeIn(capacity=q("500 mA*h"), phases=[BatteryPhase(current=q("10 mA"))])
    assert battery_life(one).longest.m_as("h") == pytest.approx(50)
    assert battery_life(one.model_copy(update={"parallel": 2})).longest.m_as("h") == pytest.approx(100)


def test_strong_currents_get_less_out_of_aa_cells():
    # At 100 mA: 2500 mAh down to 0.8 V a cell, 1700 mAh down to 1.2 V, and 3 % lost in a year of 8766 h.
    def life(current: str, **more: object):
        phases = [BatteryPhase(current=q(current))]
        return battery_life(BatteryLifeIn.model_validate(
            {"battery_id": "battery-4xaa", "phases": phases, **more}
        ))  # fmt: skip

    out = life("100 mA")
    assert out.shortest and out.shortest.m_as("h") == pytest.approx(1700 / (100 + 1700 * 0.03 / 8766))
    assert out.longest.m_as("h") == pytest.approx(2500 / (100 + 2500 * 0.03 / 8766))
    # Halfway between 1700 mAh at 250 mA and 1300 mAh at 500 mA. 375 mA for a device that needs only 3 V.
    out = life("375 mA", stops_below=q("3 V"))
    assert out.shortest and out.shortest.m_as("h") == pytest.approx(4, rel=0.001) == out.longest.m_as("h")
    # One that needs 5 V stops earlier than any test, so there is only an upper limit.
    out = life("100 mA", stops_below=q("5 V"))
    assert out.shortest is None and out.longest.m_as("h") == pytest.approx(17, rel=0.001)


def test_stronger_than_tested_is_only_an_upper_limit():
    out = battery_life(
        BatteryLifeIn(battery_id="battery-9v-block", phases=[BatteryPhase(current=q("88 mA"))])
    )
    assert out.shortest is None and out.longest.m_as("h") == pytest.approx(440 / 88)
    assert any("stronger than in the maker's tests" in w for w in out.warnings)
    assert capacity_at(((10, 600), (50, 440)), 51) is None


def test_a_9_v_battery_for_an_arduino_stops_at_7_v():
    # 40 mA lies between 400 mAh at 28.4 mA and 320 mAh at 50 mA: 400 - 80 * 11.6 / 21.6 = 357 mAh.
    given = BatteryLifeIn(
        battery_id="battery-9v-block", phases=[BatteryPhase(current=q("40 mA"))], stops_below=q("7 V")
    )
    out = battery_life(given)
    assert out.longest.m_as("h") == pytest.approx(357.04 / 40, abs=1e-3)
    assert any("estimated" in a for a in out.result.assumptions)
    weaker = given.model_copy(update={"phases": [BatteryPhase(current=q("20 mA"))]})
    assert not any("estimated" in a for a in battery_life(weaker).result.assumptions)


def test_the_peak_is_compared_with_the_limit():
    phases = [BatteryPhase(current=q("1 A"), peak_current=q("25 A"))]
    given = BatteryLifeIn(battery_id="battery-18650-samsung-25r", phases=phases, max_current=q("20 A"))
    out = battery_life(given)
    assert not out.result.checks[0].passed and "25 A" in out.warnings[0] and "20 A" in out.warnings[0]


def test_a_clock_outlives_its_battery():
    # 240 mAh / 1 uA would be 27 years, but the cell keeps for 10.
    out = battery_life(BatteryLifeIn(battery_id="battery-cr2032", phases=[BatteryPhase(current=q("1 uA"))]))
    assert out.keeps_no_longer and out.longest.m_as("h") == pytest.approx(87660)
    assert value(out, "longest_life", "h") == pytest.approx(87660)


def test_impossible_questions_are_refused():
    def ask(*phases: BatteryPhase) -> None:
        battery_life(BatteryLifeIn(capacity=q("1 A*h"), phases=list(phases)))

    with pytest.raises(ValidationFailed, match="add up to 1"):
        ask(BatteryPhase(current=q("1 mA"), share=0.5), BatteryPhase(current=q("2 mA"), share=0.2))
    with pytest.raises(ValidationFailed, match="every phase"):
        ask(phase("a", "1 mA", 1), BatteryPhase(current=q("2 mA"), share=0.2))
    with pytest.raises(ValidationFailed, match="nothing draws"):
        ask(BatteryPhase(current=q("0 mA")))


@pytest.mark.parametrize(
    ("low", "high", "text"),
    [(None, 137, "Up to 6 days"), (8.6, 8.8, "About 9 hours"), (5.1, 9.2, "About 5 to 9 hours"),
     (30, 52, "About 30 hours to 2.2 days"), (None, 0.5, "Up to 30 minutes"), (None, 1, "Up to 1 hour"),
     (2000, 87660, "About 2.7 months to 10 years")],
)  # fmt: skip
def test_the_life_in_words(low: float | None, high: float, text: str):
    assert life_in_words(low, high) == text
