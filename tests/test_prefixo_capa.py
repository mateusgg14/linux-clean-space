"""Capa/foto dos prefixos Steam e Heroic + matriz de portabilidade.

Nunca toca nos dados reais: HOME/DATA_DIR temporários e rede sempre mockada.
Matriz simulada: Steam nativa, Flatpak, Snap, só Heroic nativo, só Heroic
Flatpak, nenhum dos dois, sem internet, cache vazio e cache populado.
"""
import hashlib
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
TEST_HOME = Path(tempfile.mkdtemp(prefix="linux-clean-space-capa-"))
os.environ.setdefault("HOME", str(TEST_HOME))
sys.path.insert(0, str(REPO / "src"))

import armazenamento as backend  # noqa: E402

JPG = b"\xff\xd8\xff\xe0" + b"x" * 3000 + b"\xff\xd9"


def _img(caminho):
    caminho.parent.mkdir(parents=True, exist_ok=True)
    caminho.write_bytes(JPG)
    return caminho


def _prefixo_steam(lib, appid):
    pasta = lib / "steamapps" / "compatdata" / str(appid)
    (pasta / "pfx" / "drive_c" / "users" / "steamuser" / "Documents").mkdir(parents=True)
    (pasta / "grande.bin").write_bytes(b"x" * (2 << 20))
    return pasta


class BaseCapa(unittest.TestCase):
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
        ]
        for p in self.patches:
            p.start()
        self.capas_fila = []

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        self.td.cleanup()

    def parse_prefixos(self):
        with mock.patch.object(backend, "_steam_agendar_busca_nomes", lambda ids: None), \
             mock.patch.object(backend, "_agendar_capas",
                               lambda jobs: self.capas_fila.extend(jobs)):
            return [i for i in backend.parse_game_runners() if i.get("prefixo")]


class TestFontesLocais(BaseCapa):
    def test_grid_vence_librarycache_e_icone_atalho(self):
        lib = self.home / ".local/share/Steam"
        grid = _img(lib / "userdata/111/config/grid/730p.jpg")
        _img(lib / "appcache/librarycache/730/library_600x900.jpg")
        self.assertEqual(backend._capa_local_steam("730"), str(grid))
        icone = _img(self.home / "icone.png")
        self.assertEqual(backend._capa_local_steam("999", {"icon": str(icone)}), str(icone))
        self.assertEqual(backend._capa_local_steam("999", {"icon": "/nao/existe.png"}), "")

    def test_librarycache_sem_grid(self):
        lib = self.home / ".local/share/Steam"
        capa = _img(lib / "appcache/librarycache/730/header.jpg")
        self.assertEqual(backend._capa_local_steam("730"), str(capa))

    def test_heroic_images_cache_sha256_e_icons(self):
        url = "https://cdn.exemplo.invalid/capa.jpg"
        base = self.home / ".config/heroic"
        cache = _img(base / "images-cache" / hashlib.sha256(url.encode()).hexdigest())
        self.assertEqual(backend._capa_local_heroic("abc", {"art": url}), str(cache))
        icone = _img(base / "icons/xyz.jpg")
        self.assertEqual(backend._capa_local_heroic("xyz", {}), str(icone))
        self.assertEqual(backend._capa_local_heroic("nada", {}), "")

    def test_imagem_invalida_nao_conta(self):
        lib = self.home / ".local/share/Steam"
        falso = lib / "appcache/librarycache/730/library_600x900.jpg"
        falso.parent.mkdir(parents=True)
        falso.write_bytes(b"nao sou imagem" * 200)
        self.assertEqual(backend._capa_local_steam("730"), "")


