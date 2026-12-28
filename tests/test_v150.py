import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import armazenamento as A


class TestV150Features(unittest.TestCase):
    def test_logo_sistema_path_finds_places_and_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            places = Path(tmp) / "hicolor" / "scalable" / "places"
            places.mkdir(parents=True)
            svg_file = places / "distributor-logo-mytestdistro.svg"
            svg_file.write_text("<svg></svg>", encoding="utf-8")

            with mock.patch.object(A, "_distro_info", return_value={"id": "mytestdistro", "logo": "nonexistent-logo"}):
                with mock.patch("glob.glob", return_value=[]):
                    with mock.patch.object(A, "caminho_icone", return_value=str(svg_file)):
                        res = A._logo_sistema_path()
                        self.assertEqual(res, str(svg_file))

    def test_listar_pastas_home_and_pinning(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            (home / ".minecraft").mkdir()
            (home / ".minecraft" / "big.bin").write_bytes(b"x" * 2048)
            (home / "Jogos").mkdir()
            (home / "Jogos" / "game.bin").write_bytes(b"y" * 4096)

            cfg_dir = home / ".local" / "share" / "linux-clean-space"
            cfg_dir.mkdir(parents=True)

            with mock.patch.object(A, "HOME", home), \
                 mock.patch.object(A, "CONFIG_PATH", cfg_dir / "config.json"), \
                 mock.patch.object(A, "DATA_DIR", cfg_dir):
                res = A.listar_pastas_home(limite=10)
                names = [x["name"] for x in res["items"]]
                self.assertIn("Jogos", names)
                self.assertIn(".minecraft", names)
                mc = next(x for x in res["items"] if x["name"] == ".minecraft")
                self.assertTrue(mc["hidden"])
                self.assertFalse(mc["pinned"])

                # Pin .minecraft
                pin_res = A.alternar_pasta_fixada(str(home / ".minecraft"))
                self.assertTrue(pin_res["ok"])
                self.assertTrue(pin_res["pinned"])

                # Reject outside HOME
                bad_res = A.alternar_pasta_fixada("/etc")
                self.assertFalse(bad_res["ok"])

                # Unpin .minecraft
                unpin_res = A.alternar_pasta_fixada(str(home / ".minecraft"))
                self.assertTrue(unpin_res["ok"])
                self.assertFalse(unpin_res["pinned"])

    def test_app_cache_resumo_and_clear_preserves_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp)
            (data_dir / "config.json").write_text('{"idioma":"pt"}', encoding="utf-8")
            (data_dir / "last-home.json").write_bytes(b"a" * 500)
            (data_dir / "hash-cache.json").write_bytes(b"b" * 300)
            (data_dir / "hd-sda.json").write_bytes(b"c" * 400)
            (data_dir / "history.json").write_bytes(b"d" * 200)

            with mock.patch.object(A, "DATA_DIR", data_dir), \
                 mock.patch.object(A, "HASH_CACHE_PATH", data_dir / "hash-cache.json"), \
                 mock.patch.object(A, "HIST_PATH", data_dir / "scan-history.json"), \
                 mock.patch.object(A, "HD_HIST", data_dir / "hd-sda.json"), \
                 mock.patch.object(A, "SMART_HIST", data_dir / "smart-history.json"), \
                 mock.patch.object(A, "HIST_LIMP", data_dir / "history.json"), \
                 mock.patch.object(A, "DRY", False):
                res = A.app_cache_resumo()
                self.assertEqual(res["scan_bytes"], 800)
                self.assertEqual(res["hd_bytes"], 400)
                self.assertEqual(res["history_bytes"], 200)
                self.assertEqual(res["total"], 1400)

                # Clear only scan cache
                c1 = A.limpar_app_cache("scan")
                self.assertTrue(c1["ok"])
                self.assertEqual(c1["removed"], 2)
                self.assertFalse((data_dir / "last-home.json").exists())
                self.assertTrue((data_dir / "hd-sda.json").exists())
                self.assertTrue((data_dir / "config.json").exists())

                # Clear all remaining caches
                c2 = A.limpar_app_cache("all")
                self.assertTrue(c2["ok"])
                self.assertFalse((data_dir / "hd-sda.json").exists())
                self.assertFalse((data_dir / "history.json").exists())
                # config.json MUST NEVER be deleted
                self.assertTrue((data_dir / "config.json").exists())

    def test_app_cache_clear_respects_dry_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp)
            (data_dir / "last-home.json").write_bytes(b"a" * 500)
            with mock.patch.object(A, "DATA_DIR", data_dir), \
                 mock.patch.object(A, "HASH_CACHE_PATH", data_dir / "hash-cache.json"), \
                 mock.patch.object(A, "HIST_PATH", data_dir / "scan-history.json"), \
                 mock.patch.object(A, "DRY", True):
                c = A.limpar_app_cache("scan")
                self.assertTrue(c["ok"])
                self.assertTrue(c["dry"])
                self.assertTrue((data_dir / "last-home.json").exists())

    def test_frontend_v150_markers(self):
        html = A.HTML
        self.assertIn("#app:focus,#app:focus-visible{outline:none}", html)
        self.assertIn("function renderHistory(", html)
        self.assertIn("function openHomeFoldersModal(", html)
        self.assertIn("scan-stepper", html)
        self.assertIn("scan-live-dirs", html)
        self.assertIn("Limpeza rápida do PC", html)
        self.assertIn("Dados e caches do aplicativo", html)
        self.assertIn("Só o Linux Clean Space", html)
        self.assertIn("Sistema Linux", html)
        self.assertIn("Pastas da Home", html)


if __name__ == "__main__":
    unittest.main()
