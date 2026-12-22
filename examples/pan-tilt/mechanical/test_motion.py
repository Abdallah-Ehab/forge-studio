"""A motor that is too small, its fix, and the evidence for gate G4, through tools only."""

import base64
import json
import threading
from typing import Any, Literal

import design
import numpy as np
import pytest
from forge_core.errors import Cancelled, ValidationFailed
from forge_core.schemas import Actuator, Circuit, ComponentInstance, PinRef, Requirement, SimRun, Stage
from forge_core.units import Quantity, q
from forge_electronics.circuit import add_component, connect
from forge_electronics.reference import pan_tilt as pan_tilt_circuit
from forge_parts import get_part
from forge_physics.motors import motor_curve
from forge_tools import ToolContext, call_tool
from forge_tools.physics import check_g4_evidence, stepper_problem

OPTIONS = [{"id": "a", "title": "A"}]


def failed(out) -> set[str]:
    return {c["name"] for c in out["run"]["checks"] if not c["passed"]}


def request_g4(call, *run_ids: str):
    proposal = call("proposal_create", title="Final", options=OPTIONS, evidence_run_ids=list(run_ids))
    return call("workflow_request_approval", proposal_id=proposal["proposal"]["id"])


def problems(call, *run_ids: str) -> str:
    with pytest.raises(ValidationFailed) as info:
        request_g4(call, *run_ids)
    return " | ".join(info.value.details["problems"])


Comparator = Literal["eq", "ge", "le"]
WANTED: list[tuple[str, str, str, Comparator]] = [
    ("pan-speed", "Pan at 60 deg/s or faster", "60 deg/s", "ge"),
    ("tilt-speed", "Tilt at 60 deg/s or faster", "60 deg/s", "ge"),
    ("pan-range", "Pan by +/-90 deg", "180 deg", "ge"),
    ("tilt-up", "Tilt up to 45 deg", "45 deg", "ge"),
    ("tilt-down", "Tilt down to -45 deg", "-45 deg", "le"),
    ("payload", "Carry a 300 g camera", "300 g", "ge"),
]
# What the user asked for, and how the sweep proves it.
REQUIREMENTS = [
    Requirement(
        id=id, text=text, category="performance", target=q(target), comparator=comparator, tags=["motion"]
    )
    for id, text, target, comparator in WANTED
]
MEASUREMENTS = [
    {"requirement_id": "pan-speed", "quantity": "speed", "joint_id": "pan"},
    {"requirement_id": "tilt-speed", "quantity": "speed", "joint_id": "tilt"},
    {"requirement_id": "pan-range", "quantity": "travel", "joint_id": "pan"},
    {"requirement_id": "tilt-up", "quantity": "highest_position", "joint_id": "tilt"},
    {"requirement_id": "tilt-down", "quantity": "lowest_position", "joint_id": "tilt"},
    {"requirement_id": "payload", "quantity": "payload", "instance_id": "camera"},
]


