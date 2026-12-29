import hashlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import armazenamento as backend  # noqa: E402


class _FakeResp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()
        return False


class PacmanUpdateTests(unittest.TestCase):
    def test_is_pacman_install_only_under_usr_share(self):
        with mock.patch.object(backend, "__file__", "/usr/share/linux-clean-space/armazenamento.py"), \
             mock.patch.object(backend, "tem", side_effect=lambda c: c in ("makepkg", "pacman", "pkexec")):
            self.assertTrue(backend._is_pacman_install())

        with mock.patch.object(backend, "__file__", "/home/mateus/armazenamento-work/src/armazenamento.py"), \
             mock.patch.object(backend, "tem", return_value=True):
            self.assertFalse(backend._is_pacman_install())

    def test_verificar_atualizacao_extracts_arch_assets_and_sha256sums_txt(self):
        rel = {
            "tag_name": "v9.9.9",
            "html_url": f"{backend.REPO_URL}/releases/tag/v9.9.9",
            "body": "Notas da 9.9.9",
            "assets": [
                {
                    "name": "PKGBUILD",
                    "browser_download_url": f"{backend.REPO_URL}/releases/download/v9.9.9/PKGBUILD",
                },
                {
                    "name": "linux-clean-space.install",
                    "browser_download_url": f"{backend.REPO_URL}/releases/download/v9.9.9/linux-clean-space.install",
                },
                {
                    "name": "linux-clean-space-9.9.9.tar.gz",
                    "browser_download_url": f"{backend.REPO_URL}/releases/download/v9.9.9/linux-clean-space-9.9.9.tar.gz",
                },
                {
                    "name": "SHA256SUMS.txt",
                    "browser_download_url": f"{backend.REPO_URL}/releases/download/v9.9.9/SHA256SUMS.txt",
                },
            ],
        }
        payload = json.dumps(rel).encode("utf-8")
        with mock.patch.object(backend, "_ipv4_open", return_value=(200, {}, payload)):
            res = backend.verificar_atualizacao(forcar=True)
        self.assertTrue(res["ok"])
        self.assertTrue(res["disponivel"])
        self.assertTrue(res["pkgbuild_url"].endswith("/PKGBUILD"))
        self.assertTrue(res["install_url"].endswith("/linux-clean-space.install"))
        self.assertEqual(res["tarball_name"], "linux-clean-space-9.9.9.tar.gz")
        self.assertTrue(res["sha256sums_url"].endswith("/SHA256SUMS.txt"))

    def test_aplicar_atualizacao_pacman_verifies_sha_builds_and_installs_via_pkexec(self):
        tar_bytes = b"tarball-content-" * 1000
        pkgbuild_bytes = b"pkgname=linux-clean-space\npkgver=9.9.9\n"
        install_bytes = b"post_install() { :; }\n"
        tar_sha = hashlib.sha256(tar_bytes).hexdigest()
        pkg_sha = hashlib.sha256(pkgbuild_bytes).hexdigest()
        sums_bytes = (
            f"{tar_sha}  linux-clean-space-9.9.9.tar.gz\n"
            f"{pkg_sha}  PKGBUILD\n"
        ).encode("utf-8")

        base = f"{backend.REPO_URL}/releases/download/v9.9.9"
        info = {
            "ok": True,
            "disponivel": True,
            "ultima": "9.9.9",
            "url": f"{backend.REPO_URL}/releases/tag/v9.9.9",
            "pkgbuild_url": f"{base}/PKGBUILD",
            "install_url": f"{base}/linux-clean-space.install",
            "tarball_url": f"{base}/linux-clean-space-9.9.9.tar.gz",
            "tarball_name": "linux-clean-space-9.9.9.tar.gz",
            "sha256sums_url": f"{base}/SHA256SUMS.txt",
        }

        def fake_urlopen(req, timeout=30):
            u = req.full_url if hasattr(req, "full_url") else str(req)
            if u.endswith("/SHA256SUMS.txt"):
                return _FakeResp(sums_bytes)
            if u.endswith("/linux-clean-space-9.9.9.tar.gz"):
                return _FakeResp(tar_bytes)
            if u.endswith("/PKGBUILD"):
                return _FakeResp(pkgbuild_bytes)
            if u.endswith("/linux-clean-space.install"):
                return _FakeResp(install_bytes)
            raise AssertionError(f"Unexpected URL: {u}")

        calls = []

        def fake_run(cmd, cwd=None, capture_output=True, text=True, env=None, timeout=None):
            calls.append((cmd, cwd))
            if cmd[0] == "makepkg":
                pkg = Path(cwd) / "linux-clean-space-9.9.9-1-any.pkg.tar.zst"
                pkg.write_bytes(b"pkg")
                return mock.Mock(returncode=0, stdout="", stderr="")
            if cmd[0] == "pkexec":
                return mock.Mock(returncode=0, stdout="", stderr="")
            raise AssertionError(f"Unexpected cmd: {cmd}")

        old_dry = backend.DRY
        backend.DRY = False
        try:
            with mock.patch.object(backend, "verificar_atualizacao", return_value=info), \
                 mock.patch.object(backend, "_is_pacman_install", return_value=True), \
                 mock.patch.dict("os.environ", {"APPIMAGE": ""}, clear=False), \
                 mock.patch("urllib.request.urlopen", side_effect=fake_urlopen), \
                 mock.patch.object(backend.subprocess, "run", side_effect=fake_run):
                res = backend.aplicar_atualizacao()
        finally:
            backend.DRY = old_dry

        self.assertTrue(res["ok"])
        self.assertTrue(res["restart_required"])
        self.assertTrue(res["sha256_verified"])
        self.assertEqual(res["method"], "pacman")
        self.assertEqual(calls[0][0], ["makepkg", "-f", "--noconfirm"])
        self.assertEqual(calls[1][0][:4], ["pkexec", "pacman", "-U", "--noconfirm"])

    def test_aplicar_atualizacao_pacman_rejects_bad_sha256(self):
        tar_bytes = b"tampered-tarball-" * 1000
        sums_bytes = f"{'0' * 64}  linux-clean-space-9.9.9.tar.gz\n".encode("utf-8")
        base = f"{backend.REPO_URL}/releases/download/v9.9.9"
        info = {
            "ok": True,
            "disponivel": True,
            "ultima": "9.9.9",
            "pkgbuild_url": f"{base}/PKGBUILD",
            "tarball_url": f"{base}/linux-clean-space-9.9.9.tar.gz",
            "tarball_name": "linux-clean-space-9.9.9.tar.gz",
            "sha256sums_url": f"{base}/SHA256SUMS",
        }

        def fake_urlopen(req, timeout=30):
            u = req.full_url if hasattr(req, "full_url") else str(req)
            if u.endswith("/SHA256SUMS"):
                return _FakeResp(sums_bytes)
            if u.endswith("/linux-clean-space-9.9.9.tar.gz"):
                return _FakeResp(tar_bytes)
            raise AssertionError(f"Unexpected URL: {u}")

        with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen), \
             mock.patch.object(backend.subprocess, "run") as m_run:
            res = backend._aplicar_atualizacao_pacman(info)

        self.assertFalse(res["ok"])
        self.assertIn("SHA-256", res["error"])
        m_run.assert_not_called()

    def test_frontend_defines_update_modal_and_cancel_button(self):
        html = backend.HTML
        self.assertIn("function updateModal(", html)
        self.assertIn("function upToDateModal(", html)
        self.assertIn('else if(a==="updmodal"){updateModal()}', html)
        self.assertIn('if(S.update&&S.update.ok&&S.update.disponivel){updateModal()}', html)
        self.assertIn("O que mudou da v", html)
        self.assertIn("Cancelar</button>", html)


if __name__ == "__main__":
    unittest.main(verbosity=2)
