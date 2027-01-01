"""Regressao: clicar em "Aplicativos instalados" nao abria a aba.

A barrinha de tamanho lia `x.r.size` de `visibleRows`, mas visibleRows sao
as linhas puras (quem embrulha em {r, i} e displayRows). O TypeError dentro
de renderApps abortava a troca de tela: a sidebar marcava Aplicativos e o
conteudo continuava na tela anterior (Verificacao profunda).

Este teste carrega o script embutido no Node com dados de exemplo, simula os
cliques da sidebar (todas as abas, incluindo scan -> apps) e exige que o
conteudo de cada tela apareca. Aplicativos e tela unica (sem Simples/Avancado,
filtros fechados por padrao, selo de filtros ativos); o modo so vale no scan.
"""
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

# Nao importar armazenamento aqui: este arquivo coleta antes de
# test_backend.py, que redireciona HOME antes de importar o backend.
# Importar antes quebraria esse isolamento. Le o script do texto-fonte.
SRC = Path(__file__).resolve().parents[1] / "src" / "armazenamento.py"

STUB = r"""
const PK=(name,app,extra)=>Object.assign({name,display:name,version:'1.0',desc:'desc '+name,
  size:1000000,date:'2026-01-01',app,reason:app?'explicit':'dependency',req:[],protected:false,
  protect_why:'',is_system:false,system_why:'',icon:name,nvia:0,apps_usando:[],orfao:false,
  opcional_sem_uso:false,optfor:[],groups:[],url:''},extra||{});
const DATA={
 '/api/ping':{ok:true,dry:false},
 '/api/config':{dias_sem_uso:30,tema:'escuro',idioma:'pt',segundo_plano:false,
   protegidos_extra:[],exclusoes:[],scan_pastas:[],limites:{}},
 '/api/disks':{disks:[{mount:'/',total:100000000000,used:50000000000,free:50000000000,tipo:'SSD',modelo:'Teste'}]},
 '/api/cats':{cats:[],folders:[]},
 '/api/apps':{
   pacman:[PK('appum',true),PK('appdois',true,{size:500000,req:['outro']}),
           PK('libdep',false,{size:200000,nvia:1,apps_usando:['appum']})],
   flatpak:[{id:'org.exemplo.App',name:'Flat App',kind:'app',version:'2.0',branch:'stable',
             size:3000000,data_size:0,url:'',inst:'user',arch:'x86_64',runtime:'org.freedesktop.Platform',
             used_by:[],extension_of:[]},
            {id:'org.freedesktop.Platform',name:'Runtime',kind:'runtime',version:'24.08',branch:'24.08',
             size:9000000,data_size:0,url:'',inst:'user',arch:'x86_64',runtime:'',
             used_by:['org.exemplo.App'],extension_of:[]}],
   manual:[{id:'manual1',name:'Manual App',path:'/home/teste/manual1',shortcut:'/home/teste/manual1.desktop',
            size:123456,icon:'manual1'}],
   auditoria:{completa:true,revisao:0},home:'/home/teste',
   pacman_total:1700000,flatpak_total:12000000,apps_count:5,apps_total:1500000,
   deps_count:1,deps_total:200000,orfaos_count:0,orfaos_total:0,
   opcionais_count:0,opcionais_total:0,protegidos_count:0},
 '/api/usage':{estado:'done',dados:{},erro:''},
 '/api/history':{n:0,total:0,mes:0,items:[]},
 '/api/trash/list':{items:[],total:0,n:0},
 '/api/scan/status':{state:'idle'},
 '/api/update/check':{ok:true,disponivel:false},
};
globalThis.localStorage={getItem:()=>null,setItem:()=>{},removeItem:()=>{}};
globalThis.sessionStorage=globalThis.localStorage;
globalThis.matchMedia=()=>({matches:false,addEventListener:()=>{}});
globalThis.navigator={language:'pt-BR',userAgent:'node',clipboard:{writeText:async()=>{}}};
globalThis.MutationObserver=class{observe(){} disconnect(){}};
globalThis.requestAnimationFrame=f=>setTimeout(()=>f(Date.now()),0);
const registry={};
function makeEl(name){
  return {name,style:{},dataset:{},children:[],innerHTML:'',textContent:'',value:'',
    hidden:false,disabled:false,tagName:'DIV',scrollTop:0,offsetWidth:100,
    classList:{_s:new Set(),add(c){this._s.add(c)},remove(c){this._s.delete(c)},
      toggle(c,f){f?this._s.add(c):this._s.delete(c)},contains(c){return this._s.has(c)}},
    addEventListener:()=>{},querySelector:()=>makeEl('q'),querySelectorAll:()=>[],
    appendChild:()=>{},remove:()=>{},setAttribute:()=>{},getAttribute:()=>null,
    focus:()=>{},setSelectionRange:()=>{},closest:()=>null};
}
function reg(sel){if(!registry[sel])registry[sel]=makeEl(sel);return registry[sel]}
const listeners={};
globalThis.__listeners=listeners;
globalThis.document={documentElement:makeEl('html'),body:makeEl('body'),head:makeEl('head'),
  getElementById:id=>reg('#'+id),querySelector:sel=>reg(sel),querySelectorAll:()=>[],
  addEventListener:(t,f)=>{(listeners[t]=listeners[t]||[]).push(f)},
  createElement:()=>makeEl('created')};
globalThis.window=globalThis;
globalThis.addEventListener=()=>{};
globalThis.location={search:'?t=x',href:'http://127.0.0.1/'};
globalThis.history={replaceState:()=>{}};
globalThis.fetch=async(url)=>{
  const p=String(url).split('?')[0];
  const d=DATA[p]||{ok:true,state:'idle',items:[],disks:[]};
  return {ok:true,json:async()=>JSON.parse(JSON.stringify(d))};
};
"""