def test_stall_fix_and_g4(pan_tilt):
    call, store = pan_tilt
    store.save_requirements(REQUIREMENTS)
    design.set_pan_motor(call)

    # 1. On 5 V the small gearmotor has 0.070 N*m, and tilting the 300 g camera back up takes 0.089.
    design.set_tilt_motor(call, design.UNDERSIZED)
    stalled = call("mjsim_run_scenario", scenario=design.SWEEP, measurements=MEASUREMENTS)
    assert stalled["run"]["verdict"] == "fail"
    assert "tilt: no stall" in failed(stalled)
    # It did tilt fast enough on the way to +45 deg. That is measured, but a failed run is no evidence.
    assert "tilt-down: lowest_position of tilt" in failed(stalled)
    assert [(m["kind"], m["ref"]) for m in stalled["run"]["markers"]] == [("stall", "tilt_motor")]
    assert not any(name.startswith("pan") for name in failed(stalled))

    # 2. A 3:1 reduction fixes it, and so does the servo.
    design.set_tilt_motor(call, design.UNDERSIZED, gear_ratio=3)
    geared = call("mjsim_run_scenario", scenario=design.SWEEP)
    assert geared["run"]["verdict"] == "pass", geared["failed"]
    assert not geared["run"]["markers"]
    design.set_tilt_motor(call)
    # The limits equal the required range, so with friction the joints must still get all the way there.
    for joint in ("pan", "tilt"):
        call("assembly_update_joint", id=joint, friction=design.qty(0.02, "N*m"))
    final = call("mjsim_run_scenario", title="Full sweep", scenario=design.SWEEP, measurements=MEASUREMENTS)
    assert final["run"]["verdict"] == "pass", final["failed"]
    proven = {i for c in final["run"]["checks"] for i in c["requirement_ids"]}
    assert proven == {r.id for r in REQUIREMENTS}
    assert any("not the 0.59 N*m holding torque" in a for a in final["run"]["assumptions"])
    assert store.load_project().stage is Stage.MECH_SIM

    # 3. G4 refuses failing, stale, partial and missing evidence.
    final_id = final["run"]["id"]
    assert "accepted kinds" in problems(call)
    assert "accepted kinds" in problems(call, stalled["run"]["id"])
    stale = problems(call, geared["run"]["id"])
    assert "older design" in stale and "no run simulates joint 'pan'" in stale
    assert "assembly_check_interference" in problems(call, final_id)
    call("assembly_check_interference", sweep_steps=3)
    only_pan = {"moves": design.SWEEP["moves"][:2]}
    partial = call("mjsim_run_scenario", scenario=only_pan)["run"]
    assert partial["verdict"] == "pass"
    assert "simulate the whole range" in problems(call, partial["id"])

    # The motors must be the ones in the circuit.
    assert "M1 in the circuit is missing" in problems(call, final_id)
    reference = pan_tilt_circuit()
    with store.edit_circuit() as circuit:
        circuit.components, circuit.nets, circuit.rails = (
            reference.components,
            reference.nets,
            reference.rails,
        )
        driver_of(circuit).params["current_limit"] = q("0.5 A")
    assert "with U3 set to 0.5 A from 12 V" in problems(call, final_id)
    with store.edit_circuit() as circuit:
        driver_of(circuit).params["current_limit"] = q("1 A")
    _check_circuit_link(store, final_id)
    _check_changed_requirements(store, final_id)
    request_g4(call, final_id)
    assert store.load_project().stage is Stage.AWAITING_APPROVAL

    _check_events(store, final["run"])


def driver_of(circuit: Circuit) -> ComponentInstance:
    """The driver of the pan motor."""
    return next(c for c in circuit.components if c.ref == "U3")


def test_stepper_curve_must_fit_its_driver():
    """On the reference circuit: a DRV8825 set to 1 A, on 12 V."""

    def problem(circuit: Circuit, amps: float = 1, volts: float = 12, kind: Any = "stepper") -> str:
        curve = motor_curve(get_part(design.PAN_MOTOR), q(volts, "V"), q(amps, "A"))
        motor = Actuator(
            id="pan_motor", joint_id="pan", kind=kind, component_id=design.PAN_MOTOR, circuit_ref="M1",
            torque_speed_curve=curve.points,
        )  # fmt: skip
        return stepper_problem(motor, circuit) or ""

    circuit = pan_tilt_circuit()
    assert problem(circuit) == ""
    for amps, volts in ((0.8, 12), (0.3, 12), (1, 9), (0.6, 5)):  # promising less is safe
        assert problem(circuit, amps, volts) == ""
    assert "promises" in problem(circuit, amps=1.05)
    assert "promises 0.417 N*m at 0 rpm" in problem(circuit, amps=2)
    assert "the motor gives 0.209 N*m" in problem(circuit, amps=2)
    assert "promises" in problem(circuit, amps=2, kind="dc_brushed")  # the library knows it's a stepper
    assert "from 12 V" in problem(circuit, volts=24)  # the same torque at rest, but too much at speed

    unknown_supply = circuit.model_copy(update={"rails": []})
    assert problem(unknown_supply) == ""
    assert "promises 0.417" in problem(unknown_supply, amps=2)

    # A limit that nobody set is the library's: 1.5 A for this board.
    default = circuit.model_copy(deep=True)
    driver_of(default).params.clear()
    assert problem(default, amps=1.5) == ""
    assert "set to 1.5 A" in problem(default, amps=2)

    coils = {"PAN_A1", "PAN_A2", "PAN_B1", "PAN_B2"}
    unwired = circuit.model_copy(update={"nets": [n for n in circuit.nets if n.name not in coils]})
    assert "no driver on its coils" in problem(unwired)

    no_limit = Circuit()
    add_component(no_limit, "l298n", "U3")
    add_component(no_limit, design.PAN_MOTOR, "M1")
    connect(no_limit, "COIL", [PinRef(ref="M1", pin="A+"), PinRef(ref="U3", pin="OUT1")])
    assert "driver U3 of stepper 'pan_motor' (M1) has no current_limit" in problem(no_limit)


