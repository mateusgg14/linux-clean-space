"""Unit tests for the Linux Clean Space backend.

These tests never touch the real user data: HOME is redirected to a temporary
directory before the backend module is imported.
"""
import os
import pathlib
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


class SizeCacheTests(unittest.TestCase):
    def test_directory_size_matches_allocated_files_and_ignores_symlink_targets(self):
        with tempfile.TemporaryDirectory(prefix="lcs-size-cache-") as root:
            base = Path(root)
            (base / "nested").mkdir()
            data = base / "nested" / "payload.bin"
            data.write_bytes(b"x" * 16384)
            try:
                (base / "file-link").symlink_to(data)
                (base / "dir-link").symlink_to(base / "nested", target_is_directory=True)
                os.link(data, base / "hardlink.bin")
            except OSError:
                pass
            expected = sum(size for _, size in backend.arquivos(str(base)))
            backend.invalidar_cache_tamanhos()
            self.assertEqual(backend.tamanho_dir(base), expected)

    def test_directory_size_uses_short_cache(self):
        with tempfile.TemporaryDirectory(prefix="lcs-size-cache-") as root:
            (Path(root) / "payload.bin").write_bytes(b"x" * 8192)
            backend.invalidar_cache_tamanhos()
            original = backend.os.scandir
            with mock.patch.object(backend.os, "scandir", wraps=original) as scan:
                first = backend.tamanho_dir(root)
                calls = scan.call_count
                second = backend.tamanho_dir(root)
            self.assertGreater(first, 0)
            self.assertEqual(second, first)
            self.assertEqual(scan.call_count, calls)

    def test_api_size_cache_is_invalidated_after_change(self):
        category = mock.Mock()
        category.tamanho.side_effect = [10, 25]
        with mock.patch.object(backend, "CATS", {"cache-test": category}), \
             mock.patch.object(backend, "PASTAS", {}):
            backend.invalidar_tamanhos()
            self.assertEqual(backend.tamanho_api("cache-test"), 10)
            self.assertEqual(backend.tamanho_api("cache-test"), 10)
            category.tamanho.assert_called_once()
            backend.invalidar_tamanhos()
            self.assertEqual(backend.tamanho_api("cache-test"), 25)
            self.assertEqual(category.tamanho.call_count, 2)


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
        self.assertEqual(backend._fmt_bytes(1023), "1023 B")
        self.assertEqual(backend._fmt_bytes(1024), "1.0 KiB")
        self.assertEqual(backend._fmt_bytes(1024**2), "1.0 MiB")
        self.assertEqual(backend._fmt_bytes(1024**3), "1.0 GiB")
        self.assertEqual(backend._fmt_bytes(1024**4), "1.0 TiB")
        self.assertIn('const u=["B","KiB","MiB","GiB","TiB"]', backend.HTML)
        self.assertIn("while(n>=1024&&i<4)", backend.HTML)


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



class TrashCleanupTests(unittest.TestCase):
    """Limpeza da tela inicial vai para a lixeira do sistema e dá para restaurar."""

    def setUp(self):
        self.old_dry = backend.DRY
        backend.DRY = False
        self.base = TEST_HOME / ".cache" / "lcs-lixeira-test"
        import shutil
        shutil.rmtree(self.base, ignore_errors=True)
        (self.base / "app-a").mkdir(parents=True)
        (self.base / "app-a" / "dados.bin").write_bytes(b"a" * 8192)
        (self.base / "app-b").mkdir(parents=True)
        (self.base / "app-b" / "dados.bin").write_bytes(b"b" * 4096)

    def tearDown(self):
        backend.DRY = self.old_dry
        import shutil
        shutil.rmtree(self.base, ignore_errors=True)

    def _entradas(self):
        return [e for e in backend.lixeira_entradas()
                if e["orig"].startswith(str(TEST_HOME))]

    def test_cleanup_moves_to_trash_and_restores(self):
        cat = backend.ArquivosCat("cache-test", "Cache test", "test", [self.base],
                                  sub_sel=True)
        self.assertTrue(cat.restauravel)
        freed = cat.limpar(only=["app-a"])
        self.assertGreater(freed, 0)
        self.assertFalse((self.base / "app-a").exists())
        self.assertTrue((self.base / "app-b" / "dados.bin").exists())
        entradas = [e for e in self._entradas()
                    if e["orig"] == str(self.base / "app-a")]
        self.assertEqual(len(entradas), 1)
        item = entradas[0]
        self.assertGreater(item["size"], 0)
        info = pathlib.Path(item["info"]).read_text(encoding="utf-8")
        self.assertIn("[Trash Info]", info)
        self.assertIn("Path=", info)
        self.assertIn("DeletionDate=", info)
        r = backend.restaurar_lixeira(item["id"])
        self.assertTrue(r["ok"])
        self.assertEqual((self.base / "app-a" / "dados.bin").read_bytes(), b"a" * 8192)

    def test_cleanup_trash_name_collision(self):
        files = TEST_HOME / ".local/share/Trash/files"
        info = TEST_HOME / ".local/share/Trash/info"
        files.mkdir(parents=True, exist_ok=True)
        info.mkdir(parents=True, exist_ok=True)
        (files / "app-a").mkdir(exist_ok=True)
        (info / "app-a.trashinfo").write_text(
            "[Trash Info]\nPath=/tmp/app-a-antigo\nDeletionDate=2026-01-01T00:00:00\n",
            encoding="utf-8")
        cat = backend.ArquivosCat("cache-test", "Cache test", "test", [self.base],
                                  sub_sel=True)
        cat.limpar(only=["app-a"])
        nomes = sorted(pathlib.Path(e["trash"]).name for e in self._entradas()
                       if e["orig"] == str(self.base / "app-a"))
        self.assertEqual(nomes, ["app-a.1"])

    def test_restore_recreates_missing_parent_and_empty_dir(self):
        cat = backend.ArquivosCat("cache-test", "Cache test", "test", [self.base],
                                  sub_sel=True)
        cat.limpar(only=["app-a"])
        item = [e for e in self._entradas()
                if e["orig"] == str(self.base / "app-a")][0]
        # app recriou a pasta vazia: não bloqueia a restauração
        (self.base / "app-a").mkdir(parents=True)
        r = backend.restaurar_lixeira(item["id"])
        self.assertTrue(r["ok"])
        self.assertTrue((self.base / "app-a" / "dados.bin").exists())
        # pasta pai sumiu: restaurar recria
        cat.limpar(only=["app-b"])
        item = [e for e in self._entradas()
                if e["orig"] == str(self.base / "app-b")][0]
        import shutil
        shutil.rmtree(self.base)
        r = backend.restaurar_lixeira(item["id"])
        self.assertTrue(r["ok"])
        self.assertTrue((self.base / "app-b" / "dados.bin").exists())

    def test_tmp_cleanup_moves_only_old_own_files_to_home_trash(self):
        import time as _time
        raiz = pathlib.Path(tempfile.mkdtemp(prefix="lcs-tmp-test-", dir="/tmp"))
        velho = raiz / "velho.bin"
        novo = raiz / "novo.bin"
        velho.write_bytes(b"v" * 4096)
        novo.write_bytes(b"n" * 4096)
        antigo = _time.time() - 10 * 86400
        os.utime(velho, (antigo, antigo))
        try:
            cat = backend.ArquivosCat("tmp-test", "Tmp", "test", [raiz],
                                      idade=3, so_meus=True)
            freed = cat.limpar()
            self.assertGreater(freed, 0)
            self.assertFalse(velho.exists())
            self.assertTrue(novo.exists())
            entradas = [e for e in backend.lixeira_entradas()
                        if e["orig"] == str(velho)]
            self.assertEqual(len(entradas), 1)
            self.assertTrue(entradas[0]["trash"].startswith(str(TEST_HOME)))
            r = backend.restaurar_lixeira(entradas[0]["id"])
            self.assertTrue(r["ok"])
            self.assertTrue(velho.exists())
        finally:
            import shutil
            shutil.rmtree(raiz, ignore_errors=True)

    def test_system_categories_are_not_restorable(self):
        for cls in (backend.PacmanCat, backend.JournalCat, backend.OrfaosCat,
                    backend.CoredumpCat, backend.FlatpakUnusedCat):
            self.assertFalse(cls().restauravel, cls.__name__)

    def test_trash_ui_markers_and_translations(self):
        self.assertIn("vai para a lixeira", backend.HTML)
        self.assertIn("lixeira · restaurável", backend.HTML)
        self.assertIn("Aqui fica o que a limpeza e a verificação moveram", backend.HTML)
        self.assertIn("This is where cleanup and the deep scan put", backend.HTML)
        self.assertIn("Aquí queda lo que la limpieza", backend.HTML)
        self.assertNotIn("A limpeza apaga de vez", backend.HTML)
        self.assertNotIn("não vai para a lixeira do sistema", backend.HTML)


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
        with mock.patch.object(backend, "_helper_disponivel", return_value=True), \
             mock.patch.object(backend.subprocess, "Popen", return_value=P()):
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
        self.assertTrue(backend.iso_iniciar("/dev/sdx1", "sdx1", backup_ok=True)["ok"])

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


