"""How long a battery lasts.

A battery never gives all that is printed on it. How much it gives depends on the current, and on the voltage
at which the device stops. So the result is a range where the maker's data sheet has both, and otherwise only
an upper limit.

Sources, read off the charts to two digits, all at 21 C and for new batteries:
- 9 V: Energizer 522, https://data.energizer.com/pdfs/522.pdf (capacity to 4.8 V; radio and toy tests)
- AA: Energizer E91, https://courses.egr.uh.edu/ECE/ECE2100/Archive/Spring%202024%20Honors/E91.pdf (capacity,
  and hours to 1.2 V and 0.8 V), https://data.energizer.com/pdfs/alkaline_appman.pdf (loss, cold)
- CR2032: Energizer CR2032 data sheet, https://conrad.ba/download/668, and
  https://data.energizer.com/wp-content/uploads/2026/05/Lithium-Coin-app-manual-0526.pdf (currents, loss)
- 18650: Samsung INR18650-25R, https://www.powerstream.com/p/INR18650-25R-datasheet.pdf, and for its loss
  https://batteryuniversity.com/article/bu-802b-what-does-elevated-self-discharge-do
"""

import itertools
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Annotated, Self

from forge_core.errors import ValidationFailed
from forge_core.schemas import Id, Model
from forge_core.units import Current, Duration, Quantity, Voltage, q
from pydantic import Field, model_validator

from forge_physics.derivation import CalcResult, Derivation
from forge_physics.engcalc import CIRCUITS, Charge, Fraction

HOURS_PER_YEAR = 8766
_LEAST_A = 1e-7

Curve = tuple[tuple[float, float], ...]
"""Steady current in mA, and the mAh that one battery then gives."""


@dataclass(frozen=True)
class Battery:
    source: str
    empty: Curve
    empty_v: float
    """The voltage at which the maker calls it empty."""
    early: Curve | None = None
    early_v: float = 0.0
    """What it gives to a device that stops at this higher voltage already."""
    guessed_from: float | None = None
    """From this current on, the maker has no curve for that, so `early` goes on from the last one, in mA."""
    loss: tuple[float, float] = (0.0, 0.0)
    """Share that is lost in a year without any use, at least and at most."""
    loss_note: str = ""
    shelf_years: float | None = None
    tested_ma: float | None = None
    """The strongest current in the maker's tests."""
    cold: str = "Cold makes it give less."


def _aa(cells: int) -> Battery:
    return Battery(
        source="Energizer's data sheet of the E91 cell",
        empty=((25, 3000), (100, 2500), (250, 1700), (500, 1300), (1000, 970), (2000, 830)),
        empty_v=0.8 * cells,
        early=((10, 2200), (30, 2100), (100, 1700), (200, 1150), (300, 870), (450, 550)),
        early_v=1.2 * cells,
        loss=(0.03, 0.03),
        loss_note="It loses about 3 % a year by itself.",
        shelf_years=10,
        tested_ma=2000,
        cold="At 0 °C it gives almost as much to small loads, but less than half at 250 mA.",
    )


BATTERIES: dict[str, Battery] = {
    "battery-9v-block": Battery(
        source="Energizer's data sheet of the 522 battery",
        empty=((10, 600), (25, 560), (50, 440)),
        empty_v=4.8,
        # Added up from the voltage curves of the radio and toy tests, with 620 and 270 ohm for some hours a
        # day. There is none for 50 mA, so the last one assumes the same share as before it, 73 %.
        early=((12.7, 480), (28.4, 400), (50, 320)),
        early_v=7.0,
        guessed_from=28.4,
        loss_note="How much it loses by itself isn't in its data sheet, only that it keeps for 5 years.",
        shelf_years=5,
        tested_ma=50,
    ),
    "battery-2xaa": _aa(2),
    "battery-3xaa": _aa(3),
    "battery-4xaa": _aa(4),
    "battery-cr2032": Battery(
        source="Energizer's data sheet and handbook of the CR2032",
        empty=((0.19, 240), (0.5, 235), (1, 225), (1.5, 220), (2, 205), (2.5, 175), (3, 145)),
        empty_v=2.0,
        early=((0.5, 215), (1, 205), (1.5, 185), (2, 155), (2.5, 125), (3, 98)),
        early_v=2.6,
        loss=(0.01, 0.01),
        loss_note="It loses about 1 % a year by itself.",
        shelf_years=10,
        tested_ma=30,
    ),
    "battery-18650-samsung-25r": Battery(
        source="Samsung's data sheet of the INR18650-25R",
        empty=((500, 2500), (10_000, 2450)),
        empty_v=2.5,
        loss=(0.12, 0.60),
        loss_note="It loses 1 to 2 % a month by itself, and its protection circuit can take 3 % more.",
        cold="At 0 °C it gives about 8 % less.",
    ),
}