def _check_circuit_link(store, run_id: str) -> None:
    """Every motor is the one in the approved circuit, and leaving out the link is no way around that."""
    saved = store.load_assembly().actuators
    for field in ("circuit_ref", "component_id"):
        with store.edit_assembly() as changed:
            setattr(changed.actuators[0], field, None)
        found = check_g4_evidence(store, None, [store.load_run(run_id)])  # pyright: ignore[reportArgumentType]
        assert any(f"'pan_motor' has no {field}" in p for p in found), field
        with store.edit_assembly() as changed:
            changed.actuators = saved


def _check_changed_requirements(store, run_id: str) -> None:
    """A run proves a requirement only as it was when it was measured."""
    run = store.load_run(run_id)
    first = REQUIREMENTS[0]

    def found() -> list[str]:
        return check_g4_evidence(store, None, [run])  # pyright: ignore[reportArgumentType]

    assert found() == []
    changes = {
        "target": q("61 deg/s"), "comparator": "eq", "tolerance": q("1 %"), "metric": "mean pan speed",
        "priority": "should", "text": "Pan fast, also when cold",
    }  # fmt: skip
    for field, value in changes.items():
        store.save_requirements([first.model_copy(update={field: value}), *REQUIREMENTS[1:]])
        assert found() == [f"requirement pan-speed has changed since {run_id}; simulate again"], field
    # Untagging doesn't help while the run claims it, and a new tagged requirement has to be measured.
    store.save_requirements(
        [first.model_copy(update={"tags": [], "target": q("90 deg/s")}), *REQUIREMENTS[1:]]
    )
    assert "has changed" in found()[0]
    store.save_requirements([*REQUIREMENTS, first.model_copy(update={"id": "new"})])
    assert found() == ["no cited run measures requirement new (Pan at 60 deg/s or faster)"]
    store.save_requirements(REQUIREMENTS)


def _check_events(store, run) -> None:
    events = [e for e in store.events.read() if e.type.startswith("sim.")]
    batches = [e.data for e in events if e.type == "sim.frame_batch" and e.data["run_id"] == run["id"]]
    assert sum(len(json.dumps(b)) for b in batches) < 5_000_000
    names = batches[0]["channels"]
    assert names[:2] == ["q(pan)", "q(tilt)"]
    assert {"tau(pan_motor)", "tau_req(pan_motor)", "tau_avail(pan_motor)"} <= set(names)
    frames = np.vstack(
        [np.frombuffer(base64.b64decode(b["frames"]), "<f4").reshape(-1, len(names)) for b in batches]
    )
    assert len(frames) == pytest.approx(60 * Quantity(**run["parameters"]["duration"]).m_as("s"), abs=2)
    assert np.degrees(frames[:, 0]).max() == pytest.approx(90, abs=0.5)
    times = [b["t0"] for b in batches]
    assert times == sorted(times) and times[0] == 0
    completed = [e.data for e in events if e.type == "sim.completed"]
    assert SimRun.model_validate(completed[-1])


def hinged_bars(call) -> None:
    call("cad_create_part", part_id="bar", name="Bar", generator="box", parameters={"length": design.mm(100)})
    for name, z in (("a", 0), ("b", 25)):  # 20 mm high bars, 5 mm apart
        transform = {"translation": {"value": [0, 0, z], "unit": "mm"}}
        call("assembly_add_part", id=name, part_id="bar", transform=transform)
    call("assembly_add_joint", id="hinge", kind="revolute", parent="a", child="b", axis=[0, 1, 0])


