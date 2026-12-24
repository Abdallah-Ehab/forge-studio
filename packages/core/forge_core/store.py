"""Project folders on disk. Files are the shared truth between processes."""

import json
import logging
import os
import re
import shutil
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, TypeAdapter, ValidationError

from forge_core.errors import NotFound, ValidationFailed
from forge_core.events import EventLog
from forge_core.files import file_lock, write_text_atomic
from forge_core.schemas import (
    Actor,
    Assembly,
    Circuit,
    Decision,
    Id,
    Part,
    PrintPlan,
    Project,
    Proposal,
    Question,
    Requirement,
    SimKind,
    SimRun,
    utcnow,
)

log = logging.getLogger(__name__)

PROJECT_FILE = "forge.project.yaml"
_PROTECTED = {PROJECT_FILE, "decisions.log.jsonl", "events.jsonl", "proposals", "questions", ".forge"}
_FOLDERS = (
    "concepts",
    "electronics/kicad",
    "electronics/sim",
    "mechanical/parts",
    "mechanical/exports",
    "mechanical/sim",
    "calcs",
    "firmware",
    "outputs",
    "proposals",
)
_ID = TypeAdapter(Id)


def _check_id(value: str, what: str) -> str:
    try:
        return _ID.validate_python(value)
    except ValidationError as exc:
        raise ValidationFailed(f"invalid {what} id {value!r}") from exc


def _parse[M: BaseModel](model: type[M], raw: Any, path: Path) -> M:
    try:
        return model.model_validate(raw)
    except ValidationError as exc:
        raise ValidationFailed(
            f"{path.name} is not a valid {model.__name__}",
            {"errors": exc.errors(include_url=False, include_context=False, include_input=False)},
        ) from exc


def _json(model: BaseModel) -> str:
    # Revalidate: entities are mutable, so an edit may have broken an invariant.
    checked = _parse(type(model), model.model_dump(), Path(type(model).__name__))
    return checked.model_dump_json(indent=2) + "\n"


