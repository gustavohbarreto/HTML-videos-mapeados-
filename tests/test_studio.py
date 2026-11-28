"""Local end-to-end tests against real decoded media, with no external calls."""
import hashlib
import http.cookiejar
import io
import json
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from studio import media, photometry, prompts
from studio.server import StudioServer, open_browser
from studio.storage import ROLES, SKILL, read, write


class Launcher(unittest.TestCase):
    def test_macos_hands_launch_url_to_default_browser(self):
        url = "http://127.0.0.1:3000/launch/example"
        with patch("studio.server.sys.platform", "darwin"), patch("studio.server.subprocess.run") as native_open:
            with patch("studio.server.webbrowser.open") as fallback:
                open_browser(url)
        native_open.assert_called_once_with(["/usr/bin/open", url], check=True, capture_output=True)
        fallback.assert_not_called()


@unittest.skipUnless(media.tools_available(), "FFmpeg and FFprobe are required")
class Integration(unittest.TestCase):
    def setUp(self):
        self.scratch = tempfile.TemporaryDirectory()
        self.addCleanup(self.scratch.cleanup)
        self.root = Path(self.scratch.name)
        self.video = self.root / "known.mp4"
        media.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=duration=2:size=320x180:rate=18",
                   "-f", "lavfi", "-i", "sine=frequency=440:duration=2", "-c:v", "libx264",
                   "-c:a", "aac", str(self.video)])
        self.directory = self.root / "private"
        self.boot()

    def boot(self):
        server = StudioServer(0, self.directory)
        actor = threading.Thread(target=server.serve_forever, daemon=True)
        actor.start()
        self.url = "http://127.0.0.1:" + str(server.server_port)
        self.server = server

        def stop():
            server.shutdown()
            server.projects.close()
            server.server_close()
            actor.join()

        self.stop = stop
        self.client = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
        self.call("/api/session", "POST", {"code": (self.directory / "access-code").read_text().strip()})
        # Keep cleanup idempotent when a test explicitly restarts the server.
        self.addCleanup(lambda: stop() if actor.is_alive() else None)

    def call(self, route, method="GET", value=None, raw=None, headers=None, status=200, authorized=True):
        custom = {"X-Studio-Request": "1", **(headers or {})}
        if value is not None:
            raw = json.dumps(value).encode()
            custom["Content-Type"] = "application/json"
        request = urllib.request.Request(self.url + route, method=method, data=raw, headers=custom)
        try:
            client = self.client if authorized else urllib.request.build_opener()
            response = client.open(request, timeout=30)
        except urllib.error.HTTPError as error:
            response = error
        with response:
            response_status = response.status
            data = response.read()
            mime = response.headers.get_content_type()
            result = json.loads(data) if mime == "application/json" else data
            self.assertEqual(response_status, status, result if isinstance(result, dict) else "")
            return result

    def create(self):
        return "/api/projects/" + self.call("/api/projects", "POST", {"name": "Amostra"}, status=201)["id"]

    def attach(self, route, kind, name, data, status=200):
        return self.call(route + "/upload/" + kind, "POST", raw=data,
                         headers={"X-Filename": urllib.parse.quote(name)}, status=status)

    def analyze(self, route):
        self.call(route + "/analyze", "POST", status=202)
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            project = self.call(route)
            if project["status"] in {"failed", "complete"}:
                self.assertEqual(project["status"], "complete", project["error"])
                return project
            time.sleep(.08)
        self.fail("analysis did not finish")

    def test_playback_and_all_reference_downloads(self):
        route = self.create()
        source = self.attach(route, "video", "Vídeo de teste.mp4", self.video.read_bytes())
        self.assertEqual(source["source"]["name"], "Vídeo de teste.mp4")
        sample = self.call(route + "/asset/source", headers={"Range": "bytes=0-99"}, status=206)
        self.assertEqual(sample, self.video.read_bytes()[:100])
        state = self.analyze(route)
        meta = state["analysis"]["meta"]
        self.assertEqual((meta["duration"], meta["fps"], meta["frame_count"], meta["last_frame"]),
                         ("2.000000", "18/1", 36, "1.944444"))
        self.assertEqual((meta["width"], meta["height"], meta["aspect"]), (320, 180, "16:9"))
        self.assertEqual(meta["audio"]["codec_name"], "aac")
        self.assertGreater(state["analysis"]["audio_levels"]["max_volume"], -30)
        self.assertEqual((state["selection"]["initial"], state["selection"]["final"]), (0, 35))
        full = self.call(route + "/timeline?limit=250")["frames"]
        self.assertEqual(len(full), 36)
        candidate = state["analysis"]["candidates"][0]
        self.assertEqual(candidate["index"], state["selection"]["peak"])
        self.assertEqual(candidate["time"], full[candidate["index"]]["time"])
        self.assertNotIn("evidence", state)
        self.assertIn("SEMANTIC EVIDENCE PENDING", prompts.current(state, "peak")["body"])
        grid = state["selection"]["grid"]
        self.assertEqual(grid, sorted(set(grid)))
        self.assertEqual(len(grid), 12)
        indices = set(grid) | {state["selection"][role] for role in ROLES[:3]}
        for index in indices:
            png = self.call(route + f"/asset/frame/{index}?download=1")
            self.assertEqual(Image.open(io.BytesIO(png)).size, (320, 180))
        for index in (0, 35):
            independent = media.run(media.base(self.video, 0) + [
                "-vf", f"select=eq(n\\,{index})", "-frames:v", "1", "-c:v", "png", "-f", "image2pipe", "-",
            ])
            result = self.call(route + f"/asset/frame/{index}")
            self.assertEqual(Image.open(io.BytesIO(result)).tobytes(),
                             Image.open(io.BytesIO(independent)).tobytes())
        contact = Image.open(io.BytesIO(self.call(route + "/asset/grid?download=1")))
        self.assertGreater(contact.width, 2000)
        archive = zipfile.ZipFile(io.BytesIO(self.call(route + "/asset/archive?download=1")))
        self.assertEqual(len(archive.namelist()), 12)
        self.assertIsNone(archive.testzip())
        for role in ROLES:
            self.assertGreater(len(prompts.current(state, role)["body"]), 800)
        self.assertIn(prompts.parameters(meta), prompts.current(state, "video")["body"])
        self.assertEqual(state["skill"]["hash"], hashlib.sha256(SKILL.read_bytes()).hexdigest())

    def test_adjustment_corrections_versions_and_reopen(self):
        route = self.create()
        self.attach(route, "video", self.video.name, self.video.read_bytes())
        state = self.analyze(route)
        index = next(i for i in range(1, 35) if i != state["selection"]["peak"] and
                     i not in state["selection"]["grid"])
        actual = self.call(route + "/frame", "POST", {"index": index})
        result = self.call(route + "/selection", "POST", {"index": index, "role": "peak"})
        self.assertEqual(result["references"][str(index)]["time"], actual["time"])
        self.assertEqual(result["stale"], ["peak", "video"])
        regenerated = self.call(route + "/generate", "POST", {"roles": result["stale"]})
        self.assertIn(actual["time"] + " s", prompts.current(regenerated, "peak")["body"])
        self.assertEqual([regenerated["prompts"][key]["active"] for key in ROLES], [1, 2, 1, 2])
        with zipfile.ZipFile(io.BytesIO(self.call(route + "/asset/visual-batches"))) as visual_archive:
            manifest = json.loads(visual_archive.read("manifesto.json"))
            images = [item for batch in manifest["batches"] for item in batch["images"]]
            self.assertEqual([item["index"] for item in images],
                             sorted(set(regenerated["selection"]["grid"]) | {index}))
            peak = next(item for item in images if item["index"] == index)
            self.assertEqual((peak["time"], peak["anchors"]), (actual["time"], ["peak"]))
        stale_restore = self.call(route + "/prompt/peak", "POST", {"version": 1, "decision": "restore"})
        self.assertIn("peak", stale_restore["stale"])
        self.call(route + "/prompt/peak", "POST", {"version": 2, "decision": "restore"})
        grid_index = next(i for i in range(1, 35) if i not in state["selection"]["grid"])
        altered_grid = self.call(route + "/selection", "POST",
                                 {"index": grid_index, "role": "grid", "slot": 1})
        self.assertIn(grid_index, altered_grid["selection"]["grid"])
        self.assertNotEqual(state["grid"], altered_grid["grid"])
        self.call(route + "/generate", "POST", {"roles": ["video"]})
        image = io.BytesIO()
        Image.new("RGB", (32, 24), "purple").save(image, format="PNG")
        comparison = self.attach(route, "comparison", "cor-png.png", image.getvalue())
        corrected = self.call(route + "/correction", "POST",
                              {"message": "A imagem inicial modificou o cenário.",
                               "attachment": comparison["comparisons"][-1]["id"],
                               "proposed": "Inspect the scene boundaries before inserting the character."})
        self.assertEqual(corrected["history"][-1]["targets"], ["initial"])
        self.assertIn("32 × 24", corrected["history"][-1]["diagnostic"])
        self.assertEqual(corrected["prompts"]["initial"]["active"], 2)
        self.assertEqual(corrected["prompts"]["final"]["active"], 1)
        multiple = self.call(route + "/correction", "POST",
                             {"message": "As imagens 1 e 2 precisam de correções."})
        self.assertEqual(multiple["history"][-1]["targets"], ["initial", "peak"])
        self.assertEqual(multiple["prompts"]["initial"]["active"], 3)
        self.assertEqual(multiple["prompts"]["peak"]["active"], 3)
        restored = self.call(route + "/prompt/initial", "POST", {"version": 2, "decision": "restore"})
        self.assertEqual(restored["prompts"]["initial"]["active"], 2)
        self.call(route + "/prompt/initial", "POST", {"version": 2, "decision": "approve"})
        rule = multiple["proposals"][0]
        self.call(route + "/proposal", "POST", {"id": rule["id"], "decision": "skill"})
        approved = self.call("/api/skill")
        self.assertEqual(approved["active"]["rules"][0]["text"], rule["text"])
        self.assertEqual(approved["original"], SKILL.read_bytes().decode("utf-8"))
        second = self.create()
        self.attach(second, "video", self.video.name, self.video.read_bytes())
        next_project = self.analyze(second)
        self.assertIn(rule["text"], prompts.current(next_project, "initial")["body"])
        skill_restored = self.call("/api/skill/restore", "POST", {"version": 1})
        self.assertEqual({rule["id"] for rule in skill_restored["active"]["rules"]}, photometry.RULE_IDS)
        self.assertEqual(skill_restored["active"]["version"], 4)
        self.stop()
        self.boot()
        persisted = self.call(route)
        self.assertEqual(persisted["selection"]["peak"], index)
        self.assertTrue(prompts.current(persisted, "initial")["approved"])
        self.assertEqual(len(persisted["history"]), 2)
        self.assertEqual(self.call("/api/projects")[0]["status"], "complete")

    def test_external_round_trip_without_live_integration(self):
        route = self.create()
        self.attach(route, "video", self.video.name, self.video.read_bytes())
        image = io.BytesIO()
        Image.new("RGB", (24, 32), "violet").save(image, format="PNG")
        updated = self.attach(route, "reference", "detalhe.png", image.getvalue())
        reference = updated["extra_references"][0]
        self.assertTrue(self.call(route + "/asset/reference/" + reference["id"]).startswith(b"\x89PNG"))
        intent = "Substituir apenas o relógio."
        self.call(route + "/intent", "PATCH", {"intent": intent})
        state = self.analyze(route)
        self.assertIn(intent, prompts.current(state, "initial")["body"])
        self.assertIn("detalhe.png", prompts.current(state, "initial")["body"])
        status = self.call("/api/status")
        self.assertIsNone(status["chatgpt"]["account"])
        self.assertNotIn("token", json.dumps(status).lower())
        packet = self.call(route + "/review-packet", "POST", {"roles": ["video"]})
        self.assertIn(SKILL.read_bytes().decode("utf-8"), packet["packet"])
        evidence = json.loads(packet["packet"].rsplit("\n\nPROJECT EVIDENCE\n", 1)[-1])
        self.assertEqual(evidence["requested_changes"], intent)
        self.assertEqual(evidence["supplemental_references"][0]["name"], "detalhe.png")
        self.call(route + "/asset/visual-batches", status=401, authorized=False)
        with zipfile.ZipFile(io.BytesIO(self.call(route + "/asset/visual-batches"))) as archive:
            manifest = json.loads(archive.read("manifesto.json"))
            self.assertEqual(evidence["visual_sample"], manifest)
            self.assertEqual((manifest["source_frame_count"], manifest["selected_frame_count"]), (36, 12))
            images = [item for batch in manifest["batches"] for item in batch["images"]]
            self.assertEqual([len(batch["images"]) for batch in manifest["batches"]], [5, 5, 2])
            self.assertEqual([item["index"] for item in images], state["selection"]["grid"])
            self.assertEqual(archive.namelist()[1:], [item["file"] for item in images])
            for item in images:
                self.assertEqual(item["time"], state["references"][str(item["index"])]["time"])
                with Image.open(io.BytesIO(archive.read(item["file"]))) as image:
                    self.assertEqual(image.format, "JPEG")
                    self.assertEqual(image.size, (320, 180))
        response = {"diagnostic": "Diagnóstico de teste", "prompts": {"video": "invalid"}}
        self.call(route + "/import-review", "POST",
                  {"review": response, "context": packet["context"]}, status=400)
        response["prompts"]["video"] = prompts.current(state, "video")["body"] + "\nExtra constraint."
        result = self.call(route + "/import-review", "POST", {"review": response, "context": packet["context"]})
        self.assertEqual(prompts.current(result, "video")["source"], "imported")
        self.call(route + "/import-review", "POST",
                  {"review": response, "context": packet["context"]}, status=409)

    def test_semantic_events_interval_and_version_invariants(self):
        route = self.create()
        self.attach(route, "video", self.video.name, self.video.read_bytes())
        state = self.analyze(route)
        anchor = state["selection"]["peak"]
        peak = state["references"][str(anchor)]
        self.assertIn("OPENING STATE", prompts.current(state, "initial")["body"])
        self.assertIn("INTERMEDIATE STATE", prompts.current(state, "peak")["body"])
        self.assertIn("CLOSING STATE", prompts.current(state, "final")["body"])
        self.assertIn("MEASURED TIMELINE", prompts.current(state, "video")["body"])
        self.assertIn("Regional luma", prompts.current(state, "peak")["body"])
        archive_path = route + "/asset/dense-sample?start=0.250&end=1.000&count=10"
        dense = self.call(archive_path)
        self.call(archive_path, status=401, authorized=False)
        with zipfile.ZipFile(io.BytesIO(dense)) as archive:
            manifest = json.loads(archive.read("manifesto.json"))
            frames = manifest["frames"]
            self.assertEqual(len(frames), 10)
            self.assertEqual(frames[0]["index"], 5)
            self.assertEqual(frames[-1]["index"], 18)
            self.assertEqual(frames[0]["time"], "0.277778")
            self.assertEqual(frames[-1]["time"], "1.000000")
            with Image.open(io.BytesIO(archive.read(frames[0]["file"]))) as frame:
                self.assertEqual(frame.size, (320, 180))
        self.call(route + "/asset/dense-sample?start=1.0&end=0.4", status=400)
        packet = self.call(route + "/review-packet", "POST", {"roles": ["peak", "video"]})
        data = {"events": [{"id": "hold", "kind": "pose", "element": "Synthetic marker",
                            "description": "The marker stays slightly right of center.",
                            "start_frame": anchor, "end_frame": anchor,
                            "evidence_frames": [anchor], "confidence": "high"}],
                "continuity": [{"id": "hidden", "visibility": "partial", "element": "Marker edge",
                                "description": "Partial silhouette", "start_frame": anchor,
                                "end_frame": anchor, "evidence_frames": [anchor], "needs_review": True}],
                "frame_observations": [{"id": "light", "frame": anchor, "confidence": "high",
                                        "lighting": "The bright region is below the marker."}],
                "sample_requests": [{"reason": "Confirm the boundary", "start_frame": 10, "end_frame": 20}],
                "peak_recommendation": {"frame": 21, "reason": "Review this alternative pose."}}
        invalid = {**data, "events": [{**data["events"][0], "evidence_frames": [anchor, 36]}]}
        self.call(route + "/import-review", "POST", {"context": packet["context"], "review": {
            "diagnostic": "Synthetic observed facts", "semantic": invalid}}, status=400)
        self.assertNotIn("evidence", self.call(route))
        imported = self.call(route + "/import-review", "POST", {"context": packet["context"], "review": {
            "diagnostic": "Synthetic observed facts", "semantic": data}})
        self.assertEqual(imported["evidence"]["events"][0]["start_time"], peak["time"])
        self.assertEqual(imported["evidence"]["source"], "external")
        self.assertEqual(imported["selection"]["peak"], anchor)
        self.assertEqual(imported["evidence"]["peak_recommendation"]["frame"], 21)
        self.assertEqual(imported["stale"], ["peak", "video"])
        rebuilt = self.call(route + "/generate", "POST", {"roles": imported["stale"]})
        prompt = prompts.current(rebuilt, "peak")
        self.assertIn("The marker stays slightly right of center.", prompt["body"])
        self.assertNotIn("Partial silhouette", prompt["body"])
        self.assertIn("The bright region is below the marker.", prompt["body"])
        self.assertCountEqual(prompt["audit"]["evidence_ids"], ["hold", "light"])
        self.assertEqual(prompts.current(rebuilt, "initial")["number"], 1)
        edited = self.call(route + "/edit-prompt", "POST", {"role": "peak", "body": prompt["body"] + "\nCustom detail."})
        self.assertEqual(prompts.current(edited, "peak")["source"], "edited")
        fixed = self.call(route + "/correction", "POST", {"message": "Refine the edge", "roles": ["peak"]})
        self.assertIn("Custom detail.", prompts.current(fixed, "peak")["body"])
        self.assertEqual(len(fixed["prompts"]["peak"]["versions"]), 4)
        changed = self.call(route + "/evidence", "POST", {"events": [
            {**data["events"][0], "description": "The marker has shifted."}]})
        self.assertEqual(changed["evidence_history"][0]["events"][0]["id"], "hold")
        self.assertEqual(changed["stale"], ["peak", "video"])

    def test_photometry_shared_context_regions_and_continuity(self):
        route = self.create()
        png = io.BytesIO()
        Image.new("RGB", (32, 24), "purple").save(png, format="PNG")
        self.attach(route, "video", self.video.name, self.video.read_bytes())
        self.attach(route, "character", "identity.png", png.getvalue())
        attached = self.attach(route, "reference", "approved.png", png.getvalue())
        approval_id = attached["extra_references"][-1]["id"]
        self.call(route + "/continuity-reference", "POST", {"id": approval_id, "approved": True})
        state = self.analyze(route)
        self.assertEqual(state["continuity_refs"], [approval_id])
        self.assertTrue(self.call(route + "/asset/reference/" + approval_id).startswith(b"\x89PNG"))
        self.call(route + "/asset/reference/" + approval_id, status=401, authorized=False)
        peak = state["selection"]["peak"]
        original_grid = self.call(route + "/asset/grid")
        packet = self.call(route + "/review-packet", "POST", {"roles": ["peak"]})
        for _, title, _ in photometry.RULES:
            self.assertIn(title, packet["packet"])
        self.assertIn("approved.png", packet["packet"])
        self.assertIn('normalized bounds', packet["packet"])
        response = {
            "diagnostic": "Regions were inspected in this synthetic fixture.",
            "photometry": {"shared": {"status": "observed", "pigmentation": "Keep the approved violet undertone.",
                                      "lighting": "Maintain local asymmetry."},
                           "regions": [{
                               "frame": peak, "region": "visible_left", "status": "observed",
                               "note": "Image-left is less illuminated at this anchor.",
                               "bounds": [0, 0, .5, .5], "measurement": {"encoded_luma_mean": -1},
                           }, {
                               "frame": peak, "region": "eyes", "status": "estimated",
                               "note": "The socket edge may be in shadow.",
                           }]},
            "prompts": {"peak": prompts.current(state, "peak")["body"] + "\nAn individually reviewed instruction."},
        }
        revised = self.call(route + "/import-review", "POST", {"context": packet["context"], "review": response})
        self.assertEqual(revised["photometry"]["source"], "external")
        direct = revised["photometry"]["regions"][0]["measurement"]
        self.assertEqual(direct["pixel_count"], 160 * 90)
        self.assertGreaterEqual(direct["encoded_luma_mean"], 0)
        self.assertEqual(revised["stale"], ["initial", "final", "video"])
        updated = self.call(route + "/generate", "POST", {"roles": revised["stale"]})
        self.assertEqual(updated["selection"], state["selection"])
        self.assertEqual(self.call(route + "/asset/grid"), original_grid)
        contexts = []
        for role in ROLES:
            body = prompts.current(updated, role)["body"]
            for _, heading, _ in photometry.RULES:
                self.assertEqual(body.count(heading), 1)
            self.assertIn("PHOTOGRAPHIC FINAL CHECK", body)
            self.assertIn("approved.png", body)
            contexts.append(body.split("SHARED PROJECT CONTEXT\n", 1)[1].split("\n\n", 1)[0])
            if role in {"peak", "video"}:
                self.assertIn("Image-left is less illuminated", body)
                self.assertIn("estimate, verify against the plate", body)
                self.assertIn("direct decoded-pixel measurement", body)
            else:
                self.assertNotIn("Image-left is less illuminated", body)
        self.assertEqual(len(set(contexts)), 1)
        self.assertIn("An individually reviewed instruction.", prompts.current(updated, "peak")["body"])
        self.attach(route, "character", "identity-new.png", png.getvalue())
        replaced = self.call(route + "/generate", "POST", {"roles": list(ROLES)})
        self.assertNotIn("Keep the approved violet undertone.", prompts.current(replaced, "video")["body"])
        self.assertEqual(photometry.shared_context(replaced)["continuity"], [])
        self.assertEqual(replaced["continuity_refs"], [approval_id])
        self.assertEqual(replaced["photometry"]["shared"]["pigmentation"], "Keep the approved violet undertone.")
        confirmed = self.call(route + "/continuity-reference", "POST", {"id": approval_id, "approved": True})
        self.assertEqual(photometry.shared_context(confirmed)["continuity"][0]["id"], approval_id)
        removed = self.call(route + "/upload/reference/" + approval_id, "DELETE")
        self.assertEqual(removed["continuity_refs"], [])

    def test_skill_migration_keeps_versions_and_marks_legacy_prompts(self):
        skill_path = self.directory / "skill.json"
        saved = [{"version": 1, "date": None, "reason": "Skill original", "rules": []},
                 {"version": 2, "date": "2026-01-01", "reason": "Historical approval",
                  "rules": [{"id": "older-rule", "text": "Keep prior guidance.", "category": "geral", "enabled": True}]}]
        write(skill_path, saved)
        first = self.call("/api/skill")
        self.assertEqual(first["versions"][:2], saved)
        self.assertEqual(first, self.call("/api/skill"))
        self.assertEqual(first["active"]["version"], 3)
        self.assertIn("older-rule", {item["id"] for item in first["active"]["rules"]})
        self.call("/api/skill/rule", "POST", {"id": "intrinsic-pigmentation", "enabled": False}, status=409)
        restored = self.call("/api/skill/restore", "POST", {"version": 1})
        self.assertEqual(restored["versions"][:2], saved)
        self.assertEqual({row["id"] for row in restored["active"]["rules"]}, photometry.RULE_IDS)
        route = self.create()
        self.attach(route, "video", self.video.name, self.video.read_bytes())
        before = self.analyze(route)
        path = self.directory / "projects" / before["id"] / "project.json"
        old = read(path)
        version = old["prompts"]["peak"]["versions"][0]
        version.pop("photometry_protocol")
        version["reference"].pop("photometry")
        version["body"] = photometry.without_protocol(version["body"])
        write(path, old)
        loaded = self.call(route)
        self.assertEqual(loaded["stale"], ["peak"])
        self.assertEqual(read(path), old)
        regenerated = self.call(route + "/generate", "POST", {"roles": ["peak"]})
        self.assertEqual(regenerated["selection"], before["selection"])
        self.assertEqual(regenerated["prompts"]["peak"]["versions"][0], version)
        self.assertEqual(prompts.current(regenerated, "peak")["photometry_protocol"], photometry.REVISION)

    def test_remeasurement_preserves_confirmed_references_and_history(self):
        route = self.create()
        self.attach(route, "video", self.video.name, self.video.read_bytes())
        old = self.analyze(route)
        self.call(route + "/selection", "POST", {"index": 4, "role": "peak"})
        state = self.call(route + "/generate", "POST", {"roles": ["peak", "video"]})
        self.call(route + "/remeasure", "POST", status=202)
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            current = self.call(route)
            if current["status"] in {"complete", "failed"}:
                break
            time.sleep(.08)
        self.assertEqual(current["status"], "complete", current["error"])
        self.assertEqual(current["selection"]["peak"], 4)
        self.assertIn(4, current["selection"]["grid"])
        self.assertEqual(current["confirmed_references"]["peak"], 4)
        self.assertEqual(current["prompts"]["peak"], state["prompts"]["peak"])
        self.assertIn("peak", current["stale"])
        self.assertEqual(current["analysis"]["meta"], old["analysis"]["meta"])

    def test_vfr_and_short_clips(self):
        variable = self.root / "variable.mkv"
        media.run(["ffmpeg", "-v", "error", "-f", "lavfi",
                   "-i", "testsrc2=duration=2:size=160x90:rate=20",
                   "-vf", "select=not(mod(n\\,3))+eq(n\\,1)", "-fps_mode", "vfr",
                   "-c:v", "libx264", str(variable)])
        route = self.create()
        self.attach(route, "video", variable.name, variable.read_bytes())
        project = self.analyze(route)
        values = [frame["time"] for frame in self.call(route + "/timeline")["frames"]]
        self.assertEqual(project["analysis"]["meta"]["timing"], "VFR")
        self.assertEqual(values[:4], ["0.000000", "0.050000", "0.150000", "0.300000"])
        single = self.root / "single.mp4"
        media.run(["ffmpeg", "-v", "error", "-f", "lavfi",
                   "-i", "color=black:size=64x64:rate=24", "-frames:v", "1", "-c:v", "libx264", str(single)])
        route = self.create()
        self.attach(route, "video", single.name, single.read_bytes())
        result = self.analyze(route)
        self.assertEqual(result["selection"], {"initial": 0, "peak": 0, "final": 0, "grid": [0]})

    def test_cancel_and_resume_from_measured_frames(self):
        route = self.create()
        self.attach(route, "video", self.video.name, self.video.read_bytes())
        at_grid, proceed = threading.Event(), threading.Event()
        make_grid = media.make_grid

        def pause_at_grid(*args):
            at_grid.set()
            if not proceed.wait(timeout=10):
                raise TimeoutError("test did not release grid stage")
            return make_grid(*args)

        with patch.object(media, "make_grid", side_effect=pause_at_grid):
            self.call(route + "/analyze", "POST", status=202)
            self.assertTrue(at_grid.wait(timeout=12))
            try:
                self.call(route + "/cancel", "POST", status=202)
            finally:
                proceed.set()
            deadline = time.monotonic() + 5
            while self.call(route)["status"] != "cancelled":
                self.assertLess(time.monotonic(), deadline)
                time.sleep(.05)
        with patch.object(media, "analyze", side_effect=AssertionError("The saved measurement should be reused")):
            result = self.analyze(route)
            self.assertEqual(result["analysis"]["meta"]["frame_count"], 36)

    def test_video_comparison_uses_matching_timestamps(self):
        route = self.create()
        self.attach(route, "video", self.video.name, self.video.read_bytes())
        state = self.analyze(route)
        same = self.attach(route, "comparison", self.video.name, self.video.read_bytes())
        result = self.call(route + "/correction", "POST",
                           {"message": "A duração do vídeo final precisa de revisão.",
                            "attachment": same["comparisons"][0]["id"]})
        entry = result["history"][-1]
        self.assertEqual(entry["targets"], ["video"])
        self.assertIn("Diferença de duração: +0.000000 s", entry["diagnostic"])
        self.assertEqual(len(entry["comparison_metrics"]), 3)
        for metrics, role in zip(entry["comparison_metrics"], ROLES[:3]):
            self.assertEqual(metrics["source_time"], state["references"][str(state["selection"][role])]["time"])
            self.assertEqual(metrics["source_time"], metrics["result_time"])
            self.assertEqual(metrics["absolute_delta"], 0)

    def test_workspace_isolation_and_invitation_rotation(self):
        local_client = self.client
        local_route = self.create()
        code_path = self.root / "first.studio-invite"
        second_path = self.root / "second.studio-invite"
        first = self.server.accounts.issue(code_path)
        second = self.server.accounts.issue(second_path)

        def login(path):
            self.client = urllib.request.build_opener(
                urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
            self.call("/api/session", "POST", {"code": path.read_text().strip()})
            return self.client

        first_client = login(code_path)
        self.assertEqual(self.call("/api/status")["workspace"], first)
        first_route = self.create()
        self.attach(first_route, "video", self.video.name, self.video.read_bytes())
        self.call("/api/skill/rule", "POST", {"text": "Somente no primeiro espaço."})
        self.call(local_route, status=404)
        second_client = login(second_path)
        self.assertEqual(self.call("/api/status")["workspace"], second)
        self.assertEqual(self.call("/api/projects"), [])
        self.assertEqual({rule["id"] for rule in self.call("/api/skill")["active"]["rules"]}, photometry.RULE_IDS)
        self.call(first_route, status=404)
        self.call(first_route + "/asset/source", status=404)
        self.call(first_route + "/asset/visual-batches", status=404)
        self.call(first_route + "/asset/character", status=404)
        self.call(first_route + "/asset/dense-sample?start=0&end=1", status=404)
        self.call(first_route, "DELETE", status=404)
        self.attach(first_route, "video", self.video.name, self.video.read_bytes(), status=404)
        self.call("/api/session/revoke", "POST")
        self.call("/api/projects", status=401)
        self.client = first_client
        self.assertEqual(self.call(first_route)["id"], first_route.rsplit("/", 1)[-1])
        self.assertEqual(len(self.call("/api/skill")["active"]["rules"]), 1 + len(photometry.RULE_IDS))
        rotated = self.root / "rotated.studio-invite"
        self.server.accounts.issue(rotated, first)
        self.call(first_route, status=401)
        self.call("/api/session", "POST", {"code": code_path.read_text().strip()}, status=401)
        login(rotated)
        self.call(first_route)
        self.call("/api/session/logout", "POST")
        self.call(first_route, status=401)
        self.client = local_client
        self.call(local_route)
        self.call(first_route, status=404)
        self.assertEqual({rule["id"] for rule in self.call("/api/skill")["active"]["rules"]}, photometry.RULE_IDS)
        self.client = second_client
        self.call("/api/projects", status=401)

    def test_local_launch_redirect_and_ticket_protections(self):
        with patch("studio.server.Handler.log_message") as access_log:
            ticket = self.server.issue_launch_ticket()
            route = "/launch/" + ticket
            self.call(route, headers={"Sec-Fetch-Site": "cross-site"}, status=403, authorized=False)
            self.call(route, headers={"Origin": "https://outside.example"}, status=403, authorized=False)
            self.call(route, headers={"Host": "outside.example"}, status=403, authorized=False)
            self.call(route, headers={"Sec-Fetch-Mode": "cors"}, status=403, authorized=False)
            self.call(route, headers={"Sec-Purpose": "prefetch"}, status=403, authorized=False)
            self.call("/api/status", status=401, authorized=False)
            jar = http.cookiejar.CookieJar()
            self.client = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
            response = self.call(route, headers={"Sec-Fetch-Mode": "navigate"})
            self.assertIn(b"Video Reconstruction Studio", response)
            self.assertEqual(self.call("/api/status")["workspace"], "local")
            secure = next(iter(jar))
            self.assertTrue(secure.has_nonstandard_attr("HttpOnly"))
            self.assertEqual(secure.get_nonstandard_attr("SameSite"), "Strict")
            self.call(route, status=401, authorized=False)
            expired = self.server.issue_launch_ticket()
            with patch("studio.server.time.monotonic", return_value=time.monotonic() + 61):
                self.call("/launch/" + expired, status=401, authorized=False)
            self.assertFalse(ticket in str(access_log.call_args_list))
            self.assertFalse(expired in str(access_log.call_args_list))

    def test_faults_and_local_security(self):
        route = self.create()
        self.call(route + "/analyze", "POST", status=400)
        self.attach(route, "video", "corrompido.mp4", b"broken media", status=422)
        self.attach(route, "character", "script.html", b"<script>alert(1)</script>", status=422)
        self.call("/api/projects", "POST", {"name": "Off origin"},
                  headers={"Origin": "https://other.example"}, status=403)
        self.call("/api/projects", "POST", {"name": "No mutation header"},
                  headers={"X-Studio-Request": "0"}, status=403)
        self.call("/api/projects", headers={"Host": "other.example"}, status=403)
        self.call("/.git/config", status=404)
        self.call("/api/projects/../../skill.json", status=400)
        self.call(route + "/asset/source", status=404)
        self.call("/api/projects", status=401, authorized=False)
        self.call(route + "/asset/source", status=401, authorized=False)
        code_path = self.directory / "access-code"
        self.assertEqual(code_path.stat().st_mode & 0o777, 0o600)
        previous = code_path.read_text().strip()
        ticket = self.server.issue_launch_ticket()
        self.call("/api/session", "POST", {"ticket": ticket})
        self.call("/api/session", "POST", {"ticket": ticket}, status=401, authorized=False)
        self.call("/api/session/revoke", "POST")
        self.call("/api/projects", status=401)
        self.call("/api/session", "POST", {"code": previous}, status=401)
        self.call("/api/session", "POST", {"code": code_path.read_text().strip()})
        self.assertEqual(len(self.call("/api/projects")), 1)


if __name__ == "__main__":
    unittest.main()
