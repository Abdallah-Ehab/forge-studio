import importlib.util
import json
from pathlib import Path
from typing import Any

import pytest
from forge_core import schemas as s
from forge_core.errors import ValidationFailed
from forge_core.event_types import EVENT_PAYLOADS, validate_payload
from forge_core.schema_export import export, exported_models, json_schemas, typescript
from forge_core.units import Quantity, q
from pydantic import ValidationError

_spec = importlib.util.spec_from_file_location("core_samples", Path(__file__).with_name("samples.py"))
assert _spec and _spec.loader
_module = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_module)
SAMPLES: dict[str, Any] = _module.build()


@pytest.mark.parametrize("name", exported_models())
def test_round_trip(name: str) -> None:
    sample = SAMPLES[name]  # a KeyError means a new model needs a sample
    assert type(sample).model_validate_json(sample.model_dump_json()) == sample


@pytest.mark.parametrize("event_type", EVENT_PAYLOADS)
def test_event_payloads(event_type: str) -> None:
    sample = SAMPLES[EVENT_PAYLOADS[event_type].__name__]
    data = validate_payload(event_type, sample)
    assert validate_payload(event_type, json.loads(json.dumps(data))) == data


def test_bad_events_rejected() -> None:
    with pytest.raises(ValidationFailed):
        validate_payload("nope", {})
    with pytest.raises(ValidationFailed) as caught:
        validate_payload("circuit.component_removed", {"ref": "U1", "typo": 1})
    json.dumps(caught.value.to_dict())
    batch = SAMPLES["SimFrameBatch"].model_dump(mode="json")
    for bad in ({"frames": "AAAA"}, {"frames": "!"}, {"dt": 0}, {"channels": ["a", "a"]}):
        with pytest.raises(ValidationFailed):
            validate_payload("sim.frame_batch", batch | bad)


def test_param_value_keeps_type() -> None:
    params = s.ProposalOption.model_validate(
        {
            "id": "a",
            "title": "t",
            "params": {"i": 3, "f": 1.5, "b": True, "s": "x", "q": {"value": 1, "unit": "V"}},
        }
    ).params
    assert [type(v) for v in params.values()] == [int, float, bool, str, Quantity]


@pytest.mark.parametrize("value", ["../x", "a/b", ".hidden", "", "a b", "x\n"])
def test_unsafe_ids_rejected(value: str) -> None:
    with pytest.raises(ValidationError):
        s.Project(id=value, name="x")


def _circuit(**changes: Any) -> dict[str, Any]:
    return SAMPLES["Circuit"].model_dump(mode="json") | changes


@pytest.mark.parametrize(
    "changes",
    [
        {"nets": [{"name": "A", "pins": [{"ref": "U9", "pin": "1"}]}], "rails": []},
        {"nets": [{"name": "A", "pins": [{"ref": "U1", "pin": "zz"}]}], "rails": []},
        {"nets": [{"name": n, "pins": [{"ref": "U1", "pin": "1"}]} for n in "AB"], "rails": []},
        {"nets": [{"name": "A"}, {"name": "A"}], "rails": []},
        {"rails": [{"net": "zz", "voltage": {"value": 5, "unit": "V"}}]},
    ],
)
def test_circuit_references(changes: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        s.Circuit.model_validate(_circuit(**changes))


def test_duplicate_pins_and_bad_refs_rejected() -> None:
    with pytest.raises(ValidationError):
        s.ComponentInstance(ref="U1", component_id="x", pins=[s.Pin(id="1"), s.Pin(id="1")])
    with pytest.raises(ValidationError):
        s.ComponentInstance(ref="U1.A", component_id="x")


def test_design_hash_ignores_layout() -> None:
    circuit = SAMPLES["Circuit"]
    moved = circuit.model_copy(deep=True)
    moved.components[0].position = None
    moved.nets[0].route = []
    assert moved.design_hash() == circuit.design_hash()
    moved.components[0].value = q("22 kohm")
    assert moved.design_hash() != circuit.design_hash()


def test_dishonest_verdict_rejected() -> None:
    failed = s.SimCheck(name="x", expected=1, actual=2, passed=False)
    for extra in ({"status": "completed", "checks": [failed]}, {"status": "failed"}):
        with pytest.raises(ValidationError):
            s.SimRun.model_validate(
                {"id": "r", "kind": "mujoco", "inputs_hash": "h", "verdict": "pass", **extra}
            )


def test_joint_rules() -> None:
    for bad in (
        {"kind": "revolute"},
        {"kind": "gear", "driver_joint_id": "a", "driven_joint_id": "b"},
        {"kind": "revolute", "child": "c", "axis": [0, 0, 2]},
        {
            "kind": "screw",
            "driver_joint_id": "a",
            "driven_joint_id": "b",
            "lead": q("8 mm"),
            "backlash": q("1 deg"),
        },
        {"kind": "prismatic", "child": "c", "limits": {"lower": q("0 deg"), "upper": q("1 deg")}},
    ):
        with pytest.raises(ValidationError):
            s.Joint.model_validate({"id": "j", **bad})


def test_export_is_deterministic(tmp_path: Path) -> None:
    (tmp_path / "Removed.json").write_text("{}")
    export(tmp_path, tmp_path / "ts")
    first = {p.name: p.read_text() for p in tmp_path.rglob("*.*") if p.is_file()}
    assert "Removed.json" not in first
    assert {k: v for k, v in first.items() if k.endswith(".json")} == json_schemas()
    assert first["forge.ts"] == typescript()


def test_committed_schemas_are_current() -> None:
    folder = Path(__file__).resolve().parents[3] / "schemas"
    assert {p.name: p.read_text() for p in folder.glob("*.json")} == json_schemas(), (
        "run `forge schemas export`"
    )
