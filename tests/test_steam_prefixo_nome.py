"""Nome do jogo dos prefixos Steam: atalho local, loja local, internet e dica interna.

Nunca toca nos dados reais: HOME temporário antes do import e rede sempre mockada.
"""
import os
import pathlib
import struct
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
TEST_HOME = Path(tempfile.mkdtemp(prefix="linux-clean-space-steam-"))
os.environ.setdefault("HOME", str(TEST_HOME))
sys.path.insert(0, str(REPO / "src"))

import armazenamento as backend  # noqa: E402


def _vdf_str(nome, valor):
    return b"\x01" + nome.encode() + b"\x00" + valor.encode() + b"\x00"


def _vdf_int(nome, valor):
    return b"\x02" + nome.encode() + b"\x00" + struct.pack("<i", valor)


def _shortcuts_fixture(entradas):
    """Monta um shortcuts.vdf binário como o da Steam."""
    corpo = b""
    for i, ent in enumerate(entradas):
        corpo += b"\x00" + str(i).encode() + b"\x00"
        corpo += _vdf_int("appid", ent["appid"])
        corpo += _vdf_str("AppName", ent.get("AppName", ""))
        corpo += _vdf_str("Exe", ent.get("Exe", ""))
        corpo += _vdf_str("StartDir", ent.get("StartDir", ""))
        corpo += _vdf_str("icon", ent.get("icon", ""))
        corpo += b"\x08"
    return b"\x00shortcuts\x00" + corpo + b"\x08\x08"


class TestParseAtalhos(unittest.TestCase):
    def test_appid_acima_de_2_31_e_nome_limpo(self):
        dados = _shortcuts_fixture([{
            "appid": 2651473355 - (1 << 32),  # int32 com sinal, como a Steam grava
            "AppName": " UnravelTwo.exe ",
            "Exe": "/home/mateus/.local/bin/steam-unraveltwo.sh",
            "StartDir": "/jogos/Unravel Two/",
        }])
        mapa = backend._parse_shortcuts_vdf(dados)
        self.assertIn("2651473355", mapa)
        self.assertEqual(mapa["2651473355"]["name"], "UnravelTwo")
        self.assertEqual(mapa["2651473355"]["exe"], "/home/mateus/.local/bin/steam-unraveltwo.sh")
        self.assertEqual(mapa["2651473355"]["startdir"], "/jogos/Unravel Two/")

    def test_lixo_nao_quebra(self):
        self.assertEqual(backend._parse_shortcuts_vdf(b""), {})
        self.assertEqual(backend._parse_shortcuts_vdf(b"\x09lixo\x00"), {})
        self.assertEqual(backend._parse_shortcuts_vdf(b"\x00shortcuts\x00\x00"), {})

    def test_limpar_nome(self):
        self.assertEqual(backend._limpar_nome_atalho(' "Jogo.exe" '), "Jogo")
        self.assertEqual(backend._limpar_nome_atalho("jogo.sh"), "jogo")
        self.assertEqual(backend._limpar_nome_atalho("Unravel Two"), "Unravel Two")
        self.assertEqual(backend._limpar_nome_atalho(""), "")


