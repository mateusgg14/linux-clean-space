"""Celebracao da lixeira esvaziada: so depois do sucesso real.

Numero grande conta ate o valor liberado (fmt pt-BR), barra drena,
valor pequeno e calmo, zero nao finge festa, reduced-motion estatico.
"""
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
os.environ.setdefault("HOME", tempfile.mkdtemp(prefix="lcs-lixfesta-"))
sys.path.insert(0, str(REPO / "src"))
import armazenamento as backend  # noqa: E402

HTML = backend.HTML


class TestLixeiraFesta(unittest.TestCase):
    def test_componente_e_css_existem(self):
        for trecho in ("function lixFestaHtml", "function lixFestaAnim",
                       ".lixfesta-num", "@keyframes lixDrain",
                       "@keyframes lixSpark", 'svg("trash")'):
            self.assertIn(trecho, HTML)

    def test_so_depois_do_sucesso_e_nunca_em_simulacao(self):
        # chamada dentro do ramo r.ok, protegida por !S.dry
        m = re.search(r"if\(r\.ok\)\{(.+?)\n  \}\n  else modal", HTML, re.S)
        self.assertIsNotNone(m)
        ramo = m.group(1)
        self.assertIn("lixFestaHtml(r.freed||0)", ramo)
        self.assertIn("if(!S.dry)lixFestaAnim(r.freed||0)", ramo)
        # erro nao celebra
        self.assertNotIn("lixFesta", HTML.split("Não foi possível esvaziar")[1][:400])

    def test_zero_nao_finge_festa_e_pequeno_e_calmo(self):
        self.assertIn('if(!freed)return `<div class="mut">Nada foi liberado.</div>`', HTML)
        self.assertIn("const calma=freed<100*1024*1024", HTML)
        self.assertIn("const sparks=calma?", HTML)

    def test_contagem_usa_fmt_e_respeita_reduced_motion(self):
        self.assertIn('matchMedia("(prefers-reduced-motion:reduce)")', HTML)
        self.assertIn("e.textContent=fmt(freed*k)", HTML)
        self.assertIn("else e.textContent=fmt(freed)", HTML)
        # estado final estatico: barra ja nasce no nivel baixo
        self.assertIn(".lixfesta-bar i{display:block;height:100%;width:14%", HTML)
        self.assertIn(".lixfesta-spark{display:none}", HTML)

    def test_sem_confete_sem_emoji_e_i18n(self):
        bloco = HTML.split("function lixFestaHtml")[1].split("async function runEmptyTrash")[0]
        self.assertNotIn("confetti", bloco.lower())
        self.assertNotIn("🗑", bloco)
        for trecho in ('"antes: entupido":"before: clogged"',
                       '"agora: respirando":"now: breathing"',
                       '"antes: entupido":"antes: lleno"',
                       '"Nada foi liberado.":"Nothing was freed."',
                       '"Nada foi liberado.":"No se liberó nada."'):
            self.assertIn(trecho, HTML)

    def test_fechar_sempre_disponivel(self):
        seg = HTML.split("lixFestaHtml(r.freed||0)")[1][:600]
        self.assertIn("closemodal", seg)
        self.assertIn("Fechar", seg)
        self.assertNotIn("disabled", seg)

if __name__ == "__main__":
    unittest.main()