def test_results_and_cancel(call, workspace, store):
    hinged_bars(call)
    move = {"moves": [{"joint_id": "hinge", "to": design.deg(20), "duration": design.qty(0.5, "s")}]}
    with pytest.raises(ValidationFailed, match="no actuators"):
        call("mjsim_run_scenario", scenario=move)
    assert [r.status for r in store.list_runs()] == ["failed"]
    call(
        "assembly_set_actuator", id="m", joint_id="hinge", kind="hobby_servo", component_id=design.TILT_SERVO
    )

    model = call("mjsim_build_model")
    assert store.resolve(model["path"]).read_text().startswith("<mujoco")
    hinge = model["joints"][0]
    assert hinge["actuator_id"] == "m" and Quantity(**hinge["holding_torque"]).is_compatible("N*m")

    run = call("mjsim_run_scenario", scenario=move)["run"]
    # Turning the upper bar dips its end into the lower one. Physics has no contacts; the CAD check sees it.
    assert run["verdict"] == "fail"
    assert [c["name"] for c in run["checks"] if not c["passed"]] == ["no collisions along the path"]
    assert [m["kind"] for m in run["markers"]] == ["collision"]
    assert 0 < Quantity(**run["markers"][0]["t"]).m_as("s")
    allowed = call("mjsim_run_scenario", scenario=move, ignore_pairs=[["a", "b"]])["run"]
    assert allowed["verdict"] == "pass"
    assert "Overlap was ignored between: a and b." in allowed["assumptions"]

    out = call("mjsim_get_results", run_id=run["id"], channels=["q(hinge)"], max_points=20)
    assert not out["stale"]
    stats = {s["channel"]: s for s in out["statistics"]}
    assert stats["q(hinge)"]["final"]["unit"] == "rad"
    assert Quantity(**stats["q(hinge)"]["final"]).m_as("deg") == pytest.approx(20, abs=0.1)
    assert stats["tau_avail(m)"]["final"]["unit"] == "N*m"
    assert len(out["traces"][0]["values"]) == 20
    call("assembly_set_load", id="l", instance_id="b", kind="payload", magnitude=design.grams(10))
    assert call("mjsim_get_results", run_id=run["id"])["stale"]
    stop = threading.Event()

    def on_progress(fraction: float, message: str) -> None:
        if fraction > 0.3:
            stop.set()

    ctx = ToolContext(workspace, store.id, on_progress=on_progress, cancel=stop)
    with pytest.raises(Cancelled):
        call_tool("mjsim_run_scenario", {"scenario": move}, ctx)
    assert store.list_runs()[-1].status == "cancelled"


def test_requirements_are_measured(call, store):
    """A run can't claim a requirement that it doesn't meet or can't measure."""
    hinged_bars(call)
    call(
        "assembly_set_actuator", id="m", joint_id="hinge", kind="hobby_servo", component_id=design.TILT_SERVO
    )

    def requirement(id: str, target, comparator: Any = "ge", priority: Any = "must") -> Requirement:
        return Requirement(
            id=id, text=id, category="performance", target=target, comparator=comparator, priority=priority
        )

    store.save_requirements(
        [
            requirement("fast", q("60 deg/s")),
            requirement("nice", q("60 deg/s"), priority="should"),
            requirement("gentle", q("15 deg/s"), "le"),
            requirement("settle", q("0.2 s"), "le"),
            requirement("carry", q("300 g")),
            requirement("words", "looks good", "eq"),
        ]
    )

    def run(*claims, speed=10):
        move = {"joint_id": "hinge", "to": design.deg(-20), "speed": design.qty(speed, "deg/s")}
        measurements = [
            {
                "requirement_id": r,
                "quantity": quantity,
                "instance_id" if quantity == "payload" else "joint_id": of,
            }
            for r, quantity, of in claims
        ]
        ignore = [["a", "b"]]
        return call(
            "mjsim_run_scenario", scenario={"moves": [move]}, measurements=measurements, ignore_pairs=ignore
        )["run"]

    slow = run(("fast", "speed", "hinge"), ("gentle", "speed", "hinge"), ("settle", "settling_time", "hinge"))
    assert slow["verdict"] == "fail"
    linked = {c["requirement_ids"][0]: c for c in slow["checks"] if c["requirement_ids"]}
    assert not linked["fast"]["passed"] and linked["gentle"]["passed"] and linked["settle"]["passed"]
    assert Quantity(**linked["fast"]["actual"]).m_as("deg/s") == pytest.approx(10, abs=0.1)
    assert len(linked) == 3  # the run's other checks prove no requirement
    assert run(("nice", "speed", "hinge"))["verdict"] == "warn"
    assert run(("fast", "speed", "hinge"), speed=70)["verdict"] == "pass"

    for claim, message in (
        (("missing", "speed", "hinge"), "unknown requirements"),
        (("words", "speed", "hinge"), "no numeric target"),
        (("carry", "speed", "hinge"), "can't compare"),
        (("carry", "payload", "a"), "doesn't move 'a'"),
        (("fast", "settling_time", "hinge"), "only prove a maximum"),
    ):
        with pytest.raises(ValidationFailed, match=message):
            run(claim)


