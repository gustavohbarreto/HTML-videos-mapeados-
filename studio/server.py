"""Loopback-only HTTP interface for the Studio."""
import argparse
import fcntl
import json
import logging
import mimetypes
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
import webbrowser
from concurrent.futures import ThreadPoolExecutor
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import BoundedSemaphore, RLock, Thread
from urllib.parse import parse_qs, unquote, urlsplit

from . import evidence, media, photometry, prompts, visual
from .accounts import Accounts, SESSION_SECONDS
from .projects import Conflict, Projects, text, validate_targets
from .storage import MEDIA, ROLES, ROOT, Store, identifier

WEB = ROOT / "web"
MAX_UPLOAD = 512 * 1024 * 1024
MAX_IMAGE = 20 * 1024 * 1024
MAX_JSON = 768 * 1024


class StudioServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, port, directory):
        super().__init__(("127.0.0.1", port), Handler)
        try:
            self.store = Store(directory)
            self.data_lock = (self.store.root / ".studio.lock").open("a")
            fcntl.flock(self.data_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.rotate_access()
            self.accounts = Accounts(self.store.root)
            self.workspaces = {}
            self.workspace_lock = RLock()
            self.executor = ThreadPoolExecutor(max_workers=1)
            self.sample_slot = BoundedSemaphore(1)
            self.projects = Projects(self.store, self.executor)
        except Exception:
            self.server_close()
            raise

    def rotate_access(self):
        with self.store.lock:
            code = secrets.token_urlsafe(24)
            session = secrets.token_urlsafe(32)
            with tempfile.TemporaryDirectory(dir=self.store.root) as directory:
                temporary = Path(directory) / "access-code"
                descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(descriptor, "w", encoding="ascii") as stream:
                    stream.write(code + "\n")
                    stream.flush()
                    os.fsync(stream.fileno())
                temporary.replace(self.store.root / "access-code")
            self.access_code, self.session_key = code, session
            self.launch_ticket = None

    def issue_launch_ticket(self):
        with self.store.lock:
            ticket = secrets.token_urlsafe(24)
            self.launch_ticket = (ticket, time.monotonic() + 60)
            return ticket

    def consume_launch_ticket(self, ticket):
        if not isinstance(ticket, str):
            return None
        with self.store.lock:
            pending = self.launch_ticket
            if (not pending or time.monotonic() > pending[1] or
                    not secrets.compare_digest(ticket.encode(), pending[0].encode())):
                return None
            self.launch_ticket = None
            return self.session_key

    def workspace(self, account):
        if account == "local":
            return self.projects
        with self.workspace_lock:
            if account not in self.workspaces:
                directory = self.store.root / "workspaces" / identifier(account)
                self.workspaces[account] = Projects(Store(directory), self.executor)
            return self.workspaces[account]

    def server_close(self):
        super().server_close()
        if hasattr(self, "executor"):
            with self.workspace_lock:
                workspaces = [*self.workspaces.values()]
                if hasattr(self, "projects"):
                    workspaces.append(self.projects)
            for workspace in workspaces:
                workspace.close()
            self.executor.shutdown(wait=True)
        if hasattr(self, "data_lock"):
            self.data_lock.close()


class Handler(BaseHTTPRequestHandler):
    server_version = "VideoReconstructionStudio/1.0"

    def do_GET(self):
        self.dispatch("GET")

    def do_POST(self):
        self.dispatch("POST")

    def do_PATCH(self):
        self.dispatch("PATCH")

    def do_DELETE(self):
        self.dispatch("DELETE")

    def dispatch(self, method):
        port = self.server.server_port
        hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
        host = self.headers.get("Host")
        origin = self.headers.get("Origin")
        fetch_site = self.headers.get("Sec-Fetch-Site")
        if (host not in hosts or (origin and origin != f"http://{host}") or
                fetch_site in {"cross-site", "same-site"} or
                (method != "GET" and self.headers.get("X-Studio-Request") != "1")):
            return self.error(403, "Acesso local ao Studio recusado.")
        url = urlsplit(self.path)
        try:
            self.route(method, url.path.split("/")[1:], parse_qs(url.query))
        except (BrokenPipeError, ConnectionResetError):
            pass
        except KeyError:
            self.error(400, "Dados obrigatórios ausentes.")
        except (ValueError, TypeError, AttributeError) as exc:
            self.error(400, str(exc) if isinstance(exc, ValueError) else "Dados inválidos.")
        except FileNotFoundError:
            self.error(404, "Arquivo ou projeto não encontrado.")
        except Conflict as exc:
            self.error(409, str(exc))
        except media.MediaError as exc:
            self.error(422, str(exc))
        except OSError:
            self.error(500, "Falha no armazenamento local.")
        except Exception:
            logging.exception("Erro interno")
            self.error(500, "Erro interno do Studio.")

    def log_request(self, code="-", size="-"):
        # The startup capability is single-use and must never be written to the access log.
        if self.path.startswith("/launch/"):
            self.log_message('"%s /launch/[redacted] %s" %s %s',
                             self.command, self.request_version, str(code), str(size))
        else:
            super().log_request(code, size)

    def headers_secure(self):
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("Content-Security-Policy",
                         "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' blob:; "
                         "media-src 'self' blob:; connect-src 'self'; base-uri 'none'; frame-ancestors 'none'; "
                         "form-action 'none'")

    def deliver(self, value, status=200, cookie=None):
        data = json.dumps(value, ensure_ascii=False, allow_nan=False).encode()
        self.send_response(status)
        self.headers_secure()
        self.send_header("Content-Type", "application/json; charset=utf-8")
        if cookie:
            self.send_header("Set-Cookie", cookie)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def error(self, status, message):
        self.deliver({"error": message}, status)

    def length(self, limit):
        size = int(self.headers.get("Content-Length", 0))
        if not 0 < size <= limit:
            raise ValueError(f"Tamanho da operação incompatível com o limite de {limit // 1024} KiB.")
        return size

    def body(self, limit=MAX_JSON):
        if self.headers.get_content_type() != "application/json":
            raise ValueError("Envie a solicitação em JSON.")
        body = json.loads(self.rfile.read(self.length(limit)))
        if not isinstance(body, dict):
            raise ValueError("A solicitação precisa ser um objeto JSON.")
        return body

    def session_cookie(self):
        return f"studio_session_{self.server.server_port}"

    def session_token(self):
        try:
            cookies = SimpleCookie(self.headers.get("Cookie", ""))
        except CookieError:
            return None
        cookie = cookies.get(self.session_cookie())
        return cookie.value if cookie else None

    def authenticated(self, token):
        if not token:
            return None
        if secrets.compare_digest(token.encode(), self.server.session_key.encode()):
            return "local"
        return self.server.accounts.authenticate(token)

    def cookie(self, token, max_age=None):
        expiry = f"; Max-Age={max_age}" if max_age is not None else ""
        return f"{self.session_cookie()}={token}; Path=/api; HttpOnly; SameSite=Strict{expiry}"

    def establish_session(self):
        request = self.body(1024)
        code = request.get("code")
        with self.server.store.lock:
            if isinstance(code, str) and secrets.compare_digest(code.encode(), self.server.access_code.encode()):
                token = self.server.session_key
            else:
                token = self.server.consume_launch_ticket(request.get("ticket"))
            cookie = self.cookie(token) if token else None
        if cookie is None:
            token = self.server.accounts.login(code)
            if token is None:
                return self.error(401, "Código de acesso inválido ou expirado.")
            cookie = self.cookie(token, SESSION_SECONDS)
        return self.deliver({"authenticated": True}, cookie=cookie)

    def open_local_session(self, ticket):
        mode = self.headers.get("Sec-Fetch-Mode")
        purpose = self.headers.get("Sec-Purpose", "") + self.headers.get("Purpose", "")
        if (mode and mode != "navigate") or any(word in purpose.lower() for word in ("prefetch", "prerender")):
            return self.error(403, "A abertura do Studio requer uma navegação direta.")
        token = self.server.consume_launch_ticket(ticket)
        if token is None:
            return self.error(401, "A autorização de abertura expirou. Abra o Studio novamente pelo aplicativo.")
        self.send_response(303)
        self.headers_secure()
        self.send_header("Set-Cookie", self.cookie(token))
        self.send_header("Location", "/")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def route(self, method, parts, query):
        if method == "GET" and parts in ([""], ["app.js"], ["style.css"]):
            name = "index.html" if not parts[0] else parts[0]
            return self.file(WEB / name)
        if method == "GET" and len(parts) == 2 and parts[0] == "launch":
            return self.open_local_session(parts[1])
        if method == "POST" and parts == ["api", "session"]:
            return self.establish_session()
        if parts[:1] != ["api"]:
            return self.error(404, "Rota não encontrada.")
        token = self.session_token()
        account = self.authenticated(token)
        if account is None:
            return self.error(401, "Abra uma sessão do Studio com seu código de acesso.")
        if method == "POST" and parts in (["api", "session", "revoke"], ["api", "session", "logout"]):
            revoke_all = parts[-1] == "revoke"
            if account == "local" and revoke_all:
                self.server.rotate_access()
            elif account != "local":
                self.server.accounts.revoke(account, None if revoke_all else token)
            return self.deliver({"authenticated": False}, cookie=self.cookie("", 0))
        self.projects = projects = self.server.workspace(account)
        self.store = store = projects.store
        if method == "GET":
            if parts == ["api", "status"]:
                return self.deliver({"version": "1.0.0", "ffmpeg": media.tools_available(),
                                     "owner": "gustavohbarreto", "workspace": account,
                                     "chatgpt": {"state": "unavailable", "account": None,
                                         "message": "A conexão direta no site exige aprovação da OpenAI. A revisão manual está disponível."}})
            if parts == ["api", "projects"]:
                return self.deliver(store.list())
            if parts == ["api", "skill"]:
                return self.deliver(store.skill())
        if parts[:2] == ["api", "skill"] and method == "POST":
            with store.lock:
                return self.deliver(self.update_skill(parts[2:], self.body()))
        if parts == ["api", "projects"] and method == "POST":
            name = text(self.body().get("name"), 120) or "Projeto sem título"
            return self.deliver(store.create(name), 201)
        if parts[:2] != ["api", "projects"] or len(parts) < 3:
            return self.error(404, "Rota não encontrada.")
        project_id = identifier(parts[2])
        action = parts[3:]
        if method == "POST" and len(action) == 2 and action[0] == "upload" and action[1] in MEDIA:
            return self.upload(project_id, action[1])
        if method == "GET":
            project = store.load(project_id)
            if not action:
                return self.deliver(project)
            if action == ["timeline"]:
                frames = projects.full(project)["frames"]
                offset = max(0, int(query.get("offset", ["0"])[0]))
                limit = min(250, max(1, int(query.get("limit", ["100"])[0])))
                return self.deliver({"total": len(frames), "frames": frames[offset:offset + limit]})
            if action[:1] == ["asset"]:
                return self.asset(project, action[1:], query)
            return self.error(404, "Rota não encontrada.")
        if method == "POST" and action in (["analyze"], ["remeasure"]):
            return self.deliver(projects.enqueue(project_id, remeasure=action == ["remeasure"]), 202)
        if method == "POST" and action == ["cancel"]:
            return self.deliver(projects.cancel(project_id), 202)
        body = self.body() if method in {"POST", "PATCH"} else {}
        with store.lock:
            project = store.load(project_id)
            projects.idle(project)
            if method == "DELETE" and not action:
                shutil.rmtree(store.folder(project_id))
                return self.deliver({"deleted": True})
            if method == "DELETE" and action in (["upload", "video"], ["upload", "character"]):
                return self.deliver(projects.remove_attachment(project, action[1]))
            if method == "DELETE" and len(action) == 3 and action[:2] == ["upload", "reference"]:
                return self.deliver(projects.remove_reference(project, identifier(action[2])))
            if method == "PATCH" and action == ["intent"]:
                intent = text(body.get("intent"), 4000)
                if intent != project.get("intent", ""):
                    project["intent"] = intent
                    project["stale"] = list(project["prompts"])
            elif method == "PATCH" and not action:
                project["name"] = text(body.get("name"), 120) or project["name"]
            elif method == "POST":
                return self.mutate(project, action, body)
            else:
                return self.error(404, "Rota não encontrada.")
            store.save(project)
            return self.deliver(project)

    def mutate(self, project, action, body):
        store, projects = self.store, self.projects
        if action == ["duplicate"]:
            return self.deliver(store.duplicate(project), 201)
        if action == ["continuity-reference"]:
            projects.continuity_reference(project, identifier(body.get("id")), body.get("approved"))
            store.save(project)
            return self.deliver(project)
        if not project["analysis"]:
            raise Conflict("Analise um vídeo para continuar.")
        if action in (["frame"], ["selection"]):
            index = body.get("index")
            if not isinstance(index, int) or isinstance(index, bool):
                raise ValueError("Informe um índice de quadro inteiro.")
            if action == ["frame"]:
                return self.deliver(projects.frame(project, index))
            projects.choose(project, index, body.get("role"), body.get("slot"))
        elif action == ["reselect"]:
            projects.refresh_selection(project)
        elif action == ["evidence"]:
            projects.update_evidence(project, body, "user")
        elif action == ["photometry"]:
            projects.update_photometry(project, body, "user")
        elif action == ["edit-prompt"]:
            role = body.get("role")
            if role not in ROLES:
                raise ValueError("Selecione o prompt que deseja editar.")
            value = text(body.get("body"), 240_000)
            if not value:
                raise ValueError("O prompt não pode ficar vazio.")
            prompts.validate_body(project, role, value)
            prompts.add_version(project, role, value, "Edição manual", source="edited")
        elif action == ["generate"]:
            roles = validate_targets(body.get("roles", project["stale"] or list(ROLES)))
            if not roles:
                raise ValueError("Escolha pelo menos um prompt.")
            projects.contextual(project, lambda: prompts.generate(
                project, store.skill(), roles, "Regeneração solicitada"))
        elif action == ["correction"]:
            message = text(body.get("message"), 16_000)
            if not message:
                raise ValueError("Descreva o que precisa ser corrigido.")
            roles = validate_targets(body.get("roles", []), ("selection", "grid", "skill"))
            proposed = text(body.get("proposed"), 4000)
            roles = roles or prompts.identify(message)
            attachment = body.get("attachment")
            metrics = projects.compare(project, attachment, roles)
            projects.contextual(project, lambda: prompts.correction(
                project, store.skill(), message, roles, attachment, proposed, metrics))
        elif action == ["proposal"]:
            projects.proposal(project, body.get("id"), body.get("decision"))
        elif action == ["review-packet"]:
            roles = validate_targets(body.get("roles", list(ROLES)))
            if project["stale"]:
                raise Conflict("Atualize os prompts afetados antes de preparar a revisão.")
            skill = store.skill()
            packet = projects.contextual(project, lambda: prompts.review_packet(project, skill, roles))
            context = {"project_id": project["id"], "selection": project["selection"],
                       "skill_version": skill["active"]["version"],
                       "evidence_version": project.get("evidence_version", 0),
                       "photometry_version": project.get("photometry_version", 0),
                       "targets": roles, "revision": {role: prompts.current(project, role)["number"]
                                                     for role in roles}}
            return self.deliver({"packet": packet, "context": context})
        elif action == ["import-review"]:
            projects.import_review(project, body.get("review"), body.get("context"))
        elif len(action) == 2 and action[0] == "prompt":
            role = action[1]
            entry = project["prompts"].get(role, {})
            version = next((v for v in entry.get("versions", []) if v["number"] == body.get("version")), None)
            if version is None:
                raise ValueError("Versão de prompt inexistente.")
            if body.get("decision") == "restore":
                entry["active"] = version["number"]
                if version.get("reference") != prompts.reference_signature(project, role):
                    project["stale"] = list(dict.fromkeys(project["stale"] + [role]))
                else:
                    project["stale"] = [key for key in project["stale"] if key != role]
            elif body.get("decision") == "approve":
                version["approved"] = not version["approved"]
            else:
                raise ValueError("Ação de versão inválida.")
        else:
            return self.error(404, "Rota não encontrada.")
        store.save(project)
        return self.deliver(project)

    def update_skill(self, action, body):
        store, projects = self.store, self.projects
        skill = store.skill()
        rules = skill["active"]["rules"]
        if action == ["rule"]:
            if body.get("id"):
                rule = next((rule for rule in rules if rule["id"] == body["id"]), None)
                if rule is None:
                    raise ValueError("Regra inexistente.")
                if rule.get("mandatory"):
                    raise Conflict("Este protocolo permanente foi aprovado para todos os prompts.")
                if "text" in body:
                    edit = projects.rule(body["text"], body.get("category", rule["category"]))
                    rule.update(text=edit["text"], category=edit["category"])
                if isinstance(body.get("enabled"), bool):
                    rule["enabled"] = body["enabled"]
                reason = "Regra editada"
            else:
                rules.append(projects.rule(body.get("text"), body.get("category", "preferência")))
                reason = "Regra adicionada pelo usuário"
        elif action == ["restore"]:
            prior = next((v for v in skill["versions"] if v["version"] == body.get("version")), None)
            if not prior:
                raise ValueError("Versão da skill inexistente.")
            rules, reason = prior["rules"], f"Restauração da versão {prior['version']}"
        elif action == ["import"]:
            incoming = body.get("rules")
            if not isinstance(incoming, list) or len(incoming) > 200:
                raise ValueError("Configuração de regras inválida.")
            rules = []
            for item in incoming:
                if item.get("id") in photometry.RULE_IDS:
                    continue
                rule = projects.rule(item.get("text"), item.get("category", "preferência"))
                rule["enabled"] = item.get("enabled", True) is not False
                rules.append(rule)
            reason = "Configuração importada pelo usuário"
        else:
            raise ValueError("Ação da skill desconhecida.")
        store.save_rules(rules, reason)
        return store.skill()

    def upload(self, project_id, kind):
        self.store.load(project_id)
        name = unquote(self.headers.get("X-Filename", "arquivo"))
        name = Path(name.replace("\\", "/")).name
        if not name or len(name) > 200 or any(ord(char) < 32 for char in name):
            raise ValueError("Nome de arquivo inválido.")
        size = self.length(MAX_IMAGE if kind in {"character", "reference"} else MAX_UPLOAD)
        with tempfile.NamedTemporaryFile(dir=self.store.root, delete=False) as stream:
            temporary = Path(stream.name)
            try:
                remaining = size
                while remaining:
                    data = self.rfile.read(min(remaining, 1024 * 1024))
                    if not data:
                        raise ValueError("O upload foi interrompido.")
                    stream.write(data)
                    remaining -= len(data)
                stream.close()
                project = self.projects.attach(project_id, kind, temporary, name)
                return self.deliver(project)
            finally:
                temporary.unlink(missing_ok=True)

    def asset(self, project, route, query):
        folder = self.store.folder(project["id"])
        download = "download" in query
        name = None
        if route == ["source"] or route == ["character"]:
            item = project.get(route[0])
            if item:
                name = item["file"]
        elif route in (["grid"], ["archive"]):
            name = project.get(route[0])
        elif route == ["dense-sample"]:
            if not self.server.sample_slot.acquire(blocking=False):
                raise Conflict("Aguarde a conclusão do outro lote de amostras.")
            try:
                with tempfile.TemporaryDirectory(dir=self.store.root) as directory:
                    path = Path(directory) / "amostra-de-intervalo.zip"
                    start, end = (query.get(key, [""])[0] for key in ("start", "end"))
                    count = int(query.get("count", ["12"])[0])
                    with self.store.lock:
                        current = self.store.load(project["id"])
                        self.projects.idle(current)
                        measured = self.projects.full(current)
                        frames = evidence.sample(measured["frames"], start, end, count)
                        visual.write_dense_archive(path, folder / current["source"]["file"], measured["meta"], frames)
                    return self.file(path, path.name)
            finally:
                self.server.sample_slot.release()
        elif route == ["visual-batches"]:
            store = self.store
            with tempfile.TemporaryDirectory(dir=store.root) as directory:
                path = Path(directory) / "lotes-de-revisao.zip"
                with store.lock:
                    current = store.load(project["id"])
                    if not current["analysis"]:
                        raise Conflict("Analise um vídeo antes de baixar os lotes.")
                    visual.write_visual_archive(path, folder, visual.visual_batches(current))
                return self.file(path, path.name)
        elif len(route) == 2 and route[0] in {"comparison", "reference"}:
            items = project["comparisons"] if route[0] == "comparison" else project.get("extra_references", [])
            item = next((item for item in items if item["id"] == route[1]), None)
            if item:
                name = item["file"]
        elif len(route) == 2 and route[0] == "thumb":
            index = int(route[1])
            if 0 <= index < media.MAX_FRAMES:
                with self.store.lock:
                    preview = media.thumbnail(folder, index)
                return self.file(preview)
        elif len(route) == 2 and route[0] == "frame":
            index = int(route[1])
            if 0 <= index < media.MAX_FRAMES:
                details = (project.get("references") or {}).get(str(index))
                if download and details is None:
                    details = self.projects.full(project)["frames"][index] if media.frame_path(folder, index).is_file() else None
                label = f"frame-{index:06}_{details['time']}s.png" if download and details else None
                return self.file(media.frame_path(folder, index), label)
        elif route == ["playback"] and project["source"]:
            return self.playback(project, folder)
        if not name:
            raise FileNotFoundError
        friendly = {"grid": "grade-de-quadros.png", "archive": "quadros-individuais.zip"}.get(route[0], name)
        return self.file(folder / name, friendly if download else None)

    def playback(self, project, folder):
        source = project["source"]
        path = folder / ("playback-" + source["id"] + ".mp4")
        if not path.is_file():
            with self.store.lock:
                if not path.is_file():
                    with tempfile.TemporaryDirectory(dir=folder) as directory:
                        temporary = Path(directory) / "playback.mp4"
                        meta = source["meta"]
                        args = media.base(folder / source["file"], meta["stream"])
                        if meta["audio"]:
                            args += ["-map", f"0:{meta['audio']['index']}", "-c:a", "aac"]
                        media.run(args + ["-t", str(media.MAX_DURATION), "-vf",
                                  "scale=960:960:force_original_aspect_ratio=decrease:force_divisible_by=2",
                                  "-pix_fmt", "yuv420p", "-c:v", "libx264", "-threads", "2",
                                  "-preset", "veryfast", "-movflags", "+faststart", str(temporary)])
                        temporary.replace(path)
        return self.file(path)

    def file(self, path, download=None):
        with path.open("rb") as stream:
            size = os.fstat(stream.fileno()).st_size
            start, end = 0, size - 1
            range_header = self.headers.get("Range")
            if range_header:
                match = re.fullmatch(r"bytes=(\d*)-(\d*)", range_header)
                if match and match[1]:
                    start = int(match[1])
                    end = min(end, int(match[2])) if match[2] else end
                elif match and match[2]:
                    start = max(0, size - int(match[2]))
                if not match or not (match[1] or match[2]) or not 0 <= start <= end:
                    self.send_response(416)
                    self.headers_secure()
                    self.send_header("Content-Range", f"bytes */{size}")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
            self.send_response(206 if range_header else 200)
            self.headers_secure()
            mime = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
            if path.suffix in {".html", ".css", ".js"}:
                mime += "; charset=utf-8"
            self.send_header("Content-Type", mime)
            self.send_header("Accept-Ranges", "bytes")
            remaining = end - start + 1
            self.send_header("Content-Length", str(remaining))
            if range_header:
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            if download:
                self.send_header("Content-Disposition", f'attachment; filename="{download}"')
            self.end_headers()
            stream.seek(start)
            while remaining:
                data = stream.read(min(remaining, 65536))
                if not data:
                    break
                self.wfile.write(data)
                remaining -= len(data)


def open_browser(url):
    if sys.platform == "darwin":
        try:
            subprocess.run(["/usr/bin/open", url], check=True, capture_output=True)
            return
        except (OSError, subprocess.CalledProcessError):
            pass
    if not webbrowser.open(url):
        logging.error("O navegador padrão não abriu. Confira o navegador padrão do sistema e tente novamente.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=3000)
    parser.add_argument("--open", action="store_true", help="Open an authenticated local browser session")
    parser.add_argument("--data-dir", type=Path,
                        default=Path.home() / ".local" / "share" / "video-reconstruction-studio")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO)
    try:
        with StudioServer(args.port, args.data_dir) as server:
            address = f"http://127.0.0.1:{server.server_port}"
            print(f"Video Reconstruction Studio • {address}", flush=True)
            if args.open:
                target = address + "/launch/" + server.issue_launch_ticket()
                Thread(target=open_browser, args=(target,), daemon=True).start()
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                pass
            finally:
                server.projects.close()
    except PermissionError as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