def capacity_at(curve: Curve, current: float) -> float | None:
    """In mAh, for mA, on straight lines between the points. A weaker current than the first gives no more
    than that one, to be careful. None beyond the last, where nobody has measured."""
    if current <= curve[0][0]:
        return curve[0][1]
    for (a, high), (b, low) in itertools.pairwise(curve):
        if current <= b:
            return high + (low - high) * (current - a) / (b - a)
    return None


class BatteryPhase(Model):
    name: Annotated[str, Field(min_length=1, max_length=60)] = "always"
    current: Current = Field(description="Average during this phase")
    heavy_current: Current | None = Field(
        default=None, description="Where the current varies: its average weighted by the current itself"
    )
    peak_current: Current | None = None
    duration: Duration | None = Field(default=None, description="Length of the phase in each round")
    share: Fraction | None = Field(default=None, description="Share of the time, instead of `duration`")


class BatteryLifeIn(Model):
    battery_id: Id | None = Field(default=None, description="One of BATTERIES")
    capacity: Charge | None = Field(default=None, description="As printed, for any other battery")
    parallel: Annotated[int, Field(ge=1, le=100)] = 1
    phases: Annotated[list[BatteryPhase], Field(min_length=1, max_length=20)]
    stops_below: Voltage | None = Field(default=None, description="Battery voltage that the device needs")
    max_current: Current | None = Field(default=None, description="Limit of one battery")

    @model_validator(mode="after")
    def _complete(self) -> Self:
        if (self.battery_id is None) == (self.capacity is None):
            raise ValueError("give either a battery or a capacity")
        if self.battery_id is not None and self.battery_id not in BATTERIES:
            raise ValueError(f"no data for {self.battery_id!r}")
        return self


class PhaseCost(Model):
    name: str
    current: Quantity
    share_of_time: float
    share_of_charge: float
    longest_if_halved: Quantity = Field(description="Upper limit of the life with half the current here")


class BatteryLife(Model):
    shortest: Quantity | None = Field(description="Null if nothing is known but the upper limit")
    longest: Quantity
    phases: list[PhaseCost]
    keeps_no_longer: bool = Field(description="The battery's shelf life is the limit, not the device")
    warnings: list[str]
    result: CalcResult


def _shares(phases: list[BatteryPhase]) -> list[float]:
    if len(phases) == 1 and phases[0].duration is None and phases[0].share is None:
        return [1.0]
    if all(p.duration is not None and p.share is None for p in phases):
        times = [p.duration.m_as("s") for p in phases if p.duration]
        if min(times) <= 0:
            raise ValidationFailed("every phase must last longer than nothing")
        return [t / sum(times) for t in times]
    if all(p.share is not None and p.duration is None for p in phases):
        shares = [p.share or 0.0 for p in phases]
        if abs(sum(shares) - 1) > 0.005:
            raise ValidationFailed(f"the shares of all phases must add up to 1, not {sum(shares):.3g}")
        return [s / sum(shares) for s in shares]
    raise ValidationFailed("give every phase a duration, or every phase a share of the time")


@dataclass(frozen=True)
class _Usable:
    most: float
    least: float | None
    """mAh of one battery."""
    beyond: bool = False
    """Stronger than in any test, so that even `most` is too much."""


def _usable(inp: BatteryLifeIn, average: float, heavy: float) -> _Usable:
    """In mAh, for the average current, and at least for the heavy one, both in mA per battery."""
    if inp.battery_id is None:
        assert inp.capacity is not None
        return _Usable(inp.capacity.m_as("mA*h"), None)
    b = BATTERIES[inp.battery_id]
    needs = inp.stops_below.m_as("V") if inp.stops_below else None
    best, worst = b.empty, b.early
    if needs is not None and needs <= b.empty_v:
        worst = b.empty
    elif needs is not None and b.early and needs >= b.early_v:
        best = b.early
        if needs > b.early_v * 1.02:
            worst = None  # it stops before any voltage that was tested
    most = capacity_at(best, average)
    least = capacity_at(worst, heavy) if worst else None
    return _Usable(best[-1][1] if most is None else most, least, most is None)