class ProjectStore:
    """Load and save the entities of one project."""

    def __init__(self, root: Path) -> None:
        self.root = root.resolve()
        self.id = self.root.name
        self.events = EventLog(self.root / "events.jsonl", self.id)

    # --- Paths ---

    def resolve(self, *parts: str) -> Path:
        """A path inside the project. Raises ValidationFailed if it would escape, even via a symlink."""
        path = self.root.joinpath(*parts).resolve()
        if not path.is_relative_to(self.root):
            raise ValidationFailed("path is outside the project folder", {"path": "/".join(parts)})
        return path

    def artifact_path(self, *parts: str) -> Path:
        """Like `resolve`, for writing: creates the parent folder and refuses Forge's own state files."""
        path = self.resolve(*parts)
        relative = path.relative_to(self.root)
        if not relative.parts or relative.parts[0] in _PROTECTED:
            raise ValidationFailed("path is reserved for Forge", {"path": str(relative)})
        path.parent.mkdir(parents=True, exist_ok=True)
        return path

    def relative(self, path: Path) -> str:
        """The form used in schemas: relative to the project folder, with forward slashes."""
        return self.resolve(str(path)).relative_to(self.root).as_posix()

    @contextmanager
    def lock(self, name: str) -> Iterator[None]:
        """Cross-process lock. Not re-entrant: never nest the same name."""
        with file_lock(self.root / ".forge" / f"{_check_id(name, 'lock')}.lock"):
            yield

    def _load_json[M: BaseModel](self, model: type[M], path: Path, what: str) -> M:
        try:
            raw = json.loads(path.read_text())
        except FileNotFoundError:
            raise NotFound(f"{what} not found", {"project_id": self.id}) from None
        except ValueError as exc:
            raise ValidationFailed(f"{path.name} is not valid JSON") from exc
        return _parse(model, raw, path)

    # --- Project ---

    def load_project(self) -> Project:
        path = self.root / PROJECT_FILE
        try:
            raw = yaml.safe_load(path.read_text())
        except FileNotFoundError:
            raise NotFound(f"project {self.id!r} not found") from None
        except yaml.YAMLError as exc:
            raise ValidationFailed(f"{PROJECT_FILE} is not valid YAML") from exc
        return _parse(Project, raw, path)

    def _save_project(self, project: Project) -> None:
        project.updated_at = utcnow()
        data = json.loads(_json(project))
        write_text_atomic(self.root / PROJECT_FILE, yaml.safe_dump(data, sort_keys=False, allow_unicode=True))

    @contextmanager
    def edit_project(self) -> Iterator[Project]:
        """Read-modify-write under a lock. Nothing is saved if the block raises."""
        with self.lock("project"):
            project = self.load_project()
            yield project
            self._save_project(project)

    # --- Requirements ---

    def load_requirements(self) -> list[Requirement]:
        path = self.root / "requirements.yaml"
        if not path.exists():
            return []
        try:
            raw = yaml.safe_load(path.read_text())
            items = raw["requirements"]
        except (yaml.YAMLError, KeyError, TypeError) as exc:
            raise ValidationFailed("requirements.yaml needs a `requirements` list") from exc
        return [_parse(Requirement, item, path) for item in items or []]

    def save_requirements(self, requirements: Iterable[Requirement]) -> None:
        items = [json.loads(_json(r)) for r in requirements]
        ids = [item["id"] for item in items]
        if len(set(ids)) != len(ids):
            raise ValidationFailed("duplicate requirement id", {"ids": ids})
        text = yaml.safe_dump({"requirements": items}, sort_keys=False, allow_unicode=True)
        write_text_atomic(self.root / "requirements.yaml", text)

    # --- Proposals and decisions ---

    def load_proposal(self, proposal_id: str) -> Proposal:
        path = self.root / "proposals" / f"{_check_id(proposal_id, 'proposal')}.json"
        return self._load_json(Proposal, path, f"proposal {proposal_id!r}")

    def save_proposal(self, proposal: Proposal) -> None:
        """Save, and log every new state, so the decision log holds the full history."""
        text = _json(proposal)
        write_text_atomic(self.root / "proposals" / f"{proposal.id}.json", text)
        self._log_decision_line("proposal", json.loads(text))

    def list_proposals(self) -> list[Proposal]:
        paths = (self.root / "proposals").glob("*.json")
        return sorted((self.load_proposal(p.stem) for p in paths), key=lambda p: (p.created_at, p.id))

    def append_decision(self, decision: Decision) -> None:
        self._log_decision_line("decision", json.loads(_json(decision)))

    def _log_decision_line(self, kind: str, data: dict[str, Any]) -> None:
        with self.lock("decisions"), open(self.root / "decisions.log.jsonl", "a") as handle:
            handle.write(json.dumps({"kind": kind, kind: data}, ensure_ascii=False) + "\n")

    def list_decisions(self) -> list[Decision]:
        path = self.root / "decisions.log.jsonl"
        if not path.exists():
            return []
        rows = [json.loads(line) for line in path.read_text().splitlines() if line]
        return [_parse(Decision, row["decision"], path) for row in rows if row["kind"] == "decision"]

    # --- Questions to the user ---

    def load_question(self, question_id: str) -> Question:
        path = self.root / "questions" / f"{_check_id(question_id, 'question')}.json"
        return self._load_json(Question, path, f"question {question_id!r}")

    def save_question(self, question: Question) -> None:
        write_text_atomic(self.root / "questions" / f"{question.id}.json", _json(question))

    def list_questions(self) -> list[Question]:
        """All questions, oldest first."""
        paths = (self.root / "questions").glob("*.json")
        return sorted((self.load_question(p.stem) for p in paths), key=lambda x: (x.created_at, x.id))

    # --- Circuit and assembly ---

    @property
    def _circuit_path(self) -> Path:
        return self.root / "electronics" / "circuit.json"

    def load_circuit(self) -> Circuit:
        """The circuit; an empty one if none has been saved yet."""
        return (
            self._load_json(Circuit, self._circuit_path, "circuit")
            if self._circuit_path.exists()
            else Circuit()
        )

    @contextmanager
    def edit_circuit(self) -> Iterator[Circuit]:
        """Read-modify-write under a lock. Nothing is saved if the block raises."""
        with self.lock("circuit"):
            circuit = self.load_circuit()
            yield circuit
            write_text_atomic(self._circuit_path, _json(circuit))

    @property
    def _assembly_path(self) -> Path:
        return self.root / "mechanical" / "assembly.json"

    def load_assembly(self) -> Assembly:
        """The assembly; an empty one if none has been saved yet."""
        if not self._assembly_path.exists():
            return Assembly()
        return self._load_json(Assembly, self._assembly_path, "assembly")

    @contextmanager
    def edit_assembly(self) -> Iterator[Assembly]:
        """Read-modify-write under a lock. Nothing is saved if the block raises."""
        with self.lock("assembly"):
            assembly = self.load_assembly()
            yield assembly
            write_text_atomic(self._assembly_path, _json(assembly))

    # --- Parts (metadata next to the script: mechanical/parts/<id>.json and <id>.py) ---

    def load_part(self, part_id: str) -> Part:
        path = self.root / "mechanical" / "parts" / f"{_check_id(part_id, 'part')}.json"
        return self._load_json(Part, path, f"part {part_id!r}")

    def save_part(self, part: Part) -> None:
        write_text_atomic(self.root / "mechanical" / "parts" / f"{part.id}.json", _json(part))

    def list_parts(self) -> list[Part]:
        return [self.load_part(p.stem) for p in sorted((self.root / "mechanical" / "parts").glob("*.json"))]

    # --- 3D printing ---

    @property
    def _print_plan_path(self) -> Path:
        return self.root / "mechanical" / "print.json"

    def load_print_plan(self) -> PrintPlan:
        """Which printer and material the project uses; nothing is chosen until somebody does."""
        if not self._print_plan_path.exists():
            return PrintPlan()
        return self._load_json(PrintPlan, self._print_plan_path, "print plan")

    @contextmanager
    def edit_print_plan(self) -> Iterator[PrintPlan]:
        """Read-modify-write under a lock. Nothing is saved if the block raises."""
        with self.lock("print"):
            plan = self.load_print_plan()
            yield plan
            write_text_atomic(self._print_plan_path, _json(plan))

    # --- Simulation runs (<folder>/<run id>/run.json, results next to it) ---

    @staticmethod
    def _run_folder(kind: SimKind) -> str:
        if kind is SimKind.ENGCALC:
            return "calcs"
        return "mechanical/sim" if kind in (SimKind.MUJOCO, SimKind.GEOMETRY) else "electronics/sim"

    def run_path(self, run_id: str, kind: SimKind, *parts: str) -> Path:
        """Where a run keeps its files, e.g. `run_path(id, kind, "results.npz")`."""
        return self.artifact_path(self._run_folder(kind), _check_id(run_id, "run"), *parts)

    def save_run(self, run: SimRun) -> None:
        write_text_atomic(self.run_path(run.id, run.kind, "run.json"), _json(run))

    def load_run(self, run_id: str) -> SimRun:
        _check_id(run_id, "run")
        for kind in (SimKind.SPICE_OP, SimKind.MUJOCO, SimKind.ENGCALC):
            path = self.root / self._run_folder(kind) / run_id / "run.json"
            if path.exists():
                return self._load_json(SimRun, path, f"run {run_id!r}")
        raise NotFound(f"run {run_id!r} not found", {"project_id": self.id})

    def list_runs(self) -> list[SimRun]:
        """All runs, oldest first."""
        folders = ("calcs", "electronics/sim", "mechanical/sim")
        paths = [p for folder in folders for p in (self.root / folder).glob("*/run.json")]
        runs = [self._load_json(SimRun, p, "run") for p in paths]
        return sorted(runs, key=lambda r: (r.created_at, r.id))


