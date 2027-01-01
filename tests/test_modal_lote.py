"""Modal de lote tao detalhado quanto o individual (padrao Shelly).

Renderiza as funcoes JS reais extraidas da fonte com stubs em Node.
Nada real e tocado: so strings de HTML.
"""
import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
FONTE = (REPO / "src" / "armazenamento.py").read_text(encoding="utf-8")


def extrai(nome):
    i = FONTE.index("function " + nome + "(")
    if FONTE.startswith("async ", i - 6):
        i -= 6
    j = FONTE.index("{", i)
    prof = 0
    for k in range(j, len(FONTE)):
        if FONTE[k] == "{":
            prof += 1
        elif FONTE[k] == "}":
            prof -= 1
            if prof == 0:
                return FONTE[i:k + 1]
    raise AssertionError(nome)


def renderiza(cenario_js):
    funcoes = "\n".join(extrai(n) for n in
                        ("ficaVazioTexto", "unIcon", "unHead", "unList",
                         "unOptCard", "bulkUninstallModal"))
    harness = """
const esc=s=>String(s==null?"":s).replace(/&/g,"&amp;").replace(/</g,"&lt;");
const num=n=>String(n), fmt=n=>String(n)+" B", prettyPath=p=>String(p||"");
const svg=()=>"";
let out=""; const modal=h=>{out=h};
const api=async()=>({ok:false});
let S={};
""" + funcoes + "\n" + cenario_js + "\nconsole.log(out);\n"
    r = subprocess.run(["node", "-e", harness], capture_output=True,
                       text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    return r.stdout


GTFO = """
S={appSel:new Map([["gamerunner:/p/3681176586",
  {kind:"gamerunner",prefixo:true,id:"/p/3681176586",title:"GTFO",
   size:398,source:"Steam · Prefixo órfão",icon:"gtfo"}]]),
 bulkJogoInfo:{"/p/3681176586":{size:398,dados_size:398,
   jogo:{status:"desinstalado",saves_extra:[]}}},
 bulkRemoveDados:true,bulkRemoveGame:false};
await bulkUninstallModal();
"""

MISTO = """
function cenario(remJogo){
  S={appSel:new Map([
    ["gamerunner:/p/1",{kind:"gamerunner",prefixo:true,id:"/p/1",
      title:"Instalado",size:100,source:"Steam · Prefixo",icon:"a"}],
    ["gamerunner:/p/2",{kind:"gamerunner",prefixo:true,id:"/p/2",
      title:"Sumido",size:50,source:"Steam · Prefixo órfão",icon:"b"}],
    ["pacman:app",{kind:"pacman",id:"app",title:"AppSistema",size:10,
      source:"pacman"}]]),
   bulkJogoInfo:{
     "/p/1":{size:100,dados_size:100,jogo:{status:"instalado",
       pode_remover:true,nome:"Instalado",size:900,path:"/jogos/Instalado",
       acao:"lixeira",saves_extra:[]}},
     "/p/2":{size:50,dados_size:50,jogo:{status:"desinstalado",
       saves_extra:[]}}},
   bulkRemoveDados:true,bulkRemoveGame:remJogo,bulkRemData:false};
  return bulkUninstallModal();
}
await cenario(false); const semJogo=out; out="";
await cenario(true);
console.log("===SEM===\\n"+semJogo+"\\n===COM===\\n"+out);
"""


@unittest.skipUnless(shutil.which("node"), "node ausente")
class TestModalLote(unittest.TestCase):
    def test_um_desinstalado_igual_detalhado(self):
        html = renderiza("(async()=>{" + GTFO + "})()")
        for trecho in ('class="un-head"', "GTFO", "revisar antes de remover",
                       'class="un-sum"', "espaço liberado na opção escolhida",
                       'class="un-rec"', "Só sai o que estiver marcado abaixo",
                       "Incluir os jogos instalados",
                       "Incluir os dados dos jogos (prefixos/saves)",
                       "O jogo já está desinstalado; restou só o prefixo/save.",
                       "Sai junto", "Fica no sistema",
                       "Nada fica: o jogo já estava desinstalado e os dados saem.",
                       "Lixeira", "Atenção:",
                       "Remover selecionados · 398 B"):
            self.assertIn(trecho, html)
        # card do jogo desabilitado (nada para apagar), dados marcado
        self.assertIn('data-a="appbulkjogo"  disabled', html)
        self.assertIn('data-a="appbulkdados" checked', html)
        self.assertNotIn("Nada fica: jogo e dados saem.", html)

    def test_misto_totais_e_fica(self):
        html = renderiza("(async()=>{" + MISTO + "})()")
        sem, com = html.split("===COM===")
        # sem marcar jogo: total 100+50+10; jogo fica listado
        self.assertIn("Remover selecionados · 160 B", sem)
        self.assertIn("Instalado (jogo instalado)", sem)
        self.assertIn("Continua instalado", sem)
        self.assertIn("AppSistema", sem)  # nao-prefixo nao quebra
        self.assertIn("Incluir dados, caches e runners dos aplicativos", sem)
        self.assertIn("Sumido: jogo já desinstalado", sem)
        # marcando jogo: +900 e sai junto
        self.assertIn("Remover selecionados · 1060 B", com)
        self.assertIn("/jogos/Instalado", com)

    def test_fica_vazio_por_status(self):
        casos = {
            "desinstalado": ("{desinstalado:true,remDados:true}",
                             "o jogo já estava desinstalado"),
            "instalado_e_dados": ("{remJogo:true,remDados:true}",
                                  "Nada fica: jogo e dados saem."),
            "nao_confirmado": ("{naoConfirmado:true,remDados:true}",
                               "jogo não foi confirmado"),
            "plural": ("{plural:true,desinstalado:true,remDados:true}",
                       "os jogos já estavam desinstalados"),
        }
        for nome, (arg, esperado) in casos.items():
            with self.subTest(nome):
                html = renderiza(
                    "console.log(ficaVazioTexto(%s));out='';" % arg)
                self.assertIn(esperado, html)

    def test_fonte_sem_selecionar_todos_e_i18n(self):
        for trecho in ("Nada fica: o jogo já estava desinstalado e os dados saem.",
                       "Nothing stays: the game was already uninstalled",
                       "No queda nada: el juego ya estaba desinstalado"):
            self.assertIn(trecho, FONTE)


if __name__ == "__main__":
    unittest.main()