def _hours(inp: BatteryLifeIn, currents: Sequence[float], heavies: Sequence[float], shares: Sequence[float]):
    """The upper and lower limit, and whether the shelf life is the limit. Currents in mA."""
    average = sum(i * s for i, s in zip(currents, shares, strict=True))
    heavy = sum(i * h * s for i, h, s in zip(currents, heavies, shares, strict=True)) / average
    usable = _usable(inp, average / inp.parallel, heavy / inp.parallel)
    b = BATTERIES.get(inp.battery_id or "")
    slow, fast = b.loss if b else (0.0, 0.0)
    shelf = b.shelf_years * HOURS_PER_YEAR if b and b.shelf_years else float("inf")

    def last(charge: float, loss: float) -> float:
        charge *= inp.parallel
        return charge / (average + charge * loss / HOURS_PER_YEAR)

    longest = last(usable.most, slow)
    shortest = None if usable.least is None else min(last(usable.least, fast), shelf)
    return min(longest, shelf), shortest, longest > shelf, usable


def _limits(b: Battery, needs: float | None, both: bool) -> str:
    """What the two ends of the range mean."""
    early = b.early is not None and needs is not None and needs >= b.early_v
    if both and needs is None:
        return (
            f"The long time is for a device that works until the battery is down to {b.empty_v:g} V, the "
            f"short one for a device that stops at {b.early_v:g} V."
        )
    if both and not early and needs is not None and needs > b.empty_v:
        return (
            f"The long time is for use down to {b.empty_v:g} V, the short one down to {b.early_v:g} V. The "
            "device stops somewhere between."
        )
    if both:
        return "The short time counts strong currents fully, the long one only their average."
    if early and needs is not None and needs > b.early_v * 1.02:
        return f"This is an upper limit, for use down to {b.early_v:g} V. The device stops earlier."
    if b.early is None:
        return f"This is an upper limit, for use down to {b.empty_v:g} V. Many devices stop earlier."
    return "This is an upper limit, because the current is stronger than in the maker's tests."