class TestInternetMockada(BaseCapa):
    def test_steam_appid_baixa_cacheia_e_nao_baixa_de_novo(self):
        chamadas = []
        def baixar(url):
            chamadas.append(url)
            return JPG, ".jpg", True
        job = {"chave": "steam:730", "tipo": "steam-appid", "appid": "730"}
        caminho = backend._resolver_capa_internet(job, baixar=baixar)
        self.assertTrue(caminho and Path(caminho).is_file())
        self.assertIn("730", chamadas[0])
        # cache populado: segunda vez não baixa
        self.assertEqual(backend._resolver_capa_internet(job, baixar=baixar), caminho)
        self.assertEqual(len(chamadas), 1)
        # e o item usa o cache sem agendar
        fila = []
        self.assertEqual(backend._capa_do_prefixo("steam:730", "", job, fila), caminho)
        self.assertEqual(fila, [])

    def test_sem_internet_mantem_letra_e_negativo_curto(self):
        job = {"chave": "steam:730", "tipo": "steam-appid", "appid": "730"}
        caminho = backend._resolver_capa_internet(
            job, baixar=lambda url: (None, "", False))
        self.assertIsNone(caminho)
        ent = backend._capa_index()["steam:730"]
        self.assertEqual(ent["validade"], backend._CAPA_NEG_TRANSIENTE)
        fila = []
        self.assertEqual(backend._capa_do_prefixo("steam:730", "", job, fila), "")
        self.assertEqual(fila, [])  # negativo válido: não martela a rede

    def test_atalho_busca_nome_match_exato_unico(self):
        buscar = lambda nome: ([{"id": 1225570, "name": "Unravel Two"}], True)
        appid, _ = backend._steam_buscar_appid_por_nome("UnravelTwo", buscar=buscar)
        self.assertEqual(appid, "1225570")

    def test_atalho_match_fraco_ambiguo_ou_generico_fica_na_letra(self):
        fraco = lambda nome: ([{"id": 1, "name": "Unravel Two Deluxe"}], True)
        self.assertIsNone(backend._steam_buscar_appid_por_nome("UnravelTwo", buscar=fraco)[0])
        ambiguo = lambda nome: ([{"id": 1, "name": "Meu Jogo"},
                                 {"id": 2, "name": "Meu Jogo"}], True)
        self.assertIsNone(backend._steam_buscar_appid_por_nome("Meu Jogo", buscar=ambiguo)[0])
        generico = lambda nome: ([{"id": 1, "name": "Alien"}], True)
        self.assertIsNone(backend._steam_buscar_appid_por_nome("alien", buscar=generico)[0])
        job = {"chave": "atalho:meujogo", "tipo": "steam-nome", "nome": "Meu Jogo"}
        self.assertIsNone(backend._resolver_capa_internet(
            job, baixar=lambda u: (JPG, ".jpg", True), buscar=ambiguo))

    def test_heroic_url_dos_metadados(self):
        job = {"chave": "heroic:abc", "tipo": "heroic-url",
               "url": "https://cdn.exemplo.invalid/arte.jpg"}
        caminho = backend._resolver_capa_internet(
            job, baixar=lambda url: (JPG, ".jpg", True))
        self.assertTrue(caminho and Path(caminho).is_file())


class TestDicaSemNome(BaseCapa):
    def test_onlinefix_appid_e_registro(self):
        pasta = Path(self.td.name) / "prefixo"
        docs = pasta / "pfx/drive_c/users/Public/Documents/OnlineFix/2827200"
        docs.mkdir(parents=True)
        (pasta / "pfx/user.reg").write_text(
            '[Software\\\\EditoraExemplo\\\\JogoExemplo]\n"x"="y"\n', encoding="utf-8")
        dica = backend._dica_prefixo(pasta)
        self.assertEqual(dica["appid"], "2827200")
        self.assertEqual(dica["nome"], "JogoExemplo")

    def test_registro_generico_nao_vira_dica(self):
        pasta = Path(self.td.name) / "prefixo2"
        (pasta / "pfx").mkdir(parents=True)
        (pasta / "pfx/user.reg").write_text(
            '[Software\\\\Epic Games\\\\Unreal Engine]\n'
            '[Software\\\\Microsoft\\\\Windows]\n', encoding="utf-8")
        self.assertEqual(backend._dica_prefixo(pasta), {"nome": "", "appid": ""})


