"""Free editing of a circuit that a person is playing with: wires can be joined and cut anywhere, and what
isn't finished yet can still be simulated."""

import re
from collections.abc import Sequence
from itertools import chain, count

from forge_core.errors import NotFound, ValidationFailed
from forge_core.schemas import Circuit, Net, PinRef, PowerRail
from forge_parts import get_part

from forge_electronics.circuit import connect, disconnect, find_component, find_net, net_of, remove_component

_RANK = {"signal": 0, "power": 1, "ground": 2}


def _kinds(circuit: Circuit, pins: Sequence[PinRef]) -> set[str]:
    kinds = {(c.ref, p.id): p.kind for c in circuit.components for p in c.pins}
    return {kinds[p.ref, p.pin] for p in pins}


def _new_net(circuit: Circuit, pins: Sequence[PinRef]) -> Net:
    """A net with a free name. The first one with a ground pin becomes the circuit's ground."""
    kinds, used = _kinds(circuit, pins), {n.name.lower() for n in circuit.nets}
    if "ground" in kinds and "power_out" not in kinds and all(n.kind != "ground" for n in circuit.nets):
        name, kind = "GND", "ground"
    else:
        name, kind = "N1", "power" if "power_out" in kinds else "signal"
    number = 1
    while name.lower() in used:
        number += 1
        name = f"N{number}"
    return connect(circuit, name, pins, kind)


def join(circuit: Circuit, a: PinRef, b: PinRef) -> Net:
    """Run a wire between two pins. If both are on nets already, these become one."""
    if a == b:
        raise ValidationFailed("a wire needs two different pins")
    for pin in (a, b):
        if all(p.id != pin.pin for p in find_component(circuit, pin.ref).pins):
            raise NotFound(f"{pin.ref} has no pin {pin.pin!r}")
    one, two = net_of(circuit, a.ref, a.pin), net_of(circuit, b.ref, b.pin)
    if one is None and two is None:
        return _new_net(circuit, [a, b])
    if one is None or two is None:
        net = one or two
        assert net is not None
        return connect(circuit, net.name, [a, b])
    if one is two:
        return one

    def standing(net: Net) -> tuple[int, bool, bool]:
        """Ground and power names win, then the net with a supply on it, then a name someone chose."""
        named = re.fullmatch(r"N\d+", net.name) is None
        return _RANK[net.kind], "power_out" in _kinds(circuit, net.pins), named

    keep, gone = (one, two) if standing(one) >= standing(two) else (two, one)
    rails: list[PowerRail] = [r for r in circuit.rails if r.net != gone.name]
    circuit.nets.remove(gone)
    circuit.rails = rails
    return connect(circuit, keep.name, gone.pins)


def ground(circuit: Circuit, pin: PinRef) -> Net:
    """Put a ground symbol on a pin, with everything wired to it. All ground symbols are connected."""
    if all(p.id != pin.pin for p in find_component(circuit, pin.ref).pins):
        raise NotFound(f"{pin.ref} has no pin {pin.pin!r}")
    common = next((n for n in circuit.nets if n.kind == "ground"), None)
    own = net_of(circuit, pin.ref, pin.pin)
    if common is None:
        used = {n.name.lower() for n in circuit.nets if n is not own}
        name = next(n for n in chain(["GND"], (f"GND{i}" for i in count(2))) if n.lower() not in used)
        if own is None:
            return connect(circuit, name, [pin], "ground")
        circuit.rails = [r for r in circuit.rails if r.net != own.name]
        own.name, own.kind, own.route = name, "ground", []
        return own
    if own is None:
        return connect(circuit, common.name, [pin])
    return join(circuit, common.pins[0], pin) if own is not common else own


def cut(circuit: Circuit, net_name: str, pins: Sequence[PinRef]) -> None:
    """Cut a wire: `pins` lose their connection to the rest of the net, but stay connected to each other."""
    net = find_net(circuit, net_name)
    if net is None:
        raise NotFound(f"no net {net_name!r}", {"nets": [n.name for n in circuit.nets]})
    if unknown := [f"{p.ref}.{p.pin}" for p in pins if p not in net.pins]:
        raise ValidationFailed(f"{', '.join(unknown)} isn't on net {net_name!r}")
    away = list(pins)
    rest = [p for p in net.pins if p not in away]
    if away and net.kind == "ground":  # each pin has its own ground symbol, so one alone is fine
        disconnect(circuit, away)
        if rest and len(away) > 1:
            _new_net(circuit, away)
        return
    if not away or not rest:
        raise ValidationFailed("a cut needs pins on both sides")
    # The name stays with the side that feeds the net, or else with the larger one.
    feeds = [bool(_kinds(circuit, side) & {"power_out"}) for side in (rest, away)]
    if feeds == [False, True] or (feeds[0] == feeds[1] and len(away) > len(rest)):
        rest, away = away, rest
    disconnect(circuit, away)
    if len(rest) == 1:  # a wire that ends nowhere is no wire
        disconnect(circuit, rest)
    if len(away) > 1:
        _new_net(circuit, away)


def runnable(circuit: Circuit) -> tuple[Circuit, list[str]]:
    """A copy with only what can be simulated, and in words what was left out or assumed."""
    out, notes = circuit.model_copy(deep=True), list[str]()
    on_net = {p.ref for n in out.nets for p in n.pins}
    for instance in list(out.components):
        part = get_part(instance.component_id)
        if instance.ref not in on_net:
            remove_component(out, instance.ref)
            notes.append(f"{instance.ref} isn't connected to anything.")
        elif part.spice is None and part.category != "connector":
            remove_component(out, instance.ref)
            notes.append(f"{instance.ref} is left out, because {part.name} has no simulation model.")
    if out.nets and all(n.kind != "ground" for n in out.nets):
        reference = max(out.nets, key=lambda n: ("ground" in _kinds(out, n.pins), len(n.pins)))
        reference.kind = "ground"
        out.rails = [r for r in out.rails if r.net != reference.name]
        notes.append(
            f"There is no ground, so voltages are measured from {reference.name}. "
            "Add one from the parts list."
        )
    return out, notes


__all__ = ["cut", "ground", "join", "runnable"]
