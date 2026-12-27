import sys, unittest
from pathlib import Path
from unittest import mock
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import armazenamento as a

class DepsTest(unittest.TestCase):
    def test_status_helper_faltando(self):
        with mock.patch.object(a, "_helper_disponivel", return_value=False), \
             mock.patch.object(a, "tem", return_value=True), \
             mock.patch.object(a, "_distro_info", return_value={"id":"cachyos","nome":"CachyOS","formato":"arch"}):
            st = a.dependencias_status()
        self.assertFalse(st["tudo_ok"]); self.assertEqual(st["faltam"], 1)
        self.assertEqual(st["itens"][0]["id"], "helper"); self.assertFalse(st["itens"][0]["ok"])

    def test_status_tudo_ok(self):
        with mock.patch.object(a, "_helper_disponivel", return_value=True), \
             mock.patch.object(a, "tem", return_value=True):
            st = a.dependencias_status()
        self.assertTrue(st["tudo_ok"]); self.assertEqual(st["faltam"], 0)

    def test_escolher_pacote_so_oficial(self):
        assets=[{"nome":"linux-clean-space-1.3.0-1-any.pkg.tar.zst","url":"https://github.com/mateusgg14/linux-clean-space/releases/download/v1.3.0/x"},
                {"nome":"linux-clean-space_1.3.0_all.deb","url":"https://github.com/mateusgg14/linux-clean-space/releases/download/v1.3.0/y"},
                {"nome":"SHA256SUMS","url":"https://github.com/mateusgg14/linux-clean-space/releases/download/v1.3.0/SHA256SUMS"}]
        pkg,sha=a._escolher_pacote_nativo(assets,"arch")
        self.assertTrue(pkg["nome"].endswith(".pkg.tar.zst")); self.assertEqual(sha["nome"],"SHA256SUMS")
        pkg,_=a._escolher_pacote_nativo(assets,"debian")
        self.assertTrue(pkg["nome"].endswith(".deb"))
        self.assertEqual(a._escolher_pacote_nativo(assets,"outro"),(None,None))

    def test_instalar_dry_nao_baixa_nem_root(self):
        fake={"tudo_ok":False,"faltam":1,"faltam_opcionais":0,"distro":{"formato":"arch"},
              "itens":[{"id":"helper","ok":False,"pacote":None}]}
        with mock.patch.object(a,"dependencias_status",return_value=fake), \
             mock.patch.object(a,"DRY",True), \
             mock.patch.object(a,"_baixar") as baixar, \
             mock.patch.object(a,"como_root") as root:
            r=a.instalar_dependencias()
        self.assertTrue(r["ok"]); self.assertTrue(r["dry"])
        baixar.assert_not_called(); root.assert_not_called()

    def test_instalar_sem_sha_recusa(self):
        fake={"tudo_ok":False,"faltam":1,"faltam_opcionais":0,"distro":{"formato":"arch"},
              "itens":[{"id":"helper","ok":False,"pacote":None}]}
        assets=[{"nome":"x.pkg.tar.zst","url":"https://github.com/mateusgg14/linux-clean-space/releases/download/v1/x.pkg.tar.zst"}]
        with mock.patch.object(a,"dependencias_status",return_value=fake), \
             mock.patch.object(a,"DRY",False), \
             mock.patch.object(a,"_assets_release_oficial",return_value=("v1",assets)), \
             mock.patch.object(a,"como_root") as root:
            r=a.instalar_dependencias()
        self.assertFalse(r["ok"]); self.assertIn("SHA256SUMS",r["error"]); root.assert_not_called()

    def test_frontend_deps(self):
        html=a.pagina()
        for t in ["Deixar tudo funcionando","Instalar o que falta","Agora não",
                  "/api/deps/status","/api/deps/install","depsSettingsHtml","maybeDepsModal",
                  "Make everything work","Dejar todo funcionando"]:
            self.assertIn(t,html)

    def test_release_real_sha_txt_e_tarball_arch(self):
        # Release v1.3.0 real: SHA256SUMS.txt (com .txt) e sem .pkg.tar.zst.
        nomes=["Linux-Clean-Space-1.3.0-x86_64.AppImage","linux-clean-space-1.3.0.tar.gz",
               "linux-clean-space_1.3.0_all.deb","SHA256SUMS.txt"]
        assets=[{"nome":n,"url":"https://github.com/mateusgg14/linux-clean-space/releases/download/v1.3.0/"+n} for n in nomes]
        pkg,sha=a._escolher_pacote_nativo(assets,"arch")
        self.assertTrue(pkg["nome"].endswith(".tar.gz")); self.assertEqual(sha["nome"],"SHA256SUMS.txt")
        pkg,sha=a._escolher_pacote_nativo(assets,"debian")
        self.assertTrue(pkg["nome"].endswith(".deb")); self.assertEqual(sha["nome"],"SHA256SUMS.txt")

    def test_helper_do_tarball_extrai_e_chama_root(self):
        import io, os, tarfile, tempfile
        tmp=tempfile.mkdtemp(); tar=os.path.join(tmp,"x.tar.gz")
        with tarfile.open(tar,"w:gz") as tf:
            for name,data in [("linux-clean-space-1.3.0/src/helper.py",b"#!/usr/bin/env python3\n"),
                              ("linux-clean-space-1.3.0/packaging/common/io.github.mateusgg14.linux-clean-space.policy",b"<policy/>")]:
                info=tarfile.TarInfo(name); info.size=len(data); tf.addfile(info,io.BytesIO(data))
        with mock.patch.object(a,"como_root") as root:
            a._instalar_helper_do_tarball(tar)
        cmd=root.call_args[0][0]
        self.assertTrue(cmd[1].endswith("instalar-helper.py"))
        compile(open(cmd[1]).read(),"instalar-helper.py","exec")

    def test_frontend_deps_premium(self):
        html=a.pagina()
        for t in ["deps-scene","deps-stage","deps-node","deps-panel","DEPS_SYMBOLS",
                  "depsSymbol","data-depsnode","Não deu certo desta vez","Essential","Esencial","prefers-reduced-motion"]:
            self.assertIn(t,html)

    def test_frontend_deps_sem_emoji(self):
        html=a.pagina()
        trecho=html[html.index("DEPS_SYMBOLS"):html.index("function welcomeModal")]
        for e in ["🧩","🎉","🛡️","🔑","💾","📦","📱","🔒","⚠️","✅"]:
            self.assertNotIn(e,trecho)
        self.assertNotIn("DEPS_ICONS",trecho)
        for dep in ["helper","pkexec","smartctl","flatpak","adb","lsblk","udisksctl","journalctl","paccache","snapper","badblocks"]:
            self.assertIn(dep+":",trecho)

    def test_contador_nasce_real_e_simulacao_segura(self):
        html=a.pagina()
        # Contador não pode nascer 0/11 esperando animação (Configurações/reduced-motion).
        self.assertIn("<span data-depscount>${prontos}</span>",html)
        self.assertNotIn("<span data-depscount>0</span>",html)
        self.assertIn("el.textContent=total",html)
        # Simulação é só visual: sem post de instalação nem senha nesse caminho.
        trecho=html[html.index("function depsSimInstall"):html.index("function depsModal")]
        self.assertNotIn("/api/deps/install",trecho); self.assertNotIn("pedirSenha",trecho)
        for x in ["Simular falta","Sair da simulação","Modo de teste: simulação",
                  "Nada foi apagado nem instalado de verdade","depsinstallsim","depsView"]:
            self.assertIn(x,html)

if __name__=="__main__":
    unittest.main()
