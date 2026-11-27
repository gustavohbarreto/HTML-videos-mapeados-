"""Local projects and immutable version snapshots."""
import copy
import hashlib
import json
import os
import shutil
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from threading import RLock
from uuid import UUID, uuid4

from . import photometry

ROOT = Path(__file__).resolve().parents[1]
SKILL = ROOT / "skills/video-reconstruction-master/SKILL.md"
ROLES = ("initial", "peak", "final", "video")
MEDIA = {"video": "source", "character": "character", "reference": "references", "comparison": "comparison"}


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def identifier(value):
    if str(UUID(value)) != value:
        raise ValueError("Identificador inválido.")
    return value


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def write(path, obj):
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=path.parent, delete=False
    ) as stream:
        temporary = Path(stream.name)
        try:
            json.dump(obj, stream, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
            stream.flush()
            os.fsync(stream.fileno())
            stream.close()
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


class Store:
    def __init__(self, directory):
        self.root = Path(directory).resolve()
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        attributes = self.root.stat()
        if attributes.st_uid != os.getuid() or attributes.st_mode & 0o077:
            raise PermissionError("Use um diretório de dados privado, pertencente ao usuário da instalação (modo 700).")
        (self.root / "projects").mkdir(exist_ok=True, mode=0o700)
        self.lock = RLock()
        self.original = SKILL.read_bytes().decode("utf-8")
        self.protocol_hash = hashlib.sha256(SKILL.read_bytes()).hexdigest()

    def folder(self, project_id):
        path = self.root / "projects" / identifier(project_id)
        if not path.is_dir():
            raise FileNotFoundError("Projeto não encontrado.")
        return path

    def load(self, project_id):
        with self.lock:
            project = read(self.folder(project_id) / "project.json")
            legacy = [role for role, entry in project["prompts"].items() if any(
                version["number"] == entry["active"] and version.get("photometry_protocol") != photometry.REVISION
                for version in entry["versions"]
            )]
            if legacy:
                project["stale"] = list(dict.fromkeys(project["stale"] + legacy))
            return project

    def save(self, project):
        with self.lock:
            project["updated"] = now()
            write(self.folder(project["id"]) / "project.json", project)

    def list(self):
        keys = ("id", "name", "created", "updated", "status", "source")
        with self.lock:
            result = [
                {key: state[key] for key in keys}
                for path in (self.root / "projects").glob("*/project.json")
                if (state := read(path))
            ]
        return sorted(result, key=lambda item: item["updated"], reverse=True)

    def create(self, name):
        project_id = str(uuid4())
        with self.lock:
            folder = self.root / "projects" / project_id
            folder.mkdir(mode=0o700)
            self.save({
                "id": project_id, "name": name, "created": now(), "source": None,
                "character": None, "extra_references": [], "intent": "", "comparisons": [], "status": "empty",
                "stage": "", "progress": None, "error": None, "analysis": None,
                "selection": None, "prompts": {}, "history": [], "rules": [],
                "proposals": [], "stale": [],
            })
        return self.load(project_id)

    def duplicate(self, project):
        duplicate = str(uuid4())
        with self.lock:
            destination = self.root / "projects" / duplicate
            try:
                shutil.copytree(self.folder(project["id"]), destination)
                clone = copy.deepcopy(project)
                clone.update(id=duplicate, name=project["name"][:110] + " (cópia)", created=now())
                self.save(clone)
                return clone
            except Exception:
                shutil.rmtree(destination, ignore_errors=True)
                raise

    def skill(self):
        with self.lock:
            path = self.root / "skill.json"
            versions = read(path) if path.exists() else [
                {"version": 1, "date": None, "reason": "Skill original", "rules": []}
            ]
            latest = versions[-1]["rules"]
            if {r["id"] for r in latest if r.get("mandatory") and r["enabled"]} != photometry.RULE_IDS:
                date = now()
                versions.append({"version": len(versions) + 1, "date": date,
                                 "reason": "Protocolo fotométrico aprovado pelo proprietário",
                                 "rules": [rule for rule in latest if rule["id"] not in photometry.RULE_IDS]
                                 + photometry.permanent_rules(date)})
                write(path, versions)
            return {"original": self.original, "hash": self.protocol_hash, "versions": versions,
                    "active": versions[-1]}

    def save_rules(self, rules, reason):
        with self.lock:
            versions = self.skill()["versions"]
            permanent = [rule for rule in versions[-1]["rules"] if rule["id"] in photometry.RULE_IDS]
            rules = [rule for rule in rules if rule["id"] not in photometry.RULE_IDS] + permanent
            versions.append({"version": len(versions) + 1, "date": now(), "reason": reason,
                             "rules": copy.deepcopy(rules)})
            write(self.root / "skill.json", versions)
            return versions[-1]
