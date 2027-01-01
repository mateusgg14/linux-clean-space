import hashlib
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import armazenamento as A


class TestV160RustAndProjects(unittest.TestCase):
    def test_rust_binary_du_batch_and_hash_match_python(self):
        exe = A._rust_scan_bin()
        if not exe:
            self.skipTest("lcs-scan binary not built in this environment")
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            f1 = p / "a.bin"
            f2 = p / "b.bin"
            data1 = b"linux-clean-space-rust-test" * 500
            data2 = b"other-content-12345" * 100
            f1.write_bytes(data1)
            f2.write_bytes(data2)

            sizes = A._rust_du_batch([str(p)])
            self.assertIsNotNone(sizes)
            self.assertEqual(sizes[str(p)], len(data1) + len(data2))

            hashes = A._rust_hash_files([str(f1), str(f2)], partial=False)
            self.assertIsNotNone(hashes)
            self.assertEqual(hashes[str(f1)], hashlib.sha256(data1).hexdigest())
            self.assertEqual(hashes[str(f2)], hashlib.sha256(data2).hexdigest())

    def test_listar_projetos_and_safety_boundaries(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            proj = home / ".gemini" / "antigravity" / "scratch" / "meu-app"
            (proj / "src").mkdir(parents=True)
            (proj / "src" / "main.py").write_bytes(b"print(1)\n" * 10)
            (proj / "node_modules").mkdir()
            (proj / "node_modules" / "pkg.js").write_bytes(b"x" * 4096)

            with mock.patch.object(A, "HOME", home), mock.patch.object(A, "DRY", True):
                res = A.listar_projetos()
                self.assertTrue(res["ok"])
                self.assertEqual(len(res["items"]), 1)
                it = res["items"][0]
                self.assertEqual(it["name"], "meu-app")
                self.assertEqual(it["source"], "Antigravity")
                self.assertEqual(it["build_size"], 4096)
                self.assertGreaterEqual(it["size"], 4096)

                # Dry-run clean-build does not delete node_modules
                cb = A.limpar_build_projeto(str(proj))
                self.assertTrue(cb["ok"])
                self.assertTrue(cb["dry"])
                self.assertEqual(cb["removed"], 1)
                self.assertTrue((proj / "node_modules").exists())

                # Dry-run trash project does not delete project
                tr = A.mover_projeto_lixeira(str(proj))
                self.assertTrue(tr["ok"])
                self.assertTrue(tr["dry"])
                self.assertTrue(proj.exists())

                # Reject paths outside allowed project roots
                bad = A.mover_projeto_lixeira(str(home))
                self.assertFalse(bad["ok"])
                bad2 = A.limpar_build_projeto("/etc")
                self.assertFalse(bad2["ok"])

    def test_python_fallback_when_rust_binary_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            (home / "Docs").mkdir()
            (home / "Docs" / "f.txt").write_bytes(b"a" * 512)
            cfg_dir = home / ".local" / "share" / "linux-clean-space"
            cfg_dir.mkdir(parents=True)
            with mock.patch.object(A, "HOME", home), \
                 mock.patch.object(A, "DATA_DIR", cfg_dir), \
                 mock.patch.object(A, "CONFIG_PATH", cfg_dir / "config.json"), \
                 mock.patch.object(A, "_rust_scan_bin", return_value=None):
                res = A.listar_pastas_home(limite=5)
                self.assertTrue(res["ok"])
                self.assertEqual(res["engine"], "python")
                self.assertTrue(any(x["name"] == "Docs" for x in res["items"]))

    def test_custom_project_root_and_ai_caches(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            cfg_dir = home / ".local" / "share" / "linux-clean-space"
            cfg_dir.mkdir(parents=True)
            custom_root = home / "MeusCodigos"
            (custom_root / "app-rust").mkdir(parents=True)
            (custom_root / "app-rust" / "main.rs").write_bytes(b"fn main(){}" * 20)
            (home / ".cache" / "huggingface").mkdir(parents=True)
            (home / ".cache" / "huggingface" / "model.bin").write_bytes(b"m" * 1024)

            with mock.patch.object(A, "HOME", home), \
                 mock.patch.object(A, "DATA_DIR", cfg_dir), \
                 mock.patch.object(A, "CONFIG_PATH", cfg_dir / "config.json"):
                add_res = A.adicionar_raiz_projeto(str(custom_root))
                self.assertTrue(add_res["ok"])
                projs = A.listar_projetos()
                self.assertTrue(any(p["name"] == "app-rust" for p in projs["items"]))
                cats = A.montar_categorias()
                self.assertIn("aicaches", cats)
                self.assertEqual(cats["aicaches"].risco, "confira")
                self.assertTrue(cats["aicaches"].restauravel)

    def test_pacman_preview_never_combines_nosave_with_print(self):
        src = (Path(__file__).resolve().parents[1] / "src" / "armazenamento.py").read_text(encoding="utf-8")
        self.assertNotIn('"-Rnsp"', src)

    def test_frontend_v160_markers(self):
        html = A.HTML
        self.assertIn("openProjectsModal", html)
        self.assertIn("⚡ Motor Rust", html)
        self.assertIn("Suas pastas (somente leitura)", html)
        self.assertIn("/api/projects/clean-build", html)
        self.assertIn("/api/projects/trash", html)
        self.assertIn("/api/projects/add-root", html)


if __name__ == "__main__":
    unittest.main()