class ScanPerformanceTests(unittest.TestCase):
    def test_large_old_cache_is_candidate_but_recent_or_small_is_not(self):
        now = 2_000_000_000
        self.assertTrue(backend._cache_antigo(120 << 20, now - 31 * 86400, now))
        self.assertFalse(backend._cache_antigo(99 << 20, now - 90 * 86400, now))
        self.assertFalse(backend._cache_antigo(120 << 20, now - 29 * 86400, now))
        self.assertFalse(backend._cache_antigo(120 << 20, 0, now))

    def test_old_known_cache_is_reported_as_review_candidate(self):
        with tempfile.TemporaryDirectory(prefix="lcs-cache-candidate-") as root:
            cache = Path(root) / ".cache" / "pip"
            cache.mkdir(parents=True)
            (cache / "wheel.whl").write_bytes(b"cache-data")
            with (
                mock.patch.object(backend, "HOME", Path(root)),
                mock.patch.object(backend, "_cache_antigo", return_value=True),
            ):
                ctx = backend.Ctx(root, set(), False)
                ctx.prog = backend.Prog(ctx.medir)
                backend.SCAN_CANCEL.clear()
                backend._varrer(root, root, 0, ctx)
            self.assertTrue(any(item[1] == str(cache) and "Cache conhecido" in item[3]
                                for item in ctx.lixo))

    def test_first_home_scan_does_not_run_a_separate_count_pass(self):
        with tempfile.TemporaryDirectory(prefix="lcs-scan-once-") as root:
            tree = {"n": root, "s": 0, "c": [], "r": 0, "l": 0}
            with (
                mock.patch.object(backend, "ler_hist", return_value={}),
                mock.patch.object(backend, "ler_config", return_value={"exclusoes": []}),
                mock.patch.object(backend, "montagens_excluidas", return_value=set()),
                mock.patch.object(backend, "lixeira_caminhos", return_value=set()),
                mock.patch.object(backend, "_contar", side_effect=AssertionError("duplicate walk")),
                mock.patch.object(backend, "_varrer", return_value=(0, tree)) as scan,
                mock.patch.object(backend, "_montar_resultado", return_value={"scope": "home", "seg": 0}),
                mock.patch.object(backend, "_gravar_json"),
                mock.patch.object(backend, "gravar_hist"),
                mock.patch.object(backend, "registrar_paths"),
                mock.patch.object(backend, "caminho_resultado", return_value=Path(root) / "result.json"),
            ):
                backend._worker({"key": "home", "raiz": root, "tipo": "home", "dup": False})
            scan.assert_called_once()
            self.assertEqual(backend.SCAN["state"], "done")


class FlatpakAuditTests(unittest.TestCase):
    def test_runtime_branches_and_extensions_are_linked_to_apps(self):
        apps = "\n".join([
            "\t".join(["org.demo.App25", "Demo 25", "1.0", "system", "12.0 MB", "stable", "x86_64", "org.demo.Platform/x86_64/25.08"]),
            "\t".join(["org.demo.App26", "Demo 26", "1.0", "system", "12.0 MB", "stable", "x86_64", "org.demo.Platform/x86_64/26.08"]),
        ]) + "\n"
        runtimes = "\n".join([
            "\t".join(["org.demo.Platform", "Demo Platform", "25.1", "system", "1.0 GB", "25.08", "x86_64", "org.demo.Platform/x86_64/25.08"]),
            "\t".join(["org.demo.Platform", "Demo Platform", "26.1", "system", "1.0 GB", "26.08", "x86_64", "org.demo.Platform/x86_64/26.08"]),
            "\t".join(["org.demo.Platform.GL.default", "Mesa", "1.0", "system", "400 MB", "25.08", "x86_64", "org.demo.Platform.GL.default/x86_64/25.08"]),
            "\t".join(["org.demo.Platform.GL.default", "Mesa", "2.0", "system", "410 MB", "26.08", "x86_64", "org.demo.Platform.GL.default/x86_64/26.08"]),
        ]) + "\n"
        ext25 = "Ref: runtime/org.demo.Platform/x86_64/25.08\nExtensões: runtime/org.demo.Platform.GL.default/x86_64/25.08\n"
        ext26 = "Ref: runtime/org.demo.Platform/x86_64/26.08\nExtensões: runtime/org.demo.Platform.GL.default/x86_64/26.08\n"
        with mock.patch.object(backend, "run", side_effect=[apps, runtimes, ext25, ext26]):
            rows = backend.parse_flatpak()
        by_ref = {r.get("ref"): r for r in rows if r["kind"] == "runtime"}
        r25 = "runtime/org.demo.Platform/x86_64/25.08"
        r26 = "runtime/org.demo.Platform/x86_64/26.08"
        gl25 = "runtime/org.demo.Platform.GL.default/x86_64/25.08"
        gl26 = "runtime/org.demo.Platform.GL.default/x86_64/26.08"
        self.assertEqual(by_ref[r25]["used_by"], ["Demo 25"])
        self.assertEqual(by_ref[r26]["used_by"], ["Demo 26"])
        self.assertEqual(by_ref[gl25]["used_by"], ["Demo 25"])
        self.assertEqual(by_ref[gl26]["used_by"], ["Demo 26"])
        self.assertEqual(by_ref[gl25]["extension_of"], ["org.demo.Platform"])
        self.assertEqual(by_ref[gl26]["extension_of"], ["org.demo.Platform"])


class PacmanAuditTests(unittest.TestCase):
    def test_empty_orphan_query_is_valid_when_pacman_returns_one(self):
        with mock.patch.object(backend, "tem", return_value=True), \
             mock.patch.object(backend.subprocess, "run",
                               return_value=mock.Mock(returncode=1, stdout="", stderr="")):
            self.assertEqual(backend._consultar_orfaos_pacman(), set())

    def test_orphan_query_returns_package_names(self):
        with mock.patch.object(backend, "tem", return_value=True), \
             mock.patch.object(backend.subprocess, "run",
                               return_value=mock.Mock(returncode=0, stdout="lib-a\nlib-b\n", stderr="")):
            self.assertEqual(backend._consultar_orfaos_pacman(), {"lib-a", "lib-b"})

    def test_failed_orphan_query_is_not_mistaken_for_empty(self):
        with mock.patch.object(backend, "tem", return_value=True), \
             mock.patch.object(backend.subprocess, "run",
                               return_value=mock.Mock(returncode=2, stdout="", stderr="database error")):
            self.assertIsNone(backend._consultar_orfaos_pacman())


class DependencyGraphTests(unittest.TestCase):
    def test_transitive_dependencies_and_orphans(self):
        pkgs = [
            {"name": "app", "app": True, "reason": "explicit", "deps": ["lib1"], "req": [], "size": 1},
            {"name": "lib1", "app": False, "reason": "dep", "deps": ["lib2"], "req": ["app"], "size": 1},
            {"name": "lib2", "app": False, "reason": "dep", "deps": [], "req": ["lib1"], "size": 1},
            {"name": "orfa", "app": False, "reason": "dep", "deps": [], "req": [], "size": 1},
        ]
        backend._grafo_dependencias(pkgs)
        self.assertEqual(pkgs[1]["apps_usando"], ["app"])
        self.assertEqual(pkgs[2]["apps_usando"], ["app"])
        self.assertEqual(pkgs[1]["nvia"], 1)
        self.assertTrue(pkgs[3]["orfao"])
        self.assertFalse(pkgs[2]["orfao"])

    def test_orphan_chain_is_detected_whole(self):
        """Cadeia sem uso: a pede b, b pede c; nenhum app envolvido -> as três são inúteis."""
        pkgs = [
            {"name": "a", "app": False, "reason": "dep", "deps": ["b"], "req": [], "size": 1},
            {"name": "b", "app": False, "reason": "dep", "deps": ["c"], "req": ["a"], "size": 1},
            {"name": "c", "app": False, "reason": "dep", "deps": [], "req": ["b"], "size": 1},
        ]
        backend._grafo_dependencias(pkgs)
        self.assertEqual([p["orfao"] for p in pkgs], [True, True, True])

    def test_dependency_needed_by_explicit_tool_is_not_orphan(self):
        pkgs = [
            {"name": "git", "app": False, "reason": "explicit", "deps": ["perl"], "req": [], "size": 1},
            {"name": "perl", "app": False, "reason": "dep", "deps": [], "req": ["git"], "size": 1},
            {"name": "opt", "app": False, "reason": "dep", "deps": [], "req": [], "optfor": ["git"], "size": 1},
            {"name": "core", "app": False, "reason": "dep", "deps": [], "req": [], "protected": True, "size": 1},
        ]
        backend._grafo_dependencias(pkgs)
        self.assertEqual([p["orfao"] for p in pkgs], [False, False, False, False])


