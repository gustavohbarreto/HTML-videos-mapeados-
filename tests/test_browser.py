"""Browser checks for the user-facing local workflow."""
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlsplit

from PIL import Image

from studio import media
from studio.server import StudioServer

try:
    from playwright.sync_api import expect, sync_playwright
except ImportError:
    sync_playwright = None


@contextmanager
def launched_studio(directory, port):
    capture = directory / "navigation"
    capture.unlink(missing_ok=True)
    # Observe the exact request delivered to the OS browser opener by --open.
    script = (
        "import sys; from pathlib import Path; from studio import server; "
        "capture = Path(sys.argv.pop(1)); "
        "server.open_browser = lambda address: capture.write_text(address); server.main()"
    )
    with subprocess.Popen([sys.executable, "-c", script, str(capture), "--open", "--port",
                           str(port), "--data-dir", str(directory / "data")],
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) as process:
        try:
            deadline = time.monotonic() + 10
            address = ""
            while time.monotonic() < deadline and process.poll() is None:
                if capture.exists():
                    address = capture.read_text()
                    if address:
                        break
                time.sleep(.03)
            if not address:
                raise AssertionError("O servidor não iniciou a navegação automática.")
            yield address
        finally:
            if process.poll() is None:
                process.send_signal(signal.SIGINT)
            _, diagnostics = process.communicate(timeout=12)
            if process.returncode != 0:
                raise AssertionError("O servidor não encerrou normalmente. " + diagnostics)
            if address and urlsplit(address).path.split("/")[-1] in diagnostics:
                raise AssertionError("Uma autorização de abertura apareceu nos logs.")


