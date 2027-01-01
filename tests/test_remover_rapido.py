"""Remover nao pode travar medindo a pasta inteira do jogo.

Jogo instalado da Steam: tamanho vem do manifesto e so o prefixo e
medido. Cache de tamanhos dura o bastante para lista -> clique reusar.
Modal de sucesso nao afirma desinstalacao antes da confirmacao Steam.
"""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
os.environ.setdefault("HOME", tempfile.mkdtemp(prefix="lcs-rapido-"))
sys.path.insert(0, str(REPO / "src"))
import armazenamento as backend  # noqa: E402


class TestPreviewRapido(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.root = Path(self.td.name)
        self.sa = self.root / "steamapps"
        self.jogo = self.sa / "common" / "Jogo Grande"
        self.jogo.mkdir(parents=True)
        (self.jogo / "dados.bin").write_bytes(b"x" * 4096)
        self.pref = self.sa / "compatdata" / "123"
        (self.pref / "pfx" / "drive_c").mkdir(parents=True)
        (self.pref / "save.bin").write_bytes(b"y" * 2048)
        self.manifesto = {"123": {
            "name": "Jogo Grande", "install_path": str(self.jogo),
            "steamapps": str(self.sa), "size_on_disk": 70 << 30}}
        self.patches = [
            mock.patch.object(backend, "_steam_manifestos",
                              lambda: self.manifesto),
            mock.patch.object(backend, "_steam_compatdata_roots",
                              lambda: [self.sa / "compatdata"]),
            mock.patch.object(backend, "_steam_atalhos", lambda: {}),
            mock.patch.object(backend, "_steam_appinfo_nomes", lambda: {}),
            mock.patch.object(backend, "_steam_biblioteca_inacessivel",
                              lambda: False),
            mock.patch.object(backend, "_heroic_prefix_candidatos",
                              lambda jogos=None: []),
            mock.patch.object(backend, "_app_protegido",
                              lambda *a, **k: False),
            mock.patch.object(backend, "_gamerunner_permitido",
                              lambda c: (Path(c), "Steam", None, "Jogo Grande")),
        ]
        for p in self.patches:
            p.start()
        backend.invalidar_cache_tamanhos()

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        self.td.cleanup()

    def test_jogo_instalado_nao_mede_pasta_do_jogo(self):
        medidos = []
        real = backend.tamanho_dir
        def espiao(p):
            medidos.append(str(p))
            return real(p)
        with mock.patch.object(backend, "tamanho_dir", espiao):
            pre = backend.pre_remover_gamerunner(str(self.jogo))
        self.assertTrue(pre["ok"] and pre["is_game"])
        self.assertEqual(pre["jogo"]["size"], 70 << 30)
        self.assertNotIn(str(self.jogo), medidos)
        self.assertIn(str(self.pref), medidos)

    def test_prefixo_loja_usa_tamanho_do_manifesto(self):
        medidos = []
        real = backend.tamanho_dir
        def espiao(p):
            medidos.append(str(p))
            return real(p)
        with mock.patch.object(backend, "tamanho_dir", espiao):
            info = backend._info_jogo_do_prefixo(self.pref)
        self.assertEqual(info["status"], "instalado")
        self.assertEqual(info["size"], 70 << 30)
        self.assertNotIn(str(self.jogo), medidos)

    def test_cache_tamanhos_dura_lista_ate_clique(self):
        self.assertGreaterEqual(backend._TAM_TTL, 60)

    def test_sucesso_steam_pendente_nao_afirma_desinstalado(self):
        fonte = (REPO / "src" / "armazenamento.py").read_text()
        self.assertIn("Aguardando confirmação na Steam", fonte)
        self.assertIn("Waiting for confirmation in Steam", fonte)
        self.assertIn("Esperando confirmación en Steam", fonte)


if __name__ == "__main__":
    unittest.main()