class HdHistoryTests(unittest.TestCase):
    def setUp(self):
        self._hist = backend.HD_HIST
        self._listar = backend.hd_listar
        backend.HD_HIST = TEST_HOME / "hd-history-teste.json"
        if backend.HD_HIST.exists():
            backend.HD_HIST.unlink()
        self.disco = {"dev": "/dev/sdx", "nome": "sdx", "tipo": "SSD", "size": 100,
                      "modelo": "Teste", "tran": "sata", "serial": "SERIAL-1", "wwn": ""}
        backend.hd_listar = lambda: [dict(self.disco)]
        backend.HD.clear()
        backend.HD["state"] = "idle"

    def tearDown(self):
        backend.HD_HIST = self._hist
        backend.hd_listar = self._listar
        backend.HD.clear()
        backend.HD["state"] = "idle"
        if backend.HD_HIST.exists():
            backend.HD_HIST.unlink()

    def _resultado(self, mode, bad=0):
        return {"id": backend.hd_chave(self.disco), "dev": "/dev/sdx", "nome": "sdx", "tipo": "SSD",
                "modelo": "Teste", "mode": mode, "state": "done", "cols": 40, "cells": "111",
                "nc": 3, "done": 3, "cell": 1, "size": 3, "bytes": 3, "vel": 1.0, "pos": 3,
                "bad": bad, "slow": 0, "t": 5, "erro": "", "smart": None, "diag": None}

    def test_saves_basic_and_deep_per_disk(self):
        backend.hd_salvar_resultado(self._resultado("basic"))
        backend.hd_salvar_resultado(self._resultado("deep", bad=2))
        salvo = backend.hd_resultado_salvo("/dev/sdx")
        self.assertIsNotNone(salvo)
        self.assertEqual(set(salvo["checks"]), {"basic", "deep"})
        self.assertEqual(salvo["checks"]["deep"]["bad"], 2)
        self.assertEqual(backend.hd_ultimas(self.disco)["deep"]["bad"], 2)

    def test_idle_status_returns_saved_result(self):
        backend.hd_salvar_resultado(self._resultado("basic"))
        status = backend.hd_status("/dev/sdx")
        self.assertEqual(status["state"], "idle")
        self.assertIn("saved", status)
        self.assertIn("basic", status["saved"]["checks"])

    def test_config_theme_roundtrip(self):
        backend.gravar_config({"tema": "claro"})
        self.assertEqual(backend.ler_config()["tema"], "escuro")  # sem modo claro: sempre escuro
        backend.gravar_config({"tema": "invalido"})
        self.assertEqual(backend.ler_config()["tema"], "escuro")
        backend.gravar_config({"idioma": "en"})
        self.assertEqual(backend.ler_config()["idioma"], "en")
        backend.gravar_config({"idioma": "xx"})
        self.assertEqual(backend.ler_config()["idioma"], "en")
        backend.gravar_config({"idioma": "es"})
        self.assertEqual(backend.ler_config()["idioma"], "es")


import shutil  # noqa: E402


class SubSelecaoTests(unittest.TestCase):
    """Limpeza por item (ex.: só o cache do Brave) dentro de uma categoria."""

    def setUp(self):
        self.base = Path(tempfile.mkdtemp(prefix="lcs-sub-"))
        for nome, n in (("BraveSoftware", 4096), ("mozilla", 8192), ("vazio", 0)):
            d = self.base / nome
            d.mkdir()
            if n:
                (d / "f.bin").write_bytes(b"x" * n)
        (self.base / "solto.txt").write_bytes(b"y" * 4096)
        self.old_dry = backend.DRY
        backend.DRY = False
        self.cat = backend.ArquivosCat("cache-sub", "Cache sub", "t", [self.base], sub_sel=True)

    def tearDown(self):
        backend.DRY = self.old_dry
        shutil.rmtree(self.base, ignore_errors=True)

    def test_detalhes_com_id_e_nome_amigavel(self):
        itens = self.cat.detalhes_itens()
        self.assertEqual({i["id"] for i in itens}, {"BraveSoftware", "mozilla"})  # pasta vazia omitida
        self.assertEqual(itens[0]["id"], "mozilla")  # maior primeiro
        brave = next(i for i in itens if i["id"] == "BraveSoftware")
        self.assertEqual(brave["rotulo"], "Brave")
        self.assertEqual(brave["nome"], "BraveSoftware")

    def test_nomes_amigaveis(self):
        self.assertEqual(backend.nome_amigavel_cache("BraveSoftware"), "Brave")
        self.assertEqual(backend.nome_amigavel_cache("mozilla"), "Firefox")
        self.assertEqual(backend.nome_amigavel_cache("zz_ferramenta_inexistente"), "Zz ferramenta inexistente")

    def test_limpa_so_o_item_marcado(self):
        freed = self.cat.limpar(["BraveSoftware"])
        self.assertGreater(freed, 0)
        self.assertFalse((self.base / "BraveSoftware").exists())
        self.assertTrue((self.base / "mozilla" / "f.bin").exists())
        self.assertTrue((self.base / "solto.txt").exists())

    def test_limpeza_completa_continua_igual(self):
        self.cat.limpar()
        self.assertFalse((self.base / "mozilla" / "f.bin").exists())
        self.assertFalse((self.base / "solto.txt").exists())
        self.assertTrue(self.base.exists())  # a pasta raiz é mantida

    def test_ids_perigosos_sao_ignorados(self):
        fora = self.base.parent / "lcs-fora-teste"
        fora.mkdir(exist_ok=True)
        (fora / "keep").write_text("1")
        try:
            freed = self.cat.limpar(["../lcs-fora-teste", "/etc", "", ".", "..", "a/b", "solto.txt", 5])
            self.assertEqual(freed, 0)
            self.assertTrue((fora / "keep").exists())
            self.assertTrue((self.base / "solto.txt").exists())
        finally:
            shutil.rmtree(fora, ignore_errors=True)

    def test_atalho_simbolico_nao_e_seguido(self):
        alvo = Path(tempfile.mkdtemp(prefix="lcs-alvo-"))
        (alvo / "keep").write_text("1")
        (self.base / "atalho").symlink_to(alvo)
        try:
            self.cat.limpar(["atalho"])
            self.assertTrue((alvo / "keep").exists())
        finally:
            shutil.rmtree(alvo, ignore_errors=True)

    def test_categoria_sem_selecao_recusa_only(self):
        cat = backend.ArquivosCat("c2", "c2", "t", [self.base])
        with self.assertRaises(ValueError):
            cat.limpar(["mozilla"])

    def test_simulacao_nao_apaga(self):
        backend.DRY = True
        freed = self.cat.limpar(["mozilla"])
        self.assertGreater(freed, 0)
        self.assertTrue((self.base / "mozilla" / "f.bin").exists())

    def test_previa_so_dos_itens_marcados(self):
        p = self.cat.prever(only=["BraveSoftware"])
        self.assertEqual(len(p["items"]), 1)
        self.assertTrue(p["items"][0]["nome"].endswith("BraveSoftware/f.bin"))

    def test_flatpak_cache_por_app(self):
        a = TEST_HOME / ".var/app/org.exemplo.App/cache"
        b = TEST_HOME / ".var/app/org.outro.App/cache"
        for d in (a, b):
            d.mkdir(parents=True, exist_ok=True)
            (d / "f").write_bytes(b"z" * 4096)
        try:
            cat = backend.FlatpakCacheCat()
            ids = {i["id"] for i in cat.detalhes_itens()}
            self.assertTrue({"org.exemplo.App", "org.outro.App"} <= ids)
            cat.limpar(["org.exemplo.App"])
            self.assertFalse((a / "f").exists())
            self.assertTrue(a.exists())  # a pasta cache do app é mantida
            self.assertTrue((b / "f").exists())
        finally:
            shutil.rmtree(TEST_HOME / ".var", ignore_errors=True)