def default_projects_dir() -> Path:
    return Path(os.environ.get("FORGE_PROJECTS_DIR") or "~/ForgeProjects").expanduser()


class Workspace:
    """The folder that holds all projects."""

    def __init__(self, root: Path | None = None) -> None:
        self.root = (root or default_projects_dir()).resolve()

    def create(
        self,
        name: str,
        description: str = "",
        actor: Actor = "user",
        fill: Callable[[ProjectStore, Project], Iterable[tuple[str, BaseModel]]] | None = None,
    ) -> ProjectStore:
        """Create a project folder. The id comes from the name, with a number added if it's taken.

        `fill` puts files into it and may change the project. It returns the events that tell a page about
        them. Nobody sees the project before that is done, and nothing is left if it fails.
        """
        slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:48].strip("-") or "project"
        self.root.mkdir(parents=True, exist_ok=True)
        number = 1
        while True:
            folder = self.root / (slug if number == 1 else f"{slug}-{number}")
            try:
                folder.mkdir()
                break
            except FileExistsError:
                number += 1
        try:
            for sub in _FOLDERS:
                (folder / sub).mkdir(parents=True)
            (folder / ".forge").mkdir()
            (folder / ".forge" / ".gitignore").write_text("*\n")
            store = ProjectStore(folder)
            project = Project(id=folder.name, name=name, description=description)
            events = list(fill(store, project)) if fill else []
            store.events.append("project.created", project, actor)
            for event_type, data in events:
                store.events.append(event_type, data, actor)
            store._save_project(project)  # last, because this file makes the folder a project
        except BaseException:
            shutil.rmtree(folder, ignore_errors=True)
            raise
        return store

    def open(self, project_id: str) -> ProjectStore:
        try:
            _check_id(project_id, "project")
        except ValidationFailed:
            raise NotFound(f"project {project_id!r} not found") from None
        folder = self.root / project_id
        if not (folder / PROJECT_FILE).is_file():
            raise NotFound(f"project {project_id!r} not found")
        return ProjectStore(folder)

    def list(self) -> list[Project]:
        """All readable projects, newest first. Unreadable ones are logged and left out."""
        projects = []
        for path in self.root.glob(f"*/{PROJECT_FILE}"):
            try:
                projects.append(ProjectStore(path.parent).load_project())
            except ValidationFailed as exc:
                log.warning("skipping %s: %s", path, exc.message)
        return sorted(projects, key=lambda p: (p.created_at, p.id), reverse=True)
