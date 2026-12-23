"""Fills a temporary project with real backend output, for checking views without going through every gate.

It uses the domain packages directly: a reference circuit simulated by ngspice, the pan-tilt example built by
the CAD functions, and its MuJoCo runs. No gate is bypassed: the projects stay at INTAKE, and only
their files and events are filled in. In one, the concept is approved in the normal way.
"""

import os
import sys
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(ROOT / "examples" / "pan-tilt" / "mechanical"))

import design  # noqa: E402
from forge_core import workflow  # noqa: E402
from forge_core.schemas import Circuit, Gate, Proposal, SimCheck, SimRun, Stage  # noqa: E402
from forge_core.store import ProjectStore, Workspace  # noqa: E402
from forge_core.units import q  # noqa: E402
from forge_electronics.circuit import add_component  # noqa: E402
from forge_electronics.netlist import Analysis, Stimulus  # noqa: E402
from forge_electronics.reference import dc_motor, pan_tilt, wire  # noqa: E402
from forge_electronics.simulation import frame_batches, simulate  # noqa: E402
from forge_tools import ToolContext, call_tool  # noqa: E402
from forge_tools.registry import get_tool  # noqa: E402


def add_circuit(store: ProjectStore, circuit) -> None:
    for part in circuit.components:
        store.events.append("circuit.component_added", part, "agent")
    for net in circuit.nets:
        store.events.append("circuit.net_connected", net, "agent")


def button_led() -> Circuit:
    circuit = Circuit()
    add_component(circuit, "generic-dc-source", "PS1")
    add_component(circuit, "pushbutton-generic", "SW1")
    add_component(circuit, "resistor-generic", "R1", q("220 ohm"))
    add_component(circuit, "kingbright-wp7113id", "D1")
    wire(circuit, {"5V": "PS1.V+ SW1.1", "ON": "SW1.2 R1.1", "LED": "R1.2 D1.A", "GND": "PS1.V- D1.K"})
    return circuit


def add_design(store: ProjectStore, circuit: Circuit) -> None:
    """The circuit tab reads the design file, so events alone aren't enough."""
    with store.edit_circuit() as target:
        target.components, target.nets, target.rails = circuit.components, circuit.nets, circuit.rails
    add_circuit(store, circuit)


def approve_concept(store: ProjectStore) -> None:
    """Through the normal gate, so that the circuit may be changed."""
    proposal = {
        "id": "prop-concept", "gate": Gate.G1, "stage": Stage.CONCEPT, "title": "Concept",
        "options": [{"id": "a", "title": "One"}, {"id": "b", "title": "Two"}], "recommended_option_id": "a",
    }  # fmt: skip
    workflow.create_proposal(store, Proposal.model_validate(proposal), "agent")
    workflow.request_approval(store, "prop-concept", "agent")
    workflow.decide(store, Gate.G1, "approve", "prop-concept")


def run_function(workspace: Workspace, store: ProjectStore, name: str, args: dict) -> dict:
    """What `call_tool` does, minus the stage window."""
    spec = get_tool(name)
    ctx = ToolContext(workspace, store.id)
    call = {"call_id": ctx.call_id, "name": name, "title": spec.title}
    ctx.emit("agent.tool_call", {**call, "args": args})
    result = spec.fn(ctx, spec.input_model.model_validate(args)).model_dump(mode="json")
    ctx.emit("agent.tool_result", {**call, "ok": True, "duration_s": 0.1, "result": result})
    return result


def only_parts(workspace: Workspace) -> None:
    """A stand without electronics, through every real tool and check. It waits for the final approval, and
    a second one waits for its concept."""
    mm = design.mm
    size = {"category": "constraint", "comparator": "le", "tags": ["geometry"]}
    needs = [
        {"id": "R1", "text": "At most 60 mm high", "target": mm(60), **size},
        {"id": "R2", "text": "It survives a fall", "category": "constraint", "tags": []},
    ]
    options = [{"id": "a", "title": "Plate and arm"}, {"id": "b", "title": "One piece"}]
    proposal = {"options": options, "recommended_option_id": "a"}
    box = "from build123d import Box\ndef build(x=40.0, y=40.0, z=5.0):\n    return Box(x, y, z)\n"
    for name in ("Only parts, concept", "Only parts, final"):
        store = workspace.create(name)

        def call(name: str, /, **args) -> dict:
            return call_tool(name, args, ToolContext(workspace, store.id, actor="agent"))  # noqa: B023

        def ask(**more) -> str:
            made = call("proposal_create", title="Phone stand", **proposal, **more)["proposal"]["id"]  # noqa: B023
            call("workflow_request_approval", proposal_id=made)  # noqa: B023
            return made

        call("requirements_set", requirements=needs)
        concept = ask(kind="mechanical")
    workflow.decide(store, Gate.G1, "approve", concept)
    call("cad_create_part", part_id="base", name="Base", script=box, material="pla")
    arm = {"x": mm(5), "z": mm(50)}
    call("cad_create_part", part_id="arm", name="Arm", script=box, material="pla", parameters=arm)
    for part, z in (("base", 2.5), ("arm", 30)):
        at = {"translation": {"value": [0, 0, z], "unit": "mm"}}
        call("assembly_add_part", id=part, part_id=part, transform=at)
    call("assembly_check_interference")
    height = [{"requirement_id": "R1", "measure": {"kind": "size", "axis": "z"}}]
    run = call("cad_check_requirements", title="Height of the stand", measurements=height)["run"]
    ask(evidence_run_ids=[run["id"]])