def battery_life(inp: BatteryLifeIn) -> BatteryLife:
    """The life of a battery with a device that does the same few things over and over."""
    if any(p.current.value < 0 for p in inp.phases):
        raise ValidationFailed("a current can't be negative")
    if inp.capacity and inp.capacity.value <= 0:
        raise ValidationFailed("capacity must be positive")
    shares = _shares(inp.phases)
    currents = [p.current.m_as("mA") for p in inp.phases]
    heavies = [max(p.heavy_current or p.current, p.current, key=lambda i: i.m_as("mA")).m_as("mA")
               for p in inp.phases]  # fmt: skip
    peak = max((p.peak_current or p.current).m_as("mA") for p in inp.phases)
    if sum(i * s for i, s in zip(currents, shares, strict=True)) < _LEAST_A * 1000:
        raise ValidationFailed("nothing draws current from the battery, so it isn't used up")
    longest, shortest, keeps, usable = _hours(inp, currents, heavies, shares)
    b = BATTERIES.get(inp.battery_id or "")

    d = Derivation(n=inp.parallel, C=q(usable.most, "mA*h"))
    if usable.least is not None:
        d.values["C_low"] = q(usable.least, "mA*h")
    for k, (i, s) in enumerate(zip(currents, shares, strict=True), 1):
        d.values |= {f"I{k}": q(i, "mA"), f"s{k}": s}
    d.step("I", "Average current", " + ".join(f"I{k} * s{k}" for k in range(1, len(shares) + 1)), "mA")
    d.values["day"] = q("24 h")
    d.step("Q", "Charge used in a day", "I * day", "mA*h")
    losses = b.loss if b else (0.0, 0.0)
    d.values |= {"year": q(HOURS_PER_YEAR, "h"), "l": losses[0], "l_high": losses[1]}
    d.step("t", "Longest life", "n * C / (I + n * C * l / year)", "h", CIRCUITS)
    if usable.least is not None:
        d.step("t_low", "Shortest life", "n * C_low / (I + n * C_low * l_high / year)", "h", CIRCUITS)
    if keeps:
        assert b and b.shelf_years
        d.values |= {"t_all": d.values["t"], "t_shelf": q(b.shelf_years * HOURS_PER_YEAR, "h")}
        d.step("t", "Longest life, with the shelf life", "min(t_all, t_shelf)", "h", b.source)
        if usable.least is not None:
            d.values["t_all_low"] = d.values["t_low"]
            d.step("t_low", "Shortest life, with the shelf life", "min(t_all_low, t_shelf)", "h", b.source)
    d.values["I_peak"] = q(peak, "mA")

    warnings: list[str] = []
    if inp.max_current:
        limit = Quantity(value=inp.max_current.m_as("mA") * inp.parallel, unit="mA")
        fine = peak <= limit.value
        d.check("peak current", limit, q(peak, "mA"), fine)
        if not fine:
            warnings.append(f"The peak of {milliamps(peak)} is more than the battery may give: "
                            f"{milliamps(limit.value)}.")  # fmt: skip
    if usable.beyond:
        warnings.append("This current is stronger than in the maker's tests, so expect less.")
    elif b and b.tested_ma and peak > b.tested_ma * inp.parallel:
        warnings.append(
            f"The peak of {milliamps(peak)} is more than in any of the maker's tests, which end at "
            f"{milliamps(b.tested_ma * inp.parallel)}. The battery may be too weak for it."
        )

    if b:
        d.assume(f"What the battery can give comes from {b.source}, for a new one at 21 °C.")
        d.assume(_limits(b, inp.stops_below.m_as("V") if inp.stops_below else None, shortest is not None))
        average = sum(i * s for i, s in zip(currents, shares, strict=True)) / inp.parallel
        needs = inp.stops_below.m_as("V") if inp.stops_below else 0.0
        if b.guessed_from and average > b.guessed_from and needs > b.empty_v:
            d.assume(
                f"For a device that needs {needs:g} V, the maker shows nothing above {b.guessed_from:g} mA. "
                "What the battery gives there is estimated from the weaker currents."
            )
        d.assume(b.loss_note)
        d.assume(b.cold)
    else:
        d.assume(
            "This is an upper limit: it uses everything that is printed on the battery. Strong "
            "currents, cold, age and a device that stops early all leave less."
        )
    d.assume("The current stays the same while the battery gets weaker.")
    if inp.parallel > 1:
        d.assume("The batteries side by side are equally full and share the current evenly.")

    total = sum(i * s for i, s in zip(currents, shares, strict=True))
    phases: list[PhaseCost] = []
    for k, p in enumerate(inp.phases):
        less = [i / 2 if n == k else i for n, i in enumerate(currents)]
        milder = [h / 2 if n == k else h for n, h in enumerate(heavies)]
        phases.append(
            PhaseCost(
                name=p.name,
                current=q(currents[k], "mA"),
                share_of_time=shares[k],
                share_of_charge=currents[k] * shares[k] / total,
                longest_if_halved=q(_hours(inp, less, milder, shares)[0], "h"),
            )
        )
    outputs = {"average_current": "I", "peak_current": "I_peak", "charge_per_day": "Q", "longest_life": "t"}
    if shortest is not None:
        outputs["shortest_life"] = "t_low"
    return BatteryLife(
        shortest=None if shortest is None else q(shortest, "h"),
        longest=q(longest, "h"),
        phases=phases,
        keeps_no_longer=keeps,
        warnings=warnings,
        result=d.result(**outputs),
    )


# --- In words -------------------------------------------------------------------------------------

_UNITS = ((HOURS_PER_YEAR, "year"), (HOURS_PER_YEAR / 12, "month"), (24, "day"), (1, "hour"))


def _rounded(value: float) -> str:
    if value >= 10:
        return f"{float(f'{value:.2g}'):.0f}"
    return f"{value:.0f}" if value >= 3 else f"{value:.1f}".removesuffix(".0")


def _in_words(hours: float) -> tuple[str, str]:
    """Days from two days on, and so on, so that no number is very small."""
    size, name = next(((s, n) for s, n in _UNITS if hours >= (2 * s if s > 1 else s)), (1 / 60, "minute"))
    number = _rounded(hours / size)
    return number, name if number == "1" else f"{name}s"


def life_in_words(shortest: float | None, longest: float) -> str:
    """Hours as people say them. No more digits than anybody could promise."""
    number, unit = _in_words(longest)
    if shortest is None:
        return f"Up to {number} {unit}"
    low, low_unit = _in_words(shortest)
    if (low, low_unit) == (number, unit):
        return f"About {number} {unit}"
    if low_unit.rstrip("s") == unit.rstrip("s"):
        return f"About {low} to {number} {unit}"
    return f"About {low} {low_unit} to {number} {unit}"


def milliamps(value: float) -> str:
    """A current in mA, as people write it."""
    if value >= 1000:
        return f"{value / 1000:.3g} A"
    return f"{value:.3g} mA" if value >= 0.1 else f"{value * 1000:.3g} µA"
