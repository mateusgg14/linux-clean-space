"""Modal "Itens protegidos": nome amigável + ícone de cada item.

Nunca toca dados reais: HOME temporário antes do import e índice
.desktop/ícones sempre mockados.
"""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
SRC = REPO / "src"
TEST_HOME = Path(tempfile.mkdtemp(prefix="linux-clean-space-prot-"))
if "armazenamento" not in sys.modules:
    os.environ["HOME"] = str(TEST_HOME)
sys.path.insert(0, str(SRC))

import armazenamento as backend  # noqa: E402

DESKTOP = {
    "org.exemplo.Player": ("Player Exemplo", "player-exemplo"),
    "editor-texto": ("Editor de Texto", None),
}
ICONES = {"org.exemplo.Player": "org.exemplo.Player", "editor-texto": "editor-texto"}


def _info(cfg):
    with mock.patch.object(backend, "_indice_desktop", return_value=DESKTOP), \
            mock.patch.object(backend, "_DESKTOP_ICONE", ICONES), \
            mock.patch.object(backend, "_escolher_icone",
                              side_effect=lambda cand: cand[0] if cand else ""):
        return backend.info_protegidos(cfg)


class InfoProtegidosTests(unittest.TestCase):
    def test_flatpak_nome_amigavel_e_icone(self):
        info = _info({"apps_protegidos": ["flatpak:org.exemplo.Player"]})
        self.assertEqual(info["flatpak:org.exemplo.Player"],
                         {"nome": "Player Exemplo", "icon": "org.exemplo.Player"})

    def test_flatpak_sem_desktop_cai_para_ultimo_trecho(self):
        info = _info({"apps_protegidos": ["flatpak:org.desconhecido.App"]})
        self.assertEqual(info["flatpak:org.desconhecido.App"]["nome"], "App")
        self.assertEqual(info["flatpak:org.desconhecido.App"]["icon"],
                         "org.desconhecido.App")

    def test_pacote_com_desktop_e_sem_desktop(self):
        info = _info({"apps_protegidos": ["pacman:editor-texto"],
                      "protegidos_extra": ["pacote-sem-icone"]})
        self.assertEqual(info["pacman:editor-texto"],
                         {"nome": "Editor de Texto", "icon": "editor-texto"})
        self.assertEqual(info["pacman:pacote-sem-icone"]["nome"], "pacote-sem-icone")

    def test_exclusao_cache_e_pasta(self):
        cache = str(backend.HOME / ".cache" / "spotify")
        pasta = str(backend.HOME / "Documentos" / "Importante")
        info = _info({"exclusoes": [cache, pasta]})
        self.assertEqual(info[cache]["nome"], "Spotify")
        self.assertTrue(info[cache]["pasta"])
        self.assertEqual(info[pasta], {"nome": "Importante", "icon": "", "pasta": True})

    def test_config_publica_inclui_info_sem_mudar_listas(self):
        cfg = {"apps_protegidos": ["flatpak:org.exemplo.Player"],
               "protegidos_extra": [], "exclusoes": []}
        with mock.patch.object(backend, "_indice_desktop", return_value=DESKTOP), \
                mock.patch.object(backend, "_DESKTOP_ICONE", ICONES), \
                mock.patch.object(backend, "_escolher_icone",
                                  side_effect=lambda cand: cand[0] if cand else ""):
            pub = backend.config_publica(cfg)
        self.assertEqual(pub["apps_protegidos"], cfg["apps_protegidos"])
        self.assertEqual(pub["protegidos_info"]["flatpak:org.exemplo.Player"]["nome"],
                         "Player Exemplo")
        self.assertNotIn("protegidos_info", cfg)  # não vaza p/ o arquivo de config


class ModalProtegidosFrontendTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.src = (SRC / "armazenamento.py").read_text(encoding="utf-8")

    def test_modal_usa_info_icone_e_subtitulo(self):
        self.assertIn("S.cfg.protegidos_info", self.src)
        self.assertIn('appIc({rotulo:nome,icon:inf.icon})', self.src)
        self.assertIn('class="hn-sub"', self.src)
        self.assertIn('svg("folder")', self.src)

    def test_icone_quebrado_cai_para_letra(self):
        self.assertIn('onerror="this.remove()"', self.src)


if __name__ == "__main__":
    unittest.main()