def lamp_in_a_case(workspace: Workspace) -> None:
    """Built and checked by the real tools, in a project that stays at INTAKE."""
    store = workspace.create("Lamp in a case")
    add_design(store, button_led())
    mm = design.mm

    def item(name: str, x: float, y: float, opening: str) -> dict:
        size = {"size_x": mm(6), "size_y": mm(6), "height": mm(8)}
        return {"name": name, "refs": [name], "x": mm(x), "y": mm(y), "opening": opening, **size}

    holes = [{"x": mm(x), "y": mm(y)} for x in (-26, 26) for y in (-16, 16)]
    items = [item("SW1", 0, -17, "front"), item("D1", 12, 4, "top")]
    board = {"id": "board", "source": "measured by the user", "size_x": mm(60), "size_y": mm(40)}
    contents = {"boards": [{**board, "holes": holes, "items": items}], "outside": {"PS1": "a USB charger"}}
    run_function(workspace, store, "case_create", {"contents": contents})
    run_function(workspace, store, "case_check", {})


def main() -> None:
    assert "FORGE_PROJECTS_DIR" in os.environ and "FORGE_CONFIG_DIR" in os.environ, "use temporary folders"
    workspace = Workspace()
    store = workspace.create("Real output")
    call = lambda name, /, **args: run_function(workspace, store, name, args)  # noqa: E731

    big = workspace.create("Large circuit")
    add_design(big, pan_tilt())

    add_design(workspace.create("Button light"), button_led())
    add_design(workspace.create("Motor bench"), dc_motor())
    add_design(workspace.create("Blank bench"), Circuit())
    approve_concept(draft := workspace.create("Draft bench"))
    add_design(draft, button_led())

    lamp = workspace.create("Only a circuit")
    needs = [
        {"id": "R1", "text": "The LED gets 10 mA", "category": "performance", "tags": ["electrical"]},
        {"id": "R2", "text": "It costs little", "category": "constraint", "tags": []},
    ]
    run_function(workspace, lamp, "requirements_set", {"requirements": needs})
    options = [{"id": "a", "title": "Resistor"}, {"id": "b", "title": "Driver"}]
    proposal = {"title": "Lamp", "options": options, "recommended_option_id": "a", "kind": "circuit"}
    made = run_function(workspace, lamp, "proposal_create", proposal)["proposal"]
    run_function(workspace, lamp, "workflow_request_approval", {"proposal_id": made["id"]})

    circuit = dc_motor()
    add_design(store, circuit)
    analysis = Analysis(kind="tran", stop_time=q("60 ms"), stimuli=STIMULI)
    waves = simulate(circuit, analysis)
    run_id = f"run-{uuid.uuid4().hex[:8]}"
    title = "Motor start"
    store.events.append("sim.started", {"run_id": run_id, "kind": waves.kind, "title": title}, "agent")
    for batch in frame_batches(run_id, waves, analysis):
        store.events.append("sim.frame_batch", batch, "agent")
    peak = float(abs(waves.channels["I(M1)"]).max())
    check = SimCheck(
        name="Motor current", expected=q("1.5 A"), actual=q(peak, "A"), passed=peak < 1.5, refs=["M1"]
    )
    run = SimRun(
        id=run_id,
        kind=waves.kind,
        title=title,
        inputs_hash="seed",
        status="completed",
        verdict="pass" if check.passed else "fail",
        checks=[check],
    )
    store.save_run(run)
    store.events.append("sim.completed", run, "agent")

    design.build(call)
    # Moved forward, so that the camera meets the yoke when it tilts but not when it's level.
    for name, x, y, z in OVERLAP:
        transform = {"translation": {"value": [x, y, z], "unit": "mm"}, "rotation": [1, 0, 0, 0]}
        call("assembly_move_part", instance_id=name, transform=transform)
    call("assembly_check_interference", sweep_steps=3)
    motion(workspace)
    only_parts(workspace)
    lamp_in_a_case(workspace)


def motion(workspace: Workspace) -> None:
    """The tilt motor stalls, and a 3:1 reduction fixes it. Also an unsubmitted trade-off."""
    store = workspace.create("Real motion")
    call = lambda name, /, **args: run_function(workspace, store, name, args)  # noqa: E731
    load = {
        "kind": "rotary",
        "mass": design.grams(300),
        "com_distance": design.mm(40),
        "move_angle": design.deg(90),
        "move_time": {"value": 1, "unit": "s"},
    }
    calc = call("calc_load_torque", load=load)
    found = call("mechanism_list_options", conversion="rotary_to_linear")["mechanisms"][:3]
    # A draft record only, never submitted. At INTAKE the tool would file it under G1.
    options = [{"id": m["id"], "title": m["name"], "scores": m["profile"]} for m in found]
    draft = {
        "id": "prop-drive",
        "gate": Gate.G3,
        "stage": Stage.ACTUATION_SELECTION,
        "title": "Drive options",
        "options": options,
        "recommended_option_id": options[0]["id"],
        "evidence_run_ids": [calc["run_id"]],
    }
    store.events.append("proposal.created", Proposal.model_validate(draft), "agent")
    design.build(call)
    design.set_pan_motor(call)
    for title, ratio in (("Direct drive", 1), ("3:1 gears", 3)):
        design.set_tilt_motor(call, design.UNDERSIZED, gear_ratio=ratio)
        call("mjsim_run_scenario", title=title, scenario=design.SWEEP)


OVERLAP = [("camera", 60, 0, design.TILT_Z - 20)]
STIMULI = [
    Stimulus(ref="U1", pin="IO25", kind="pulse", start=q("5 ms"), stop=q("30 ms")),
    Stimulus(ref="U1", pin="IO26", kind="pulse", start=q("35 ms"), stop=q("55 ms")),
]

if __name__ == "__main__":
    main()
