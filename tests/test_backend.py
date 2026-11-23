"""Unit tests for the Linux Clean Space backend.

These tests never touch the real user data: HOME is redirected to a temporary
directory before the backend module is imported.
"""
import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
SRC = REPO / "src"
TEST_HOME = Path(tempfile.mkdtemp(prefix="linux-clean-space-unit-"))
os.environ["HOME"] = str(TEST_HOME)
os.environ["XDG_DATA_HOME"] = str(TEST_HOME / ".local" / "share")
sys.path.insert(0, str(SRC))

import armazenamento as backend  # noqa: E402


class PathSafetyTests(unittest.TestCase):
    def test_refuses_root_and_home_as_cleanup_target(self):
        with self.assertRaises(ValueError):
            backend.ArquivosCat("root", "root", "root", ["/"])
        with self.assertRaises(ValueError):
            backend.ArquivosCat("home", "home", "home", [str(TEST_HOME)])

    def test_allows_private_tmp_with_age_and_owner_restriction(self):
        cat = backend.ArquivosCat("tmp", "tmp", "tmp", ["/tmp"], idade=3, so_meus=True)
        self.assertEqual(cat.referencia(), "/tmp")

    def test_config_path_validator(self):
        self.assertIsNone(backend._limpar_caminho_config("/"))
        self.assertIsNone(backend._limpar_caminho_config("/usr/share"))
        self.assertIsNone(backend._limpar_caminho_config("relative/path"))
        self.assertIsNone(backend._limpar_caminho_config("/etc/passwd"))
        self.assertEqual(backend._limpar_caminho_config("~/Documentos"),
                         str(TEST_HOME / "Documentos"))


class FormattingTests(unittest.TestCase):
    def test_to_bytes(self):
        self.assertEqual(backend.to_bytes("1", "KB"), 1024)
        self.assertEqual(backend.to_bytes("1,5", "MB"), 1572864)
        self.assertEqual(backend.to_bytes("2", "GB"), 2 * 1024**3)

    def test_fmt_bytes(self):
        self.assertEqual(backend._fmt_bytes(0), "0 B")
        self.assertEqual(backend._fmt_bytes(1024), "1.0 KB")
        self.assertEqual(backend._fmt_bytes(1024**2), "1.0 MB")


class CleanupTests(unittest.TestCase):
    def setUp(self):
        self.cache = TEST_HOME / ".cache" / "linux-clean-space-test"
        self.cache.mkdir(parents=True, exist_ok=True)
        self.file = self.cache / "regenerable.bin"
        self.file.write_bytes(b"x" * 8192)
        self.old_dry = backend.DRY
        backend.DRY = True

    def tearDown(self):
        backend.DRY = self.old_dry
        import shutil
        shutil.rmtree(self.cache, ignore_errors=True)

    def test_dry_run_reports_size_without_deleting(self):
        cat = backend.ArquivosCat("cache-test", "Cache test", "test", [TEST_HOME / ".cache"])
        size = cat.tamanho()
        freed = cat.limpar()
        self.assertGreater(size, 0)
        self.assertEqual(size, freed)
        self.assertTrue(self.file.exists())
        self.assertTrue(backend.DRY)

    def test_real_cleanup_deletes_only_regenerable_test_file(self):
        cat = backend.ArquivosCat("cache-test", "Cache test", "test", [TEST_HOME / ".cache"])
        backend.DRY = False
        freed = cat.limpar()
        self.assertGreater(freed, 0)
        self.assertFalse(self.file.exists())
        self.assertFalse(self.cache.exists())


class ConfigTests(unittest.TestCase):
    def test_roundtrip_and_permissions(self):
        backend.gravar_config({"dias_sem_uso": 90})
        self.assertEqual(backend.ler_config()["dias_sem_uso"], 90)
        self.assertEqual(stat.S_IMODE(backend.CONFIG_PATH.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(backend.DATA_DIR.stat().st_mode), 0o700)
        # Invalid values are ignored instead of corrupting the file.
        backend.gravar_config({"dias_sem_uso": -1})
        self.assertEqual(backend.ler_config()["dias_sem_uso"], 90)


class DataMigrationTests(unittest.TestCase):
    def test_old_data_directory_is_not_used_for_new_data(self):
        self.assertEqual(backend.DATA_DIR, TEST_HOME / ".local/share/linux-clean-space")
        self.assertNotEqual(backend.DATA_DIR, TEST_HOME / ".local/share/cachy-storage")


if __name__ == "__main__":
    unittest.main(verbosity=2)