class TestPrioridadeFontes(unittest.TestCase):
    def setUp(self):
        self._cache_antigo = backend._steam_nome_cache_mem
        backend._steam_nome_cache_mem = {"730": {"nome": "Da Internet", "ts": 0}}

    def tearDown(self):
        backend._steam_nome_cache_mem = self._cache_antigo

    def test_atalho_vence_loja_appinfo_e_internet(self):
        atalhos = {"730": {"name": "Do Atalho", "exe": "/jogos/x/x.exe", "startdir": "", "icon": ""}}
        nome, fonte, _ic, _cj = backend._resolver_nome_prefixo(
            "730", atalhos, {"730": "Da Loja"}, {"730": "Do Appinfo"})
        self.assertEqual((nome, fonte), ("Do Atalho", "atalho"))

    def test_loja_depois_appinfo_depois_internet(self):
        nome, fonte, _ic, _cj = backend._resolver_nome_prefixo(
            "730", {}, {"730": "Da Loja"}, {"730": "Do Appinfo"})
        self.assertEqual((nome, fonte), ("Da Loja", "loja"))
        nome, fonte, _ic, _cj = backend._resolver_nome_prefixo("730", {}, {}, {"730": "Do Appinfo"})
        self.assertEqual((nome, fonte), ("Do Appinfo", "appinfo"))
        nome, fonte, _ic, _cj = backend._resolver_nome_prefixo("730", {}, {}, {})
        self.assertEqual((nome, fonte), ("Da Internet", "internet"))

    def test_sem_fonte_mantem_numero(self):
        nome, fonte, _ic, _cj = backend._resolver_nome_prefixo("999999", {}, {}, {})
        self.assertIsNone(nome)
        self.assertEqual(fonte, "")


class TestDeduzirDoExe(unittest.TestCase):
    def test_atalho_sem_nome_apontando_pra_script(self):
        with tempfile.TemporaryDirectory() as td:
            script = Path(td) / "steam-unraveltwo.sh"
            script.write_text('#!/bin/bash\ncd "/jogos/Unravel Two"\n'
                              'exec proton run "/jogos/Unravel Two/UnravelTwo.exe"\n')
            atalhos = {"2651473355": {"name": "", "exe": str(script), "startdir": "", "icon": ""}}
            nome, fonte, _ic, caminho = backend._resolver_nome_prefixo("2651473355", atalhos, {}, {})
            self.assertEqual(nome, "Unravel Two")  # pasta com espaços, como a fonte diz
            self.assertEqual(fonte, "atalho-exe")
            self.assertEqual(caminho, "/jogos/Unravel Two/UnravelTwo.exe")

    def test_exe_generico_usa_pasta(self):
        nome, caminho = backend._deduzir_nome_exe("/jogos/Meu Jogo/Binaries/Win64/game.exe")
        self.assertEqual(nome, "Meu Jogo")
        self.assertTrue(caminho.endswith("game.exe"))

    def test_appname_bom_mantem_e_mostra_instalacao(self):
        atalhos = {"1": {"name": "UnravelTwo", "exe": "/jogos/Unravel Two/UnravelTwo.exe",
                         "startdir": "", "icon": ""}}
        nome, fonte, _ic, caminho = backend._resolver_nome_prefixo("1", atalhos, {}, {})
        self.assertEqual((nome, fonte), ("UnravelTwo", "atalho"))
        self.assertEqual(caminho, "/jogos/Unravel Two/UnravelTwo.exe")


class TestCacheInternet(unittest.TestCase):
    def setUp(self):
        self._cache_antigo = backend._steam_nome_cache_mem
        self._data_antigo = backend.DATA_DIR
        self._td = tempfile.TemporaryDirectory()
        backend.DATA_DIR = Path(self._td.name)
        backend._steam_nome_cache_mem = {}

    def tearDown(self):
        backend._steam_nome_cache_mem = self._cache_antigo
        backend.DATA_DIR = self._data_antigo
        self._td.cleanup()

    def test_positivo_grava_e_nao_busca_de_novo(self):
        chamadas = []
        def buscar(appid):
            chamadas.append(appid)
            return "Counter-Strike 2", True
        self.assertEqual(backend._steam_resolver_nome_internet("730", buscar), "Counter-Strike 2")
        self.assertEqual(backend._steam_resolver_nome_internet("730", buscar), "Counter-Strike 2")
        self.assertEqual(chamadas, ["730"])
        self.assertTrue((Path(self._td.name) / "cache" / "steam-nomes.json").is_file())

    def test_negativo_definitivo_e_falha_de_rede(self):
        self.assertIsNone(backend._steam_resolver_nome_internet("111", lambda a: (None, True)))
        ent = backend._steam_nome_cache()["111"]
        self.assertEqual(ent["validade"], backend._STEAM_NOME_NEG_VALIDADE)
        self.assertIsNone(backend._steam_resolver_nome_internet("222", lambda a: (None, False)))
        ent = backend._steam_nome_cache()["222"]
        self.assertEqual(ent["validade"], backend._STEAM_NOME_NEG_TRANSIENTE)

    def test_id_de_atalho_nunca_vai_pra_internet(self):
        def buscar(appid):
            raise AssertionError("não deveria buscar")
        self.assertIsNone(backend._steam_resolver_nome_internet("2651473355", buscar))