class ScanSafetyAndEfficiencyTests(unittest.TestCase):
    def setUp(self):
        self.old_dry = backend.DRY
        backend.DRY = False

    def tearDown(self):
        backend.DRY = self.old_dry
        backend.RESULTADO.update({"key": None, "dados": None})
        backend.RESULT_PATHS.clear()
        backend.RESULT_GROUPS.clear()

    def test_flatpak_leftovers_ignored_when_command_fails(self):
        app_dir = TEST_HOME / ".var" / "app" / "org.demo.App"
        app_dir.mkdir(parents=True, exist_ok=True)
        (app_dir / "data.db").write_bytes(b"important" * 200)
        try:
            ctx = backend.Ctx(str(TEST_HOME), set(), False)
            with mock.patch.object(backend, "tem", return_value=True), \
                 mock.patch.object(backend.subprocess, "run",
                                   return_value=mock.Mock(returncode=1, stdout="", stderr="dbus error")):
                backend._lixo_flatpak(ctx)
            self.assertEqual(ctx.lixo, [])
        finally:
            shutil.rmtree(TEST_HOME / ".var", ignore_errors=True)

    def test_motivo_bloqueio_blocks_symlink_escape_and_sensitive_dirs(self):
        with tempfile.TemporaryDirectory(prefix="lcs-safety-") as root:
            base = Path(root)
            ssh = base / ".ssh"
            keyrings = base / ".local" / "share" / "keyrings"
            app_data = base / ".local" / "share" / "linux-clean-space"
            ssh.mkdir(parents=True)
            keyrings.mkdir(parents=True)
            app_data.mkdir(parents=True)
            key = ssh / "id_ed25519"
            key.write_text("secret")
            kr = keyrings / "login.keyring"
            kr.write_text("secret")
            cfg = app_data / "config.json"
            cfg.write_text("{}")
            link_dir = base / "atalho_ssh"
            link_dir.symlink_to(ssh)
            with mock.patch.object(backend, "HOME", base), \
                 mock.patch.object(backend, "DATA_DIR", app_data):
                self.assertEqual(backend.motivo_bloqueio(str(key))[0], "sensivel")
                self.assertEqual(backend.motivo_bloqueio(str(link_dir / "id_ed25519"))[0], "sensivel")
                self.assertEqual(backend.motivo_bloqueio(str(kr))[0], "sensivel")
                self.assertEqual(backend.motivo_bloqueio(str(cfg))[0], "sensivel")
                self.assertEqual(backend.motivo_bloqueio("/run/dbus/system_bus_socket")[0], "sistema")
                self.assertEqual(backend.motivo_bloqueio("/run/media/mateus/HD2")[0], "sistema")
                self.assertTrue(backend._eh_caminho_sistema("/run/media/mateus/HD2", permitir_ponto_media=False))
                self.assertFalse(backend._eh_caminho_sistema("/run/media/mateus/HD2", permitir_ponto_media=True))
                self.assertFalse(backend._eh_caminho_sistema("/run/media/mateus/HD2/filme.mkv"))

    def test_config_preserves_exclusoes_scan_pastas_and_limites(self):
        with tempfile.TemporaryDirectory(prefix="lcs-cfg-") as root:
            base = Path(root)
            alvo = base / "MeusProjetos"
            alvo.mkdir()
            cfg = backend.gravar_config({
                "exclusoes": [str(alvo), "/etc/passwd", "relativo"],
                "scan_pastas": [str(alvo), "/usr/bin"],
                "limites": {"dup_min_mb": 25, "old_dias": 90, "big_min_mb": -5},
            })
            self.assertEqual(cfg["exclusoes"], [str(alvo.resolve())])
            self.assertEqual(cfg["scan_pastas"], [str(alvo.resolve())])
            self.assertEqual(cfg["limites"]["dup_min_mb"], 25)
            self.assertEqual(cfg["limites"]["old_dias"], 90)
            self.assertEqual(cfg["limites"]["big_min_mb"], 1)
            lido = backend.ler_config()
            self.assertEqual(lido["exclusoes"], [str(alvo.resolve())])
            self.assertEqual(lido["scan_pastas"], [str(alvo.resolve())])
            self.assertEqual(lido["limites"]["dup_min_mb"], 25)

    def test_targeted_size_cache_invalidation_keeps_unrelated_folders(self):
        with tempfile.TemporaryDirectory(prefix="lcs-cache-target-") as root:
            base = Path(root)
            cache_dir = base / "cache"
            docs_dir = base / "docs"
            cache_dir.mkdir()
            docs_dir.mkdir()
            (cache_dir / "a.bin").write_bytes(b"a" * 8192)
            (docs_dir / "b.bin").write_bytes(b"b" * 8192)
            backend.invalidar_tamanhos()
            c_sz = backend.tamanho_dir(cache_dir)
            d_sz = backend.tamanho_dir(docs_dir)
            self.assertGreater(c_sz, 0)
            self.assertGreater(d_sz, 0)
            backend.invalidar_tamanhos_caminhos([str(cache_dir)])
            self.assertNotIn(str(cache_dir.resolve()), backend._TAM_CACHE)
            self.assertIn(str(docs_dir.resolve()), backend._TAM_CACHE)

    def test_lixo_marks_review_items_and_restricts_installer_to_download_dir(self):
        with tempfile.TemporaryDirectory(prefix="lcs-lixo-") as root:
            base = Path(root)
            dl = base / "Downloads"
            proj = base / "Projetos" / "downloads"
            dl.mkdir(parents=True)
            proj.mkdir(parents=True)
            antigo = time.time() - 90 * 86400
            part = dl / "iso.part"
            exe_dl = dl / "setup.exe"
            exe_proj = proj / "fixture.exe"
            part.write_bytes(b"p" * 4096)
            exe_dl.write_bytes(b"e" * 4096)
            exe_proj.write_bytes(b"f" * 4096)
            for p in (part, exe_dl, exe_proj):
                os.utime(p, (antigo, antigo))
            with mock.patch.object(backend, "HOME", base), \
                 mock.patch.object(backend, "PASTAS", {"dir:downloads": {"path": str(dl)}}):
                ctx = backend.Ctx(str(base), set(), False)
                ctx.prog = backend.Prog(ctx.medir)
                backend.SCAN_CANCEL.clear()
                backend._varrer(str(base), str(base), 0, ctx)
            por_path = {item[1]: item for item in ctx.lixo}
            self.assertIn(str(part), por_path)
            self.assertFalse(por_path[str(part)][4])  # seguro para seleção automática
            self.assertIn(str(exe_dl), por_path)
            self.assertTrue(por_path[str(exe_dl)][4])  # instalador exige revisão
            self.assertNotIn(str(exe_proj), por_path)  # fora de ~/Downloads não vira lixo

    def test_duplicate_last_copy_protection_and_bulk_trash(self):
        with tempfile.TemporaryDirectory(prefix="lcs-dups-") as root:
            base = Path(root)
            f1 = base / "a.bin"
            f2 = base / "b.bin"
            junk = base / "old.part"
            payload = b"dup-data" * 16384
            f1.write_bytes(payload)
            f2.write_bytes(payload)
            junk.write_bytes(b"j" * 4096)
            trash = base / ".local" / "share" / "Trash"
            (trash / "files").mkdir(parents=True)
            (trash / "info").mkdir(parents=True)
            with mock.patch.object(backend, "HOME", base), \
                 mock.patch.object(backend, "DATA_DIR", base / ".local" / "share" / "linux-clean-space"), \
                 mock.patch.object(backend, "TRASH_HIST", base / ".local" / "share" / "linux-clean-space" / "lixeira.json"), \
                 mock.patch.object(backend, "HASH_CACHE_PATH", base / ".local" / "share" / "linux-clean-space" / "hash-cache.json"), \
                 mock.patch.object(backend, "_trash_destino", return_value=(trash, trash / "files", trash / "info")):
                dados = {
                    "scope": "custom",
                    "lixo": [{"p": str(junk), "s": 4096, "m": 0, "t": True, "w": "Download incompleto"}],
                    "big": [], "old": [], "tipo_arqs": {},
                    "dups": {"grupos": [{"id": 0, "size": len(payload), "n": 2, "mais": 0, "arqs": [
                        {"p": str(f1), "t": True, "m": 0},
                        {"p": str(f2), "t": True, "m": 0},
                    ]}], "desperdicio": len(payload), "total_grupos": 1, "total_arqs": 2},
                }
                backend.RESULTADO.update({"key": "custom", "dados": dados})
                backend.registrar_paths(dados)
                res = backend.mover_lote_para_lixeira([str(junk), str(f1), str(f2)])
            self.assertEqual(res["count"], 2)
            self.assertEqual(set(res["moved"]), {str(junk), str(f1)})
            self.assertEqual(len(res["errors"]), 1)
            self.assertIn("última cópia", res["errors"][0]["error"])
            self.assertFalse(junk.exists())
            self.assertFalse(f1.exists())
            self.assertTrue(f2.exists())

    def test_scan_finds_duplicates_and_populates_hash_cache(self):
        with tempfile.TemporaryDirectory(prefix="lcs-scan-dups-") as root:
            base = Path(root)
            d1 = base / "a"
            d2 = base / "b"
            d1.mkdir()
            d2.mkdir()
            payload = b"12345678" * (150 * 1024)  # ~1.2 MB
            p1 = d1 / "dup1.bin"
            p2 = d2 / "dup2.bin"
            uniq = d2 / "unique.bin"
            p1.write_bytes(payload)
            p2.write_bytes(payload)
            uniq.write_bytes(b"abcdefgh" * (160 * 1024))
            hc = base / "hash-cache.json"
            with mock.patch.object(backend, "HOME", base), \
                 mock.patch.object(backend, "HASH_CACHE_PATH", hc):
                ctx = backend.Ctx(str(base), set(), True, {"dup_min_mb": 1})
                ctx.prog = backend.Prog(ctx.medir)
                backend.SCAN["fase"] = {"i": 1, "nome": "Procurando duplicados", "sub": "", "prog": ctx.prog}
                backend.SCAN_CANCEL.clear()
                backend._varrer(str(base), str(base), 0, ctx)
                dups = backend._achar_duplicados(ctx, backend.SCAN["fase"])
                self.assertEqual(len(dups), 1)
                self.assertEqual(dups[0][1], sorted([str(p1), str(p2)]))
                self.assertTrue(hc.is_file())
                # Segunda passagem reaproveita o cache de hashes sem precisar reler os arquivos inteiros.
                ctx2 = backend.Ctx(str(base), set(), True, {"dup_min_mb": 1})
                ctx2.prog = backend.Prog(ctx2.medir)
                backend._varrer(str(base), str(base), 0, ctx2)
                with mock.patch.object(backend, "_hash_arquivo", side_effect=AssertionError("hash cache missed")):
                    dups2 = backend._achar_duplicados(ctx2, backend.SCAN["fase"])
                self.assertEqual(dups2, dups)


