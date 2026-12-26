"""O script embutido precisa CARREGAR, nao so passar na sintaxe.

Regressao: I18N_RE.push(...) antes de `const I18N_RE` lancava ReferenceError
na abertura e a tela ficava travada no splash (node --check nao pega isso).
"""
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import armazenamento as a  # noqa: E402

STUB = """
globalThis.localStorage={getItem:()=>null,setItem:()=>{},removeItem:()=>{}};
globalThis.sessionStorage=globalThis.localStorage;
globalThis.matchMedia=()=>({matches:false,addEventListener:()=>{}});
globalThis.navigator={language:'pt-BR',userAgent:'node'};
const el=()=>({style:{},dataset:{},classList:{add:()=>{},remove:()=>{},toggle:()=>{},contains:()=>false},addEventListener:()=>{},querySelector:()=>null,querySelectorAll:()=>[],appendChild:()=>{},remove:()=>{},setAttribute:()=>{},innerHTML:'',textContent:''});
globalThis.document={documentElement:el(),body:el(),head:el(),getElementById:()=>el(),querySelector:()=>el(),querySelectorAll:()=>[],addEventListener:()=>{},createElement:()=>el()};
globalThis.window=globalThis;
globalThis.addEventListener=()=>{};
globalThis.fetch=()=>Promise.reject(new Error('offline-stub'));
globalThis.location={search:'?t=x',href:'http://127.0.0.1/'};
globalThis.history={replaceState:()=>{}};
"""


class FrontendLoadTests(unittest.TestCase):
    def test_script_embutido_carrega_sem_erro(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node nao instalado")
        scripts = re.findall(r"<script[^>]*>(.*?)</script>", a.HTML, re.S)
        self.assertTrue(scripts, "nenhum script embutido encontrado")
        with tempfile.TemporaryDirectory() as td:
            arq = Path(td) / "lcs-load.js"
            arq.write_text(STUB + scripts[-1])
            r = subprocess.run([node, str(arq)], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
