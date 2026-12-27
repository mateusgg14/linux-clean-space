import hashlib
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import armazenamento as backend  # noqa: E402


class V130TrustAndBackgroundTests(unittest.TestCase):
    def test_sha256_verification_accepts_valid_and_rejects_tampered(self):
        with tempfile.TemporaryDirectory() as td:
            arq = Path(td) / "Linux-Clean-Space-1.3.0-x86_64.AppImage"
            payload = b"appimage-demo-bytes" * 200
            arq.write_bytes(payload)
            digest = hashlib.sha256(payload).hexdigest()
            sums = f"{digest}  Linux-Clean-Space-1.3.0-x86_64.AppImage\n"
            ok, res = backend._verificar_sha256_arquivo(str(arq), arq.name, sums)
            self.assertTrue(ok)
            self.assertEqual(res, digest)

            bad_sums = f"{'0' * 64}  Linux-Clean-Space-1.3.0-x86_64.AppImage\n"
            ok_bad, msg_bad = backend._verificar_sha256_arquivo(str(arq), arq.name, bad_sums)
            self.assertFalse(ok_bad)
            self.assertIn("SHA-256", msg_bad)

            ok_miss, _ = backend._verificar_sha256_arquivo(str(arq), "outro.AppImage", sums)
            self.assertFalse(ok_miss)

    def test_autostart_creates_and_removes_desktop_entry(self):
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            self.assertTrue(backend._sync_autostart(True, home=home))
            desk = home / ".config/autostart/linux-clean-space.desktop"
            self.assertTrue(desk.exists())
            txt = desk.read_text(encoding="utf-8")
            self.assertIn("--background", txt)
            self.assertTrue(backend._sync_autostart(False, home=home))
            self.assertFalse(desk.exists())

    def test_background_monitor_detects_full_disk_and_respects_cooldown(self):
        fake_disks = [{
            "mount": "/", "label": "Sistema (/)",
            "total": 100 * (1024 ** 3), "used": 92 * (1024 ** 3), "free": 8 * (1024 ** 3),
        }]
        with tempfile.TemporaryDirectory() as td:
            mon_path = Path(td) / "bg-monitor.json"
            with mock.patch.object(backend, "BG_MONITOR_PATH", mon_path), \
                 mock.patch.object(backend, "ler_config", return_value={
                     "segundo_plano": True, "analise_segundo_plano": True,
                     "notificacoes": True, "alerta_disco_pct": 85,
                 }), \
                 mock.patch.object(backend, "listar_discos", return_value=fake_disks), \
                 mock.patch.object(backend, "hd_listar", return_value=[]), \
                 mock.patch.object(backend, "CATS", {}), \
                 mock.patch.object(backend, "tem", return_value=False), \
                 mock.patch.object(backend, "_notificar_sistema", return_value=True) as m_notif:
                r1 = backend.executar_analise_segundo_plano(forcar=False)
                self.assertTrue(r1["ok"])
                self.assertEqual(len(r1["recs"]), 1)
                self.assertEqual(r1["notified"], 1)
                m_notif.assert_called_once()

                # Segunda execução imediata sem forcar: respeita cooldown de 24h (não notifica de novo)
                m_notif.reset_mock()
                r2 = backend.executar_analise_segundo_plano(forcar=False)
                self.assertEqual(r2["notified"], 0)
                m_notif.assert_not_called()

                # Dispensar limpa recomendações
                backend.bg_dispensar()
                self.assertEqual(backend.bg_status()["recs"], [])

    def test_auditoria_markdown_and_undo_batch_dry_run(self):
        agora = int(time.time())
        with mock.patch.object(backend, "lixeira_entradas", return_value=[
            {"id": "t1", "name": "cache.tmp", "when": agora, "size": 1024, "orig": "/tmp/cache.tmp"},
            {"id": "t2", "name": "outro.tmp", "when": agora - 5000, "size": 2048, "orig": "/tmp/outro.tmp"},
        ]), mock.patch.object(backend, "restaurar_lixeira", return_value={"ok": True}):
            old_dry = backend.DRY
            try:
                backend.DRY = True
                r = backend.desfazer_lote_historico(agora + 10)
                self.assertTrue(r["ok"])
                self.assertTrue(r["dry"])
                self.assertEqual(r["restored"], 1)

                backend.DRY = False
                r_real = backend.desfazer_lote_historico(agora + 10)
                self.assertTrue(r_real["ok"])
                self.assertFalse(r_real["dry"])
                self.assertEqual(r_real["restored"], 1)
            finally:
                backend.DRY = old_dry

        aud = backend.auditoria_markdown()
        self.assertTrue(aud["ok"])
        self.assertIn("# Log de auditoria", aud["markdown"])

    def test_exportar_relatorio_arquivo_saves_safely(self):
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            (home / "Downloads").mkdir()
            with mock.patch.object(backend, "HOME", home):
                r = backend.exportar_relatorio_arquivo("relatorio-teste.md", "# Teste\nOK", escolher_pasta=False)
                self.assertTrue(r["ok"])
                p = Path(r["path"])
                self.assertTrue(p.exists())
                self.assertEqual(p.read_text(encoding="utf-8"), "# Teste\nOK")

    def test_v130_ui_markers_present_in_html(self):
        html = backend.HTML
        for marker in (
            'data-a="simbar"',
            'data-a="exportprev"',
            'data-a="exportaudit"',
            'data-a="undobatch"',
            'data-a="togglebgscan"',
            'data-a="togglebgnotif"',
            'data-a="toggleautostart"',
            'data-a="bgscannow"',
            'data-a="showwelcome"',
            "welcomeModal()",
        ):
            self.assertIn(marker, html)


if __name__ == "__main__":
    unittest.main(verbosity=2)
