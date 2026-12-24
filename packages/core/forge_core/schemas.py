"""Domain entities. The single source of truth for Python, JSON Schema and TypeScript."""

import hashlib
import json
import math
from collections.abc import Iterable
from datetime import UTC, datetime
from enum import StrEnum
from typing import Annotated, Any, Literal, Self

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, FiniteFloat, model_validator

from forge_core.units import (
    AngularSpeed,
    Current,
    Duration,
    Length,
    LengthVec3,
    Mass,
    MomentOfInertia,
    Quantity,
    QuantityVec3,
    Torque,
    Voltage,
)

# Ids are used in file names, so they can never contain a path separator or start with a dot.
Id = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")]
# Refs, pins and nets appear in channel names such as `I(U1.VCC)`; the first "." ends the ref.
Ref = Annotated[str, Field(pattern=r"^[^\s().]+$")]
PinId = Annotated[str, Field(pattern=r"^[^\s()]+$")]
NetName = Annotated[str, Field(pattern=r"^[^\s()]+$")]
RelPath = Annotated[str, Field(description="Path relative to the project folder")]

# Plain numbers are for dimensionless values only (ratios, counts, efficiencies).
ParamValue = Quantity | bool | int | FiniteFloat | str
Params = dict[str, ParamValue]
Vec3 = Annotated[list[FiniteFloat], Field(min_length=3, max_length=3)]


def utcnow() -> datetime:
    return datetime.now(UTC)


