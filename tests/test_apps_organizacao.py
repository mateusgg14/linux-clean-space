import pathlib, unittest
SRC = pathlib.Path(__file__).resolve().parent.parent / "src" / "armazenamento.py"
class TestAppsOrganizacao(unittest.TestCase):
    @classmethod
    def setUpClass(cls): cls.s = SRC.read_text()
    def test_itens(self):
        for m in ["apps-tabs-row","semreg-chip","Buscar aplicativo...","fb-hint","meta-cols","mc-orig","mc-info","szbar","Agrupar por origem","ogroup","apps-empty","Tente outro termo"]:
            self.assertIn(m, self.s)
    def test_sem_sistema_titulo_e_placeholder_antigo(self):
        self.assertNotIn("<span>Sistema</span><i>›</i>Aplicativos instalados", self.s)
        self.assertNotIn('placeholder="${av?"Buscar ou filtrar', self.s)
    def test_desinstalar_desabilitado_e_linha_clicavel(self):
        self.assertIn('data-a="noop" disabled', self.s)
        self.assertIn('<article class="card app app-item', self.s)
        # linha clicavel sem title nativo (tooltip preso no WebKit): aria-label
        self.assertIn('data-a="appexpand" data-v="${esc(r.id)}" aria-label="Ver detalhes', self.s)
        self.assertNotIn('title="Ver detalhes de', self.s)
    def test_i18n_depois_das_listas(self):
        self.assertGreater(self.s.index('"Buscar aplicativo...":"Search app..."'), self.s.index("Object.assign(I18N,{"))
if __name__ == "__main__": unittest.main()
