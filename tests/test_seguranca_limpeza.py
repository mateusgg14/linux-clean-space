"""Regressao de seguranca: perfil de app nao e cache descartavel.

Nunca toca dados reais: HOME temporario antes do import e config em tmp.
"""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
SRC = REPO / "src"
TEST_HOME = Path(tempfile.mkdtemp(prefix="linux-clean-space-seg-"))
if "armazenamento" not in sys.modules:
    os.environ["HOME"] = str(TEST_HOME)
sys.path.insert(0, str(SRC))

import armazenamento as backend  # noqa: E402


def _spotify_falso(base: Path) -> Path:
    cache = base / ".var" / "app" / "com.spotify.Client" / "cache"
    perfil = cache / "spotify"
    (perfil / "Default" / "Local Storage").mkdir(parents=True)
    (perfil / "Default" / "Cache").mkdir(parents=True)
    (perfil / "Default" / "Code Cache").mkdir(parents=True)
    (perfil / "GPUCache").mkdir(parents=True)
    (perfil / "Users" / "conta").mkdir(parents=True)
    (perfil / "Default" / "Local Storage" / "marketplace.db").write_bytes(b"instalados" * 100)
    (perfil / "Default" / "Cookies").write_bytes(b"login" * 100)
    (perfil / "Users" / "conta" / "primary.ldb").write_bytes(b"musica" * 100)
    (perfil / "Default" / "Cache" / "a.bin").write_bytes(b"x" * 8192)
    (perfil / "Default" / "Code Cache" / "b.bin").write_bytes(b"y" * 8192)
    (perfil / "GPUCache" / "c.bin").write_bytes(b"z" * 8192)
    return cache


class SegurancaLimpezaTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="lcs-seg-")
        self.base = Path(self.tmp.name)
        self.config = self.base / "config.json"
        self.config.write_text("{}", encoding="utf-8")
        self.patches = [
            mock.patch.object(backend, "CONFIG_PATH", self.config),
            mock.patch.object(backend, "_app_aberto", return_value=False),
        ]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def _gravar(self, dados):
        self.config.write_text(json.dumps(dados), encoding="utf-8")

    def test_detector_perfil_e_cache_real(self):
        cache = _spotify_falso(self.base)
        perfil = cache / "spotify"
        self.assertTrue(backend._detectar_perfil(perfil))
        subs = {Path(p).name for p in backend._subpastas_cache_real(perfil)}
        self.assertEqual(subs, {"Cache", "Code Cache", "GPUCache"})

    def test_flatpak_so_limpa_cache_real_e_e_confira(self):
        cache = _spotify_falso(self.base)
        cat = backend.FlatpakCacheCat(); cat.caminhos=[str(cache)]
        self.assertEqual(cat.risco, "confira")
        alvos = [Path(p) for p, _m, _i in cat._alvos()]
        self.assertTrue(alvos)
        for alvo in alvos:
            self.assertIn(alvo.name, {"Cache", "Code Cache", "GPUCache"})
        detalhes = cat.detalhes_itens()
        self.assertEqual(len(detalhes), 1)
        item = detalhes[0]
        self.assertTrue(item["perfil"])
        self.assertEqual(item["risco"], "perfil")
        self.assertIn("com.spotify.Client", item["caminho"])
        self.assertIn("perfil", item["aviso"].lower())
        movidos = []
        with mock.patch.object(backend, "mover_para_lixeira",
                               side_effect=lambda p: movidos.append(str(p)) or True):
            cat.limpar()
        for m in movidos:
            self.assertNotIn("Local Storage", m)
            self.assertNotIn("Cookies", m)
            self.assertNotIn("Users", m)
        # perfil continua no lugar (mover foi mockado, nada saiu)
        self.assertTrue((cache / "spotify" / "Default" / "Cookies").exists())

    def test_cache_confira_e_exclusoes_valem(self):
        raiz = self.base / ".cache"
        (raiz / "brave").mkdir(parents=True)
        (raiz / "brave" / "x.bin").write_bytes(b"x" * 8192)
        (raiz / "meu-projeto").mkdir()
        (raiz / "meu-projeto" / "y.bin").write_bytes(b"y" * 8192)
        self._gravar({"exclusoes": [str(raiz / "meu-projeto")]})
        cat = backend.ArquivosCat("cache", "Cache", "d", [raiz], sub_sel=True,
                                  risco="confira", perfil_aware=True)
        self.assertEqual(cat.risco, "confira")
        ids = {i["id"] for i in cat.detalhes_itens()}
        self.assertIn("brave", ids)
        self.assertNotIn("meu-projeto", ids)
        self.assertGreater(cat.tamanho(), 0)

    def test_protegido_sai_da_limpeza_e_da_desinstalacao(self):
        cache = _spotify_falso(self.base)
        self._gravar({"apps_protegidos": ["flatpak:com.spotify.Client"]})
        cat = backend.FlatpakCacheCat(); cat.caminhos=[str(cache)]
        self.assertEqual(cat._alvos(), [])
        self.assertTrue(cat.detalhes_itens()[0]["protegido"])
        fake = [{"id": "com.spotify.Client", "kind": "app", "name": "Spotify"}]
        with mock.patch.object(backend, "coletar_apps", return_value={"flatpak": fake}):
            r = backend.pre_desinstalar_flatpak("com.spotify.Client")
        self.assertFalse(r["ok"])
        self.assertIn("proteção", r["error"])

    def test_app_aberto_e_pulado(self):
        cache = _spotify_falso(self.base)
        cat = backend.FlatpakCacheCat(); cat.caminhos=[str(cache)]
        with mock.patch.object(backend, "_app_aberto", return_value=True):
            self.assertEqual(cat._alvos(), [])
            self.assertTrue(cat.detalhes_itens()[0]["aberto"])

    def test_pacman_sem_paccache_e_confira(self):
        with mock.patch.object(backend, "tem", return_value=False):
            self.assertEqual(backend.PacmanCat().risco, "confira")
        with mock.patch.object(backend, "tem", return_value=True):
            self.assertEqual(backend.PacmanCat().risco, "seguro")

    def test_alternar_protecao_flatpak_manual_cache(self):
        r = backend.alternar_protecao_app({"kind": "flatpak", "id": "com.spotify.Client", "protect": True})
        self.assertTrue(r["ok"] and r["protected"])
        r = backend.alternar_protecao_app({"kind": "manual", "id": "meu-app.desktop", "protect": True})
        self.assertTrue(r["ok"] and r["protected"])
        r = backend.alternar_protecao_app({"kind": "cache", "id": "brave", "protect": True})
        self.assertTrue(r["ok"] and r["protected"])
        cfg = backend.ler_config()
        self.assertIn("flatpak:com.spotify.Client", cfg["apps_protegidos"])
        self.assertTrue(any(e.endswith("/.cache/brave") for e in cfg["exclusoes"]))

    def test_frontend_honesto_e_proteger(self):
        html = backend.HTML if hasattr(backend, "HTML") else Path(SRC / "armazenamento.py").read_text(encoding="utf-8")
        self.assertNotIn("Nenhum documento ou configuração pessoal", html)
        self.assertNotIn('"cache","thumbs","flatpakcache"', html)
        self.assertIn('data-a="appprotect"', html)
        self.assertIn('data-a="protectitem"', html)
        # cadeado do Proteger: estado, animacao apos salvar e Desinstalar apagado
        self.assertIn("btn-protect", html)
        self.assertIn("lock-shackle", html)
        self.assertIn("animateProtect(el,prot)", html)
        self.assertIn("Protegido por você. Desproteja para desinstalar.", html)
        # abas de Aplicativos grudadas junto da busca ao rolar
        self.assertIn("stickybar apps-sticky", html)
        # tooltip preso (2026-12-31): linha sem title nativo, guarda de scroll/clique
        self.assertNotIn('title="Ver detalhes de', html)
        self.assertIn('aria-label="Ver detalhes de', html)
        self.assertIn("hideNativeTip", html)
        self.assertIn('document.addEventListener("scroll",hideNativeTip', html)
        # sticky sem vao: drybar escondido nao empurra a barra; fundo solido
        self.assertIn("body:has(.drybar:not([hidden])) .apps-sticky{top:38px}", html)
        self.assertIn(".apps-sticky{background:var(--bg)", html)
        self.assertIn("${tabsRow}", html)
        self.assertIn("Perfil — confira", html)
        # traducoes novas depois das listas I18N
        self.assertGreater(html.index('Object.assign(I18N,{"Perfil — confira"'),
                           html.index("const I18N"))


if __name__ == "__main__":
    unittest.main()
