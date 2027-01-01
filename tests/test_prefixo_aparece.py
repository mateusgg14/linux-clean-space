"""Todo prefixo real aparece: jogo instalado, pequeno com drive_c.

Proton/runtime continua fora e pasta vazia sem drive_c tambem.
Capa positiva de versao velha rebusca imagem larga sem perder a antiga.
Nunca toca dados reais: HOME/DATA_DIR temporarios, rede mockada.
"""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
TEST_HOME = Path(tempfile.mkdtemp(prefix="linux-clean-space-aparece-"))
os.environ.setdefault("HOME", str(TEST_HOME))
sys.path.insert(0, str(REPO / "src"))

import armazenamento as backend  # noqa: E402

JPG = b"\xff\xd8\xff\xe0" + b"x" * 3000 + b"\xff\xd9"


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
        ]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        self.td.cleanup()


class TestApareceNaLista(Base):
    def test_instalado_aparece_proton_e_vazia_nao(self):
        lib = Path(self.td.name) / "Steam"
        compat = lib / "steamapps" / "compatdata"
        # jogo instalado (manifesto) com prefixo grande
        for appid, nome in (("730", "Jogo Instalado Exemplo"),
                            ("999001", "Proton 99.0")):
            pasta = compat / appid
            (pasta / "pfx" / "drive_c").mkdir(parents=True)
            (pasta / "grande.bin").write_bytes(b"x" * (2 << 20))
            (lib / "steamapps" / f"appmanifest_{appid}.acf").write_text(
                '"AppState"\n{\n\t"appid"\t\t"%s"\n\t"name"\t\t"%s"\n}\n' % (appid, nome))
        # prefixo pequeno mas real: tem drive_c
        pequeno = compat / "555001"
        (pequeno / "pfx" / "drive_c").mkdir(parents=True)
        (pequeno / "mini.bin").write_bytes(b"x" * 4096)
        # pasta vazia sem drive_c: nao e prefixo ainda
        (compat / "555002").mkdir(parents=True)
        with mock.patch.object(backend, "steam_bibliotecas", lambda: [str(lib)]), \
                mock.patch.object(backend, "_steam_agendar_busca_nomes", lambda ids: None), \
                mock.patch.object(backend, "_agendar_capas", lambda jobs: None):
            itens = [i for i in backend.parse_game_runners() if i.get("prefixo")]
        por_id = {i["appid"]: i for i in itens}
        self.assertIn("730", por_id)
        self.assertEqual(por_id["730"]["name"], "Jogo Instalado Exemplo")
        self.assertEqual(por_id["730"]["used_label"], "Jogo instalado")
        self.assertEqual(por_id["730"]["grupo_prefixo"], "vivo")
        self.assertEqual(por_id["730"]["source"], "Steam · Prefixo")
        self.assertNotIn("999001", por_id)   # Proton nao e jogo
        self.assertIn("555001", por_id)      # pequeno com drive_c aparece
        self.assertNotIn("555002", por_id)   # vazia sem drive_c nao

    def test_runtime_steam(self):
        for nome in ("Proton 9.0", "Proton Experimental", "Steam Linux Runtime 3.0 (sniper)",
                     "Steamworks Common Redistributables"):
            self.assertTrue(backend._eh_runtime_steam(nome), nome)
        for nome in ("Terraria", "PAYDAY 2", "", None):
            self.assertFalse(backend._eh_runtime_steam(nome), nome)


class TestCapaVelhaRebusca(Base):
    def _capa_antiga(self):
        pasta = backend._capa_dir()
        pasta.mkdir(parents=True, exist_ok=True)
        (pasta / "antiga.jpg").write_bytes(JPG)
        backend._capa_cache_mem["atalho:exemplo"] = {
            "arquivo": "antiga.jpg", "ts": 1, "validade": 2592000, "v": 1}

    def test_positivo_velho_mostra_e_pede_rebusca(self):
        self._capa_antiga()
        caminho, precisa = backend._capa_do_cache("atalho:exemplo")
        self.assertTrue(caminho.endswith("antiga.jpg"))
        self.assertTrue(precisa)

    def test_rebusca_que_falha_mantem_capa_antiga(self):
        self._capa_antiga()
        job = {"chave": "atalho:exemplo", "tipo": "steam-nome", "nome": "Exemplo",
               "nomes": ["Exemplo"]}
        caminho = backend._resolver_capa_internet(
            job, baixar=lambda url: (None, "", False),
            buscar=lambda nome: ([], False))
        self.assertTrue(caminho.endswith("antiga.jpg"))
        self.assertEqual(backend._capa_cache_mem["atalho:exemplo"]["arquivo"], "antiga.jpg")

    def test_front_descricao_jogo_instalado(self):
        src = (REPO / "src" / "armazenamento.py").read_text(encoding="utf-8")
        self.assertIn('r.nomeFonte==="loja"', src)
        self.assertIn("jogo instalado na Steam", src)


if __name__ == "__main__":
    unittest.main()
