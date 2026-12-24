"""One populated instance of every exported model."""

import base64
import struct
from typing import Any

from forge_core import event_types as ev
from forge_core import schemas as s
from forge_core.units import Quantity, QuantityVec3, q


def build() -> dict[str, Any]:
    mm = QuantityVec3.of(1, 2, 3, "mm")
    option = s.ProposalOption(
        id="a", title="Belt", params={"ratio": 3, "lead": q("8 mm"), "x": 1.5}, scores={"cost": 7}
    )
    proposal = s.Proposal(
        id="p1", gate=s.Gate.G1, stage=s.Stage.CONCEPT, title="T", options=[option], recommended_option_id="a"
    )
    decision = s.Decision(id="d1", gate=s.Gate.G1, decision="approve", proposal_id="p1", option_id="a")
    pins = [s.Pin(id="1"), s.Pin(id="VCC.A", kind="power_in")]
    money = s.Money(amount=1.5, currency="USD")
    link = s.SupplierLink(name="X", url="https://example.com", price=money)
    spice = s.SpiceModel(kind="primitive", name="R", pin_order=["1", "VCC.A"])
    component = s.Component(
        id="ams1117-3.3", category=s.ComponentCategory.POWER, name="LDO", params={"vout": q("3.3 V")},
        pins=pins, spice=spice, suppliers=[link], price=money,
        datasheet_url="https://example.com/d.pdf", verification="verified",
    )  # fmt: skip
    position = s.SchematicPosition(x=1, y=2, rotation=90)
    instance = s.ComponentInstance(
        ref="U1", component_id="ams1117-3.3", value=q("10 kohm"), pins=pins, position=position
    )
    pin_ref = s.PinRef(ref="U1", pin="VCC.A")
    point = s.SchematicPoint(x=0, y=1)
    net = s.Net(name="+5V", pins=[pin_ref], kind="power", route=[[point, point]])
    rail = s.PowerRail(net="+5V", voltage=q("5 V"), max_current=q("500 mA"))
    sub = s.SubCircuit(name="psu", refs=["U1"])
    check = s.SimCheck(
        name="rail", expected=q("5 V"), actual=q("4.98 V"), passed=True, requirement_ids=["r1"]
    )
    marker = s.SimMarker(t=q("0.5 s"), kind="stall", message="Stalled")
    step = s.CalcStep(title="T", formula="T=F*r", result=q("1 N*m"))
    run = s.SimRun(
        id="run1", kind=s.SimKind.SPICE_TRAN, inputs_hash="x", status="completed", verdict="pass",
        checks=[check], derivation=[step], markers=[marker],
    )  # fmt: skip
    inertia = s.Inertia(ixx=1, iyy=1, izz=1)
    box = s.BoundingBox(min=mm, max=mm)
    exports = s.PartExports(glb="mechanical/exports/a.glb")
    part = s.Part(
        id="plate", name="Plate", mass=q("10 g"), center_of_mass=mm, inertia=inertia, bounding_box=box,
        exports=exports,
    )  # fmt: skip
    transform = s.Transform(translation=mm)
    version = s.PartVariant(id="a", title="Light", mass=q("5 g"), bounding_box=box, glb="mechanical/a.glb")
    versions = s.PartVariants(
        id="o", part_id="plate", variants=[version, version.model_copy(update={"id": "b"})]
    )
    placed = s.PartInstance(id="plate-1", part_id="plate", transform=transform)
    limits = s.JointLimits(lower=q("-90 deg"), upper=q("90 deg"))
    joint = s.Joint(id="pan", kind="revolute", child="plate-1", limits=limits)
    curve = s.TorqueSpeedPoint(speed=q("60 rpm"), torque=q("0.2 N*m"))
    actuator = s.Actuator(id="m1", joint_id="pan", kind="hobby_servo", torque_speed_curve=[curve])
    load = s.Load(id="cam", instance_id="plate-1", kind="payload", magnitude=q("300 g"))
    assembly = s.Assembly(instances=[placed], joints=[joint], actuators=[actuator], loads=[load])
    requirement = s.Requirement(
        id="r1",
        text="Fast",
        category="performance",
        target=q("60 deg/s"),
        tolerance=q("5 %"),
        tags=["electrical"],
    )
    project = s.Project(id="demo", name="Demo", approved_gates={s.Gate.G1: "d1"})
    choice = s.QuestionOption(id="a", title="Split it", pros=["fits"], cons=["a joint"])
    question = s.Question(
        id="q1", text="Too big?", options=[choice, s.QuestionOption(id="b", title="Keep it")],
        recommended_option_id="a", status="answered", answer=s.Answer(option_id="a"),
    )  # fmt: skip
    printer = s.PrinterProfile(
        id="mine", name="Mine", bed_x=q("200 mm"), bed_y=q("200 mm"), height=q("180 mm"), nozzle=q("0.4 mm"),
        layer_height=q("0.2 mm"), unverified=["layer_height"],
    )  # fmt: skip
    plastic = s.MaterialProfile(
        id="pla", name="PLA", material="pla", min_wall=q("1 mm"), clearance=q("0.3 mm"),
        density=q("1.24 g/cm^3"), shrinkage=q("0.3 %"), max_overhang=q("45 deg"),
    )  # fmt: skip
    printing = s.PartPrinting(make="print", material=plastic)
    plan = s.PrintPlan(printer=printer, material=plastic, chosen_by="user", parts={"plate": printing})
    error = ev.ErrorInfo(code="NotFound", message="no")
    samples = [
        Quantity(value=1, unit="V"), mm, option, proposal, decision, *pins[:1], money, link, spice, component,
        position, point, instance, pin_ref, net, rail, sub, check, marker, step, run, inertia, box, exports,
        part, version, versions, transform, placed, limits, joint, curve, actuator, load, assembly,
        requirement, project, error,
        choice, question, s.Answer(text="neither"), printer, plastic, printing, plan,
        s.PartHole(fastening="lid", diameter=q(3, "mm"), start=mm, end=mm),
        s.PartSnap(fastening="lid", add=True, outline=[mm, mm, mm], sweep=mm),
        s.EdgeWork(which="top", size=q(2, "mm")),
        s.Hollow(wall=q(2, "mm"), open=["+z"]),
        s.Combined(way="cut", first="plate", second="pen", place=transform, gap=q(0, "mm"), kept=False),
        s.Piece(of="arm", number=1, count=2, axis="x", high=q(10, "mm")),
        s.Spot(part_id="p", part_name="P", kind="flat", description="flat face", point=mm, normal=[0, 0, 1]),
         s.Circuit(components=[instance], nets=[net], rails=[rail], subcircuits=[sub]),
        s.Event(seq=1, ts=s.utcnow(), project_id="demo", type="user.message", actor="user",
                data={"text": "hi"}),
        ev.UserMessage(text="hi"),
        ev.AgentStatus(state="idle"),
        s.ImageRef(path="mechanical/a.png"),
        ev.AgentMessage(text="hi"),
        ev.AgentThinkingSummary(text="hm"),
        ev.AgentToolCall(call_id="c", name="n", title="t"),
        ev.AgentToolResult(call_id="c", name="n", title="t", ok=False, duration_s=0.1, error=error),
        ev.StageChanged(from_stage=s.Stage.INTAKE, to_stage=s.Stage.CONCEPT),
        ev.RequirementsChanged(requirements=[requirement]),
        ev.GateAwaiting(gate=s.Gate.G1, proposal=proposal),
        ev.ComponentRemoved(ref="U1"),
        ev.DraftChanged(refs=["U1"], nets=["GND"]),
        ev.BoardChanged(what="routed"),
        ev.BreadboardChanged(what="made"),
        ev.FirmwareChanged(ref="U1", exists=True),
        ev.ProjectDescribed(name="Lamp", description="", archived=True),
        ev.SimStarted(run_id="run1", kind=s.SimKind.MUJOCO),
        ev.SimProgress(fraction=0.5),
        ev.SimFrameBatch(
            run_id="run1", kind=s.SimKind.SPICE_TRAN, t0=0, dt=0.01, channels=["V(+5V)", "I(U1.VCC.A)"],
            frames=base64.b64encode(struct.pack("<4f", 1, 2, 3, 4)).decode(),
        ),
    ]  # fmt: skip
    return {type(item).__name__: item for item in samples}
