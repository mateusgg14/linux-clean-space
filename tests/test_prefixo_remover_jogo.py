"""Remover o jogo junto com o prefixo (opt-in na confirmacao).

Dois checkboxes separados: jogo instalado e dados (prefixo/save).
Nada sai sem estar marcado/listado. Jogo de atalho/Heroic vai para a
Lixeira; jogo da loja desinstala pela Steam. Nunca toca dados reais:
HOME/DATA_DIR temporarios, rede e Steam mockadas.
"""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
TEST_HOME = Path(tempfile.mkdtemp(prefix="linux-clean-space-remjogo-"))
os.environ.setdefault("HOME", str(TEST_HOME))
sys.path.insert(0, str(REPO / "src"))

import armazenamento as backend  # noqa: E402


class Base(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.root = Path(self.td.name)
        self.home = self.root / "home"
        self.home.mkdir(parents=True)
        self.data = self.home / ".local" / "share" / "linux-clean-space"
        self.compat = self.root / "steamapps" / "compatdata"
        self.compat.mkdir(parents=True)
        self.patches = [
            mock.patch.object(backend, "HOME", self.home),
            mock.patch.object(backend, "DATA_DIR", self.data),
            mock.patch.object(backend, "HIST_LIMP", self.data / "limpezas.json"),
            mock.patch.object(backend, "TRASH_HIST", self.data / "lixeira.json"),
            mock.patch.object(backend, "_steam_compatdata_roots", lambda: [self.compat]),
            mock.patch.object(backend, "_steam_appinfo_nomes", lambda: {}),
            mock.patch.object(backend, "_steam_biblioteca_inacessivel", lambda: False),
            mock.patch.object(backend, "_heroic_prefix_candidatos", lambda jogos=None: []),
            mock.patch.object(backend, "steam_bibliotecas", lambda: []),
            mock.patch.object(backend, "DRY", False),
        ]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        self.td.cleanup()

    def prefixo(self, appid):
        pasta = self.compat / str(appid)
        (pasta / "pfx" / "drive_c").mkdir(parents=True)
        (pasta / "grande.bin").write_bytes(b"x" * (2 << 20))
        return pasta

    def jogo_atalho(self, appid="3000000001", nome="Meu Jogo"):
        exe = self.root / "Jogos" / nome / "jogo.exe"
        exe.parent.mkdir(parents=True)
        exe.write_bytes(b"MZ" + b"x" * 1000)
        atalhos = {appid: {"name": nome, "exe": str(exe), "startdir": str(exe.parent),
                           "icon": ""}}
        for alvo, fn in (("_steam_atalhos", lambda: atalhos),
                         ("_steam_manifestos", lambda: {})):
            patch = mock.patch.object(backend, alvo, fn)
            patch.start()
            self.patches.append(patch)
        return exe


class TestInfoJogo(Base):
    def test_atalho_instalado_pode_remover_pasta_do_jogo(self):
        exe = self.jogo_atalho()
        pref = self.prefixo("3000000001")
        info = backend._info_jogo_do_prefixo(pref)
        self.assertEqual(info["status"], "instalado")
        self.assertTrue(info["pode_remover"])
        self.assertEqual(info["acao"], "lixeira")
        self.assertEqual(Path(info["path"]), exe.parent.resolve())
        self.assertGreater(info["size"], 0)

    def test_sobe_para_pasta_mae_so_do_jogo(self):
        exe = self.root / "Jogos" / "Meu Jogo" / "Game" / "jogo.exe"
        exe.parent.mkdir(parents=True)
        exe.write_bytes(b"MZ")
        atalhos = {"3000000001": {"name": "Meu Jogo", "exe": str(exe),
                                  "startdir": "", "icon": ""}}
        with mock.patch.object(backend, "_steam_atalhos", lambda: atalhos), \
                mock.patch.object(backend, "_steam_manifestos", lambda: {}):
            info = backend._info_jogo_do_prefixo(self.prefixo("3000000001"))
        self.assertEqual(Path(info["path"]), (self.root / "Jogos" / "Meu Jogo").resolve())

    def test_pasta_compartilhada_com_outro_jogo_recusa(self):
        exe = self.jogo_atalho()
        outro = exe.parent / "outro.exe"
        outro.write_bytes(b"MZ")
        atalhos = {
            "3000000001": {"name": "Meu Jogo", "exe": str(exe), "startdir": "", "icon": ""},
            "3000000002": {"name": "Outro", "exe": str(outro), "startdir": "", "icon": ""},
        }
        with mock.patch.object(backend, "_steam_atalhos", lambda: atalhos):
            info = backend._info_jogo_do_prefixo(self.prefixo("3000000001"))
        self.assertFalse(info["pode_remover"])
        self.assertTrue(info["motivo"])

    def test_desinstalado_nao_oferece_jogo(self):
        exe = self.root / "Jogos" / "Sumiu" / "jogo.exe"
        atalhos = {"3000000001": {"name": "Sumiu", "exe": str(exe),
                                  "startdir": "", "icon": ""}}
        with mock.patch.object(backend, "_steam_atalhos", lambda: atalhos), \
                mock.patch.object(backend, "_steam_manifestos", lambda: {}):
            info = backend._info_jogo_do_prefixo(self.prefixo("3000000001"))
        self.assertEqual(info["status"], "desinstalado")
        self.assertFalse(info["pode_remover"])

    def test_loja_steam_desinstala_pela_steam(self):
        pasta = self.root / "steamapps" / "common" / "JogoLoja"
        pasta.mkdir(parents=True)
        (pasta / "jogo").write_bytes(b"x" * 500)
        manifestos = {"123": {"name": "Jogo Loja", "install_path": str(pasta), "state": 4}}
        with mock.patch.object(backend, "_steam_atalhos", lambda: {}), \
                mock.patch.object(backend, "_steam_manifestos", lambda: manifestos):
            info = backend._info_jogo_do_prefixo(self.prefixo("123"))
        self.assertEqual(info["acao"], "steam")
        self.assertTrue(info["pode_remover"])
        self.assertEqual(info["appid"], "123")

    def test_guardas_raiz_home_e_biblioteca(self):
        self.assertTrue(backend._pasta_jogo_recusada("/"))
        self.assertTrue(backend._pasta_jogo_recusada(str(self.home)))
        lib = self.root / "SteamLib"
        (lib / "steamapps" / "common").mkdir(parents=True)
        with mock.patch.object(backend, "steam_bibliotecas", lambda: [str(lib)]):
            self.assertTrue(backend._pasta_jogo_recusada(
                str(lib / "steamapps" / "common")))
            self.assertTrue(backend._pasta_jogo_recusada(str(lib)))

    def test_save_fora_so_nome_exato(self):
        certo = self.home / "Saved Games" / "Meu Jogo"
        certo.mkdir(parents=True)
        (certo / "save.dat").write_bytes(b"s" * 10)
        parecido = self.home / "Saved Games" / "MeuJogo"
        parecido.mkdir(parents=True)
        achados = backend._saves_fora_do_prefixo("Meu Jogo")
        self.assertEqual([a["path"] for a in achados], [str(certo)])


class TestRemover(Base):
    def test_padrao_so_dados_jogo_fica(self):
        exe = self.jogo_atalho()
        pref = self.prefixo("3000000001")
        backend.remover_gamerunner(str(pref))
        self.assertFalse(pref.exists())
        self.assertTrue(exe.exists())

    def test_marcando_jogo_e_dados_vai_tudo_pra_lixeira(self):
        exe = self.jogo_atalho()
        pref = self.prefixo("3000000001")
        total = backend.remover_gamerunner(str(pref), remover_jogo=True,
                                           remover_dados=True)
        self.assertFalse(pref.exists())
        self.assertFalse(exe.parent.exists())
        self.assertGreater(total, 2 << 20)
        lixo = list((self.home / ".local/share/Trash/files").iterdir())
        self.assertEqual(len(lixo), 2)

    def test_so_jogo_dados_ficam(self):
        exe = self.jogo_atalho()
        pref = self.prefixo("3000000001")
        backend.remover_gamerunner(str(pref), remover_jogo=True, remover_dados=False)
        self.assertTrue(pref.exists())
        self.assertFalse(exe.parent.exists())

    def test_nada_marcado_nao_remove_nada(self):
        exe = self.jogo_atalho()
        pref = self.prefixo("3000000001")
        with self.assertRaises(RuntimeError):
            backend.remover_gamerunner(str(pref), remover_jogo=False,
                                       remover_dados=False)
        self.assertTrue(pref.exists() and exe.exists())

    def test_jogo_desinstalado_marcado_erro_sem_remover(self):
        exe = self.root / "Jogos" / "Sumiu" / "jogo.exe"
        atalhos = {"3000000001": {"name": "Sumiu", "exe": str(exe),
                                  "startdir": "", "icon": ""}}
        pref = self.prefixo("3000000001")
        with mock.patch.object(backend, "_steam_atalhos", lambda: atalhos), \
                mock.patch.object(backend, "_steam_manifestos", lambda: {}):
            with self.assertRaises(RuntimeError):
                backend.remover_gamerunner(str(pref), remover_jogo=True)
        self.assertTrue(pref.exists())

    def test_falha_parcial_save_extra_e_reportada(self):
        self.jogo_atalho()
        pref = self.prefixo("3000000001")
        save = self.home / "Saved Games" / "Meu Jogo"
        save.mkdir(parents=True)
        (save / "save.dat").write_bytes(b"s")
        real = backend.mover_limpeza_para_lixeira

        def falhar_no_save(path, forcar_home=False):
            if str(path) == str(save):
                raise RuntimeError("sem permissão (teste)")
            return real(path, forcar_home=forcar_home)

        with mock.patch.object(backend, "mover_limpeza_para_lixeira", falhar_no_save):
            backend.remover_gamerunner(str(pref), remover_jogo=False,
                                       remover_dados=True)
        self.assertFalse(pref.exists())
        self.assertTrue(save.exists())
        self.assertIn("Save fora do prefixo", backend.remover_gamerunner.ultimo_aviso)

    def test_steam_abre_desinstalacao_e_avisa(self):
        pasta = self.root / "steamapps" / "common" / "JogoLoja"
        pasta.mkdir(parents=True)
        (pasta / "jogo").write_bytes(b"x" * 500)
        manifestos = {"123": {"name": "Jogo Loja", "install_path": str(pasta), "state": 4}}
        pref = self.prefixo("123")
        with mock.patch.object(backend, "_steam_atalhos", lambda: {}), \
                mock.patch.object(backend, "_steam_manifestos", lambda: manifestos), \
                mock.patch.object(backend, "tem", lambda nome: True), \
                mock.patch.object(backend.subprocess, "Popen") as popen:
            backend.remover_gamerunner(str(pref), remover_jogo=True, remover_dados=True)
        self.assertFalse(pref.exists())
        self.assertTrue(pasta.exists())  # quem apaga e a Steam, nao nos
        args = popen.call_args[0][0]
        self.assertIn("steam://uninstall/123", args)
        self.assertIn("Steam", backend.remover_gamerunner.ultimo_aviso)

    def test_heroic_pasta_vai_pra_lixeira_com_aviso(self):
        pref = self.root / "heroic-prefixes" / "JogoEpic"
        (pref / "drive_c").mkdir(parents=True)
        (pref / "grande.bin").write_bytes(b"x" * (2 << 20))
        install = self.root / "Games" / "JogoEpic"
        install.mkdir(parents=True)
        (install / "jogo.exe").write_bytes(b"MZ" * 100)
        jogos = {"abc": {"title": "Jogo Epic", "runner": "Epic", "installed": True,
                         "install_path": str(install), "exe": "", "prefixos": {str(pref)},
                         "art": ""}}
        with mock.patch.object(backend, "_heroic_prefix_candidatos",
                               lambda jogos_arg=None: [pref]), \
                mock.patch.object(backend, "_heroic_jogos", lambda: jogos):
            info = backend._info_jogo_do_prefixo(pref)
            self.assertTrue(info["pode_remover"])
            backend.remover_gamerunner(str(pref), remover_jogo=True, remover_dados=True)
        self.assertFalse(pref.exists())
        self.assertFalse(install.exists())
        self.assertIn("Heroic", backend.remover_gamerunner.ultimo_aviso)

    def test_preview_traz_jogo_e_dados_separados(self):
        self.jogo_atalho()
        pref = self.prefixo("3000000001")
        pre = backend.pre_remover_gamerunner(str(pref))
        self.assertTrue(pre["prefixo"])
        self.assertTrue(pre["jogo"]["pode_remover"])
        self.assertGreaterEqual(pre["dados_size"], pre["size"])


class TestModalFonte(unittest.TestCase):
    def test_modal_dois_checkboxes_e_sem_selecionar_todos(self):
        fonte = (REPO / "src" / "armazenamento.py").read_text(encoding="utf-8")
        for trecho in ("Incluir o jogo instalado",
                       "Incluir os dados do jogo (prefixo/save da Steam)",
                       "unremjogo", "unremdados", "appbulkjogo", "appbulkdados",
                       "remove_game", "remove_prefix_data", "Sai junto",
                       "Fica no sistema"):
            self.assertIn(trecho, fonte)
        # padrao: jogo desmarcado, dados marcados (foi o que ele clicou)
        self.assertIn("removeGame:false,removePrefixData:true", fonte)


if __name__ == "__main__":
    unittest.main()