@unittest.skipUnless(sync_playwright and media.tools_available(), "Playwright and FFmpeg are required")
class BrowserWorkflow(unittest.TestCase):
    def test_open_authorizes_directly_after_full_server_restart(self):
        with tempfile.TemporaryDirectory() as directory, sync_playwright() as playwright:
            root = Path(directory)
            binary = os.getenv("STUDIO_CHROMIUM") or shutil.which("chromium")
            browser = playwright.chromium.launch(executable_path=binary)
            try:
                page = browser.new_page()
                with launched_studio(root, 0) as url:
                    port = urlsplit(url).port
                    home = f"http://127.0.0.1:{port}/"
                    self.assertEqual(page.request.get(home + "api/status").status, 401)
                    page.goto(url)
                    expect(page).to_have_url(home)
                    expect(page.get_by_role("heading", name="Reconstrução de vídeo")).to_be_visible()
                    expect(page.get_by_label("Código da instalação")).to_be_hidden()
                    self.assertEqual(page.request.get(home + "api/status").json()["workspace"], "local")
                    self.assertEqual(page.request.get(url).status, 401)
                with launched_studio(root, port) as reopened:
                    self.assertEqual(page.request.get(home + "api/status").status, 401)
                    page.goto(reopened)
                    expect(page).to_have_url(home)
                    expect(page.get_by_role("heading", name="Reconstrução de vídeo")).to_be_visible()
                    expect(page.get_by_label("Código da instalação")).to_be_hidden()
                    self.assertEqual(page.request.get(home + "api/status").json()["workspace"], "local")
            finally:
                browser.close()

    def test_upload_play_revise_and_reopen(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            video = root / "browser.webm"
            picture = root / "personagem.png"
            Image.new("RGB", (32, 64), "purple").save(picture)
            media.run(["ffmpeg", "-v", "error", "-f", "lavfi",
                       "-i", "testsrc2=duration=2:size=320x180:rate=18", "-c:v", "libvpx-vp9", str(video)])
            with StudioServer(0, root / "data") as server:
                address = f"http://127.0.0.1:{server.server_port}"
                thread = threading.Thread(target=server.serve_forever, daemon=True)
                thread.start()
                try:
                    with sync_playwright() as browser_tools:
                        binary = os.getenv("STUDIO_CHROMIUM") or shutil.which("chromium")
                        browser = browser_tools.chromium.launch(executable_path=binary)
                        context = browser.new_context(permissions=["clipboard-read", "clipboard-write"],
                                                      viewport={"width": 1360, "height": 900})
                        page = context.new_page()
                        errors = []
                        page.on("pageerror", lambda error: errors.append(str(error)))
                        page.goto(address)
                        expect(page.get_by_role("heading", name="Abrir o Studio")).to_be_visible()
                        page.get_by_label("Código da instalação").fill((root / "data" / "access-code").read_text().strip())
                        page.get_by_role("button", name="Acessar instalação").click()
                        expect(page.get_by_role("heading", name="Reconstrução de vídeo")).to_be_visible()
                        page.get_by_role("button", name="Configurações").click()
                        settings = page.get_by_role("dialog")
                        expect(settings.get_by_text("A conexão direta no site exige aprovação da OpenAI.", exact=False)).to_be_visible()
                        expect(settings.get_by_role("button", name="Conectar ChatGPT")).to_be_disabled()
                        settings.get_by_role("button", name="Fechar janela").click()
                        snapshot = os.getenv("STUDIO_TEST_SCREENSHOT")
                        if snapshot:
                            page.screenshot(path=snapshot)
                        page.locator("#source-input").set_input_files(video)
                        player = page.locator("#source-player")
                        expect(player).to_be_visible()
                        page.wait_for_function("() => document.querySelector('video').readyState >= 2")
                        player.evaluate("(video) => video.play()")
                        page.wait_for_function("() => document.querySelector('video').currentTime > 0.05")
                        player.evaluate("(video) => video.pause()")
                        page.locator("#character-input").set_input_files(picture)
                        character = page.locator("#character-content img")
                        expect(character).to_be_visible()
                        expect(character).to_have_js_property("naturalHeight", 64)
                        page.get_by_role("button", name="Ampliar referência").click()
                        image_dialog = page.get_by_role("dialog")
                        expect(image_dialog.get_by_role("img", name="personagem.png")).to_be_visible()
                        image_dialog.get_by_role("button", name="Zoom").click()
                        expect(image_dialog.locator(".zoomed")).to_be_visible()
                        image_dialog.get_by_role("button", name="Fechar janela").click()
                        page.get_by_label("Alterações desejadas").fill("Substituir somente a mochila.")
                        page.get_by_role("button", name="Analisar vídeo").click()
                        expect(page.get_by_role("heading", name="Informações técnicas")).to_be_visible(timeout=25_000)
                        expect(page.locator(".frame-card")).to_have_count(15)
                        expect(page.get_by_text("Análise semântica pendente", exact=False)).to_be_visible()
                        self.assertEqual(page.locator("body").evaluate(
                            "(element) => getComputedStyle(element).backgroundColor"), "rgb(16, 16, 20)")
                        page.get_by_role("button", name="Ampliar quadro 0").first.click()
                        viewer = page.get_by_role("dialog")
                        expect(viewer.locator("img")).to_be_visible()
                        viewer.get_by_role("button", name="Alternar zoom").click()
                        expect(viewer.locator(".zoomed")).to_be_visible()
                        with page.expect_download() as event:
                            viewer.get_by_role("link", name="Baixar PNG").click()
                        self.assertTrue(event.value.suggested_filename.endswith("0.000000s.png"))
                        viewer.get_by_role("button", name="Próximo").click()
                        expect(viewer.get_by_role("heading")).not_to_contain_text("#0000")
                        viewer.get_by_role("button", name="Fechar janela").click()
                        page.get_by_role("button", name="Linha do tempo").click()
                        viewer.locator("#timeline-index").fill("1")
                        viewer.get_by_role("button", name="Inspecionar quadro").click()
                        expect(viewer.locator("#timeline-preview")).to_contain_text("#0001")
                        viewer.locator("#frame-target").select_option("peak")
                        viewer.get_by_role("button", name="Aplicar quadro").click()
                        page.get_by_role("button", name="Regenerar afetados").click()
                        expect(page.locator("#prompt-peak summary")).to_contain_text("v2")
                        page.locator("#prompt-video summary").click()
                        page.locator("#prompt-video").get_by_role("button", name="Copiar prompt").click()
                        original = page.locator("#prompt-video pre").text_content()
                        copied = page.evaluate("navigator.clipboard.readText()")
                        self.assertEqual(original, copied)
                        self.assertIn("Substituir somente a mochila.", copied)
                        self.assertIn("CROSS-FRAME PHOTOMETRIC AND CHARACTER CONSISTENCY LOCK", copied)
                        page.locator("#review-message").fill("A imagem inicial modificou o cenário.")
                        page.get_by_role("button", name="Registrar correção").click()
                        expect(page.locator("#prompt-initial summary")).to_contain_text("v2")
                        page.locator("#prompt-initial summary").click()
                        page.locator("#prompt-initial").get_by_role("button", name="Histórico e versões").click()
                        viewer.get_by_role("button", name="Comparar com anterior").click()
                        expect(viewer.locator("mark").first).to_be_visible()
                        viewer.get_by_role("button", name="Fechar janela").click()
                        page.get_by_role("button", name="Revisar externamente").first.click()
                        with page.expect_download() as event:
                            viewer.get_by_role("link", name="Baixar lotes de revisão").click()
                        self.assertEqual(event.value.suggested_filename, "lotes-de-revisao.zip")
                        expect(viewer.get_by_role("link", name="Baixar grade")).to_be_visible()
                        viewer.get_by_role("button", name="Fechar janela").click()
                        page.reload()
                        expect(page.locator("#prompt-initial summary")).to_contain_text("v2")
                        page.get_by_role("button", name="Registrar região").click()
                        photo = page.get_by_role("dialog")
                        photo.get_by_label("Estado", exact=True).select_option("observed")
                        photo.get_by_label("Descrição visual").fill("Image-left is in shadow.")
                        photo.locator("#photo-c0").fill("0")
                        photo.locator("#photo-c1").fill("0")
                        photo.get_by_label("Largura").fill("0.5")
                        photo.get_by_label("Altura").fill("0.5")
                        photo.get_by_role("button", name="Salvar região").click()
                        expect(page.locator("#photo-rows")).to_contain_text("Medição direta de luma codificada")
                        page.get_by_role("button", name="Regenerar afetados").click()
                        expect(page.locator("#prompt-peak pre")).to_contain_text("Image-left is in shadow.")
                        for width in (390, 768):
                            page.set_viewport_size({"width": width, "height": 840})
                            self.assertLessEqual(page.evaluate("document.documentElement.scrollWidth"), width)
                        self.assertEqual(errors, [])
                        fallback = browser.new_page(java_script_enabled=False)
                        fallback.goto(address)
                        expect(fallback.get_by_role("heading", name="Abrir o Studio")).to_be_visible()
                        expect(fallback.locator("#boot-note")).to_be_visible()
                        private_context = browser.new_context()
                        private_context.add_init_script("""
                            Object.defineProperty(window, 'localStorage', {get() {
                                throw new DOMException('Storage denied', 'SecurityError');
                            }});
                        """)
                        private_page = private_context.new_page()
                        private_page.goto(address)
                        private_page.get_by_label("Código da instalação").fill(
                            (root / "data" / "access-code").read_text().strip())
                        private_page.get_by_role("button", name="Acessar instalação").click()
                        expect(private_page.get_by_role("heading", name="Reconstrução de vídeo")).to_be_visible()
                        browser.close()
                finally:
                    server.shutdown()
                    server.projects.close()
                    thread.join()


if __name__ == "__main__":
    unittest.main()
