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

    def test_checkbox_maior_e_linha_selecionada(self):
        # selecionar bem maior (28px) e linha acesa quando marcada
        self.assertIn(".app-item input.app-chk[type=checkbox]{appearance:none", self.s)
        self.assertIn("width:28px;height:28px", self.s)
        self.assertIn(".app-chk-sp{width:28px;height:28px}", self.s)
        self.assertIn("grid-template-columns:82px minmax(0,1fr) auto", self.s)
        self.assertIn(".list .card.app.app-item.on{", self.s)
        # demais listas com selecao tambem ganham checkbox maior + destaque
        self.assertIn(".frow input[type=checkbox]", self.s)
        self.assertIn("width:24px;height:24px", self.s)
        self.assertIn(":has(>input[type=checkbox]:checked)", self.s)
    def test_detalhe_com_selos_caixa_caminho_e_data_humana(self):
        for m in ["det-chips","det-chip ok","det-chip warn","det-path","det-meta","det-facts",
                  "Vai pra Lixeira \u00b7 d\u00e1 pra restaurar","Pode guardar save do jogo",
                  "detailHtml","Instalado/atualizado"]:
            self.assertIn(m, self.s)
        # blocao antigo nao volta
        self.assertNotIn('extra.join("<br>")', self.s)
        self.assertNotIn("<b>Local:</b>", self.s)
    def test_pilula_selecionados_honesta(self):
        for m in ["actionbar selpill","selpill-info","selpill-sub",
                  "vai pra Lixeira, d\u00e1 pra restaurar",
                  "parte vai pra Lixeira, parte desinstala pelo sistema",
                  "desinstala pelo sistema"]:
            self.assertIn(m, self.s)
    def test_i18n_novas_strings(self):
        for m in ['"Vai pra Lixeira \u00b7 d\u00e1 pra restaurar":"Goes to Trash',
                  '"Pode guardar save do jogo":"May hold the game save"',
                  '"Vai pra Lixeira \u00b7 d\u00e1 pra restaurar":"Va a la Papelera',
                  '"Pode guardar save do jogo":"Puede guardar la partida del juego"',
                  "months ago", "hace "]:
            self.assertIn(m, self.s)

    def test_animacao_item_voa_pra_pilula(self):
        # opcao 2 aprovada: icone do item voa pra pilula, glow + pulinho;
        # bolinha azul so como reserva quando nao ha icone
        for m in [".sel-fly{", ".sel-fly-ic{", "pointer-events:none", "selPillFly",
                  "selFlyIcon", "selPillGlow", "cloneNode(true)",
                  "selpill-count", "@keyframes selBump", "@keyframes selGlow",
                  "prefers-reduced-motion:reduce){.sel-fly,.sel-fly-ic{display:none}",
                  "_selFlyN>=3", "duration:550"]:
            self.assertIn(m, self.s)
        # clique individual captura o icone da linha e voa depois do re-render
        self.assertIn("fly=selFlyIcon(el)", self.s)
        self.assertIn("if(flyFrom)selPillFly(flyFrom,fly)", self.s)
    def test_detalhe_acordeao_um_por_vez(self):
        # abrir outro fecha o anterior; clicar de novo fecha; aba limpa
        self.assertIn("const jaAberto=S.appOpen.has(v);S.appOpen.clear();if(!jaAberto)S.appOpen.add(v)", self.s)
        self.assertIn("if(S.appOpen)S.appOpen.clear();renderApps()", self.s)
        self.assertNotIn("S.appOpen.has(v)?S.appOpen.delete(v):S.appOpen.add(v)", self.s)

    def test_sem_chip_caminho_na_linha_fechada(self):
        # caminho so no detalhe expandido; linha mantem origem/estado
        self.assertNotIn("caminhoChip", self.s)
        self.assertIn("origemPills(r)", self.s)
        # copiar/abrir continuam possiveis na caixinha do detalhe
        self.assertIn('data-a="appcopypath" data-v="${i}">Copiar caminho</button>', self.s)
        self.assertIn('data-a="appopenfolder" data-v="${i}">Abrir pasta</button>', self.s)

if __name__ == "__main__": unittest.main()
