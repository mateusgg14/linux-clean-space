"""End-to-end tests for the local HTTP API and the self-install commands.

Each test gets a private HOME, so cleanup operations can never touch real user
files. The GUI (PyWebView) is not started here; the server runs with
--no-browser, which is the same backend used by the desktop window.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
MAIN = REPO / "src" / "main.py"


class Server:
    def __init__(self, home, dry_run=True):
        self.home = Path(home)
        self.dry_run = dry_run
        self.proc = None
        self.url = None
        self.token = None

    def __enter__(self):
        env = dict(os.environ)
        env["HOME"] = str(self.home)
        env["XDG_DATA_HOME"] = str(self.home / ".local" / "share")
        args = [sys.executable, str(MAIN), "--no-browser", "--keep-alive"]
        if self.dry_run:
            args.append("--dry-run")
        self.proc = subprocess.Popen(
            args, cwd=str(REPO), env=env,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        )
        instance = self.home / ".local/share/linux-clean-space/instance.json"
        deadline = time.time() + 30
        data = None
        while time.time() < deadline:
            if self.proc.poll() is not None:
                output = self.proc.stdout.read() if self.proc.stdout else ""
                raise RuntimeError("server exited early:\n" + output)
            try:
                data = json.loads(instance.read_text(encoding="utf-8"))
                break
            except (OSError, ValueError):
                time.sleep(0.1)
        if not data:
            raise RuntimeError("server did not create instance.json in time")
        self.url = data["url"]
        self.token = self.url.split("t=", 1)[1]
        self.base_url = self.url.split("/?", 1)[0]
        return self

    def __exit__(self, *exc):
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=5)
        if self.proc and self.proc.stdout:
            self.proc.stdout.close()

    def get(self, path, token=True, headers=None):
        h = dict(headers or {})
        if token:
            h["X-Token"] = self.token
        req = urllib.request.Request(self.base_url + path, headers=h)
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as e:
            try:
                return e.code, e.read()
            finally:
                e.close()

    def post(self, path, payload, token=True, headers=None):
        h = {"Content-Type": "application/json"}
        h.update(headers or {})
        if token:
            h["X-Token"] = self.token
        req = urllib.request.Request(
            self.base_url + path,
            data=json.dumps(payload).encode(), headers=h, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as e:
            try:
                return e.code, e.read()
            finally:
                e.close()


class ApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.home = Path(tempfile.mkdtemp(prefix="linux-clean-space-http-"))
        cls.cache = cls.home / ".cache" / "lcs-http-test"
        cls.cache.mkdir(parents=True)
        cls.cache_file = cls.cache / "regenerable.bin"
        cls.cache_file.write_bytes(b"z" * 16384)
        cls.server = Server(cls.home, dry_run=True).__enter__()

    @classmethod
    def tearDownClass(cls):
        cls.server.__exit__(None, None, None)
        shutil.rmtree(cls.home, ignore_errors=True)

    def test_page_requires_token(self):
        status, _ = self.server.get("/", token=False)
        self.assertEqual(status, 403)
        status, body = self.server.get("/?t=" + self.server.token)
        self.assertEqual(status, 200)
        self.assertIn(b"Linux Clean Space", body)

    def test_invalid_token_and_host(self):
        status, _ = self.server.get("/api/health", token=False)
        self.assertEqual(status, 403)
        status, _ = self.server.get("/api/health", headers={"Host": "evil.example"})
        self.assertEqual(status, 403)

    def test_health_and_version(self):
        status, body = self.server.get("/api/health")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["version"], "1.0.0")
        self.assertTrue(json.loads(body)["dry"])

    def test_categories_sizes_and_details(self):
        status, body = self.server.get("/api/cats")
        self.assertEqual(status, 200)
        cats = {c["key"] for c in json.loads(body)["cats"]}
        self.assertIn("cache", cats)
        status, body = self.server.get("/api/size?key=cache")
        self.assertEqual(status, 200)
        self.assertGreater(json.loads(body)["size"], 0)
        status, body = self.server.get("/api/details?key=cache")
        self.assertEqual(status, 200)
        self.assertTrue(any(i["nome"] == "lcs-http-test" for i in json.loads(body)["items"]))
        status, _ = self.server.get("/api/size?key=nao-existe")
        self.assertEqual(status, 404)

    def test_config_roundtrip(self):
        status, body = self.server.post("/api/config", {"dias_sem_uso": 180})
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["dias_sem_uso"], 180)
        status, body = self.server.get("/api/config")
        self.assertEqual(json.loads(body)["dias_sem_uso"], 180)

    def test_dry_run_clean_does_not_delete(self):
        status, body = self.server.post("/api/clean", {"key": "cache"})
        self.assertEqual(status, 200)
        data = json.loads(body)
        self.assertTrue(data["ok"])
        self.assertTrue(data["dry"])
        self.assertTrue(self.cache_file.exists())

    def test_post_rejects_foreign_origin(self):
        status, _ = self.server.post("/api/clean", {"key": "cache"},
                                     headers={"Origin": "http://evil.example"})
        self.assertEqual(status, 403)

    def test_scan_trash_bulk_endpoint_validates_payload(self):
        status, body = self.server.post("/api/scan/trash-bulk", {"paths": ["/etc/passwd"]})
        self.assertEqual(status, 200)
        data = json.loads(body)
        self.assertTrue(data["ok"])
        self.assertEqual(data["count"], 0)
        self.assertEqual(len(data["errors"]), 1)

    def test_logo_svg_sets_sandbox_csp(self):
        req = urllib.request.Request(self.server.base_url + "/logo.svg")
        with urllib.request.urlopen(req, timeout=30) as r:
            self.assertEqual(r.status, 200)
            self.assertEqual(r.headers.get("Content-Security-Policy"), "sandbox")

    def test_app_protect_endpoint_roundtrip(self):
        status, body = self.server.post("/api/app-protect", {"id": "meu-editor", "protect": True})
        self.assertEqual(status, 200)
        data = json.loads(body)
        self.assertTrue(data["ok"])
        self.assertTrue(data["protected"])
        self.assertIn("meu-editor", data["protegidos_extra"])
        status, body = self.server.post("/api/app-protect", {"id": "meu-editor", "protect": False})
        self.assertEqual(status, 200)
        data = json.loads(body)
        self.assertTrue(data["ok"])
        self.assertFalse(data["protected"])
        status, body = self.server.post("/api/app-protect", {"id": "systemd", "protect": True})
        self.assertEqual(status, 200)
        self.assertFalse(json.loads(body)["ok"])


class RealCleanupTests(unittest.TestCase):
    def test_real_cleanup_of_private_cache_only(self):
        home = Path(tempfile.mkdtemp(prefix="linux-clean-space-real-"))
        cache = home / ".cache" / "lcs-real-test"
        cache.mkdir(parents=True)
        victim = cache / "regenerable.bin"
        victim.write_bytes(b"q" * 8192)
        try:
            with Server(home, dry_run=False) as server:
                status, body = server.post("/api/clean", {"key": "cache", "dry": True})
                self.assertEqual(status, 200)
                sim = json.loads(body)
                self.assertTrue(sim["ok"])
                self.assertTrue(sim["dry"])
                self.assertGreater(sim["freed"], 0)
                self.assertTrue(victim.exists())

                status, body = server.post("/api/clean", {"key": "cache"})
                self.assertEqual(status, 200)
                data = json.loads(body)
                self.assertTrue(data["ok"])
                self.assertFalse(data["dry"])
                self.assertGreater(data["freed"], 0)
                self.assertFalse(victim.exists())
        finally:
            shutil.rmtree(home, ignore_errors=True)


class InstallCommandTests(unittest.TestCase):
    def test_install_and_uninstall_in_private_home(self):
        home = Path(tempfile.mkdtemp(prefix="linux-clean-space-install-"))
        env = dict(os.environ, HOME=str(home))
        env["XDG_DATA_HOME"] = str(home / ".local" / "share")
        try:
            subprocess.run([sys.executable, str(MAIN), "--instalar"], env=env,
                           check=True, capture_output=True, text=True, timeout=60)
            launcher = home / ".local/bin/linux-clean-space"
            desktop = home / ".local/share/applications/linux-clean-space.desktop"
            icon = home / ".local/share/icons/hicolor/scalable/apps/linux-clean-space.svg"
            self.assertTrue(launcher.is_file())
            self.assertTrue(desktop.is_file())
            self.assertTrue(icon.is_file())
            version = subprocess.run([str(launcher), "--versao"], env=env,
                                     check=True, capture_output=True, text=True, timeout=30)
            self.assertIn("Linux Clean Space 1.0.0", version.stdout)
            subprocess.run([sys.executable, str(MAIN), "--desinstalar"], env=env,
                           check=True, capture_output=True, text=True, timeout=60)
            self.assertFalse(launcher.exists())
            self.assertFalse(desktop.exists())
            self.assertFalse(icon.exists())
        finally:
            shutil.rmtree(home, ignore_errors=True)


class WaylandIconTests(unittest.TestCase):
    def test_all_icon_sizes_exist_in_assets(self):
        icons_dir = MAIN.parent.parent / "assets" / "icons"
        self.assertTrue((icons_dir / "linux-clean-space.svg").is_file())
        for size in (16, 32, 48, 64, 128, 256, 512):
            self.assertTrue((icons_dir / f"linux-clean-space-{size}.png").is_file(), f"missing {size}px icon")

    def test_wayland_icon_helper_creates_hidden_desktop_without_overwriting(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("lcs_main_test", str(MAIN))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        home = Path(tempfile.mkdtemp(prefix="linux-clean-space-wayland-"))
        try:
            created = mod._garantir_icone_wayland(home=home, system_dirs=())
            self.assertTrue(created)
            desktop = home / ".local/share/applications/linux-clean-space.desktop"
            svg = home / ".local/share/icons/hicolor/scalable/apps/linux-clean-space.svg"
            png256 = home / ".local/share/icons/hicolor/256x256/apps/linux-clean-space.png"
            self.assertTrue(desktop.is_file())
            self.assertTrue(svg.is_file())
            self.assertTrue(png256.is_file())
            txt = desktop.read_text(encoding="utf-8")
            self.assertIn("StartupWMClass=linux-clean-space", txt)
            self.assertIn("Icon=linux-clean-space", txt)
            self.assertIn("NoDisplay=true", txt)

            # Não sobrescreve um .desktop já existente
            desktop.write_text("[Desktop Entry]\nName=Custom\n", encoding="utf-8")
            created_again = mod._garantir_icone_wayland(home=home, system_dirs=())
            self.assertFalse(created_again)
            self.assertEqual(desktop.read_text(encoding="utf-8"), "[Desktop Entry]\nName=Custom\n")
        finally:
            shutil.rmtree(home, ignore_errors=True)


if __name__ == "__main__":
    unittest.main(verbosity=2)