class TestMatrizPortabilidade(BaseCapa):
    """Outras máquinas simuladas em HOME temporário."""

    def _steam_com_capa(self, lib):
        _prefixo_steam(lib, "730")
        _img(lib / "appcache/librarycache/730/library_600x900.jpg")

    def test_steam_nativa(self):
        self._steam_com_capa(self.home / ".local/share/Steam")
        itens = self.parse_prefixos()
        self.assertEqual(len(itens), 1)
        self.assertTrue(itens[0]["capa"].endswith("library_600x900.jpg"))

    def test_steam_flatpak(self):
        self._steam_com_capa(
            self.home / ".var/app/com.valvesoftware.Steam/.local/share/Steam")
        itens = self.parse_prefixos()
        self.assertEqual(len(itens), 1)
        self.assertTrue(itens[0]["capa"])

    def test_steam_snap(self):
        self._steam_com_capa(self.home / "snap/steam/common/.local/share/Steam")
        itens = self.parse_prefixos()
        self.assertEqual(len(itens), 1)
        self.assertTrue(itens[0]["capa"])

    def _heroic(self, base_cfg):
        url = "https://cdn.exemplo.invalid/arte.jpg"
        (base_cfg / "store_cache").mkdir(parents=True)
        (base_cfg / "store_cache/legendary_library.json").write_text(json.dumps(
            {"library": [{"app_name": "abc123", "title": "Jogo Exemplo",
                          "runner": "legendary", "is_installed": True,
                          "art_square": url}]}))
        _img(base_cfg / "images-cache" / hashlib.sha256(url.encode()).hexdigest())
        pasta = self.home / "Games/Heroic/Prefixes/JogoExemplo"
        (pasta / "drive_c/users/steamuser/Documents").mkdir(parents=True)
        (pasta / "grande.bin").write_bytes(b"x" * (2 << 20))

    def test_so_heroic_nativo(self):
        self._heroic(self.home / ".config/heroic")
        itens = self.parse_prefixos()
        self.assertEqual(len(itens), 1)
        self.assertEqual(itens[0]["name"], "Jogo Exemplo")
        self.assertTrue(itens[0]["capa"])

    def test_so_heroic_flatpak(self):
        self._heroic(self.home / ".var/app/com.heroicgameslauncher.hgl/config/heroic")
        itens = self.parse_prefixos()
        self.assertEqual(len(itens), 1)
        self.assertTrue(itens[0]["capa"])

    def test_nenhum_dos_dois(self):
        self.assertEqual(self.parse_prefixos(), [])
        self.assertEqual(backend._capa_local_steam("730"), "")
        self.assertEqual(backend._capa_local_heroic("abc", {}), "")

    def test_sem_fonte_sem_nome_agenda_e_mostra_numero(self):
        _prefixo_steam(self.home / ".local/share/Steam", "730")
        itens = self.parse_prefixos()
        self.assertEqual(itens[0]["name"], "Prefixo Steam #730")
        self.assertEqual(itens[0]["capa"], "")
        self.assertTrue(itens[0]["sem_nome"])
        self.assertEqual([j["tipo"] for j in self.capas_fila], ["steam-appid"])

    def test_cache_de_capas_fora_do_repositorio(self):
        self.assertTrue(str(backend._capa_dir()).startswith(str(self.home)))
        self.assertNotIn(str(REPO), str(backend._capa_dir()))


class TestCaminhoServido(BaseCapa):
    def test_capa_do_cache_e_grid_permitidos_fora_nao(self):
        capa = _img(backend._capa_dir() / "abc.jpg")
        self.assertEqual(backend.caminho_icone(str(capa)), str(capa))
        grid = _img(self.home / ".local/share/Steam/userdata/1/config/grid/730p.jpg")
        self.assertEqual(backend.caminho_icone(str(grid)), str(grid))
        fora = _img(self.home / "foto-pessoal.jpg")
        self.assertIsNone(backend.caminho_icone(str(fora)))


class TestGenericoETela(unittest.TestCase):
    def test_codigo_sem_nada_da_maquina_do_mateus(self):
        s = (REPO / "src/armazenamento.py").read_text(encoding="utf-8")
        trecho = s[s.index("capa/foto do jogo dos prefixos"):s.index("def _steam_compat_usage")]
        for proibido in ["/home/mateus", "1858768815", "Unravel", "2651473355",
                         "2800527072", "3189216069", "2827200", "1943950"]:
            self.assertNotIn(proibido, trecho)

    def test_tela_capa_e_sem_nome_trilingue(self):
        s = (REPO / "src/armazenamento.py").read_text(encoding="utf-8")
        for trecho in ['class="aic capa"', "det-capa", "capa:g.capa", "semNome",
                       "Não achou o nome do jogo", "Could not find the game name",
                       "No se encontró el nombre del juego"]:
            self.assertIn(trecho, s)


