import pathlib, unittest
SRC = pathlib.Path(__file__).resolve().parent.parent / "src" / "armazenamento.py"
class TestAppsHeader(unittest.TestCase):
    @classmethod
    def setUpClass(cls): cls.s = SRC.read_text()
    def test_cards_e_barra(self):
        for m in ["apps-stats","apps-stat","apps-bar","ab-apps","ab-rest","apps-bar-leg","apps-deps","apps-help","no total","Sistema/deps/runtimes"]:
            self.assertIn(m, self.s)
    def test_sem_recorte_na_tela(self):
        self.assertNotIn('class="tabs-note"', self.s)
        self.assertNotIn("Recorte: aplicativos principais", self.s.split("tabExplain={")[1].split("}")[0])
    def test_manual_no_total(self):
        self.assertIn("manualSum", self.s)
    def test_i18n_depois_das_listas(self):
        self.assertGreater(self.s.index('"no total":"in total"'), self.s.index("Object.assign(I18N,{"))
if __name__ == "__main__": unittest.main()
