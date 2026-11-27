"""Project mutations and the resumable processing pipeline."""
import copy
import shutil
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event
from uuid import uuid4

from . import evidence, media, photometry, prompts, selection
from .storage import ROLES, now, read, write

BUSY = {"queued", "running"}
VIDEO_EXTENSIONS = {".mp4", ".m4v", ".mov", ".webm", ".mkv", ".avi", ".mpg",
                    ".mpeg", ".ts", ".ogv", ".flv"}
STAGES = {
    "probe": "Verificando formato, faixas e timestamps",
    "measure": "Medindo mudanças visuais em todos os quadros",
    "audio": "Medindo níveis da faixa de áudio",
    "consolidate": "Consolidando evidências computacionais",
    "extract": "Extraindo referências em resolução original",
    "grid": "Construindo grade cronológica",
    "prompts": "Construindo prompts preliminares",
    "audit": "Auditando referências e restrições técnicas",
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
                        "size": upload.stat().st_size,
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
        if media_id in project.get("continuity_refs", []):
            self.continuity_reference(project, media_id, False)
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

    def enqueue(self, project_id, *, remeasure=False):
        with self.store.lock:
            project = self.store.load(project_id)
            self.idle(project)
            if not project["source"]:
                raise ValueError("Selecione um vídeo antes de analisar.")
            if not media.tools_available():
                raise media.MediaError("Instale FFmpeg e FFprobe antes de iniciar a análise.")
            if project["status"] == "complete" and not remeasure:
                return project
            stop = Event()
            self.jobs[project_id] = stop
            project.update(status="queued", stage="Na fila de processamento", progress=None, error=None)
            self.store.save(project)
            self.executor.submit(self.process, project_id, stop, remeasure)
            return project

    def cancel(self, project_id):
        with self.store.lock:
            stop = self.jobs.get(project_id)
            if stop:
                stop.set()
            return self.store.load(project_id)

    def process(self, project_id, stop, remeasure=False):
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
            previous = self.store.load(project_id)
            source = previous["source"]
            input_path = folder / source["file"]
            if checkpoint.exists():
                analysis = read(checkpoint)
                if analysis["source_id"] != source["id"]:
                    shutil.rmtree(folder / "frames", ignore_errors=True)
                    checkpoint.unlink()
                    analysis = None
            else:
                analysis = None
            if analysis is not None and (remeasure or "candidates" not in analysis):
                analysis = None
            if analysis is None:
                analysis = media.analyze(input_path, stop, progress)
                analysis["source_id"] = source["id"]
                write(checkpoint, analysis)
            selected = copy.deepcopy(analysis["selection"])
            frames = analysis["frames"]
            if previous["selection"]:
                selected = self.revised_selection(previous, frames, selected)
            progress("extract")
            media.extract(input_path, analysis["meta"], folder, selected["grid"], stop)
            progress("grid")
            grid = media.make_grid(folder, frames, selected["grid"])
            archive = media.make_zip(folder, frames, selected["grid"])
            progress("prompts")
            with self.store.lock:
                if stop.is_set():
                    raise media.Cancelled
                project = self.store.load(project_id)
                project.update(analysis=analysis, selection=selected, grid=grid, archive=archive)
                if not previous["prompts"]:
                    prompts.generate(project, self.store.skill(), ROLES, "Análise local inicial")
                else:
                    self.mark_stale(project, [
                        role for role in ROLES if (
                            prompts.current(project, role)["source"] == "local" or
                            prompts.current(project, role).get("reference") != prompts.reference_signature(project, role)
                        )
                    ])
                progress("audit")
                self.audit(project, folder)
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
                if self.jobs.get(project_id) is stop:
                    self.jobs.pop(project_id, None)

    def audit(self, project, folder):
        frames = project["analysis"]["frames"]
        selected = project["selection"]
        anchors = {selected[role] for role in ROLES[:3]}
        grid = selected["grid"]
        if (grid != sorted(set(grid)) or not anchors.issubset(grid) or
                any(not 0 <= index < len(frames) or not media.frame_path(folder, index).is_file()
                    for index in grid)):
            raise media.MediaError("A auditoria da grade encontrou referências ausentes.")
        if ("video" not in project["stale"] and
                prompts.parameters(project["analysis"]["meta"]) not in prompts.current(project, "video")["body"]):
            raise media.MediaError("O prompt mestre diverge dos metadados medidos.")

    @staticmethod
    def revised_selection(project, frames, proposed):
        old = project["selection"]
        manual = project.get("confirmed_references", {})
        for role in ROLES[:3]:
            if role in manual:
                proposed[role] = old[role]
        if not proposed["initial"] <= proposed["peak"] <= proposed["final"] or (
                len(frames) >= 3 and len({proposed[role] for role in ROLES[:3]}) < 3):
            for role in ROLES[:3]:
                proposed[role] = old[role]
        pos, motion, _, signatures, *_ = selection.observations(frames)
        proposed["grid"] = selection.balanced_grid(
            pos, motion, [frame["cut"] for frame in frames], signatures,
            [proposed[role] for role in ROLES[:3]],
        )
        return proposed

    def refresh_selection(self, project):
        analysis = self.full(project)
        frames = analysis["frames"]
        old = project["selection"]
        proposed, candidates = selection.plan(frames)
        proposed = self.revised_selection(project, frames, proposed)
        affected = [role for role in ROLES[:3] if proposed[role] != old[role]]
        if proposed != old:
            affected.append("video")
        folder = self.store.folder(project["id"])
        media.extract(folder / project["source"]["file"], analysis["meta"], folder, proposed["grid"])
        project.update(selection=proposed,
                       grid=media.make_grid(folder, frames, proposed["grid"]),
                       archive=media.make_zip(folder, frames, proposed["grid"]))
        project["analysis"].update(candidates=candidates, signals=selection.signals(frames))
        self.referenced_frames(project, frames)
        self.mark_stale(project, affected)

    @staticmethod
    def mark_stale(project, roles):
        project["stale"] = list(dict.fromkeys(project["stale"] + [
            role for role in roles if role in project["prompts"]
        ]))

    def update_evidence(self, project, payload, source):
        original = project.get("evidence") or {}
        current = dict(original)
        if not isinstance(payload, dict):
            raise ValueError("A evidência deve ser um objeto JSON.")
        current.update(payload)
        normalized = evidence.parse(current, self.full(project)["frames"], source)
        prior = {role: evidence.for_role(project, role) for role in ROLES}
        if original:
            project.setdefault("evidence_history", []).append(original)
        project["evidence"] = normalized
        project["evidence_version"] = project.get("evidence_version", 0) + 1
        self.mark_stale(project, [role for role in ROLES if prior[role] != evidence.for_role(project, role)])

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
        before = list(selection["grid"])
        anchors = {selection[key] for key in ROLES[:3]}
        if role == "grid":
            if not isinstance(slot, int) or isinstance(slot, bool) or not 0 <= slot < len(selection["grid"]):
                raise ValueError("Posição da grade inválida.")
            replaced = selection["grid"][slot]
            if replaced in anchors and index != replaced:
                raise Conflict("Altere a referência principal antes de retirar seu quadro da grade.")
            if index in selection["grid"] and replaced != index:
                raise Conflict("Este quadro já está na grade.")
            selection["grid"][slot] = index
            affected = ["video"] if replaced != index else []
        elif role in ROLES[:3]:
            changed = {**selection, role: index}
            if not changed["initial"] <= changed["peak"] <= changed["final"]:
                raise Conflict("Os três quadros devem manter a ordem inicial, intermediário e final.")
            if project["analysis"]["meta"]["frame_count"] >= 3 and len({changed[key] for key in ROLES[:3]}) < 3:
                raise Conflict("Escolha três quadros distintos para as referências principais.")
            original = selection[role]
            selection[role] = index
            project.setdefault("confirmed_references", {})[role] = index
            if index not in before:
                remaining = {selection[key] for key in ROLES[:3]}
                eligible = [value for value in before if value not in remaining]
                replace = original if original in eligible else min(eligible, key=lambda value: abs(value - index))
                selection["grid"] = [index if value == replace else value for value in before]
            affected = [role, "video"] if index != original else []
        else:
            raise ValueError("Escolha um destino para este quadro.")
        selection["grid"].sort()
        if selection["grid"] != before:
            analysis = self.full(project)
            folder = self.store.folder(project["id"])
            project["grid"] = media.make_grid(folder, analysis["frames"], selection["grid"])
            project["archive"] = media.make_zip(folder, analysis["frames"], selection["grid"])
        project["references"][str(index)] = frame
        self.mark_stale(project, affected)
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

    def continuity_reference(self, project, media_id, approved):
        if type(approved) is not bool:
            raise ValueError("Confirme o uso da imagem para continuidade.")
        items = project.get("extra_references", []) + project.get("comparisons", [])
        if not any(item["id"] == media_id and item["kind"] == "image" for item in items):
            raise FileNotFoundError("Imagem do projeto não encontrada.")
        selected = project.get("continuity_refs", [])
        revised = list(dict.fromkeys([*selected, media_id])) if approved else [key for key in selected if key != media_id]
        original_identity = project.get("continuity_identities", {})
        bindings = dict(original_identity)
        if approved:
            bindings[media_id] = (project.get("character") or {}).get("id")
        else:
            bindings.pop(media_id, None)
        if revised != selected or bindings != original_identity:
            project["continuity_refs"] = revised
            project["continuity_identities"] = bindings
            project["photometry_version"] = project.get("photometry_version", 0) + 1
            self.mark_stale(project, ROLES)

    def update_photometry(self, project, payload, source):
        prior = {role: photometry.fingerprint(project, role) for role in ROLES}
        folder = self.store.folder(project["id"])
        measured = self.full(project)
        def get_image(index):
            path = media.frame_path(folder, index)
            if not path.exists():
                media.extract(folder / project["source"]["file"], measured["meta"], folder, [index])
            return path
        normalized = photometry.parse(project, payload, measured["frames"], get_image, source)
        original = project.get("photometry")
        if normalized != original:
            if original:
                project.setdefault("photometry_history", []).append(original)
            project["photometry"] = normalized
            project["photometry_version"] = project.get("photometry_version", 0) + 1
            self.mark_stale(project, [role for role in ROLES if prior[role] != photometry.fingerprint(project, role)])

    def import_review(self, project, review, context):
        if not isinstance(review, dict) or not isinstance(context, dict):
            raise ValueError("Respostas e contexto precisam estar em JSON.")
        skill = self.store.skill()
        targets = validate_targets(context.get("targets", []))
        if (context.get("project_id") != project["id"] or
                context.get("skill_version") != skill["active"]["version"] or
                context.get("selection") != project["selection"] or
                context.get("evidence_version", 0) != project.get("evidence_version", 0) or
                context.get("photometry_version", 0) != project.get("photometry_version", 0) or project["stale"]):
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
        if "semantic" in review:
            self.update_evidence(project, review["semantic"], "external")
        if "photometry" in review:
            self.update_photometry(project, review["photometry"], "external")
        for role, body in replacements.items():
            body = text(body, 240_000)
            if not body:
                raise ValueError("Um prompt importado está vazio.")
            prompts.validate_body(project, role, body)
            prompts.add_version(project, role, body, "Revisão externa importada",
                                diagnostic=diagnostic, source="imported")
        if clean_proposal:
            project["proposals"].append(clean_proposal)
        project["history"].append({"date": now(), "message": "Revisão externa importada",
                                   "diagnostic": diagnostic, "targets": list(replacements), "attachments": []})
        return project
