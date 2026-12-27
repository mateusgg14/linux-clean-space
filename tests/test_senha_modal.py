import pathlib, unittest
SRC = pathlib.Path(__file__).resolve().parents[1] / "src" / "armazenamento.py"
class SenhaModalTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls): cls.s = SRC.read_text(encoding="utf-8")
    def test_tela_antes_da_senha(self):
        for trecho in ["function pedirSenha()", "senha-wrap", "senha-tux", "Preciso da sua senha",
                       'data-a="senhacancel"', 'data-a="senhacontinue"', "prefers-reduced-motion"]:
            self.assertIn(trecho, self.s)
    def test_fluxos_root_passam_pela_tela(self):
        self.assertGreaterEqual(self.s.count("await pedirSenha()"), 7)
    def test_traducoes_depois_das_listas(self):
        self.assertGreater(self.s.index('"Preciso da sua senha":"I need your password"'),
                           self.s.index("const I18N_RE_ES="))
        self.assertIn('"Preciso da sua senha":"Necesito tu contraseña"', self.s)
    def test_cancelar_resolve_falso(self):
        self.assertIn('a==="senhacancel"){senhaResponde(false)}', self.s)
if __name__ == "__main__": unittest.main()