class SecurityHardeningTests(unittest.TestCase):
    def test_arquivos_cat_refuses_system_and_sensitive_dirs(self):
        ssh = TEST_HOME / ".ssh"
        ssh.mkdir(parents=True, exist_ok=True)
        with self.assertRaises(ValueError):
            backend.ArquivosCat("sys", "sys", "sys", ["/etc/ssh"])
        with self.assertRaises(ValueError):
            backend.ArquivosCat("ssh", "ssh", "ssh", [str(ssh)])

    def test_pre_desinstalar_blocks_user_protected_dependency(self):
        pkgs = [
            {"name": "app-teste", "size": 100},
            {"name": "meu-pacote-critico", "size": 200},
        ]
        with mock.patch.object(backend, "coletar_apps", return_value={"pacman": pkgs}), \
             mock.patch.object(backend, "ler_config", return_value={"protegidos_extra": ["meu-pacote-critico"]}), \
             mock.patch.object(backend.subprocess, "run",
                               return_value=mock.Mock(returncode=0, stdout="app-teste\nmeu-pacote-critico\n", stderr="")):
            res = backend.pre_desinstalar_pacman("app-teste")
        self.assertFalse(res["ok"])
        self.assertIn("meu-pacote-critico", res["error"])

    def test_pre_desinstalar_classifica_dependencias(self):
        pkgs = [
            {"name": "app-teste", "size": 100, "app": True, "display": "App Teste",
             "deps": ["lib-exclusiva", "lib-compartilhada", "lib-sistema"]},
            {"name": "lib-exclusiva", "size": 40, "deps": [], "req": ["app-teste"],
             "apps_usando": ["app-teste"], "reason": "dep"},
            {"name": "lib-compartilhada", "size": 60, "deps": [], "req": ["app-teste", "outro-app"],
             "apps_usando": ["app-teste", "outro-app"], "reason": "dep"},
            {"name": "outro-app", "size": 10, "app": True, "display": "Outro App", "deps": ["lib-compartilhada"]},
            {"name": "lib-sistema", "size": 70, "deps": [], "req": ["app-teste"],
             "apps_usando": ["app-teste"], "reason": "dep", "is_system": True, "protected": True},
        ]
        with mock.patch.object(backend, "coletar_apps", return_value={"pacman": pkgs}), \
             mock.patch.object(backend, "ler_config", return_value={"protegidos_extra": []}), \
             mock.patch.object(backend.subprocess, "run",
                               return_value=mock.Mock(returncode=0, stdout="app-teste\nlib-exclusiva\n", stderr="")):
            res = backend.pre_desinstalar_pacman("app-teste")
        self.assertTrue(res["ok"])
        self.assertEqual([i["name"] for i in res["deps_exclusivas"]], ["lib-exclusiva"])
        mantidas = {i["name"]: i["motivo"] for i in res["deps_mantidas"]}
        self.assertIn("Outro App", mantidas["lib-compartilhada"])
        self.assertEqual(mantidas["lib-sistema"], "Componente do sistema")
        self.assertEqual(res["size_so_app"], 100)
        self.assertEqual(res["size_com_deps"], 140)

    def test_desinstalar_so_app_usa_rn_sem_deps(self):
        pre = {"ok": True, "pkgs": ["app-teste", "lib-exclusiva"],
               "size": 140, "size_so_app": 100, "size_com_deps": 140}
        old_dry = backend.DRY
        backend.DRY = False
        try:
            with mock.patch.object(backend, "pre_desinstalar_pacman", return_value=pre), \
                 mock.patch.object(backend, "_salvar_lista_removidos"), \
                 mock.patch.object(backend, "como_root", return_value="") as mroot:
                freed = backend.desinstalar_app({"kind": "pacman", "id": "app-teste", "com_deps": False})
        finally:
            backend.DRY = old_dry
        self.assertEqual(freed, 100)
        self.assertIn("-Rn", mroot.call_args[0][0])
        self.assertNotIn("-Rns", mroot.call_args[0][0])

    def test_pre_desinstalar_flatpak_runtime_compartilhado(self):
        flat = [
            {"id": "org.exemplo.App", "name": "App", "kind": "app", "size": 100,
             "inst": "user", "runtime": "runtime/org.freedesktop.Platform/x86_64/24.08", "data_size": 5},
            {"id": "org.exemplo.Outro", "name": "Outro", "kind": "app", "size": 50,
             "inst": "user", "runtime": "runtime/org.freedesktop.Platform/x86_64/24.08"},
            {"id": "org.freedesktop.Platform", "name": "Freedesktop Platform", "kind": "runtime",
             "size": 500, "inst": "user", "ref": "runtime/org.freedesktop.Platform/x86_64/24.08"},
        ]
        with mock.patch.object(backend, "coletar_apps", return_value={"flatpak": flat}):
            res = backend.pre_desinstalar_flatpak("org.exemplo.App")
        self.assertTrue(res["ok"])
        self.assertFalse(res["runtime"]["exclusivo"])
        self.assertEqual(res["runtime"]["outros"], ["Outro"])
        self.assertEqual(res["size_com_deps"], 100)

    def test_pre_remover_orfaos_uses_rnsp_and_blocks_protected_output(self):
        pkgs = [{"name": "lib-orfa", "size": 50, "orfao": True}]
        with mock.patch.object(backend, "coletar_apps", return_value={"pacman": pkgs}), \
             mock.patch.object(backend, "ler_config", return_value={"protegidos_extra": ["meu-pacote-critico"]}), \
             mock.patch.object(backend.subprocess, "run",
                               return_value=mock.Mock(returncode=0, stdout="lib-orfa\nmeu-pacote-critico\n", stderr="")) as mrun:
            res = backend.pre_remover_orfaos("orfao")
        self.assertFalse(res["ok"])
        self.assertIn("-Rnsp", mrun.call_args[0][0])
        self.assertIn("meu-pacote-critico", res["error"])

    def test_orfaos_cat_limpar_saves_backup_list_0600(self):
        cat = backend.OrfaosCat()
        old_dry = backend.DRY
        backend.DRY = False
        try:
            with tempfile.TemporaryDirectory(prefix="lcs-orf-") as root:
                data_dir = Path(root) / "data"
                with mock.patch.object(backend, "DATA_DIR", data_dir), \
                     mock.patch.object(backend, "pre_remover_orfaos",
                                       return_value={"ok": True, "pkgs": ["lib-a", "lib-b"], "size": 123}), \
                     mock.patch.object(backend, "como_root", return_value="") as mroot:
                    freed = cat.limpar()
                self.assertEqual(freed, 123)
                mroot.assert_called_once()
                salvos = list(data_dir.glob("removidos-*.txt"))
                self.assertEqual(len(salvos), 1)
                self.assertEqual(stat.S_IMODE(salvos[0].stat().st_mode), 0o600)
                self.assertEqual(salvos[0].read_text(encoding="utf-8"), "lib-a\nlib-b\n")
        finally:
            backend.DRY = old_dry

    def test_flatpak_leftovers_ignored_when_list_is_empty_with_multiple_dirs(self):
        base = TEST_HOME / ".var" / "app"
        (base / "org.demo.One").mkdir(parents=True, exist_ok=True)
        (base / "org.demo.Two").mkdir(parents=True, exist_ok=True)
        try:
            ctx = backend.Ctx(str(TEST_HOME), set(), False)
            with mock.patch.object(backend, "tem", return_value=True), \
                 mock.patch.object(backend.subprocess, "run",
                                   return_value=mock.Mock(returncode=0, stdout="", stderr="")):
                backend._lixo_flatpak(ctx)
            self.assertEqual(ctx.lixo, [])
        finally:
            import shutil
            shutil.rmtree(TEST_HOME / ".var", ignore_errors=True)

    def test_hd_particoes_blocks_submounts_esp_and_luks(self):
        import json as _json
        sample = _json.dumps({"blockdevices": [{"name": "sda", "children": [
            {"name": "sda1", "path": "/dev/sda1", "size": 1000, "fstype": "vfat",
             "parttype": backend.PARTTYPE_ESP, "label": "EFI", "type": "part", "mountpoints": [None]},
            {"name": "sda2", "path": "/dev/sda2", "size": 1000, "fstype": "crypto_LUKS",
             "parttype": "", "label": "", "type": "part", "mountpoints": [None]},
            {"name": "sda3", "path": "/dev/sda3", "size": 1000, "fstype": "ext4",
             "parttype": "", "label": "logs", "type": "part", "mountpoints": ["/var/log"]},
            {"name": "sda4", "path": "/dev/sda4", "size": 1000, "fstype": "ext4",
             "parttype": "", "label": "dados", "type": "part", "mountpoints": [None]},
        ]}]})
        with mock.patch.object(backend, "hd_listar", return_value=[{"dev": "/dev/sda"}]), \
             mock.patch.object(backend, "run", return_value=sample):
            parts = {p["nome"]: p for p in backend.hd_particoes("/dev/sda")}
        self.assertTrue(parts["sda1"]["bloqueada"])
        self.assertTrue(parts["sda2"]["bloqueada"])
        self.assertTrue(parts["sda3"]["bloqueada"])
        self.assertFalse(parts["sda4"]["bloqueada"])

    def test_restaurar_lixeira_blocks_sensitive_user_dir(self):
        ssh_key = str(TEST_HOME / ".ssh" / "id_ed25519")
        fake_item = {"id": "abc", "orig": ssh_key, "trash": "/tmp/fake", "info": "/tmp/fake.trashinfo"}
        with mock.patch.object(backend, "lixeira_entradas", return_value=[fake_item]):
            with self.assertRaises(RuntimeError):
                backend.restaurar_lixeira("abc")

    def test_single_source_helper_no_inline_fallback(self):
        self.assertFalse(hasattr(backend, "HD_HELPER"))
        self.assertFalse(hasattr(backend, "ISO_HELPER"))
        src = (SRC / "armazenamento.py").read_text(encoding="utf-8")
        self.assertNotIn('"python3", "-c", HD_HELPER', src)
        self.assertNotIn('"python3", "-c", ISO_HELPER', src)
        with mock.patch.object(backend, "_helper_disponivel", return_value=False), \
             mock.patch.object(backend, "tem", return_value=True), \
             mock.patch.object(backend, "hd_listar", return_value=[{"dev": "/dev/sda", "nome": "sda", "tipo": "HD", "size": 1, "modelo": "", "tran": ""}]):
            r = backend.hd_iniciar("/dev/sda", "basic")
            self.assertFalse(r["ok"])
            self.assertIn("auxiliar privilegiado", r["error"].lower())

    def test_cancel_file_is_unpredictable_and_private(self):
        c1 = backend._novo_cancel_file("hd-cancel")
        c2 = backend._novo_cancel_file("hd-cancel")
        self.assertNotEqual(c1, c2)
        self.assertTrue(c1.startswith(str(backend.PRIVATE_TMP) + "/"))
        self.assertEqual(stat.S_IMODE(backend.PRIVATE_TMP.stat().st_mode), 0o700)

    def test_clean_modal_and_settings_safety_markers(self):
        self.assertIn("Remoção definitiva", backend.HTML)
        self.assertIn("Simular (não apaga)", backend.HTML)
        self.assertIn("id=\"protcfg\"", backend.HTML)
        self.assertIn("id=\"exclcfg\"", backend.HTML)
        self.assertIn("mantido por 30 dias", backend.HTML)
        self.assertNotIn("Itens como lixeira e pacotes órfãos", backend.HTML)

    def test_cache_impact_classification(self):
        self.assertEqual(backend._impacto_cache("thumbnails")[0], "rapido")
        self.assertEqual(backend._impacto_cache("fontconfig")[0], "rapido")
        self.assertEqual(backend._impacto_cache("yay")[0], "lento")
        self.assertEqual(backend._impacto_cache("huggingface")[0], "lento")
        self.assertEqual(backend._impacto_cache("app-desconhecido-xyz")[0], "revisar")

        base = TEST_HOME / ".cache"
        (base / "yay").mkdir(parents=True, exist_ok=True)
        (base / "yay" / "pkg.bin").write_bytes(b"x" * 4096)
        try:
            cat = backend.ArquivosCat("cache", "Cache", "desc", [base], sub_sel=True)
            itens = {i["id"]: i for i in cat.detalhes_itens()}
            self.assertEqual(itens["yay"]["impacto"], "lento")
        finally:
            import shutil
            shutil.rmtree(base / "yay", ignore_errors=True)

    def test_history_persists_across_boots_for_30_days(self):
        agora = int(time.time())
        with tempfile.TemporaryDirectory(prefix="lcs-hist-") as root:
            hp = Path(root) / "limpezas.json"
            dados = [
                {"t": agora - 5 * 86400, "tipo": "limpeza", "nome": "recente", "freed": 1000, "b": "outro-boot"},
                {"t": agora - 45 * 86400, "tipo": "limpeza", "nome": "antigo", "freed": 5000, "b": "boot-velho"},
            ]
            with mock.patch.object(backend, "HIST_LIMP", hp):
                backend._gravar_json(hp, dados)
                res = backend.resumo_historico()
            self.assertEqual(res["n"], 1)
            self.assertEqual(res["total"], 1000)
            self.assertEqual(res["dias"], 30)
            self.assertEqual(res["items"][0]["nome"], "recente")

    def test_helper_script_and_polkit_policy_valid(self):
        import importlib.util
        import xml.etree.ElementTree as ET
        import subprocess
        helper = SRC / "helper.py"
        policy = REPO / "packaging" / "common" / "io.github.mateusgg14.linux-clean-space.policy"
        self.assertTrue(helper.is_file())
        self.assertTrue(policy.is_file())
        compile(helper.read_text(encoding="utf-8"), str(helper), "exec")

        # Rejeições via CLI
        casos = [
            (["hd", "/etc/passwd", "basic", "10", "/tmp/lcs-c"], "E dispositivo invalido"),
            (["hd", "/dev/sda1", "basic", "10", "/tmp/lcs-c"], "E dispositivo invalido"),
            (["hd", "/dev/sda", "invalido", "10", "/tmp/lcs-c"], "E modo invalido"),
            (["hd", "/dev/sda", "basic", "0", "/tmp/lcs-c"], "E numero de celulas fora do intervalo"),
            (["hd", "/dev/sda", "basic", "99999", "/tmp/lcs-c"], "E numero de celulas fora do intervalo"),
            (["hd", "/dev/sda", "basic", "10", "relativo/cancel"], "E arquivo de cancelamento invalido"),
            (["hd", "/dev/sda", "basic", "10", "/tmp/../etc/cancel"], "E arquivo de cancelamento invalido"),
            (["iso", "/dev/sda", "lbl", "/tmp/lcs-c"], "E particao invalida"),
            (["iso", "/etc/passwd", "lbl", "/tmp/lcs-c"], "E particao invalida"),
            (["iso", "/dev/sda1", "lbl", "relativo/cancel"], "E arquivo de cancelamento invalido"),
        ]
        for args, esperado in casos:
            r = subprocess.run([sys.executable, str(helper)] + args,
                               capture_output=True, text=True, timeout=15)
            self.assertEqual(r.returncode, 2, args)
            self.assertIn(esperado, r.stdout, args)

        # Funções internas do helper
        spec = importlib.util.spec_from_file_location("lcs_helper", helper)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        self.assertTrue(mod._mnt_prot("/"))
        self.assertTrue(mod._mnt_prot("/home"))
        self.assertTrue(mod._mnt_prot("/var/log"))
        self.assertTrue(mod._mnt_prot("/usr/local"))
        self.assertFalse(mod._mnt_prot("/mnt/dados"))
        self.assertFalse(mod._mnt_prot("/run/media/mateus/hd2"))
        self.assertEqual(mod._dec_mnt(r"/mnt/Meu\040HD"), "/mnt/Meu HD")
        self.assertFalse(mod._cancel_valido("relativo"))
        self.assertFalse(mod._cancel_valido("/tmp/../evil"))
        self.assertTrue(mod._cancel_valido("/tmp/ok-123"))
        with tempfile.TemporaryDirectory(prefix="lcs-hlp-") as root:
            real = Path(root) / "real"
            link = Path(root) / "link"
            real.write_text("x")
            link.symlink_to(real)
            self.assertTrue(mod._cancelado(str(real)))
            self.assertFalse(mod._cancelado(str(link)))

        # Policy Polkit separada: hd = auth_admin_keep, iso = auth_admin
        tree = ET.parse(policy)
        acoes = {}
        for act in tree.iter("action"):
            aid = act.attrib.get("id", "")
            path = next((el.text for el in act.iter("annotate")
                         if el.attrib.get("key") == "org.freedesktop.policykit.exec.path"), "")
            allow_active = next((el.text for el in act.iter("allow_active")), "")
            acoes[aid] = (path, allow_active)
        self.assertEqual(
            acoes.get("io.github.mateusgg14.linux-clean-space.helper-hd"),
            ("/usr/lib/linux-clean-space/helper-hd", "auth_admin_keep"),
        )
        self.assertEqual(
            acoes.get("io.github.mateusgg14.linux-clean-space.helper-iso"),
            ("/usr/lib/linux-clean-space/helper-iso", "auth_admin"),
        )

    def test_system_classification_and_lookup_urls(self):
        self.assertEqual(backend._classificar_sistema("systemd", [], "sistema"), (True, "Pacote essencial do sistema"))
        self.assertTrue(backend._classificar_sistema("kde-demo", ["plasma"], "")[0])
        self.assertTrue(backend._classificar_sistema("linux-cachyos", [], "")[0])
        self.assertEqual(backend._classificar_sistema("brave-origin-bin", [], ""), (False, ""))
        self.assertEqual(
            backend._url_consulta_app("flatpak", "com.stremio.Stremio"),
            "https://flathub.org/apps/com.stremio.Stremio",
        )
        self.assertIn("duckduckgo.com", backend._url_consulta_app("pacman", "brave-origin-bin"))
        with self.assertRaises(RuntimeError):
            backend._url_consulta_app("pacman", "bad;cmd")
        with self.assertRaises(RuntimeError):
            backend._url_consulta_app("flatpak", "nao-valido")

    def test_alternar_protecao_app_and_apps_ui_markers(self):
        with tempfile.TemporaryDirectory(prefix="lcs-prot-") as root:
            cfg_path = Path(root) / "config.json"
            with mock.patch.object(backend, "CONFIG_PATH", cfg_path), \
                 mock.patch.object(backend, "DATA_DIR", Path(root)):
                r1 = backend.alternar_protecao_app({"id": "antigravity", "protect": True})
                self.assertTrue(r1["ok"])
                self.assertTrue(r1["protected"])
                self.assertIn("antigravity", r1["protegidos_extra"])
                r2 = backend.alternar_protecao_app({"id": "antigravity", "protect": False})
                self.assertTrue(r2["ok"])
                self.assertFalse(r2["protected"])
                r_sys = backend.alternar_protecao_app({"id": "systemd", "protect": True})
                self.assertFalse(r_sys["ok"])
        self.assertIn("apps-summary", backend.HTML)
        self.assertIn("apps sem registro de uso", backend.HTML)
        self.assertIn("Sem uso direto registrado", backend.HTML)
        self.assertNotIn("Nenhum app usa", backend.HTML)
        self.assertIn('["all","Pacotes"]', backend.HTML)
        self.assertIn("resultado antigo", backend.HTML)
        self.assertIn("hd-surf-unavail", backend.HTML)
        self.assertIn("help-tip", backend.HTML)
        self.assertIn('data-a="smartread"', backend.HTML)
        self.assertIn('data-a="hddetails"', backend.HTML)
        self.assertIn('data-a="hdsurfmode"', backend.HTML)
        self.assertIn("Revisar e remover", backend.HTML)
        self.assertNotIn("appmenu", backend.HTML)
        self.assertNotIn("sem afetar seus programas", backend.HTML)
        self.assertNotIn('+" · Flatpak"+(f.branch?', backend.HTML)

    def test_simples_avancado_scan_and_apps_redesign_markers(self):
        html = backend.HTML
        # fmt usa base 1024 padronizada (KiB/MiB/GiB/TiB) com vírgula pt-BR
        self.assertIn("n>=1024", html)
        self.assertIn('.replace(".",",")', html)
        # Simples por padrão; alternância só na Verificação profunda.
        # Aplicativos é tela única: sem alternador, filtros fechados por
        # padrão e selo com a quantidade de filtros ativos.
        self.assertIn('modo:"simples"', html)
        self.assertIn('tab:"apps"', html)
        self.assertIn("setmodo", html)
        self.assertIn("const av=false", html)
        self.assertIn("const mostrarFiltros=!!S.filtersOpen", html)
        self.assertIn("filt-badge", html)
        self.assertIn("apps-filter-summary", html)
        # Verificação profunda: resumo simples, espaço livre no topo, maiores pastas e sem rosca cinza
        self.assertIn("Dá para recuperar cerca de", html)
        self.assertIn("scan-hero-free", html)
        self.assertIn("Maiores pastas", html)
        self.assertIn("toggletipos", html)
        self.assertNotIn("ringwrap tring", html)
        # Aplicativos: filtros recolhíveis, sem menu de três pontos, um selo por item
        self.assertIn("togglefilters", html)
        self.assertNotIn("app-menu", html)
        self.assertIn("singleBadge", html)
        self.assertNotIn("app-sbar", html)
        # Avançado compacto: tabela, grupo por aplicativo, estado claro e busca com tokens
        self.assertIn("adv-list", html)
        # P0: nenhuma linha de dependência/runtime sem célula de ícone (evita colapso para 42px)
        self.assertIn("aic-pkg", html)
        self.assertNotIn('const icon=r.isDep||r.fkind==="runtime"?"":', html)
        # P0: explicação dos recortes das abas
        self.assertIn("são recortes do mesmo conjunto e não se somam", html)
        # P0: selo permanente de modo simulação (--dry-run) em telas e modais
        self.assertIn('id="drybar"', html)
        self.assertIn("syncDryBar", html)
        self.assertIn("drybar-modal", html)
        self.assertIn("Modo simulação (--dry-run)", html)
        # P0: Lixeira sem pré-marcação, breadcrumb unificado e ações distintas
        self.assertNotIn('<input type="checkbox" disabled checked', html)
        self.assertIn('<span>Sistema</span><i>›</i>Lixeira', html)
        self.assertIn("Esvaziar selecionados", html)
        self.assertIn("Esvaziar tudo", html)
        self.assertIn("Restaurar selecionados", html)
        self.assertIn("trashbar", html)
        # P0: Visão geral acima da dobra + categorias clicáveis + rótulo Mosaico/Lista
        self.assertIn("Dá para liberar", html)
        self.assertIn("legbtn", html)
        self.assertIn("segdetail", html)
        self.assertIn("Ver categorias como:", html)
        self.assertIn("app-group", html)
        self.assertIn("App relacionado sem uso há", html)
        self.assertIn("protegidos/necessários", html)
        self.assertIn("usado-por", html)
        # Desinstalação: dependências, escolha e animação
        self.assertIn("deps_exclusivas", html)
        self.assertIn("deps_mantidas", html)
        self.assertIn("unchoice", html)
        self.assertIn("un-check", html)
        self.assertIn("App + dependências exclusivas", html)
        # Barra lateral recolhível: só ícones + botão para mostrar tudo
        self.assertIn("sidetoggle", html)
        self.assertIn("lcs-side-mini", html)
        self.assertIn('data-side="mini"', html)
        self.assertIn("Mostrar menu completo", html)
        # Movimento: entrada em cascata e micro-interações
        self.assertIn("anim-in", html)
        self.assertIn("dynRise", html)
        self.assertIn("dynRipple", html)
        self.assertIn("animateView", html)
        # Idioma Português/English nas configurações
        self.assertIn("langset", html)
        self.assertIn("Installed apps", html)
        self.assertIn("lcs-lang", html)
        self.assertIn("translateNode", html)
        self.assertIn("Installed apps", html)
        self.assertIn("Reading installed apps", html)
        self.assertIn("🇧🇷 PT", html)
        self.assertIn("🇺🇸 EN", html)
        self.assertIn("🇪🇸 ES", html)
        self.assertIn("Aplicaciones instaladas", html)
        self.assertIn("Select what is safe", html)
        self.assertIn("Marcar lo seguro", html)
        self.assertIn("Saved results for this disk", html)
        self.assertIn("Design polish", html)
        self.assertNotIn("sidedisk", html)
        self.assertIn("Alterações não salvas", html)
        self.assertNotIn('data-theme="light"', html)
        self.assertNotIn("themecycle", html)
        self.assertIn("disksel", html)
        self.assertIn("diskcard", html)
        self.assertIn("Pacote clear+intuitivo+animado", html)
        self.assertIn("Detalhes do disco", html)
        self.assertIn("mtile", html)
        self.assertIn("mfoot", html)
        self.assertIn("mosaic-light", html)
        self.assertIn("Arquivos pesados", html)
        self.assertIn("Arquivos mais leves", html)
        self.assertIn("sizetab", html)
        self.assertIn("clean-head", html)
        self.assertIn('fill="none" stroke="currentColor"', html)
        self.assertIn("#3b82f6", html)
        self.assertNotIn("✓ selecionado", html)
        self.assertNotIn('class="pengtop"', html)
        self.assertNotIn("tuxgloss", html)
        for marker in ("tux-anim.webp","tux-idle.png","tuximg"):
            self.assertNotIn(marker, html)
        self.assertIn("trashReset", html)
        self.assertIn("trashSync", html)
        self.assertIn("if(!(r.erros||[]).length)trashReset()", html)
        self.assertNotIn("não vai para a lixeira do sistema", html)
        dc = html[html.index("async function doClean()"):]
        self.assertIn('post("/api/clean"', dc)
        self.assertNotIn("await pengThrow", dc)
        self.assertNotIn("const anim=pengThrow", html)
        self.assertNotIn("pengrow", html)
        self.assertNotIn("class=\"bb b-", html)
        self.assertNotIn("cylSeg", html)
        self.assertNotIn("Saúde dos discos", html)
        self.assertIn("Voltar ao padrão", html)
        self.assertIn("about-hero", html)
        # Sidebar mini oculta o logo para manter botão expandir/recolher na mesma altura
        self.assertIn('html[data-side="mini"] .brand img{width:28px;height:28px}', html)
        # Integridade do disco: leitura SMART ao vivo, KPIs, setup informativo e zona de perigo recolhida
        self.assertIn("/api/hd/health", html)
        self.assertIn("hd-kpis", html)
        self.assertIn("hd-setup", html)
        self.assertIn(".hd-setup summary svg{width:16px;height:16px", html)
        self.assertIn(".aic.has-img,.un-ic.has-img{background:transparent", html)
        self.assertIn("danger-zone", html)
        # Configurações: savebar oculta até haver alteração + 3 botões rápidos de limpeza
        self.assertIn('id="savebar" hidden', html)
        self.assertIn(".savebar[hidden]{display:none!important}", html)
        self.assertIn("Apagar cache do sistema", html)
        self.assertIn("Apagar temporários do sistema", html)
        self.assertIn("Apagar cache e temporários", html)
        # Cache de verificações de disco e traduções EN/ES completas
        self.assertIn("/api/hd/clear-cache", html)
        self.assertIn("Clear system cache", html)
        self.assertIn("Borrar caché del sistema", html)
        # Créditos atualizados, ícones CSP-safe sem letra cinza atrás, Selecionar tudo no scan e card salvo estilizado
        self.assertIn("Mateus Bastos Santos e Rian Santos Terra Carlete", backend.AUTOR)
        self.assertNotIn("Claude IA", html)
        self.assertIn("syncAppIcons", html)
        self.assertIn("sallany", html)
        self.assertIn("hd-saved-card", html)
        self.assertIn('btn danger sm" data-a="hdclearcache"', html)
        # Botão GitHub acima de Configurações, verificador de atualização 30 min e toggle segundo plano
        self.assertIn("GitHub ↗", html)
        self.assertIn("/api/open-github", html)
        self.assertIn("/api/update/check", html)
        self.assertIn("/api/update/apply", html)
        self.assertIn("30*60*1000", html)
        self.assertIn("Reiniciar para aplicar", html)
        self.assertIn("Manter ativo em segundo plano", html)

    def test_update_version_compare_and_config_background_flag(self):
        self.assertGreater(backend._parse_ver("v1.2.0"), backend._parse_ver("1.1.0"))
        self.assertEqual(backend._parse_ver("1.1.0"), backend._parse_ver("v1.1.0"))
        self.assertFalse(backend.abrir_github("https://evil.example.com")["ok"])
        cfg = backend.gravar_config({"segundo_plano": True})
        self.assertTrue(cfg["segundo_plano"])
        self.assertTrue(backend.ler_config()["segundo_plano"])
        cfg2 = backend.gravar_config({"segundo_plano": False})
        self.assertFalse(cfg2["segundo_plano"])

    def test_fmt_tempo_disco_days_months_years(self):
        self.assertEqual(backend._fmt_tempo_disco(12), "12 h")
        self.assertEqual(backend._fmt_tempo_disco(590), "590 h (~24 dias)")
        self.assertEqual(backend._fmt_tempo_disco(30 * 24), "720 h (~1 mês)")
        self.assertEqual(backend._fmt_tempo_disco(75 * 24), "1.800 h (~2 meses e 15 dias)")
        self.assertEqual(backend._fmt_tempo_disco(18405), "18.405 h (~2 anos e 1 mês)")

    def test_hd_clear_cache_per_disk_preserves_other_disks(self):
        d1 = {"dev": "/dev/sda", "nome": "sda", "tipo": "SSD", "size": 256, "modelo": "SSD1", "serial": "S1", "wwn": ""}
        d2 = {"dev": "/dev/nvme0n1", "nome": "nvme0n1", "tipo": "NVMe", "size": 512, "modelo": "NV1", "serial": "N1", "wwn": ""}
        old_dry = backend.DRY
        try:
            backend.DRY = False
            with mock.patch.object(backend, "hd_listar", return_value=[d1, d2]):
                backend.hd_salvar_resultado({"state": "done", "dev": "/dev/sda", "nome": "sda", "tipo": "SSD", "modelo": "SSD1", "id": "S1", "mode": "basic", "bad": 0, "slow": 0, "t": 5})
                backend.hd_salvar_resultado({"state": "done", "dev": "/dev/nvme0n1", "nome": "nvme0n1", "tipo": "NVMe", "modelo": "NV1", "id": "N1", "mode": "basic", "bad": 0, "slow": 0, "t": 3})
                self.assertIsNotNone(backend.hd_resultado_salvo("/dev/sda"))
                self.assertIsNotNone(backend.hd_resultado_salvo("/dev/nvme0n1"))
                r = backend.hd_limpar_cache("/dev/sda")
                self.assertTrue(r["ok"])
                self.assertIsNone(backend.hd_resultado_salvo("/dev/sda"))
                self.assertIsNotNone(backend.hd_resultado_salvo("/dev/nvme0n1"))
        finally:
            backend.DRY = old_dry
            backend.hd_limpar_cache("")

    def test_unprivileged_smart_parser_nvme_and_ata(self):
        nvme_txt = (
            "  org.freedesktop.UDisks2.Drive:\n"
            "    Model:                      ADATA LEGEND 710\n"
            "    Revision:                   VC2SAD01\n"
            "    RotationRate:               0\n"
            "  org.freedesktop.UDisks2.NVMe.Controller:\n"
            "    NVMeRevision:               1.4\n"
            "    SmartCriticalWarning:\n"
            "    SmartPowerOnHours:          590\n"
            "    SmartSelftestStatus:        success\n"
            "    SmartTemperature:           314\n"
            "    SmartUpdated:               1798263167\n"
        )
        ata_txt = (
            "  org.freedesktop.UDisks2.Drive:\n"
            "    Model:                      SSD 256GB\n"
            "    Revision:                   ZD0R3G5J\n"
            "    RotationRate:               0\n"
            "  org.freedesktop.UDisks2.Drive.Ata:\n"
            "    SmartSupported:             true\n"
            "    SmartFailing:               false\n"
            "    SmartNumAttributesFailing:  0\n"
            "    SmartNumBadSectors:         2\n"
            "    SmartPowerOnSeconds:        360000\n"
            "    SmartSelftestStatus:        success\n"
            "    SmartTemperature:           323.0\n"
            "    WriteCacheEnabled:          true\n"
        )
        disks = [
            {"dev": "/dev/nvme0n1", "nome": "nvme0n1", "size": 512110190592, "tipo": "NVMe", "modelo": "ADATA LEGEND 710", "tran": "nvme", "serial": "SER1", "wwn": ""},
            {"dev": "/dev/sda", "nome": "sda", "size": 256060514304, "tipo": "SSD", "modelo": "SSD 256GB", "tran": "sata", "serial": "SER2", "wwn": ""},
        ]
        with mock.patch.object(backend, "hd_listar", return_value=disks), \
             mock.patch.object(backend, "_sysfs_disk_info", return_value={"trim": True}):
            with mock.patch.object(backend, "_udisks_drive_info", return_value=backend._parse_udisks_kv(nvme_txt)):
                nv = backend.hd_smart_rapido("/dev/nvme0n1")
                self.assertTrue(nv["ok"])
                self.assertEqual(nv["nivel"], "ok")
                self.assertEqual(nv["temp_c"], 41)
                self.assertEqual(nv["horas"], 590)
                self.assertEqual(nv["selftest"], "Aprovado")
                self.assertEqual(nv["interface"], "NVMe 1.4")
            with mock.patch.object(backend, "_udisks_drive_info", return_value=backend._parse_udisks_kv(ata_txt)):
                ata = backend.hd_smart_rapido("/dev/sda")
                self.assertTrue(ata["ok"])
                self.assertEqual(ata["nivel"], "atencao")
                self.assertEqual(ata["temp_c"], 50)
                self.assertEqual(ata["horas"], 100)
                self.assertEqual(ata["bad_sectors"], 2)

    def test_selective_trash_empty_dry_and_real(self):
        trash_files = TEST_HOME / ".local/share/Trash/files"
        trash_info = TEST_HOME / ".local/share/Trash/info"
        trash_files.mkdir(parents=True, exist_ok=True)
        trash_info.mkdir(parents=True, exist_ok=True)
        f1 = trash_files / "alvo_selecionado.bin"
        f2 = trash_files / "manter_na_lixeira.bin"
        f1.write_bytes(b"a" * 4096)
        f2.write_bytes(b"b" * 2048)
        for nm in ("alvo_selecionado.bin", "manter_na_lixeira.bin"):
            (trash_info / f"{nm}.trashinfo").write_text(
                f"[Trash Info]\nPath={TEST_HOME}/Downloads/{nm}\nDeletionDate=2026-12-26T01:00:00\n",
                encoding="utf-8",
            )
        old_dry = backend.DRY
        try:
            itens = backend.lixeira_entradas()
            id1 = next(x["id"] for x in itens if x["name"] == "alvo_selecionado.bin")
            # dry-run: soma tamanho mas não apaga nada
            backend.DRY = True
            r_dry = backend.esvaziar_lixeira(ids=[id1])
            self.assertEqual(r_dry["freed"], 4096)
            self.assertTrue(f1.exists())
            self.assertTrue(f2.exists())
            # real: apaga apenas o selecionado e mantém o outro intacto
            backend.DRY = False
            r_real = backend.esvaziar_lixeira(ids=[id1])
            self.assertEqual(r_real["freed"], 4096)
            self.assertFalse(f1.exists())
            self.assertTrue(f2.exists())
        finally:
            backend.DRY = old_dry
            for p in (f1, f2, trash_info / "alvo_selecionado.bin.trashinfo", trash_info / "manter_na_lixeira.bin.trashinfo"):
                try:
                    p.unlink()
                except FileNotFoundError:
                    pass

    def test_trash_bases_skips_inaccessible_mount(self):
        trash_files = TEST_HOME / ".local/share/Trash/files"
        trash_info = TEST_HOME / ".local/share/Trash/info"
        trash_files.mkdir(parents=True, exist_ok=True)
        trash_info.mkdir(parents=True, exist_ok=True)

        fake_mounts = "pstore /sys/fs/pstore pstore rw,nosuid,nodev,noexec,relatime 0 0\n"
        orig_is_dir = Path.is_dir

        def fake_is_dir(self_path):
            if str(self_path).startswith("/sys/fs/pstore"):
                raise PermissionError(13, "Permission denied", str(self_path))
            return orig_is_dir(self_path)

        with mock.patch("builtins.open", mock.mock_open(read_data=fake_mounts)), \
             mock.patch.object(Path, "is_dir", fake_is_dir):
            bases = backend._trash_bases(existentes=True)

        self.assertIn(TEST_HOME / ".local/share/Trash", bases)
        self.assertFalse(any(str(b).startswith("/sys/fs/pstore") for b in bases))


import time  # noqa: E402


if __name__ == "__main__":
    unittest.main(verbosity=2)
