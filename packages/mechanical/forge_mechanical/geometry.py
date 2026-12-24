"""Mass properties, meshes, transforms and exports. Shapes are build123d, Z-up, in mm."""

import json
import struct
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
from build123d import Location, export_brep, export_step, export_stl, import_brep
from build123d.topology import Shape
from forge_core.errors import ValidationFailed
from forge_core.files import write_bytes_atomic
from forge_core.schemas import Assembly, BoundingBox, Inertia, Transform
from forge_core.units import Quantity, QuantityVec3, q
from nanocct.BRepGProp import BRepGProp
from nanocct.gp import gp_Mat, gp_Quaternion, gp_Trsf, gp_Vec
from nanocct.GProp import GProp_GProps

MM = 1e-3
# Rows map Forge (x, y, z) to glTF (x, z, -y).
Z_UP_TO_Y_UP = np.array([[1.0, 0, 0], [0, 0, 1], [0, -1, 0]])

# Nominal solid densities in g/cm^3. Real values vary by grade, and prints are rarely fully dense.
DENSITIES = {
    "abs": 1.04,
    "acrylic": 1.18,
    "aluminium": 2.70,
    "brass": 8.50,
    "circuit_board": 1.85,
    "nylon": 1.14,
    "petg": 1.27,
    "pla": 1.24,
    "rubber": 1.20,
    "stainless_steel": 8.00,
    "steel": 7.85,
}

PALETTE = [(91, 155, 213), (237, 151, 72), (112, 184, 120), (214, 107, 111), (160, 130, 200),
           (196, 170, 90), (90, 185, 185), (200, 130, 170)]  # fmt: skip


def density_of(material: str) -> Quantity:
    if material not in DENSITIES:
        raise ValidationFailed(f"unknown material {material!r}", {"known": sorted(DENSITIES)})
    return q(DENSITIES[material], "g/cm^3")


def mm_vector(v: Any) -> QuantityVec3:
    x, y, z = (float(c) for c in v)
    return QuantityVec3.of(x, y, z, "mm")


# --- Mass properties ------------------------------------------------------------------------------


@dataclass(frozen=True)
class MassProperties:
    mass: Quantity
    center_of_mass: QuantityVec3
    inertia: Inertia  # tensor elements about the centre of mass, along the part axes
    volume: Quantity


def mass_properties(shape: Shape, density: Quantity, mass: Quantity | None = None) -> MassProperties:
    """Exact properties of a uniform solid. A known `mass` replaces the computed one and scales inertia."""
    props = GProp_GProps()
    BRepGProp.VolumeProperties_s(shape.wrapped, props)
    volume = props.Mass()  # mm^3
    if volume <= 0:
        raise ValidationFailed("the shape has no volume")
    kg = mass.m_as("kg") if mass else volume * density.m_as("kg/mm^3")
    if kg <= 0:
        raise ValidationFailed("mass must be positive")
    centre = props.CentreOfMass()
    tensor = props.MatrixOfInertia()
    scale = kg / volume * MM**2  # mm^5 -> kg*m^2

    def i(row: int, column: int) -> float:
        return tensor.Value(row, column) * scale

    return MassProperties(
        mass=q(kg * 1000, "g"),
        center_of_mass=QuantityVec3.of(centre.X(), centre.Y(), centre.Z(), "mm"),
        inertia=Inertia(ixx=i(1, 1), iyy=i(2, 2), izz=i(3, 3), ixy=i(1, 2), ixz=i(1, 3), iyz=i(2, 3)),
        volume=q(volume, "mm^3"),
    )


def bounding_box(shape: Shape) -> BoundingBox:
    box = shape.bounding_box()
    return BoundingBox(
        min=QuantityVec3.of(box.min.X, box.min.Y, box.min.Z, "mm"),
        max=QuantityVec3.of(box.max.X, box.max.Y, box.max.Z, "mm"),
    )


# --- Transforms (4x4 matrices, mm) ----------------------------------------------------------------