class TestDicaDentroDoPrefixo(unittest.TestCase):
    def _prefixo(self, td, pastas):
        base = Path(td) / "pfx" / "drive_c" / "users" / "steamuser"
        for rel in pastas:
            (base / rel).mkdir(parents=True, exist_ok=True)
        return Path(td)

    def test_pasta_de_save_nomeada(self):
        with tempfile.TemporaryDirectory() as td:
            p = self._prefixo(td, ["Saved Games/Meu Jogo", "Documents/Microsoft"])
            self.assertEqual(backend._dica_nome_prefixo(p), "Meu Jogo")

    def test_prefixo_limpo_sem_dica(self):
        with tempfile.TemporaryDirectory() as td:
            p = self._prefixo(td, ["Documents/Microsoft", "Downloads", "AppData/Roaming/Microsoft"])
            self.assertEqual(backend._dica_nome_prefixo(p), "")


class TestAppinfo(unittest.TestCase):
    def test_parse_e_lixo(self):
        bloco = b"\x00common\x00\x01name\x00Jogo Antigo\x00\x08\x08"
        dados = struct.pack("<II", 0x07564428, 1) + struct.pack("<II", 12345, len(bloco)) + bloco \
            + struct.pack("<I", 0)
        self.assertEqual(backend._parse_appinfo_vdf(dados), {"12345": "Jogo Antigo"})
        self.assertEqual(backend._parse_appinfo_vdf(b"lixo"), {})
        self.assertEqual(backend._parse_appinfo_vdf(b""), {})


class TestListagemPrefixos(unittest.TestCase):
    def test_atalho_vivo_com_selo_e_orfao_agenda_internet(self):
        with tempfile.TemporaryDirectory() as td:
            raiz = Path(td)
            home = raiz / "home"; home.mkdir()
            lib = raiz / "Steam"
            compat = lib / "steamapps" / "compatdata"
            for appid in ("2651473355", "730"):
                pasta = compat / appid
                pasta.mkdir(parents=True)
                (pasta / "grande.bin").write_bytes(b"x" * (2 << 20))
            conta = lib / "userdata" / "111" / "config"
            conta.mkdir(parents=True)
            exe = raiz / "jogos" / "Unravel Two" / "UnravelTwo.exe"
            exe.parent.mkdir(parents=True)
            exe.write_bytes(b"x")  # jogo presente no disco: atalho vivo de verdade
            (conta / "shortcuts.vdf").write_bytes(_shortcuts_fixture([{
                "appid": 2651473355 - (1 << 32), "AppName": "UnravelTwo.exe",
                "Exe": str(exe), "StartDir": str(exe.parent) + "/",
            }]))
            agendados = []
            with mock.patch.object(backend, "HOME", home), \
                 mock.patch.object(backend, "steam_bibliotecas", lambda: [str(lib)]), \
                 mock.patch.object(backend, "_steam_agendar_busca_nomes",
                                   lambda ids: agendados.extend(ids)), \
                 mock.patch.object(backend, "_agendar_capas", lambda jobs: None), \
                 mock.patch.object(backend, "_steam_nome_cache_mem", {}):
                itens = [i for i in backend.parse_game_runners() if i.get("prefixo")]
            por_id = {i["appid"]: i for i in itens}
            unravel = por_id["2651473355"]
            self.assertEqual(unravel["name"], "UnravelTwo")
            self.assertEqual(unravel["source"], "Steam · Prefixo")
            self.assertEqual(unravel["used_label"], "Atalho não-Steam")
            self.assertEqual(unravel["nome_fonte"], "atalho")
            self.assertEqual(unravel["jogo_path"], str(exe))
            self.assertEqual(unravel["jogo_status"], "instalado")
            orfao = por_id["730"]
            self.assertEqual(orfao["name"], "Prefixo Steam #730")
            self.assertEqual(orfao["used_label"], "Jogo desinstalado")
            self.assertEqual(unravel["grupo_prefixo"], "vivo")
            self.assertEqual(orfao["grupo_prefixo"], "orfao_seguro")
            self.assertFalse(orfao["tem_save"])
            self.assertEqual(agendados, ["730"])


