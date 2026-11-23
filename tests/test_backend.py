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
from unittest import mock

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


class IsolationRegistryTests(unittest.TestCase):
    def setUp(self):
        self._uuid = backend._uuid_fs
        self._reg = backend.ISO_REG
        backend.ISO_REG = TEST_HOME / "isolamentos-teste.json"
        if backend.ISO_REG.exists():
            backend.ISO_REG.unlink()

    def tearDown(self):
        backend._uuid_fs = self._uuid
        backend.ISO_REG = self._reg

    def test_registers_by_filesystem_uuid(self):
        backend._uuid_fs = lambda part: "uuid-novo-1234"
        backend.iso_registrar("/dev/sda1", "sda1", 10, 10)
        reg = backend.iso_registro()
        self.assertIn("uuid-novo-1234", reg)
        self.assertEqual(reg["uuid-novo-1234"]["mapeados"], 10)
        self.assertEqual(reg["uuid-novo-1234"]["nome"], "sda1")

    def _particoes_com_uuid(self, uuid):
        import json as _json
        run_orig = backend.run

        def falso(cmd, timeout=60):
            if cmd[:2] == ["lsblk", "-dnb"]:
                return 'NAME="sda" SIZE="500107862016" TYPE="disk" ROTA="1" MODEL="X" TRAN="sata"\n'
            return _json.dumps({"blockdevices": [{"name": "sda", "children": [
                {"name": "sda1", "path": "/dev/sda1", "size": 1000, "fstype": "ext4", "label": "",
                 "type": "part", "mountpoints": [None], "uuid": uuid}]}]})
        backend.run = falso
        try:
            return backend.hd_particoes("/dev/sda")
        finally:
            backend.run = run_orig

    def test_partition_shows_isolated_only_while_uuid_matches(self):
        backend._uuid_fs = lambda part: "uuid-antigo"
        backend.iso_registrar("/dev/sda1", "sda1", 3, 3)
        mesma = self._particoes_com_uuid("uuid-antigo")
        self.assertEqual(mesma[0]["isolada"]["mapeados"], 3)
        # depois de reformatar, o ext4 ganha outro UUID: o registro antigo não pode valer
        reformatada = self._particoes_com_uuid("uuid-depois-de-reformatar")
        self.assertIsNone(reformatada[0]["isolada"])

    def test_no_uuid_means_nothing_is_recorded(self):
        backend._uuid_fs = lambda part: ""
        backend.iso_registrar("/dev/sda1", "sda1", 1, 1)
        self.assertEqual(backend.iso_registro(), {})

    def test_corrupt_registry_is_ignored(self):
        backend.ISO_REG.write_text("{ isto não é json", encoding="utf-8")
        self.assertEqual(backend.iso_registro(), {})


class IsolationFlowTests(unittest.TestCase):
    def setUp(self):
        nomes = ("tem", "hd_listar", "hd_particoes", "DRY", "_uuid_fs", "ISO_REG")
        self._saved = {n: getattr(backend, n) for n in nomes}
        backend.tem = lambda t: True
        backend.ISO_REG = TEST_HOME / "isolamentos-fluxo.json"
        if backend.ISO_REG.exists():
            backend.ISO_REG.unlink()
        backend._uuid_fs = lambda part: "uuid-fluxo"
        backend.ISO.clear()
        backend.ISO["state"] = "idle"

    def tearDown(self):
        for n, v in self._saved.items():
            setattr(backend, n, v)
        backend.ISO.clear()
        backend.ISO["state"] = "idle"

    def _disco(self, tipo):
        backend.hd_listar = lambda: [{"dev": "/dev/sdx", "nome": "sdx", "tipo": tipo, "size": 1,
                                      "modelo": "", "tran": ""}]
        backend.hd_particoes = lambda dev: [{"dev": "/dev/sdx1", "nome": "sdx1", "size": 1, "label": "",
                                             "bloqueada": False, "motivo": ""}]

    def _roda_worker(self, linhas, rc=0):
        class P:
            def __init__(self):
                self.stdout = iter(linhas)

            def wait(self):
                return rc
        backend.ISO.clear()
        backend.ISO.update({"state": "running", "nome": "sdx1", "errs": 0})
        with mock.patch.object(backend.subprocess, "Popen", return_value=P()):
            backend._iso_worker("/dev/sdx1", "")
        return dict(backend.ISO)

    def test_refuses_anything_that_is_not_a_mechanical_disk(self):
        backend.DRY = True
        for tipo in ("SSD", "NVMe", "Cartão"):
            self._disco(tipo)
            r = backend.iso_iniciar("/dev/sdx1", "sdx1")
            self.assertFalse(r["ok"], tipo)
            self.assertIn("HD mecânico", r["error"])
            self.assertEqual(backend.ISO["state"], "idle")

    def test_accepts_mechanical_disk(self):
        backend.DRY = True
        self._disco("HD")
        self.assertTrue(backend.iso_iniciar("/dev/sdx1", "sdx1")["ok"])

    def test_success_is_recorded_and_verified(self):
        s = self._roda_worker(["T x\n", "P 100.0 5:00 10\n", "B 10\n", "D\n"])
        self.assertEqual(s["state"], "done")
        self.assertEqual(s["mapeados"], 10)
        self.assertEqual(s["errs"], 10)
        self.assertFalse(s.get("sem_verificacao"))
        self.assertIn("uuid-fluxo", backend.iso_registro())

    def test_failed_verification_is_flagged_not_hidden(self):
        s = self._roda_worker(["P 100.0 5:00 10\n", "N\n", "D\n"])
        self.assertEqual(s["state"], "done")
        self.assertTrue(s["sem_verificacao"])
        self.assertNotIn("mapeados", s)
        self.assertEqual(backend.iso_registro(), {})

    def test_mismatched_counts_are_not_registered_as_verified(self):
        s = self._roda_worker(["P 100.0 5:00 10\n", "B 9\n", "D\n"])
        self.assertEqual(s["state"], "done")
        self.assertEqual(s["errs"], 10)
        self.assertEqual(s["mapeados"], 9)
        self.assertEqual(backend.iso_registro(), {})

    def test_error_and_cancel_are_not_recorded(self):
        self.assertEqual(self._roda_worker(["E deu ruim\n"], rc=5)["state"], "error")
        self.assertEqual(self._roda_worker(["X\n"], rc=0)["state"], "cancelled")
        self.assertEqual(backend.iso_registro(), {})


if __name__ == "__main__":
    unittest.main(verbosity=2)