def content_hash(value: Any) -> str:
    """Stable sha256 of a model or JSON-like value. Use it for `inputs_hash` and `design_hash`."""

    def plain(item: Any) -> Any:
        if isinstance(item, BaseModel):
            return item.model_dump(mode="json")
        raise TypeError(f"cannot hash {type(item).__name__}")

    text = json.dumps(value, default=plain, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(text.encode()).hexdigest()


def _require_unique(what: str, values: Iterable[str]) -> set[str]:
    seen: set[str] = set()
    for value in values:
        if value in seen:
            raise ValueError(f"duplicate {what} {value!r}")
        seen.add(value)
    return seen


def _require_known(what: str, value: str | None, known: set[str]) -> None:
    if value is not None and value not in known:
        raise ValueError(f"unknown {what} {value!r}")


class Model(BaseModel):
    """Base for all entities: unknown fields are errors, so typos never pass silently."""

    model_config = ConfigDict(extra="forbid", json_schema_serialization_defaults_required=True)


# --- Workflow -------------------------------------------------------------------------------------


class Stage(StrEnum):
    INTAKE = "INTAKE"
    REQUIREMENTS = "REQUIREMENTS"
    CONCEPT = "CONCEPT"
    ELECTRONICS_DESIGN = "ELECTRONICS_DESIGN"
    ELECTRONICS_SIM = "ELECTRONICS_SIM"
    ACTUATION_SELECTION = "ACTUATION_SELECTION"
    MECH_DESIGN = "MECH_DESIGN"
    MECH_SIM = "MECH_SIM"
    OUTPUTS = "OUTPUTS"
    AWAITING_APPROVAL = "AWAITING_APPROVAL"


class Gate(StrEnum):
    G1 = "G1"
    G2 = "G2"
    G3 = "G3"
    G4 = "G4"


Actor = Literal["agent", "user", "system"]
ProjectKind = Literal["full", "circuit", "mechanical", "case"]
"""What a project makes: everything, or only a circuit. It decides which gates the project has."""


class Project(Model):
    id: Id
    name: Annotated[str, Field(min_length=1)]
    description: str = ""
    kind: ProjectKind = Field(default="full", description="Approved with the concept, at G1")
    stage: Stage = Stage.INTAKE
    created_at: AwareDatetime = Field(default_factory=utcnow)
    updated_at: AwareDatetime = Field(default_factory=utcnow)
    llm_config: str | None = Field(default=None, description="Name of a model config; never a key")
    pending_gate: Gate | None = None
    pending_proposal_id: Id | None = None
    return_stage: Stage | None = Field(
        default=None, description="Stage to go back to if the gate is rejected"
    )
    approved_gates: dict[Gate, Id] = Field(default_factory=dict, description="Gate to decision id")
    stale_stages: list[Stage] = Field(
        default_factory=list, description="Stages whose artifacts predate a reopened gate"
    )
    archived: bool = Field(default=False, description="Put away by the user. Nothing is deleted")


class Requirement(Model):
    id: Id
    text: str
    category: Literal["functional", "performance", "constraint"]
    metric: str | None = None
    target: ParamValue | None = None
    comparator: Literal["eq", "ge", "le"] = "eq"
    tolerance: Quantity | None = Field(default=None, description="Absolute, or relative when the unit is %")
    priority: Literal["must", "should", "could"] = "must"
    source: Literal["user", "ai"] = "ai"
    tags: list[str] = Field(
        default_factory=list,
        description="Which gates check this requirement. `electrical`: G2 needs a passing circuit simulation "
        "that checks it. `motion`: G4 needs a passing motion run that measures it (speed, range, payload and "
        "the like). `geometry`: G4 needs a passing measurement of the 3D model (size, hole, gap, "
        "mass), so it needs a target in units of length or mass. Without a tag, no gate checks it.",
    )


class ProposalOption(Model):
    id: Id
    title: str
    summary: str = ""
    params: Params = Field(default_factory=dict)
    metrics: Params = Field(default_factory=dict)
    scores: dict[str, Annotated[float, Field(ge=0, le=10)]] = Field(
        default_factory=dict, description="Trade-off profile, 0 (worst) to 10 (best)"
    )
    pros: list[str] = Field(default_factory=list)
    cons: list[str] = Field(default_factory=list)
    preview_path: RelPath | None = None


class Proposal(Model):
    id: Id
    gate: Gate
    stage: Stage
    title: str
    summary: str = ""
    options: Annotated[list[ProposalOption], Field(min_length=1)]
    recommended_option_id: Id | None = None
    evidence_run_ids: list[Id] = Field(default_factory=list, description="SimRun ids, calcs included")
    assumptions: list[str] = Field(default_factory=list)
    kind: ProjectKind | None = Field(default=None, description="G1 only: what the project makes")
    status: Literal["draft", "pending", "approved", "rejected", "superseded"] = "draft"
    created_at: AwareDatetime = Field(default_factory=utcnow)

    @model_validator(mode="after")
    def _options(self) -> Self:
        ids = _require_unique("option id", (o.id for o in self.options))
        _require_known("recommended option", self.recommended_option_id, ids)
        return self


class Decision(Model):
    id: Id
    gate: Gate
    decision: Literal["approve", "reject", "reopen"]
    proposal_id: Id | None = None
    option_id: Id | None = None
    feedback: str | None = None
    kind: ProjectKind | None = Field(default=None, description="The project kind approved at G1")
    ts: AwareDatetime = Field(default_factory=utcnow)
    actor: Literal["user"] = "user"
    signature: str = Field(default="", description="HMAC over the other fields")


# --- Parts library --------------------------------------------------------------------------------


class ComponentCategory(StrEnum):
    MCU = "mcu"
    DRIVER = "driver"
    MOTOR = "motor"
    PASSIVE = "passive"
    SEMICONDUCTOR = "semiconductor"
    SENSOR = "sensor"
    DISPLAY = "display"
    SWITCH = "switch"
    POWER = "power"
    CONNECTOR = "connector"
    MECHANICAL = "mechanical"


class Pin(Model):
    id: PinId
    name: str = ""
    kind: Literal[
        "power_in", "power_out", "ground", "input", "output", "bidirectional", "passive", "no_connect"
    ] = "passive"
    footprint_pad: str | None = None
    description: str = ""


class Money(Model):
    amount: Annotated[float, Field(ge=0, allow_inf_nan=False)]
    currency: Annotated[str, Field(pattern=r"^[A-Z]{3}$")]


class SupplierLink(Model):
    name: str
    url: str
    sku: str | None = None
    price: Money | None = None


class SpiceModel(Model):
    kind: Literal["primitive", "model", "subckt", "behavioral"]
    name: str
    text: str | None = Field(default=None, description="Inline .model or .subckt text")
    path: str | None = Field(default=None, description="Model file, relative to the parts library")
    pin_order: list[PinId] = Field(default_factory=list, description="Pin ids in SPICE node order")
    params: Params = Field(default_factory=dict)
    source_url: str | None = None


class Component(Model):
    """A parts-library entry."""

    id: Id
    category: ComponentCategory
    name: str
    description: str = ""
    manufacturer: str | None = None
    mpn: str | None = None
    params: Params = Field(default_factory=dict)
    pins: list[Pin] = Field(default_factory=list)
    spice: SpiceModel | None = None
    symbol: str | None = None
    footprint: str | None = None
    model_3d: str | None = None
    suppliers: list[SupplierLink] = Field(default_factory=list)
    price: Money | None = None
    datasheet_url: str | None = None
    source_urls: list[str] = Field(default_factory=list)
    verification: Literal["verified", "unverified"] = "unverified"
    notes: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _check(self) -> Self:
        pins = _require_unique("pin id", (p.id for p in self.pins))
        if self.spice:
            for pin in self.spice.pin_order:
                _require_known("pin in spice.pin_order", pin, pins)
        if self.verification == "verified" and not (self.datasheet_url or self.source_urls):
            raise ValueError("a verified component needs datasheet_url or source_urls")
        return self


# --- Electronics ----------------------------------------------------------------------------------


class SchematicPosition(Model):
    """Placement in schematic grid units (not a physical size)."""

    x: FiniteFloat
    y: FiniteFloat
    rotation: Literal[0, 90, 180, 270] = 0
    mirrored: bool = False


class SchematicPoint(Model):
    x: FiniteFloat
    y: FiniteFloat


class ComponentInstance(Model):
    """A library component placed in a circuit."""

    ref: Ref
    component_id: Id
    category: ComponentCategory | None = None
    value: ParamValue | None = Field(default=None, description="Main value, e.g. a resistance")
    params: Params = Field(default_factory=dict, description="Overrides of the component's params")
    pins: list[Pin] = Field(default_factory=list, description="Copied from the component, in order")
    position: SchematicPosition | None = None

    @model_validator(mode="after")
    def _pins(self) -> Self:
        _require_unique("pin id", (p.id for p in self.pins))
        return self


class PinRef(Model):
    ref: Ref
    pin: PinId


class Net(Model):
    name: NetName
    pins: list[PinRef] = Field(default_factory=list)
    kind: Literal["signal", "power", "ground"] = "signal"
    route: list[list[SchematicPoint]] = Field(
        default_factory=list, description="Schematic polylines, in grid units"
    )


class PowerRail(Model):
    net: NetName
    voltage: Voltage
    max_current: Current | None = None


class SubCircuit(Model):
    name: str
    refs: list[Ref]


class Circuit(Model):
    name: str = "main"
    components: list[ComponentInstance] = Field(default_factory=list)
    nets: list[Net] = Field(default_factory=list)
    rails: list[PowerRail] = Field(default_factory=list)
    subcircuits: list[SubCircuit] = Field(default_factory=list)

    @model_validator(mode="after")
    def _references(self) -> Self:
        refs = _require_unique("ref", (c.ref for c in self.components))
        nets = _require_unique("net", (n.name for n in self.nets))
        pins = {c.ref: {p.id for p in c.pins} for c in self.components}
        used: set[tuple[str, str]] = set()
        for net in self.nets:
            for pin in net.pins:
                _require_known(f"ref in net {net.name!r}", pin.ref, refs)
                if pins[pin.ref]:
                    _require_known(f"pin of {pin.ref}", pin.pin, pins[pin.ref])
                if (pin.ref, pin.pin) in used:
                    raise ValueError(f"pin {pin.ref}.{pin.pin} is connected twice")
                used.add((pin.ref, pin.pin))
        for rail in self.rails:
            _require_known("net in rails", rail.net, nets)
        for sub in self.subcircuits:
            for ref in sub.refs:
                _require_known(f"ref in subcircuit {sub.name!r}", ref, refs)
        return self

    def design_hash(self) -> str:
        """Hash of the electrical design. Schematic placement and routing don't affect it."""
        data = self.model_dump(mode="json")
        for component in data["components"]:
            del component["position"]
        for net in data["nets"]:
            del net["route"]
        return content_hash(data)


# --- Simulation -----------------------------------------------------------------------------------


class SimKind(StrEnum):
    SPICE_OP = "spice_op"
    SPICE_TRAN = "spice_tran"
    SPICE_AC = "spice_ac"
    ENGCALC = "engcalc"
    MUJOCO = "mujoco"
    COSIM = "cosim"
    GEOMETRY = "geometry"
    STRENGTH = "strength"


class SimCheck(Model):
    name: str
    expected: ParamValue
    actual: ParamValue | None = Field(default=None, description="None when it could not be measured")
    passed: bool
    severity: Literal["error", "warning"] = "error"
    message: str = ""
    requirement_ids: list[Id] = Field(default_factory=list)
    joint_id: Id | None = None
    refs: list[str] = Field(default_factory=list, description="Component refs or instance ids concerned")


class SimMarker(Model):
    """A point of interest on the timeline."""

    t: Duration
    kind: Literal["stall", "collision"]
    message: str = ""
    ref: str | None = Field(default=None, description="Joint, actuator, instance or component concerned")


class CalcStep(Model):
    title: str
    formula: str
    substitution: str = ""
    result: ParamValue
    source: str | None = Field(default=None, description="Reference for the formula")


class SimRun(Model):
    id: Id
    kind: SimKind
    title: str = ""
    inputs_hash: str = Field(description="Hash of everything that determines the result")
    design_hash: str | None = Field(default=None, description="Hash of the design that was simulated")
    parameters: Params = Field(default_factory=dict)
    status: Literal["running", "completed", "failed", "cancelled"]
    verdict: Literal["pass", "fail", "warn"] | None = None
    results_ref: RelPath | None = None
    checks: list[SimCheck] = Field(default_factory=list)
    derivation: list[CalcStep] = Field(default_factory=list)
    markers: list[SimMarker] = Field(default_factory=list)
    assumptions: list[str] = Field(default_factory=list)
    error: str | None = None
    created_at: AwareDatetime = Field(default_factory=utcnow)
    completed_at: AwareDatetime | None = None

    @model_validator(mode="after")
    def _honest(self) -> Self:
        if self.verdict == "pass":
            if self.status != "completed":
                raise ValueError("only a completed run can have verdict 'pass'")
            if any(not c.passed and c.severity == "error" for c in self.checks):
                raise ValueError("verdict 'pass' contradicts a failed check")
        return self


# --- Mechanical -----------------------------------------------------------------------------------


class Inertia(Model):
    """Symmetric inertia tensor about the centre of mass."""

    ixx: FiniteFloat
    iyy: FiniteFloat
    izz: FiniteFloat
    ixy: FiniteFloat = 0.0
    ixz: FiniteFloat = 0.0
    iyz: FiniteFloat = 0.0
    unit: str = "kg*m^2"

    @model_validator(mode="after")
    def _unit(self) -> Self:
        if not Quantity(value=1, unit=self.unit).is_compatible("kg*m^2"):
            raise ValueError(f"{self.unit!r} is not a unit of inertia")
        return self


class BoundingBox(Model):
    min: LengthVec3
    max: LengthVec3


class PartExports(Model):
    step: RelPath | None = None
    stl: RelPath | None = None
    glb: RelPath | None = None


class PartHole(Model):
    """A round hole that a fastening needs, in the coordinates of the part."""

    fastening: Id
    diameter: Length
    start: LengthVec3
    end: LengthVec3


class PartSnap(Model):
    """A flat outline, swept sideways, that a snap-fit adds to a part or cuts out of it. In the coordinates of
    the part."""

    fastening: Id
    add: bool = Field(description="A hook that is added, or else a slot that is cut")
    outline: Annotated[list[LengthVec3], Field(min_length=3)]
    sweep: LengthVec3 = Field(description="From the outline to its copy on the other side")


class Piece(Model):
    """Which slice of another part this part is. Both have the same coordinates."""

    of: Id = Field(description="The whole part, which is no longer in the assembly itself")
    number: Annotated[int, Field(ge=1)]
    count: Annotated[int, Field(ge=2)]
    axis: Literal["x", "y", "z"]
    low: Length | None = Field(default=None, description="Where it begins; none at the end of the part")
    high: Length | None = None
    pin_diameter: Length | None = Field(default=None, description="Of the pins that line the pieces up")


class Spot(Model):
    """A place on the surface of a part, such as one that the user pointed at. In the part's coordinates."""

    part_id: Id
    instance_id: Id | None = None
    part_name: str
    kind: Literal["flat", "hole", "round", "rounded_edge", "curved"]
    description: str = Field(description="In words, for example 'hole, 3.4 mm wide and 3 mm long'")
    point: LengthVec3
    normal: Vec3 = Field(description="Direction out of the material")
    diameter: Length | None = None
    thickness: Length | None = Field(default=None, description="Material straight behind a flat face")
    joint: Id | None = Field(default=None, description="The joint that made this hole, hook or slot")


def _unit_length(vector: list[float], what: str) -> None:
    if not math.isclose(math.hypot(*vector), 1.0, abs_tol=1e-3):
        raise ValueError(f"{what} must have length 1")


class Transform(Model):
    """Pose in the parent frame. Right-handed, Z-up."""

    translation: LengthVec3 = Field(default_factory=lambda: QuantityVec3.of(0, 0, 0, "mm"))
    rotation: Annotated[list[FiniteFloat], Field(min_length=4, max_length=4)] = Field(
        default_factory=lambda: [1.0, 0.0, 0.0, 0.0], description="Unit quaternion w, x, y, z"
    )

    @model_validator(mode="after")
    def _normalised(self) -> Self:
        _unit_length(self.rotation, "rotation quaternion")
        return self


WhichEdges = Literal["all", "top", "bottom", "upright"]


class EdgeWork(Model):
    """Edges of a part that are rounded or bevelled. They are found again whenever the part is made anew."""

    which: WhichEdges = Field(description="As the part itself stands, before it is turned in the assembly")
    kind: Literal["round", "bevel"] = "round"
    size: Length = Field(description="The radius, or how far the bevel goes in")


Side = Literal["+x", "-x", "+y", "-y", "+z", "-z"]


class Hollow(Model):
    """Only the walls of a part are left. It is done again whenever the part is made anew."""

    wall: Length = Field(description="How thick the walls stay")
    open: Annotated[list[Side], Field(max_length=5)] = Field(
        default_factory=list,
        description="Sides without a wall, such as +z for the top. Empty: closed all around",
    )


CombineWay = Literal["join", "cut", "overlap"]


class Combined(Model):
    """Two parts that this one is made of. They stay in the project, so that their sizes can still change."""

    way: CombineWay = Field(description="cut: the first without the second. overlap: what both share")
    first: Id = Field(description="Part whose coordinates and place the combined one has")
    second: Id
    place: Transform = Field(description="Of the second, in the coordinates of the first")
    gap: Length = Field(description="Room that a cut leaves around the second")
    kept: bool = Field(description="The second is still in the assembly as well")
    first_instance: Id | None = Field(default=None, description="Where the first was in the assembly")
    second_instance: Id | None = None
    held: "list[Joint]" = Field(
        default_factory=list, description="Fixed joints between the two, which come back with take apart"
    )
    also: "list[PartInstance]" = Field(
        default_factory=list,
        description="More copies of the second, with their places in the coordinates of the first",
    )
    written: bool = Field(
        default=False, description="The second is letters, which stay on their face when a size changes"
    )
    below: int | None = Field(
        default=None, description="Letters: how many faces of the first lie further out than theirs"
    )
    layers: int | None = Field(
        default=None, description="Letters: how many layers of the first lie on the line through their middle"
    )


class Part(Model):
    id: Id
    name: str
    script_path: RelPath | None = None
    generator: str | None = Field(default=None, description="Standard-library generator, if one made it")
    file: RelPath | None = Field(
        default=None, description="The user's own STEP model or SVG drawing, if it is made from one"
    )
    component_id: Id | None = Field(default=None, description="Parts-library component, for bought parts")
    parameters: Params = Field(default_factory=dict)
    material: str | None = None
    mass: Mass | None = None
    center_of_mass: LengthVec3 | None = None
    inertia: Inertia | None = None
    bounding_box: BoundingBox | None = None
    mirrored: bool = Field(
        default=False, description="The mirror image, left and right swapped (x becomes -x), of what makes it"
    )
    edges: list[EdgeWork] = Field(default_factory=list, description="Worked on before holes are cut")
    hollow: Hollow | None = Field(default=None, description="Hollowed out after the edges, before the holes")
    holes: list[PartHole] = Field(default_factory=list, description="Cut after the part is built")
    snaps: list[PartSnap] = Field(
        default_factory=list, description="Hooks and slots of snap-fits, made after the holes"
    )
    piece: Piece | None = Field(default=None, description="Set if it is cut from another part")
    combined: Combined | None = Field(default=None, description="Set if it is made of two other parts")
    exports: PartExports = Field(default_factory=PartExports)


class PartVariant(Model):
    """One version of a part that the user can choose. It is built, but not part of the design."""

    id: Id
    title: str
    summary: str = ""
    pros: list[str] = Field(default_factory=list)
    cons: list[str] = Field(default_factory=list)
    parameters: Params = Field(default_factory=dict)
    material: str | None = None
    mass: Mass
    bounding_box: BoundingBox
    glb: RelPath


class PartVariants(Model):
    """Versions of one part, offered to the user. Choosing one changes the part and approves nothing."""

    id: Id
    part_id: Id
    question: str = ""
    variants: Annotated[list[PartVariant], Field(min_length=2, max_length=3)]
    recommended_id: Id | None = None
    status: Literal["open", "picked", "declined"] = "open"
    picked_id: Id | None = None
    comment: str | None = Field(default=None, description="What the user said when choosing")
    created_at: AwareDatetime = Field(default_factory=utcnow)

    @model_validator(mode="after")
    def _ids(self) -> Self:
        known = _require_unique("variant id", (v.id for v in self.variants))
        _require_known("recommended variant", self.recommended_id, known)
        _require_known("picked variant", self.picked_id, known)
        return self


class PartInstance(Model):
    id: Id
    part_id: Id
    transform: Transform = Field(default_factory=Transform)


class JointLimits(Model):
    """Travel limits: angles for revolute joints, lengths for prismatic ones."""

    lower: Quantity
    upper: Quantity


class Joint(Model):
    """A connection between instances, or (gear, screw, belt) a coupling between two joints."""

    id: Id
    kind: Literal["revolute", "prismatic", "fixed", "gear", "screw", "belt"]
    parent: Id | None = Field(default=None, description="Instance id; None means the ground")
    child: Id | None = Field(default=None, description="Instance id; required unless this is a coupling")
    origin: LengthVec3 = Field(
        default_factory=lambda: QuantityVec3.of(0, 0, 0, "mm"),
        description="Point on the axis, in the assembly frame at the home pose",
    )
    axis: Vec3 = Field(
        default_factory=lambda: [0.0, 0.0, 1.0],
        description="Unit vector, in the assembly frame at the home pose",
    )
    limits: JointLimits | None = None
    damping: Quantity | None = None
    friction: Quantity | None = Field(default=None, description="Dry friction torque or force")
    driver_joint_id: Id | None = Field(default=None, description="Couplings: the input joint")
    driven_joint_id: Id | None = Field(default=None, description="Couplings: the output joint")
    ratio: FiniteFloat | None = Field(
        default=None, description="gear, belt: driver speed / driven speed; negative reverses direction"
    )
    lead: Length | None = Field(default=None, description="screw: travel per driver revolution")
    backlash: Quantity | None = Field(
        default=None,
        description="Couplings: play at the output, an angle for gear and belt, a length for screw",
    )
    efficiency: Annotated[float, Field(gt=0, le=1)] = 1.0

    @model_validator(mode="after")
    def _shape(self) -> Self:
        _unit_length(self.axis, "axis")
        if self.kind in ("gear", "screw", "belt"):
            if not self.driver_joint_id or not self.driven_joint_id:
                raise ValueError(f"a {self.kind} joint needs driver_joint_id and driven_joint_id")
            if self.kind == "screw" and self.lead is None:
                raise ValueError("a screw joint needs a lead")
            if self.kind != "screw" and not self.ratio:
                raise ValueError(f"a {self.kind} joint needs a non-zero ratio")
        elif self.child is None:
            raise ValueError(f"a {self.kind} joint needs a child instance")
        if self.backlash and not self.backlash.is_compatible("mm" if self.kind == "screw" else "rad"):
            raise ValueError("backlash must be a length for screw joints and an angle otherwise")
        if self.limits:
            unit = "mm" if self.kind == "prismatic" else "rad"
            if self.limits.lower.m_as(unit) > self.limits.upper.m_as(unit):
                raise ValueError("limits.lower is above limits.upper")
        return self


class TorqueSpeedPoint(Model):
    speed: AngularSpeed
    torque: Torque


class Actuator(Model):
    """A motor driving a joint. Torque and speed are at the motor shaft, before `gear_ratio`."""

    id: Id
    joint_id: Id
    kind: Literal["dc_brushed", "bldc", "stepper", "hobby_servo", "smart_servo", "linear"]
    component_id: Id | None = Field(default=None, description="Motor in the parts library")
    circuit_ref: Ref | None = Field(default=None, description="The same motor in the circuit")
    control: Literal["position", "velocity", "torque"] = "position"
    gear_ratio: Annotated[float, Field(gt=0)] = 1.0
    rotor_inertia: MomentOfInertia | None = Field(default=None, description="At the motor shaft")
    gear_efficiency: Annotated[float, Field(gt=0, le=1)] = 1.0
    torque_speed_curve: list[TorqueSpeedPoint] = Field(
        default_factory=list, description="Available torque against speed, by increasing speed"
    )
    max_force: Quantity | None = Field(default=None, description="Linear actuators only")
    max_speed: Quantity | None = Field(default=None, description="Linear actuators only")


class Load(Model):
    id: Id
    instance_id: Id
    kind: Literal["force", "torque", "payload"]
    magnitude: Quantity = Field(description="Force, torque, or mass for a payload")
    direction: Vec3 | None = Field(default=None, description="Unit vector; not used by payloads")
    point: LengthVec3 | None = Field(default=None, description="Point of application, instance frame")

    @model_validator(mode="after")
    def _shape(self) -> Self:
        unit = {"force": "N", "torque": "N*m", "payload": "kg"}[self.kind]
        if not self.magnitude.is_compatible(unit):
            raise ValueError(f"a {self.kind} load needs a unit compatible with {unit}")
        if self.kind != "payload":
            if self.direction is None:
                raise ValueError(f"a {self.kind} load needs a direction")
            _unit_length(self.direction, "direction")
        return self


class Assembly(Model):
    name: str = "main"
    instances: list[PartInstance] = Field(default_factory=list)
    joints: list[Joint] = Field(default_factory=list)
    actuators: list[Actuator] = Field(default_factory=list)
    loads: list[Load] = Field(default_factory=list)

    @model_validator(mode="after")
    def _references(self) -> Self:
        instances = _require_unique("instance id", (i.id for i in self.instances))
        joints = _require_unique("joint id", (j.id for j in self.joints))
        _require_unique("actuator id", (a.id for a in self.actuators))
        _require_unique("load id", (item.id for item in self.loads))
        for joint in self.joints:
            _require_known(f"instance in joint {joint.id!r}", joint.parent, instances)
            _require_known(f"instance in joint {joint.id!r}", joint.child, instances)
            _require_known(f"joint in joint {joint.id!r}", joint.driver_joint_id, joints)
            _require_known(f"joint in joint {joint.id!r}", joint.driven_joint_id, joints)
        for actuator in self.actuators:
            _require_known(f"joint in actuator {actuator.id!r}", actuator.joint_id, joints)
        for load in self.loads:
            _require_known(f"instance in load {load.id!r}", load.instance_id, instances)
        return self


# --- Questions ------------------------------------------------------------------------------------


class QuestionOption(Model):
    id: Id
    title: Annotated[str, Field(min_length=1)]
    summary: str = Field(default="", description="What it means for the design")
    pros: list[str] = Field(default_factory=list)
    cons: list[str] = Field(default_factory=list)


class Answer(Model):
    """What the user said: one of the options, their own words, or both."""

    option_id: Id | None = None
    text: str | None = None
    ts: AwareDatetime = Field(default_factory=utcnow)
    actor: Literal["user"] = "user"

    @model_validator(mode="after")
    def _says_something(self) -> Self:
        if self.option_id is None and not (self.text and self.text.strip()):
            raise ValueError("choose an option or write an answer")
        return self


class Question(Model):
    """The agent asks and only the user answers. It never approves a gate."""

    id: Id
    text: Annotated[str, Field(min_length=1)]
    context: str = Field(default="", description="Why it matters")
    options: Annotated[list[QuestionOption], Field(min_length=2, max_length=6)]
    recommended_option_id: Id | None = None
    recommendation: str = Field(default="", description="Why that option is recommended")
    status: Literal["open", "answered", "withdrawn"] = "open"
    answer: Answer | None = None
    created_at: AwareDatetime = Field(default_factory=utcnow)

    @model_validator(mode="after")
    def _options(self) -> Self:
        ids = _require_unique("option id", (o.id for o in self.options))
        _require_known("recommended option", self.recommended_option_id, ids)
        if (self.answer is not None) != (self.status == "answered"):
            raise ValueError("a question has an answer exactly when it is answered")
        if self.answer:
            _require_known("option in the answer", self.answer.option_id, ids)
        return self


# --- 3D printing ----------------------------------------------------------------------------------


class _Profile(Model):
    """A printer or material as the user has it."""

    id: Id
    name: Annotated[str, Field(min_length=1, max_length=80)]
    origin: Literal["preset", "custom"] = "custom"
    sources: list[str] = Field(default_factory=list, description="Where the numbers come from")
    unverified: list[str] = Field(default_factory=list, description="Fields that no source confirms")
    note: str = ""

    @model_validator(mode="after")
    def _known_fields(self) -> Self:
        for name in self.unverified:
            _require_known("field in unverified", name, set(type(self).model_fields))
        return self

    def _positive(self, *names: str) -> None:
        for name in names:
            value: Quantity | None = getattr(self, name)
            if value is not None and value.value <= 0:
                raise ValueError(f"{name} must be above 0")


class PrinterProfile(_Profile):
    """A 3D printer that melts filament. For a round bed, use the largest rectangle that fits in it."""

    bed_x: Length
    bed_y: Length
    height: Length = Field(description="Tallest print")
    nozzle: Length = Field(description="Diameter of the hole in the nozzle")
    layer_height: Length

    @model_validator(mode="after")
    def _sizes(self) -> Self:
        self._positive("bed_x", "bed_y", "height", "nozzle", "layer_height")
        return self


class MaterialProfile(_Profile):
    """A printing material, with what a design has to respect."""

    material: Annotated[str, Field(min_length=1)] = Field(description="Kind of plastic, such as pla")
    min_wall: Length
    clearance: Length = Field(description="Gap between printed parts that must move or fit together")
    density: Quantity
    shrinkage: Quantity | None = Field(default=None, description="In %. None if not known")
    max_overhang: Quantity = Field(
        description="Steepest overhang that prints without support; 0 deg is a wall, 90 deg a ceiling"
    )
    yield_strain: Quantity | None = Field(
        default=None,
        description="In %: how far a printed test piece stretches before it stays bent, along its layers. "
        "Snap-fits need it. None if not known",
    )
    yield_strain_source: str = Field(default="", description="Where that number comes from")

    @model_validator(mode="after")
    def _ranges(self) -> Self:
        self._positive("min_wall", "density")
        if self.clearance.value < 0:
            raise ValueError("clearance can't be negative")
        if not self.density.is_compatible("g/cm^3"):
            raise ValueError("density needs a unit such as g/cm^3")
        if not self.max_overhang.is_compatible("deg") or not 0 < self.max_overhang.m_as("deg") <= 90:
            raise ValueError("max_overhang must be an angle above 0 and up to 90 deg")
        if self.shrinkage and not (self.shrinkage.is_compatible("%") and 0 <= self.shrinkage.m_as("%") < 20):
            raise ValueError("shrinkage must be between 0 and 20 %")
        stretch = self.yield_strain
        if stretch and not (stretch.is_compatible("%") and 0 < stretch.m_as("%") <= 100):
            raise ValueError("yield_strain must be above 0 and up to 100 %")
        return self


class PartPrinting(Model):
    make: Literal["print", "buy"] | None = Field(default=None, description="None: Forge's own guess")
    material: MaterialProfile | None = Field(default=None, description="Instead of the project's material")


class PrintPlan(Model):
    """How the project's parts are made. It holds copies of the profiles, so it stays true when the user's
    settings change, and on another computer."""

    printer: PrinterProfile | None = None
    material: MaterialProfile | None = None
    chosen_by: Actor | None = Field(default=None, description="Who chose the printer and material last")
    parts: dict[Id, PartPrinting] = Field(default_factory=dict)


# --- Tool output ----------------------------------------------------------------------------------


class ImageRef(Model):
    """An image in a tool's output."""

    path: RelPath
    mime_type: Literal["image/png", "image/jpeg", "image/svg+xml"] = "image/png"
    caption: str = ""


# --- Events ---------------------------------------------------------------------------------------


class Event(Model):
    """Envelope. `data` follows the model `forge_core.event_types.EVENT_PAYLOADS[type]`."""

    seq: Annotated[int, Field(ge=1)]
    ts: AwareDatetime
    project_id: Id
    type: str
    actor: Actor
    data: dict[str, Any]
