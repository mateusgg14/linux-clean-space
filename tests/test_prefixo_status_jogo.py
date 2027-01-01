"""Status do jogo de cada prefixo: instalado, desinstalado ou nao confirmado.

O Mateus quer saber se o jogo ainda esta instalado ou se restou so o
prefixo/save. Disco nao montado nunca vira "desinstalado".
Nunca toca dados reais: HOME/DATA_DIR temporarios, rede mockada.
"""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
TEST_HOME = Path(tempfile.mkdtemp(prefix="linux-clean-space-status-"))
os.environ.setdefault("HOME", str(TEST_HOME))
sys.path.insert(0, str(REPO / "src"))

import armazenamento as backend  # noqa: E402


class Base(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.home = Path(self.td.name) / "home"
        self.home.mkdir(parents=True)
        self.data = self.home / ".local" / "share" / "linux-clean-space"
        self.patches = [
            mock.patch.object(backend, "HOME", self.home),
            mock.patch.object(backend, "DATA_DIR", self.data),
            mock.patch.object(backend, "_capa_cache_mem", {}),
            mock.patch.object(backend, "_steam_nome_cache_mem", {}),
            mock.patch.object(backend, "_steam_agendar_busca_nomes", lambda ids: None),
            mock.patch.object(backend, "_agendar_capas", lambda jobs: None),
        ]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        self.td.cleanup()

    def prefixo(self, compat, appid, save=False):
        pasta = compat / str(appid)
        (pasta / "pfx" / "drive_c").mkdir(parents=True)
        (pasta / "grande.bin").write_bytes(b"x" * (2 << 20))
        if save:
            docs = pasta / "pfx" / "drive_c" / "users" / "steamuser" / "Documents" / "JogoExemplo"
            docs.mkdir(parents=True)
            (docs / "save.dat").write_bytes(b"s")
        return pasta


class TestStatusCaminho(Base):
    def test_existe_e_ausente_em_disco_acessivel(self):
        exe = Path(self.td.name) / "Jogo" / "jogo.exe"
        exe.parent.mkdir(parents=True)
        exe.write_bytes(b"x")
        self.assertEqual(backend._status_caminho(str(exe), montagens=set()), "existe")
        self.assertEqual(
            backend._status_caminho(str(Path(self.td.name) / "sumiu.exe"), montagens=set()),
            "ausente")

    def test_disco_nao_montado_e_desconhecido(self):
        # /mnt/<disco> que nao esta montado: nao prova desinstalacao
        self.assertEqual(
            backend._status_caminho("/mnt/disco-exemplo-nao-montado/Jogo/jogo.exe",
                                    montagens={"/"}),
            "desconhecido")
        self.assertEqual(
            backend._status_caminho("/run/media/usuario/DISCO/Jogo/jogo.exe",
                                    montagens={"/"}),
            "desconhecido")

    def test_disco_montado_sem_o_jogo_e_ausente(self):
        self.assertEqual(
            backend._status_caminho("/mnt/disco-exemplo/Jogo/jogo.exe",
                                    montagens={"/", "/mnt/disco-exemplo"}),
            "ausente")

    def test_caminho_windows_relativo_e_vazio(self):
        for caminho in ("C:\\Jogos\\Jogo\\jogo.exe", "jogos/jogo.exe", "", None):
            self.assertEqual(backend._status_caminho(caminho, montagens=set()),
                             "desconhecido", caminho)


class TestStatusSteamHeroic(Base):
    def test_atalho_exe_presente_e_sumido(self):
        exe = Path(self.td.name) / "jogo.exe"
        exe.write_bytes(b"x")
        self.assertEqual(backend._status_jogo_steam("atalho", str(exe)), "instalado")
        self.assertEqual(
            backend._status_jogo_steam("atalho", str(Path(self.td.name) / "sumiu.exe")),
            "desinstalado")
        with mock.patch.object(backend, "_montagens", lambda: {"/"}):
            self.assertEqual(
                backend._status_jogo_steam("atalho", "/mnt/disco-exemplo/Jogo/jogo.exe"),
                "desconhecido")

    def test_loja_manifesto_e_pasta(self):
        pasta = Path(self.td.name) / "common" / "JogoExemplo"
        pasta.mkdir(parents=True)
        man = {"name": "Jogo", "install_path": str(pasta), "state": 4}
        self.assertEqual(backend._status_jogo_steam("loja", "", man), "instalado")
        man_sumido = {"name": "Jogo", "install_path": str(pasta) + "-sumiu", "state": 4}
        self.assertEqual(backend._status_jogo_steam("loja", "", man_sumido), "desinstalado")
        # download incompleto (sem bit 4): nao afirma desinstalado
        man_baixando = dict(man_sumido, state=2)
        self.assertEqual(backend._status_jogo_steam("loja", "", man_baixando), "desconhecido")

    def test_sem_atalho_nem_manifesto(self):
        self.assertEqual(backend._status_jogo_steam("", ""), "desinstalado")
        self.assertEqual(backend._status_jogo_steam("internet", ""), "desinstalado")
        self.assertEqual(
            backend._status_jogo_steam("", "", biblioteca_inacessivel=True), "desconhecido")

    def test_heroic_biblioteca_instalado_e_orfao(self):
        pasta = Path(self.td.name) / "JogoHeroic"
        pasta.mkdir()
        base = {"title": "Jogo", "runner": "Epic", "exe": "", "prefixos": set(), "art": ""}
        self.assertEqual(backend._status_jogo_heroic(
            dict(base, installed=True, install_path=str(pasta))), "instalado")
        self.assertEqual(backend._status_jogo_heroic(
            dict(base, installed=False, install_path="")), "desinstalado")
        self.assertEqual(backend._status_jogo_heroic(
            dict(base, installed=True, install_path=str(pasta) + "-sumiu")), "desinstalado")
        self.assertEqual(backend._status_jogo_heroic(None), "desinstalado")
        self.assertEqual(backend._status_jogo_heroic(None, compartilhado=True), "desconhecido")
        with mock.patch.object(backend, "_montagens", lambda: {"/"}):
            self.assertEqual(backend._status_jogo_heroic(
                dict(base, installed=True, install_path="/mnt/disco-exemplo/Jogo")),
                "desconhecido")

    def test_grupo_seguranca(self):
        self.assertEqual(backend._grupo_prefixo_status("instalado", False), "vivo")
        self.assertEqual(backend._grupo_prefixo_status("desconhecido", False), "vivo")
        self.assertEqual(backend._grupo_prefixo_status("desinstalado", True), "orfao_save")
        self.assertEqual(backend._grupo_prefixo_status("desinstalado", False), "orfao_seguro")


class TestListaComStatus(Base):
    def test_steam_instalado_desinstalado_desconhecido(self):
        lib = Path(self.td.name) / "Steam"
        compat = lib / "steamapps" / "compatdata"
        # loja instalado: manifesto + pasta do jogo
        self.prefixo(compat, "730")
        (lib / "steamapps" / "common" / "JogoLoja").mkdir(parents=True)
        (lib / "steamapps" / "appmanifest_730.acf").write_text(
            '"AppState"\n{\n\t"appid"\t\t"730"\n\t"name"\t\t"Jogo Loja"\n'
            '\t"installdir"\t\t"JogoLoja"\n\t"StateFlags"\t\t"4"\n}\n')
        # atalho com exe presente
        exe = Path(self.td.name) / "Jogos" / "AtalhoVivo" / "vivo.exe"
        exe.parent.mkdir(parents=True)
        exe.write_bytes(b"x")
        self.prefixo(compat, "3000000001")
        # atalho com exe sumido em disco acessivel, com save dentro
        self.prefixo(compat, "3000000002", save=True)
        # atalho apontando pra disco nao montado
        self.prefixo(compat, "3000000003")
        # orfao sem atalho/manifesto, sem save
        self.prefixo(compat, "555001")
        atalhos = {
            "3000000001": {"name": "AtalhoVivo", "exe": str(exe), "icon": "", "startdir": ""},
            "3000000002": {"name": "AtalhoSumido",
                           "exe": str(Path(self.td.name) / "Jogos" / "Sumido" / "sumido.exe"),
                           "icon": "", "startdir": ""},
            "3000000003": {"name": "AtalhoDiscoFora",
                           "exe": "/mnt/disco-exemplo-nao-montado/Jogo/jogo.exe",
                           "icon": "", "startdir": ""},
        }
        with mock.patch.object(backend, "steam_bibliotecas", lambda: [str(lib)]), \
                mock.patch.object(backend, "_steam_atalhos", lambda: atalhos), \
                mock.patch.object(backend, "_steam_biblioteca_inacessivel", lambda: False), \
                mock.patch.object(backend, "_montagens", lambda: {"/"}):
            itens = [i for i in backend.parse_game_runners() if i.get("prefixo")]
        por_id = {i["appid"]: i for i in itens}
        self.assertEqual(por_id["730"]["jogo_status"], "instalado")
        self.assertEqual(por_id["730"]["grupo_prefixo"], "vivo")
        self.assertIn("JogoLoja", por_id["730"]["jogo_path"])
        self.assertEqual(por_id["3000000001"]["jogo_status"], "instalado")
        self.assertEqual(por_id["3000000001"]["used_label"], "Atalho não-Steam")
        self.assertEqual(por_id["3000000002"]["jogo_status"], "desinstalado")
        self.assertEqual(por_id["3000000002"]["grupo_prefixo"], "orfao_save")
        self.assertEqual(por_id["3000000002"]["source"], "Steam · Prefixo órfão")
        self.assertEqual(por_id["3000000003"]["jogo_status"], "desconhecido")
        self.assertEqual(por_id["3000000003"]["grupo_prefixo"], "vivo")
        self.assertEqual(por_id["555001"]["jogo_status"], "desinstalado")
        self.assertEqual(por_id["555001"]["grupo_prefixo"], "orfao_seguro")
        self.assertEqual(por_id["555001"]["used_label"], "Jogo desinstalado")

    def test_heroic_biblioteca_sem_instalar_e_desinstalado(self):
        pasta = Path(self.td.name) / "Prefixes" / "JogoBiblioteca"
        (pasta / "drive_c").mkdir(parents=True)
        (pasta / "grande.bin").write_bytes(b"x" * (2 << 20))
        jogos = {"abc": {"title": "Jogo Biblioteca", "runner": "Epic", "installed": False,
                         "install_path": "", "exe": "", "prefixos": {str(pasta)}, "art": "",
                         "chave": "abc"}}
        with mock.patch.object(backend, "steam_bibliotecas", lambda: []), \
                mock.patch.object(backend, "_heroic_jogos", lambda: jogos), \
                mock.patch.object(backend, "_heroic_prefix_candidatos",
                                  lambda jogos=None: [pasta]):
            itens = [i for i in backend.parse_game_runners() if i.get("prefixo")]
        self.assertEqual(len(itens), 1)
        self.assertEqual(itens[0]["jogo_status"], "desinstalado")
        self.assertEqual(itens[0]["used_label"], "Na biblioteca do Heroic")
        self.assertIn(itens[0]["grupo_prefixo"], ("orfao_save", "orfao_seguro"))

    def test_front_selos_e_resumo(self):
        src = (REPO / "src" / "armazenamento.py").read_text(encoding="utf-8")
        for trecho in ("jogoStatus:g.jogo_status", "Jogo desinstalado",
                       "Não deu pra confirmar", "Não confirmado:",
                       "O jogo não está mais instalado; o que restou é o prefixo",
                       "Jogo ficava em:"):
            self.assertIn(trecho, src)


if __name__ == "__main__":
    unittest.main()