def rotation_matrix(quaternion: list[float]) -> np.ndarray:
    """3x3 rotation from a w, x, y, z quaternion."""
    w, x, y, z = np.array(quaternion) / np.linalg.norm(quaternion)
    return np.array(
        [
            [1 - 2 * (y * y + z * z), 2 * (x * y - w * z), 2 * (x * z + w * y)],
            [2 * (x * y + w * z), 1 - 2 * (x * x + z * z), 2 * (y * z - w * x)],
            [2 * (x * z - w * y), 2 * (y * z + w * x), 1 - 2 * (x * x + y * y)],
        ]
    )


def to_matrix(transform: Transform) -> np.ndarray:
    out = np.eye(4)
    out[:3, :3] = rotation_matrix(transform.rotation)
    out[:3, 3] = transform.translation.m_as("mm")
    return out


def from_matrix(matrix: np.ndarray) -> Transform:
    q = to_location(matrix).wrapped.Transformation().GetRotation()
    turn = np.array([q.W(), q.X(), q.Y(), q.Z()])
    turn = turn / np.linalg.norm(turn)
    return Transform(translation=mm_vector(matrix[:3, 3].round(6)), rotation=[float(v) for v in turn])


def to_location(matrix: np.ndarray) -> Location:
    trsf = gp_Trsf()
    r = matrix[:3, :3]
    mat = gp_Mat(*(float(v) for v in r.reshape(-1)))
    trsf.SetRotation(gp_Quaternion(mat))
    trsf.SetTranslationPart(gp_Vec(*(float(v) for v in matrix[:3, 3])))
    return Location(trsf)


def placed(shape: Shape, matrix: np.ndarray) -> Shape:
    return shape.moved(to_location(matrix))


# --- Meshes ---------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Mesh:
    vertices: np.ndarray  # (n, 3) mm
    normals: np.ndarray  # (n, 3)
    triangles: np.ndarray  # (m, 3)
    faces: np.ndarray  # (m,) index of the CAD face each triangle belongs to


def tessellate(shape: Shape, tolerance: float = 0.05, angle: float = 0.25) -> Mesh:
    """Triangulate face by face, so that normals are smooth within a face and edges stay sharp."""
    vertices, normals, triangles, faces, offset = [], [], [], [], 0
    for index, face in enumerate(shape.faces()):
        points, corners = face.tessellate(tolerance, angle)
        if not corners:
            continue
        v, t = np.array([tuple(p) for p in points]), np.array(corners)
        cross = np.cross(v[t[:, 1]] - v[t[:, 0]], v[t[:, 2]] - v[t[:, 0]])
        n = np.zeros_like(v)
        for k in range(3):
            np.add.at(n, t[:, k], cross)
        length = np.linalg.norm(n, axis=1, keepdims=True)
        vertices.append(v)
        normals.append(n / np.where(length > 0, length, 1))
        triangles.append(t + offset)
        faces.append(np.full(len(t), index))
        offset += len(v)
    return Mesh(np.vstack(vertices), np.vstack(normals), np.vstack(triangles), np.concatenate(faces))


# --- Files ----------------------------------------------------------------------------------------


def save_shape(shape: Shape, path: Path) -> None:
    export_brep(shape, str(path))


def load_shape(path: Path) -> Shape:
    return import_brep(str(path))


def write_step(shape: Shape, path: Path) -> None:
    if not export_step(shape, str(path)):
        raise ValidationFailed("STEP export failed")


def write_stl(shape: Shape, path: Path) -> None:
    if not export_stl(shape, str(path), tolerance=0.02, angular_tolerance=0.15):
        raise ValidationFailed("STL export failed")


@dataclass(frozen=True)
class GlbNode:
    part_id: str
    matrix: np.ndarray  # Forge frame, mm
    instance_id: str | None = None