HARNESS = r"""
;(async()=>{
  const sleep=ms=>new Promise(r=>setTimeout(r,ms));
  const falhas=[];
  const check=(nome,cond)=>{console.log((cond?'OK  ':'FALHA ')+nome);if(!cond)falhas.push(nome)};
  await sleep(300);
  check('init carrega apps',!!S.apps&&S.apps.pacman.length===3);
  const click=async(v)=>{
    const el={tagName:'BUTTON',disabled:false,dataset:{a:'view',v},classList:{contains:()=>false}};
    const ev={target:{closest:()=>el}};
    for(const f of (globalThis.__listeners.click||[]))await f(ev);
    await sleep(60);
    return document.querySelector('#app').innerHTML||'';
  };
  let h=await click('scan');
  check('scan abre',S.view==='scan'&&h.includes('Verificação profunda'));
  h=await click('apps');
  check('apps abre depois do scan',S.view==='apps'&&h.includes('Aplicativos instalados')&&h.includes('appum'));
  check('apps tem barrinha de tamanho',h.includes('szbar'));
  check('apps sem alternador Simples/Avancado',!h.includes('modo-sw')&&!h.includes('data-a="setmodo"'));
  check('filtros fechados por padrao',!h.includes('fb-filters')&&!h.includes('Filtros de texto na busca'));
  S.modo='avancado';renderApps();
  h=document.querySelector('#app').innerHTML||'';
  check('modo avancado nao muda Aplicativos',!h.includes('modo-sw')&&!h.includes('adv-list')&&h.includes('appum'));
  S.uf='now';renderApps();
  h=document.querySelector('#app').innerHTML||'';
  check('selo de filtro ativo com limpar visivel',h.includes('filt-badge')&&h.includes('data-a="clearfilters"')&&!h.includes('fb-filters'));
  S.filtersOpen=true;renderApps();
  h=document.querySelector('#app').innerHTML||'';
  check('filtros abrem no clique com resumo',h.includes('fb-filters')&&h.includes('apps-filter-summary')&&h.includes('Filtros de texto na busca'));
  S.uf='all';S.filtersOpen=false;S.modo='simples';renderApps();
  for(const [v,marca] of [['home','Visão geral'],['trash','Lixeira'],['hd','Integridade do disco'],
                          ['phone','Celular (Android)'],['settings','Configurações'],['apps','Aplicativos instalados'],
                          ['scan','Verificação profunda'],['apps','Aplicativos instalados']]){
    h=await click(v);
    check('navega para '+v,S.view===v&&h.includes(marca));
  }
  if(falhas.length){console.log('FALHAS:',falhas.join(', '));process.exit(1)}
  console.log('NAVEGACAO OK');
  process.exit(0);
})().catch(e=>{console.log('ERRO',e&&e.stack||e);process.exit(1)});
"""


class AppsNavegacaoTests(unittest.TestCase):
    def test_navegacao_sidebar_abre_todas_as_abas(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node nao instalado")
        scripts = re.findall(r"<script[^>]*>(.*?)</script>", SRC.read_text(), re.S)
        self.assertTrue(scripts, "nenhum script embutido encontrado")
        with tempfile.TemporaryDirectory() as td:
            arq = Path(td) / "lcs-nav.js"
            arq.write_text(STUB + scripts[-1] + HARNESS)
            r = subprocess.run([node, str(arq)], capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("NAVEGACAO OK", r.stdout)