class TestGruposSeguranca(unittest.TestCase):
    def test_classificacao(self):
        self.assertEqual(backend._grupo_prefixo("atalho", True), "vivo")
        self.assertEqual(backend._grupo_prefixo("atalho-exe", False), "vivo")
        self.assertEqual(backend._grupo_prefixo("loja", False), "vivo")
        self.assertEqual(backend._grupo_prefixo("internet", True), "orfao_save")
        self.assertEqual(backend._grupo_prefixo("", True), "orfao_save")
        self.assertEqual(backend._grupo_prefixo("", False), "orfao_seguro")
        self.assertEqual(backend._grupo_prefixo("appinfo", False), "orfao_seguro")

    def test_tem_save_so_nomes(self):
        with tempfile.TemporaryDirectory() as td:
            base = Path(td) / "pfx" / "drive_c" / "users" / "steamuser"
            (base / "Documents" / "Microsoft").mkdir(parents=True)
            (base / "Downloads").mkdir(parents=True)
            self.assertFalse(backend._prefixo_tem_save(Path(td)))
            (base / "Saved Games" / "Meu Jogo").mkdir(parents=True)
            self.assertTrue(backend._prefixo_tem_save(Path(td)))

    def test_selecao_segura_na_tela(self):
        s = (REPO / "src" / "armazenamento.py").read_text(encoding="utf-8")
        # botão marca só o grupo seguro, nunca vivo nem com save
        self.assertIn('g.grupo_prefixo==="orfao_seguro"', s)
        self.assertIn("Selecionar órfãos sem save", s)
        self.assertIn("Select orphans without saves", s)
        self.assertIn("Seleccionar huérfanos sin partida", s)
        # selecionar sem uso genérico não pega prefixo nenhum
        self.assertIn("!g.protected&&!g.prefixo&&(!(g.used_by", s)
        # resumo com os três grupos
        for trecho in ["Atalho vivo / jogo instalado:", "Órfão que pode ter save:",
                       "Órfão sem save aparente:", "pref-resumo"]:
            self.assertIn(trecho, s)