def write_glb(meshes: Mapping[str, Mesh], nodes: list[GlbNode], path: Path) -> None:
    """GLB in metres, Y-up, with ids in each node's extras. Instances share their part's mesh."""
    blob = bytearray()
    views: list[dict[str, Any]] = []
    accessors: list[dict[str, Any]] = []
    out_meshes: list[dict[str, Any]] = []

    def accessor(a: np.ndarray, component: int, kind: str, target: int, bounds: bool = False) -> int:
        data = a.tobytes()
        views.append({"buffer": 0, "byteOffset": len(blob), "byteLength": len(data), "target": target})
        blob.extend(data)
        entry = {"bufferView": len(views) - 1, "componentType": component, "count": len(a), "type": kind}
        if bounds:
            entry |= {"min": a.min(axis=0).tolist(), "max": a.max(axis=0).tolist()}
        accessors.append(entry)
        return len(accessors) - 1

    index: dict[str, int] = {}
    for part_id, mesh in meshes.items():
        position = (mesh.vertices @ Z_UP_TO_Y_UP.T * MM).astype("<f4")
        normal = (mesh.normals @ Z_UP_TO_Y_UP.T).astype("<f4")
        attributes = {
            "POSITION": accessor(position, 5126, "VEC3", 34962, bounds=True),
            "NORMAL": accessor(normal, 5126, "VEC3", 34962),
        }
        indices = accessor(mesh.triangles.astype("<u4").reshape(-1), 5125, "SCALAR", 34963)
        index[part_id] = len(out_meshes)
        primitive = {"attributes": attributes, "indices": indices, "material": len(out_meshes)}
        out_meshes.append({"name": part_id, "primitives": [primitive]})

    materials = [
        {
            "name": part_id,
            "pbrMetallicRoughness": {
                "baseColorFactor": [*((c / 255) ** 2.2 for c in PALETTE[i % len(PALETTE)]), 1.0],
                "metallicFactor": 0.1,
                "roughnessFactor": 0.6,
            },
        }
        for i, part_id in enumerate(meshes)
    ]
    out_nodes = []
    for node in nodes:
        m = np.eye(4)
        m[:3, :3] = Z_UP_TO_Y_UP @ node.matrix[:3, :3] @ Z_UP_TO_Y_UP.T
        m[:3, 3] = Z_UP_TO_Y_UP @ node.matrix[:3, 3] * MM
        extras = {"part_id": node.part_id}
        if node.instance_id:
            extras["instance_id"] = node.instance_id
        out_nodes.append(
            {
                "name": node.instance_id or node.part_id,
                "mesh": index[node.part_id],
                "matrix": m.T.reshape(-1).tolist(),  # column-major
                "extras": extras,
            }
        )
    document = {
        "asset": {"version": "2.0", "generator": "forge"},
        "scene": 0,
        "scenes": [{"nodes": list(range(len(out_nodes)))}],
        "nodes": out_nodes,
        "meshes": out_meshes,
        "materials": materials,
        "accessors": accessors,
        "bufferViews": views,
        "buffers": [{"byteLength": len(blob)}],
    }
    text = json.dumps(document, separators=(",", ":")).encode()
    text += b" " * (-len(text) % 4)
    blob.extend(b"\0" * (-len(blob) % 4))
    head = struct.pack("<4sII", b"glTF", 2, 12 + 8 + len(text) + 8 + len(blob))
    head += struct.pack("<I4s", len(text), b"JSON") + text
    # The page may be loading the old one just now.
    write_bytes_atomic(path, head + struct.pack("<I4s", len(blob), b"BIN\0") + bytes(blob))


def write_assembly_glb(assembly: Assembly, shapes: Mapping[str, Shape], path: Path) -> None:
    used = dict.fromkeys(i.part_id for i in assembly.instances)
    nodes = [GlbNode(i.part_id, to_matrix(i.transform), i.id) for i in assembly.instances]
    write_glb({part_id: tessellate(shapes[part_id]) for part_id in used}, nodes, path)
