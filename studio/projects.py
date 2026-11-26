"""Project mutations and the resumable processing pipeline."""
import copy
import shutil
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event
from uuid import uuid4

from . import media, prompts
from .storage import ROLES, now, read, write

BUSY = {"queued", "running"}
VIDEO_EXTENSIONS = {".mp4", ".m4v", ".mov", ".webm", ".mkv", ".avi", ".mpg",
                    ".mpeg", ".ts", ".ogv", ".flv"}
STAGES = {
    "probe": "Verificando formato, faixas e timestamps",
    "measure": "Medindo mudanças visuais em todos os quadros",
    "audio": "Medindo níveis da faixa de áudio",
    "extract": "Extraindo referências em resolução original",
    "grid": "Construindo grade cronológica",
    "prompts": "Construindo e validando prompts locais",
    "done": "Análise local concluída",
}


class Conflict(Exception):
    pass


def text(value, limit, default=""):
    if value is None:
        return default
    if not isinstance(value, str) or len(value) > limit:
        raise ValueError("Texto inválido ou acima do limite permitido.")
    return value.strip()


def validate_targets(values, extra=()):
    if not isinstance(values, list) or any(not isinstance(role, str) or role not in (*ROLES, *extra)
                                           for role in values):
        raise ValueError("Alvos de revisão inválidos.")
    return list(dict.fromkeys(values))


