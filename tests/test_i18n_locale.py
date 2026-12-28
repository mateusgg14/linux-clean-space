import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import armazenamento as a


class I18nAndSystemLocaleTests(unittest.TestCase):
    def test_idioma_sistema_deteccao(self):
        cases = [
            ({"LC_ALL": "pt_BR.UTF-8"}, "pt"),
            ({"LC_ALL": "", "LC_MESSAGES": "es_AR.UTF-8"}, "es"),
            ({"LC_ALL": "", "LC_MESSAGES": "", "LANG": "en_US.UTF-8"}, "en"),
            ({"LC_ALL": "", "LC_MESSAGES": "", "LANG": "fr_FR.UTF-8"}, "en"),
            ({"LC_ALL": "C.UTF-8", "LC_MESSAGES": "", "LANG": "POSIX"}, "pt"),
        ]
        for env, expected in cases:
            with mock.patch.dict(os.environ, env, clear=False):
                self.assertEqual(a._idioma_sistema(), expected, env)

    def test_ler_config_usa_idioma_sistema_sem_arquivo_e_respeita_salvo(self):
        with tempfile.TemporaryDirectory() as td:
            cfg_path = Path(td) / "config.json"
            with mock.patch.object(a, "CONFIG_PATH", cfg_path), mock.patch.dict(
                os.environ, {"LC_ALL": "en_US.UTF-8", "LC_MESSAGES": "", "LANG": "en_US.UTF-8"}, clear=False
            ):
                self.assertEqual(a.ler_config()["idioma"], "en")
                cfg_path.write_text('{"idioma": "es"}', encoding="utf-8")
                self.assertEqual(a.ler_config()["idioma"], "es")

    def test_categorias_e_modais_traduzidos_en_es(self):
        html = a.HTML
        for c in a.montar_categorias().values():
            self.assertIn(f'"{c.nome}":', html, f"Faltando tradução para nome de categoria: {c.nome}")
            self.assertIn(f'"{c.desc}":', html, f"Faltando tradução para desc de categoria: {c.desc}")
        for key in (
            "Antes de começar, conheça as travas de segurança do aplicativo:",
            "Serão removidos os arquivos selecionados abaixo. Confira a lista antes de continuar.",
            "Limpar selecionados",
            "Simular (não apaga)",
            "Dica: feche navegadores antes de limpar caches. Alguns apps podem demorar mais na próxima abertura.",
        ):
            self.assertGreaterEqual(html.count(f'"{key}":'), 2, f"Faltando EN ou ES para: {key}")
        self.assertNotIn('":", part is deleted for good"', html)
        self.assertNotIn('":", parte se borra del todo"', html)


if __name__ == "__main__":
    unittest.main()