class TestGenericoQualquerPC(unittest.TestCase):
    def test_exe_formato_windows(self):
        nome, caminho = backend._deduzir_nome_exe('"C:\\Jogos\\Meu Jogo\\MeuJogo.exe"')
        self.assertEqual(nome, "Meu Jogo")
        self.assertIn("MeuJogo.exe", caminho)

    def test_raizes_flatpak_e_snap_descobertas(self):
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            (home / ".var/app/com.valvesoftware.Steam/.local/share/Steam/steamapps").mkdir(parents=True)
            (home / "snap/steam/common/.local/share/Steam/steamapps").mkdir(parents=True)
            (home / ".local/share/Steam/steamapps").mkdir(parents=True)
            with mock.patch.object(backend, "HOME", home):
                libs = backend.steam_bibliotecas()
            self.assertTrue(any("com.valvesoftware.Steam" in l for l in libs))
            self.assertTrue(any("snap/steam" in l for l in libs))
            self.assertTrue(any(l.endswith(".local/share/Steam") for l in libs))

    def test_sem_steam_nada_quebra(self):
        with tempfile.TemporaryDirectory() as td:
            with mock.patch.object(backend, "HOME", Path(td)):
                self.assertEqual(backend.steam_bibliotecas(), [])
                self.assertEqual(backend._steam_atalhos(), {})
                self.assertEqual(backend._steam_appinfo_nomes(), {})

    def test_codigo_sem_nada_da_maquina_do_mateus(self):
        s = (REPO / "src" / "armazenamento.py").read_text(encoding="utf-8")
        trecho = s[s.index("nome do jogo dos prefixos Steam"):s.index("def _steam_compat_usage")]
        for proibido in ["/home/mateus", "1858768815", "Unravel", "2651473355"]:
            self.assertNotIn(proibido, trecho)


class TestHeroic(unittest.TestCase):
    def test_vivo_orfao_sem_save_e_orfao_com_save(self):
        import json as _json
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            cfg = home / ".config" / "heroic"
            (cfg / "store_cache").mkdir(parents=True)
            (cfg / "store_cache" / "legendary_library.json").write_text(_json.dumps({"library": [
                {"app_name": "abc123", "title": "Alien: Isolation",
                 "runner": "legendary", "is_installed": True}]}))
            prefixos = home / "Games" / "Heroic" / "Prefixes"
            def faz_prefixo(nome, save=False):
                p = prefixos / nome
                usuario = p / "drive_c" / "users" / "steamuser"
                (usuario / "Documents" / "Microsoft").mkdir(parents=True)
                if save:
                    (usuario / "Saved Games" / "Jogo Antigo").mkdir(parents=True)
                (p / "grande.bin").write_bytes(b"x" * (2 << 20))
                return p
            faz_prefixo("AlienIsolation")
            faz_prefixo("OrfaoLimpo")
            faz_prefixo("OrfaoComSave", save=True)
            with mock.patch.object(backend, "HOME", home), \
                 mock.patch.object(backend, "steam_bibliotecas", lambda: []), \
                 mock.patch.object(backend, "_steam_agendar_busca_nomes", lambda ids: None), \
                 mock.patch.object(backend, "_agendar_capas", lambda jobs: None):
                itens = [i for i in backend.parse_game_runners() if i.get("prefixo")]
            por_nome = {i["name"]: i for i in itens}
            vivo = por_nome["Alien: Isolation"]
            self.assertEqual(vivo["source"], "Heroic · Epic")
            self.assertEqual(vivo["grupo_prefixo"], "vivo")
            self.assertEqual(vivo["used_label"], "Na biblioteca do Heroic")
            self.assertEqual(por_nome["OrfaoLimpo"]["grupo_prefixo"], "orfao_seguro")
            self.assertEqual(por_nome["OrfaoComSave"]["grupo_prefixo"], "orfao_save")
            self.assertTrue(por_nome["OrfaoComSave"]["tem_save"])

    def test_sem_heroic_nada_quebra(self):
        with tempfile.TemporaryDirectory() as td:
            with mock.patch.object(backend, "HOME", Path(td)):
                self.assertEqual(backend._heroic_jogos(), {})
                self.assertEqual(backend._heroic_prefix_candidatos({}), [])


class TestTextosNaTela(unittest.TestCase):
    def test_selos_e_detalhe(self):
        s = (REPO / "src" / "armazenamento.py").read_text(encoding="utf-8")
        for trecho in ["Atalho não-Steam", "Non-Steam shortcut", "Acceso directo no Steam",
                       "Parece ser:", "Looks like:", "Jogo instalado em:",
                       "Nome deduzido do nome do executável.", "ehAtalho", "dicaNome"]:
            self.assertIn(trecho, s)


if __name__ == "__main__":
    unittest.main()
