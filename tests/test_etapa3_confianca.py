"""Etapa 3 (confiança): desfazer limpeza, esvaziar reforçado, isolamento
com prévia/backup, duplicados lado a lado, confirmação dupla só no perigoso.

Nunca toca dados reais: HOME, histórico e lixeira são temporários e
_trash_bases é limitado à lixeira falsa do teste.
"""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
SRC = REPO / "src"
TEST_HOME = Path(tempfile.mkdtemp(prefix="linux-clean-space-etapa3-"))
if "armazenamento" not in sys.modules:
    os.environ["HOME"] = str(TEST_HOME)
sys.path.insert(0, str(SRC))

import armazenamento as backend  # noqa: E402


class Etapa3Tests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="lcs-etapa3-")
        self.base = Path(self.tmp.name)
        self.home = self.base / "home"
        (self.home / ".local/share/Trash/files").mkdir(parents=True)
        (self.home / ".local/share/Trash/info").mkdir(parents=True)
        self.trash_base = self.home / ".local/share/Trash"
        self.patches = [
            mock.patch.object(backend, "HOME", self.home),
            mock.patch.object(backend, "HIST_LIMP", self.base / "limpezas.json"),
            mock.patch.object(backend, "TRASH_HIST", self.base / "lixeira.json"),
            mock.patch.object(backend, "_trash_bases",
                              lambda existentes=True: [self.trash_base]),
            mock.patch.object(backend, "DRY", False),
            mock.patch.object(backend, "_app_aberto", return_value=False),
        ]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def _arquivo(self, rel="origem/cache.bin", conteudo=b"x" * 8192):
        p = self.base / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(conteudo)
        return p

    def _limpeza_com_item(self):
        origem = self._arquivo()
        dest, inf, tam = backend.mover_limpeza_para_lixeira(str(origem))
        entrada = backend.registrar_limpeza(
            "limpeza", "Cache falso (para a lixeira)", tam,
            itens=[{"id": backend._trash_id(inf), "orig": str(origem),
                    "trash": str(dest), "size": tam}])
        return origem, dest, entrada

    # ---- desfazer esta limpeza ----
    def test_desfazer_limpeza_restaura_e_marca(self):
        origem, dest, entrada = self._limpeza_com_item()
        self.assertFalse(origem.exists())
        resumo = backend.resumo_historico()
        item = resumo["items"][0]
        self.assertTrue(item["desfazivel"])
        self.assertEqual(item["ainda_lixeira"], 1)
        self.assertNotIn("itens", item)  # caminhos não vão para a tela
        r = backend.desfazer_limpeza(entrada["id"])
        self.assertTrue(r["ok"] and r["desfeita"])
        self.assertEqual(r["restaurados"], 1)
        self.assertTrue(origem.exists())
        self.assertFalse(dest.exists())
        self.assertFalse(backend.resumo_historico()["items"][0]["desfazivel"])
        with self.assertRaises(RuntimeError):
            backend.desfazer_limpeza(entrada["id"])

    def test_desfazer_com_local_ocupado_mantem_na_lixeira(self):
        origem, dest, entrada = self._limpeza_com_item()
        origem.write_bytes(b"novo" * 100)  # algo novo ocupou o lugar
        r = backend.desfazer_limpeza(entrada["id"])
        self.assertEqual(r["restaurados"], 0)
        self.assertEqual(r["restantes"], 1)
        self.assertTrue(r["falhas"])
        self.assertTrue(dest.exists())  # continua na lixeira, nada se perdeu
        self.assertTrue(backend.resumo_historico()["items"][0]["desfazivel"])

    def test_historico_antigo_sem_itens_continua_valido(self):
        import time
        backend._gravar_json(backend.HIST_LIMP, [
            {"t": int(time.time()), "tipo": "limpeza", "nome": "antiga",
             "freed": 1234, "b": "boot-velho"}])
        resumo = backend.resumo_historico()
        self.assertEqual(resumo["n"], 1)
        self.assertFalse(resumo["items"][0]["desfazivel"])
        with self.assertRaises(RuntimeError):
            backend.desfazer_limpeza("nao-existe")

    def test_categoria_guarda_itens_para_desfazer(self):
        cache = self.base / "cacheapp"
        (cache / "app1").mkdir(parents=True)
        (cache / "app1" / "a.bin").write_bytes(b"y" * 8192)
        cat = backend.ArquivosCat("cache", "Cache", "d", [cache], sub_sel=True,
                                  risco="confira", perfil_aware=True)
        liberado = cat.limpar()
        self.assertGreater(liberado, 0)
        self.assertTrue(cat.ultimos_itens_lixeira)
        entrada = backend.registrar_limpeza("limpeza", "Cache", liberado,
                                            itens=cat.ultimos_itens_lixeira)
        r = backend.desfazer_limpeza(entrada["id"])
        self.assertGreaterEqual(r["restaurados"], 1)
        self.assertTrue((cache / "app1" / "a.bin").exists())

    # ---- esvaziar reforçado ----
    def test_esvaziar_tudo_exige_confirmacao_reforcada(self):
        origem, dest, _e = self._limpeza_com_item()
        with self.assertRaises(RuntimeError):
            backend.esvaziar_lixeira()
        with self.assertRaises(RuntimeError):
            backend.esvaziar_lixeira(confirmacao="sim")
        self.assertTrue(dest.exists())  # nada foi apagado sem a confirmação
        r = backend.esvaziar_lixeira(confirmacao="ESVAZIAR")
        self.assertGreater(r["freed"], 0)
        self.assertFalse(dest.exists())

    def test_esvaziar_selecionados_nao_exige_digitacao(self):
        _origem, dest, _e = self._limpeza_com_item()
        iid = backend.lixeira_entradas()[0]["id"]
        r = backend.esvaziar_lixeira(ids=[iid])
        self.assertGreater(r["freed"], 0)
        self.assertFalse(dest.exists())

    # ---- isolamento: prévia + backup obrigatório ----
    def test_iso_sem_backup_nao_inicia(self):
        disco = [{"dev": "/dev/sdx", "nome": "sdx", "tipo": "HD", "size": 1,
                  "modelo": "", "tran": ""}]
        parte = [{"dev": "/dev/sdx1", "nome": "sdx1", "size": 1, "label": "Dados",
                  "mounts": ["/mnt/dados"], "pastas": ["Fotos"], "livre": 10,
                  "bloqueada": False, "motivo": ""}]
        with mock.patch.object(backend, "hd_listar", return_value=disco), \
             mock.patch.object(backend, "hd_particoes", return_value=parte), \
             mock.patch.object(backend, "tem", return_value=True), \
             mock.patch.object(backend, "DRY", True):
            r = backend.iso_iniciar("/dev/sdx1", "sdx1")
            self.assertFalse(r["ok"])
            self.assertIn("backup", r["error"])
            r = backend.iso_iniciar("/dev/sdx1", "sdx1", backup_ok=True)
            self.assertTrue(r["ok"])

    def test_hd_particoes_traz_previa_pastas_e_livre(self):
        montagem = self.base / "mnt"
        (montagem / "Fotos").mkdir(parents=True)
        (montagem / "Jogos").mkdir()
        (montagem / ".oculta").mkdir()
        lsblk = json.dumps({"blockdevices": [{"children": [
            {"name": "sdx1", "path": "/dev/sdx1", "size": 123456, "fstype": "ext4",
             "parttype": "", "label": "Dados", "type": "part",
             "mountpoints": [str(montagem)], "uuid": "u1"}]}]})
        with mock.patch.object(backend, "hd_listar",
                               return_value=[{"dev": "/dev/sdx"}]), \
             mock.patch.object(backend, "run", return_value=lsblk):
            partes = backend.hd_particoes("/dev/sdx")
        self.assertEqual(len(partes), 1)
        p = partes[0]
        self.assertEqual(p["label"], "Dados")
        self.assertEqual(p["size"], 123456)
        self.assertEqual(p["mounts"], [str(montagem)])
        self.assertEqual(p["pastas"], ["Fotos", "Jogos"])
        self.assertIsNotNone(p["livre"])

    # ---- duplicados: dados lado a lado ----
    def test_duplicados_trazem_pasta_e_nome(self):
        a = self._arquivo("pasta-a/filme.mkv")
        b = self._arquivo("pasta-b/filme.mkv")

        class Ctx:
            tipos = {}
            lixo = []
            lixo_fraco = []
            big = []
            old = []
            por_tipo = {}
            files = dirs = bytes = erros = 0
            dup_min = big_min = old_min = 10 << 20
            old_dias = 30
            dup_truncated = False

        cfg = {"key": "home", "label": "Casa", "raiz": str(self.base)}
        dados = backend._montar_resultado(cfg, Ctx(), {}, [(8192, [str(a), str(b)])], 1.0)
        arqs = dados["dups"]["grupos"][0]["arqs"]
        self.assertEqual({x["pasta"] for x in arqs},
                         {str(self.base / "pasta-a"), str(self.base / "pasta-b")})
        self.assertTrue(all(x["nome"] == "filme.mkv" for x in arqs))

    # ---- frontend ----
    def test_frontend_etapa3_e_sem_mover_jogo(self):
        html = backend.HTML
        # mover jogo foi cancelado pelo Mateus: não existe botão nem recurso
        self.assertNotIn("Mover pro outro disco", html)
        self.assertNotIn("mover jogo", html.lower())
        # lixeira reforçada: listas + digitar + segurar
        for trecho in ("Maiores itens", "Mais recentes", "Parecem perfil de app",
                       "Digite ESVAZIAR para liberar o botão",
                       "Segure para esvaziar tudo", 'id="holdempty"',
                       'confirm:"ESVAZIAR"'):
            self.assertIn(trecho, html)
        # desfazer no histórico
        self.assertIn('data-a="histundo"', html)
        self.assertIn("Desfazer esta limpeza", html)
        self.assertIn("/api/history/undo", html)
        # isolamento: prévia + backup obrigatório
        for trecho in ("Prévia da partição", "Pastas principais",
                       'data-a="isobackup"', "backup:!!o.backup"):
            self.assertIn(trecho, html)
        # duplicados lado a lado
        for trecho in ("dup-grid", "Comparar cópias lado a lado",
                       "Cópia que fica", "Vai para a lixeira"):
            self.assertIn(trecho, html)
        # confirmação dupla só no perfil
        self.assertIn('data-a="cmperfilack"', html)
        # traduções novas depois das listas I18N
        self.assertGreater(html.index('Object.assign(I18N,{"Desfazer esta limpeza"'),
                           html.index("const I18N"))


if __name__ == "__main__":
    unittest.main()
