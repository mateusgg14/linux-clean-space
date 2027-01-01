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

    def test_parse_installed_games_native_and_proton(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            sapps = home / ".local" / "share" / "Steam" / "steamapps"
            (sapps / "common" / "Outlast").mkdir(parents=True)
            (sapps / "common" / "Outlast" / "outlast.bin").write_bytes(b"o" * 4096)
            (sapps / "common" / "Tchia").mkdir(parents=True)
            (sapps / "common" / "Tchia" / "tchia.pak").write_bytes(b"t" * 8192)
            (sapps / "compatdata" / "1496590" / "pfx").mkdir(parents=True)
            (sapps / "compatdata" / "1496590" / "pfx" / "user.reg").write_bytes(b"p" * 1024)
            (sapps / "shadercache" / "1496590").mkdir(parents=True)
            (sapps / "shadercache" / "1496590" / "s.bin").write_bytes(b"s" * 512)
            (sapps / "common" / "Proton - Experimental").mkdir(parents=True)

            (sapps / "appmanifest_238320.acf").write_text(
                '"AppState"\n{\n\t"appid"\t\t"238320"\n\t"name"\t\t"Outlast"\n\t"installdir"\t\t"Outlast"\n\t"SizeOnDisk"\t\t"4096"\n\t"LastPlayed"\t\t"1700000000"\n}\n',
                encoding="utf-8",
            )
            (sapps / "appmanifest_1496590.acf").write_text(
                '"AppState"\n{\n\t"appid"\t\t"1496590"\n\t"name"\t\t"Tchia"\n\t"installdir"\t\t"Tchia"\n\t"SizeOnDisk"\t\t"8192"\n\t"LastPlayed"\t\t"1700001000"\n}\n',
                encoding="utf-8",
            )
            (sapps / "appmanifest_1493710.acf").write_text(
                '"AppState"\n{\n\t"appid"\t\t"1493710"\n\t"name"\t\t"Proton Experimental"\n\t"installdir"\t\t"Proton - Experimental"\n\t"SizeOnDisk"\t\t"2048"\n}\n',
                encoding="utf-8",
            )

            with mock.patch.object(A, "HOME", home), \
                 mock.patch.object(A, "steam_bibliotecas", return_value=[sapps.parent]), \
                 mock.patch.object(A, "_agendar_capas", return_value=None):
                games = A.parse_installed_games()
                names = {g["name"]: g for g in games}
                self.assertIn("Outlast", names)
                self.assertIn("Tchia", names)
                self.assertNotIn("Proton Experimental", names)
                self.assertEqual(names["Outlast"]["source"], "Steam Nativo")
                self.assertEqual(names["Tchia"]["source"], "Steam Proton")
                self.assertGreaterEqual(names["Tchia"]["size"], 8192 + 1024 + 512)
                self.assertEqual(names["Outlast"]["size"], 4096)
                self.assertFalse((names["Tchia"].get("capa") or "").startswith("/api/"))

                # Pre-removal modal for installed games reuses Steam game + prefix options
                pre_tchia = A.pre_remover_gamerunner(names["Tchia"]["path"])
                self.assertTrue(pre_tchia["ok"])
                self.assertTrue(pre_tchia["prefixo"])
                self.assertTrue(pre_tchia["is_game"])
                self.assertTrue(pre_tchia["tem_dados"])
                self.assertEqual(pre_tchia["jogo"]["acao"], "steam")
                self.assertEqual(pre_tchia["jogo"]["appid"], "1496590")

                pre_outlast = A.pre_remover_gamerunner(names["Outlast"]["path"])
                self.assertTrue(pre_outlast["ok"])
                self.assertTrue(pre_outlast["prefixo"])
                self.assertTrue(pre_outlast["is_game"])
                self.assertFalse(pre_outlast["tem_dados"])
                self.assertEqual(pre_outlast["jogo"]["acao"], "steam")

    def test_app_cache_includes_and_clears_game_covers(self):
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp) / "data"
            data_dir.mkdir(parents=True)
            cfg_path = data_dir / "config.json"
            cfg_path.write_text('{"idioma":"pt"}', encoding="utf-8")
            cover_dir = data_dir / "capas"
            cover_dir.mkdir(parents=True)
            (cover_dir / "1496590.jpg").write_bytes(b"x" * 2048)

            with mock.patch.object(A, "DATA_DIR", data_dir), \
                 mock.patch.object(A, "CONFIG_PATH", cfg_path), \
                 mock.patch.object(A, "_capa_dir", return_value=cover_dir):
                res = A.app_cache_resumo()
                self.assertEqual(res["covers"]["bytes"], 2048)
                self.assertEqual(res["covers"]["files"], 1)

                clr = A.limpar_app_cache("covers")
                self.assertTrue(clr["ok"])
                self.assertEqual(clr["removed"], 1)
                self.assertEqual(A.app_cache_resumo()["covers"]["bytes"], 0)
                self.assertTrue(cfg_path.exists())

    def test_sync_kde_trashrc_updates_empty_flag(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            cfg = home / ".config"
            cfg.mkdir(parents=True)
            rc = cfg / "trashrc"
            rc.write_text("[Status]\nEmpty=true\n", encoding="utf-8")
            with mock.patch.object(A, "HOME", home):
                A._sync_kde_trashrc(vazia=False)
                self.assertIn("Empty=false", rc.read_text(encoding="utf-8"))
                A._sync_kde_trashrc(vazia=True)
                self.assertIn("Empty=true", rc.read_text(encoding="utf-8"))

    def test_restart_env_strips_old_appimage_vars_and_dry_run_safe(self):
        with mock.patch.dict("os.environ", {
            "APPDIR": "/tmp/.mount_LinuxCleanOld",
            "APPIMAGE": "/home/user/AppImages/Linux-Clean-Space.AppImage",
            "PYTHONPATH": "/tmp/.mount_LinuxCleanOld/usr/share/linux-clean-space/vendor:/custom/lib",
        }, clear=False):
            env = A._env_reinicio()
            self.assertNotIn("APPDIR", env)
            self.assertNotIn("APPIMAGE", env)
            self.assertEqual(env.get("PYTHONPATH"), "/custom/lib")
            self.assertEqual(env.get("LCS_RESTARTING"), "1")
        with mock.patch.object(A, "DRY", True):
            r = A.reiniciar_aplicativo()
            self.assertTrue(r["ok"])
            self.assertTrue(r["dry"])
            self.assertFalse(r["restarting"])

    def test_limpar_desktop_local_obsoleto_removes_only_broken_exec(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            apps = home / ".local" / "share" / "applications"
            apps.mkdir(parents=True)
            df = apps / "linux-clean-space.desktop"
            df.write_text("[Desktop Entry]\nExec=/caminho/que/nao/existe/old.AppImage\n", encoding="utf-8")
            with mock.patch.object(A, "HOME", home):
                self.assertTrue(A._limpar_desktop_local_obsoleto())
                self.assertFalse(df.exists())

            # Valid executable must NOT be removed
            real_exe = home / "valid.AppImage"
            real_exe.write_text("#!/bin/sh\n", encoding="utf-8")
            df.write_text(f"[Desktop Entry]\nExec={real_exe}\n", encoding="utf-8")
            with mock.patch.object(A, "HOME", home):
                self.assertFalse(A._limpar_desktop_local_obsoleto())
                self.assertTrue(df.exists())

    def test_protect_gamerunner_persists_in_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp) / "data"
            data_dir.mkdir(parents=True)
            cfg_path = data_dir / "config.json"
            game_path = "/mnt/ssd_jogos/SteamLibrary/steamapps/common/wallpaper_engine"
            with mock.patch.object(A, "DATA_DIR", data_dir), \
                 mock.patch.object(A, "CONFIG_PATH", cfg_path):
                res = A.alternar_protecao_app({"kind": "gamerunner", "id": game_path, "protect": True})
                self.assertTrue(res["ok"])
                self.assertTrue(res["protected"])
                self.assertTrue(A._app_protegido("gamerunner", game_path))
                res2 = A.alternar_protecao_app({"kind": "gamerunner", "id": game_path, "protect": False})
                self.assertTrue(res2["ok"])
                self.assertFalse(res2["protected"])
                self.assertFalse(A._app_protegido("gamerunner", game_path))

    def test_steam_pending_and_fallback_trash_and_btrfs_markers(self):
        html = A.HTML
        self.assertIn("Aguardando confirmação na Steam", html)
        self.assertIn("unforcegametrash", html)
        self.assertIn("Nada foi removido", html)
        src = (Path(__file__).resolve().parents[1] / "src" / "armazenamento.py").read_text(encoding="utf-8")
        self.assertIn("--reflink=auto", src)
        self.assertIn("def _checar_dono_pasta", src)

    def test_main_does_not_hide_without_tray_icon(self):
        main_src = (Path(__file__).resolve().parents[1] / "src" / "main.py").read_text(encoding="utf-8")
        self.assertIn("_tray_ref is not None", main_src)

    def test_frontend_v160_markers(self):
        html = A.HTML
        self.assertIn("openProjectsModal", html)
        self.assertIn("⚡ Motor Rust", html)
        self.assertIn("Suas pastas (somente leitura)", html)
        self.assertIn("/api/projects/clean-build", html)
        self.assertIn("/api/projects/trash", html)
        self.assertIn("/api/projects/add-root", html)
        self.assertIn("/api/update/restart", html)
        self.assertIn("Reiniciar agora", html)
        self.assertIn('["games","Jogos"]', html)
        self.assertIn("gamesTabList", html)
        self.assertIn("gamedepsRunnerList", html)
        self.assertIn("Cache de capas de jogos", html)
        self.assertIn("Steam Nativo", html)


if __name__ == "__main__":
    unittest.main()