class Projects:
    def __init__(self, store, executor=None):
        self.store = store
        self.jobs = {}
        self.owns_executor = executor is None
        self.executor = executor if executor is not None else ThreadPoolExecutor(max_workers=1)
        for item in store.list():
            if item["status"] in BUSY:
                project = store.load(item["id"])
                project.update(status="interrupted", error="O Studio foi fechado durante o processamento.")
                store.save(project)

    def close(self):
        with self.store.lock:
            for stop in self.jobs.values():
                stop.set()
        if self.owns_executor:
            self.executor.shutdown(wait=True)

    def idle(self, project):
        if project["status"] in BUSY:
            raise Conflict("Aguarde ou cancele o processamento em andamento.")

    def full(self, project):
        if project["analysis"] is None:
            raise Conflict("Analise um vídeo para continuar.")
        return read(self.store.folder(project["id"]) / "measurements.json")

    def contextual(self, project, callback):
        summary = project["analysis"]
        project["analysis"] = self.full(project)
        try:
            return callback()
        finally:
            project["analysis"] = summary

    def attach(self, project_id, kind, upload, name):
        with self.store.lock:
            project = self.store.load(project_id)
            self.idle(project)
            folder = self.store.folder(project_id)
            media_id = str(uuid4())
            extension = Path(name).suffix.lower()
            if kind == "reference" and len(project.get("extra_references", [])) >= 10:
                raise Conflict("O projeto já contém dez referências complementares.")
            if kind == "video" or (kind == "comparison" and extension in VIDEO_EXTENSIONS):
                meta = media.probe(upload)
                filename = f"{kind}-{media_id}{extension if extension in VIDEO_EXTENSIONS else '.video'}"
                upload.replace(folder / filename)
                item = {"id": media_id, "kind": "video", "name": name, "file": filename,
                        "size": meta["size"], "meta": meta}
            else:
                filename = f"{kind}-{media_id}.png"
                item = {"id": media_id, "kind": "image", "name": name, "file": filename,
                        **media.image_reference(upload, folder / filename)}
            obsolete = None
            if kind == "video":
                if project["source"] and project["analysis"]:
                    (folder / filename).unlink()
                    raise Conflict("Crie outro projeto para preservar a análise deste vídeo.")
                obsolete = project["source"]
                project.update(source=item, status="ready", stage="", progress=None, error=None)
            elif kind == "character":
                if item["kind"] != "image":
                    (folder / filename).unlink()
                    raise ValueError("A referência do personagem precisa ser uma imagem.")
                obsolete = project["character"]
                project["character"] = item
                project["stale"] = list(project["prompts"])
            elif kind == "reference":
                project.setdefault("extra_references", []).append(item)
                project["stale"] = list(project["prompts"])
            else:
                project["comparisons"].append(item)
            self.store.save(project)
            if obsolete:
                (folder / obsolete["file"]).unlink(missing_ok=True)
            return project

    def remove_reference(self, project, media_id):
        references = project.get("extra_references", [])
        item = next((item for item in references if item["id"] == media_id), None)
        if item is None:
            raise FileNotFoundError("Referência não encontrada.")
        references.remove(item)
        project["stale"] = list(project["prompts"])
        self.store.save(project)
        (self.store.folder(project["id"]) / item["file"]).unlink(missing_ok=True)
        return project

    def remove_attachment(self, project, kind):
        key = {"character": "character", "video": "source"}[kind]
        previous = project[key]
        if previous is None:
            return project
        if kind == "video" and project["analysis"]:
            raise Conflict("Crie outro projeto para preservar os resultados existentes.")
        project[key] = None
        if kind == "character":
            project["stale"] = list(project["prompts"])
        else:
            project.update(status="empty", stage="", progress=None, error=None)
        self.store.save(project)
        (self.store.folder(project["id"]) / previous["file"]).unlink(missing_ok=True)
        return project

    def enqueue(self, project_id):
        with self.store.lock:
            project = self.store.load(project_id)
            self.idle(project)
            if not project["source"]:
                raise ValueError("Selecione um vídeo antes de analisar.")
            if not media.tools_available():
                raise media.MediaError("Instale FFmpeg e FFprobe antes de iniciar a análise.")
            if project["status"] == "complete":
                return project
            stop = Event()
            self.jobs[project_id] = stop
            project.update(status="queued", stage="Na fila de processamento", progress=None, error=None)
            self.store.save(project)
            self.executor.submit(self.process, project_id, stop)
            return project

    def cancel(self, project_id):
        with self.store.lock:
            stop = self.jobs.get(project_id)
            if stop:
                stop.set()
            return self.store.load(project_id)

    def process(self, project_id, stop):
        def progress(stage, done=None, total=None):
            if stop.is_set():
                raise media.Cancelled
            with self.store.lock:
                project = self.store.load(project_id)
                project.update(status="running", stage=STAGES[stage],
                               progress={"done": done, "total": total} if total else None)
                self.store.save(project)

        folder = self.store.folder(project_id)
        checkpoint = folder / "measurements.json"
        try:
            if stop.is_set():
                raise media.Cancelled
            source = self.store.load(project_id)["source"]
            input_path = folder / source["file"]
            if checkpoint.exists():
                analysis = read(checkpoint)
                if analysis["source_id"] != source["id"]:
                    shutil.rmtree(folder / "frames", ignore_errors=True)
                    checkpoint.unlink()
                    analysis = None
            else:
                analysis = None
            if analysis is None:
                analysis = media.analyze(input_path, stop, progress)
                analysis["source_id"] = source["id"]
                write(checkpoint, analysis)
            selection = copy.deepcopy(analysis["selection"])
            frames = analysis["frames"]
            progress("extract")
            media.extract(input_path, analysis["meta"], folder, selection["grid"], stop)
            progress("grid")
            grid = media.make_grid(folder, frames, selection["grid"])
            archive = media.make_zip(folder, frames, selection["grid"])
            progress("prompts")
            with self.store.lock:
                if stop.is_set():
                    raise media.Cancelled
                project = self.store.load(project_id)
                project.update(analysis=analysis, selection=selection, grid=grid, archive=archive)
                prompts.generate(project, self.store.skill(), ROLES, "Análise local inicial")
                project["analysis"] = {key: value for key, value in analysis.items() if key != "frames"}
                self.referenced_frames(project, frames)
                project.update(status="complete", stage=STAGES["done"], progress=None, error=None)
                self.store.save(project)
        except Exception as exc:
            with self.store.lock:
                project = self.store.load(project_id)
                if isinstance(exc, media.Cancelled):
                    project.update(status="cancelled", error=None)
                else:
                    explanation = str(exc) if isinstance(exc, media.MediaError) else (
                        "Erro de armazenamento." if isinstance(exc, OSError) else
                        "A etapa falhou. Verifique o arquivo e tente novamente.")
                    project.update(status="failed", error=explanation)
                    if not isinstance(exc, (media.MediaError, OSError)):
                        import logging
                        logging.exception("Failure processing %s", project_id)
                project["progress"] = None
                self.store.save(project)
        finally:
            with self.store.lock:
                self.jobs.pop(project_id, None)

    def referenced_frames(self, project, frames):
        indices = project["selection"]["grid"] + [project["selection"][role] for role in ROLES[:3]]
        project["references"] = {str(i): frames[i] for i in set(indices)}

    def frame(self, project, index):
        analysis = self.full(project)
        if not 0 <= index < len(analysis["frames"]):
            raise ValueError("O índice do quadro está fora do intervalo.")
        folder = self.store.folder(project["id"])
        media.extract(folder / project["source"]["file"], analysis["meta"], folder, [index])
        return analysis["frames"][index]

    def choose(self, project, index, role, slot):
        frame = self.frame(project, index)
        selection = project["selection"]
        if role == "grid":
            if not isinstance(slot, int) or isinstance(slot, bool) or not 0 <= slot < len(selection["grid"]):
                raise ValueError("Posição da grade inválida.")
            if index in selection["grid"] and selection["grid"][slot] != index:
                raise Conflict("Este quadro já está na grade.")
            selection["grid"][slot] = index
            selection["grid"].sort()
            analysis = self.full(project)
            folder = self.store.folder(project["id"])
            project["grid"] = media.make_grid(folder, analysis["frames"], selection["grid"])
            project["archive"] = media.make_zip(folder, analysis["frames"], selection["grid"])
            affected = ["video"]
        elif role in ROLES[:3]:
            changed = {**selection, role: index}
            if not changed["initial"] <= changed["peak"] <= changed["final"]:
                raise Conflict("Os três quadros devem manter a ordem inicial, intermediário e final.")
            if project["analysis"]["meta"]["frame_count"] >= 3 and len({changed[key] for key in ROLES[:3]}) < 3:
                raise Conflict("Escolha três quadros distintos para as referências principais.")
            selection[role] = index
            affected = [role, "video"]
        else:
            raise ValueError("Escolha um destino para este quadro.")
        project["references"][str(index)] = frame
        project["stale"] = list(dict.fromkeys(project["stale"] + affected))
        return project

    def compare(self, project, attachment, targets):
        if not attachment:
            return None
        item = next((value for value in project["comparisons"] if value["id"] == attachment), None)
        if item is None:
            raise ValueError("O arquivo de comparação não pertence a este projeto.")
        folder = self.store.folder(project["id"])
        analysis = self.full(project)
        keys = [key for key in targets if key in ROLES[:3]]
        if item["kind"] == "image":
            index = project["selection"][keys[0] if keys else "initial"]
            return [{"index": index, "source_time": analysis["frames"][index]["time"],
                     **media.comparison_metrics(media.frame_path(folder, index), folder / item["file"])}]
        indices = [project["selection"][key] for key in (keys or ROLES[:3])]
        return media.compare_video(folder / item["file"], analysis, folder, indices)

    def proposal(self, project, proposal_id, decision):
        entry = next((entry for entry in project["proposals"] if entry["id"] == proposal_id), None)
        if entry is None or entry["status"] != "pending":
            raise Conflict("A proposta não está pendente.")
        if decision not in {"project", "skill", "dismissed"}:
            raise ValueError("Decisão inválida.")
        if decision == "skill" and entry["category"] == "projeto":
            raise Conflict("Esta proposta foi classificada como específica do projeto.")
        if decision in {"project", "skill"}:
            rule = self.rule(entry["text"], entry["category"])
            if decision == "project":
                project["rules"].append(rule)
                project["stale"] = list(project["prompts"])
            else:
                skill = self.store.skill()
                self.store.save_rules(skill["active"]["rules"] + [rule], "Aprendizado aprovado")
        entry["status"] = decision
        return project

    @staticmethod
    def rule(value, category):
        if category not in {"preferência", "geral", "projeto"}:
            raise ValueError("Escopo de regra inválido.")
        value = text(value, 4000)
        if not value:
            raise ValueError("A regra precisa de texto.")
        return {"id": str(uuid4()), "text": value, "category": category,
                "enabled": True, "date": now()}

    def import_review(self, project, review, context):
        if not isinstance(review, dict) or not isinstance(context, dict):
            raise ValueError("Respostas e contexto precisam estar em JSON.")
        skill = self.store.skill()
        targets = validate_targets(context.get("targets", []))
        if (context.get("project_id") != project["id"] or
                context.get("skill_version") != skill["active"]["version"] or
                context.get("selection") != project["selection"] or project["stale"]):
            raise Conflict("O contexto mudou. Copie um novo pacote para revisão.")
        versions = context.get("revision")
        if not isinstance(versions, dict) or any(
            versions.get(role) != prompts.current(project, role)["number"] for role in targets
        ):
            raise Conflict("Um prompt mudou. Copie um novo pacote para revisão.")
        replacements = review.get("prompts", {})
        if not isinstance(replacements, dict) or set(replacements) - set(targets):
            raise ValueError("A resposta contém alvos que não foram selecionados.")
        diagnostic = text(review.get("diagnostic"), 24_000)
        if not diagnostic:
            raise ValueError("Inclua o diagnóstico retornado pela revisão.")
        proposal = review.get("proposal")
        clean_proposal = None
        if proposal is not None:
            if not isinstance(proposal, dict):
                raise ValueError("A proposta deve ser um objeto JSON.")
            clean_proposal = {key: text(proposal.get(key), 4000) for key in
                              ("text", "problem", "reason", "scope", "benefit", "tradeoff")}
            category = proposal.get("category", "geral")
            self.rule(clean_proposal["text"], category)
            clean_proposal.update(id=str(uuid4()), category=category, status="pending", date=now())
        params = prompts.parameters(project["analysis"]["meta"])
        for role, body in replacements.items():
            body = text(body, 80_000)
            if not body:
                raise ValueError("Um prompt importado está vazio.")
            if role == "video":
                anchors = [project["references"][str(project["selection"][key])]["time"] for key in ROLES[:3]]
                if params not in body or any(f"{time} s" not in body for time in anchors):
                    raise ValueError("Inclua o bloco técnico exato e os três timestamps no prompt mestre.")
                if prompts.has_prior_subject_reference(body):
                    raise ValueError("O prompt mestre deve tratar o personagem aprovado como protagonista.")
            prompts.add_version(project, role, body, "Revisão externa importada",
                                diagnostic=diagnostic, source="imported")
        if clean_proposal:
            project["proposals"].append(clean_proposal)
        project["history"].append({"date": now(), "message": "Revisão externa importada",
                                   "diagnostic": diagnostic, "targets": list(replacements), "attachments": []})
        return project