class TestFotoParaTodos(BaseCapa):
    """Banner sem corte, candidato pela pasta, loja nova e cache velho."""

    def test_candidatos_nome_interno_e_pasta_de_instalacao(self):
        cands = backend._candidatos_nome_capa(
            "MotorJogoSteam",
            "/disco/jogos/Jogo-Exemplo-SteamRIP.com/Jogo Exemplo/MotorJogoSteam.exe")
        self.assertIn("Jogo Exemplo", cands)
        self.assertNotIn("jogos", [c.lower() for c in cands])
        cands2 = backend._candidatos_nome_capa(
            "je3", "/disco/Jogo Exemplo 3-SteamRIP.com/Jogo Exemplo 3/je3.exe")
        self.assertIn("Jogo Exemplo 3", cands2)
        self.assertEqual(
            backend._limpar_nome_pasta_jogo("JOGO-H-7-Windows"), "JOGO")
        self.assertEqual(
            backend._limpar_nome_pasta_jogo("Jogo.Exemplo-v1.2.3"), "Jogo.Exemplo")

    def test_resolver_tenta_candidatos_ate_match_exato(self):
        def buscar(nome):
            if nome == "Jogo Exemplo":
                return [{"id": 999001, "name": "Jogo Exemplo"}], True
            return [], True
        job = {"chave": "atalho:motorjogosteam", "tipo": "steam-nome",
               "nome": "MotorJogoSteam",
               "nomes": ["MotorJogoSteam", "Jogo Exemplo"]}
        caminho = backend._resolver_capa_internet(
            job, baixar=lambda u: (JPG, ".jpg", True), buscar=buscar)
        self.assertTrue(caminho and Path(caminho).is_file())

    def test_cdn_classica_404_cai_para_header_da_loja(self):
        def baixar(url):
            if "header_image" in url or "abc123" in url:
                return JPG, ".jpg", True
            return None, "", True
        def detalhes(appid):
            return ({str(appid): {"data": {
                "header_image": "https://shared.akamai.steamstatic.com/"
                                "store_item_assets/steam/apps/999001/abc123/header.jpg?t=1",
                "capsule_image": "https://evil.example.com/x.jpg"}}}, True)
        job = {"chave": "steam:999001", "tipo": "steam-appid", "appid": "999001"}
        caminho = backend._resolver_capa_internet(
            job, baixar=baixar, buscar_detalhes=detalhes)
        self.assertTrue(caminho and Path(caminho).is_file())

    def test_negativo_antigo_tenta_de_novo_e_novo_nao(self):
        import time as _time
        backend._capa_index()["atalho:velho"] = {
            "arquivo": None, "ts": int(_time.time()), "validade": 2592000}
        self.assertEqual(backend._capa_do_cache("atalho:velho"), (None, True))
        backend._capa_index()["atalho:novo"] = {
            "arquivo": None, "ts": int(_time.time()), "validade": 2592000,
            "v": backend._CAPA_VERSAO}
        self.assertEqual(backend._capa_do_cache("atalho:novo"), (None, False))

    def test_arte_na_pasta_do_jogo_vira_capa_servivel(self):
        pasta = Path(self.td.name) / "JogoForaDaLoja"
        pasta.mkdir()
        arte = pasta / "cover.jpg"
        arte.write_bytes(JPG * 4)
        (pasta / "textura.jpg").write_bytes(JPG * 4)
        fila = []
        capa = backend._capa_do_prefixo(
            "atalho:jogoforadaloja", "", None, fila,
            caminho_jogo=str(pasta / "jogo.exe"))
        self.assertTrue(capa and Path(capa).is_file())
        self.assertEqual(backend.caminho_icone(capa), capa)
        self.assertEqual(fila, [])

    def test_banner_mostra_imagem_inteira_sem_corte(self):
        s = (REPO / "src/armazenamento.py").read_text(encoding="utf-8")
        self.assertIn("det-capa-wrap", s)
        self.assertIn(".det-capa{position:relative", s)
        trecho = s[s.index(".det-capa{"):s.index(".det-capa{") + 220]
        self.assertIn("object-fit:contain", trecho)
        self.assertNotIn("max-height:150px;object-fit:cover", s)


    def test_itch_so_titulo_exato_unico(self):
        def card(titulo, img):
            return (f'<div class="game_cell has_cover"><a class="thumb_link" href="x">'
                    f'<img data-lazy_src="https://img.itch.zone/{img}"/></a>'
                    f'<a class="title game_link" href="x">{titulo}</a></div>')
        doc = card("Jogo Exemplo", "a.png") + card("Jogo Exemplo 2", "b.png")
        url, _ = backend._itch_capa_url(
            "JogoExemplo", buscar_itch=lambda nome: (doc, True))
        self.assertEqual(url, "https://img.itch.zone/a.png")
        ambiguo = card("Jogo Exemplo", "a.png") + card("Jogo Exemplo", "c.png")
        self.assertIsNone(backend._itch_capa_url(
            "Jogo Exemplo", buscar_itch=lambda nome: (ambiguo, True))[0])
        self.assertIsNone(backend._itch_capa_url(
            "Outro Jogo", buscar_itch=lambda nome: (doc, True))[0])

    def test_url_larga_vem_antes_do_poster(self):
        urls = backend._steam_capa_urls(730)
        self.assertTrue(urls[0].endswith("header.jpg"))
        self.assertTrue(any(u.endswith("library_hero.jpg") for u in urls))


if __name__ == "__main__":
    unittest.main()