def test_calculations_are_kept_as_evidence(call, store):
    load = {"kind": "rotary", "mass": design.grams(300), "com_distance": design.mm(40),
            "move_angle": design.deg(90), "move_time": design.qty(1, "s")}  # fmt: skip
    out = call("calc_load_torque", load=load)
    assert out["verdict"] is None
    peak = out["result"]["outputs"]["peak_torque"]
    run = store.load_run(out["run_id"])
    assert run.kind == "engcalc" and run.derivation[0].source
    # A title tells the runs of two joints apart, and changes nothing else.
    assert run.title == "Load torque (rotary)"
    named = store.load_run(call("calc_load_torque", title="Tilt load torque", load=load)["run_id"])
    assert named.title == "Tilt load torque"
    assert (named.inputs_hash, named.parameters) == (run.inputs_hash, run.parameters)
    curve = call("calc_motor_curve", component_id=design.TILT_SERVO)
    sizing = call(
        "calc_motor_sizing", load_torque=peak, load_speed=design.qty(90, "deg/s"),
        torque_speed_curve=curve["points"], safety_factor=2,
    )  # fmt: skip
    assert sizing["verdict"] == "pass"
    # The same by part id, without copying the curve.
    asked = {"load_torque": peak, "load_speed": design.qty(90, "deg/s"), "safety_factor": 2}
    by_id = call(
        "calc_motor_sizing", component_id=design.TILT_SERVO, supply_voltage=design.qty(5, "V"), **asked
    )
    assert by_id["result"]["outputs"] == sizing["result"]["outputs"]
    assert "NOT for 5 V" in by_id["result"]["assumptions"][0]
    assert "4.8 V" in by_id["result"]["assumptions"][0]
    with pytest.raises(ValidationFailed):
        call("calc_motor_sizing", **asked)
    screw = {"kind": "lead_screw", "force": design.qty(20, "N"), "speed": design.qty(20, "mm/s"),
             "pitch_diameter": design.mm(7), "lead": design.mm(8), "friction_coefficient": 0.15}  # fmt: skip
    assert call("calc_drivetrain", drive=screw)["result"]["outputs"]["self_locking"] is False
    parts = [{"name": "tilt", "voltage": design.qty(5, "V"), "current": design.qty(2.5, "A")}]
    supply = {"supply_voltage": design.qty(12, "V"), "supply_current": design.qty(5, "A")}
    assert call("calc_power_budget", loads=parts, **supply)["verdict"] == "pass"
    wire = call("calc_wire_gauge", current=design.qty(2, "A"), length=design.qty(1, "m"),
                supply_voltage=design.qty(12, "V"))  # fmt: skip
    assert wire["result"]["outputs"]["awg"] == 20
    heat = call("calc_heat", power=design.qty(3, "W"), thermal_resistance=design.qty(10, "K/W"),
                max_temperature=design.qty(50, "degC"), title="Driver heat")  # fmt: skip
    assert heat["verdict"] == "fail"
    assert store.load_run(heat["run_id"]).title == "Driver heat"
    assert [e.type for e in store.events.read()].count("calc.completed") == 8

    steppers = call("actuator_list_options", kind="stepper")["actuators"][0]
    assert design.PAN_MOTOR in {p["id"] for p in steppers["parts"]}
    assert len(call("mechanism_list_options", conversion="rotary_to_linear")["mechanisms"]) == 6
