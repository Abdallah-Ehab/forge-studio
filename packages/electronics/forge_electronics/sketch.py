"""Free editing of a circuit that a person is playing with: wires can be joined and cut anywhere, and what
isn't finished yet can still be simulated."""

import re
from collections.abc import Sequence
from itertools import chain, count

from forge_core.errors import NotFound, ValidationFailed
from forge_core.schemas import Circuit, ComponentInstance, Net, PinRef, PowerRail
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


def _changed_values(old: ComponentInstance, new: ComponentInstance) -> list[str]:
    part = get_part(new.component_id)
    out = [f"{new.ref}: value {old.value} → {new.value}"] if old.value != new.value else []
    for name in dict.fromkeys([*old.params, *new.params]):
        before, after = (c.params.get(name, part.params.get(name)) for c in (old, new))
        if before != after:
            out.append(f"{new.ref}: {name.replace('_', ' ')} {before} → {after}")
    return out


def differences(old: Circuit, new: Circuit) -> list[str]:
    """What has to change in `old` to get `new`, in words. Empty if they are the same."""
    was, now = {c.ref: c for c in old.components}, {c.ref: c for c in new.components}
    out: list[str] = []
    for c in new.components:
        before = was.get(c.ref)
        what = get_part(c.component_id).name + (f", {c.value}" if c.value is not None else "")
        if before is None:
            out.append(f"Added {c.ref}: {what}")
        elif before.component_id != c.component_id:
            out.append(f"{c.ref} is now a different part: {what}")
        else:
            out += _changed_values(before, c)
    out += [f"Removed {c.ref}: {get_part(c.component_id).name}" for c in old.components if c.ref not in now]

    def pins(net: Net) -> list[str]:
        return [f"{p.ref}.{p.pin}" for p in net.pins]

    old_nets, names = {n.name: n for n in old.nets}, {n.name for n in new.nets}
    gone = {n.name: n for n in old.nets if n.name not in names}
    for net in new.nets:
        before = old_nets.get(net.name)
        if before is None:
            before = next((n for n in gone.values() if set(pins(n)) == set(pins(net))), None)
            if before is None:
                out.append(f"New wire {net.name}: {', '.join(pins(net))}")
                continue
            del gone[before.name]
            out.append(f"Wire {before.name} is now {net.name}")
        joined = [p for p in pins(net) if p not in pins(before)]
        left = [f"{p.ref}.{p.pin}" for p in before.pins if p not in net.pins and p.ref in now]
        if joined:
            out.append(f"Connected to {net.name}: {', '.join(joined)}")
        if left:
            out.append(f"Disconnected from {net.name}: {', '.join(left)}")
        if before.kind != net.kind:
            out.append(f"Wire {net.name} is now {net.kind}")
    # A wire that went with its parts has been told already.
    out += [f"Wire {n.name} is gone" for n in gone.values() if any(p.ref in now for p in n.pins)]
    moved = [c.ref for c in new.components if c.ref in was and c.position != was[c.ref].position]
    if moved:
        out.append(f"Moved on the drawing: {', '.join(moved)}")
    if not out and old.design_hash() != new.design_hash():
        out.append("The supply rails are different")
    return out


__all__ = ["cut", "differences", "ground", "join", "runnable"]
