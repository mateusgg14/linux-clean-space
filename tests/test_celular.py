import json
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import armazenamento as backend  # noqa: E402
import celular  # noqa: E402


class CelularSecurityAndLogicTests(unittest.TestCase):
    def test_validar_caminho_celular_restricts_to_user_storage(self):
        self.assertEqual(
            celular.validar_caminho_celular("/sdcard/Download/teste.apk"),
            "/storage/emulated/0/Download/teste.apk",
        )
        self.assertEqual(
            celular.validar_caminho_celular("/storage/emulated/0/DCIM/Camera/IMG 1.jpg"),
            "/storage/emulated/0/DCIM/Camera/IMG 1.jpg",
        )
        for bad in (
            "/system/priv-app/Settings.apk",
            "/data/data/com.whatsapp",
            "/storage/emulated/0",
            "/storage/emulated/0/../Android",
            "/storage/emulated/0/.LinuxCleanSpaceTrash",
            "/storage/emulated/0/.LinuxCleanSpaceTrash/.nomedia",
            "",
            "/storage/emulated/0/a\nb",
        ):
            with self.assertRaises(ValueError, msg=f"Deveria rejeitar: {bad!r}"):
                celular.validar_caminho_celular(bad)

    def test_nome_legivel_pacote(self):
        self.assertEqual(celular._nome_legivel_pacote("com.whatsapp"), "WhatsApp")
        self.assertEqual(celular._nome_legivel_pacote("org.videolan.vlc"), "VLC")
        self.assertEqual(celular._nome_legivel_pacote("com.exemplo.meu_app"), "Meu App")

    def test_listar_dispositivos_parses_usb_wifi_and_unauthorized(self):
        fake_out = (
            "List of devices attached\n"
            "R58N12345AB            device usb:1-2 product:a54 model:SM_A546E device:a54x\n"
            "192.168.1.50:38421     device model:Pixel_8\n"
            "XYZ999                 unauthorized usb:1-3 model:Moto_G\n"
        )
        with mock.patch.object(celular, "adb_bin", return_value="/usr/bin/adb"), \
             mock.patch.object(celular, "_run_adb", return_value=(0, fake_out, "")):
            res = celular.listar_dispositivos()
        self.assertTrue(res["adb_ok"])
        self.assertEqual(len(res["devices"]), 3)
        self.assertEqual(res["devices"][0]["connection"], "usb")
        self.assertTrue(res["devices"][0]["ready"])
        self.assertEqual(res["devices"][1]["connection"], "wifi")
        self.assertTrue(res["devices"][2]["unauthorized"])

    def test_listar_dispositivos_without_adb(self):
        with mock.patch.object(celular, "adb_bin", return_value=None):
            res = celular.listar_dispositivos()
        self.assertFalse(res["adb_ok"])
        self.assertEqual(res["devices"], [])

    def test_connect_and_pair_validation(self):
        with mock.patch.object(celular, "adb_bin", return_value="/usr/bin/adb"):
            r1 = celular.conectar_wifi("endereco-invalido")
            self.assertFalse(r1["ok"])
            r2 = celular.parear_wifi("192.168.1.50:37123", "123")
            self.assertFalse(r2["ok"])
            with mock.patch.object(celular, "_run_adb", return_value=(0, "connected to 192.168.1.50:38421", "")):
                r3 = celular.conectar_wifi("192.168.1.50:38421")
                self.assertTrue(r3["ok"])
            with mock.patch.object(celular, "_run_adb", return_value=(0, "Successfully paired to 192.168.1.50:37123", "")):
                r4 = celular.parear_wifi("192.168.1.50:37123", "654321")
                self.assertTrue(r4["ok"])

    def test_desinstalar_app_blocks_system_and_respects_dry_run(self):
        with mock.patch.object(celular, "_shell", return_value=(0, "package:com.exemplo.app\n", "")), \
             mock.patch.object(celular, "_run_adb") as m_adb:
            # App de sistema não está em pm list packages -3
            r_sys = celular.desinstalar_app("SER1", "com.android.systemui", dry=False)
            self.assertFalse(r_sys["ok"])
            m_adb.assert_not_called()

            # App de usuário em dry-run não chama adb uninstall
            r_dry = celular.desinstalar_app("SER1", "com.exemplo.app", dry=True)
            self.assertTrue(r_dry["ok"])
            self.assertTrue(r_dry["dry"])
            m_adb.assert_not_called()

            # App de usuário em modo real chama adb uninstall
            m_adb.return_value = (0, "Success", "")
            r_real = celular.desinstalar_app("SER1", "com.exemplo.app", dry=False)
            self.assertTrue(r_real["ok"])
            m_adb.assert_called_once_with(["uninstall", "com.exemplo.app"], serial="SER1", timeout=30)

    def test_lixeira_move_restore_and_empty_with_nomedia_and_dry_run(self):
        calls = []

        def fake_shell(serial, script, timeout=25):
            calls.append(script)
            if script.startswith("stat -c"):
                return 0, "4096\t/storage/emulated/0/Download/velho.apk\n", ""
            if script.startswith("cat ") and "meta.json" in script:
                return 0, json.dumps([{
                    "id": "abc123",
                    "name": "velho.apk",
                    "orig": "/storage/emulated/0/Download/velho.apk",
                    "trash_path": "/storage/emulated/0/.LinuxCleanSpaceTrash/files/abc123_velho.apk",
                    "size": 4096,
                    "when": 1700000000,
                }]), ""
            return 0, "", ""

        with mock.patch.object(celular, "_shell", side_effect=fake_shell):
            # Dry-run não move nada
            r_dry = celular.mover_para_lixeira("SER1", ["/storage/emulated/0/Download/velho.apk"], dry=True)
            self.assertTrue(r_dry["ok"])
            self.assertTrue(r_dry["dry"])
            self.assertFalse(any("mv " in c for c in calls))

            # Modo real cria .nomedia e move
            calls.clear()
            r_mv = celular.mover_para_lixeira("SER1", ["/storage/emulated/0/Download/velho.apk"], dry=False)
            self.assertTrue(r_mv["ok"])
            self.assertEqual(r_mv["moved"], 1)
            self.assertTrue(any(".nomedia" in c for c in calls))
            self.assertTrue(any("mv " in c for c in calls))

            # Restaurar dispara MEDIA_SCANNER_SCAN_FILE
            calls.clear()
            r_rest = celular.restaurar_lixeira("SER1", ["abc123"], dry=False)
            self.assertTrue(r_rest["ok"])
            self.assertEqual(r_rest["restored"], 1)
            self.assertTrue(any("MEDIA_SCANNER_SCAN_FILE" in c for c in calls))

            # Esvaziar selecionados em dry-run não executa rm
            calls.clear()
            r_edry = celular.esvaziar_lixeira("SER1", ids=["abc123"], dry=True)
            self.assertTrue(r_edry["ok"])
            self.assertEqual(r_edry["freed"], 4096)
            self.assertFalse(any("rm -rf" in c for c in calls))

    def test_locked_and_mdns_parsing(self):
        self.assertTrue(celular._parse_locked("mShowingLockscreen=true\nmWakefulness=Awake"))
        self.assertTrue(celular._parse_locked("mWakefulness=Asleep"))
        self.assertFalse(celular._parse_locked("mShowingLockscreen=false\nmWakefulness=Awake"))
        mdns_out = (
            "List of discovered mdns services\n"
            "adb-ABC123._adb-tls-connect._tcp\t_adb-tls-connect._tcp\t192.168.1.50:38421\n"
            "adb-ABC123._adb-tls-pairing._tcp\t_adb-tls-pairing._tcp\t192.168.1.50:37123\n"
        )
        with mock.patch.object(celular, "_run_adb", return_value=(0, mdns_out, "")):
            svcs = celular._mdns_servicos()
        self.assertEqual(len(svcs), 2)
        self.assertEqual(svcs[0]["type"], "connect")
        self.assertEqual(svcs[0]["addr"], "192.168.1.50:38421")
        self.assertEqual(svcs[1]["type"], "pair")

    def test_config_presets_returns_packages_and_folders(self):
        presets = backend.opcoes_prontas_config()
        self.assertIsInstance(presets.get("packages"), list)
        self.assertIsInstance(presets.get("folders"), list)
        self.assertTrue(len(presets["packages"]) > 0)

    def test_phone_ui_markers_present_in_html(self):
        html = backend.HTML
        for marker in (
            'data-v="phone"',
            'data-a="phtutorial"',
            'data-a="phconnect"',
            'data-a="phpair"',
            'data-a="phmdns"',
            'data-a="phmovetrash"',
            'data-a="phtrashrestore"',
            'data-a="phdupold"',
            'data-a="phdupnew"',
            'data-a="cfgpresetpkg"',
            'data-a="cfgpresetdir"',
            "Registro histórico (somente leitura)",
            ".nomedia",
            "phoneParseAddr",
            "updateModal",
        ):
            self.assertIn(marker, html)

    def test_interpretar_endereco_wifi(self):
        # Já formatado
        self.assertEqual(celular.interpretar_endereco_wifi("192.168.1.50:38421", "192.168.1"), ["192.168.1.50:38421"])
        # Só números com sub-rede local conhecida
        cands = celular.interpretar_endereco_wifi("19216815038421", "192.168.1")
        self.assertTrue(cands)
        self.assertEqual(cands[0], "192.168.1.50:38421")
        # Espaços e vírgulas
        self.assertEqual(celular.interpretar_endereco_wifi("192 168 1 50 38421", ""), ["192.168.1.50:38421"])
        # Abreviado (só último octeto + porta)
        self.assertEqual(celular.interpretar_endereco_wifi("50:38421", "192.168.1"), ["192.168.1.50:38421"])
        # Inválido / curto demais
        self.assertEqual(celular.interpretar_endereco_wifi("123", "192.168.1"), [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
