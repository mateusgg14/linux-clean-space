#!/usr/bin/env python3
"""
Linux Clean Space para Linux — estilo "Configurações > Armazenamento" do Windows.

Abre uma janela nativa PyWebView/WebKitGTK (servidor local, só nesta máquina) com:
  • uso dos discos, com barra dividida por tipo
  • arquivos temporários/cache que podem ser limpos com segurança
  • suas pastas (Documentos, Downloads...) — só leitura
  • lista de aplicativos instalados (pacman + Flatpak) com nome, ícone, versão, tamanho e último uso
  • verificação profunda: pastas, arquivos grandes/antigos, tipos e duplicados, com tempo estimado
  • integridade do disco: SMART + leitura de blocos, com recomendação e isolamento de blocos defeituosos
  • histórico de limpezas e snapshots do btrfs (Snapper)
  • configurações: limite de "sem uso"

NUNCA apaga arquivos do sistema, documentos ou configurações. Desinstalar um app
só acontece depois de você confirmar numa janelinha, e pacotes essenciais do
sistema (kernel, systemd, pacman, drivers NVIDIA, Plasma...) ficam protegidos.

Uso:
  python3 src/main.py                     # abre a janela nativa (PyWebView/GTK)
  python3 src/main.py --dry-run           # limpar só simula
  python3 src/main.py --instalar          # cria o atalho no menu de aplicativos
  python3 src/main.py --desinstalar       # remove o atalho e a cópia instalada
  python3 src/main.py --no-browser        # só imprime o endereço local
  python3 src/main.py --keep-alive        # não fecha sozinho ao fechar a janela
  python3 src/main.py --versao            # mostra a versão e sai
"""
import argparse
import fcntl
import glob
import hashlib
import heapq
import hmac
import json
import errno
import os
import re
import secrets
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
import webbrowser
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote_to_bytes, urlparse

HOME = Path.home()
UID = os.getuid()
ENV = dict(os.environ, LC_ALL="C", LANG="C")
TOKEN = secrets.token_urlsafe(16)
PORT = 0
DRY = False
KEEP_ALIVE = False
LAST_PING = [0.0]
CLEAN_LOCK = threading.Lock()


def _token_igual(recebido):
    """Compara o token em tempo constante, sem quebrar com cabeçalho não-ASCII."""
    try:
        return hmac.compare_digest(str(recebido), TOKEN)
    except (TypeError, UnicodeEncodeError):
        return False


# ======================================================================
# utilidades
# ======================================================================
def run(cmd, timeout=60):
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, env=ENV)
        return r.stdout + r.stderr
    except (OSError, subprocess.TimeoutExpired):
        return ""


def tem(cmd):
    return shutil.which(cmd) is not None


def to_bytes(valor, unidade):
    mult = {"B": 1, "K": 1024, "M": 1024**2, "G": 1024**3, "T": 1024**4}
    return int(float(valor.replace(",", ".")) * mult[unidade[0].upper()])


def arquivos(raiz, excl=(), idade=0, so_meus=False):
    """Gera (caminho, bytes em disco) dos arquivos elegíveis. Não segue symlinks."""
    corte = time.time() - idade * 86400
    vistos = set()
    for d, dirs, files in os.walk(raiz, followlinks=False):
        dirs[:] = [x for x in dirs if os.path.join(d, x) not in excl]
        links = [x for x in dirs if os.path.islink(os.path.join(d, x))]
        for f in files + links:
            p = os.path.join(d, f)
            try:
                st = os.lstat(p)
            except OSError:
                continue
            if stat.S_ISSOCK(st.st_mode) or stat.S_ISFIFO(st.st_mode):
                continue
            if so_meus and st.st_uid != UID:
                continue
            if idade and st.st_mtime > corte:
                continue
            if st.st_nlink > 1:
                chave = (st.st_dev, st.st_ino)
                if chave in vistos:
                    continue
                vistos.add(chave)
            yield p, st.st_blocks * 512


def tamanho_dir(raiz):
    return sum(s for _, s in arquivos(raiz)) if os.path.isdir(raiz) else 0


def como_root(cmd):
    """Roda um comando como root usando o diálogo gráfico de senha (polkit)."""
    if not tem("pkexec"):
        raise RuntimeError("pkexec não encontrado (instale o pacote polkit)")
    r = subprocess.run(["pkexec"] + cmd, capture_output=True, text=True, env=ENV)
    if r.returncode in (126, 127):
        raise RuntimeError("Autorização cancelada ou negada")
    if r.returncode != 0:
        raise RuntimeError((r.stderr or r.stdout or "o comando falhou").strip()[-300:])
    return r.stdout


def _touch_cancel(caminho):
    """Cria o arquivo-sinal de cancelamento numa pasta privada (0700)."""
    p = Path(caminho)
    try:
        p.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(p.parent, 0o700)
        p.touch()
    except OSError:
        pass


def _garantir_dir_privado(p):
    """Cria uma pasta de dados e garante que só o dono possa entrar."""
    p = Path(p)
    p.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        os.chmod(p, 0o700)
    except OSError:
        pass
    return p


def _fmt_bytes(n):
    try:
        n = max(0, int(n))
    except (TypeError, ValueError):
        return "0 B"
    for u in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or u == "TB":
            return (f"{n:.0f} {u}" if u == "B" else f"{n:.1f} {u}")
        n /= 1024
    return f"{n:.1f} TB"


def _livre_em(path):
    try:
        return shutil.disk_usage(str(path)).free
    except OSError:
        return None


def _montagem_de(path):
    """Ponto de montagem real (o mais longo) que contém o caminho."""
    try:
        alvo = os.path.realpath(str(path))
    except OSError:
        return "/"
    melhor = "/"
    try:
        for ln in open("/proc/mounts"):
            p = ln.split()
            if len(p) < 2:
                continue
            m = p[1].replace("\\040", " ")
            if m != "/" and (alvo == m or alvo.startswith(m.rstrip("/") + "/")) and len(m) > len(melhor):
                melhor = m
    except OSError:
        pass
    return melhor


# ======================================================================
# categorias de limpeza (somente lixo regenerável)
# ======================================================================
class Cat:
    root = False
    icon = "folder"
    risco = "seguro"  # "seguro" = o PC recria sozinho; "confira" = revisar antes

    def referencia(self):
        # caminho usado para descobrir em qual disco esta categoria mora
        return "/"

    def __init__(self, key, nome, desc):
        self.key, self.nome, self.desc = key, nome, desc

    def tamanho(self):
        raise NotImplementedError

    def limpar(self):
        raise NotImplementedError

    def detalhes(self):
        return []

    def prever(self):
        itens = [{"nome": n, "size": t} for n, t in self.detalhes()]
        return {"items": itens, "mais": 0}


class ArquivosCat(Cat):
    def __init__(self, key, nome, desc, caminhos, icon="folder", excl=(), idade=0, so_meus=False):
        super().__init__(key, nome, desc)
        self.icon = icon
        self.caminhos = [str(p) for p in caminhos]
        self.excl = tuple(str(p) for p in excl)
        self.idade, self.so_meus = idade, so_meus
        # trava de segurança: nunca aceitar raiz, home ou caminhos rasos
        for p in self.caminhos:
            rp = Path(p).resolve()
            if rp == Path("/tmp") and self.so_meus and self.idade >= 1:
                continue  # único caminho raso permitido: só seus arquivos, com idade mínima
            if rp == Path("/") or rp == HOME or len(rp.parts) < 3:
                raise ValueError(f"caminho perigoso recusado: {p}")

    def referencia(self):
        return self.caminhos[0] if self.caminhos else str(HOME)

    def _it(self):
        for raiz in self.caminhos:
            if os.path.isdir(raiz):
                yield raiz, arquivos(raiz, self.excl, self.idade, self.so_meus)

    def tamanho(self):
        return sum(s for _, it in self._it() for _, s in it)

    def limpar(self):
        liberado = 0
        for raiz, it in self._it():
            for p, s in list(it):
                if not DRY:
                    try:
                        os.unlink(p)
                    except PermissionError:
                        if not _unlink_liberando(p):
                            continue
                    except OSError:
                        continue
                liberado += s
            if not DRY:
                for d, _, _ in os.walk(raiz, topdown=False):
                    if d == raiz or any(d == e or d.startswith(e + os.sep) for e in self.excl):
                        continue
                    try:
                        os.rmdir(d)
                    except OSError:
                        pass
        return liberado

    def detalhes(self):
        saida = []
        base = self.caminhos[0] if self.caminhos else None
        if not base or not os.path.isdir(base):
            return saida
        try:
            for e in os.scandir(base):
                if e.is_dir(follow_symlinks=False) and e.path not in self.excl:
                    saida.append((e.name, sum(s for _, s in arquivos(e.path, self.excl, self.idade, self.so_meus))))
        except OSError:
            pass
        return sorted(saida, key=lambda x: -x[1])[:12]

    def prever(self, limite=25):
        grandes, total = [], 0
        for _raiz, it in self._it():
            for p, t in it:
                total += 1
                if len(grandes) < limite:
                    heapq.heappush(grandes, (t, p))
                elif t > grandes[0][0]:
                    heapq.heapreplace(grandes, (t, p))
        casa = str(HOME)
        itens = [{"nome": ("~" + p[len(casa):]) if p.startswith(casa + "/") else p, "size": t}
                 for t, p in sorted(grandes, reverse=True)]
        return {"items": itens, "mais": max(0, total - len(itens))}


class FlatpakCacheCat(ArquivosCat):
    def __init__(self):
        caches = [p for p in glob.glob(str(HOME / ".var/app/*/cache")) if os.path.isdir(p)]
        Cat.__init__(self, "flatpakcache", "Cache dos apps Flatpak", "Cache dos apps Flatpak; eles recriam sozinhos")
        self.icon = "package"
        self.caminhos, self.excl, self.idade, self.so_meus = caches, (), 0, False

    def detalhes(self):
        saida = [(Path(p).parent.name, tamanho_dir(p)) for p in self.caminhos]
        return sorted(saida, key=lambda x: -x[1])[:12]


class PacmanCat(Cat):
    root = True
    icon = "package"

    def __init__(self):
        super().__init__("pacman", "Cache de pacotes (pacman)",
                         "Versões antigas de pacotes baixados; mantém as 2 mais recentes")

    def tamanho(self):
        if tem("paccache"):
            out = run(["paccache", "-dk2"]) + run(["paccache", "-duk0"])
            return sum(to_bytes(v, u) for v, u in re.findall(r"disk space saved: ([\d.,]+) (\w+)", out))
        return tamanho_dir("/var/cache/pacman/pkg")

    def limpar(self):
        antes = self.tamanho()
        if DRY:
            return antes
        if tem("paccache"):
            como_root(["paccache", "-rk2"])
            como_root(["paccache", "-ruk0"])
        else:
            como_root(["pacman", "-Sc", "--noconfirm"])
        return max(0, antes - self.tamanho())

    def prever(self):
        itens, vistos = [], set()
        try:
            if tem("paccache"):
                saida = run(["paccache", "-dvk2"]) + "\n" + run(["paccache", "-dvuk0"])
                for m in re.findall(r"(/var/cache/pacman/pkg/\S+\.pkg\.tar\.\S+)", saida):
                    if m in vistos or m.endswith(".sig"):
                        continue
                    vistos.add(m)
                    try:
                        itens.append({"nome": os.path.basename(m), "size": os.stat(m).st_size})
                    except OSError:
                        pass
        except Exception:  # noqa: BLE001
            itens = []
        itens.sort(key=lambda x: -x["size"])
        mais = max(0, len(itens) - 25)
        r = {"items": itens[:25], "mais": mais}
        if not itens:
            r["nota"] = "Versões antigas de pacotes já baixados; as 2 mais recentes de cada um ficam guardadas."
        return r


class JournalCat(Cat):
    root = True
    icon = "file"
    LIMITE = 200 * 1024**2

    def __init__(self):
        super().__init__("journal", "Logs do sistema (journal)", "Logs antigos; mantém até 200 MB")

    def _uso(self):
        m = re.search(r"take up ([\d.,]+)\s*([KMGT])", run(["journalctl", "--disk-usage"]))
        return to_bytes(m.group(1), m.group(2)) if m else 0

    def tamanho(self):
        return max(0, self._uso() - self.LIMITE)

    def limpar(self):
        antes = self.tamanho()
        if not DRY:
            como_root(["journalctl", "--vacuum-size=200M"])
        return antes

    def prever(self):
        return {"items": [], "mais": 0,
                "nota": "Os logs mais antigos são removidos até sobrar no máximo 200 MB. Nada de arquivo seu."}


class FlatpakUnusedCat(Cat):
    icon = "package"
    risco = "confira"

    def __init__(self):
        super().__init__("flatpakunused", "Runtimes Flatpak sem uso", "Runtimes que nenhum app usa mais")

    def tamanho(self):
        return None

    def limpar(self):
        if not DRY:
            r = subprocess.run(["flatpak", "uninstall", "--unused", "-y", "--noninteractive"],
                               capture_output=True, text=True, env=ENV)
            if r.returncode != 0:
                raise RuntimeError((r.stderr or "falhou").strip()[-300:])
        return 0

    def prever(self):
        return {"items": [], "mais": 0,
                "nota": "O Flatpak decide na hora quais runtimes nenhum app usa mais. Você vê a lista em Aplicativos › Flatpak."}


class OrfaosCat(Cat):
    """Dependências que nenhum pacote pede mais. Remove só o que o próprio pacman marca como órfão."""
    root = True
    risco = "confira"
    icon = "package"

    def __init__(self):
        super().__init__("orfaos", "Pacotes órfãos",
                         "Dependências que nenhum programa usa mais; confira a lista em detalhes antes")
        self._cache = (0.0, {}, [])

    def _nomes(self):
        return [n for n in run(["pacman", "-Qdtq"]).split() if re.fullmatch(r"[A-Za-z0-9@._+-]+", n)]

    def _dados(self):
        """(nome -> tamanho, lista de nomes) em uma única chamada ao pacman, com cache curto."""
        if time.time() - self._cache[0] < 60:
            return self._cache[1], self._cache[2]
        nomes = self._nomes()
        tam = {}
        if nomes:
            # pacman -Qi aceita vários pacotes; em lotes para não estourar o limite de argumentos
            for i in range(0, len(nomes), 200):
                out = run(["pacman", "-Qi"] + nomes[i:i + 200], 120)
                for bloco in out.split("\n\n"):
                    m_nome = re.search(r"^Name\s*:\s*(\S+)", bloco, re.M)
                    m_tam = re.search(r"^Installed Size\s*:\s*([\d.,]+)\s*(\w+)", bloco, re.M)
                    if m_nome:
                        tam[m_nome.group(1)] = to_bytes(m_tam.group(1), m_tam.group(2)) if m_tam else 0
        self._cache = (time.time(), tam, nomes)
        return tam, nomes

    def tamanho(self):
        return sum(self._dados()[0].values())

    def detalhes(self):
        return sorted(self._dados()[0].items(), key=lambda x: -x[1])

    def prever(self):
        return {"items": [{"nome": n, "size": t} for n, t in self.detalhes()[:25]],
                "mais": max(0, len(self._dados()[0]) - 25)}

    def limpar(self):
        tam, nomes = self._dados()
        antes = sum(tam.values())
        if nomes and not DRY:
            como_root(["pacman", "-Rns", "--noconfirm"] + nomes)
        if not DRY:
            self._cache = (0.0, {}, [])
        return antes


class CoredumpCat(Cat):
    """Registros de travamentos antigos (só diagnóstico)."""
    root = True
    icon = "file"
    DIR = "/var/lib/systemd/coredump"

    def __init__(self):
        super().__init__("coredump", "Relatórios de travamento (coredumps)",
                         "Cópias de programas que travaram; servem só para diagnóstico")

    def tamanho(self):
        return tamanho_dir(self.DIR)

    def limpar(self):
        antes = self.tamanho()
        if antes and not DRY:
            como_root(["find", self.DIR, "-mindepth", "1", "-type", "f", "-delete"])
        return antes

    def detalhes(self):
        saida = []
        try:
            for e in os.scandir(self.DIR):
                if e.is_file(follow_symlinks=False):
                    saida.append((e.name[:70], e.stat(follow_symlinks=False).st_blocks * 512))
        except OSError:
            pass
        return sorted(saida, key=lambda x: -x[1])[:12]


def steam_bibliotecas():
    """Pastas de biblioteca da Steam lidas do libraryfolders.vdf (além dos locais padrão)."""
    bases = [HOME / ".local/share/Steam", HOME / ".steam/steam",
             HOME / ".var/app/com.valvesoftware.Steam/.local/share/Steam",
             HOME / ".steam/root"]
    libs = set(bases)
    for b in bases:
        for vdf in (b / "steamapps/libraryfolders.vdf", b / "libraryfolders.vdf"):
            try:
                if not vdf.is_file() or vdf.stat().st_size > (2 << 20):
                    continue
                txt = vdf.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            for m in re.finditer(r'"path"\s+"((?:[^"\\]|\\.)*)"', txt):
                bruto = re.sub(r"\\(.)", r"\1", m.group(1))
                if bruto.startswith("/"):
                    libs.add(Path(bruto))
    return sorted({str(p) for p in libs if p.is_dir()})


def steam_shader_caches():
    return sorted({p for lib in steam_bibliotecas()
                   for p in glob.glob(os.path.join(glob.escape(lib), "steamapps", "shadercache"))
                   if os.path.isdir(p)})


def montar_categorias():
    shaders_home = steam_shader_caches()
    cats = [
        ArquivosCat("cache", "Cache de aplicativos", "~/.cache (menos miniaturas); os apps recriam sozinhos",
                    [HOME / ".cache"], icon="folder", excl=[HOME / ".cache/thumbnails"]),
        ArquivosCat("thumbs", "Miniaturas", "Prévias de imagens e vídeos do gerenciador de arquivos",
                    [HOME / ".cache/thumbnails"], icon="image"),
        ArquivosCat("tmp", "Arquivos temporários (/tmp)", "Seus arquivos em /tmp parados há mais de 3 dias",
                    ["/tmp"], icon="clock", idade=3, so_meus=True),
        ArquivosCat("npm", "Cache do npm", "~/.npm/_cacache", [HOME / ".npm/_cacache"], icon="package"),
        ArquivosCat("steamshader", "Shader cache da Steam",
                    "Shaders compilados dos jogos; a Steam recria (o 1º início de cada jogo pode demorar mais)",
                    shaders_home or [HOME / ".local/share/Steam/steamapps/shadercache"], icon="folder"),
        ArquivosCat("nvcache", "Cache de shaders da NVIDIA", "~/.nv; o driver recria sozinho",
                    [HOME / ".nv/GLCache", HOME / ".nv/ComputeCache"], icon="folder"),
    ]
    # caches de ferramentas de desenvolvimento: só aparecem se existirem
    for key, nome, caminho in (("cargo", "Cache do Rust (cargo)", HOME / ".cargo/registry/cache"),
                               ("gradle", "Cache do Gradle", HOME / ".gradle/caches"),
                               ("gomod", "Cache do Go", HOME / "go/pkg/mod/cache")):
        if caminho.is_dir():
            cats.append(ArquivosCat(key, nome, "Pacotes baixados; as ferramentas baixam de novo se precisar",
                                    [caminho], icon="package"))
    # categorias que moram em outros discos (HD2, pendrive...): lixeira do disco e shader cache da Steam
    try:
        discos = [d["mount"] for d in listar_discos()]
    except Exception:  # noqa: BLE001
        discos = []
    m_home = disco_de(str(HOME), discos)
    for m in discos:
        # nunca varrer a raiz do sistema nem o disco que já contém a pasta pessoal:
        # o glob abaixo atravessaria /usr, /etc, etc. e a inicialização ficaria lenta
        if m == m_home or m == "/":
            continue
        suf = re.sub(r"[^A-Za-z0-9]+", "_", m).strip("_") or "disco"
        sh = [p for p in steam_shader_caches() if disco_de(p, discos) == m]
        for padrao in ("steamapps", "*/steamapps", "*/*/steamapps", "*/*/*/steamapps"):
            sh += [p for p in glob.glob(f"{glob.escape(m)}/{padrao}/shadercache") if os.path.isdir(p)]
        if sh:
            try:
                cats.append(ArquivosCat("steamshader_" + suf, "Shader cache da Steam (neste disco)",
                                        "Shaders compilados dos jogos desta unidade; a Steam recria sozinha",
                                        sorted(set(sh)), icon="folder"))
            except ValueError:
                pass
    if tem("pacman"):
        cats.append(OrfaosCat())
    if os.path.isdir(CoredumpCat.DIR):
        cats.append(CoredumpCat())
    if glob.glob(str(HOME / ".var/app/*/cache")):
        cats.append(FlatpakCacheCat())
    if tem("pacman"):
        cats.append(PacmanCat())
    if tem("journalctl"):
        cats.append(JournalCat())
    if tem("flatpak"):
        cats.append(FlatpakUnusedCat())
    return {c.key: c for c in cats}


def user_dir(nome_xdg, fallback):
    p = run(["xdg-user-dir", nome_xdg]).strip() if tem("xdg-user-dir") else ""
    path = Path(p) if p else HOME / fallback
    # nunca apontar para a raiz ou para algo inválido: a soma de tamanho varreria o sistema todo
    if path == HOME or path == Path("/") or not path.is_absolute():
        return HOME / fallback
    return path


def montar_pastas():
    defs = [("desktop", "Área de trabalho", "DESKTOP", "Desktop", "monitor"),
            ("documents", "Documentos", "DOCUMENTS", "Documents", "doc"),
            ("downloads", "Downloads", "DOWNLOAD", "Downloads", "download"),
            ("pictures", "Imagens", "PICTURES", "Pictures", "image"),
            ("videos", "Vídeos", "VIDEOS", "Videos", "video"),
            ("music", "Música", "MUSIC", "Music", "music")]
    pastas = {}
    for key, nome, xdg, fb, icon in defs:
        p = user_dir(xdg, fb)
        if p.is_dir():
            pastas["dir:" + key] = {"key": "dir:" + key, "nome": nome, "path": str(p), "icon": icon,
                                    "desc": str(p).replace(str(HOME), "~", 1)}
    return pastas


CATS = {}
PASTAS = {}


# ======================================================================
# discos
# ======================================================================
def listar_discos():
    ok = {"ext4", "btrfs", "xfs", "f2fs", "ntfs", "ntfs3", "fuseblk", "vfat", "exfat"}
    por_dev = {}
    try:
        linhas = open("/proc/mounts").read().splitlines()
    except OSError:
        linhas = []
    for ln in linhas:
        partes = ln.split()
        if len(partes) < 3:
            continue
        dev, mnt, fs = partes[0], partes[1].replace("\\040", " "), partes[2]
        if fs not in ok or mnt.startswith("/boot") or mnt.startswith("/efi"):
            continue
        if dev not in por_dev or len(mnt) < len(por_dev[dev][0]):
            por_dev[dev] = (mnt, fs)
    discos = []
    for dev, (mnt, fs) in por_dev.items():
        try:
            u = shutil.disk_usage(mnt)
        except OSError:
            continue
        discos.append({"mount": mnt, "fs": fs, "dev": dev,
                       "label": "Sistema (/)" if mnt == "/" else mnt,
                       "total": u.total, "used": u.used, "free": u.free})
    discos.sort(key=lambda d: (d["mount"] != "/", d["mount"]))
    return discos


def disco_de(path, montagens):
    # a qual disco listado o caminho pertence (maior ponto de montagem que é prefixo)
    try:
        rp = os.path.realpath(path)
    except OSError:
        return "/"
    melhor = "/"
    for m in montagens:
        if m != "/" and (rp == m or rp.startswith(m.rstrip("/") + "/")) and len(m) > len(melhor):
            melhor = m
    return melhor


# ======================================================================
# aplicativos instalados
# ======================================================================
def parse_pacman():
    out = run(["pacman", "-Qi"], 180)
    pkgs = []
    for bloco in out.split("\n\n"):
        d, ultimo = {}, None
        for ln in bloco.splitlines():
            if ln[:1] in (" ", "\t") and ultimo:
                d[ultimo] += " " + ln.strip()
                continue
            m = re.match(r"^([A-Za-z][A-Za-z ]*?)\s*:\s?(.*)$", ln)
            if m:
                ultimo = m.group(1).strip()
                d[ultimo] = m.group(2).strip()
        if "Name" not in d:
            continue
        tam = re.match(r"([\d.,]+)\s*(\w+)", d.get("Installed Size", ""))
        data = ""
        try:
            partes = d.get("Install Date", "").split()
            data = datetime.strptime(" ".join(partes[:-1]), "%a %d %b %Y %I:%M:%S %p").strftime("%Y-%m-%d")
        except (ValueError, IndexError):
            pass
        req = d.get("Required By", "None")
        pkgs.append({
            "name": d["Name"], "version": d.get("Version", ""), "desc": d.get("Description", ""),
            "size": to_bytes(tam.group(1), tam.group(2)) if tam else 0,
            "date": data,
            "reason": "explicit" if "Explicitly" in d.get("Install Reason", "") else "dep",
            "req": [] if req in ("None", "") else req.split(),
            "app": False, "display": "", "icon": "", "protected": bool(PROTEGIDOS.match(d["Name"])), "ids": [], "bins": [],
        })
    return pkgs


def parse_desktop_files():
    """Lê os .desktop e devolve {caminho: {name, icon}} só de apps visíveis."""
    lang = (os.environ.get("LANG") or "pt_BR.UTF-8").split(".")[0]
    chaves = [f"Name[{lang}]", f"Name[{lang.split('_')[0]}]", "Name"]
    res = {}
    for pasta in ("/usr/share/applications", "/usr/local/share/applications"):
        for arq in glob.glob(pasta + "/*.desktop"):
            try:
                dados, dentro = {}, False
                for ln in open(arq, encoding="utf-8", errors="ignore"):
                    ln = ln.strip()
                    if ln.startswith("["):
                        dentro = ln == "[Desktop Entry]"
                        continue
                    if dentro and "=" in ln:
                        k, v = ln.split("=", 1)
                        dados[k.strip()] = v.strip()
                if dados.get("Type") != "Application" or dados.get("NoDisplay", "").lower() == "true" \
                        or dados.get("Hidden", "").lower() == "true":
                    continue
                nome = next((dados[k] for k in chaves if dados.get(k)), "")
                if nome:
                    res[arq] = {"name": nome, "icon": dados.get("Icon", ""), "bin": _bin_do_exec(dados.get("Exec", "")),
                            "id": os.path.basename(arq)}
            except OSError:
                continue
    return res


def parse_flatpak():
    itens = []
    for tipo, flag in (("app", "--app"), ("runtime", "--runtime")):
        out = run(["flatpak", "list", flag, "--columns=application,name,version,installation,size"], 60)
        for ln in out.splitlines():
            p = ln.split("\t")
            if len(p) < 5 or p[0].strip() in ("Application ID", "") or " " in p[0].strip():
                continue
            m = re.match(r"\s*([\d.,]+)\s*(bytes|B|kB|KB|MB|GB|TB)", p[4])
            mult = {"bytes": 1, "B": 1, "kB": 1e3, "KB": 1e3, "MB": 1e6, "GB": 1e9, "TB": 1e12}
            tam = int(float(m.group(1).replace(",", ".")) * mult[m.group(2)]) if m else 0
            itens.append({"id": p[0].strip(), "name": p[1].strip() or p[0].strip(), "version": p[2].strip(),
                          "inst": p[3].strip(), "size": tam, "kind": tipo})
    return itens


APPS_CACHE = {"data": None}
APPS_LOCK = threading.Lock()


def coletar_apps(forcar=False):
    with APPS_LOCK:
        if APPS_CACHE["data"] and not forcar:
            return APPS_CACHE["data"]
        pkgs = parse_pacman() if tem("pacman") else []
        if pkgs:
            desk = parse_desktop_files()
            arqs = sorted(desk)
            dono = {}
            for i in range(0, len(arqs), 150):
                out = run(["pacman", "-Qo"] + arqs[i:i + 150], 60)
                for m in re.finditer(r"^(\S.*?\.desktop) is owned by (\S+) ", out, re.M):
                    dono.setdefault(m.group(2), []).append(m.group(1))
            por_nome = {p["name"]: p for p in pkgs}
            for nome_pkg, arquivos_d in dono.items():
                p = por_nome.get(nome_pkg)
                if not p:
                    continue
                info = desk[sorted(arquivos_d)[0]]
                p["app"], p["display"], p["icon"] = True, info["name"], info["icon"]
                p["ids"] = sorted({desk[a]["id"] for a in arquivos_d})
                p["bins"] = sorted({desk[a]["bin"] for a in arquivos_d if desk[a]["bin"]})
        flat = parse_flatpak() if tem("flatpak") else []
        data = {"pacman": pkgs, "flatpak": flat,
                "pacman_total": sum(p["size"] for p in pkgs),
                "flatpak_total": sum(f["size"] for f in flat)}
        APPS_CACHE["data"] = data
        return data


# ---------- desinstalar apps ----------
PROTEGIDOS = re.compile(
    r"^(base|base-devel|linux|linux-.*|linux-firmware.*|systemd.*|pacman.*|glibc|filesystem|bash|coreutils"
    r"|util-linux.*|shadow|sudo|polkit.*|grub|limine|refind|efibootmgr|mkinitcpio.*|dracut|btrfs-progs"
    r"|nvidia.*|lib32-nvidia.*|cachyos-.*|mesa|xorg-.*|wayland|sddm.*|plasma-desktop|plasma-meta"
    r"|plasma-workspace|kwin|networkmanager|python|python-pyqt6.*|python-pyside6.*|fish|dbus.*|pipewire.*|wireplumber)$")
NOME_OK = re.compile(r"^[A-Za-z0-9@._+-]+$")


def pre_desinstalar_pacman(nome):
    pacotes = coletar_apps()["pacman"]
    if not NOME_OK.match(nome) or nome not in {p["name"] for p in pacotes}:
        return {"ok": False, "error": "Pacote desconhecido."}
    if PROTEGIDOS.match(nome):
        return {"ok": False, "error": "Este pacote é essencial para o sistema e não pode ser removido por aqui."}
    r = subprocess.run(["pacman", "-Rsp", "--print-format", "%n", nome], capture_output=True, text=True, env=ENV)
    if r.returncode != 0:
        msg, deps = explicar_erro_pacman(r.stderr or r.stdout)
        return {"ok": False, "error": msg, "deps": deps}
    pkgs = [ln.strip() for ln in r.stdout.splitlines() if NOME_OK.match(ln.strip())]
    if nome not in pkgs:
        pkgs.insert(0, nome)
    bloqueados = [n for n in pkgs if PROTEGIDOS.match(n)]
    if bloqueados:
        return {"ok": False, "error": "A remoção levaria um pacote essencial junto: " + ", ".join(bloqueados)}
    tam = {p["name"]: p["size"] for p in pacotes}
    return {"ok": True, "pkgs": pkgs, "size": sum(tam.get(n, 0) for n in pkgs)}


def desinstalar_app(corpo):
    tipo, ident = corpo.get("kind", ""), corpo.get("id", "")
    if tipo == "pacman":
        pre = pre_desinstalar_pacman(ident)
        if not pre["ok"]:
            raise RuntimeError(pre["error"] + (" (" + ", ".join(pre["deps"][:8]) + ")" if pre.get("deps") else ""))
        if not DRY:
            try:
                como_root(["pacman", "-Rns", "--noconfirm", ident])
            except RuntimeError as e:
                msg, deps = explicar_erro_pacman(str(e))
                raise RuntimeError(msg + (" (" + ", ".join(deps[:8]) + ")" if deps else ""))
        liberado = pre["size"]
    elif tipo == "flatpak":
        item = next((f for f in coletar_apps()["flatpak"] if f["id"] == ident and f["kind"] == "app"), None)
        if not item:
            raise RuntimeError("Aplicativo Flatpak desconhecido.")
        if not DRY:
            r = subprocess.run(["flatpak", "uninstall", "-y", "--noninteractive",
                                "--user" if item["inst"] == "user" else "--system", ident],
                               capture_output=True, text=True, env=ENV)
            if r.returncode != 0:
                raise RuntimeError((r.stderr or r.stdout or "o flatpak falhou").strip()[-400:])
        liberado = item["size"]
    else:
        raise RuntimeError("Tipo inválido.")
    if not DRY:
        APPS_CACHE["data"] = None  # a lista é recarregada na próxima consulta
        USO["estado"] = "idle"
    return liberado


# ---------- ícones ----------
ICON_INDEX = {}
ICON_READY = threading.Event()


def construir_indice_icones():
    bases = ["/usr/share/icons", str(HOME / ".local/share/icons"), "/var/lib/flatpak/exports/share/icons",
             str(HOME / ".local/share/flatpak/exports/share/icons")]
    melhor = {}
    for base in bases:
        for d, _, files in os.walk(base):
            partes = d.split(os.sep)
            if "apps" not in partes:
                continue
            tam = 0
            for pt in partes:
                m = re.match(r"^(\d+)(x\d+)?$", pt)
                if m:
                    tam = int(m.group(1))
            for f in files:
                nome, ext = os.path.splitext(f)
                if ext not in (".png", ".svg"):
                    continue
                if ext == ".svg" or "scalable" in partes:
                    score = 500
                else:
                    score = tam if tam <= 256 else 100
                if nome not in melhor or score > melhor[nome][0]:
                    melhor[nome] = (score, os.path.join(d, f))
    for ext in ("png", "svg"):
        for f in glob.glob(f"/usr/share/pixmaps/*.{ext}"):
            nome = os.path.splitext(os.path.basename(f))[0]
            if nome not in melhor:
                melhor[nome] = (10, f)
    ICON_INDEX.update({k: v[1] for k, v in melhor.items()})
    ICON_READY.set()


def caminho_icone(nome):
    if not nome:
        return None
    if nome.startswith("/"):
        rp = os.path.realpath(nome)
        ok = ("/usr/share/", "/opt/", "/var/lib/flatpak/", str(HOME / ".local/share") + "/")
        if rp.startswith(ok) and rp.lower().endswith((".png", ".svg", ".jpg", ".jpeg")) and os.path.isfile(rp):
            return rp
        return None
    ICON_READY.wait(20)
    return ICON_INDEX.get(nome)


# ======================================================================
# configurações (tema etc.) e créditos
# ======================================================================
AUTOR = "Mateus Bastos Santos"
VERSAO = "1.0.0"
DATA_DIR = HOME / ".local/share/linux-clean-space"
ICON_DEST = HOME / ".local/share/icons/hicolor/scalable/apps/linux-clean-space.svg"

# Logo do Linux Clean Space embutido: funciona igual no AppImage, no pacote e rodando direto do código.
LOGO_SVG = r'''<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 512 512" width="512" height="512" role="img" aria-label="Linux Clean Space — pinguim jogando papel na lixeira">
  <defs>
    <linearGradient id="bg" x1="0" y1="0" x2="1" y2="1">
      <stop offset="0" stop-color="#34404d"/>
      <stop offset="1" stop-color="#1a2028"/>
    </linearGradient>
    <linearGradient id="belly" x1="0" y1="0" x2="0" y2="1">
      <stop offset="0" stop-color="#ffffff"/>
      <stop offset="1" stop-color="#dfe3e8"/>
    </linearGradient>
  </defs>

  <!-- fundo -->
  <rect width="512" height="512" rx="112" fill="url(#bg)"/>

  <!-- chão -->
  <ellipse cx="260" cy="450" rx="210" ry="22" fill="#000" opacity="0.25"/>

  <!-- lixeira -->
  <path d="M388 336 L478 336 L464 444 L402 444 Z" fill="#2a323b" stroke="#9aa5b1" stroke-width="4" stroke-linejoin="round"/>
  <g stroke="#9aa5b1" stroke-width="2" opacity="0.6">
    <line x1="410" y1="340" x2="416" y2="442"/>
    <line x1="433" y1="340" x2="433" y2="442"/>
    <line x1="456" y1="340" x2="450" y2="442"/>
    <line x1="392" y1="370" x2="474" y2="370"/>
    <line x1="395" y1="400" x2="471" y2="400"/>
  </g>
  <!-- papéis dentro da lixeira -->
  <circle cx="412" cy="332" r="16" fill="#eef1f8"/>
  <circle cx="436" cy="326" r="18" fill="#e3e8f3"/>
  <circle cx="458" cy="334" r="14" fill="#eef1f8"/>
  <rect x="382" y="334" width="102" height="9" rx="4.5" fill="#9aa5b1"/>

  <!-- pés -->
  <ellipse cx="160" cy="432" rx="46" ry="18" fill="#f6a821"/>
  <ellipse cx="262" cy="432" rx="46" ry="18" fill="#f6a821"/>

  <!-- asa esquerda (caída) -->
  <ellipse cx="106" cy="305" rx="22" ry="72" transform="rotate(12 106 305)" fill="#16161b"/>

  <!-- corpo -->
  <ellipse cx="210" cy="295" rx="112" ry="140" fill="#16161b"/>
  <!-- cabeça -->
  <ellipse cx="210" cy="175" rx="88" ry="82" fill="#16161b"/>
  <!-- barriga -->
  <ellipse cx="210" cy="310" rx="76" ry="108" fill="url(#belly)"/>

  <!-- asa direita (arremessando) -->
  <ellipse cx="342" cy="232" rx="66" ry="21" transform="rotate(-22 342 232)" fill="#16161b"/>

  <!-- olhos -->
  <ellipse cx="183" cy="162" rx="27" ry="31" fill="#fff"/>
  <ellipse cx="237" cy="162" rx="27" ry="31" fill="#fff"/>
  <circle cx="190" cy="166" r="11" fill="#111"/>
  <circle cx="230" cy="166" r="11" fill="#111"/>
  <circle cx="194" cy="161" r="3.5" fill="#fff"/>
  <circle cx="234" cy="161" r="3.5" fill="#fff"/>

  <!-- bico -->
  <ellipse cx="210" cy="200" rx="38" ry="20" fill="#f6a821"/>
  <path d="M176 202 Q210 222 244 202" fill="none" stroke="#d98a0f" stroke-width="3" stroke-linecap="round"/>

  <!-- trajetória -->
  <path d="M398 196 Q452 150 446 236" fill="none" stroke="#cfd6df" stroke-width="4" stroke-dasharray="3 10" stroke-linecap="round" opacity="0.8"/>

  <!-- bola de papel amassado -->
  <path d="M446 244 L434 240 L428 228 L436 218 L448 214 L460 220 L466 232 L460 244 Z" fill="#eef1f8" stroke="#b7c0d1" stroke-width="2.5" stroke-linejoin="round"/>
  <path d="M436 220 L448 232 L460 222 M434 240 L448 232 L458 244" fill="none" stroke="#b7c0d1" stroke-width="2" stroke-linejoin="round"/>
</svg>'''
CONFIG_PATH = DATA_DIR / "config.json"
DIAS_OPCOES = (30, 60, 90, 180, 365)
PRIVATE_TMP = DATA_DIR / "tmp"
CSP_NONCE = secrets.token_urlsafe(16)
CONFIG_PADRAO = {"dias_sem_uso": 30}


def _limpar_caminho_config(valor):
    """Aceita ~/..., resolve e recusa raiz, pastas do sistema e caminhos relativos."""
    if not isinstance(valor, str):
        return None
    valor = valor.strip()
    if not valor or "\x00" in valor:
        return None
    if not (valor.startswith("/") or valor.startswith("~")):
        return None
    try:
        p = Path(os.path.expanduser(valor)).resolve()
    except (OSError, RuntimeError):
        return None
    if p == Path("/") or len(p.parts) < 3:
        return None
    if any(str(p) == x or str(p).startswith(x + "/") for x in PREFIXOS_SISTEMA):
        return None
    return str(p)


def _gravar_json(caminho, dados):
    caminho = Path(caminho)
    pai = caminho.parent
    if str(pai) not in ("", "."):
        _garantir_dir_privado(pai)
    tmp = caminho.with_name(caminho.name + ".tmp")
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(dados, f)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, 0o600)
        os.replace(tmp, caminho)
        try:
            dfd = os.open(pai, os.O_RDONLY)
            try:
                os.fsync(dfd)
            finally:
                os.close(dfd)
        except OSError:
            pass
    finally:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass


def _ler_json(caminho, padrao):
    try:
        return json.loads(Path(caminho).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return padrao


def ler_config():
    cfg = json.loads(json.dumps(CONFIG_PADRAO))
    d = _ler_json(CONFIG_PATH, {})
    if isinstance(d, dict):
        if isinstance(d.get("dias_sem_uso"), int) and d.get("dias_sem_uso") in DIAS_OPCOES:
            cfg["dias_sem_uso"] = d["dias_sem_uso"]
    return cfg


def gravar_config(novo):
    cfg = ler_config()
    if not isinstance(novo, dict):
        return cfg
    if isinstance(novo.get("dias_sem_uso"), int) and novo.get("dias_sem_uso") in DIAS_OPCOES:
        cfg["dias_sem_uso"] = novo["dias_sem_uso"]
    _gravar_json(CONFIG_PATH, cfg)
    return cfg


# ---------- histórico de limpezas ----------
HIST_LIMP = DATA_DIR / "limpezas.json"
TRASH_HIST = DATA_DIR / "lixeira.json"
SMART_HIST = DATA_DIR / "smart-history.json"


def _boot_id():
    """Identificador da sessão atual; muda a cada desligamento/reinício do PC."""
    try:
        with open("/proc/sys/kernel/random/boot_id", encoding="ascii", errors="ignore") as f:
            return f.read().strip()
    except OSError:
        return ""


def _boot_time():
    try:
        with open("/proc/stat", encoding="ascii", errors="ignore") as f:
            for ln in f:
                if ln.startswith("btime "):
                    return int(ln.split()[1])
    except (OSError, ValueError):
        pass
    return 0


def registrar_limpeza(tipo, nome, liberado):
    if DRY or not liberado or liberado <= 0:
        return
    h = _ler_json(HIST_LIMP, [])
    if not isinstance(h, list):
        h = []
    h.append({"t": int(time.time()), "tipo": tipo, "nome": str(nome)[:80], "freed": int(liberado),
              "b": _boot_id()})
    try:
        _gravar_json(HIST_LIMP, h[-1000:])
    except OSError:
        pass


def _historico_da_sessao(x, boot, btime):
    """O histórico de limpezas vive só até o PC desligar: descarta o que é de outra sessão."""
    eb = x.get("b")
    if eb and boot:
        return eb == boot
    return not btime or x["t"] >= btime


def resumo_historico():
    bruto = _ler_json(HIST_LIMP, [])
    validos = [x for x in (bruto if isinstance(bruto, list) else [])
               if isinstance(x, dict) and isinstance(x.get("freed"), int) and isinstance(x.get("t"), int)]
    boot, btime = _boot_id(), _boot_time()
    h = [x for x in validos if _historico_da_sessao(x, boot, btime)]
    if len(h) != len(validos):
        try:
            _gravar_json(HIST_LIMP, h[-1000:])
        except OSError:
            pass
    agora = datetime.now()
    ini_mes = datetime(agora.year, agora.month, 1).timestamp()
    return {"total": sum(x["freed"] for x in h),
            "mes": sum(x["freed"] for x in h if x["t"] >= ini_mes),
            "n": len(h), "items": list(reversed(h[-30:]))}


# ---------- snapshots do btrfs (Snapper) ----------
SNAP_APPS = ("btrfs-assistant-launcher", "btrfs-assistant", "snapper-gui")


def snap_abrir():
    for b in SNAP_APPS:
        if tem(b):
            subprocess.Popen([b], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             start_new_session=True, env=ENV)
            return {"ok": True, "app": b}
    return {"ok": False, "error": "Não achei o Btrfs Assistant nem o Snapper GUI. Instale com: sudo pacman -S btrfs-assistant"}


def snap_contar():
    if not tem("snapper"):
        return {"ok": False, "error": "O Snapper não está instalado neste PC."}
    try:
        saida = como_root(["snapper", "list"])
    except RuntimeError as e:
        msg = str(e)
        if "unknown config" in msg.lower():
            msg = "Não encontrei uma configuração do Snapper para o disco principal."
        return {"ok": False, "error": msg}
    linhas = []
    for ln in saida.splitlines():
        c = [x.strip() for x in ln.split("|")]
        if len(c) >= 4 and c[0].isdigit() and int(c[0]) > 0:
            linhas.append(c)
    datas = [c[3] for c in linhas if c[3]]
    return {"ok": True, "n": len(linhas), "antigo": datas[0] if datas else "", "novo": datas[-1] if datas else ""}


def pagina():
    return (HTML.replace("__TOKEN__", TOKEN)
            .replace("__AUTOR__", AUTOR).replace("__VERSAO__", VERSAO)
            .replace("__CSP_NONCE__", CSP_NONCE))


# ======================================================================
# erros do pacman em português
# ======================================================================
def explicar_erro_pacman(txt):
    """Traduz erros comuns do pacman. Devolve (mensagem, pacotes que dependem do app)."""
    txt = txt or ""
    deps = sorted(set(re.findall(r"required by (\S+)", txt)))
    if deps or "could not satisfy dependencies" in txt:
        return "Não dá para remover: outros pacotes precisam dele.", deps
    baixo = txt.lower()
    if "unable to lock database" in baixo or "database is locked" in baixo:
        return "O pacman está ocupado (há uma atualização ou instalação em andamento). Espere terminar e tente de novo.", []
    if "target not found" in baixo:
        return "Esse pacote já não está instalado.", []
    if "conflicting" in baixo:
        return "O pacman encontrou um conflito de arquivos e cancelou a operação.", []
    limpo = re.sub(r"^(error|erro):\s*", "", txt.strip(), flags=re.I | re.M)
    return (limpo[-300:] or "O pacman recusou a operação."), []


# ======================================================================
# último uso dos aplicativos (estimativa)
# ======================================================================
USO = {"estado": "idle", "dados": {}, "erro": ""}
USO_LOCK = threading.Lock()


def _bin_do_exec(ex):
    """Nome do programa a partir da linha Exec= de um .desktop."""
    if not ex:
        return ""
    try:
        partes = shlex.split(ex)
    except ValueError:
        partes = ex.split()
    for t in partes:
        if t == "env" or t.startswith("-") or ("=" in t and not t.startswith("/")):
            continue
        nome = os.path.basename(t)
        return "" if nome == "flatpak" else nome
    return ""


def _usos_kde():
    """Último uso de apps registrado pelo KDE (atalhos do menu, KRunner...). {id.desktop: timestamp}"""
    res = {}
    db = HOME / ".local/share/kactivitymanagerd/resources/database"
    if not db.is_file():
        return res
    tmp = tempfile.mkdtemp(prefix="linux-clean-space-kde-")
    try:
        import sqlite3
        for suf in ("", "-wal", "-shm"):
            f = db.with_name(db.name + suf)
            if f.is_file():
                shutil.copy2(f, os.path.join(tmp, f.name))
        con = sqlite3.connect(os.path.join(tmp, db.name))
        try:
            for alvo, ts in con.execute(
                    "SELECT targetedResource, MAX(lastUpdate) FROM ResourceScoreCache "
                    "WHERE targetedResource LIKE 'applications:%' GROUP BY targetedResource"):
                if alvo and ts:
                    ts = int(ts)
                    res[alvo.split(":", 1)[1]] = ts // 1000 if ts > 10**11 else ts
        finally:
            con.close()
    except Exception:  # noqa: BLE001 - banco ausente ou em outro formato: só ignora
        pass
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return res


def _historicos():
    """Último uso de cada comando, pelos históricos do terminal (fish, zsh, bash)."""
    res = {}

    def reg(cmd, ts):
        partes = cmd.split()
        while partes and partes[0] in ("sudo", "doas", "env", "time", "nohup", "exec", "command", "setsid"):
            partes = partes[1:]
            while partes and (partes[0].startswith("-") or ("=" in partes[0] and not partes[0].startswith("/"))):
                partes = partes[1:]
        if partes:
            nome = os.path.basename(partes[0])
            if nome and ts > res.get(nome, 0):
                res[nome] = ts

    def ler(path):
        try:
            tam = path.stat().st_size
            with open(path, "rb") as f:
                if tam > (8 << 20):
                    f.seek(tam - (8 << 20))
                return f.read().decode("utf-8", "ignore").splitlines()
        except OSError:
            return []

    cmd = None
    for ln in ler(HOME / ".local/share/fish/fish_history"):
        if ln.startswith("- cmd: "):
            cmd = ln[7:]
        elif ln.startswith("  when: ") and cmd is not None:
            try:
                reg(cmd, int(ln[8:]))
            except ValueError:
                pass
            cmd = None
    for ln in ler(HOME / ".zsh_history"):
        m = re.match(r"^: (\d+):\d+;(.*)$", ln)
        if m:
            reg(m.group(2), int(m.group(1)))
    ts = None
    for ln in ler(HOME / ".bash_history"):
        if re.fullmatch(r"#\d{9,11}", ln):
            ts = int(ln[1:])
        elif ts:
            reg(ln, ts)
            ts = None
    return res


def _mtime_max(path, limite=1500, prof=2):
    """Maior data de modificação da pasta/arquivo e do começo do seu conteúdo (com limite)."""
    try:
        st = os.lstat(path)
    except OSError:
        return 0
    melhor = st.st_mtime
    if not stat.S_ISDIR(st.st_mode):
        return melhor
    fila, vistos, i = [(path, 0)], 0, 0
    while i < len(fila) and vistos < limite:
        d, p = fila[i]
        i += 1
        try:
            with os.scandir(d) as it:
                for e in it:
                    vistos += 1
                    try:
                        s = e.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    if s.st_mtime > melhor:
                        melhor = s.st_mtime
                    if p < prof and stat.S_ISDIR(s.st_mode):
                        fila.append((e.path, p + 1))
                    if vistos >= limite:
                        break
        except OSError:
            continue
    return melhor


def _mapa_dir(base):
    try:
        return {n.lower(): os.path.join(base, n) for n in os.listdir(base)}
    except OSError:
        return {}


def _atime_confiavel():
    """True se o sistema de arquivos registra o último acesso (sem noatime)."""
    try:
        melhor = None
        for ln in open("/proc/mounts"):
            p = ln.split()
            if len(p) < 4:
                continue
            mnt = p[1].replace("\\040", " ")
            if "/usr/bin/".startswith(mnt.rstrip("/") + "/") and (melhor is None or len(mnt) > len(melhor[0])):
                melhor = (mnt, set(p[3].split(",")))
        return bool(melhor) and "noatime" not in melhor[1] and bool(melhor[1] & {"relatime", "strictatime"})
    except OSError:
        return False


def _nomes_candidatos(p):
    n = set()
    for x in [p["name"], p["display"]] + list(p["bins"]):
        if x:
            x = x.lower()
            n |= {x, x.replace(" ", "-"), x.replace(" ", "")}
    for i in p["ids"]:
        b = (i[:-8] if i.endswith(".desktop") else i).lower()
        n.add(b)
        if "." in b:
            n.add(b.rsplit(".", 1)[-1])
    return {x for x in n if len(x) >= 3}


def calcular_uso():
    agora = time.time()
    dados = coletar_apps()
    kde, hist, rodando = _usos_kde(), _historicos(), {ln.strip() for ln in run(["ps", "-eo", "comm="], 15).splitlines()}
    flat_rodando = set()
    if tem("flatpak"):
        flat_rodando = {ln.strip() for ln in run(["flatpak", "ps", "--columns=application"], 15).splitlines()
                        if re.fullmatch(r"[\w.-]+\.[\w.-]+", ln.strip())}
    mapas = {"cfg": _mapa_dir(str(HOME / ".config")), "cache": _mapa_dir(str(HOME / ".cache")),
             "share": _mapa_dir(str(HOME / ".local/share")), "state": _mapa_dir(str(HOME / ".local/state"))}
    try:
        mapas["home"] = {n[1:].lower(): os.path.join(str(HOME), n) for n in os.listdir(HOME)
                         if n.startswith(".") and len(n) > 3}
    except OSError:
        mapas["home"] = {}
    cache_mt = {}

    def mt(path, **kw):
        if path not in cache_mt:
            cache_mt[path] = _mtime_max(path, **kw)
        return cache_mt[path]

    atime_ok = _atime_confiavel()
    res = {}

    def fechar(ev):
        ev = [e for e in ev if e[0] > 0]
        if not ev:
            return {"ts": None, "src": "", "now": False}
        ts, src = max(ev, key=lambda e: e[0])
        return {"ts": int(min(ts, agora)), "src": src, "now": any(e[1] == "em execução" for e in ev)}

    for p in dados["pacman"]:
        if not p["app"]:
            continue
        ev = []
        if any(b[:15] in rodando for b in p["bins"]):
            ev.append((agora, "em execução"))
        ev += [(kde[i], "atalhos do KDE") for i in p["ids"] if i in kde]
        ev += [(hist[b], "histórico do terminal") for b in p["bins"] if b in hist]
        for n in _nomes_candidatos(p):
            for chave in ("cfg", "cache", "share", "state", "home"):
                m = mapas[chave]
                cam = m.get(n)
                if cam:
                    ev.append((mt(cam), "arquivos do aplicativo"))
                elif len(n) >= 4:
                    for k, v in m.items():
                        if k.startswith(n):
                            ev.append((mt(v), "arquivos do aplicativo"))
            rc = mapas["cfg"].get(n + "rc")
            if rc:
                ev.append((mt(rc), "configurações do aplicativo"))
        if not ev and atime_ok:
            for b in p["bins"]:
                exe = shutil.which(b)
                if exe:
                    try:
                        ev.append((os.stat(exe).st_atime, "acesso ao programa"))
                    except OSError:
                        pass
        res["pacman:" + p["name"]] = fechar(ev)

    for f in dados["flatpak"]:
        if f["kind"] != "app":
            continue
        ev = []
        if f["id"] in flat_rodando:
            ev.append((agora, "em execução"))
        if f["id"] + ".desktop" in kde:
            ev.append((kde[f["id"] + ".desktop"], "atalhos do KDE"))
        cam = HOME / ".var/app" / f["id"]
        if cam.is_dir():
            ev.append((mt(str(cam), limite=3000, prof=3), "arquivos do aplicativo"))
        res["flatpak:" + f["id"]] = fechar(ev)
    return res


def iniciar_uso(forcar=False):
    with USO_LOCK:
        if USO["estado"] == "running" or (USO["estado"] == "done" and not forcar):
            return
        USO["estado"] = "running"

    def alvo():
        try:
            dados = calcular_uso()
            USO.update({"dados": dados, "estado": "done", "erro": ""})
        except Exception as e:  # noqa: BLE001
            USO.update({"dados": {}, "estado": "done", "erro": str(e)})

    threading.Thread(target=alvo, daemon=True).start()


# ======================================================================
# verificação profunda
# ======================================================================
SCAN_LOCK = threading.Lock()
SCAN_CANCEL = threading.Event()
SCAN = {"state": "idle"}

def está_ocupado():
    """Verifica se há alguma operação crítica em andamento."""
    if SCAN.get("state") == "running":
        return True
    if USO.get("estado") == "running":
        return True
    if HD.get("state") == "running":
        return True
    if ISO.get("state") == "running":
        return True
    return False

RESULTADO = {"key": None, "dados": None}
RESULT_PATHS = {}   # caminho -> id do grupo de duplicados (ou None)
RESULT_GROUPS = {}  # id do grupo -> caminhos
HIST_PATH = DATA_DIR / "scan-history.json"

BIG_N, OLD_N = 60, 40
TIPO_N = 150   # maiores arquivos guardados por tipo (para a lista ao clicar no gráfico)
LIXO_N = 400
LIXO_NODE_MIN = 20 << 20
LIXO_INCOMPLETO = (".part", ".crdownload", ".download", ".partial", ".!qb", ".aria2")
LIXO_TEMP = (".swp", ".swo", ".tmp", "~")
LIXO_INSTALADOR = (".deb", ".rpm", ".msi", ".exe", ".pkg.tar.zst", ".pkg.tar.xz")
# pastas de jogos/Wine: nunca sugerir nada de lá (links e pastas "estranhas" fazem parte do prefixo)
LIXO_SKIP = ("dosdevices", "drive_c", "compatdata", "/pfx", "steamapps", "faugus", "wine", "proton",
             "prefix", "bottles", "lutris", "heroic")
BIG_MIN = 1 << 20
OLD_MIN = 50 << 20
OLD_DIAS = 180
DUP_MIN = 10 << 20
DUP_MAX = 60000
LIMITES_PADRAO = {"dup_min_mb": DUP_MIN >> 20, "big_min_mb": BIG_MIN >> 20,
                  "old_min_mb": OLD_MIN >> 20, "old_dias": OLD_DIAS}
PREFIXOS_SISTEMA = ("/usr", "/etc", "/var", "/opt", "/boot", "/bin", "/sbin", "/lib", "/lib64",
                    "/proc", "/sys", "/dev", "/run", "/srv", "/root")
REAIS = {"ext4", "ext3", "ext2", "btrfs", "xfs", "f2fs", "ntfs", "ntfs3", "fuseblk", "vfat", "exfat", "zfs", "jfs"}

TIPOS = [
    ("video", "Vídeos", "mp4 mkv avi mov webm flv wmv m4v mpg mpeg"),
    ("imagens", "Imagens", "jpg jpeg png gif webp bmp tif tiff svg heic raw cr2 nef psd xcf kra"),
    ("audio", "Músicas e áudio", "mp3 flac wav ogg opus m4a aac wma"),
    ("doc", "Documentos", "pdf doc docx odt xls xlsx ods ppt pptx odp txt epub csv"),
    ("zip", "Arquivos compactados", "zip 7z rar tar gz tgz xz zst bz2 lz4"),
    ("iso", "Imagens de disco e máquinas virtuais", "iso img qcow2 vdi vmdk vhd vhdx"),
    ("pkg", "Instaladores e programas", "appimage deb rpm exe msi apk"),
    ("outros", "Outros", ""),
]
EXT2TIPO = {e: k for k, _, es in TIPOS for e in es.split()}


class Cancelado(Exception):
    pass


class Prog:
    """Progresso de uma etapa, com tempo restante estimado."""

    def __init__(self, medir):
        self.medir = medir
        self.t0 = time.monotonic()
        self.amostras = []
        self.ult = 0.0

    def amostrar(self):
        agora = time.monotonic()
        if agora - self.ult < 1.0:
            return
        self.ult = agora
        feito, total = self.medir()
        if total:
            self.amostras.append((agora, min(0.99, feito / total)))
            del self.amostras[:-30]

    def estado(self):
        feito, total = self.medir()
        agora = time.monotonic()
        dec = agora - self.t0
        frac = min(0.99, feito / total) if total else None
        eta = None
        if frac is not None and dec >= 4 and frac >= 0.005:
            eta = dec * (1 - frac) / frac
            am = [a for a in list(self.amostras) if agora - a[0] <= 20]
            if len(am) >= 3:
                dt, df = am[-1][0] - am[0][0], am[-1][1] - am[0][1]
                if dt >= 3 and df > 0:
                    eta = 0.5 * eta + 0.5 * (1 - frac) * dt / df
        return {"frac": frac, "decorrido": dec, "eta": eta, "feito": feito, "total": total}


class Ctx:
    def __init__(self, raiz, excl, dup, limites=None):
        self.raiz, self.excl, self.dup = raiz, excl, dup
        lim = dict(LIMITES_PADRAO)
        if isinstance(limites, dict):
            lim.update(limites)
        self.dup_min = max(1, int(lim.get("dup_min_mb", 10))) << 20
        self.big_min = max(1, int(lim.get("big_min_mb", 1))) << 20
        self.old_min = max(1, int(lim.get("old_min_mb", 50))) << 20
        self.old_dias = max(1, int(lim.get("old_dias", 180)))
        self.files = self.dirs = self.bytes = self.erros = self.n_cont = 0
        self.cur = raiz
        self.vistos = set()
        self.tipos = {}
        self.por_tipo = {}
        self.big, self.old, self.cands = [], [], []
        self.lixo = []
        self.agora = time.time()
        self.t_old = self.agora - self.old_dias * 86400
        self.prog = None
        self.total_files = self.total_bytes = None
        self.t_varrer = 0.0

    def medir(self):
        if self.total_files:
            return self.files, max(self.total_files, self.files / 0.99)
        if self.total_bytes:
            return self.bytes, max(self.total_bytes, self.bytes / 0.99)
        return self.files, None


def ler_hist():
    d = _ler_json(HIST_PATH, {})
    return d if isinstance(d, dict) else {}


def gravar_hist(key, dados):
    h = ler_hist()
    h[key] = dados
    _gravar_json(HIST_PATH, h)


def caminho_resultado(key):
    seguro = re.sub(r"[^A-Za-z0-9]+", "_", key).strip("_")[:48] or "scan"
    resumo = hashlib.sha256(str(key).encode("utf-8")).hexdigest()[:16]
    return DATA_DIR / f"last-{seguro}-{resumo}.json"


def montagens_excluidas(raiz):
    """Outros discos e sistemas de arquivos virtuais dentro da raiz (não entram na varredura)."""
    montagens = []
    try:
        for ln in open("/proc/mounts"):
            p = ln.split()
            if len(p) >= 3:
                montagens.append((p[0], p[1].replace("\\040", " "), p[2]))
    except OSError:
        return set()
    raiz_n = os.path.realpath(raiz)
    donos = [m for m in montagens if raiz_n == m[1] or (raiz_n + "/").startswith(m[1].rstrip("/") + "/")]
    dono = max(donos, key=lambda m: len(m[1])) if donos else None
    dev_raiz = dono[0] if dono else None
    prefixo = raiz_n.rstrip("/") + "/"
    return {mnt for dev, mnt, fs in montagens
            if mnt != raiz_n and mnt.startswith(prefixo) and (fs not in REAIS or dev != dev_raiz)}


def escopos_info():
    lst = [{"key": "home", "label": "Minha pasta pessoal", "raiz": str(HOME), "tipo": "home", "usado": 0}]
    for d in listar_discos():
        lst.append({"key": "disk:" + d["mount"], "label": d["label"], "raiz": d["mount"],
                    "tipo": "disk", "usado": d["used"], "total": d["total"]})
    for p in ler_config().get("scan_pastas", []):
        if os.path.isdir(p) and all(p != x["raiz"] for x in lst):
            home = str(HOME)
            rotulo = "~" + p[len(home):] if p == home or p.startswith(home + "/") else p
            lst.append({"key": "path:" + p, "label": rotulo, "raiz": p, "tipo": "custom", "usado": 0})
    return lst


def _heap_push(h, item, n):
    if len(h) < n:
        heapq.heappush(h, item)
    elif item[0] > h[0][0]:
        heapq.heapreplace(h, item)


def _lixo_add(ctx, item):
    # nunca lista o que o usuário não pode mover (sistema, outros usuários)
        _heap_push(ctx.lixo, item, LIXO_N)


def _motivo_lixo(nome, caminho, st, agora):
    n = nome.lower()
    dias = (agora - st.st_mtime) / 86400
    if n.endswith(LIXO_INCOMPLETO) and dias >= 3:
        return "Download incompleto"
    if n.endswith(LIXO_TEMP) and dias >= 14:
        return "Arquivo temporário esquecido"
    if nome.startswith(("core", "hs_err_pid")) and (re.fullmatch(r"core(\.\d+)?", nome) or re.fullmatch(r"hs_err_pid\d+\.log", nome)):
        return "Relatório de travamento"
    cl = caminho.lower()
    if n.endswith(LIXO_INSTALADOR) and ("/downloads/" in cl or "/transferências/" in cl) \
            and dias >= (60 if n.endswith((".exe", ".msi")) else 30):
        return "Instalador antigo (já instalou?)"
    return None


def _lixo_flatpak(ctx):
    # dados de apps Flatpak que já foram desinstalados (~/.var/app/<id> ficou para trás)
    if not tem("flatpak"):
        return
    out = run(["flatpak", "list", "--columns=application"], 30)
    instalados = {l.strip() for l in out.splitlines() if re.fullmatch(r"[A-Za-z0-9_.-]+", l.strip())}
    base = HOME / ".var/app"
    if not instalados or not base.is_dir():
        return
    try:
        with os.scandir(base) as it:
            for e in it:
                if e.is_dir(follow_symlinks=False) and e.name not in instalados \
                        and re.fullmatch(r"[A-Za-z0-9_-]+(\.[A-Za-z0-9_-]+)+", e.name):
                    if SCAN_CANCEL.is_set():
                        raise Cancelado()
                    _heap_push(ctx.lixo, (tamanho_dir(e.path), e.path, e.stat().st_mtime,
                                          "Dados de app Flatpak já desinstalado"), LIXO_N)
    except OSError:
        pass


def _contar(raiz, ctx):
    pilha = [raiz]
    while pilha:
        if SCAN_CANCEL.is_set():
            raise Cancelado()
        d = pilha.pop()
        ctx.cur = d
        try:
            with os.scandir(d) as it:
                for e in it:
                    try:
                        if e.is_dir(follow_symlinks=False):
                            if e.path not in ctx.excl and e.name != ".snapshots":
                                pilha.append(e.path)
                            continue
                    except OSError:
                        continue
                    ctx.n_cont += 1
        except OSError:
            pass


def _varrer(path, nome, prof, ctx):
    """Percorre uma pasta. Devolve (tamanho em disco, nó da árvore já enxuto)."""
    if SCAN_CANCEL.is_set():
        raise Cancelado()
    ctx.cur = path
    ctx.dirs += 1
    ctx.prog.amostrar()
    total = soltos = n_ent = 0
    filhos = []
    pula = "/." in (path[len(ctx.raiz):] + "/") or "/node_modules" in path \
        or any(t in path.lower() for t in LIXO_SKIP)
    try:
        it = os.scandir(path)
    except OSError:
        ctx.erros += 1
        return 0, {"n": nome, "s": 0, "c": [], "r": 0, "l": 0}
    with it:
        for e in it:
            n_ent += 1
            try:
                eh_dir = e.is_dir(follow_symlinks=False)
            except OSError:
                continue
            if eh_dir:
                if e.path in ctx.excl or e.name == ".snapshots":
                    continue
                if prof >= 80:
                    ctx.erros += 1
                    continue
                t, nodo = _varrer(e.path, e.name, prof + 1, ctx)
                total += t
                filhos.append(nodo)
                if (e.name == "node_modules" and t >= LIXO_NODE_MIN and not pula
                        and os.path.isfile(os.path.join(path, "package.json"))):
                    try:
                        m = e.stat(follow_symlinks=False).st_mtime
                        mp = os.stat(os.path.join(path, "package.json")).st_mtime
                    except OSError:
                        m = mp = ctx.agora
                    if ctx.agora - max(m, mp) > 60 * 86400:
                        _lixo_add(ctx, (t, e.path, m, "Dependências de projeto parado (o npm baixa de novo)"))
                continue
            ctx.files += 1
            if e.path in ctx.excl:
                continue
            try:
                st = e.stat(follow_symlinks=False)
            except OSError:
                continue
            regular = stat.S_ISREG(st.st_mode)
            if not regular and not stat.S_ISLNK(st.st_mode):
                continue
            if regular and st.st_nlink > 1:
                chave = (st.st_dev, st.st_ino)
                if chave in ctx.vistos:
                    continue
                ctx.vistos.add(chave)
            tam = st.st_blocks * 512
            ctx.bytes += tam
            total += tam
            soltos += tam
            tipo = EXT2TIPO.get(os.path.splitext(e.name)[1][1:].lower(), "outros")
            acc = ctx.tipos.get(tipo)
            if acc is None:
                ctx.tipos[tipo] = [tam, 1]
            else:
                acc[0] += tam
                acc[1] += 1
            if not pula and not e.name.startswith("."):
                if regular:
                    mot = _motivo_lixo(e.name, e.path, st, ctx.agora)
                    if mot:
                        _lixo_add(ctx, (tam, e.path, st.st_mtime, mot))
                elif not os.path.exists(e.path):
                    _lixo_add(ctx, (0, e.path, st.st_mtime, "Atalho quebrado (aponta para algo que não existe mais)"))
            if regular:
                _heap_push(ctx.por_tipo.setdefault(tipo, []), (tam, e.path, st.st_mtime), TIPO_N)
                if tam >= ctx.big_min:
                    _heap_push(ctx.big, (tam, e.path, st.st_mtime), BIG_N)
                    if tam >= ctx.old_min and st.st_mtime < ctx.t_old:
                        _heap_push(ctx.old, (tam, e.path, st.st_mtime), OLD_N)
                if ctx.dup and st.st_size >= ctx.dup_min and len(ctx.cands) < DUP_MAX:
                    ctx.cands.append((st.st_size, e.path))
    if n_ent == 0 and not pula and prof >= 2 and os.path.dirname(path) != str(HOME) and not os.path.islink(path):
        try:
            m = os.stat(path).st_mtime
        except OSError:
            m = ctx.agora
        if ctx.agora - m > 30 * 86400:
            _lixo_add(ctx, (0, path, m, "Pasta vazia"))
    filhos.sort(key=lambda x: -x["s"])
    mant = [f for f in filhos[:12] if f["s"] >= (1 << 20)]
    resto = total - soltos - sum(f["s"] for f in mant)
    return total, {"n": nome, "s": total, "c": mant, "r": max(0, resto), "l": soltos}


def _hash_arquivo(path, limite, contador):
    h = hashlib.blake2b(digest_size=16)
    lido = 0
    with open(path, "rb", buffering=0) as f:
        try:
            os.posix_fadvise(f.fileno(), 0, 0, os.POSIX_FADV_SEQUENTIAL)
        except (AttributeError, OSError):
            pass
        while True:
            if SCAN_CANCEL.is_set():
                raise Cancelado()
            n = 1 << 22
            if limite is not None:
                n = min(n, limite - lido)
            if n <= 0:
                break
            b = f.read(n)
            if not b:
                break
            h.update(b)
            lido += len(b)
            contador[0] += len(b)
            SCAN["fase"]["prog"].amostrar()
        if limite is None:
            try:
                os.posix_fadvise(f.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)
            except (AttributeError, OSError):
                pass
    return h.digest()


def _hash_amostra(path, tam, contador):
    """Triagem rápida: hash de 3 pontos (início, meio e fim), ~192 KB por arquivo.
    Descarta quase todos os falsos candidatos (mesmo tamanho, conteúdo diferente) sem ler o arquivo todo."""
    blk = 65536
    h = hashlib.blake2b(digest_size=16)
    pontos = [0] if tam <= 3 * blk else [0, max(0, tam // 2 - blk // 2), max(0, tam - blk)]
    with open(path, "rb", buffering=0) as f:
        for off in pontos:
            if SCAN_CANCEL.is_set():
                raise Cancelado()
            f.seek(off)
            b = f.read(blk)
            h.update(b)
            contador[0] += len(b)
            SCAN["fase"]["prog"].amostrar()
    return h.digest()


def _achar_duplicados(ctx, fase):
    por_tam = {}
    for tam, p in ctx.cands:
        por_tam.setdefault(tam, []).append(p)
    ctx.cands = []
    grupos = [(t, ps) for t, ps in por_tam.items() if len(ps) > 1]
    cont = [0]
    fase["sub"] = "triagem rápida"
    fase["prog"] = Prog(lambda: (cont[0], sum(len(ps) for _, ps in grupos) * 65536 * 3))
    sub = {}
    for t, ps in grupos:
        for p in ps:
            try:
                sub.setdefault((t, _hash_amostra(p, t, cont)), []).append(p)
            except OSError:
                continue
    cand2 = [(k[0], ps) for k, ps in sub.items() if len(ps) > 1]
    total_b = sum(t * len(ps) for t, ps in cand2)
    cont2 = [0]
    fase["sub"] = "conferindo o conteúdo"
    fase["prog"] = Prog(lambda: (cont2[0], total_b))
    iguais = {}
    for t, ps in cand2:
        for p in ps:
            try:
                iguais.setdefault((t, _hash_arquivo(p, None, cont2)), []).append(p)
            except OSError:
                continue
    res = []
    for (t, _), ps in iguais.items():
        ps = [p for p in ps if os.path.exists(p)]
        if len(ps) > 1:
            res.append((t, sorted(ps)))
    res.sort(key=lambda g: -g[0] * (len(g[1]) - 1))
    return res


def motivo_bloqueio(path):
    """None = dá para mover para a lixeira (se preciso, liberando a escrita de itens que são seus).
    Caso contrário devolve (codigo, explicação em português)."""
    try:
        if not os.path.isabs(path):
            return ("invalido", "Caminho inválido.")
        ap = os.path.abspath(path)
        if len(Path(ap).parts) < 3 or any(ap == p or ap.startswith(p + "/") for p in PREFIXOS_SISTEMA):
            return ("sistema", "Arquivo do sistema: o app não mexe nisso. Use o gerenciador de pacotes ou o terminal como administrador.")
        home = str(HOME)
        if ap.startswith(home + "/"):
            primeiro = ap[len(home) + 1:].split("/", 1)[0]
            if primeiro in (".ssh", ".gnupg"):
                return ("sensivel", "Pasta sensível (chaves e senhas): protegida pelo app.")
            if ap.startswith(home + "/.local/share/Trash/"):
                return ("lixeira", "Este item já está na lixeira.")
        if any(part == ".Trash" or part.startswith(".Trash-") for part in Path(ap).parts):
            return ("lixeira", "Este item já está na lixeira.")
        st = os.lstat(ap)
        if st.st_uid != UID:
            return ("outro_dono", "Pertence a outro usuário (em geral o root): você não tem permissão para movê-lo.")
        pai = os.path.dirname(ap)
        if not os.access(pai, os.W_OK | os.X_OK):
            # a pasta é somente-leitura: se for sua, dá para liberar a escrita só durante a operação
            if os.stat(pai).st_uid != UID:
                return ("pasta_protegida", "A pasta que guarda este item é de outro usuário e não permite gravar nela.")
        return None
    except FileNotFoundError:
        return ("inexistente", "O arquivo já não existe.")
    except OSError as e:
        return ("erro", "Não consegui verificar as permissões: %s" % (e.strerror or e))


def pode_lixeira(path):
    return motivo_bloqueio(path) is None


def _liberar_escrita(p, restaurar, bits=0o300):
    # dá u+wx temporariamente a algo que é seu; guarda o modo original para devolver depois
    try:
        stt = os.lstat(p)
        if stt.st_uid != UID or stat.S_ISLNK(stt.st_mode):
            return
        modo = stat.S_IMODE(stt.st_mode)
        if (modo & bits) != bits:
            os.chmod(p, modo | bits)
            restaurar.append((p, modo))
    except OSError:
        pass


def _liberar_arvore(raiz, restaurar=None):
    # usado só quando a cópia entre discos precisa apagar a origem
    if restaurar is None:
        restaurar = []
    for d, ds, fs in os.walk(raiz):
        _liberar_escrita(d, restaurar)
    return restaurar


def _renomear_liberando(path, dest):
    """Move para a lixeira. Se esbarrar em permissão de item SEU (pasta somente-leitura, comum em Steam/Wine/Flatpak),
    libera a escrita só durante a operação e devolve o modo original."""
    restaurar = []
    try:
        try:
            os.rename(path, dest)
        except PermissionError:
            _liberar_escrita(os.path.dirname(path), restaurar)
            if os.path.isdir(path) and not os.path.islink(path):
                _liberar_escrita(path, restaurar)
            os.rename(path, dest)
        except OSError as e:
            if e.errno != errno.EXDEV:
                raise
            if os.path.isdir(path) and not os.path.islink(path):
                _liberar_arvore(path, restaurar)
            _liberar_escrita(os.path.dirname(path), restaurar)
            shutil.move(path, str(dest))
    finally:
        for p, modo in reversed(restaurar):
            if p == path:
                alvos = [str(dest), p]
            elif p.startswith(str(path).rstrip("/") + "/"):
                alvos = [os.path.join(str(dest), os.path.relpath(p, path)), p]
            else:
                alvos = [p]
            for alvo in alvos:
                try:
                    os.chmod(alvo, modo)
                    break
                except OSError:
                    continue


def _texto_erro_fs(e, path):
    nome = os.path.basename(str(path).rstrip("/")) or str(path)
    c = getattr(e, "errno", None)
    if isinstance(e, PermissionError) or c in (errno.EACCES,):
        return "Sem permissão para mover «%s»: o item ou a pasta dele está protegido (somente leitura ou de outro usuário)." % nome
    if c == errno.EROFS:
        return "Não consegui mover «%s»: o disco está montado como somente leitura." % nome
    if c == errno.EPERM:
        return "Não consegui mover «%s»: o item é protegido (por exemplo, marcado como imutável)." % nome
    if c == errno.EBUSY:
        return "Não consegui mover «%s»: ele está em uso agora." % nome
    if c == errno.ENOSPC:
        return "Não consegui mover «%s»: sem espaço no disco." % nome
    return "Não consegui mover «%s»: %s" % (nome, getattr(e, "strerror", None) or e)


def _unlink_liberando(p):
    # arquivo SEU em pasta somente-leitura (caches de Go, Flatpak...): libera a pasta só por um instante
    restaurar = []
    try:
        _liberar_escrita(os.path.dirname(p), restaurar)
        os.unlink(p)
        return True
    except OSError:
        return False
    finally:
        for q, modo in reversed(restaurar):
            try:
                os.chmod(q, modo)
            except OSError:
                pass


def _montar_resultado(cfg, ctx, arvore, dups, seg):
    def _lib(p):
        b = motivo_bloqueio(p)
        return (True, None) if b is None else (False, b[0])

    def item(t, p, m):
        ok, x = _lib(p)
        d = {"p": p, "s": t, "m": int(m), "t": ok}
        if x:
            d["x"] = x
        return d

    def arq(p, t):
        try:
            m = int(os.lstat(p).st_mtime)
        except OSError:
            m = 0
        ok, x = _lib(p)
        d = {"p": p, "t": ok, "m": m}
        if x:
            d["x"] = x
        return d

    tipos = []
    for k, nome, _ in TIPOS:
        v = ctx.tipos.get(k)
        if v:
            tipos.append({"k": k, "n": nome, "s": v[0], "c": v[1]})
    tipos.sort(key=lambda x: -x["s"])
    grupos, desperdicio, outros_desc = [], 0, 0
    for i, (t, ps) in enumerate(dups or []):
        contrib = t * (len(ps) - 1)
        desperdicio += contrib
        if i < 40:
            grupos.append({"id": i, "size": t, "n": len(ps), "mais": max(0, len(ps) - 10),
                           "arqs": [arq(p, t) for p in ps[:10]]})
        else:
            outros_desc += contrib
    return {"scope": cfg["key"], "label": cfg["label"], "root": cfg["raiz"], "home": str(HOME),
            "quando": int(time.time()), "seg": round(seg, 1), "arquivos": ctx.files, "pastas": ctx.dirs,
            "bytes": ctx.bytes, "erros": ctx.erros, "arvore": arvore,
            "limites": {"dup_min_mb": ctx.dup_min >> 20, "big_min_mb": ctx.big_min >> 20,
                        "old_min_mb": ctx.old_min >> 20, "old_dias": ctx.old_dias},
            "lixo": [dict(item(t, p, m), w=w) for t, p, m, w in sorted(ctx.lixo, reverse=True)],
            "big": [item(*x) for x in sorted(ctx.big, reverse=True)],
            "old": [item(*x) for x in sorted(ctx.old, reverse=True)],
            "tipos": tipos, "dup_ran": dups is not None,
            "tipo_arqs": {k: [item(t, p, m) for t, p, m in sorted(v, reverse=True)]
                          for k, v in ctx.por_tipo.items()},
            "dups": {"grupos": grupos, "desperdicio": desperdicio, "total_grupos": len(dups or []),
                     "outros_grupos": max(0, len(dups or []) - len(grupos)),
                     "outros_desperdicio": outros_desc,
                     "total_arqs": sum(len(ps) for _, ps in (dups or []))}}


def registrar_paths(dados):
    RESULT_PATHS.clear()
    RESULT_GROUPS.clear()
    for it in (dados.get("big", []) + dados.get("old", []) + dados.get("lixo", [])
               + [x for v in (dados.get("tipo_arqs") or {}).values() for x in v]):
        RESULT_PATHS[it["p"]] = None
    for g in dados.get("dups", {}).get("grupos", []):
        RESULT_GROUPS[g["id"]] = [x["p"] for x in g["arqs"]]
        for x in g["arqs"]:
            RESULT_PATHS[x["p"]] = g["id"]


def _worker(cfg):
    key, raiz = cfg["key"], cfg["raiz"]
    sys.setrecursionlimit(max(sys.getrecursionlimit(), 3000))
    t0 = time.monotonic()
    try:
        hist = ler_hist().get(key)
        cfg_l = ler_config()
        excl = set(montagens_excluidas(raiz)) | set(cfg_l.get("exclusoes", [])) | lixeira_caminhos()
        ctx = Ctx(raiz, excl, cfg["dup"], cfg.get("limites") or cfg_l.get("limites"))
        contar = not hist and cfg["tipo"] == "home"
        nomes = (["Contando arquivos"] if contar else []) + ["Verificando arquivos"] \
            + (["Procurando duplicados"] if cfg["dup"] else [])
        SCAN.update({"fases": nomes, "ctx": ctx})
        i = 0
        if contar:
            SCAN["fase"] = {"i": 0, "nome": nomes[0], "sub": "contagem rápida, só para calcular o tempo",
                            "prog": Prog(lambda: (ctx.n_cont, None))}
            _contar(raiz, ctx)
            ctx.total_files = ctx.n_cont
            i = 1
        elif hist and hist.get("files"):
            ctx.total_files = hist["files"]
        elif cfg["tipo"] == "disk":
            ctx.total_bytes = cfg["usado"]
        ctx.prog = Prog(ctx.medir)
        SCAN["fase"] = {"i": i, "nome": "Verificando arquivos", "sub": "", "prog": ctx.prog, "varrer": True}
        t_v = time.monotonic()
        _, arvore = _varrer(raiz, raiz, 0, ctx)
        ctx.t_varrer = time.monotonic() - t_v
        if cfg["tipo"] == "home":
            _lixo_flatpak(ctx)
        dups = None
        if cfg["dup"]:
            fase = {"i": i + 1, "nome": "Procurando duplicados", "sub": "", "prog": Prog(lambda: (0, None))}
            SCAN["fase"] = fase
            dups = _achar_duplicados(ctx, fase)
        dados = _montar_resultado(cfg, ctx, arvore, dups, time.monotonic() - t0)
        _gravar_json(caminho_resultado(key), dados)
        gravar_hist(key, {"files": ctx.files, "bytes": ctx.bytes, "seconds": round(ctx.t_varrer, 1),
                          "total_seconds": dados["seg"], "date": int(time.time())})
        RESULTADO.update({"key": key, "dados": dados})
        registrar_paths(dados)
        SCAN.update({"state": "done", "scope": key})
    except Cancelado:
        SCAN["state"] = "cancelled"
    except Exception as e:  # noqa: BLE001
        SCAN.update({"state": "error", "erro": str(e)})


def scan_iniciar(key, dup):
    esc = next((e for e in escopos_info() if e["key"] == key), None)
    if not esc:
        return {"ok": False, "error": "Local inválido."}
    with SCAN_LOCK:
        if SCAN.get("state") == "running":
            return {"ok": False, "error": "Já existe uma verificação em andamento."}
        SCAN_CANCEL.clear()
        SCAN.update({"state": "running", "key": key, "label": esc["label"], "t0": time.monotonic(),
                     "fases": [], "ctx": None, "erro": "",
                     "fase": {"i": 0, "nome": "Preparando", "sub": "", "prog": Prog(lambda: (0, None))}})
    threading.Thread(target=_worker, args=(dict(esc, dup=bool(dup)),), daemon=True).start()
    return {"ok": True}


def scan_status():
    st = SCAN.get("state", "idle")
    out = {"state": st, "scope": SCAN.get("key"), "erro": SCAN.get("erro", "")}
    if st != "running":
        out["hist"] = ler_hist()
        out["escopos"] = escopos_info()
        return out
    ctx, fase = SCAN.get("ctx"), SCAN["fase"]
    out.update(fase["prog"].estado())
    out.update({"label": SCAN.get("label"), "fases": SCAN.get("fases", []), "fase_i": fase["i"],
                "fase_nome": fase["nome"], "sub": fase.get("sub", ""),
                "total_t": time.monotonic() - SCAN["t0"], "files": 0, "dirs": 0, "bytes": 0, "cur": "", "erros": 0})
    if ctx:
        contando = fase["i"] == 0 and fase["nome"] == "Contando arquivos"
        out.update({"files": ctx.n_cont if contando else ctx.files, "dirs": ctx.dirs, "bytes": ctx.bytes,
                    "cur": ctx.cur, "erros": ctx.erros})
        if fase.get("varrer"):
            out["vel"] = round(ctx.files / max(0.5, out["decorrido"]))
    return out


def scan_resultado(key):
    if RESULTADO["key"] == key and RESULTADO["dados"]:
        return RESULTADO["dados"]
    d = _ler_json(caminho_resultado(key), None)
    if isinstance(d, dict) and d.get("arvore"):
        RESULTADO.update({"key": key, "dados": d})
        registrar_paths(d)
        return d
    return None


def _esquecer_no_resultado(path):
    """Remove o item dos resultados em memória e do arquivo salvo (depois de ir para a lixeira)."""
    dados = RESULTADO.get("dados")
    if not isinstance(dados, dict):
        return {}
    gid = RESULT_PATHS.get(path)
    for chave in ("lixo", "big", "old"):
        dados[chave] = [x for x in dados.get(chave, []) if x.get("p") != path]
    for k, v in list((dados.get("tipo_arqs") or {}).items()):
        dados["tipo_arqs"][k] = [x for x in v if x.get("p") != path]
    dups = dados.setdefault("dups", {"grupos": []})
    grupos = []
    for g in dups.get("grupos", []):
        tinha = any(a.get("p") == path for a in g.get("arqs", []))
        n = int(g.get("n", len(g.get("arqs", []))))
        if tinha and n > 1:
            dups["desperdicio"] = max(0, int(dups.get("desperdicio", 0)) - int(g.get("size", 0)))
        g["arqs"] = [a for a in g.get("arqs", []) if a.get("p") != path]
        if tinha:
            n = max(0, n - 1)
            dups["total_arqs"] = max(0, int(dups.get("total_arqs", 0)) - 1)
        g["n"] = n
        g["mais"] = max(0, n - len(g["arqs"]))
        if n > 1:
            grupos.append(g)
        elif tinha:
            dups["total_grupos"] = max(0, int(dups.get("total_grupos", 0)) - 1)
    dups["grupos"] = grupos
    try:
        if dados.get("scope"):
            _gravar_json(caminho_resultado(dados["scope"]), dados)
    except OSError:
        pass
    registrar_paths(dados)
    return {"grupos": len(grupos), "desperdicio": int(dups.get("desperdicio", 0)),
            "total_grupos": int(dups.get("total_grupos", 0)),
            "total_arqs": int(dups.get("total_arqs", 0))}


# ======================================================================
# lixeira padrão (restaurável) e histórico
# ======================================================================
_TRASH_CACHE = {"t": 0.0, "v": set()}


def _trash_bases(existentes=True):
    bases = []

    def add(b):
        b = Path(b)
        if b not in bases:
            bases.append(b)

    add(HOME / ".local/share/Trash")
    vistos = set()
    try:
        linhas = open("/proc/mounts").read().splitlines()
    except OSError:
        linhas = []
    for ln in linhas:
        p = ln.split()
        if len(p) < 2:
            continue
        try:
            mnt = Path(p[1].replace("\\040", " "))
        except (ValueError, OSError):
            continue
        if mnt in vistos or len(mnt.parts) < 1:
            continue
        vistos.add(mnt)
        if mnt != Path("/"):
            add(mnt / ".Trash" / str(UID))
            add(mnt / f".Trash-{UID}")
    if existentes:
        return [b for b in bases if (b / "files").is_dir() and (b / "info").is_dir()]
    return bases



def lixeira_caminhos():
    """Pastas da lixeira do sistema: ficam fora da verificação (o que já foi jogado fora não é "espaço usado")."""
    agora = time.time()
    if agora - _TRASH_CACHE["t"] < 30:
        return set(_TRASH_CACHE["v"])
    v = set()
    for b in _trash_bases(False):
        v.add(str(b / "files"))
        v.add(str(b / "info"))
    _TRASH_CACHE.update({"t": agora, "v": v})
    return v


def _tamanho_lixeira(path):
    try:
        st = os.lstat(path)
    except OSError:
        return 0
    if stat.S_ISDIR(st.st_mode):
        return int(tamanho_dir(path))
    return int(st.st_blocks * 512)


def _trash_id(info):
    return hashlib.sha256(str(Path(info).resolve()).encode("utf-8", "surrogateescape")).hexdigest()[:24]


def _ler_trashinfo(info):
    try:
        txt = Path(info).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    if "[Trash Info]" not in txt:
        return None
    d = {}
    for ln in txt.splitlines():
        if "=" in ln:
            k, v = ln.split("=", 1)
            d[k.strip()] = v.strip()
    orig = d.get("Path", "")
    if not orig:
        return None
    if orig.startswith("file://"):
        orig = urlparse(orig).path
    try:
        orig = os.fsdecode(unquote_to_bytes(orig))
    except Exception:  # noqa: BLE001
        pass
    quando = 0
    try:
        quando = int(datetime.fromisoformat(d.get("DeletionDate", "")).timestamp())
    except (TypeError, ValueError):
        try:
            quando = int(Path(info).stat().st_mtime)
        except OSError:
            quando = 0
    return {"orig": orig, "when": quando}


def lixeira_entradas():
    saida = []
    for base in _trash_bases():
        files, info = base / "files", base / "info"
        try:
            infos = list(info.glob("*.trashinfo"))
        except OSError:
            continue
        for inf in infos:
            dados = _ler_trashinfo(inf)
            if not dados:
                continue
            nome = inf.name[:-len(".trashinfo")]
            alvo = files / nome
            if not os.path.lexists(alvo):
                continue
            saida.append({"id": _trash_id(inf), "name": os.path.basename(dados["orig"]) or nome,
                          "orig": dados["orig"], "trash": str(alvo), "info": str(inf),
                          "size": _tamanho_lixeira(alvo), "when": int(dados["when"]),
                          "exists": True})
    saida.sort(key=lambda x: -x["when"])
    return saida


def _trash_destino(path):
    """Escolhe a lixeira do mesmo sistema de arquivos e cria files/ e info/."""
    alvo = Path(os.path.abspath(path))
    try:
        mesmo_home = os.stat(alvo).st_dev == os.stat(HOME).st_dev
    except OSError:
        mesmo_home = False
    if mesmo_home:
        base = HOME / ".local/share/Trash"
    else:
        mnt = Path(_montagem_de(alvo))
        if not os.access(mnt, os.W_OK | os.X_OK):
            raise RuntimeError("Não há uma lixeira gravável neste disco.")
        if (mnt / ".Trash").is_dir():
            base = mnt / ".Trash" / str(UID)
        else:
            base = mnt / f".Trash-{UID}"
    files, info = base / "files", base / "info"
    _garantir_dir_privado(base)
    _garantir_dir_privado(files)
    _garantir_dir_privado(info)
    return base, files, info


def _trash_nome(files, info, path):
    nome = os.path.basename(os.path.abspath(path).rstrip("/")) or "arquivo"
    nome = re.sub(r"[\x00-\x1f/]", "_", nome)[:180] or "arquivo"
    candidato, i = nome, 0
    while (os.path.lexists(files / candidato)
           or os.path.lexists(info / (candidato + ".trashinfo"))):
        i += 1
        candidato = f"{nome}.{i}"
        if i > 999:
            raise RuntimeError("Não consegui escolher um nome livre na lixeira.")
    return candidato


def _historico_lixeira_add(orig, trash, info, size, scope="", gid=None):
    h = _ler_json(TRASH_HIST, [])
    if not isinstance(h, list):
        h = []
    h.append({"id": _trash_id(info), "orig": str(orig), "trash": str(trash), "info": str(info),
              "size": int(size), "t": int(time.time()), "scope": str(scope or ""), "gid": gid})
    try:
        _gravar_json(TRASH_HIST, h[-2000:])
    except OSError:
        pass


def _mover_para_lixeira_impl(path):
    if path not in RESULT_PATHS:
        raise RuntimeError("Este arquivo não está na lista da última verificação.")
    b = motivo_bloqueio(path)
    if b is not None:
        raise RuntimeError(b[1])
    if not os.path.lexists(path):
        raise RuntimeError("O arquivo já não existe.")
    gid = RESULT_PATHS[path]
    if gid is not None:
        g = next((x for x in RESULTADO.get("dados", {}).get("dups", {}).get("grupos", [])
                  if x.get("id") == gid), None)
        if g and int(g.get("n", len(g.get("arqs", [])))) <= 1:
            raise RuntimeError("Esta é a última cópia: ela precisa ficar.")
    tamanho = _tamanho_lixeira(path)
    if DRY:
        return {"ok": True, "dry": True, "size": tamanho, "dups": None}
    base, files, info = _trash_destino(path)
    nome = _trash_nome(files, info, path)
    dest, inf = files / nome, info / (nome + ".trashinfo")
    agora = datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
    texto = ("[Trash Info]\n"
             f"Path={quote(os.fsencode(os.path.abspath(path)), safe='/')}\n"
             f"DeletionDate={agora}\n")
    tmp = inf.with_name(inf.name + ".tmp")
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(texto)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, 0o600)
        os.replace(tmp, inf)
        _renomear_liberando(path, dest)
    except Exception:
        # se a cópia entre discos falhou no meio, não deixa pedaços na lixeira (o original continua no lugar)
        if os.path.lexists(path) and os.path.lexists(dest):
            try:
                if os.path.isdir(dest) and not os.path.islink(dest):
                    _liberar_arvore(dest)
                    shutil.rmtree(dest, ignore_errors=True)
                else:
                    os.unlink(dest)
            except OSError:
                pass
        for x in (tmp, inf):
            try:
                x.unlink()
            except OSError:
                pass
        raise
    dados = RESULTADO.get("dados") or {}
    _historico_lixeira_add(path, dest, inf, tamanho, dados.get("scope", ""), gid)
    RESULT_PATHS.pop(path, None)
    resumo = _esquecer_no_resultado(path)
    return {"ok": True, "dry": False, "size": tamanho, "trash": str(dest), "id": _trash_id(inf), "dups": resumo}


def mover_para_lixeira(path):
    try:
        return _mover_para_lixeira_impl(path)
    except RuntimeError:
        raise
    except OSError as e:
        raise RuntimeError(_texto_erro_fs(e, path)) from e


def restaurar_lixeira(item_id):
    item = next((x for x in lixeira_entradas() if x["id"] == item_id), None)
    if not item:
        raise RuntimeError("Este item já não está na lixeira.")
    orig = os.path.abspath(item["orig"])
    if len(Path(orig).parts) < 3 or any(orig == p or orig.startswith(p + "/") for p in PREFIXOS_SISTEMA):
        raise RuntimeError("O local original não pode ser restaurado por aqui.")
    if os.path.lexists(orig):
        raise RuntimeError("Já existe um arquivo nesse local. Mova ou renomeie o outro antes de restaurar.")
    pai = os.path.dirname(orig)
    if not os.path.isdir(pai):
        raise RuntimeError("A pasta original não existe ou você não pode escrever nela.")
    try:
        dono_pai = os.stat(pai).st_uid
    except OSError:
        raise RuntimeError("A pasta original não existe ou você não pode escrever nela.")
    if not os.access(pai, os.W_OK | os.X_OK) and dono_pai != UID:
        raise RuntimeError("A pasta original não existe ou você não pode escrever nela.")
    if DRY:
        return {"ok": True, "dry": True, "path": orig}
    # pasta somente-leitura (Steam/Proton/Flatpak/Wine): libera a escrita só durante a restauração
    restaurar = []
    _liberar_escrita(pai, restaurar)
    try:
        try:
            os.rename(item["trash"], orig)
        except OSError:
            shutil.move(item["trash"], orig)
    finally:
        for p, modo in reversed(restaurar):
            try:
                os.chmod(p, modo)
            except OSError:
                pass
    try:
        os.unlink(item["info"])
    except OSError:
        pass
    h = _ler_json(TRASH_HIST, [])
    if isinstance(h, list):
        for x in h:
            if isinstance(x, dict) and x.get("trash") == item["trash"]:
                x["restaurado"] = int(time.time())
        try:
            _gravar_json(TRASH_HIST, h[-2000:])
        except OSError:
            pass
    return {"ok": True, "path": orig}


def esvaziar_lixeira():
    total, erros = 0, []
    for base in _trash_bases():
        files, info = base / "files", base / "info"
        try:
            entradas = list(files.iterdir())
        except OSError:
            entradas = []
        for e in entradas:
            try:
                total += _tamanho_lixeira(e)
                if DRY:
                    continue
                if e.is_dir(follow_symlinks=False):
                    shutil.rmtree(e)
                else:
                    e.unlink()
            except OSError as exc:
                erros.append(f"{e.name}: {exc}")
                continue
            # só remove o registro do item que foi realmente apagado (evita arquivo órfão em files/)
            try:
                (info / (e.name + ".trashinfo")).unlink()
            except OSError:
                pass
    return {"freed": total, "erros": erros}
def scan_abrir(path):
    dados = RESULTADO["dados"]
    if not dados:
        raise RuntimeError("Sem resultado.")
    raiz = os.path.realpath(dados["root"])
    rp = os.path.realpath(path)
    if not (rp == raiz or (rp + "/").startswith(raiz.rstrip("/") + "/")):
        raise RuntimeError("Fora da pasta verificada.")
    if not tem("xdg-open"):
        raise RuntimeError("xdg-open não encontrado.")
    d = rp if os.path.isdir(rp) else os.path.dirname(rp)
    subprocess.Popen(["xdg-open", d], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


# ======================================================================
# servidor
# ======================================================================
# ======================================================================
# integridade do HD/SSD: autodiagnóstico SMART + leitura de blocos
# (SOMENTE LEITURA: o disco é aberto com O_RDONLY, nada é gravado)
# ======================================================================
HD_CELLS = 800
HD_COLS = 40
HD = {"state": "idle"}
HD_LOCK = threading.RLock()
HD_CANCEL_FILE = str(PRIVATE_TMP / ("hd-cancel-%d" % os.getpid()))
HELPER_BIN = "/usr/lib/linux-clean-space/helper"

# Roda como root via pkexec (python3 -c). Valida o dispositivo, lê o SMART e percorre o disco.
HD_HELPER = r"""
import sys, os, re, json, time, mmap, subprocess
dev, mode, nc, cancel = sys.argv[1], sys.argv[2], int(sys.argv[3]), sys.argv[4]
name = os.path.basename(dev)
if (not re.fullmatch('sd[a-z]+|vd[a-z]+|nvme[0-9]+n[0-9]+|mmcblk[0-9]+', name)
        or os.path.realpath(dev) != '/dev/' + name or not os.path.exists('/sys/block/' + name)):
    print('E dispositivo invalido', flush=True)
    sys.exit(2)

def smart(extra):
    try:
        r = subprocess.run(['smartctl', '-a', '-j'] + extra + [dev], capture_output=True, text=True, timeout=90)
        return json.loads(r.stdout)
    except Exception:
        return None

d = smart([])
if not d or 'smart_status' not in d:
    d2 = smart(['-d', 'sat'])
    if d2 and 'smart_status' in d2:
        d = d2
print('S ' + json.dumps(d or {}, separators=(',', ':')), flush=True)

CH = 1 << 20
direct = True
try:
    fd = os.open(dev, os.O_RDONLY | getattr(os, 'O_DIRECT', 0))
except OSError:
    direct = False
    try:
        fd = os.open(dev, os.O_RDONLY)
    except OSError as e:
        print('E nao foi possivel abrir o disco: %s' % e, flush=True)
        sys.exit(3)
size = os.lseek(fd, 0, os.SEEK_END)
size -= size % 4096
if size < 4096:
    print('E tamanho do disco invalido', flush=True)
    sys.exit(4)
cell = max(CH, (size // nc) // 4096 * 4096)
nc = (size + cell - 1) // cell
print('I ' + json.dumps({'size': size, 'cells': nc, 'cell': cell, 'direct': direct}), flush=True)
buf = mmap.mmap(-1, CH)
mv = memoryview(buf)
for i in range(nc):
    start = i * cell
    end = min(size, start + cell)
    stop = end if mode == 'deep' else min(end, start + 2 * CH)
    st, got, tt, off = 1, 0, 0.0, start
    while off < stop:
        ln = min(CH, stop - off)
        ln -= ln % 4096
        if ln <= 0:
            break
        t = time.monotonic()
        try:
            r = os.preadv(fd, [mv[:ln]], off)
        except OSError:
            r = 0
        dt = time.monotonic() - t
        tt += dt
        if r < ln:
            r -= r % 4096
        if r <= 0:
            r = ln
            st = 3
        elif st == 1 and dt > 2.0 and i > 0:
            st = 2
        got += r
        off += r
        if os.path.exists(cancel):
            print('X', flush=True)
            sys.exit(0)
    print('R %d %d %d %.3f' % (i, st, got, tt), flush=True)
print('D', flush=True)
"""


def hd_listar():
    out = run(["lsblk", "-dnb", "-P", "-o", "NAME,SIZE,TYPE,ROTA,MODEL,TRAN"], 15)
    discos = []
    for ln in out.splitlines():
        d = dict(re.findall(r'(\w+)="([^"]*)"', ln))
        nome = d.get("NAME", "")
        if d.get("TYPE") != "disk" or not re.fullmatch(r"sd[a-z]+|vd[a-z]+|nvme\d+n\d+|mmcblk\d+", nome):
            continue
        if nome.startswith("nvme"):
            tipo = "NVMe"
        elif nome.startswith("mmcblk"):
            tipo = "Cartão"
        else:
            tipo = "HD" if d.get("ROTA") == "1" else "SSD"
        try:
            tam = int(d.get("SIZE", "0"))
        except ValueError:
            tam = 0
        if tam <= 0:
            continue
        discos.append({"dev": "/dev/" + nome, "nome": nome, "size": tam, "tipo": tipo,
                       "modelo": d.get("MODEL", "").strip(), "tran": d.get("TRAN", "")})
    return discos


def hd_resumo_smart(d):
    if not isinstance(d, dict) or "smart_status" not in d:
        return {"ok": False}
    attrs = {a.get("id"): a for a in (d.get("ata_smart_attributes") or {}).get("table", [])}

    def raw(i):
        a = attrs.get(i)
        return a["raw"]["value"] if a and isinstance(a.get("raw"), dict) else None

    nv = d.get("nvme_smart_health_information_log")
    ssd = nv is not None or d.get("rotation_rate") == 0
    passou = (d.get("smart_status") or {}).get("passed")
    temp = (d.get("temperature") or {}).get("current")
    horas = (d.get("power_on_time") or {}).get("hours")
    ciclos = d.get("power_cycle_count")
    realoc, pend, offl, crc = raw(5), raw(197), raw(198), raw(199)
    vida, merr = None, None
    if nv:
        usado = nv.get("percentage_used")
        if isinstance(usado, int):
            vida = max(0, 100 - usado)
        merr = nv.get("media_errors")
    else:
        for i in (231, 233, 177):
            if i in attrs and isinstance(attrs[i].get("value"), int):
                vida = attrs[i]["value"]
                break
    if not ssd:
        vida = None
    ordem = {"ok": 0, "atencao": 1, "risco": 2}
    nivel, avisos = "ok", []

    def aviso(n, msg):
        nonlocal nivel
        avisos.append(msg)
        if ordem[n] > ordem[nivel]:
            nivel = n

    if passou is False:
        aviso("risco", "O próprio disco diz que está falhando (autodiagnóstico SMART reprovado). Faça backup agora.")
    if pend:
        aviso("atencao", f"{pend} setor(es) pendente(s): o disco teve dificuldade para ler e ainda não resolveu.")
    if offl:
        aviso("atencao", f"{offl} setor(es) sem conserto: áreas que o disco não consegue mais ler.")
    if realoc:
        aviso("atencao", f"{realoc} setor(es) já foram trocados por reservas. Se o número crescer, o disco está se desgastando.")
    if vida is not None and vida <= 10:
        aviso("atencao", f"Vida útil restante estimada em {vida}%. Planeje a troca do SSD.")
    if merr:
        aviso("atencao", f"O NVMe registrou {merr} erro(s) de mídia.")
    if nv and nv.get("critical_warning"):
        aviso("risco", "O NVMe emitiu um alerta crítico.")
    itens = [["Autodiagnóstico (SMART)", "Aprovado" if passou else ("REPROVADO" if passou is False else "Sem resposta")]]
    if temp is not None:
        itens.append(["Temperatura", f"{temp} °C"])
    if horas is not None:
        itens.append(["Tempo ligado", f"{horas:,} h (cerca de {horas // 24} dias)".replace(",", ".")])
    if ciclos is not None:
        itens.append(["Vezes que foi ligado", str(ciclos)])
    if realoc is not None:
        itens.append(["Setores trocados por reservas", str(realoc)])
    if pend is not None:
        itens.append(["Setores pendentes", str(pend)])
    if offl is not None:
        itens.append(["Setores sem conserto", str(offl)])
    if crc is not None:
        itens.append(["Erros no cabo/conexão (CRC)", str(crc)])
    if merr is not None:
        itens.append(["Erros de mídia (NVMe)", str(merr)])
    if vida is not None:
        itens.append(["Vida útil restante", f"{vida}%"])
    titulo = {"ok": "Saudável", "atencao": "Atenção", "risco": "Risco de falha"}[nivel]
    return {"ok": True, "nivel": nivel, "titulo": titulo, "avisos": avisos, "itens": itens,
            "modelo": d.get("model_name", ""),
            "num": {"passou": passou, "realoc": realoc or 0, "pend": pend or 0, "offl": offl or 0,
                    "merr": merr or 0, "ssd": bool(ssd)}}


def _hd_worker(dev, mode):
    try:
        if os.path.exists(HD_CANCEL_FILE):
            os.unlink(HD_CANCEL_FILE)
    except OSError:
        pass
    cmd = (["pkexec", HELPER_BIN, "hd", dev, mode, str(HD_CELLS), HD_CANCEL_FILE]
           if os.path.isfile(HELPER_BIN) and os.access(HELPER_BIN, os.X_OK)
           else ["pkexec", "python3", "-c", HD_HELPER, dev, mode, str(HD_CELLS), HD_CANCEL_FILE])
    ultima = ""
    try:
        p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                             text=True, env=ENV)
        for ln in p.stdout:
            ln = ln.rstrip("\n")
            try:
                if ln.startswith("S "):
                    smart = hd_resumo_smart(json.loads(ln[2:]))
                    with HD_LOCK:
                        HD["smart"] = smart
                elif ln.startswith("I "):
                    i = json.loads(ln[2:])
                    with HD_LOCK:
                        HD.update({"size": i["size"], "nc": i["cells"], "cell": i["cell"], "direct": i["direct"],
                                   "cells": bytearray(i["cells"]), "t0": time.monotonic()})
                elif ln.startswith("R "):
                    _, idx, s, b, t = ln.split()
                    idx, s, b, t = int(idx), int(s), int(b), float(t)
                    with HD_LOCK:
                        if len(HD.get("cells") or b"") > idx:
                            HD["cells"][idx] = s
                        HD["done"] = HD.get("done", 0) + 1
                        HD["bytes"] = HD.get("bytes", 0) + b
                        HD["rt"] = HD.get("rt", 0.0) + t
                        HD["cur"] = idx
                        if t > 0 and b > 0:
                            v = b / t / 1e6
                            HD["vel"] = v if not HD.get("vel") else HD["vel"] * 0.8 + v * 0.2
                elif ln.startswith("E "):
                    with HD_LOCK:
                        HD["erro"] = ln[2:]
                elif ln == "X":
                    with HD_LOCK:
                        HD["cancelado"] = True
                elif ln:
                    ultima = ln
            except (ValueError, KeyError, IndexError):
                continue
        rc = p.wait()
        with HD_LOCK:
            if HD.get("cancelado"):
                HD["state"] = "cancelled"
            elif rc in (126, 127):
                HD.update({"state": "error", "erro": "Autorização cancelada ou negada."})
            elif HD.get("erro") or rc != 0:
                HD.update({"state": "error", "erro": HD.get("erro") or ultima[-200:] or "A verificação falhou."})
            else:
                HD["state"] = "done"
    except Exception as e:  # noqa: BLE001
        with HD_LOCK:
            HD.update({"state": "error", "erro": str(e)})
    finally:
        try:
            os.unlink(HD_CANCEL_FILE)
        except OSError:
            pass


def hd_iniciar(dev, mode):
    d = next((x for x in hd_listar() if x["dev"] == dev), None)
    if not d or mode not in ("basic", "deep"):
        return {"ok": False, "error": "Disco inválido."}
    if not tem("pkexec"):
        return {"ok": False, "error": "pkexec não encontrado (instale o pacote polkit)."}
    with SCAN_LOCK:
        with HD_LOCK, ISO_LOCK:
            if HD.get("state") == "running" or ISO.get("state") == "running":
                return {"ok": False, "error": "Já existe uma verificação em andamento."}
            HD.clear()
            HD.update({"state": "running", "dev": dev, "nome": d["nome"], "tipo": d["tipo"], "modelo": d["modelo"],
                       "mode": mode, "tam_disco": d["size"], "nc": 0, "cells": bytearray(), "done": 0, "bytes": 0,
                       "rt": 0.0, "cur": -1, "vel": 0.0, "t0": time.monotonic(), "smart": None, "erro": ""})
    threading.Thread(target=_hd_worker, args=(dev, mode), daemon=True).start()
    return {"ok": True}


def hd_cancelar():
    with HD_LOCK:
        if HD.get("state") != "running":
            return {"ok": True}
    _touch_cancel(HD_CANCEL_FILE)
    return {"ok": True}


def hd_status():
    with HD_LOCK:
        st = HD.get("state", "idle")
        if st == "idle":
            return {"state": "idle"}
        d = dict(HD)
        d["cells"] = bytes(HD.get("cells") or b"")
        if st != "running" and not d.get("t_fim"):
            d["t_fim"] = time.monotonic()
            HD["t_fim"] = d["t_fim"]
    cells = d["cells"]
    nc, done = d.get("nc", 0), d.get("done", 0)
    cell = d.get("cell", 0)
    bad = sum(1 for c in cells if c == 3)
    slow = sum(1 for c in cells if c == 2)
    t = (d.get("t_fim") or time.monotonic()) - d.get("t0", time.monotonic())
    eta = None
    if st == "running" and done > 2 and d.get("rt"):
        eta = d["rt"] / done * (nc - done)
    out = {"state": st, "dev": d.get("dev"), "nome": d.get("nome"), "tipo": d.get("tipo"),
            "modelo": d.get("modelo"), "mode": d.get("mode"), "cols": HD_COLS, "cells": "".join(map(str, cells)),
            "nc": nc, "done": done, "cell": cell, "cur": d.get("cur", -1), "size": d.get("size", 0),
            "bytes": d.get("bytes", 0), "vel": round(d.get("vel", 0.0), 1), "pos": min(d.get("size", 0), done * cell),
            "bad": bad, "slow": slow, "t": round(t), "eta": eta, "smart": d.get("smart"),
            "smart_hist": smart_historico(str(d.get("dev") or "")),
            "erro": d.get("erro", ""), "direct": d.get("direct", True)}
    if st != "running" and out.get("smart") is not None:
        out["diag"] = hd_diagnostico(out)
    return out


# ======================================================================
# recomendação e isolamento de blocos defeituosos (bad blocks)
# ======================================================================
ISO = {"state": "idle"}
ISO_LOCK = threading.RLock()
ISO_CANCEL_FILE = str(PRIVATE_TMP / ("iso-cancel-%d" % os.getpid()))
RE_PART = r"sd[a-z]+[0-9]+|vd[a-z]+[0-9]+|nvme[0-9]+n[0-9]+p[0-9]+|mmcblk[0-9]+p[0-9]+"
# pontos de montagem do sistema: partição montada em qualquer um deles NUNCA é formatada
MONTAGENS_PROTEGIDAS = ("/", "/home", "/boot", "/boot/efi", "/efi", "/usr", "/var", "/etc", "/opt", "/srv", "/root", "/nix")


ISO_REG = DATA_DIR / "isolamentos.json"


def iso_registro():
    """Isolamentos já concluídos, indexados pelo UUID do ext4 criado pelo mkfs."""
    d = _ler_json(ISO_REG, {})
    return d if isinstance(d, dict) else {}


def _uuid_fs(part):
    for _ in range(6):  # o udev pode demorar um instante para enxergar o sistema de arquivos novo
        u = (run(["lsblk", "-dno", "UUID", part], 10) or "").strip()
        if u:
            return u
        time.sleep(0.5)
    return ""


def iso_registrar(part, nome, mapeados, encontrados):
    """Guarda que a partição foi isolada. A chave é o UUID do ext4 novo: se alguém reformatar a
    partição depois, o UUID muda e o registro deixa de valer sozinho."""
    uuid = _uuid_fs(part)
    if not uuid:
        return
    reg = iso_registro()
    reg[uuid] = {"quando": datetime.now().isoformat(timespec="seconds"), "nome": nome,
                 "mapeados": mapeados, "encontrados": encontrados}
    _gravar_json(ISO_REG, reg)


def hd_diagnostico(st):
    """Decide se mostra o painel de isolamento e com que gravidade. None = disco saudável (nada a mostrar)."""
    sm = st.get("smart") or {}
    n = sm.get("num") or {}
    cells = st.get("cells") or ""
    nc, done = st.get("nc", 0), st.get("done", 0)
    bad_idx = [i for i, c in enumerate(cells) if c == "3"]
    bad = len(bad_idx)
    pend, offl, realoc, merr = n.get("pend", 0), n.get("offl", 0), n.get("realoc", 0), n.get("merr", 0)
    reprovado = n.get("passou") is False
    if not (bad or pend or offl or realoc or merr or reprovado):
        return None
    grupos = sum(1 for k, i in enumerate(bad_idx) if k == 0 or i != bad_idx[k - 1] + 1)
    motivos = []
    if reprovado:
        motivos.append("o autodiagnóstico SMART foi reprovado")
    if bad >= 10 or grupos >= 4:
        motivos.append(f"{bad} blocos com falha espalhados pelo disco")
    if pend + offl >= 50:
        motivos.append(f"{pend + offl} setores pendentes ou sem conserto")
    if realoc >= 200:
        motivos.append(f"{realoc} setores já trocados por reservas")
    if merr >= 10:
        motivos.append(f"{merr} erros de mídia")
    grave = bool(motivos)
    dados = {"nivel": "grave" if grave else "leve", "bad": bad, "grupos": grupos, "pend": pend, "offl": offl,
             "realoc": realoc, "motivos": motivos, "ssd": bool(n.get("ssd")), "inicio_gb": None}
    try:  # partições deste disco que já foram isoladas (o app lembra, mesmo com SMART igual)
        dados["isoladas"] = [{**x["isolada"], "nome": x["nome"]} for x in hd_particoes(st.get("dev") or "")
                             if isinstance(x.get("isolada"), dict)]
    except Exception:  # noqa: BLE001
        dados["isoladas"] = []
    # falhas só no começo do disco (e varredura completa): sugere pular os primeiros X GB no particionamento
    cell = st.get("cell", 0)
    if bad and st.get("state") == "done" and st.get("mode") == "deep" and nc and cell:
        limite = max(3, -(-nc // 10))
        if bad_idx[-1] < limite:
            dados["inicio_gb"] = max(1, -(-((bad_idx[-1] + 2) * cell) // 10**9))
    return dados


def hd_particoes(dev):
    """Partições do disco, marcando as que estão em uso pelo sistema (não podem ser formatadas)."""
    if not any(x["dev"] == dev for x in hd_listar()):
        return []
    try:
        j = json.loads(run(["lsblk", "-J", "-b", "-o", "NAME,PATH,SIZE,FSTYPE,LABEL,TYPE,MOUNTPOINTS,UUID", dev], 15) or "{}")
    except ValueError:
        return []
    swaps = set()
    try:
        with open("/proc/swaps", encoding="utf-8") as f:
            swaps = {ln.split()[0] for ln in f.read().splitlines()[1:] if ln.strip()}
    except OSError:
        pass
    out = []
    reg = iso_registro()
    for disco in j.get("blockdevices", []):
        for f in disco.get("children") or []:
            nome = f.get("name", "")
            if f.get("type") != "part" or not re.fullmatch(RE_PART, nome):
                continue
            mps = [m for m in (f.get("mountpoints") or []) if m]
            motivo = ""
            if f.get("path") in swaps or "[SWAP]" in mps:
                motivo = "é a memória de troca (swap) do sistema"
            elif any(m in MONTAGENS_PROTEGIDAS for m in mps):
                motivo = "está em uso pelo sistema (" + ", ".join(m for m in mps if m in MONTAGENS_PROTEGIDAS) + ")"
            elif f.get("children"):
                motivo = "está em uso por outro dispositivo (LVM/RAID/criptografia)"
            out.append({"dev": f.get("path") or "/dev/" + nome, "nome": nome, "size": int(f.get("size") or 0),
                        "fs": f.get("fstype") or "", "label": f.get("label") or "", "mounts": mps,
                        "bloqueada": bool(motivo), "motivo": motivo,
                        "isolada": reg.get(f.get("uuid") or "") if f.get("uuid") else None})
    return out


# Roda como root via pkexec. Revalida TUDO por conta própria (não confia no que o app mandou):
# nome da partição, não ser a do sistema/swap/LVM, desmonta e só então roda mkfs.ext4 -c.
ISO_HELPER = r"""
import sys, os, re, subprocess, threading, time
part, label, cancel = sys.argv[1], sys.argv[2], sys.argv[3]
PROT = %s
name = os.path.basename(part)
def fim(msg, code):
    print('E ' + msg, flush=True); sys.exit(code)
if (not re.fullmatch(r'%s', name) or os.path.realpath(part) != '/dev/' + name
        or not os.path.exists('/sys/class/block/' + name)):
    fim('particao invalida', 2)
if not re.fullmatch(r'[A-Za-z0-9 ._-]{0,16}', label):
    label = ''
if os.listdir('/sys/class/block/%%s/holders' %% name):
    fim('a particao esta em uso por outro dispositivo (LVM/RAID/criptografia)', 3)
try:
    if part in open('/proc/swaps').read().split():
        fim('a particao e uma area de troca (swap) ativa', 3)
except OSError:
    pass
rdev = os.stat(part).st_rdev
mm = '%%d:%%d' %% (os.major(rdev), os.minor(rdev))
mps = []
for ln in open('/proc/self/mountinfo'):
    f = ln.split()
    if f[2] == mm:
        mps.append(f[4].encode().decode('unicode_escape'))
for m in mps:
    if m in PROT:
        fim('a particao esta montada em ' + m + ' (em uso pelo sistema); operacao bloqueada', 3)
for m in sorted(mps, key=len, reverse=True):
    print('T Desmontando ' + m, flush=True)
    r = subprocess.run(['umount', m], capture_output=True, text=True)
    if r.returncode != 0:
        fim('nao foi possivel desmontar ' + m + ': ' + (r.stderr.strip()[-120:] or 'em uso') + '. Feche os programas que usam a particao.', 4)
rdev = os.stat(part).st_rdev
for ln in open('/proc/self/mountinfo'):
    f = ln.split()
    if f[2] == mm:
        fim('a particao continua montada', 4)
print('T Procurando blocos defeituosos e formatando', flush=True)
env = dict(os.environ, LC_ALL='C', LANG='C')
cmd = ['mkfs.ext4', '-F', '-c'] + (['-L', label] if label else []) + [part]
p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, env=env)
parou = [False]
def vigia():
    while p.poll() is None:
        if os.path.exists(cancel):
            parou[0] = True
            p.terminate()
            return
        time.sleep(0.5)
threading.Thread(target=vigia, daemon=True).start()
rx = re.compile(r'(\d+(?:\.\d+)?)%% done, (\d+(?::\d+)*) elapsed\. \((\d+)/(\d+)/(\d+) errors\)')
acc = ''
while True:
    b = os.read(p.stdout.fileno(), 4096)
    if not b:
        break
    acc = (acc + b.decode('utf-8', 'replace').replace('\b', ''))[-400:]
    ms = list(rx.finditer(acc))
    if ms:
        g = ms[-1].groups()
        print('P %%s %%s %%s' %% (g[0], g[1], int(g[2]) + int(g[3]) + int(g[4])), flush=True)
rc = p.wait()
if parou[0]:
    print('X', flush=True); sys.exit(0)
if rc != 0:
    fim('mkfs.ext4 falhou (codigo %%d). Ultima saida: %%s' %% (rc, re.sub(r'\s+', ' ', acc)[-160:]), 5)
try:
    r = subprocess.run(['dumpe2fs', '-b', part], capture_output=True, text=True, env=env, timeout=120)
    if r.returncode != 0:
        raise RuntimeError('dumpe2fs falhou')
    print('B %%d' %% len([x for x in r.stdout.split() if x.isdigit()]), flush=True)
except Exception:
    print('N', flush=True)  # não foi possível conferir a lista gravada no sistema de arquivos
print('D', flush=True)
""" % (repr(MONTAGENS_PROTEGIDAS), RE_PART)


def _iso_worker(part, label):
    try:
        if os.path.exists(ISO_CANCEL_FILE):
            os.unlink(ISO_CANCEL_FILE)
    except OSError:
        pass
    cmd = (["pkexec", HELPER_BIN, "iso", part, label, ISO_CANCEL_FILE]
           if os.path.isfile(HELPER_BIN) and os.access(HELPER_BIN, os.X_OK)
           else ["pkexec", "python3", "-c", ISO_HELPER, part, label, ISO_CANCEL_FILE])
    ultima = ""
    try:
        p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                             text=True, env=ENV)
        for ln in p.stdout:
            ln = ln.rstrip("\n")
            try:
                if ln.startswith("T "):
                    with ISO_LOCK:
                        ISO["fase"] = ln[2:]
                elif ln.startswith("P "):
                    _, pct, el, errs = ln.split()
                    with ISO_LOCK:
                        ISO.update({"pct": float(pct), "elapsed": el, "errs": int(errs)})
                elif ln.startswith("B "):
                    with ISO_LOCK:
                        ISO["mapeados"] = int(ln[2:])
                elif ln == "N":
                    with ISO_LOCK:
                        ISO["sem_verificacao"] = True
                elif ln.startswith("E "):
                    with ISO_LOCK:
                        ISO["erro"] = ln[2:]
                elif ln == "X":
                    with ISO_LOCK:
                        ISO["cancelado"] = True
                elif ln:
                    ultima = ln
            except (ValueError, IndexError):
                continue
        rc = p.wait()
        with ISO_LOCK:
            snap = dict(ISO)
            # Só memoriza como isolado quando a lista foi lida e as contagens coincidem.
            ok = (not (ISO.get("cancelado") or rc in (126, 127) or ISO.get("erro") or rc != 0)
                  and not snap.get("sem_verificacao")
                  and snap.get("mapeados") is not None
                  and snap.get("mapeados") == snap.get("errs", 0))
        if ok:
            try:
                iso_registrar(part, snap.get("nome", ""), snap.get("mapeados"), snap.get("errs", 0))
            except Exception:  # noqa: BLE001  (o registro é só informativo; não pode derrubar o resultado)
                pass
        with ISO_LOCK:
            if ISO.get("cancelado"):
                ISO["state"] = "cancelled"
            elif rc in (126, 127):
                ISO.update({"state": "error", "erro": "Autorização cancelada ou negada."})
            elif ISO.get("erro") or rc != 0:
                ISO.update({"state": "error", "erro": ISO.get("erro") or ultima[-200:] or "A operação falhou."})
            else:
                ISO["state"] = "done"
    except Exception as e:  # noqa: BLE001
        with ISO_LOCK:
            ISO.update({"state": "error", "erro": str(e)})
    finally:
        try:
            os.unlink(ISO_CANCEL_FILE)
        except OSError:
            pass


def iso_iniciar(part, confirmacao):
    for t in ("pkexec", "mkfs.ext4", "badblocks"):
        if not tem(t):
            return {"ok": False, "error": f"{t} não encontrado (pacote polkit/e2fsprogs)."}
    pt, tipo = None, ""
    for d in hd_listar():
        pt = next((x for x in hd_particoes(d["dev"]) if x["dev"] == part), None)
        if pt:
            tipo = d["tipo"]
            break
    if not pt:
        return {"ok": False, "error": "Partição inválida."}
    if tipo != "HD":
        return {"ok": False, "error": "O isolamento de blocos só vale para HD mecânico. Em SSD, NVMe, "
                                      "pendrive e cartão o próprio controlador já troca as células ruins, "
                                      "então formatar o disco não traria nenhum benefício."}
    if pt["bloqueada"]:
        return {"ok": False, "error": "Operação bloqueada: a partição " + pt["motivo"] + "."}
    if confirmacao != pt["nome"]:
        return {"ok": False, "error": "Confirmação incorreta: digite o nome da partição."}
    with SCAN_LOCK:
        with HD_LOCK, ISO_LOCK:
            if HD.get("state") == "running" or ISO.get("state") == "running":
                return {"ok": False, "error": "Já existe uma verificação ou isolamento em andamento."}
            ISO.clear()
            ISO.update({"state": "running", "dev": part, "nome": pt["nome"], "size": pt["size"],
                        "fase": "Aguardando autorização...", "pct": None, "elapsed": "0:00", "errs": 0,
                        "erro": "", "t0": time.monotonic(), "dry": DRY})
    if DRY:
        with ISO_LOCK:
            ISO.update({"state": "done", "mapeados": 0, "fase": "simulação"})
        return {"ok": True, "dry": True}
    threading.Thread(target=_iso_worker, args=(part, pt["label"]), daemon=True).start()
    return {"ok": True}


def iso_cancelar():
    with ISO_LOCK:
        if ISO.get("state") != "running":
            return {"ok": True}
    _touch_cancel(ISO_CANCEL_FILE)
    return {"ok": True}


def iso_status():
    with ISO_LOCK:
        if ISO.get("state", "idle") == "idle":
            return {"state": "idle"}
        d = dict(ISO)
    return {k: d.get(k) for k in ("state", "dev", "nome", "size", "fase", "pct", "elapsed", "errs", "erro", "mapeados", "sem_verificacao", "dry")} | \
        {"t": round(time.monotonic() - d.get("t0", time.monotonic()))}


def _btrfs_mounts():
    vistos, out = set(), []
    try:
        linhas = open("/proc/mounts").read().splitlines()
    except OSError:
        return out
    for ln in linhas:
        p = ln.split()
        if len(p) >= 3 and p[2] == "btrfs":
            m = p[1].replace("\\040", " ")
            if m not in vistos:
                vistos.add(m)
                out.append({"mount": m, "dev": p[0]})
    out.sort(key=lambda x: (x["mount"] != "/", x["mount"]))
    return out


def _btrfs_num(v, u=""):
    s = str(v).strip().replace(" ", "")
    if "," in s and "." in s:
        s = s.replace(".", "").replace(",", ".")
    elif "," in s:
        s = s.replace(",", ".")
    try:
        n = float(s)
    except ValueError:
        return 0
    if not u:
        return int(n)
    mult = {"B": 1, "K": 1024, "M": 1024**2, "G": 1024**3, "T": 1024**4, "P": 1024**5}
    return int(n * mult.get(u[0].upper(), 1))


def btrfs_info(mount=""):
    mounts = _btrfs_mounts()
    if not mounts:
        return {"ok": False, "error": "Nenhum sistema de arquivos btrfs montado."}
    alvo = next((m for m in mounts if m["mount"] == mount), mounts[0])
    if not tem("btrfs"):
        return {"ok": False, "mount": alvo["mount"], "error": "O pacote btrfs-progs não está instalado."}
    uso = run(["btrfs", "filesystem", "usage", "-b", alvo["mount"]], 30)
    valores, stats = {}, []
    for ln in uso.splitlines():
        m = re.match(r"^\s*([^:]+):\s+([\d.,]+)\s*([KMGTP]i?B|B)?", ln)
        if m:
            chave, valor, unidade = m.group(1).strip().lower(), m.group(2), (m.group(3) or "")
            if chave not in valores:
                valores[chave] = _btrfs_num(valor, unidade)
        ms = re.match(r"^\s*\[(.+?)\]\.(\w+)\s+(\d+)", ln)
        if ms and int(ms.group(3)):
            stats.append({"dev": ms.group(1), "campo": ms.group(2), "n": int(ms.group(3))})
    if not valores:
        try:
            u = shutil.disk_usage(alvo["mount"])
            return {"ok": True, "mount": alvo["mount"], "dev": alvo["dev"],
                    "total": u.total, "used": u.used, "free": u.free,
                    "allocated": None, "unallocated": None, "data_ratio": None, "metadata_ratio": None,
                    "stats": [], "subvols": 0, "aviso": "O btrfs não detalhou o uso; mostrando o espaço do sistema."}
        except OSError as e:
            return {"ok": False, "mount": alvo["mount"], "error": str(e)}
    if not stats:
        for ln in run(["btrfs", "device", "stats", "-c", alvo["mount"]], 30).splitlines():
            ms = re.match(r"^\s*\[(.+?)\]\.(\w+)\s+(\d+)", ln)
            if ms and int(ms.group(3)):
                stats.append({"dev": ms.group(1), "campo": ms.group(2), "n": int(ms.group(3))})
    total = valores.get("device size", 0)
    usado = valores.get("used", 0)
    livre = valores.get("free (estimated)", 0)
    if not livre and total:
        livre = max(0, total - usado)
    sub = run(["btrfs", "subvolume", "list", "-o", alvo["mount"]], 30)
    subvols = len([ln for ln in sub.splitlines() if ln.strip().startswith("ID ")])
    return {"ok": True, "mount": alvo["mount"], "dev": alvo["dev"], "total": total, "used": usado,
            "free": livre, "allocated": valores.get("device allocated"),
            "unallocated": valores.get("device unallocated"),
            "data_ratio": valores.get("data ratio"), "metadata_ratio": valores.get("metadata ratio"),
            "stats": stats, "subvols": subvols,
            "mounts": [m["mount"] for m in mounts]}


def smart_historico(dev=""):
    h = _ler_json(SMART_HIST, [])
    if not isinstance(h, list):
        return []
    itens = [x for x in h if isinstance(x, dict) and isinstance(x.get("t"), int)
             and (not dev or x.get("dev") == dev)]
    return list(reversed(itens[-60:]))[:12]


def _smart_hist_add(entrada):
    h = _ler_json(SMART_HIST, [])
    if not isinstance(h, list):
        h = []
    h.append(entrada)
    try:
        _gravar_json(SMART_HIST, h[-500:])
    except OSError:
        pass


def _smart_testes(d):
    itens = []
    ata = (((d or {}).get("ata_smart_self_test_log") or {}).get("standard") or {}).get("table") or []
    for t in ata:
        tipo = (t.get("type") or {}).get("string") or ""
        status = (t.get("status") or {}).get("string") or ""
        itens.append({"tipo": tipo, "estado": status,
                      "horas": t.get("lifetime_hours"), "pct": t.get("remaining_percent")})
    nv = ((d or {}).get("nvme_self_test_log") or {}).get("table") or []
    for t in nv:
        itens.append({"tipo": (t.get("self_test_code") or {}).get("string") or "",
                      "estado": (t.get("self_test_result") or {}).get("string") or "",
                      "horas": t.get("power_on_hours"), "pct": None})
    return itens[:8]


def smart_iniciar(dev, tipo):
    d = next((x for x in hd_listar() if x["dev"] == dev), None)
    if not d:
        return {"ok": False, "error": "Disco inválido."}
    tipo = {"rapido": "short", "short": "short"}.get(tipo)
    if not tipo:
        return {"ok": False, "error": "Tipo de teste inválido. Use 'rapido'."}
    if not tem("smartctl"):
        return {"ok": False, "error": "Instale o smartmontools: sudo pacman -S smartmontools"}
    if not tem("pkexec"):
        return {"ok": False, "error": "pkexec não encontrado (instale polkit)."}
    if DRY:
        return {"ok": True, "dry": True}
    try:
        saida = como_root(["smartctl", "-t", tipo, dev])
    except RuntimeError as e:
        return {"ok": False, "error": str(e)}
    _smart_hist_add({"dev": dev, "nome": d["nome"], "tipo": tipo, "t": int(time.time()),
                     "estado": "iniciado", "saida": (saida or "").strip()[-300:]})
    return {"ok": True, "tipo": tipo, "mensagem": "O próprio disco está executando o teste. "
                                                 "Você pode continuar usando o computador."}


def _smart_em_andamento(d):
    """Diz se o disco ainda está executando um autoteste agora."""
    try:
        st = (((d or {}).get("ata_smart_data") or {}).get("self_test") or {}).get("status") or {}
        txt = str(st.get("string") or "").lower()
        if "in progress" in txt:
            return True
        if int(st.get("remaining_percent") or 0) > 0:
            return True
        nv = (d or {}).get("nvme_self_test_log") or {}
        cur = nv.get("current_operation")
        if isinstance(cur, dict):
            cur = cur.get("string") or ""
        if str(cur).strip().lower() not in ("", "0", "none"):
            return True
    except (TypeError, ValueError):
        pass
    return False


def smart_log(dev):
    d = next((x for x in hd_listar() if x["dev"] == dev), None)
    if not d:
        return {"ok": False, "error": "Disco inválido."}
    if not tem("smartctl"):
        return {"ok": False, "error": "smartctl não encontrado."}
    if DRY:
        return {"ok": True, "dry": True, "items": []}
    try:
        saida = como_root(["smartctl", "-a", "-j", dev])
        bruto = json.loads(saida or "{}")
    except (RuntimeError, ValueError) as e:
        return {"ok": False, "error": str(e)}
    itens = _smart_testes(bruto)
    h = _ler_json(SMART_HIST, [])
    if isinstance(h, list) and itens and not _smart_em_andamento(bruto):
        for x in reversed(h):
            if isinstance(x, dict) and x.get("dev") == dev and x.get("estado") == "iniciado":
                x.update({"estado": "concluido", "resultado": itens,
                          "lido_em": int(time.time())})
                break
        try:
            _gravar_json(SMART_HIST, h[-500:])
        except OSError:
            pass
    return {"ok": True, "items": itens, "historico": smart_historico(dev)}


class H(BaseHTTPRequestHandler):
    server_version = "LinuxCleanSpace"

    def log_message(self, *a):
        pass

    def _host_ok(self):
        # Use the server's actual port from the server object
        actual_port = getattr(self.server, 'server_address', (None, 0))[1]
        return self.headers.get("Host", "") in (f"127.0.0.1:{actual_port}", f"localhost:{actual_port}")

    def _send(self, code, body, ctype="application/json", extra=None):
        if isinstance(body, (dict, list)):
            body = json.dumps(body).encode()
        elif isinstance(body, str):
            body = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store" if ctype != "image/png" else "max-age=3600")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Cross-Origin-Opener-Policy", "same-origin")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("Permissions-Policy", "camera=(), microphone=(), geolocation=(), payment=()")
        if ctype.startswith("text/html"):
            # a página é 100% local e autocontida: nada de rede externa
            self.send_header("Content-Security-Policy",
                             "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; "
                             f"script-src 'nonce-{CSP_NONCE}'; connect-src 'self'; font-src 'self'; "
                             "object-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _auth(self):
        recebido = self.headers.get("X-Token", "")
        return self._host_ok() and bool(recebido) and _token_igual(recebido)

    def _origem_ok(self):
        origem = self.headers.get("Origin", "")
        if not origem:
            return True
        actual_port = getattr(self.server, 'server_address', (None, 0))[1]
        return origem in (f"http://127.0.0.1:{actual_port}", f"http://localhost:{actual_port}")

    def do_GET(self):
        u = urlparse(self.path)
        q = parse_qs(u.query)
        if not self._host_ok():
            return self._send(403, {"error": "host"})
        if u.path == "/":
            recebido = q.get("t", [""])[0]
            if not recebido or not _token_igual(recebido):
                return self._send(403, "Acesso negado", "text/plain")
            return self._send(200, pagina(), "text/html; charset=utf-8")
        if u.path == "/logo.svg":
            return self._send(200, LOGO_SVG.encode("utf-8"), "image/svg+xml")
        if u.path == "/icon":
            p = caminho_icone(q.get("n", [""])[0])
            if not p:
                return self._send(404, {"error": "sem ícone"})
            try:
                dados = open(p, "rb").read()
            except OSError:
                return self._send(404, {"error": "sem ícone"})
            ext = p.lower().rsplit(".", 1)[-1]
            ctype = {"svg": "image/svg+xml", "png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg"}.get(ext, "image/png")
            return self._send(200, dados, ctype)
        if not self._auth():
            return self._send(403, {"error": "token"})
        try:
            if u.path == "/api/ping":
                LAST_PING[0] = time.time()
                return self._send(200, {"ok": True, "dry": DRY})
            if u.path == "/api/health":
                return self._send(200, {"ok": True, "status": "healthy", "version": VERSAO, "dry": DRY})
            if u.path == "/api/disks":
                return self._send(200, {"disks": listar_discos()})
            if u.path == "/api/cats":
                _mounts = [d["mount"] for d in listar_discos()]
                return self._send(200, {
                    "cats": [{"key": c.key, "nome": c.nome, "desc": c.desc, "root": c.root, "icon": c.icon, "risco": c.risco,
                              "mount": disco_de(c.referencia(), _mounts)}
                             for c in CATS.values()],
                    "folders": [dict(p, mount=disco_de(p["path"], _mounts)) for p in PASTAS.values()]})
            if u.path == "/api/size":
                key = q.get("key", [""])[0]
                if key in CATS:
                    return self._send(200, {"size": CATS[key].tamanho()})
                if key in PASTAS:
                    return self._send(200, {"size": tamanho_dir(PASTAS[key]["path"])})
                return self._send(404, {"error": "categoria inválida"})
            if u.path == "/api/details":
                key = q.get("key", [""])[0]
                if key in CATS:
                    det = CATS[key].detalhes()
                elif key in PASTAS:
                    det = []
                    try:
                        for e in os.scandir(PASTAS[key]["path"]):
                            try:
                                if e.is_dir(follow_symlinks=False):
                                    det.append((e.name + "/", tamanho_dir(e.path)))
                                else:
                                    det.append((e.name, e.stat(follow_symlinks=False).st_blocks * 512))
                            except OSError:
                                pass
                    except OSError:
                        pass
                    det = sorted(det, key=lambda x: -x[1])[:12]
                else:
                    return self._send(404, {"error": "categoria inválida"})
                return self._send(200, {"items": [{"nome": n, "size": s} for n, s in det]})
            if u.path == "/api/apps":
                return self._send(200, coletar_apps(forcar=q.get("refresh", ["0"])[0] == "1"))
            if u.path == "/api/config":
                return self._send(200, ler_config())
            if u.path == "/api/history":
                return self._send(200, resumo_historico())
            if u.path == "/api/preview":
                c = CATS.get(q.get("key", [""])[0])
                if not c:
                    return self._send(404, {"error": "categoria inválida"})
                return self._send(200, c.prever())
            if u.path == "/api/usage":
                iniciar_uso(q.get("refresh", ["0"])[0] == "1")
                feito = USO["estado"] == "done"
                return self._send(200, {"estado": USO["estado"], "dados": USO["dados"] if feito else {}, "erro": USO["erro"]})
            if u.path == "/api/hd/disks":
                return self._send(200, {"disks": hd_listar()})
            if u.path == "/api/hd/status":
                return self._send(200, hd_status())
            if u.path == "/api/hd/parts":
                return self._send(200, {"parts": hd_particoes(q.get("dev", [""])[0])})
            if u.path == "/api/hd/iso/status":
                return self._send(200, iso_status())
            if u.path == "/api/scan/status":
                return self._send(200, scan_status())
            if u.path == "/api/scan/result":
                d = scan_resultado(q.get("scope", [""])[0])
                return self._send(200, {"ok": bool(d), "dados": d})
            if u.path == "/api/trash/list":
                es = lixeira_entradas()
                return self._send(200, {"ok": True, "items": es,
                                        "total": sum(x["size"] for x in es), "n": len(es)})
            if u.path == "/api/btrfs":
                return self._send(200, btrfs_info(q.get("mount", [""])[0]))
            if u.path == "/api/hd/selftest":
                return self._send(200, {"ok": True, "items": smart_historico(q.get("dev", [""])[0])})
            if u.path == "/api/hd/selftest/log":
                return self._send(200, smart_log(q.get("dev", [""])[0]))
            if u.path == "/api/uninstall_preview":
                if q.get("kind", [""])[0] != "pacman":
                    return self._send(200, {"ok": False, "error": "tipo inválido"})
                return self._send(200, pre_desinstalar_pacman(q.get("id", [""])[0]))
        except Exception as e:  # noqa: BLE001
            return self._send(500, {"error": str(e)})
        return self._send(404, {"error": "não encontrado"})

    def do_POST(self):
        u = urlparse(self.path)
        if not self._auth():
            return self._send(403, {"error": "token"})
        if not self._origem_ok():
            return self._send(403, {"ok": False, "error": "origem inválida"})
        if self.headers.get("Transfer-Encoding"):
            return self._send(413, {"ok": False, "error": "corpo grande demais"})
        try:
            n = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            return self._send(400, {"error": "corpo inválido"})
        if n < 0 or n > (1 << 20):
            return self._send(413, {"ok": False, "error": "corpo grande demais"})
        try:
            corpo = json.loads(self.rfile.read(n) or b"{}")
        except (ValueError, json.JSONDecodeError):
            return self._send(400, {"error": "corpo inválido"})
        if not isinstance(corpo, dict):
            return self._send(400, {"error": "corpo inválido"})
        key = corpo.get("key", "")
        if u.path == "/api/clean":
            cat = CATS.get(key)
            if not cat:
                return self._send(404, {"ok": False, "error": "categoria inválida"})
            if not CLEAN_LOCK.acquire(blocking=False):
                return self._send(200, {"ok": False, "error": "outra limpeza em andamento"})
            try:
                antes = _livre_em(cat.referencia())
                liberado = cat.limpar() or 0
                depois = _livre_em(cat.referencia())
                real = None
                if not DRY and antes is not None and depois is not None:
                    real = max(0, depois - antes)
                freed = liberado if (DRY or real is None) else real
                nota = ""
                if real is not None and liberado > real + (8 << 20):
                    nota = ("O espaço livre não mudou tanto quanto os arquivos somavam; "
                            "snapshots do btrfs ou arquivos em uso podem segurar o espaço.")
                registrar_limpeza("limpeza", cat.nome, freed)
                return self._send(200, {"ok": True, "freed": freed, "estimated": liberado,
                                        "delta": real, "nota": nota, "dry": DRY})
            except Exception as e:  # noqa: BLE001
                return self._send(200, {"ok": False, "error": str(e)})
            finally:
                CLEAN_LOCK.release()
        if u.path == "/api/config":
            return self._send(200, gravar_config(corpo))
        if u.path == "/api/snap/open":
            return self._send(200, snap_abrir())
        if u.path == "/api/snap/count":
            return self._send(200, snap_contar())
        if u.path == "/api/self-uninstall":
            return self._send(200, desinstalar_agora())
        if u.path == "/api/hd/start":
            return self._send(200, hd_iniciar(str(corpo.get("dev", "")), str(corpo.get("mode", ""))))
        if u.path == "/api/hd/cancel":
            return self._send(200, hd_cancelar())
        if u.path == "/api/hd/iso/start":
            return self._send(200, iso_iniciar(str(corpo.get("part", "")), str(corpo.get("confirm", ""))))
        if u.path == "/api/hd/iso/cancel":
            return self._send(200, iso_cancelar())
        if u.path == "/api/scan/start":
            return self._send(200, scan_iniciar(corpo.get("scope", ""), corpo.get("dup")))
        if u.path == "/api/scan/cancel":
            SCAN_CANCEL.set()
            return self._send(200, {"ok": True})
        if u.path in ("/api/scan/trash", "/api/scan/open"):
            try:
                if u.path.endswith("trash"):
                    r = mover_para_lixeira(str(corpo.get("path", "")))
                    return self._send(200, dict(r, ok=True))
                scan_abrir(str(corpo.get("path", "")))
                return self._send(200, {"ok": True})
            except Exception as e:  # noqa: BLE001
                return self._send(200, {"ok": False, "error": str(e)})
        if u.path == "/api/trash/restore":
            try:
                r = restaurar_lixeira(str(corpo.get("id", "")))
                return self._send(200, r)
            except Exception as e:  # noqa: BLE001
                return self._send(200, {"ok": False, "error": str(e)})
        if u.path == "/api/trash/empty":
            if not CLEAN_LOCK.acquire(blocking=False):
                return self._send(200, {"ok": False, "error": "outra limpeza em andamento"})
            try:
                r = esvaziar_lixeira()
                registrar_limpeza("lixeira", "Esvaziou a lixeira", r["freed"])
                return self._send(200, dict(r, ok=True, dry=DRY))
            except Exception as e:  # noqa: BLE001
                return self._send(200, {"ok": False, "error": str(e)})
            finally:
                CLEAN_LOCK.release()
        if u.path == "/api/hd/selftest":
            return self._send(200, smart_iniciar(str(corpo.get("dev", "")), str(corpo.get("tipo", ""))))
        if u.path == "/api/hd/selftest/log":
            return self._send(200, smart_log(str(corpo.get("dev", ""))))
        if u.path == "/api/open-data":
            if tem("xdg-open"):
                subprocess.Popen(["xdg-open", str(DATA_DIR)], stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL)
                return self._send(200, {"ok": True})
            return self._send(200, {"ok": False, "error": "xdg-open não encontrado"})
        if u.path == "/api/uninstall":
            if not CLEAN_LOCK.acquire(blocking=False):
                return self._send(200, {"ok": False, "error": "outra operação em andamento"})
            try:
                liberado = desinstalar_app(corpo)
                registrar_limpeza("app", "Desinstalou " + str(corpo.get("id", ""))[:60], liberado)
                return self._send(200, {"ok": True, "freed": liberado, "dry": DRY})
            except Exception as e:  # noqa: BLE001
                return self._send(200, {"ok": False, "error": str(e)})
            finally:
                CLEAN_LOCK.release()
        if u.path == "/api/open":
            p = PASTAS.get(key)
            if not p or not tem("xdg-open"):
                return self._send(404, {"ok": False})
            subprocess.Popen(["xdg-open", p["path"]], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return self._send(200, {"ok": True})
        return self._send(404, {"error": "não encontrado"})


def vigia(srv):
    t0 = time.time()
    while True:
        time.sleep(3)
        # nunca encerrar no meio de uma verificação longa: a aba pode estar
        # suspensa pelo navegador e o trabalho continua no servidor
        with HD_LOCK, ISO_LOCK:
            ocupado = SCAN.get("state") == "running" or HD.get("state") == "running" or ISO.get("state") == "running"
        if ocupado:
            t0 = time.time()
            continue
        ultimo = LAST_PING[0]
        if (ultimo and time.time() - ultimo > 150) or (not ultimo and time.time() - t0 > 180):
            srv.shutdown()
            return


# ======================================================================
# interface (HTML + CSS + JS em um arquivo só)
# ======================================================================
HTML = r'''<!doctype html>
<html lang="pt-BR"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Linux Clean Space</title>
<link rel="icon" type="image/svg+xml" href="/logo.svg">
<style>
:root{
  color-scheme:dark;
  --bg:#000000;--side:#000000;--card:#0b0b0c;--card2:#111113;--card3:#070708;
  --hover:#151517;--hover2:#1c1c1f;
  --fg:#ececee;--mut:#a0a0a8;--faint:#707078;--line:#1d1d20;--line2:#2a2a2e;--track:#1d1d21;
  --acc:#4c8dff;--accfg:#fff;--accs:rgba(76,141,255,.12);--accsfg:#a9c7ff;--accb:rgba(76,141,255,.22);
  --ok:#3fb950;--oks:rgba(63,185,80,.12);--okfg:#9fe3b1;--okb:rgba(63,185,80,.22);
  --warn:#f0b429;--warns:rgba(240,180,41,.12);--warnb:rgba(240,180,41,.22);
  --err:#f85149;--errs:rgba(248,81,73,.12);--errsfg:#ffb3ae;--errb:rgba(248,81,73,.22);
  --sh:none;--sw:252px;--r:14px;--rsm:10px;--pad:18px 20px;
}
*{box-sizing:border-box}
html,body{height:100%}
body{margin:0;background:var(--bg);color:var(--fg);font:14px/1.5 Inter,ui-sans-serif,system-ui,-apple-system,"Segoe UI",Roboto,"Noto Sans",Ubuntu,"Helvetica Neue",Arial,sans-serif;-webkit-font-smoothing:antialiased;text-rendering:optimizeLegibility}
a{color:var(--acc)}
::selection{background:rgba(76,141,255,.22)}
/* layout */
#side{position:fixed;left:0;top:0;bottom:0;width:var(--sw);padding:16px 10px;display:flex;flex-direction:column;gap:2px;z-index:5;background:var(--side);border-right:1px solid var(--line)}
.brand{display:flex;align-items:center;gap:10px;font-weight:650;font-size:16px;padding:8px 10px 16px;color:var(--fg);letter-spacing:-.25px}
.brand svg{width:22px;height:22px;flex:none;fill:none;stroke:var(--acc);stroke-width:1.8;stroke-linecap:round;stroke-linejoin:round}
.nav{position:relative;display:flex;align-items:center;gap:11px;border:1px solid transparent;background:transparent;color:var(--mut);padding:9px 10px;border-radius:10px;cursor:pointer;font:inherit;font-size:13.5px;text-align:left;transition:background .15s,color .15s,border-color .15s}
.nav:hover{background:var(--hover);color:var(--fg)}
.nav.on{background:var(--accs);color:var(--fg);border-color:var(--accb)}
.nav.on::before{content:"";position:absolute;left:-11px;top:9px;bottom:9px;width:3px;border-radius:0 3px 3px 0;background:var(--acc)}
.nav svg{width:19px;height:19px;flex:none;fill:none;stroke:currentColor;stroke-width:1.7;stroke-linecap:round;stroke-linejoin:round;opacity:.95}
.nav .nt{display:flex;flex-direction:column;line-height:1.2;min-width:0}
.nav .nt small{font-weight:400;font-size:11px;color:var(--faint);margin-top:2px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.nav.on .nt small{color:var(--mut)}
.grow{flex:1}
#main{margin-left:var(--sw);min-height:100%}
#app{max-width:1040px;margin:0 auto;padding:28px 32px 128px;animation:view-in .16s ease}
@keyframes view-in{from{opacity:0;transform:translateY(3px)}to{opacity:1;transform:none}}
@media(max-width:900px){#app{padding:22px 20px 128px}}
@media(max-width:820px){:root{--sw:68px}#side{padding:12px 8px}.nav{justify-content:center;padding:10px}.nav span,.nav .nt,.brand span{display:none}.brand{justify-content:center;padding:8px 0 12px}.nav.on::before{left:-9px}#app{padding:18px 14px 128px}}
/* header */
.crumb{font-size:21px;font-weight:650;margin:2px 0 18px;letter-spacing:-.35px;color:var(--fg);display:flex;align-items:center;gap:8px;flex-wrap:wrap}
.crumb span{color:var(--mut);font-weight:500}
.crumb i{color:var(--faint);font-style:normal;font-weight:400}
h3{font-size:12px;font-weight:600;margin:22px 2px 8px;color:var(--faint);text-transform:uppercase;letter-spacing:.5px}
.page-title{font-size:17px;font-weight:650;letter-spacing:-.25px;margin:0;color:var(--fg)}
.page-sub{font-size:13.5px;color:var(--mut);margin-top:4px;line-height:1.55}
/* surfaces */
.card{background:var(--card);border:1px solid var(--line);border-radius:var(--r);padding:var(--pad);margin-bottom:10px;box-shadow:var(--sh)}
.card.compact{padding:14px 16px}
.card.flat{background:transparent;border-color:transparent;padding-left:2px;padding-right:2px}
.card-head{display:flex;align-items:flex-start;justify-content:space-between;gap:14px}
.card-head.mb{margin-bottom:14px}
.card-head.sm{margin-bottom:10px}
.card-title{font-size:15px;font-weight:650;color:var(--fg);letter-spacing:-.2px;margin:0}
.card-sub{font-size:13px;color:var(--mut);margin-top:3px;line-height:1.5}
.disk h2{margin:0;font-size:17px;font-weight:650;letter-spacing:-.25px;color:var(--fg)}
/* layout helpers */
.toolbar{display:flex;gap:8px;flex-wrap:wrap;align-items:center}
.toolbar.between{justify-content:space-between}
.stack{display:flex;flex-direction:column;gap:10px}
.row{display:flex;align-items:center;gap:10px}
.row.between{justify-content:space-between}
.wrap{flex-wrap:wrap}
.mt8{margin-top:8px}.mt10{margin-top:10px}.mt12{margin-top:12px}.mt14{margin-top:14px}.mt16{margin-top:16px}
.mb0{margin-bottom:0}.mb8{margin-bottom:8px}.mb10{margin-bottom:10px}.mb12{margin-bottom:12px}
.dim{color:var(--mut)}.faint{color:var(--faint)}
/* chips */
.chips{display:flex;gap:8px;margin-bottom:14px;flex-wrap:wrap;align-items:center}
.chips.tight{margin-bottom:10px}.chips.flush{margin:0}
.chip{border:1px solid var(--line2);background:transparent;color:var(--mut);padding:6px 13px;border-radius:999px;cursor:pointer;font:inherit;font-size:13px;line-height:1.2;transition:.15s}
.chip:hover{background:var(--hover);color:var(--fg)}
.chip.on{background:var(--accs);color:var(--accsfg);border-color:var(--accb);font-weight:500}
.chip:disabled{opacity:.45;cursor:default}
/* bars */
.bar{height:8px;border-radius:999px;background:var(--track);overflow:hidden;display:flex;gap:2px;padding:0}
.bar.thin{height:4px;gap:1px}.bar.big{height:10px}
.seg{height:100%;border-radius:999px;transition:width .35s ease}
.ind{width:35%;height:100%;background:var(--acc);border-radius:999px;animation:ind 1.2s ease-in-out infinite alternate}
@keyframes ind{from{margin-left:0}to{margin-left:65%}}
.row2{display:flex;justify-content:space-between;color:var(--mut);font-size:12.5px;margin-top:10px}
.legend{display:flex;flex-wrap:wrap;gap:8px 16px;margin-top:12px;font-size:12px;color:var(--mut)}
.dot{display:inline-block;width:8px;height:8px;border-radius:50%;margin-right:6px;vertical-align:1px}
/* items */
.item{display:flex;gap:14px;align-items:flex-start}
.ico{width:34px;height:34px;flex:none;color:var(--mut);background:var(--hover);border:1px solid var(--line);border-radius:10px;display:flex;align-items:center;justify-content:center;margin-top:1px}
.ico svg{width:18px;height:18px;fill:none;stroke:currentColor;stroke-width:1.7;stroke-linecap:round;stroke-linejoin:round}
.body{flex:1;min-width:0}
.top{display:flex;justify-content:space-between;gap:12px;align-items:flex-start}
.nm{font-weight:550;color:var(--fg);font-size:14px}
.sz{font-weight:650;white-space:nowrap;color:var(--fg);font-size:14px}
.desc{color:var(--mut);font-size:12.5px;margin-top:3px;line-height:1.45}
.badge{font-size:11px;padding:2px 8px;border-radius:999px;background:var(--hover);color:var(--mut);border:1px solid var(--line);margin-left:6px;white-space:nowrap;font-weight:500;vertical-align:1px}
.badge.warn{background:var(--warns);color:var(--warn);border-color:transparent}
.badge.okb{background:var(--oks);color:var(--okfg);border-color:transparent}
/* buttons */
.btn{border:1px solid var(--line2);background:var(--card2);color:var(--fg);padding:7px 14px;border-radius:8px;cursor:pointer;font:inherit;font-size:13px;font-weight:500;line-height:1.2;transition:background .15s,border-color .15s,color .15s}
.btn:hover{background:var(--hover2);border-color:var(--line2)}
.btn:active{transform:translateY(0.5px)}
.btn.sm{padding:5px 10px;font-size:12px;border-radius:7px}
.btn.pri{background:var(--acc);color:#fff;border-color:transparent;font-weight:550}
.btn.pri:hover{filter:brightness(1.06)}
.btn.danger{background:var(--err);color:#fff;border-color:transparent;font-weight:550}
.btn.danger:hover{filter:brightness(1.05)}
.btn.dng{background:var(--errs);color:var(--errsfg);border-color:var(--errb);font-weight:550}
.btn.dng:hover{background:rgba(248,81,73,.18)}
.btn.big{padding:10px 18px;font-size:14px;border-radius:10px;font-weight:600}
.btn:disabled{opacity:.45;cursor:default;transform:none}
.pill{display:inline-block;background:var(--accs);color:var(--accsfg);font-size:11.5px;font-weight:600;padding:4px 10px;border-radius:999px;border:1px solid var(--accb)}
.link{background:none;border:0;color:var(--acc);cursor:pointer;padding:0;font:inherit;font-size:12.5px}
.link:hover{text-decoration:underline}
input[type=checkbox]{width:16px;height:16px;margin-top:6px;accent-color:var(--acc);flex:none;cursor:pointer;border-radius:4px}
.det{margin-top:12px;border-top:1px solid var(--line);padding-top:10px;font-size:12.5px}
.det div{display:flex;justify-content:space-between;gap:12px;padding:3px 0;color:var(--mut)}
/* actionbar */
.actionbar{position:fixed;left:var(--sw);right:0;bottom:0;background:color-mix(in srgb,var(--bg) 86%,transparent);backdrop-filter:saturate(140%) blur(10px);-webkit-backdrop-filter:saturate(140%) blur(10px);border-top:1px solid var(--line);padding:12px 24px;z-index:6}
.actionbar .in{max-width:1040px;margin:0 auto;display:flex;align-items:center;gap:12px}
.mut{color:var(--mut)}.ok{color:var(--ok)}.err{color:var(--err)}.small{font-size:12px}
.fw600{font-weight:600;color:var(--fg)}
/* hero / cleanup */
.hero{display:flex;align-items:center;justify-content:space-between;gap:18px;flex-wrap:wrap;background:linear-gradient(180deg,rgba(63,185,80,.07),rgba(76,141,255,.05));border-color:rgba(76,141,255,.16)}
.hero .ht{font-size:16px;font-weight:650;color:var(--fg)}
.hero .hs{color:var(--mut);margin-top:4px;font-size:13.5px;line-height:1.5}
.hero .hs b{color:var(--ok);font-weight:650}
/* groups */
.grp{display:flex;align-items:center;gap:10px;margin:18px 2px 8px;flex-wrap:wrap;color:var(--fg)}
.grp .gd{--c:var(--ok);width:9px;height:9px;border-radius:50%;background:var(--c);box-shadow:0 0 0 4px color-mix(in srgb,var(--c) 16%,transparent);flex:none}
.grp .gd.warn{--c:var(--warn)}.grp .gd.man{--c:var(--acc)}
.grp .gt{font-size:14px;font-weight:650}
.grp .gs{color:var(--mut);font-size:12.5px;flex:1;min-width:200px}
.grp .gz{font-weight:600;color:var(--fg);font-size:13px}
.grp.tg{cursor:pointer;user-select:none;border-radius:8px;padding:6px 8px;margin-left:-6px;margin-right:-6px;transition:background .15s}
.grp.tg:hover{background:var(--hover)}
.grp .chev{width:16px;height:16px;flex:none;color:var(--faint);transition:transform .18s;fill:none;stroke:currentColor;stroke-width:2;stroke-linecap:round;stroke-linejoin:round}
.grp.fechado .chev{transform:rotate(-90deg)}
.grp .gn{color:var(--mut);font-weight:500;font-size:11.5px;background:var(--hover);border:1px solid var(--line);border-radius:999px;padding:1px 7px}
.grp .gm{font-size:12.5px;margin:0}
/* banners */
.banner{background:var(--oks);color:var(--okfg);padding:10px 14px;border-radius:10px;margin-bottom:12px;font-weight:500;border:1px solid var(--okb);font-size:13.5px}
.banner.bad{background:var(--errs);color:var(--errsfg);border-color:var(--errb)}
.banner.done{--el:0s;position:relative;overflow:hidden;display:flex;align-items:center;gap:10px;max-height:300px;transform-origin:50% 0;animation:bin .45s ease var(--el) backwards,bout .45s ease calc(9.6s + var(--el)) forwards}
.banner.done::after{display:none}
.banner.done .bck{flex:none;width:22px;height:22px;border-radius:50%;background:var(--ok);color:#fff;display:grid;place-items:center;font-size:13px}
.banner.done .bbar{position:absolute;left:0;bottom:0;height:2px;width:100%;background:var(--ok);opacity:.45;transform-origin:left;animation:bcount 10s linear var(--el) forwards}
@keyframes bin{from{opacity:0;transform:translateY(-6px)}to{opacity:1;transform:none}}
@keyframes bcount{to{transform:scaleX(0)}}
@keyframes bout{to{opacity:0;transform:translateY(-6px);max-height:0;padding-top:0;padding-bottom:0;margin-bottom:0;border-width:0}}
/* history */
.hist .ht2{display:flex;justify-content:space-between;align-items:center;margin-bottom:12px}
.hist .ht2 b{font-size:14px;font-weight:650;color:var(--fg)}
.tiles{display:grid;grid-template-columns:repeat(3,1fr);gap:10px}
.tile{background:var(--card2);border:1px solid var(--line);border-radius:10px;padding:12px 14px;display:flex;flex-direction:column;gap:2px}
.tile b{font-size:22px;font-weight:650;color:var(--fg);letter-spacing:-.35px;line-height:1.2}
.tile span{color:var(--mut);font-size:12px}
.hl{margin-top:12px;border-top:1px solid var(--line);padding-top:8px;font-size:12.5px;max-height:240px;overflow:auto}
.hl div{display:flex;gap:12px;padding:5px 0}
.hl .hd{color:var(--faint);width:110px;flex:none}
.hl .hn{flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;color:var(--mut)}
.hl .hz{font-weight:600;color:var(--ok)}
/* misc */
.tip{font-size:12.5px;color:var(--mut);margin-top:12px;padding:10px 14px;background:var(--hover);border:1px solid var(--line);border-radius:10px;line-height:1.55}
.spin{display:inline-block;width:12px;height:12px;border:2px solid var(--track);border-top-color:var(--acc);border-radius:50%;animation:s .8s linear infinite;vertical-align:-2px}
@keyframes s{to{transform:rotate(360deg)}}
.tools{display:flex;gap:10px;margin-bottom:12px;flex-wrap:wrap}
.tools input,.tools select,select.sel{background:var(--card2);color:var(--fg);border:1px solid var(--line2);border-radius:8px;padding:8px 12px;font:inherit;font-size:13.5px;line-height:1.3}
.tools input:focus,.tools select:focus,select.sel:focus,.modal input[type=text]:focus{outline:2px solid rgba(76,141,255,.28);outline-offset:0;border-color:var(--accb)}
.tools input{flex:1;min-width:220px}
.empty{padding:36px 20px;text-align:center;color:var(--mut);font-size:13.5px}
/* apps */
.app{display:flex;gap:14px;align-items:center;padding:12px 16px}
.aic{position:relative;width:42px;height:42px;flex:none;border-radius:10px;background:var(--hover);border:1px solid var(--line);display:flex;align-items:center;justify-content:center;font-weight:650;color:var(--mut);overflow:hidden;font-size:15px}
.aic img{position:absolute;inset:3px;width:34px;height:34px;object-fit:contain;background:transparent;border-radius:6px}
.aic svg{width:21px;height:21px;fill:none;stroke:currentColor;stroke-width:1.7;stroke-linecap:round;stroke-linejoin:round}
.aic.rt{background:var(--accs);color:var(--accsfg);border-color:var(--accb)}
.app .mid{flex:1;min-width:0}
.app .t{font-weight:600;font-size:14px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;color:var(--fg)}
.app .s,.app .d{color:var(--mut);font-size:12px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;margin-top:3px}
.app .s .u{--c:var(--mut);display:inline-flex;align-items:center;gap:6px;vertical-align:middle;padding:1px 8px;border-radius:999px;font-size:10.5px;font-weight:600;line-height:1.7;color:var(--c);background:color-mix(in srgb,var(--c) 11%,transparent);border:1px solid color-mix(in srgb,var(--c) 18%,transparent)}
.app .s .u::before{content:"";width:6px;height:6px;border-radius:50%;background:var(--c);flex:none}
.app .s .u.okb{--c:var(--ok)}.app .s .u.hoje{--c:var(--acc)}.app .s .u.rec{--c:#2dd4bf}.app .s .u.velho{--c:var(--warn)}.app .s .u.warn{--c:var(--err)}.app .s .u.nada{--c:var(--faint)}
.app .r{display:flex;flex-direction:column;align-items:flex-end;gap:6px;min-width:108px}
.app .r .sz2{font-weight:650;font-size:14px;color:var(--fg)}
/* modal */
.modalbg{position:fixed;inset:0;background:rgba(0,0,0,.5);display:flex;align-items:center;justify-content:center;padding:20px;z-index:20;backdrop-filter:blur(3px)}
.modal{background:var(--card);border:1px solid var(--line);border-radius:16px;padding:22px;max-width:560px;width:100%;max-height:88vh;overflow:auto;box-shadow:0 24px 48px rgba(0,0,0,.32)}
.modal h4{margin:0 0 10px;font-size:17px;font-weight:650;letter-spacing:-.25px;color:var(--fg)}
.modal ul{margin:8px 0 14px;padding-left:20px;color:var(--mut)}
.modal code,.code{display:block;background:var(--hover);border:1px solid var(--line);border-radius:8px;padding:10px 12px;font:12.5px ui-monospace,SFMono-Regular,Menlo,monospace;word-break:break-all;margin:10px 0;color:var(--fg)}
.modal .btns{display:flex;justify-content:flex-end;gap:8px;margin-top:16px}
/* scan / stats */
.stats{display:grid;grid-template-columns:repeat(auto-fit,minmax(140px,1fr));gap:10px;margin:14px 0 10px}
.stat{background:var(--card2);border:1px solid var(--line);border-radius:10px;padding:11px 13px}
.stat .k{color:var(--mut);font-size:12px;margin-bottom:2px}
.stat .v{font-size:18px;font-weight:650;letter-spacing:-.3px;color:var(--fg)}
.cur{color:var(--faint);font:12px ui-monospace,SFMono-Regular,Menlo,monospace;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;margin:10px 0 0}
/* file rows */
.frow{display:flex;gap:14px;align-items:center;padding:10px 16px}
.frow .mid{flex:1;min-width:0}
.frow .t{font-weight:550;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;color:var(--fg);font-size:13.5px}
.frow .s{color:var(--mut);font-size:12px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;margin-top:2px}
.frow .r{text-align:right;min-width:80px;font-weight:600;color:var(--fg);font-size:13px}
.frow .r small{display:block;font-weight:400;color:var(--mut);font-size:11.5px;margin-top:2px}
.clk{cursor:pointer}.clk:hover{background:var(--hover)}
/* settings */
label.chk{display:flex;gap:10px;align-items:center;margin:10px 0;cursor:pointer;color:var(--fg);font-size:13.5px}
label.chk input{margin:0}
.frow input[type=checkbox]{margin:0}
/* charts / hd */
.tcard{display:flex;gap:28px;align-items:center;padding:20px 22px;flex-wrap:wrap}
.tcard{align-items:flex-start;gap:32px}
.tring{width:200px;height:200px;margin-top:6px}
.tring svg{width:100%;height:100%}
.tring .rc b{font-size:24px}
.tl{flex:1;min-width:280px;display:grid;gap:4px}
.tr2{display:flex;gap:12px;align-items:flex-start;padding:9px 0;border-bottom:1px solid var(--line)}
.tr2:last-of-type{border-bottom:0}
.ti{width:32px;height:32px;flex:none;border-radius:9px;display:flex;align-items:center;justify-content:center;color:var(--c);background:color-mix(in srgb,var(--c) 16%,transparent);border:1px solid color-mix(in srgb,var(--c) 30%,transparent)}
.ti svg{width:17px;height:17px;fill:none;stroke:currentColor;stroke-width:1.8;stroke-linecap:round;stroke-linejoin:round}
.tm{flex:1;min-width:0}
.tt{display:flex;justify-content:space-between;gap:12px;align-items:baseline;margin-bottom:6px}
.tn{font-size:13.5px;font-weight:550;color:var(--fg)}
.tsz{font-size:14px;font-weight:650;color:var(--fg)}
.ts{margin-top:5px;font-size:12px;color:var(--mut)}
.tfoot{display:flex;justify-content:space-between;align-items:center;margin-top:8px;padding:10px 12px;border:1px dashed var(--line2);border-radius:10px;color:var(--mut);font-size:12.5px}
.tfoot b{color:var(--ok);font-size:14px;font-weight:650}
.tleg{flex:1;min-width:240px;display:grid;grid-template-columns:repeat(auto-fit,minmax(210px,1fr));gap:2px 20px}
.trow{display:flex;align-items:flex-start;gap:10px;padding:8px 0}
.trow .dot{width:10px;height:10px;margin:5px 0 0;flex:none}
.trow .mid{flex:1;min-width:0}
.trow .tn{color:var(--mut);font-size:12.5px}
.trow .tsz{font-size:17px;font-weight:650;line-height:1.2;letter-spacing:-.25px;color:var(--fg)}
.trow .s{color:var(--faint);font-size:12px}
.hdopts{display:grid;grid-template-columns:repeat(auto-fit,minmax(260px,1fr));gap:10px}
.hdwrap{display:flex;gap:20px;align-items:flex-start;flex-wrap:wrap;margin-top:10px}
.hdgrid{display:grid;grid-template-columns:repeat(var(--cols),1fr);gap:2px;flex:1;min-width:280px}
.hdgrid i{display:block;height:11px;border-radius:2px;background:var(--track)}
.hdgrid i.c1,.hdleg i.c1{background:#3fb950}.hdgrid i.c2,.hdleg i.c2{background:#f0b429}.hdgrid i.c3,.hdleg i.c3{background:#f85149}
.hdgrid i.cur{outline:2px solid var(--fg);outline-offset:-1px}
.hdside{width:210px;flex:none}
.hdleg>div{display:flex;align-items:center;gap:8px;margin-bottom:5px;font-size:12.5px;color:var(--mut)}
.hdleg i{display:inline-block;width:10px;height:10px;border-radius:2px;background:var(--track)}
.hdstat{display:grid;grid-template-columns:1fr auto;gap:6px 10px;margin-top:12px;padding-top:10px;border-top:1px solid var(--line)}
.hdstat span{color:var(--mut);font-size:12px}.hdstat b{text-align:right;font-size:13px;color:var(--fg)}
.hdkv{display:grid;grid-template-columns:repeat(auto-fit,minmax(240px,1fr));gap:2px 20px;margin-top:10px}
.hdkv div{display:flex;justify-content:space-between;gap:10px;padding:6px 0;border-bottom:1px solid var(--line);font-size:13px}
.hdkv span{color:var(--mut)}
.isop{border-left:3px solid var(--warn);margin-top:10px}
.isop.grave{border-left-color:var(--err)}
.isop .tt{font-weight:650;font-size:14.5px}.isop .tt.g{color:var(--err)}.isop .tt.l{color:var(--warn)}
.isop p{margin:6px 0 0;font-size:13px;color:var(--mut);line-height:1.55}
.isop .tipx{margin-top:10px;padding:10px 12px;border-radius:8px;background:var(--hover);border:1px solid var(--line);font-size:12.5px;color:var(--mut)}
.pick{display:flex;gap:10px;align-items:flex-start;padding:10px 12px;background:var(--hover);border:1px solid var(--line);border-radius:8px;margin-bottom:8px;cursor:pointer}
.pick.off{opacity:.5;cursor:default}.pick .mid{flex:1;min-width:0}
.warnbox{background:var(--errs);border:1px solid var(--errb);border-radius:8px;padding:10px 12px;margin:10px 0;font-size:13px;color:var(--fg)}
.warnbox ol{margin:6px 0 0;padding-left:20px;color:var(--mut)}
.modal input[type=text]{width:100%;box-sizing:border-box;padding:8px 12px;border-radius:8px;border:1px solid var(--line2);background:var(--card2);color:var(--fg);font:inherit;margin-top:6px}
.savebar{display:flex;align-items:center;gap:12px;flex-wrap:wrap;margin:14px 0 4px}
/* a11y & misc */
.sr-only{position:absolute;width:1px;height:1px;padding:0;margin:-1px;overflow:hidden;clip:rect(0,0,0,0);white-space:nowrap;border:0}
.skip{position:absolute;left:12px;top:-60px;z-index:50;background:var(--acc);color:#fff;padding:10px 16px;border-radius:0 0 10px 10px;font-weight:600;text-decoration:none}
.skip:focus{top:0}
:focus-visible{outline:2px solid rgba(76,141,255,.4);outline-offset:2px}
.nav:focus-visible,.chip:focus-visible,.btn:focus-visible,.opt:focus-visible,.link:focus-visible{outline:2px solid rgba(76,141,255,.4);outline-offset:2px}
.mot{--c:var(--warn);display:inline-block;padding:1px 9px;border-radius:999px;font-size:11px;font-weight:600;color:var(--c);background:color-mix(in srgb,var(--c) 11%,transparent);border:1px solid color-mix(in srgb,var(--c) 18%,transparent)}
.pvl{margin:10px 0 12px}
.pvi{border-bottom:1px solid var(--line)}.pvi:last-child{border-bottom:0}
.pvh{display:flex;align-items:center;gap:8px;width:100%;background:none;border:0;color:var(--fg);font:inherit;padding:9px 4px;cursor:pointer;text-align:left;border-radius:6px}
.pvh:hover{background:var(--hover)}
.pvh .caret{color:var(--mut);width:12px;flex:none}
.pvh .pvn{flex:1;min-width:0;font-size:13.5px}
.pvh .pvz{color:var(--mut);font-weight:600;font-size:13px}
.pv{max-height:190px;overflow:auto;font-size:12.5px;padding:2px 4px 10px 24px}
.pv div{display:flex;justify-content:space-between;gap:12px;padding:2px 0;color:var(--mut)}
.pv div span:first-child{overflow:hidden;text-overflow:ellipsis;white-space:nowrap;min-width:0}
.trrow{display:flex;gap:14px;align-items:center;padding:12px 16px}
.trrow .mid{flex:1;min-width:0}
.trrow .t{font-weight:550;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.trrow .s{color:var(--mut);font-size:12px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.trrow .r{text-align:right;min-width:90px;font-weight:650}
.trrow .r small{display:block;font-weight:400;color:var(--mut);font-size:12px;margin-top:2px}
.smart-hist{margin-top:12px;border-top:1px solid var(--line);padding-top:8px;font-size:12.5px;color:var(--mut)}
.smart-hist div{display:flex;justify-content:space-between;gap:10px;padding:4px 0}
.smart-hist b{color:var(--fg);font-weight:550}
.smartbtns{display:flex;gap:8px;flex-wrap:wrap;margin-top:12px}
/* sobre */
.about{padding:0;overflow:hidden}
.about-hero{display:flex;align-items:flex-start;gap:16px;padding:20px 20px 17px;background:linear-gradient(135deg,var(--accs),transparent 62%);border-bottom:1px solid var(--line)}
.about-mark{width:50px;height:50px;flex:none;border-radius:14px;display:grid;place-items:center;background:var(--accs);border:1px solid var(--accb);color:var(--accsfg)}
.about-mark svg{width:26px;height:26px;fill:none;stroke:currentColor;stroke-width:1.7;stroke-linecap:round;stroke-linejoin:round}
.about-head{flex:1;min-width:0}
.about-title{display:flex;align-items:center;flex-wrap:wrap;font-size:19px;font-weight:700;letter-spacing:-.3px;line-height:1.25;color:var(--fg)}
.about-tag{font-size:13px;color:var(--mut);margin-top:3px;line-height:1.45}
.about-credit{font-size:12.5px;color:var(--mut);margin-top:7px;line-height:1.55}
.about b{font-weight:600;color:var(--fg)}
.about-body{padding:17px 20px 18px}
.about-lead{margin:0 0 14px;font-size:13.5px;line-height:1.65;color:var(--mut)}
.about-feats{display:grid;grid-template-columns:repeat(auto-fit,minmax(200px,1fr));gap:8px;margin-bottom:13px}
.afeat{display:flex;align-items:flex-start;gap:10px;padding:10px 11px;background:var(--card2);border:1px solid var(--line);border-radius:10px}
.afi{--c:var(--acc);width:30px;height:30px;flex:none;border-radius:8px;display:flex;align-items:center;justify-content:center;color:var(--c);background:color-mix(in srgb,var(--c) 12%,transparent);border:1px solid color-mix(in srgb,var(--c) 24%,transparent)}
.afeat:nth-child(2) .afi{--c:var(--ok)}
.afeat:nth-child(3) .afi{--c:var(--warn)}
.afeat:nth-child(4) .afi{--c:var(--ok)}
.afeat:nth-child(5) .afi{--c:#2dd4bf}
.afi svg{width:16px;height:16px;fill:none;stroke:currentColor;stroke-width:1.8;stroke-linecap:round;stroke-linejoin:round}
.afeat b{display:block;font-size:12.5px;line-height:1.3}
.afeat span{display:block;font-size:11.5px;color:var(--mut);line-height:1.42;margin-top:2px}
.about-free{display:flex;align-items:flex-start;gap:10px;padding:12px 14px;border-radius:10px;background:var(--oks);border:1px solid var(--okb);font-size:12.5px;line-height:1.55;color:var(--mut);margin-bottom:9px}
.afree-ic{width:28px;height:28px;flex:none;border-radius:8px;display:flex;align-items:center;justify-content:center;color:var(--ok);background:color-mix(in srgb,var(--ok) 13%,transparent);border:1px solid color-mix(in srgb,var(--ok) 24%,transparent)}
.afree-ic svg{width:15px;height:15px;fill:none;stroke:currentColor;stroke-width:1.9;stroke-linecap:round;stroke-linejoin:round}
.about-free b{color:var(--fg)}
.about-terms{padding:12px 14px;border-radius:10px;background:var(--hover);border:1px solid var(--line);font-size:12px;line-height:1.55;color:var(--mut)}
.about-terms b{display:block;font-size:12.5px;margin-bottom:2px}
.about-foot{display:flex;justify-content:space-between;align-items:center;gap:8px 18px;flex-wrap:wrap;padding:11px 20px;border-top:1px solid var(--line);background:var(--card2);font-size:11.5px;color:var(--mut)}
.about-foot code{display:inline;padding:0;border:0;background:transparent;font-size:11.5px;color:var(--fg);word-break:break-all}
@media(max-width:600px){
  .about-hero{padding:16px;gap:12px}
  .about-mark{width:42px;height:42px;border-radius:12px}
  .about-title{font-size:17px}
  .about-body{padding:14px}
  .about-feats{grid-template-columns:1fr}
  .about-foot{padding:10px 14px}
}
/* transitions */
.card,.btn,.chip,.nav,.opt,.frow.clk,.grp.tg{transition:background-color .15s,border-color .15s,color .15s}
@media(prefers-reduced-motion:reduce){*,*::before,*::after{animation:none !important;transition:none !important;scroll-behavior:auto !important}}
/* splash */
#splash{position:fixed;inset:0;display:flex;align-items:center;justify-content:center;background:var(--bg);z-index:9999;transition:opacity .5s ease,visibility .5s ease}
#splash.hide{opacity:0;visibility:hidden;pointer-events:none}
.splash-inner{text-align:center;animation:splash-in .6s ease both}
#splash .tux{width:140px;height:140px;display:block;margin:0 auto;animation:tux-float 2.6s ease-in-out infinite;filter:drop-shadow(0 12px 24px rgba(0,0,0,.25))}
#splash .splash-title{margin-top:14px;font-size:32px;font-weight:650;letter-spacing:-.6px;color:var(--fg);opacity:0;animation:title-in .6s ease .2s forwards}
#splash .splash-sub{margin-top:4px;font-size:13px;color:var(--mut);opacity:0;animation:title-in .6s ease .35s forwards}
@keyframes splash-in{from{opacity:0;transform:translateY(8px) scale(.985)}to{opacity:1;transform:none}}
@keyframes title-in{from{opacity:0;transform:translateY(6px)}to{opacity:1;transform:none}}
@keyframes tux-float{0%,100%{transform:translateY(0)}50%{transform:translateY(-6px)}}
/* ===== Linux Clean Space 2.1 — camada visual (só sobrescreve estilos) ===== */
:root{--sw:244px;--r:16px;--pad:20px 22px}
body{font-variant-numeric:tabular-nums}
.brand svg{width:28px;height:28px;padding:5px;border-radius:8px;background:var(--accs);border:1px solid var(--accb)}
.brand img{width:30px;height:30px;flex:none;display:block;border-radius:8px}
.nav{padding:7px 10px;min-height:36px;border-radius:8px}
.nav.on{background:var(--hover2);border-color:transparent}
.nav .nt small{display:none}
.nsec{font-size:11px;font-weight:600;letter-spacing:.6px;text-transform:uppercase;color:color-mix(in srgb,var(--mut) 80%,var(--faint));padding:14px 10px 6px}
.nb{margin-left:auto;font-size:11.5px;color:var(--mut);background:var(--hover);border:1px solid var(--line);border-radius:6px;padding:0 6px;line-height:18px}
.diskbody{display:flex;gap:32px;align-items:center;flex-wrap:wrap}
.ringwrap{position:relative;width:148px;height:148px;flex:none}
.ringwrap svg{transform:rotate(-90deg)}
.ringwrap .rc{position:absolute;inset:0;display:grid;place-items:center;text-align:center}
.ringwrap .rc b{font-size:30px;font-weight:650;letter-spacing:-.6px}
.ringwrap .rc span{font-size:12px;color:var(--mut)}
.disk .stat{background:transparent;border:0;border-left:1px solid var(--line);border-radius:0;padding:2px 20px}
.disk .stat:first-child{padding-left:0;border-left:0}
.disk .stats{display:flex;margin:0 0 6px}
.disk .stat .v{font-size:20px}
.legend{display:grid;grid-template-columns:1fr 1fr;gap:0 28px;margin-top:14px}
.legend span{display:flex;align-items:center;padding:6px 0;border-bottom:1px solid var(--line);font-size:13px;color:var(--fg)}
.hero{padding:22px 24px;border-color:var(--accb);background:radial-gradient(120% 140% at 0% 0%,rgba(76,141,255,.15),transparent 55%),linear-gradient(180deg,rgba(63,185,80,.06),transparent),var(--card)}
.hero .ht{font-size:13px;font-weight:550;color:var(--mut)}
.hero .hs{margin-top:4px}
.hero .hs b{font-size:24px;letter-spacing:-.6px;margin-right:4px}
.btn{border-radius:9px}
.btn.pri.big{min-height:44px;padding:0 22px;box-shadow:inset 0 1px 0 rgba(255,255,255,.18),0 6px 18px -6px rgba(76,141,255,.6)}
.tile{padding:12px 16px;border-radius:12px}
.tile b{font-size:26px;letter-spacing:-.5px}
.tiles.w4{grid-template-columns:repeat(3,1fr) 1.3fr}
.tchart{justify-content:space-between;gap:6px}
.bars{display:flex;align-items:flex-end;gap:5px;height:48px}
.bars i{flex:1;border-radius:4px 4px 2px 2px;background:color-mix(in srgb,var(--acc) 30%,var(--track))}
.bars i.n{background:var(--acc)}
.okd{margin-left:auto;width:8px;height:8px;border-radius:50%;background:var(--ok);box-shadow:0 0 0 3px color-mix(in srgb,var(--ok) 16%,transparent)}
.okd.w{background:var(--warn);box-shadow:0 0 0 3px color-mix(in srgb,var(--warn) 16%,transparent)}
.okd.e{background:var(--err);box-shadow:0 0 0 3px color-mix(in srgb,var(--err) 16%,transparent)}
.lst{background:var(--card);border:1px solid var(--line);border-radius:var(--r);overflow:hidden;margin:18px 0 10px;box-shadow:var(--sh)}
.lst .lg{--tc:var(--ok)}.lst .lg.t-warn{--tc:var(--warn)}.lst .lg.t-man{--tc:var(--acc)}
.lst .lg+.lg{border-top:1px solid var(--line)}
.lst .grp,.lst .grp.tg{margin:0;padding:14px 16px;gap:12px;flex-wrap:nowrap;border-radius:0}
.lst .grp.tg:hover{background:var(--hover)}
.lst .gi{width:36px;height:36px;flex:none;border-radius:10px;display:flex;align-items:center;justify-content:center;background:linear-gradient(145deg,color-mix(in srgb,var(--tc) 78%,#fff),var(--tc));box-shadow:inset 0 1px 0 rgba(255,255,255,.3),0 4px 10px -4px color-mix(in srgb,var(--tc) 70%,transparent)}
.lst .gi svg{width:19px;height:19px;fill:none;stroke:#fff;stroke-width:1.9;stroke-linecap:round;stroke-linejoin:round}
.lst .gx{flex:1;min-width:0;display:flex;flex-direction:column;gap:2px}
.lst .gl{display:flex;align-items:center;gap:8px}
.lst .grp .gt{font-size:14.5px}
.lst .grp .gs{flex:none;min-width:0;font-size:12.5px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.lst .grp .gz{font-size:14px;font-weight:650;min-width:64px;text-align:right}
.lst .card{margin:0;border:0;border-top:1px solid var(--line);border-radius:0;box-shadow:none;background:transparent;padding:14px 16px 14px 28px}
.lst .card:hover{background:color-mix(in srgb,var(--hover) 45%,transparent)}
.lst .card .ico{color:var(--tc);background:color-mix(in srgb,var(--tc) 13%,transparent);border-color:color-mix(in srgb,var(--tc) 26%,transparent)}
.ins-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));gap:10px;margin:12px 0}
.ins{position:relative;display:flex;flex-direction:column;align-items:flex-start;gap:2px;text-align:left;padding:14px;background:var(--card);border:1px solid var(--line);border-radius:var(--r);color:var(--fg);font:inherit;cursor:pointer;box-shadow:var(--sh);transition:background-color .15s,border-color .15s}
.ins:hover{border-color:color-mix(in srgb,var(--c) 45%,var(--line));background:color-mix(in srgb,var(--c) 6%,var(--card))}
.ins .ti{margin-bottom:8px}
.ins .iv{font-size:20px;font-weight:650;letter-spacing:-.4px}
.ins .il{font-size:13px;font-weight:550}
.ins .is{font-size:12px;color:var(--mut)}
.ins .ich{position:absolute;right:12px;top:14px}
.ich{width:16px;height:16px;flex:none;fill:none;stroke:var(--faint);stroke-width:2;stroke-linecap:round;stroke-linejoin:round}
.tr2.clk{cursor:pointer;border-radius:10px;padding:9px 8px;margin:0 -8px;transition:background-color .15s}
.tr2.clk:hover{background:var(--hover)}
.tr2.clk:hover .ich,.ins:hover .ich{stroke:var(--acc)}
.tr2 .ich{align-self:center}
.dh{display:flex;align-items:center;gap:12px;padding:14px 16px;margin-top:12px}
.dh .dm{flex:1;min-width:0}.dh .dt{font-size:15px;font-weight:650}.dh .ds{font-size:12.5px;color:var(--mut)}
.dh .dv{font-size:18px;font-weight:650;white-space:nowrap}
@media(max-width:900px){.tiles.w4{grid-template-columns:1fr 1fr}.diskbody{gap:20px}.legend{grid-template-columns:1fr}}
</style></head><body>
<div id="splash" aria-hidden="true">
  <div class="splash-inner">
    <img class="tux" src="/logo.svg" alt="Linux Clean Space" width="140" height="140">
    <div class="splash-title">Linux Clean Space</div>
    <div class="splash-sub">Storage manager for Linux</div>
  </div>
</div>

<a class="skip" href="#app">Pular para o conteúdo</a>
<div id="side" role="navigation" aria-label="Seções do aplicativo"></div><div id="main"><main id="app" tabindex="-1"></main></div><div id="modal"></div><div id="live" class="sr-only" aria-live="polite" aria-atomic="true"></div>
<script nonce="__CSP_NONCE__">
const T="__TOKEN__",AUTOR="__AUTOR__",VERSAO="__VERSAO__";
const $=s=>document.querySelector(s);
const esc=s=>String(s==null?"":s).replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const fmt=n=>{if(n==null)return "?";const u=["B","KB","MB","GB","TB"];let i=0;n=Number(n);while(n>=1024&&i<4){n/=1024;i++}return (i===0?n.toFixed(0):n.toFixed(1))+" "+u[i]};
const num=n=>Number(n||0).toLocaleString("pt-BR");
function fmtDur(s){s=Math.max(0,Math.round(s));if(s<5)return "alguns segundos";if(s<60)return s+" s";const m=Math.floor(s/60),r=s%60;if(m<10)return m+" min"+(r?" "+String(r).padStart(2,"0")+" s":"");if(m<60)return m+" min";return Math.floor(m/60)+" h "+(m%60)+" min"}
function clock(s){s=Math.max(0,Math.round(s));const m=Math.floor(s/60);return m+":"+String(s%60).padStart(2,"0")}
function ago(ts){const d=Math.floor((Date.now()/1000-ts)/86400);if(d<=0)return "hoje";if(d===1)return "ontem";if(d<60)return "há "+d+" dias";if(d<730)return "há "+Math.round(d/30)+" meses";return "há "+Math.round(d/365)+" anos"}
const daysSince=ts=>Math.floor((Date.now()/1000-ts)/86400);
const short=p=>{const h=S.result&&S.result.home;return h&&(p===h||p.startsWith(h+"/"))?"~"+p.slice(h.length):p};
async function api(p,o){o=o||{};const r=await fetch(p,Object.assign({},o,{headers:{"X-Token":T,"Content-Type":"application/json"}}));return r.json()}
const post=(p,b)=>api(p,{method:"POST",body:JSON.stringify(b||{})});
async function pool(items,n,fn){const q=[...items];await Promise.all(Array.from({length:n},async()=>{while(q.length){await fn(q.shift())}}))}
const IC={
folder:'<path d="M22 19a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h5l2 3h9a2 2 0 0 1 2 2z"/>',
package:'<path d="M16.5 9.4 7.5 4.21"/><path d="M21 16V8a2 2 0 0 0-1-1.73l-7-4a2 2 0 0 0-2 0l-7 4A2 2 0 0 0 3 8v8a2 2 0 0 0 1 1.73l7 4a2 2 0 0 0 2 0l7-4A2 2 0 0 0 21 16z"/><polyline points="3.27 6.96 12 12.01 20.73 6.96"/><line x1="12" y1="22.08" x2="12" y2="12"/>',
clock:'<circle cx="12" cy="12" r="10"/><polyline points="12 6 12 12 16 14"/>',
image:'<rect x="3" y="3" width="18" height="18" rx="2"/><circle cx="8.5" cy="8.5" r="1.5"/><polyline points="21 15 16 10 5 21"/>',
file:'<path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/><line x1="16" y1="13" x2="8" y2="13"/><line x1="16" y1="17" x2="8" y2="17"/>',
doc:'<path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/>',
download:'<path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="7 10 12 15 17 10"/><line x1="12" y1="15" x2="12" y2="3"/>',
music:'<path d="M9 18V5l12-2v13"/><circle cx="6" cy="18" r="3"/><circle cx="18" cy="16" r="3"/>',
video:'<rect x="2" y="2" width="20" height="20" rx="2.18"/><line x1="7" y1="2" x2="7" y2="22"/><line x1="17" y1="2" x2="17" y2="22"/><line x1="2" y1="12" x2="22" y2="12"/>',
monitor:'<rect x="2" y="3" width="20" height="14" rx="2"/><line x1="8" y1="21" x2="16" y2="21"/><line x1="12" y1="17" x2="12" y2="21"/>',
home:'<path d="M3 11l9-8 9 8"/><path d="M5 10v10h14V10"/>',
grid:'<rect x="3" y="3" width="7" height="7" rx="1"/><rect x="14" y="3" width="7" height="7" rx="1"/><rect x="3" y="14" width="7" height="7" rx="1"/><rect x="14" y="14" width="7" height="7" rx="1"/>',
search:'<circle cx="11" cy="11" r="8"/><line x1="21" y1="21" x2="16.65" y2="16.65"/>',
disk:'<line x1="22" y1="12" x2="2" y2="12"/><path d="M5.45 5.11L2 12v6a2 2 0 0 0 2 2h16a2 2 0 0 0 2-2v-6l-3.45-6.89A2 2 0 0 0 16.76 4H7.24a2 2 0 0 0-1.79 1.11z"/><line x1="6" y1="16" x2="6.01" y2="16"/><line x1="10" y1="16" x2="10.01" y2="16"/>',
gear:'<circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 0 1 0 2.83 2 2 0 0 1-2.83 0l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 0 1-2 2 2 2 0 0 1-2-2v-.09A1.65 1.65 0 0 0 9 19.4a1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 0 1-2.83 0 2 2 0 0 1 0-2.83l.06-.06a1.65 1.65 0 0 0 .33-1.82 1.65 1.65 0 0 0-1.51-1H3a2 2 0 0 1-2-2 2 2 0 0 1 2-2h.09A1.65 1.65 0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 0 1 0-2.83 2 2 0 0 1 2.83 0l.06.06a1.65 1.65 0 0 0 1.82.33H9a1.65 1.65 0 0 0 1-1.51V3a2 2 0 0 1 2-2 2 2 0 0 1 2 2v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 0 1 2.83 0 2 2 0 0 1 0 2.83l-.06.06a1.65 1.65 0 0 0-.33 1.82V9a1.65 1.65 0 0 0 1.51 1H21a2 2 0 0 1 2 2 2 2 0 0 1-2 2h-.09a1.65 1.65 0 0 0-1.51 1z"/>',
sun:'<circle cx="12" cy="12" r="5"/><line x1="12" y1="1" x2="12" y2="3"/><line x1="12" y1="21" x2="12" y2="23"/><line x1="4.22" y1="4.22" x2="5.64" y2="5.64"/><line x1="18.36" y1="18.36" x2="19.78" y2="19.78"/><line x1="1" y1="12" x2="3" y2="12"/><line x1="21" y1="12" x2="23" y2="12"/><line x1="4.22" y1="19.78" x2="5.64" y2="18.36"/><line x1="18.36" y1="5.64" x2="19.78" y2="4.22"/>',
moon:'<path d="M21 12.79A9 9 0 1 1 11.21 3 7 7 0 0 0 21 12.79z"/>',
info:'<circle cx="12" cy="12" r="10"/><line x1="12" y1="16" x2="12" y2="12"/><line x1="12" y1="8" x2="12.01" y2="8"/>'};
IC.pulse='<polyline points="22 12 18 12 15 21 9 3 6 12 2 12"/>';
IC.trash='<polyline points="3 6 5 6 21 6"/><path d="M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6"/><path d="M10 11v6M14 11v6"/><path d="M9 6V4a1 1 0 0 1 1-1h4a1 1 0 0 1 1 1v2"/>';
IC.copy='<rect x="9" y="9" width="13" height="13" rx="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/>';
IC.expand='<polyline points="15 3 21 3 21 9"/><polyline points="9 21 3 21 3 15"/><line x1="21" y1="3" x2="14" y2="10"/><line x1="3" y1="21" x2="10" y2="14"/>';
IC.shield='<path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/><polyline points="9 12 11 14 15 10"/>';
IC.alert='<path d="M10.29 3.86L1.82 18a2 2 0 0 0 1.71 3h16.94a2 2 0 0 0 1.71-3L13.71 3.86a2 2 0 0 0-3.42 0z"/><line x1="12" y1="9" x2="12" y2="13"/><line x1="12" y1="17" x2="12.01" y2="17"/>';
IC.userfolder='<path d="M22 19a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h5l2 3h9a2 2 0 0 1 2 2z"/><circle cx="12" cy="12.5" r="2"/><path d="M8.5 18c.6-1.6 1.9-2.5 3.5-2.5s2.9.9 3.5 2.5"/>';
const svg=n=>`<svg viewBox="0 0 24 24">${IC[n]||IC.folder}</svg>`;
const ico=n=>`<div class="ico">${svg(n)}</div>`;

let S={view:"home",disks:[],disk:"/",cats:[],folders:[],sizes:{},sel:new Set(),status:{},open:new Set(),det:{},last:null,cleaning:false,
  apps:null,tab:"apps",q:"",sort:"size",uf:"all",fk:"all",rows:[],use:{state:"idle",data:{}},un:null,
  cfg:{dias_sem_uso:30},dry:false,
  scan:{state:"idle"},scope:"home",dup:false,rview:"idle",result:null,rtab:"home",tpath:[],tr:null,scanErr:"",ssel:new Set(),ssz:{},sinfo:"",bk:null,
  smartLog:null,cfgMsg:""};
S.hd={disks:null,dev:"",st:{state:"idle"},err:""};
S.iso=null;
const curDisk=()=>S.disks.find(d=>d.mount===S.disk)||S.disks[0];

/* ---------- barra lateral ---------- */
const NAV=[["home","Visão geral","home","Espaço e limpeza dos discos"],["apps","Aplicativos instalados","grid","Pacotes e Flatpaks"],["scan","Verificação profunda","search","Grandes, duplicados e lixo"],["trash","Lixeira","trash","Restaurar ou esvaziar"],["hd","Integridade do disco","pulse","Estado e saúde do disco"]];
function sideHtml(){
  const hdSt=()=>{const st=S.hd&&S.hd.st;return st&&st.state==="done"?(st.bad>0?"Falhas de leitura encontradas":st.slow>0?"Blocos lentos encontrados":"Última verificação sem problemas"):""};
  const badge=n=>{
    if(n[0]==="apps"&&S.apps)return `<span class="nb">${S.apps.pacman.filter(p=>p.app).length+S.apps.flatpak.filter(f=>f.kind==="app").length}</span>`;
    const t=n[0]==="hd"?hdSt():"",st=S.hd&&S.hd.st;
    if(t)return `<span class="okd${st.bad>0?" e":st.slow>0?" w":""}" title="${t}"></span>`;
    return "";
  };
  const lbl=n=>n[0]==="hd"&&hdSt()?n[1]+": "+hdSt():n[1];
  const b=n=>`<button class="nav${S.view===n[0]?" on":""}" data-a="view" data-v="${n[0]}" title="${n[1]}" aria-label="${lbl(n)}"${S.view===n[0]?' aria-current="page"':""}>${svg(n[2])}<span class="nt">${n[1]}${n[3]?`<small>${n[3]}</small>`:""}</span>${badge(n)}</button>`;
  return `<div class="brand"><img src="/logo.svg" alt="" width="30" height="30"><span>Linux Clean Space</span></div><div class="nsec">Espaço</div>${b(NAV[0])}${b(NAV[1])}<div class="nsec">Análise</div>${b(NAV[2])}${b(NAV[3])}${b(NAV[4])}<div class="grow"></div>${b(["settings","Configurações","gear"])}`;
}

function syncSide(){const el=$("#side");if(!el)return;const h=sideHtml();if(el.__h!==h){el.innerHTML=h;el.__h=h}}

/* ---------- visão geral ---------- */
function catsD(){return S.cats.filter(c=>(c.mount||"/")===S.disk)}
function foldersD(){return S.folders.filter(f=>(f.mount||"/")===S.disk)}
function segments(d){
  if(!d||d.mount!=="/"||!S.apps)return null;
  const temp=catsD().reduce((a,c)=>a+(S.sizes[c.key]||0),0),fold=foldersD().reduce((a,c)=>a+(S.sizes[c.key]||0),0);
  let seg=[{n:"Aplicativos e sistema",v:S.apps.pacman_total,c:"#4c8dff"},{n:"Flatpak",v:S.apps.flatpak_total,c:"#a78bfa"},{n:"Temporários e cache",v:temp,c:"#f0b429"},{n:"Suas pastas",v:fold,c:"#2dd4bf"}];
  const sum=seg.reduce((a,s)=>a+s.v,0);
  if(sum>d.used){const k=d.used/sum;seg=seg.map(s=>({...s,v:s.v*k}))}
  seg.push({n:"Outros",v:Math.max(0,d.used-seg.reduce((a,s)=>a+s.v,0)),c:"#6b7280"});
  return seg;
}
function ringHtml(d,seg){
  const C=364.4,t=d.total||1;let off=0;
  const arcs=(seg||[{v:d.used,c:"#4c8dff"}]).map(s=>{const L=Math.max(0,s.v/t*C),a=`<circle cx="74" cy="74" r="58" stroke="${s.c}" stroke-dasharray="${Math.max(0,L-3).toFixed(1)} ${C}" stroke-dashoffset="${(-off).toFixed(1)}"/>`;off+=L;return a}).join("");
  const pct=Math.round(d.used/t*100);
  return `<div class="ringwrap"><svg width="148" height="148" viewBox="0 0 148 148" role="img" aria-label="${pct}% em uso"><g fill="none" stroke-width="14"><circle cx="74" cy="74" r="58" stroke="var(--track)"/>${arcs}</g></svg><div class="rc"><div><b>${pct}%</b><br><span>em uso</span></div></div></div>`;
}
function renderHome(){
  syncSide();
  if(!S.col)S.col=new Set(["man"]);
  if(S.hist===undefined){S.hist=null;loadHist()}
  const d=curDisk(),used=d?d.used:0;
  let h=`<div class="crumb"><span>Sistema</span><i>›</i>Linux Clean Space</div>`;
  if(S.last&&Date.now()-S.last.t<10300)h+=`<div class="banner done" role="status" style="--el:-${((Date.now()-S.last.t)/1000).toFixed(2)}s"><span class="bck">✓</span><span>${S.dry?"Simulação: eu liberaria ":"Liberei "}${fmt(S.last.freed)}${S.last.note?` <span class="mut" style="font-weight:400">· ${esc(S.last.note)}</span>`:""}${S.last.errs.length?` <span class="err" style="font-weight:400">· ${esc(S.last.errs.join(" · "))}</span>`:""}</span><i class="bbar"></i></div>`;
  if(S.disks.length>1)h+=`<div class="chips">${S.disks.map(x=>`<button class="chip${x.mount===S.disk?" on":""}" data-a="disk" data-v="${esc(x.mount)}">${esc(x.label)}</button>`).join("")}</div>`;
  if(d){
    const seg=segments(d), pct=d.total?Math.round(d.used/d.total*100):0;
    h+=`<div class="card disk">
      <div class="card-head mb">
        <div>
          <h2>${esc(d.label)}</h2>
          <div class="desc mt8">Estado geral: ${pct>=90?`<span class="err">Crítico</span>`:pct>=75?`<span style="color:var(--warn)">Atenção</span>`:`<span class="ok">Saudável</span>`} · ${pct}% em uso</div>
        </div>
        <span class="pill">${fmt(d.total)} total</span>
      </div>
      <div class="diskbody">${ringHtml(d,seg)}<div style="flex:1;min-width:300px">
      <div class="stats mb12">
        <div class="stat"><div class="k">Usado</div><div class="v">${fmt(d.used)}</div></div>
        <div class="stat"><div class="k">Disponível</div><div class="v ok">${fmt(d.free)}</div></div>
        <div class="stat"><div class="k">Capacidade</div><div class="v">${fmt(d.total)}</div></div>
      </div>
      `;
    if(seg)h+=`<div class="legend">${seg.map(s=>`<span><i class="dot" style="background:${s.c}"></i>${esc(s.n)} · ${fmt(s.v)}</span>`).join("")}</div>`;
    else if(d.mount==="/")h+=`<div class="legend"><span><span class="spin"></span> analisando aplicativos...</span></div>`;
    h+=`</div></div></div>`;
  }
  const CD=catsD(),safe=CD.filter(c=>(c.risco||"seguro")==="seguro"),safeLoad=safe.some(c=>S.sizes[c.key]===undefined),safeSz=safe.reduce((a,c)=>a+(S.sizes[c.key]||0),0);
  if(CD.length)h+=`<div class="card hero">
    <div>
      <div class="ht">Liberar espaço agora</div>
      <div class="hs">${safeLoad?`<span class="spin"></span> Calculando recomendações seguras de limpeza...`:(safeSz?`Recomendação: você pode liberar <b>${fmt(safeSz)}</b> com itens seguros. O sistema recria esses arquivos automaticamente.`:`Nenhum item seguro recomendado para limpeza no momento.`)}</div>
    </div>
    <button class="btn pri big" data-a="quick" ${safeLoad||!safeSz||S.cleaning?"disabled":""}>${safeLoad?`Calculando...`:safeSz?`Liberar ${fmt(safeSz)}`:`Nada a liberar`}</button>
  </div>`;
  if(!CD.length)h+=`<div class="card"><div class="item">${ico("search")}<div class="body"><div class="top"><span class="nm">Nada para limpar automaticamente aqui</span><button class="btn pri" data-a="scandisk">Verificar este disco</button></div><div class="desc">Este disco não tem caches nem lixeira para limpar. A Verificação profunda mostra arquivos grandes, duplicados e lixo esquecido.</div></div></div></div>`;
  h+=trashHint();
  h+=histHtml();
  const grpH=(key,icon,title,desc,n,fec,todos,sz,loading,selBtn)=>`<div class="grp tg${fec?" fechado":""}" data-a="grp" data-v="${key}" role="button" tabindex="0" aria-expanded="${!fec}"><span class="gi">${svg(icon)}</span><span class="gx"><span class="gl"><span class="gt">${title}</span><span class="gn">${n}</span></span><span class="gs">${desc}</span></span>${selBtn?`<button class="link gm" data-a="grpsel" data-v="${key}">${todos?"Desmarcar todos":"Marcar todos"}</button>`:""}<span class="gz">${loading?`<span class="spin"></span>`:fmt(sz)}</span><svg class="chev" viewBox="0 0 24 24"><path d="M6 9l6 6 6-6"/></svg></div>`;
  let lst="";
  [["seguro","Seguro de limpar","Arquivos recriáveis pelo sistema. Remoção segura.","ok","shield"],["confira","Confira antes","Pode afetar algo que você usa. Revise os detalhes antes de limpar.","warn","alert"]].forEach(g=>{
    const L=CD.filter(c=>(c.risco||"seguro")===g[0]);if(!L.length)return;
    const gs=L.reduce((a,c)=>a+(S.sizes[c.key]||0),0),gl=L.some(c=>S.sizes[c.key]===undefined);
    const fec=S.col.has(g[0]),todos=L.every(c=>S.sel.has(c.key));
    lst+=`<section class="lg t-${g[3]}">`+grpH(g[0],g[4],g[1],g[2],L.length,fec,todos,gs,gl,true)+(fec?"":L.map(c=>cardHtml(c,used,true)).join(""))+`</section>`;
  });
  if(foldersD().length){const F=foldersD(),fec=S.col.has("man"),fs=F.reduce((a,c)=>a+(S.sizes[c.key]||0),0);
    lst+=`<section class="lg t-man">`+grpH("man","userfolder","Só manual","Suas pastas pessoais (somente leitura). Você decide o que remover.",F.length,fec,false,fs,F.some(c=>S.sizes[c.key]===undefined),false)+(fec?"":F.map(c=>cardHtml(c,used,false)).join(""))+`</section>`}
  if(lst)h+=`<div class="lst">${lst}</div>`;
  const keys=[...S.sel],est=keys.reduce((a,k)=>a+(S.sizes[k]||0),0);
  h+=`<div class="actionbar"><div class="in"><button class="btn" data-a="toggleall" ${CD.length?"":"disabled"}>${CD.length&&S.sel.size===CD.length?"Limpar seleção":"Selecionar tudo"}</button><span class="grow mut small">${keys.length?`<span class="fw600">${keys.length}</span> selecionado(s) · ~${fmt(est)} recuperáveis`:`Selecione itens para limpar`} ${S.dry?`<span class="badge warn">modo simulação</span>`:""}</span><button class="btn pri" data-a="clean" ${keys.length&&!S.cleaning?"":"disabled"}>Limpar agora</button></div></div>`;
  $("#app").innerHTML=h;
}
function cardHtml(c,used,temp){
  const sz=S.sizes[c.key],load=sz===undefined,frac=used&&sz?sz/used:0,st=S.status[c.key]||"";
  let stt="",riskBadge=(c.risco||"seguro")==="seguro"?`<span class="badge okb">Seguro</span>`:`<span class="badge warn">Revisar</span>`;
  if(st==="run")stt=` <span class="spin"></span> <span class="mut small">limpando...</span>`;else if(st==="ok")stt=` <span class="ok small">✓ limpo</span>`;else if(st.startsWith("err:"))stt=` <span class="err small">${esc(st.slice(4))}</span>`;
  let h=`<div class="card"><div class="item">`;
  if(temp)h+=`<input type="checkbox" data-a="toggle" data-v="${esc(c.key)}" aria-label="Incluir ${esc(c.nome)} na limpeza" ${S.sel.has(c.key)?"checked":""} ${S.cleaning?"disabled":""}>`;
  h+=ico(c.icon)+`<div class="body"><div class="top"><div><span class="nm">${esc(c.nome)}</span> ${riskBadge}${c.root?`<span class="badge">pede senha</span>`:""}${stt}<div class="desc">${esc(c.desc)}</div></div><span class="sz">${load?`<span class="spin"></span>`:fmt(sz)}</span></div>`;
  h+=`<div class="bar thin mt10"><div class="seg" style="width:${Math.min(100,frac*100)}%;background:var(--acc)"></div></div>`;
  h+=`<div class="toolbar mt8"><button class="link" data-a="details" data-v="${esc(c.key)}">${S.open.has(c.key)?"Ocultar detalhes":"Ver detalhes"}</button>`;
  if(!temp)h+=`<button class="link" data-a="openfolder" data-v="${esc(c.key)}">Abrir pasta</button>`;
  h+=`</div>`;
  if(S.open.has(c.key)){const dt=S.det[c.key];h+=`<div class="det">${!dt?`<span class="spin"></span>`:(dt.length?dt.map(x=>`<div><span>${esc(x.nome)}</span><span>${fmt(x.size)}</span></div>`).join(""):`<div>(sem detalhes)</div>`)}</div>`}
  return h+`</div></div></div>`;
}

/* ---------- aplicativos ---------- */
function usoInfo(r){
  if(!r.ukey||S.use.state!=="done")return null;
  const u=S.use.data[r.ukey];if(!u)return null;
  if(u.now)return{txt:"Em uso agora",cls:"okb",tip:"O aplicativo está aberto neste momento."};
  if(!u.ts)return{txt:"Sem registro de uso",cls:"nada",tip:"Não encontrei nenhum sinal de uso deste aplicativo."};
  const d=daysSince(u.ts),thr=S.cfg.dias_sem_uso;
  const txt=d<=0?"Usado hoje":d===1?"Não usado há 1 dia":"Não usado há "+d+" dias";
  const cls=d<=0?"hoje":d>=thr?"warn":d>=7?"velho":"rec";
  return{txt,cls,tip:`Estimativa a partir de: ${u.src} (${new Date(u.ts*1000).toLocaleDateString("pt-BR")})`};
}
function verNums(r){let s=(r.fver||"").match(/\d+(?:\.\d+)*/);s=s?s[0]:null;if(!s){const t=(r.title||"").match(/version\s+(\d+(?:\.\d+)*)/i);s=t?t[1]:null}return s?s.split(".").map(Number):null}
function cmpVer(a,b){for(let i=0;i<Math.max(a.length,b.length);i++){const d=(a[i]||0)-(b[i]||0);if(d)return d}return 0}
function marcarAntigos(rows){
  const g={};
  rows.forEach(r=>{if(r.fkind!=="runtime")return;const base=(r.title||"").replace(/\s*version\s+\d+(\.\d+)*/i,"").trim(),k=r.fid+"|"+base;(g[k]=g[k]||[]).push(r)});
  Object.values(g).forEach(L=>{if(L.length<2)return;const vs=L.map(verNums);if(vs.some(v=>!v))return;let best=vs[0];vs.forEach(v=>{if(cmpVer(v,best)>0)best=v});L.forEach((r,i)=>{if(cmpVer(vs[i],best)<0)r.antigo=true})})
}
function buildRows(){
  const A=S.apps;if(!A)return[];let rows=[];
  const pk=p=>({title:p.display||p.name,sub:p.name+" · "+p.version,desc:p.desc,size:p.size,date:p.date,badge:p.reason==="explicit"?"Instalado por você":"Dependência",icon:p.icon||p.name,kind:"pacman",id:p.name,ukey:p.app?"pacman:"+p.name:"",
    lock:p.protected?{l:"Protegido",t:"Pacote essencial do sistema"}:(p.req.length?{l:"Em uso",t:"Outros pacotes dependem dele: "+p.req.slice(0,10).join(", ")+(p.req.length>10?"...":"")}:null)});
  const fp=f=>({title:f.name,sub:f.id+(f.version?" · "+f.version:"")+" · Flatpak",desc:f.kind==="runtime"?"Runtime do Flatpak":"",size:f.size,date:"",badge:f.kind==="runtime"?"Runtime":"Flatpak",icon:f.id,kind:"flatpak",id:f.id,inst:f.inst,fid:f.id,fkind:f.kind,fver:f.version||"",ukey:f.kind==="app"?"flatpak:"+f.id:"",
    lock:f.kind==="runtime"?{l:"Runtime",t:"Runtimes sem uso são removidos na Visão geral"}:null});
  if(S.tab==="apps")rows=A.pacman.filter(p=>p.app).map(pk).concat(A.flatpak.filter(f=>f.kind==="app").map(fp));
  else if(S.tab==="all")rows=A.pacman.map(pk);else{rows=A.flatpak.map(fp);marcarAntigos(rows);if(S.fk==="app")rows=rows.filter(r=>r.fkind==="app");else if(S.fk==="runtime")rows=rows.filter(r=>r.fkind==="runtime")}
  const q=S.q.trim().toLowerCase();
  if(q)rows=rows.filter(r=>(r.title+" "+r.sub+" "+r.desc).toLowerCase().includes(q));
  if(S.uf!=="all"){const thr=S.cfg.dias_sem_uso;rows=rows.filter(r=>{const u=r.ukey&&S.use.data[r.ukey];if(!u)return false;if(S.uf==="old")return !u.now&&u.ts&&daysSince(u.ts)>=thr;return !u.now&&!u.ts})}
  const k=r=>{const u=r.ukey&&S.use.data[r.ukey];if(!u)return 9e12;if(u.now)return 9e12+1;return u.ts||9e12-1};
  if(S.sort==="size")rows.sort((a,b)=>b.size-a.size);else if(S.sort==="name")rows.sort((a,b)=>a.title.localeCompare(b.title));
  else if(S.sort==="uso")rows.sort((a,b)=>k(a)-k(b));else rows.sort((a,b)=>(b.date||"").localeCompare(a.date||""));
  return rows;
}
function renderApps(keepFocus){syncSide();
  let h=`<div class="crumb"><span>Sistema</span><i>›</i>Aplicativos instalados</div>`;
  if(!S.apps){$("#app").innerHTML=h+`<div class="card"><div class="empty"><span class="spin"></span> Lendo os aplicativos instalados...</div></div>`;return}
  const tabs=[["apps","Aplicativos"],["all","Todos os pacotes"],["flatpak","Flatpak"]];
  S.rows=buildRows();const total=S.rows.reduce((a,r)=>a+r.size,0),thr=S.cfg.dias_sem_uso;
  h+=`<div class="card compact mb12"><div class="toolbar between">
    <div class="chips flush">${tabs.map(t=>`<button class="chip${S.tab===t[0]?" on":""}" data-a="apptab" data-v="${t[0]}">${t[1]}</button>`).join("")}</div>
    <div class="mut small">${S.rows.length} itens · <span class="fw600">${fmt(total)}</span>${S.use.state==="done"&&S.uf!=="all"?" · último uso estimado":""}</div>
  </div>`;
  if(S.tab==="flatpak")h+=`<div class="chips mt10 flush"><span class="mut small">Mostrar:</span>`+[["all","Tudo"],["app","Apps"],["runtime","Runtimes"]].map(t=>`<button class="chip${S.fk===t[0]?" on":""}" data-a="fk" data-v="${t[0]}">${t[1]}</button>`).join("")+`</div>`;
  h+=`<div class="chips mt10 flush"><span class="mut small">Uso:</span>`+[["all","Qualquer"],["old","Não usados recentemente"],["none","Sem registro"]].map(t=>`<button class="chip${S.uf===t[0]?" on":""}" data-a="uf" data-v="${t[0]}">${t[1]}</button>`).join("");
  if(S.uf==="old")h+=`<span class="mut small">há mais de</span><select class="sel" id="days">${[30,60,90,180,365].map(n=>`<option value="${n}"${n===thr?" selected":""}>${n} dias</option>`).join("")}</select>`;
  if(S.use.state!=="done")h+=`<span class="mut small"><span class="spin"></span> calculando uso...</span>`;
  h+=`</div></div>`;
  h+=`<div class="tools"><input id="q" placeholder="Pesquisar por nome ou descrição" value="${esc(S.q)}"><select id="sort">${[["size","Tamanho"],["name","Nome"],["date","Mais recentes"],["uso","Mais tempo sem uso"]].map(o=>`<option value="${o[0]}"${S.sort===o[0]?" selected":""}>${o[1]}</option>`).join("")}</select></div>`;
  if(S.tab==="flatpak"){const vel=S.rows.filter(r=>r.antigo);if(vel.length)h+=`<div class="tip">${vel.length} runtime(s) em versão antiga (${fmt(vel.reduce((a,r)=>a+r.size,0))}). Se nenhum app usa, dá para remover em <button class="link" data-a="view" data-v="home">Visão geral › Runtimes Flatpak sem uso</button>.</div>`}
  if(!S.rows.length)h+=`<div class="card"><div class="empty">${S.uf!=="all"&&S.use.state!=="done"?"Calculando...":"Nenhum aplicativo encontrado."}</div></div>`;
  h+=S.rows.slice(0,1500).map((r,i)=>{const u=usoInfo(r);
    const metaParts=[esc(r.sub.replace(/ · /g," • ")),esc(r.badge)].filter(Boolean);
    if(u)metaParts.push(`<span class="u ${u.cls}" title="${esc(u.tip)}">${esc(u.txt)}</span>`);
    if(r.antigo)metaParts.push(`<span class="u velho" title="Há uma versão mais nova instalada. Se nenhum app usa esta, ela é removida em Visão geral › Runtimes Flatpak sem uso.">Versão antiga</span>`);
    const meta=metaParts.join(` <span class="mut">•</span> `);
    return `<div class="card app"><div class="aic${r.fkind==="runtime"?" rt":""}">${r.fkind==="runtime"?svg("package"):esc((r.title[0]||"?").toUpperCase())+`<img loading="lazy" src="/icon?n=${encodeURIComponent(r.icon)}" onerror="this.style.display='none'">`}</div><div class="mid"><div class="t" title="${esc(r.title)}">${esc(r.title)}</div><div class="s">${meta}</div>${r.desc?`<div class="d" title="${esc(r.desc)}">${esc(r.desc)}</div>`:""}</div><div class="r"><div class="sz2"${r.date?` title="Instalado em ${esc(r.date)}"`:""}>${fmt(r.size)}</div>${r.lock?`<span class="pill" title="${esc(r.lock.t)}">${esc(r.lock.l)}</span>`:`<button class="btn dng" data-a="uninstall" data-v="${i}">Desinstalar</button>`}</div></div>`}).join("");
  $("#app").innerHTML=h;
  if(keepFocus){const q=$("#q");q.focus();q.setSelectionRange(q.value.length,q.value.length)}
}
function unModal(){
  const u=S.un;if(!u){modal("");return}
  const r=u.r;let h="";
  if(u.state==="loading")h=`<h4>Desinstalar ${esc(r.title)}</h4><div class="mut"><span class="spin"></span> Verificando o que será removido...</div>`;
  else if(u.state==="ready"){
    h=`<h4>Desinstalar ${esc(r.title)}?</h4>`;
    if(r.kind==="pacman"){
      h+=`<div class="mut">Serão removidos <span class="fw600">${u.pkgs.length}</span> pacote(s), liberando cerca de <span class="fw600">${fmt(u.size)}</span>:</div><ul>${u.pkgs.map(n=>`<li>${esc(n)}</li>`).join("")}</ul>`;
      if(u.pkgs.length>1)h+=`<div class="mut small">Os demais são dependências que nenhum outro programa usa.</div>`;
      h+=`<div class="tip mt10">Suas configurações na pasta pessoal não são apagadas. Pode ser solicitada sua senha.</div>`;
    }else h+=`<div class="mut">O aplicativo Flatpak será removido (<span class="fw600">${fmt(r.size)}</span>). Os dados em <code>~/.var/app</code> continuam guardados.</div>`;
    h+=`<div class="warnbox mt10"><b>Atenção:</b> o programa deixará de funcionar. Confira a lista acima antes de continuar.</div><div class="btns"><button class="btn" data-a="closemodal">Cancelar</button><button class="btn danger" data-a="confirmuninstall">Desinstalar</button></div>`;
  }
  else if(u.state==="running")h=`<h4>Desinstalando ${esc(r.title)}...</h4><div class="mut"><span class="spin"></span> Pode aparecer um pedido de senha. Aguarde.</div>`;
  else if(u.state==="done")h=`<h4 class="ok">✓ ${esc(r.title)} desinstalado${S.dry?" (simulação)":""}</h4><div class="btns"><button class="btn pri" data-a="closemodal">Fechar</button></div>`;
  else h=`<h4>Não foi possível continuar</h4><div class="err" style="word-break:break-word">${esc(u.error||"erro")}</div>${u.deps&&u.deps.length?`<div class="mut small mt10 mb8">Quem precisa dele:</div><ul>${u.deps.slice(0,12).map(n=>`<li>${esc(n)}</li>`).join("")}</ul><div class="mut small">Se quiser mesmo remover, desinstale esses primeiro. Se não sabe o que são, é melhor deixar como está.</div>`:""}<div class="btns"><button class="btn" data-a="closemodal">Fechar</button></div>`;
  modal(h);
}
async function startUninstall(r){
  S.un={r,state:"loading"};unModal();
  if(r.kind!=="pacman"){S.un={r,state:"ready"};unModal();return}
  try{const p=await api("/api/uninstall_preview?kind=pacman&id="+encodeURIComponent(r.id));S.un=p.ok?{r,state:"ready",pkgs:p.pkgs,size:p.size}:{r,state:"error",error:p.error,deps:p.deps}}catch(e){S.un={r,state:"error",error:String(e)}}
  unModal();
}
async function runUninstall(){
  const u=S.un;if(!u||u.state!=="ready")return;const r=u.r;S.un={...u,state:"running"};unModal();
  try{const x=await post("/api/uninstall",{kind:r.kind,id:r.id,inst:r.inst||""});S.un=x.ok?{r,state:"done"}:{r,state:"error",error:x.error}}catch(e){S.un={r,state:"error",error:String(e)}}
  unModal();
  if(S.un&&S.un.state==="done"){await loadApps(true);S.use={state:"idle",data:{}};loadUse(true);refreshDisks()}
}

/* ---------- verificação profunda ---------- */
function renderScan(){
  const sc=S.scan||{state:"idle"};
  let h=`<div class="crumb"><span>Sistema</span><i>›</i>Verificação profunda</div>`;
  if(sc.state==="running")h+=scanRunning(sc);else if(S.rview==="result"&&S.result)h+=scanResult();else h+=scanIdle(sc);
  $("#app").innerHTML=h;
}
function scanIdle(sc){
  const es=sc.escopos||[];if(es.length&&!es.find(e=>e.key===S.scope))S.scope=es[0].key;
  const hist=(sc.hist||{})[S.scope];
  let h=`<div class="card"><div class="page-title">Verificação profunda</div><div class="page-sub">Analise o local escolhido para encontrar pastas grandes, arquivos antigos, tipos de arquivo, duplicados e lixo esquecido. Nada é apagado nesta etapa.</div>`;
  if(sc.state==="cancelled")h+=`<div class="banner bad mt12">Verificação cancelada.</div>`;
  if(sc.state==="error")h+=`<div class="banner bad mt12">A verificação falhou: ${esc(sc.erro)}</div>`;
  if(S.scanErr)h+=`<div class="banner bad mt12">${esc(S.scanErr)}</div>`;
  h+=`<div class="mut small mt14 mb8 fw600">Local de verificação</div><div class="chips tight mb10">${es.map(e=>`<button class="chip${e.key===S.scope?" on":""}" data-a="scope" data-v="${esc(e.key)}">${esc(e.label)}</button>`).join("")}</div>`;
  h+=`<label class="chk"><input type="checkbox" data-a="dupt" ${S.dup?"checked":""}> <span>Procurar também arquivos duplicados <span class="mut">(mais demorado)</span></span></label>`;
  if(hist)h+=`<div class="tip">Última verificação: ${ago(hist.date)} · ${fmtDur(hist.seconds)} · ${num(hist.files)} arquivos.<br><span class="fw600">Estimativa desta vez: ~${fmtDur(hist.seconds)}</span>${S.dup?" + busca de duplicados":""}.</div>`;
  else h+=`<div class="tip">Primeira verificação deste local: a estimativa de tempo ficará mais precisa nas próximas execuções.</div>`;
  if(S.scope==="disk:/")h+=`<div class="mut small mt10">Como usuário comum, algumas pastas do sistema podem não ser legíveis; os tamanhos são aproximados.</div>`;
  h+=`<div class="toolbar mt16"><button class="btn pri" data-a="scanstart">Iniciar verificação</button>${hist?`<button class="btn" data-a="scanshow">Ver último resultado</button>`:""}</div></div>`;
  return h;
}
function scanRunning(sc){
  const pct=sc.frac==null?null:Math.round(sc.frac*100);
  const hasEta=sc.eta!=null&&sc.frac!=null;
  const fases=sc.fases||[];
  let h=`<div class="card"><div class="card-head sm"><div><div class="page-title">Verificando ${esc(sc.label||"")}</div><div class="card-sub">Etapa ${(sc.fase_i||0)+1} de ${Math.max(1,fases.length)} · ${esc(sc.fase_nome||"")}${sc.sub?" ("+esc(sc.sub)+")":""}</div></div><button class="btn" data-a="scancancel">Cancelar</button></div>`;
  h+=`<div class="bar big mt10">${pct==null?`<div class="ind"></div>`:`<div class="seg" style="width:${pct}%;background:var(--acc)"></div>`}</div>`;
  h+=`<div class="row2"><span>${pct==null?"Calculando progresso…":pct+"%"}</span><span>${hasEta?"Restam ~"+fmtDur(sc.eta):(pct==null?"Estimando tempo...":"Calculando tempo restante…")}</span></div>`;
  h+=`<div class="stats mt14"><div class="stat"><div class="k">Decorrido</div><div class="v">${clock(sc.total_t||0)}</div></div><div class="stat"><div class="k">Restante</div><div class="v">${hasEta?"~ "+fmtDur(sc.eta):"—"}</div></div><div class="stat"><div class="k">Arquivos</div><div class="v">${num(sc.files)}</div></div><div class="stat"><div class="k">Dados lidos</div><div class="v">${fmt(sc.bytes||0)}</div></div>${sc.vel?`<div class="stat"><div class="k">Velocidade</div><div class="v">${num(sc.vel)} arq/s</div></div>`:""}</div>`;
  h+=`<div class="cur" title="${esc(sc.cur||"")}">${esc(sc.cur||"")}</div></div>`;
  if(sc.erros)h+=`<div class="tip">${sc.erros} pasta(s) sem permissão de leitura foram ignoradas.</div>`;
  return h;
}
function nodeChain(){const ch=[S.result.arvore];for(const nm of S.tpath){const c=(ch[ch.length-1].c||[]).find(x=>x.n===nm);if(!c)break;ch.push(c)}return ch}
function scanResult(){
  const R=S.result,tab=S.rtab||"home";
  let h=`<div class="card"><div class="card-head"><div><div class="card-title">${esc(R.label)}</div><div class="card-sub">${num(R.arquivos)} arquivos em ${num(R.pastas)} pastas · ${fmt(R.bytes)} analisados · ${fmtDur(R.seg)} · ${ago(R.quando)}${R.erros?` · ${R.erros} pasta(s) sem permissão`:""}</div></div><div class="toolbar"><button class="btn" data-a="scannew">Nova verificação</button></div></div></div>`;
  if(R.lixo===undefined)h+=`<div class="tip">Esta verificação é antiga e não incluiu busca por lixo. Inicie uma nova verificação para obter esses resultados.</div>`;
  if(tab==="home")return h+insightsView()+typesView();
  h+=detailHead(tab);
  if(["lixo","big","old","dups"].includes(tab)){const nt=tab==="dups"?R.dups.grupos.length:(R[tab]||[]).length;
    if(nt&&!selectable(tab).length)h+=`<div class="tip">Estes itens são do sistema ou de outro usuário e não podem ser removidos por aqui. Para limpar seus próprios arquivos, execute uma nova verificação em “Minha pasta pessoal”.</div>`}
  if(tab==="lixo")h+=lixoView();else if(tab==="tree")h+=treeView();else if(tab==="big")h+=fileList(R.big,"Nenhum arquivo grande encontrado.",false);
  else if(tab==="old")h+=`<div class="tip mb10">Arquivos com ${(R.limites&&R.limites.old_min_mb)||50} MB ou mais, sem modificação há mais de ${Math.round(((R.limites&&R.limites.old_dias)||180)/30)} meses (${(R.limites&&R.limites.old_dias)||180} dias).</div>`+fileList(R.old,"Nenhum arquivo grande e antigo encontrado.",true);
  else if(tab.startsWith("t:"))h+=typeDetail(tab.slice(2));
  else h+=dupsView();
  return h+selBar();
}
const TCOR={video:"#a78bfa",imagens:"#f59e0b",audio:"#f87171",doc:"#34d399",zip:"#2dd4bf",iso:"#818cf8",pkg:"#4c8dff",outros:"#8b95a5"};
const TICN={video:"video",imagens:"image",audio:"music",doc:"doc",zip:"package",iso:"disk",pkg:"download",outros:"file"};
const sumS=L=>(L||[]).reduce((a,i)=>a+(i.s||0),0);
function tabInfo(tab){
  const R=S.result,lim=R.limites||{};
  if(tab==="lixo"){const L=(R.lixo||[]).filter(i=>i.t);return {n:"Lixo provável",ic:"trash",c:"#f59e0b",v:fmt(sumS(L)),s:`${num(L.length)} ${L.length===1?"item":"itens"}`,d:"Downloads incompletos, instaladores antigos, projetos parados e sobras de apps"}}
  if(tab==="dups"){const D=R.dups||{};return {n:"Duplicados",ic:"copy",c:"#a78bfa",v:fmt(D.desperdicio||0),s:`${num(D.total_grupos||0)} grupos de cópias`,d:"Cópias idênticas. Sempre fica pelo menos uma de cada"}}
  if(tab==="big"){const L=R.big||[];return {n:"Arquivos grandes",ic:"expand",c:"#4c8dff",v:fmt(sumS(L)),s:`${num(L.length)} maiores arquivos`,d:"Os maiores arquivos encontrados"}}
  if(tab==="old"){const L=R.old||[],m=Math.round((lim.old_dias||180)/30);return {n:"Antigos e grandes",ic:"clock",c:"#2dd4bf",v:fmt(sumS(L)),s:`${num(L.length)} parados há ${m}+ meses`,d:"Arquivos grandes que não são mexidos há muito tempo"}}
  if(tab==="tree"){const c=((R.arvore||{}).c||[])[0];return {n:"Pastas",ic:"folder",c:"#34d399",v:c?fmt(c.s):"—",s:c?"maior: "+c.n:"explorar por tamanho",d:"Navegue pelas pastas, da maior para a menor"}}
  const k=tab.slice(2),t=(R.tipos||[]).find(x=>x.k===k)||{n:k,s:0,c:0},n=((R.tipo_arqs||{})[k]||[]).length;
  return {n:t.n,ic:TICN[k]||"file",c:TCOR[k]||"#888",v:fmt(t.s),s:`${num(t.c)} arquivos`,d:R.tipo_arqs===undefined?`${num(t.c)} arquivos`:`${num(t.c)} arquivos${t.c>n?" · mostrando os "+num(n)+" maiores":""}`};
}
function insightsView(){
  const R=S.result,ks=[];
  if(R.lixo!==undefined)ks.push("lixo");
  if(R.dup_ran)ks.push("dups");
  ks.push("old","big","tree");
  return `<div class="ins-grid">${ks.map(k=>{const i=tabInfo(k);return `<button class="ins" style="--c:${i.c}" data-a="rtab" data-v="${k}"><span class="ti">${svg(i.ic)}</span><span class="iv">${esc(i.v)}</span><span class="il">${esc(i.n)}</span><span class="is">${esc(i.s)}</span><svg class="ich" viewBox="0 0 24 24"><path d="M9 6l6 6-6 6"/></svg></button>`}).join("")}</div>`;
}
function detailHead(tab){
  const i=tabInfo(tab);
  return `<div class="card dh" style="--c:${i.c}"><button class="btn" data-a="rtab" data-v="home">‹ Resumo</button><span class="ti">${svg(i.ic)}</span><div class="dm"><div class="dt">${esc(i.n)}</div><div class="ds">${esc(i.d)}</div></div><div class="dv">${esc(i.v)}</div></div>`;
}
function typeDetail(k){
  const R=S.result;
  if(R.tipo_arqs===undefined)return `<div class="tip">Esta verificação é anterior à lista por tipo. Inicie uma nova verificação para ver os arquivos de cada tipo.</div>`;
  if(k==="outros"){
    const t=(R.tipos||[]).find(x=>x.k==="outros")||{s:0,c:0};
    return `<div class="tip">“Outros” reúne <span class="fw600">${num(t.c)} arquivos</span> (${fmt(t.s)}) sem tipo conhecido: código, bibliotecas, dados de apps. Veja abaixo em quais pastas o espaço está; toque numa pasta para entrar nela.</div>`+treeView()+`<div class="grp"><span class="gt">Maiores arquivos de “Outros”</span></div>`+fileList(R.tipo_arqs[k]||[],"Nenhum arquivo deste tipo foi listado.",false);
  }
  return fileList(R.tipo_arqs[k]||[],"Nenhum arquivo deste tipo foi listado.",false);
}
function lixoView(){
  const L=S.result.lixo||[],tot=L.reduce((a,i)=>a+(i.t?i.s:0),0);
  let h=`<div class="tip"><span class="fw600">${L.length} itens</span>${tot?" · "+fmt(tot):""} · Itens possivelmente esquecidos (downloads incompletos, instaladores antigos, dependências de projetos parados, dados de apps removidos, atalhos quebrados, pastas vazias). Os itens liberados vão para a lixeira; os protegidos ficam bloqueados.</div>`;
  if(!L.length)return h+`<div class="card"><div class="empty">Nenhum lixo provável encontrado.</div></div>`;
  return h+L.map(it=>{const nm=it.p.split("/").pop(),dir=short(it.p.slice(0,it.p.length-nm.length-1)||"/"),fraco=/^(Pasta vazia|Atalho)/.test(it.w);
    return `<div class="card frow"><input type="checkbox" data-a="spick" data-v="${esc(it.p)}" data-s="${it.s}" ${it.t?"":"disabled"} ${S.ssel.has(it.p)?"checked":""} aria-label="Selecionar ${esc(nm)}" title="${it.t?"":esc(whyTxt(it.x))}"><div class="mid"><div class="t" title="${esc(it.p)}">${esc(nm)}</div><div class="s" title="${esc(it.p)}">${esc(dir)} · modificado ${ago(it.m)}</div><div class="mt8"><span class="mot"${fraco?' style="--c:var(--faint)"':""}>${esc(it.w)}</span></div></div><div class="r">${it.s?fmt(it.s):""}</div></div>`}).join("");
}
function selectable(tab){
  const R=S.result;if(!R)return [];
  if(tab==="big"||tab==="old"||tab==="lixo")return (R[tab]||[]).filter(i=>i.t).map(i=>({p:i.p,s:i.s}));
  if(tab.startsWith("t:"))return ((R.tipo_arqs||{})[tab.slice(2)]||[]).filter(i=>i.t).map(i=>({p:i.p,s:i.s}));
  if(tab==="dups")return R.dups.grupos.flatMap(g=>g.arqs.slice(1).filter(a=>a.t).map(a=>({p:a.p,s:g.size})));
  return [];
}
function selBar(){
  const tab=S.rtab;if(tab!=="big"&&tab!=="old"&&tab!=="dups"&&tab!=="lixo"&&!tab.startsWith("t:"))return "";
  const all=selectable(tab),n=S.ssel.size,tot=[...S.ssel].reduce((a,p)=>a+(S.ssz[p]||0),0);
  const allOn=all.length>0&&all.every(x=>S.ssel.has(x.p)),busy=S.bk&&S.bk.state==="running";
  const msg=S.sinfo?esc(S.sinfo):(n?`<span class="fw600">${n}</span> selecionado(s) · ~${fmt(tot)} recuperáveis`:"Selecione itens para remover");
  return `<div class="actionbar"><div class="in"><button class="btn" data-a="sall" ${all.length?"":"disabled"}>${allOn?"Limpar seleção":"Selecionar tudo"}</button><span class="grow mut small">${msg} ${S.dry?`<span class="badge warn">modo simulação</span>`:""}</span><button class="btn danger" data-a="sbulk" ${n&&!busy?"":"disabled"}>Mover para lixeira</button></div></div>`;
}
function selToggle(p,sz){
  S.sinfo="";
  if(S.ssel.has(p)){S.ssel.delete(p);return}
  const g=((S.result&&S.result.dups&&S.result.dups.grupos)||[]).find(g=>g.arqs.some(a=>a.p===p));
  if(g&&(g.mais||0)>0){S.sinfo="Uma cópia de cada grupo de duplicados precisa ficar.";return}
  S.ssel.add(p);S.ssz[p]=sz;
}
function dropPath(p,dups){
  S.ssel.delete(p);
  if(S.dry)return;
  const R=S.result;R.lixo=(R.lixo||[]).filter(i=>i.p!==p);R.big=(R.big||[]).filter(i=>i.p!==p);R.old=(R.old||[]).filter(i=>i.p!==p);
  if(R.tipo_arqs)for(const k in R.tipo_arqs)R.tipo_arqs[k]=R.tipo_arqs[k].filter(i=>i.p!==p);
  if(R.dups&&R.dups.grupos)R.dups.grupos=R.dups.grupos.map(g=>{
    if(!(g.arqs||[]).some(a=>a.p===p))return g;
    const arqs=g.arqs.filter(a=>a.p!==p);
    const n=Math.max(0,(g.n||arqs.length+1)-1);
    return {...g,arqs,n,mais:Math.max(0,n-arqs.length)};
  }).filter(g=>(g.n||0)>1);
  if(dups){R.dups.desperdicio=dups.desperdicio;R.dups.total_grupos=dups.total_grupos;R.dups.total_arqs=dups.total_arqs;}
}
function whyTxt(x){return {sistema:"Arquivo do sistema: o app não mexe nisso. Use o gerenciador de pacotes ou o terminal como administrador.",outro_dono:"Pertence a outro usuário (em geral o root): sem permissão para mover.",pasta_protegida:"A pasta que guarda este item é de outro usuário e não permite gravar.",sensivel:"Pasta sensível (chaves e senhas): protegida pelo app.",lixeira:"Este item já está na lixeira.",inexistente:"O arquivo já não existe.",invalido:"Caminho inválido.",erro:"Não foi possível verificar as permissões deste item."}[x]||"Sem permissão para mover este item."}
function bkModal(){
  const b=S.bk;if(!b){modal("");return}
  let h="";
  if(b.state==="ready"){const ps=b.paths,tot=ps.reduce((a,p)=>a+(S.ssz[p]||0),0);
    h=`<h4>Mover ${ps.length} item(ns) para a lixeira?</h4><div class="mut mb8">Cerca de <span class="fw600">${fmt(tot)}</span> serão liberados.</div><div class="mut small mb8">O que será movido:</div><ul style="max-height:210px;overflow:auto">${ps.slice(0,60).map(p=>`<li title="${esc(p)}">${esc(p.split("/").pop())} — ${fmt(S.ssz[p])} <span class="mut small">· ${esc(short(p.slice(0,p.lastIndexOf("/"))||"/"))}</span></li>`).join("")}${ps.length>60?`<li class="mut">e mais ${ps.length-60}</li>`:""}</ul><div class="warnbox mt10"><b>Atenção:</b> estes arquivos podem ser importantes. Confira a lista antes de continuar. Eles vão para a lixeira do sistema e dá para restaurá-los em “Lixeira” até você esvaziá-la.${S.dry?" Modo simulação: nada será movido.":""}</div><div class="btns"><button class="btn" data-a="closemodal">Cancelar</button><button class="btn danger" data-a="confirmbulk">Mover para lixeira</button></div>`}
  else if(b.state==="running")h=`<h4>Movendo para a lixeira...</h4><div class="mut"><span class="spin"></span> ${b.i} de ${b.paths.length}</div>`;
  else h=`<h4 class="${b.errs.length?"":"ok"}">${b.errs.length?"Concluído com avisos":"✓ Movido para a lixeira"}${S.dry?" (simulação)":""}</h4><div class="mut mb8">${b.ok} de ${b.paths.length} item(ns) · ${fmt(b.freed)} liberados</div>${b.errs.length?`<div class="err small" style="word-break:break-word">${b.errs.slice(0,6).map(esc).join("<br>")}${b.errs.length>6?"<br>e mais "+(b.errs.length-6):""}</div>${b.errs.some(e=>/permiss|protegid|somente leitura|sistema/i.test(e))?`<div class="tip mt10">Itens protegidos não podem ser movidos por aqui. Se forem seus, ajuste a permissão da pasta (<code>chmod -R u+w</code>) ou apague pelo terminal; se forem do sistema, use o gerenciador de pacotes.</div>`:""}`:""}<div class="btns"><button class="btn pri" data-a="closemodal">Fechar</button></div>`;
  modal(h);
}
async function runBulk(){
  const b=S.bk;if(!b||b.state!=="ready")return;
  S.bk={...b,state:"running",i:0,ok:0,freed:0,errs:[]};bkModal();
  for(const p of b.paths){
    S.bk.i++;bkModal();
    try{const x=await post("/api/scan/trash",{path:p});
      if(x.ok){S.bk.ok++;S.bk.freed+=x.size||S.ssz[p]||0;dropPath(p,x.dups)}
      else S.bk.errs.push(p.split("/").pop()+": "+(x.error||"erro"))}
    catch(e){S.bk.errs.push(p.split("/").pop()+": "+String(e))}
  }
  S.bk.state="done";bkModal();if(S.view==="scan")renderScan();
}
function treeView(){
  const ch=nodeChain(),n=ch[ch.length-1],R=S.result;
  const base=R.root.replace(/\/$/,"");
  const full=(upto)=>base+(upto>0?"/"+S.tpath.slice(0,upto).join("/"):"")||"/";
  let h=`<div class="card compact mb10"><div class="chips flush" style="gap:4px"><button class="chip${S.tpath.length===0?" on":""}" data-a="tup" data-v="0">${esc(short(R.root))}</button>${S.tpath.map((p,i)=>`<span class="mut">›</span><button class="chip${i===S.tpath.length-1?" on":""}" data-a="tup" data-v="${i+1}">${esc(p)}</button>`).join("")}<span class="grow"></span><button class="btn sm" data-a="sopen" data-v="${esc(full(ch.length-1))}">Abrir pasta</button></div></div>`;
  const rows=(n.c||[]).map(c=>`<div class="card frow${(c.c&&c.c.length)||c.l?" clk":""}" data-a="tdown" data-v="${esc(c.n)}"><div class="ico mb0">${svg("folder")}</div><div class="mid"><div class="t">${esc(c.n)}</div><div class="bar thin mt8"><div class="seg" style="width:${n.s?c.s/n.s*100:0}%;background:var(--acc)"></div></div></div><div class="r">${fmt(c.s)}<small>${n.s?Math.round(c.s/n.s*100):0}%</small></div></div>`);
  if(n.l>0)rows.push(`<div class="card frow"><div class="ico mb0">${svg("file")}</div><div class="mid"><div class="t">Arquivos soltos nesta pasta</div></div><div class="r">${fmt(n.l)}</div></div>`);
  if(n.r>0)rows.push(`<div class="card frow"><div class="ico mb0">${svg("folder")}</div><div class="mid"><div class="t mut">Outras pastas menores</div></div><div class="r">${fmt(n.r)}</div></div>`);
  return h+(rows.length?rows.join(""):`<div class="card"><div class="empty">Pasta vazia ou sem itens relevantes.</div></div>`);
}
function fileList(items,vazio,antigos){
  if(!items.length)return `<div class="card"><div class="empty">${vazio}</div></div>`;
  return items.map(it=>{const nm=it.p.split("/").pop(),dir=short(it.p.slice(0,it.p.length-nm.length-1)||"/");
    const btn = it.t ? `<button class="btn sm" data-a="sopen" data-v="${esc(it.p)}">Abrir pasta</button>` : `<button class="btn sm" disabled title="${esc(whyTxt(it.x))}">Abrir pasta</button>`;
    return `<div class="card frow"><input type="checkbox" data-a="spick" data-v="${esc(it.p)}" data-s="${it.s}" ${it.t?"":"disabled"} ${S.ssel.has(it.p)?"checked":""} aria-label="Selecionar ${esc(nm)}" title="${it.t?"":esc(whyTxt(it.x))}"><div class="mid"><div class="t" title="${esc(it.p)}">${esc(nm)}</div><div class="s" title="${esc(it.p)}">${esc(dir)} · modificado ${ago(it.m)}</div></div><div class="r">${fmt(it.s)}</div>${btn}</div>`;
  }).join("");
}
function typesView(){
  const T_=S.result.tipos,tot=T_.reduce((a,t)=>a+t.s,0)||1;
  const DK=(S.disks||[]).filter(d=>d.mount&&(S.result.root===d.mount||S.result.root.startsWith(d.mount.replace(/\/$/,"")+"/"))).sort((a,b)=>b.mount.length-a.mount.length)[0];
  const LIV=DK&&DK.free>0?DK.free:0;
  const C=364.4;let off=0;
  const arcs=T_.map(t=>{const L=t.s/tot*C,a=`<circle cx="74" cy="74" r="58" stroke="${TCOR[t.k]||"#888"}" stroke-dasharray="${Math.max(1.2,L-3).toFixed(1)} ${C}" stroke-dashoffset="${(-off).toFixed(1)}"><title>${esc(t.n)}: ${fmt(t.s)}</title></circle>`;off+=L;return a}).join("");
  const ring=`<div class="ringwrap tring"><svg viewBox="0 0 148 148" role="img" aria-label="Uso por tipo de arquivo, ${fmt(tot)} no total"><g fill="none" stroke-width="14"><circle cx="74" cy="74" r="58" stroke="var(--track)"/>${arcs}</g></svg><div class="rc"><div><b>${fmt(tot)}</b><br><span>analisados</span></div></div></div>`;
  const rows=T_.map(t=>{const p=t.s/tot*100,c=TCOR[t.k]||"#888";
    return `<div class="tr2 clk tg" role="button" tabindex="0" data-a="rtab" data-v="t:${esc(t.k)}" aria-label="Ver arquivos: ${esc(t.n)}, ${fmt(t.s)}"><span class="ti" style="--c:${c}">${svg(TICN[t.k]||"file")}</span><div class="tm"><div class="tt"><span class="tn">${esc(t.n)}</span><span class="tsz">${fmt(t.s)}</span></div><div class="bar thin"><div class="seg" style="width:${Math.max(.8,p).toFixed(1)}%;background:${c}"></div></div><div class="ts">${num(t.c)} arquivos · ${p>0&&p<1?"<1":Math.round(p)}%</div></div><svg class="ich" viewBox="0 0 24 24"><path d="M9 6l6 6-6 6"/></svg></div>`}).join("");
  const foot=LIV>0?`<div class="tfoot"><span>Espaço livre em ${esc(DK.label||DK.mount)}</span><b>${fmt(LIV)}</b></div>`:"";
  return `<div class="card tcard">${ring}<div class="tl">${rows}${foot}</div></div>`;
}
function dupsView(){
  const D=S.result.dups;if(!D.grupos.length)return `<div class="card"><div class="empty">Nenhum arquivo duplicado (de ${(S.result.limites&&S.result.limites.dup_min_mb)||10} MB ou mais) foi encontrado.</div></div>`;
  let h=`<div class="tip"><span class="fw600">${num(D.total_grupos)}</span> grupos de cópias idênticas · cerca de <span class="fw600">${fmt(D.desperdicio)}</span> recuperáveis. Sempre fica pelo menos uma cópia.${D.outros_grupos?` Outros ${num(D.outros_grupos)} grupos menores não são listados.`:""}</div>`;
  h+=`<div class="chips tight"><button class="btn" data-a="sdups">Selecionar cópias extras</button><button class="btn" data-a="sdupold">Manter a mais antiga de cada grupo</button></div>`;
  h+=D.grupos.map(g=>`<div class="card compact"><div class="nm mb8">${num(g.n||g.arqs.length)} cópias · ${fmt(g.size)} cada${g.mais?` <span class="mut small">· ${num(g.mais)} não listada(s)</span>`:""}</div>${g.arqs.map(a=>{const nm=a.p.split("/").pop();return `<div class="frow" style="padding:6px 0"><input type="checkbox" data-a="spick" data-v="${esc(a.p)}" data-s="${g.size}" aria-label="Selecionar ${esc(nm)}" title="${a.t?"":esc(whyTxt(a.x))}" ${a.t?"":"disabled"} ${S.ssel.has(a.p)?"checked":""}><div class="mid"><div class="t" title="${esc(a.p)}">${esc(nm)}</div><div class="s" title="${esc(a.p)}">${esc(short(a.p.slice(0,a.p.length-nm.length-1)||"/"))}${a.m?" · modificado "+ago(a.m):""}</div></div><button class="btn sm" data-a="sopen" data-v="${esc(a.p)}">Abrir pasta</button></div>`}).join("")}</div>`).join("");
  return h;
}

let scanTimer=null;
async function scanPoll(){
  clearTimeout(scanTimer);let st;try{st=await api("/api/scan/status")}catch(e){return}
  S.scan=st;
  if(st.state==="running")scanTimer=setTimeout(scanPoll,1000);
  else if(st.state==="done"){
    // Carrega o resultado mesmo quando a verificação termina antes do primeiro poll.
    if(S.rview!=="result"||!S.result||S.result.scope!==st.scope){
      if(await loadResult(st.scope))S.rview="result";
    }
  }
  if(S.view==="scan")renderScan();
}

async function loadResult(scope){const r=await api("/api/scan/result?scope="+encodeURIComponent(scope));if(r.ok){S.result=r.dados;S.tpath=[];S.rtab="home";S.ssel.clear();S.sinfo="";return true}return false}

/* ---------- configurações ---------- */
/* ---------- isolamento de blocos defeituosos ---------- */
function hdIsoPanel(st){
  const g=st.diag;if(!g||st.state==="running")return "";
  const gr=g.nivel==="grave";
  let h=`<div class="card isop${gr?" grave":""}" style="margin-top:10px">`;
  const iso=g.isoladas||[];
  if(iso.length){
    h+=`<div class="tipx">✓ ${iso.map(i=>`<b>${esc(i.nome)}</b> já teve os blocos defeituosos isolados em ${esc(new Date(i.quando).toLocaleDateString("pt-BR"))}${i.mapeados?` (${num(i.mapeados)} bloco(s) mapeado(s))`:""}`).join("; ")}. Os avisos abaixo continuam porque o disco ainda tem esses setores ruins; o sistema de arquivos apenas deixou de usá-los. Só refaça se aparecerem novos erros.</div>`;
  }
  if(gr){
    h+=`<div class="tt g">⚠ Disco bastante desgastado</div><p>Sinais encontrados: ${esc(g.motivos.join("; "))}. Não é recomendado confiar neste disco para arquivos importantes. <b>Faça backup imediato</b> do que ainda estiver nele.</p>${g.ssd?"":`<p class="mut small" style="margin-top:6px">Se quiser usá-lo como secundário/temporário, você pode tentar isolar blocos defeituosos por sua conta e risco.</p>`}`;
  }else{
    const q=[];if(g.bad)q.push(num(g.bad)+" bloco(s) com falha na leitura");if(g.pend+g.offl)q.push(num(g.pend+g.offl)+" setor(es) pendente(s)");if(g.realoc)q.push(num(g.realoc)+" setor(es) já realocados");
    h+=`<div class="tt l">● Setores defeituosos isolados detectados</div><p>${esc(q.join("; ")||"Poucos setores com problema foram detectados")}.${g.ssd?"":" Em alguns casos é possível mapear e isolar esses blocos para reduzir riscos no uso contínuo."}</p>`;
  }
  if(g.inicio_gb)h+=`<div class="tipx">💡 As falhas estão concentradas no início do disco. Ao particionar, considere deixar os primeiros <b>${g.inicio_gb} GB</b> sem partição.</div>`;
  if(g.ssd)h+=`<div class="tipx">Este é um SSD/NVMe: o próprio controlador já troca as células ruins, então o isolamento de blocos não está disponível aqui e não traria benefício. Faça backup e, se os erros aumentarem, considere substituir o disco.</div></div>`;
  else h+=`<div style="margin-top:12px"><button class="btn${gr||iso.length?"":" pri"}" data-a="hdiso">${iso.length?"Isolar novamente":"Isolar blocos defeituosos"}</button></div></div>`;
  return h;
}
const isoBusy=()=>S.iso&&S.iso.state==="running";
async function isoOpen(){
  const r=await api("/api/hd/parts?dev="+encodeURIComponent(S.hd.dev));
  S.iso={state:"ready",parts:r.parts||[],sel:"",ack:false,typed:""};
  const f=S.iso.parts.find(x=>!x.bloqueada);if(f)S.iso.sel=f.dev;
  isoModal();
}
function isoResumo(s){
  const m=s.mapeados||0,e=s.errs||0;
  if(s.dry)return "Simulação: nada foi alterado no disco.";
  if(s.sem_verificacao)return `<b>Atenção:</b> não foi possível confirmar quantos blocos ruins foram gravados no sistema de arquivos. O teste encontrou <b>${num(e)}</b>. Confira com <code>sudo dumpe2fs -b ${esc(s.dev||"")}</code>.`;
  if(!m&&!e)return "O teste não encontrou nenhum bloco ruim.";
  if(m!==e)return `<b>Atenção:</b> o teste encontrou <b>${num(e)}</b> bloco(s) ruim(ns), mas o sistema de arquivos tem <b>${num(m)}</b> mapeado(s). Confira com <code>sudo dumpe2fs -b ${esc(s.dev||"")}</code>.`;
  return `<b>${num(m)}</b> bloco(s) ruim(ns) foram mapeados e confirmados no sistema de arquivos.`;
}
function isoModal(){
  const o=S.iso;if(!o){modal("");return}
  let h="";
  if(o.state==="ready"){
    const p=o.parts.find(x=>x.dev===o.sel),ok=p&&o.ack&&o.typed===p.nome;
    h=`<h4>Isolar blocos defeituosos?</h4><div class="warnbox"><b>Isto APAGA todos os dados da partição escolhida.</b><ol><li>A partição será <b>formatada em ext4</b> e blocos ruins serão mapeados (<code style="display:inline;padding:1px 6px;margin:0">mkfs.ext4 -c</code>).</li><li>Ela será desmontada antes. Partições críticas em uso (<b>/</b>, <b>/home</b>, /boot...) ficam bloqueadas.</li><li>Será solicitada senha de administrador. O processo pode demorar muito em discos grandes.</li></ol></div>`;
    if(!o.parts.length)h+=`<div class="err">Este disco não tem partições. Crie uma partição e tente novamente.</div>`;
    else{
      h+=`<div class="mut small mb8">Escolha a partição:</div>`+o.parts.map(x=>`<label class="pick${x.bloqueada?" off":""}"><input type="radio" name="isopart" data-a="isosel" data-v="${esc(x.dev)}" ${x.dev===o.sel?"checked":""} ${x.bloqueada?"disabled":""}><div class="mid"><div class="nm">${esc(x.nome)} · ${fmt(x.size)}${x.fs?" · "+esc(x.fs):""}${x.label?" · "+esc(x.label):""}${x.isolada?" · ✓ isolada em "+esc(new Date(x.isolada.quando).toLocaleDateString("pt-BR")):""}</div><div class="${x.bloqueada?"err":"mut"} small">${x.bloqueada?"Bloqueada: "+esc(x.motivo):(x.mounts.length?"Montada em "+esc(x.mounts.join(", "))+" (será desmontada)":"Não montada")}</div></div></label>`).join("");
      if(p&&p.isolada)h+=`<div class="warnbox mt12">${esc(p.nome)} já foi isolada em ${esc(new Date(p.isolada.quando).toLocaleDateString("pt-BR"))}. Refazer apaga os dados de novo e só vale a pena se surgiram novos erros.</div>`;
      if(p)h+=`<label class="chk mt12"><input type="checkbox" data-a="isoack" ${o.ack?"checked":""}><span>Entendo que <b>todos os dados de ${esc(p.nome)} serão apagados</b> permanentemente.</span></label><div class="mut small mt8">Para confirmar, digite <b>${esc(p.nome)}</b>:</div><input type="text" id="isotype" autocomplete="off" spellcheck="false" value="${esc(o.typed)}">`;
    }
    h+=`<div class="btns"><button class="btn" data-a="closemodal">Cancelar</button><button class="btn danger" id="isogo" data-a="isogo" ${ok?"":"disabled"}>Apagar e isolar blocos</button></div>`;
  }else if(o.state==="running"){
    const s=o.st||{},pct=s.pct;
    h=`<h4>Isolando blocos em ${esc(o.nome)}...</h4><div class="mut small mb8"><span class="spin"></span> ${esc(s.fase||"Preparando...")}</div>${pct!=null?`<div class="bar big"><div class="seg" style="width:${pct}%;background:var(--acc)"></div></div><div class="row2"><span>${pct.toFixed(1)}%</span><span>${esc(s.elapsed||"")} decorridos</span></div>`:`<div class="mut small">Tempo decorrido: ${hms(s.t||0)}</div>`}<div class="mt8">Blocos ruins encontrados: <b>${num(s.errs||0)}</b></div><div class="tip mt10">Não desligue o computador nem desconecte o disco. Ao cancelar, a partição pode ficar sem sistema de arquivos.</div><div class="btns"><button class="btn" data-a="isocancel">Cancelar operação</button></div>`;
  }else if(o.state==="done"){
    const s=o.st||{};
    h=`<h4 class="ok">✓ Concluído${s.dry?" (simulação)":""}</h4><div class="mut mb8">${esc(o.nome)} foi formatada em ext4. ${isoResumo(s)}</div><div class="mut small">Monte a partição normalmente. Se erros continuarem aumentando, o disco pode estar degradando.</div><div class="btns"><button class="btn pri" data-a="closemodal">Fechar</button></div>`;
  }else if(o.state==="cancelled"){
    h=`<h4>Cancelado</h4><div class="mut">A operação foi interrompida. A partição ${esc(o.nome)} pode estar sem sistema de arquivos até ser formatada novamente.</div><div class="btns"><button class="btn" data-a="closemodal">Fechar</button></div>`;
  }else{
    h=`<h4>Não foi possível continuar</h4><div class="err" style="word-break:break-word">${esc(o.error||"erro")}</div><div class="btns"><button class="btn" data-a="closemodal">Fechar</button></div>`;
  }
  modal(h);
}
let isoTimer=null;
async function isoPoll(){
  clearTimeout(isoTimer);let s;try{s=await api("/api/hd/iso/status")}catch(e){return}
  const o=S.iso;if(!o)return;o.st=s;
  if(s.state==="running")isoTimer=setTimeout(isoPoll,1000);
  else if(s.state==="done"||s.state==="cancelled"||s.state==="error"){o.state=s.state;o.error=s.erro}
  isoModal();
}
async function isoGo(){
  const o=S.iso;if(!o||o.state!=="ready")return;
  const r=await post("/api/hd/iso/start",{part:o.sel,confirm:o.typed});
  if(!r.ok){o.state="error";o.error=r.error;isoModal();return}
  o.state="running";o.nome=o.sel.split("/").pop();o.st={};isoModal();isoPoll();
}

/* ---------- integridade do disco ---------- */
let hdTimer=null;
async function hdInit(){
  if(!S.hd.disks){try{S.hd.disks=(await api("/api/hd/disks")).disks}catch(e){S.hd.disks=[]}
    if(!S.hd.dev&&S.hd.disks.length)S.hd.dev=S.hd.disks[0].dev}
  await hdPoll();
  if(S.hd.dev)smartHist(true);
}
async function hdPoll(){
  clearTimeout(hdTimer);let st;try{st=await api("/api/hd/status")}catch(e){return}
  S.hd.st=st;if(st.state==="running"){S.hd.dev=st.dev;hdTimer=setTimeout(hdPoll,1000)}
  if(S.view==="hd")renderHd();
}
async function hdStart(mode){S.hd.err="";const r=await post("/api/hd/start",{dev:S.hd.dev,mode:mode});if(!r.ok)S.hd.err=r.error||"Não foi possível iniciar.";await hdPoll();renderHd()}
async function hdCancel(){await post("/api/hd/cancel");hdPoll()}
const hms=s=>{s=Math.max(0,Math.round(s));const h=Math.floor(s/3600),m=Math.floor(s%3600/60),x=s%60;return (h?h+":"+String(m).padStart(2,"0"):m)+":"+String(x).padStart(2,"0")};
function hdSmartCard(sm){
  if(!sm)return `<div class="card"><div class="mut"><span class="spin"></span> Lendo diagnóstico SMART do disco...</div></div>`;
  if(!sm.ok)return `<div class="card"><div class="nm">Diagnóstico SMART</div><div class="desc" style="margin-top:4px">Este disco não informou dados SMART. Isso é comum em adaptadores USB ou quando o pacote <code>smartmontools</code> não está instalado.</div></div>`;
  const cor={ok:"var(--ok)",atencao:"var(--warn)",risco:"var(--err)"}[sm.nivel];
  const hist=(S.hd.smartHist||[]).slice(0,6).map(h=>`<div><b>${esc({short:"Rápido",long:"Completo"}[h.tipo]||h.tipo||"Teste")}</b><span>${h.estado==="concluido"?"concluído":esc(h.estado||"—")} · ${dtime(h.t)}</span></div>`).join("");
  return `<div class="card"><div class="top" style="align-items:flex-start"><div><div class="nm" style="color:${cor};font-size:15px;font-weight:650">Saúde SMART: ${esc(sm.titulo)}</div>${sm.avisos.map(a=>`<div class="desc" style="color:${cor};margin-top:4px">${esc(a)}</div>`).join("")}</div></div><div class="hdkv" style="margin-top:12px">${sm.itens.map(i=>`<div><span>${esc(i[0])}</span><b>${esc(i[1])}</b></div>`).join("")}</div><div class="smartbtns"><button class="btn" data-a="smartquick">Teste rápido</button><button class="btn" data-a="smartread">Ler resultado</button><button class="btn" data-a="smarthist">${S.hd.smartHist?"Atualizar histórico":"Ver histórico"}</button></div><div class="tip" style="margin-top:10px">O teste é executado pelo próprio disco e pode continuar após fechar o app. Rápido: ~2 min. Completo: pode levar horas. “Ler resultado” pode pedir senha.</div>${S.hd.smartMsg?`<div class="sn-res ${S.hd.smartOk===false?"err":""}" role="status" style="margin-top:8px">${esc(S.hd.smartMsg)}</div>`:""}${hist?`<div class="smart-hist">${hist}</div>`:""}</div>`;
}
async function smartHist(silent){
  try{const r=await api("/api/hd/selftest?dev="+encodeURIComponent(S.hd.dev));S.hd.smartHist=r.items||[];if(!silent){S.hd.smartOk=true;S.hd.smartMsg=(r.items||[]).length?"Histórico atualizado.":"Nenhum autoteste registrado ainda."}}
  catch(e){S.hd.smartOk=false;S.hd.smartMsg="Não foi possível ler o histórico: "+e}
  if(S.view==="hd")renderHd();
}
async function smartRun(tipo){
  S.hd.smartMsg="";let r;try{r=await post("/api/hd/selftest",{dev:S.hd.dev,tipo})}catch(e){r={ok:false,error:String(e)}}
  S.hd.smartOk=!!r.ok;
  S.hd.smartMsg=r.ok?(r.dry?"Modo simulação: o teste não foi iniciado.":(r.mensagem||"Teste iniciado.")):("Não foi possível iniciar: "+(r.error||"erro"));
  await smartHist(true);
}
async function smartRead(){
  S.hd.smartOk=true;S.hd.smartMsg="Lendo o resultado do último teste... pode pedir sua senha.";
  if(S.view==="hd")renderHd();
  let r;try{r=await post("/api/hd/selftest/log",{dev:S.hd.dev})}catch(e){r={ok:false,error:String(e)}}
  S.hd.smartOk=!!r.ok;
  S.hd.smartMsg=r.ok?(r.dry?"Modo simulação: nada foi lido.":((r.items||[]).length?"Resultado do autoteste atualizado.":"O disco ainda não informou um resultado; tente de novo mais tarde.")):("Não foi possível ler: "+(r.error||"erro"));
  await smartHist(true);
}
function hdResult(st){
  const run=st.state==="running",modo=st.mode==="deep"?"profunda":"básica",pct=st.nc?Math.round(st.done/st.nc*100):0;
  let ver="";
  if(st.state==="done"){
    if(st.bad>0)ver=`<span class="err">● ${num(st.bad)} bloco(s) com falha de leitura.</span> Faça backup dos arquivos importantes e considere substituir o disco.`;
    else if(st.slow>0)ver=`<span style="color:var(--warn)">● Sem falhas de leitura, mas ${num(st.slow)} bloco(s) responderam lentamente.</span> Pode indicar desgaste; repita a verificação depois.`;
    else ver=`<span class="ok">● Todos os blocos testados foram lidos sem problemas.</span>${st.mode==="basic"?" A verificação básica testa amostras; para análise completa use a profunda.":""}`;
  }else if(st.state==="cancelled")ver="Verificação cancelada.";
  else if(st.state==="error")ver=`<span class="err">${esc(st.erro||"A verificação falhou.")}</span>`;
  let h=`<div class="card"><div class="card-head sm"><div><div class="card-title">${run?"Verificação "+modo+" em andamento":"Resultado da verificação "+modo}</div><div class="card-sub">${esc(st.nome)}</div></div>${run?`<button class="btn" data-a="hdcancel">Cancelar</button>`:""}</div>`;
  if(run)h+=`<div class="bar big mt10"><div class="seg" style="width:${pct}%;background:var(--acc)"></div></div><div class="row2"><span>${pct}%</span><span>${st.eta!=null?"Restam ~"+fmtDur(st.eta):"calculando..."}</span></div>`;
  else h+=`<div class="desc mt10 mb12">${ver}</div>`;
  if(st.nc){
    let cells="";for(let i=0;i<st.cells.length;i++)cells+=`<i class="c${st.cells[i]}${run&&i===st.cur?" cur":""}"></i>`;
    const bp=st.done?(st.bad/st.done*100).toFixed(1):"0.0";
    h+=`<div class="hdwrap"><div class="hdgrid" style="--cols:${st.cols}">${cells}</div><div class="hdside"><div class="hdleg"><div><i class="c1"></i>Ok</div><div><i class="c2"></i>Lento</div><div><i class="c3"></i>Com falha</div><div><i class="c0"></i>Não testado</div><div class="mut small mt8">Cada bloco = ${fmt(st.cell)}</div></div><div class="hdstat"><span>Falhas</span><b>${bp} %</b><span>Lentos</span><b>${num(st.slow)}</b><span>Velocidade</span><b>${st.vel?st.vel.toFixed(0)+" MB/s":"—"}</b><span>Posição</span><b>${fmt(st.pos)}</b><span>Decorrido</span><b>${hms(st.t)}</b></div></div></div>`;
  }else if(run)h+=`<div class="mut mt10"><span class="spin"></span> Aguardando autorização e preparando...</div>`;
  return h+`</div>`+hdSmartCard(st.smart)+hdIsoPanel(st);
}
function renderHd(){syncSide();
  const H=S.hd,st=H.st||{state:"idle"},run=st.state==="running";
  let h=`<div class="crumb"><span>Sistema</span><i>›</i>Integridade do disco</div>`;
  if(H.disks==null){$("#app").innerHTML=h+`<div class="card"><div class="empty"><span class="spin"></span> Procurando discos...</div></div>`;return}
  if(!H.disks.length){$("#app").innerHTML=h+`<div class="card"><div class="empty">Nenhum HD ou SSD encontrado.</div></div>`;return}
  const d=H.disks.find(x=>x.dev===H.dev)||H.disks[0];
  h+=`<div class="chips tight mb12">${H.disks.map(x=>`<button class="chip${x.dev===d.dev?" on":""}" data-a="hdsel" data-v="${esc(x.dev)}"${run?" disabled":""}>${esc(x.nome)} · ${esc(x.tipo)} ${fmt(x.size)}${x.modelo?" · "+esc(x.modelo):""}</button>`).join("")}</div>`;
  if(H.err)h+=`<div class="banner bad">${esc(H.err)}</div>`;
  if(!run){
    const est=d.size/(d.tipo==="HD"?110e6:d.tipo==="SSD"?350e6:1500e6);
    h+=`<div class="hdopts"><div class="card"><div class="card-title">Verificação básica</div><div class="card-sub">Lê o diagnóstico SMART e testa uma amostra de cada região. Boa visão geral da saúde em cerca de 1 minuto.</div><div class="mt14"><button class="btn pri" data-a="hdstart" data-v="basic">Iniciar verificação básica</button></div></div><div class="card"><div class="card-title">Verificação profunda</div><div class="card-sub">Lê o disco inteiro, bloco por bloco, identificando falhas e leituras lentas. Tempo estimado: <span class="fw600">${fmtDur(est)}</span>.</div><div class="mt14"><button class="btn" data-a="hdstart" data-v="deep">Iniciar verificação profunda</button></div></div></div>`;
    h+=`<div class="tip">Somente leitura: nada é gravado ou apagado. Pode ser solicitada senha de administrador. O uso do computador pode ficar mais lento durante a verificação.</div>`;
  }
  if(st.state!=="idle"&&st.dev===d.dev)h+=hdResult(st);
  $("#app").innerHTML=h;
}

async function saveCfg(){
  const corpo={dias_sem_uso:S.cfg.dias_sem_uso};
  try{const r=await post("/api/config",corpo);S.cfg=Object.assign({},S.cfg,r);S.cfgMsg="Configurações salvas.";announce(S.cfgMsg)}
  catch(e){S.cfgMsg="Não foi possível salvar: "+e}
  if(S.view==="settings")renderSettings();
}
function dupSelect(keepOldest){
  S.sinfo="";S.ssel.clear();S.ssz={};
  ((S.result&&S.result.dups&&S.result.dups.grupos)||[]).forEach(g=>{
    const arqs=(g.arqs||[]).filter(a=>a.t);
    if(!arqs.length)return;
    let manter=arqs[0];
    if(keepOldest){const comData=arqs.filter(a=>a.m>0);if(comData.length)manter=comData.reduce((a,b)=>a.m<=b.m?a:b)}
    arqs.forEach(a=>{if(a.p!==manter.p){S.ssel.add(a.p);S.ssz[a.p]=g.size}});
  });
  if(!S.ssel.size)S.sinfo="Nenhuma cópia extra pode ser selecionada (só existe uma cópia acessível em cada grupo).";
  else S.sinfo=`${num(S.ssel.size)} arquivo(s) selecionado(s) para a lixeira.`;
  renderScan();
}

function renderSettings(){
  let h=`<div class="crumb"><span>Sistema</span><i>›</i>Configurações</div>`;
  h+=`<h3>Aplicativos</h3><div class="card"><div class="top" style="align-items:center"><span class="nm" style="font-size:14.5px;font-weight:600">Considerar aplicativo sem uso após</span><select class="sel" id="dayscfg">${[30,60,90,180,365].map(n=>`<option value="${n}"${n===S.cfg.dias_sem_uso?" selected":""}>${n} dias</option>`).join("")}</select></div><div class="desc" style="margin-top:6px">Define quando um app entra no filtro "Não usados recentemente".</div><div class="tip" style="margin-top:10px">O último uso é estimado a partir de atalhos, histórico do terminal e arquivos na pasta pessoal. Apps em segundo plano podem parecer ativos.</div></div>`;
  h+=`<h3>Dados</h3><div class="card"><div class="top" style="align-items:center"><span class="nm" style="font-size:14.5px;font-weight:600">Configurações e históricos</span><button class="btn" data-a="opendata">Abrir pasta</button></div><div class="desc" style="margin-top:6px">Armazenados em <code>~/.local/share/linux-clean-space</code> (somente seu usuário). Remover essa pasta restaura o padrão.</div></div>`;
  h+=`<div class="savebar"><button class="btn pri" data-a="savecfg">Salvar configurações</button>${S.cfgMsg?`<span class="mut small" role="status">${esc(S.cfgMsg)}</span>`:""}</div>`;
  h+=`<h3>Desinstalar</h3><div class="card"><div class="top" style="align-items:center"><span class="nm" style="font-size:14.5px;font-weight:600">Desinstalar Linux Clean Space</span><button class="btn danger" data-a="selfuninstall">Desinstalar…</button></div><div class="desc" style="margin-top:6px">Remove atalho, programa instalado e dados do aplicativo. Nenhum arquivo pessoal é apagado.</div></div>`;
  h+=`<h3>Sobre</h3><div class="card about">
  <div class="about-hero">
    <div class="about-mark">${svg("disk")}</div>
    <div class="about-head">
      <div class="about-title">Linux Clean Space <span class="badge">v${esc(VERSAO)}</span></div>
      <div class="about-tag">Espaço, limpeza e saúde do disco — em português, para Linux.</div>
      <div class="about-credit">Criado por <b>${esc(AUTOR)}</b> <svg class="flag" viewBox="0 0 20 14" width="18" height="13" role="img" aria-label="Brasil" style="vertical-align:-2px;border-radius:2px"><title>Brasil</title><rect width="20" height="14" fill="#009c3b"/><path d="M10 1.2L18.4 7L10 12.8L1.6 7Z" fill="#ffdf00"/><circle cx="10" cy="7" r="3.2" fill="#002776"/></svg>, com o uso de <b>inteligência artificial (Claude IA)</b> no desenvolvimento.</div>
    </div>
  </div>
  <div class="about-body">
    <p class="about-lead">O Linux Clean Space reúne em um só lugar o que você precisa para entender e cuidar do seu disco: <b>quanto espaço cada pasta ocupa</b>, quais arquivos são grandes, antigos ou duplicados, o que pode ser limpo com segurança e como está a saúde do HD ou SSD.</p>
    <div class="about-feats">
      <div class="afeat"><div class="afi">${svg("home")}</div><div><b>Visão do espaço</b><span>Pastas, categorias e gráficos para saber onde o disco está sendo usado.</span></div></div>
      <div class="afeat"><div class="afi">${svg("trash")}</div><div><b>Limpeza segura</b><span>Caches, temporários e lixeira, sempre com confirmação.</span></div></div>
      <div class="afeat"><div class="afi">${svg("search")}</div><div><b>Verificação profunda</b><span>Arquivos grandes, antigos, duplicados e lixo provável.</span></div></div>
      <div class="afeat"><div class="afi">${svg("pulse")}</div><div><b>Saúde do disco</b><span>SMART e teste de superfície do HD/SSD.</span></div></div>
      <div class="afeat"><div class="afi">${svg("grid")}</div><div><b>Aplicativos</b><span>Tamanhos, uso recente e desinstalação em um só lugar.</span></div></div>
      <div class="afeat"><div class="afi">${svg("shield")}</div><div><b>Privacidade</b><span>Tudo roda no seu PC. Nada é enviado para fora.</span></div></div>
    </div>
    <div class="about-free"><div class="afree-ic">${svg("shield")}</div><div><b>Gratuito, para usar e modificar.</b> Use, estude e adapte o projeto como quiser. É um projeto brasileiro, feito para o Brasil e para a comunidade Linux — sem anúncios, sem conta e sem enviar seus dados para fora do PC.</div></div>
    <div class="about-terms"><b>Termos de uso</b>Fornecido “como está”, sem garantias. A limpeza é definitiva: confira sempre a lista antes de confirmar e mantenha backup dos seus arquivos. Você é responsável pelo que escolher remover.${S.dry?`<br><span class="err">Modo simulação ativo: nenhuma remoção real será feita.</span>`:""}</div>
  </div>
  <div class="about-foot"><span>Dados do app: <code>~/.local/share/linux-clean-space</code></span><span>Histórico de limpezas zerado a cada reinício do PC.</span></div>
</div>`;
  $("#app").innerHTML=h;
}

/* ---------- geral ---------- */
function renderTrash(){
  const T=S.trash||{state:"idle",items:[],total:0,n:0};
  let h=`<div class="crumb"><span>Armazenamento</span><i>›</i>Lixeira</div>`;
  if(T.state==="loading"){$("#app").innerHTML=h+`<div class="empty"><span class="spin"></span> Lendo a lixeira...</div>`;return}
  if(T.state==="error")h+=`<div class="banner bad" role="alert">Não consegui ler a lixeira: ${esc(T.err||"erro")}</div>`;
  h+=`<div class="card"><div class="top"><span class="nm">${num(T.n||0)} item(ns) · ${fmt(T.total||0)}</span><div style="display:flex;gap:8px;flex-wrap:wrap"><button class="btn" data-a="trashreload">Atualizar</button><button class="btn danger" data-a="tempty" ${T.n?"":"disabled"}>Esvaziar lixeira</button></div></div><div class="desc">Restaurar devolve o arquivo ao lugar de onde ele foi movido. Esvaziar é definitivo. A lixeira de outros discos também aparece aqui quando estiver montada.</div></div>`;
  if(!T.items.length)h+=`<div class="empty">A lixeira está vazia.</div>`;
  else h+=T.items.map(it=>`<div class="card trrow"><input type="checkbox" disabled checked aria-label="Item na lixeira"><div class="mid"><div class="t" title="${esc(it.orig)}">${esc(it.name)}</div><div class="s" title="${esc(it.orig)}">${esc(prettyPath(it.orig))}</div><div class="s">${dtime(it.when)} · ${esc(prettyPath(it.orig).split("/").slice(0,-1).join("/")||"/")}</div></div><div class="r">${fmt(it.size)}<button class="btn sm" style="margin-top:6px" data-a="trestore" data-v="${esc(it.id)}" ${S.trashBusy?"disabled":""}>Restaurar</button></div></div>`).join("");
  $("#app").innerHTML=h;
}
function emptyTrashModal(){
  const T=S.trash||{};
  modal(`<h4>Esvaziar a lixeira?</h4><div class="warnbox"><b>Isto apaga de vez ${num(T.n||0)} item(ns), cerca de ${fmt(T.total||0)}.</b> Não há como desfazer. Se quiser recuperar algo, use “Restaurar” antes.</div><div class="btns"><button class="btn" data-a="closemodal">Cancelar</button><button class="btn danger" data-a="confirmempty">Esvaziar lixeira</button></div>`);
}
async function runEmptyTrash(){
  modal(`<h4>Esvaziando a lixeira...</h4><div class="mut"><span class="spin"></span> Aguarde.</div>`);
  let r;try{r=await post("/api/trash/empty",{})}catch(e){r={ok:false,error:String(e)}}
  if(r.ok){S.trash={state:"idle",items:[],total:0,n:0,err:""};announce("Lixeira esvaziada: "+fmt(r.freed||0));modal(`<h4 class="ok">✓ Lixeira esvaziada${S.dry?" (simulação)":""}</h4><div class="mut">${fmt(r.freed||0)} liberados.${(r.erros||[]).length?`<br><span class="err">${(r.erros||[]).length} item(ns) não puderam ser apagados.</span>`:""}</div><div class="btns" style="margin-top:14px"><button class="btn pri" data-a="closemodal">Fechar</button></div>`);loadHist();refreshDisks();await loadTrash()}
  else modal(`<h4 class="err">Não foi possível esvaziar</h4><div class="err" style="word-break:break-word">${esc(r.error||"erro")}</div><div class="btns" style="margin-top:14px"><button class="btn" data-a="closemodal">Fechar</button></div>`);
}
async function restoreTrash(id){
  if(S.trashBusy)return;S.trashBusy=true;renderTrash();
  let r;try{r=await post("/api/trash/restore",{id})}catch(e){r={ok:false,error:String(e)}}
  S.trashBusy=false;
  if(r.ok){announce("Arquivo restaurado: "+prettyPath(r.path||""))}else{alert("Não foi possível restaurar: "+(r.error||"erro"))}
  await loadTrash();
}
async function loadTrash(){
  S.trash={...S.trash,state:"loading",err:""};if(S.view==="trash")renderTrash();
  try{const r=await api("/api/trash/list");S.trash={state:"done",items:r.items||[],total:r.total||0,n:r.n||0,err:""}}
  catch(e){S.trash={state:"error",items:[],total:0,n:0,err:String(e)}}
  if(S.view==="trash")renderTrash();
}
function trashHint(){
  const T=S.trash;if(!T||T.state!=="done"||!T.n)return "";
  return `<div class="card"><div class="item">${ico("trash")}<div class="body"><div class="top"><span class="nm">Lixeira · ${num(T.n)} ${T.n===1?"item":"itens"}</span><span class="sz">${fmt(T.total||0)}</span></div><div class="desc">Arquivos que você já jogou fora. Dá para restaurar ou esvaziar de vez (não tem volta).</div><div class="act"><button class="link" data-a="view" data-v="trash">Abrir a lixeira</button></div></div></div></div>`;
}
document.addEventListener("keydown",e=>{if((e.key==="Enter"||e.key===" ")&&e.target.classList&&e.target.classList.contains("tg")){e.preventDefault();e.target.click()}});
function render(){const sd=$("#side");sd.__h=sideHtml();sd.innerHTML=sd.__h;({home:renderHome,apps:renderApps,scan:renderScan,trash:renderTrash,hd:renderHd,settings:renderSettings}[S.view]||renderHome)()}
function modal(html){const m=$("#modal");m.innerHTML=html?`<div class="modalbg" data-a="closemodal"><div class="modal" role="dialog" aria-modal="true" aria-label="Janela de diálogo">${html}</div></div>`:"";if(html){const f=m.querySelector("input,select,button:not([disabled])");if(f)setTimeout(()=>f.focus(),30)}}
function announce(msg){const l=document.getElementById("live");if(l)l.textContent=String(msg||"")}
function prettyPath(p){const h=(S.result&&S.result.home)||"";return h&&p&&(p===h||p.startsWith(h+"/"))?"~"+p.slice(h.length):(p||"")}
function dtime(ts){if(!ts)return "—";const d=new Date(ts*1000);return d.toLocaleDateString("pt-BR",{day:"2-digit",month:"short"})+" "+d.toLocaleTimeString("pt-BR",{hour:"2-digit",minute:"2-digit"})}
async function copy(t){try{await navigator.clipboard.writeText(t)}catch(e){}}
async function loadSizes(keys){await pool(keys,3,async k=>{try{const r=await api("/api/size?key="+encodeURIComponent(k));S.sizes[k]=r.size==null?null:r.size}catch(e){S.sizes[k]=0}if(S.view==="home")renderHome()})}
async function refreshDisks(){S.disks=(await api("/api/disks")).disks;if(S.view==="home")renderHome()}
async function loadApps(refresh){try{S.apps=await api("/api/apps"+(refresh?"?refresh=1":""))}catch(e){S.apps={pacman:[],flatpak:[],pacman_total:0,flatpak_total:0}}if(S.view==="apps"||S.view==="home")render()}
async function loadUse(force){
  if(!force&&S.use.state!=="idle")return;S.use={state:"loading",data:{}};
  const poll=async(f)=>{let r;try{r=await api("/api/usage"+(f?"?refresh=1":""))}catch(e){S.use={state:"done",data:{}};if(S.view==="apps")renderApps();return}
    if(r.estado==="done")S.use={state:"done",data:r.dados||{}};else setTimeout(()=>poll(false),1000);
    if(S.view==="apps")renderApps()};
  poll(!!force);
}
function cleanModal(){
  if(!S.cmKeys)return;
  const mo=document.querySelector(".modal"),st=mo?mo.scrollTop:0;
  const ks=S.cmKeys.map(k=>S.cats.find(c=>c.key===k)).filter(Boolean),P=S.prev||{},O=S.cmOpen||new Set();
  const warn=ks.some(c=>c.risco==="confira");
  let h=`<h4>Confirmar limpeza</h4><div class="mut">${warn?"Inclui itens que exigem revisão. Esvaziar a lixeira remove permanentemente o que estiver nela.":"Serão removidos apenas arquivos recriáveis pelo sistema. Nada pessoal, documentos ou configurações."}</div><div class="mut small mt8">Expanda uma categoria para ver os arquivos incluídos.</div><div class="warnbox mt8"><b>Atenção:</b> confira a lista antes de continuar. ${warn?"Itens como lixeira e pacotes órfãos podem ser importantes e não voltam sozinhos.":"São arquivos recriáveis, mas alguns apps podem demorar mais na próxima abertura."}</div><div class="pvl">`;
  h+=ks.map(c=>{
    const p=P[c.key],open=O.has(c.key);let body="";
    if(open){
      if(!p)body=`<div class="pv"><span class="spin"></span> Listando arquivos...</div>`;
      else{const it=p.items||[];
        body=`<div class="pv">${it.length?it.map(x=>`<div><span title="${esc(x.nome)}">${esc(x.nome)}</span><span>${fmt(x.size)}</span></div>`).join(""):`<div><span>${esc(p.nota||p.error||"Sem lista de arquivos para esta categoria.")}</span></div>`}${p.mais>0?`<div><span>e mais ${p.mais} arquivo(s)...</span></div>`:""}</div>`}
    }
    return `<div class="pvi"><button class="pvh" data-a="prevtoggle" data-v="${esc(c.key)}"><span class="caret">${open?"▾":"▸"}</span><span class="pvn">${esc(c.nome)}${c.root?` <span class="badge">pede senha</span>`:""}${c.risco==="confira"?` <span class="badge warn">revisar</span>`:""}</span><span class="pvz">${fmt(S.sizes[c.key])}</span></button>${body}</div>`}).join("");
  h+=`</div><div class="tip mt10">Dica: feche navegadores antes de limpar caches.${S.dry?" <span class=\"fw600\">Modo simulação:</span> nada será apagado.":""}</div><div class="btns"><button class="btn" data-a="closemodal">Cancelar</button><button class="btn pri" data-a="confirmclean">Limpar selecionados</button></div>`;
  modal(h);
  const m2=document.querySelector(".modal");if(m2)m2.scrollTop=st;
}
async function loadHist(){try{S.hist=await api("/api/history")}catch(e){}if(S.view==="home")renderHome()}
function histHtml(){
  const H=S.hist;if(!H||H.error)return "";
  const dt=t=>{const d=new Date(t*1000);return d.toLocaleDateString("pt-BR",{day:"2-digit",month:"short"})+" "+d.toLocaleTimeString("pt-BR",{hour:"2-digit",minute:"2-digit"})};
  let h=`<div class="card hist"><div class="ht2"><b>Histórico de limpezas</b>${H.n?`<button class="link" style="margin:0" data-a="histtoggle">${S.histOpen?"Ocultar lista":"Ver lista"}</button>`:""}</div>`;
  const bars=H.n?(()=>{const L=H.items.slice(0,12).reverse(),mx=Math.max(1,...L.map(x=>x.freed));return `<div class="tile tchart"><div class="bars" role="img" aria-label="Espaço liberado nas últimas ${L.length} limpezas">${L.map((x,i)=>`<i class="${i===L.length-1?"n":""}" title="${esc(x.nome)}: ${fmt(x.freed)}" style="height:${Math.max(6,Math.round(x.freed/mx*100))}%"></i>`).join("")}</div><span>últimas ${L.length} ${L.length===1?"limpeza":"limpezas"}</span></div>`})():"";
  h+=`<div class="tiles${H.n?" w4":""}"><div class="tile"><b>${fmt(H.total)}</b><span>liberados no total</span></div><div class="tile"><b>${fmt(H.mes)}</b><span>neste mês</span></div><div class="tile"><b>${H.n}</b><span>${H.n===1?"limpeza":"limpezas"}</span></div>${bars}</div>`;
  if(!H.n)h+=`<div class="mut small" style="margin-top:10px">Quando você limpar algo, o registro aparece aqui.</div>`;
  if(S.histOpen&&H.n)h+=`<div class="hl">${H.items.map(x=>`<div><span class="hd">${dt(x.t)}</span><span class="hn" title="${esc(x.nome)}">${esc(x.nome)}</span><span class="hz">${fmt(x.freed)}</span></div>`).join("")}</div>`;
  return h+`</div>`;
}
async function doClean(){
  const keys=[...S.sel];let total=0;const errs=[];S.cleaning=true;S.last=null;
  for(const k of keys){S.status[k]="run";renderHome();
    try{const r=await post("/api/clean",{key:k});if(r.ok){total+=r.freed||0;S.status[k]="ok"}else{S.status[k]="err:"+(r.error||"erro");errs.push((S.cats.find(c=>c.key===k)||{}).nome+": "+(r.error||"erro"))}}catch(e){S.status[k]="err:"+e;errs.push(String(e))}}
  S.cleaning=false;S.sel.clear();S.last={freed:total,errs,t:Date.now()};clearTimeout(S.lt);S.lt=setTimeout(()=>{S.last=null;if(S.view==="home")renderHome()},10400);keys.forEach(k=>{S.sizes[k]=undefined;S.det[k]=undefined});renderHome();
  S.prev={};loadHist();await refreshDisks();await loadSizes(keys);
}
document.addEventListener("click",async ev=>{
  const el=ev.target.closest("[data-a]");if(!el)return;if(el.classList.contains("modalbg")&&ev.target!==el)return;
  const a=el.dataset.a,v=el.dataset.v;
  if(el.tagName==="BUTTON"&&el.disabled)return;
  if(a==="view"){S.view=v;render();if(v==="home")loadHist();if(v==="apps"){if(!S.apps)loadApps();loadUse()}if(v==="scan")scanPoll();if(v==="hd")hdInit();if(v==="trash")loadTrash()}
  else if(a==="hdsel"){S.hd.dev=v;S.hd.err="";S.hd.smartHist=null;S.hd.smartMsg="";renderHd();smartHist(true)}
  else if(a==="hdstart"){hdStart(v)}
  else if(a==="hdcancel"){hdCancel()}
  else if(a==="smartquick"){smartRun("rapido")}
  
  else if(a==="smartread"){smartRead()}
  else if(a==="smarthist"){S.hd.smartMsg="";smartHist(false)}
  else if(a==="hdiso"){isoOpen()}
  else if(a==="isosel"){S.iso.sel=v;S.iso.ack=false;S.iso.typed="";isoModal()}
  else if(a==="isoack"){S.iso.ack=!S.iso.ack;isoModal()}
  else if(a==="isogo"){isoGo()}
  else if(a==="isocancel"){await post("/api/hd/iso/cancel")}
  else if(a==="disk"){S.disk=v;S.sel.clear();S.last=null;renderHome()}
  else if(a==="grp"){S.col.has(v)?S.col.delete(v):S.col.add(v);renderHome()}
  else if(a==="grpsel"){if(!S.cleaning){const L=catsD().filter(c=>(c.risco||"seguro")===v),todos=L.every(c=>S.sel.has(c.key));L.forEach(c=>todos?S.sel.delete(c.key):S.sel.add(c.key));renderHome()}}
  else if(a==="scandisk"){S.scope="disk:"+S.disk;S.view="scan";render();scanPoll()}
  else if(a==="toggle"){S.sel.has(v)?S.sel.delete(v):S.sel.add(v);renderHome()}
  else if(a==="toggleall"){const C=catsD();S.sel.size===C.length?S.sel.clear():C.forEach(c=>S.sel.add(c.key));renderHome()}
  else if(a==="details"){if(S.open.has(v)){S.open.delete(v);renderHome()}else{S.open.add(v);renderHome();if(!S.det[v]){const r=await api("/api/details?key="+encodeURIComponent(v));S.det[v]=r.items||[];renderHome()}}}
  else if(a==="openfolder"){post("/api/open",{key:v})}
  else if(a==="quick"){S.sel=new Set(catsD().filter(c=>(c.risco||"seguro")==="seguro"&&S.sizes[c.key]).map(c=>c.key));renderHome();const b=document.querySelector('[data-a="clean"]');if(b&&!b.disabled)b.click()}
  else if(a==="clean"){S.cmKeys=[...S.sel];S.cmOpen=new Set();S.prev={};cleanModal()}
  else if(a==="prevtoggle"){const O=S.cmOpen=S.cmOpen||new Set();S.prev=S.prev||{};
    if(O.has(v)){O.delete(v);cleanModal()}
    else{O.add(v);cleanModal();if(!S.prev[v]){let r;try{r=await api("/api/preview?key="+encodeURIComponent(v))}catch(e){r={items:[],error:"Não foi possível listar."}}S.prev[v]=r;cleanModal()}}}
  else if(a==="histtoggle"){S.histOpen=!S.histOpen;renderHome()}
  else if(a==="confirmclean"){S.cmKeys=null;modal("");doClean()}
  else if(a==="trashreload"){loadTrash()}
  else if(a==="tempty"){emptyTrashModal()}
  else if(a==="confirmempty"){runEmptyTrash()}
  else if(a==="trestore"){restoreTrash(v)}
  else if(a==="closemodal"){if((S.un&&S.un.state==="running")||(S.tr&&S.tr.state==="running")||(S.bk&&S.bk.state==="running")||isoBusy())return;S.un=null;S.tr=null;S.bk=null;S.iso=null;S.cmKeys=null;modal("")}
  else if(a==="apptab"){S.tab=v;renderApps()}
  else if(a==="uf"){S.uf=v;renderApps()}
  else if(a==="fk"){S.fk=v;renderApps()}
  else if(a==="uninstall"){const r=S.rows[+v];if(!r||r.lock)return;startUninstall(r)}
  else if(a==="confirmuninstall"){runUninstall()}
  else if(a==="selfuninstall"){modal(`<h4>Desinstalar o Linux Clean Space?</h4><div class="mut" style="margin-bottom:12px">Vai remover o atalho do menu de aplicativos, o programa instalado e as configurações e resultados salvos do aplicativo. Nenhum arquivo seu é apagado. O aplicativo será fechado em seguida.${S.dry?" Modo simulação: nada será removido.":""}</div><div class="btns"><button class="btn" data-a="closemodal">Cancelar</button><button class="btn danger" data-a="confirmselfuninstall">Desinstalar</button></div>`)}
  else if(a==="confirmselfuninstall"){modal(`<h4>Desinstalando...</h4><div class="mut"><span class="spin"></span> Aguarde.</div>`);let r={};try{r=await post("/api/self-uninstall",{})}catch(e){}
    modal(r&&r.ok?`<h4 class="ok">✓ ${r.dry?"Simulação concluída":"Desinstalado"}</h4><div class="mut">${r.dry?"Modo simulação: nada foi removido.":"O aplicativo vai fechar sozinho. Se a janela continuar aberta, pode fechá-la."}</div>${r.dry?`<div class="btns" style="margin-top:14px"><button class="btn pri" data-a="closemodal">Fechar</button></div>`:""}`:`<h4 class="err">Não foi possível desinstalar</h4><div class="btns" style="margin-top:14px"><button class="btn pri" data-a="closemodal">Fechar</button></div>`)}
  else if(a==="scope"){S.scope=v;S.scanErr="";renderScan()}
  else if(a==="dupt"){S.dup=!S.dup;renderScan()}
  else if(a==="scanstart"){S.scanErr="";const r=await post("/api/scan/start",{scope:S.scope,dup:S.dup});if(!r.ok)S.scanErr=r.error||"Não foi possível iniciar.";else{S.result=null;S.rview="idle";S.ssel.clear()}scanPoll();renderScan()}
  else if(a==="scancancel"){await post("/api/scan/cancel");scanPoll()}
  else if(a==="scanshow"){if(await loadResult(S.scope)){S.rview="result"}renderScan()}
  else if(a==="scannew"){S.rview="idle";renderScan()}
  else if(a==="sdups"){dupSelect(false)}
  else if(a==="sdupold"){dupSelect(true)}
  
  
  
  
  else if(a==="savecfg"){saveCfg()}
  else if(a==="opendata"){let r;try{r=await post("/api/open-data",{})}catch(e){r={ok:false,error:String(e)}}if(!r.ok)alert("Não foi possível abrir a pasta: "+(r.error||"erro"))}
  else if(a==="rtab"){S.rtab=v;S.sinfo="";renderScan();window.scrollTo(0,0);const mm=$("#main");if(mm)mm.scrollTop=0}
  else if(a==="tdown"){const ch=nodeChain(),n=ch[ch.length-1],c=(n.c||[]).find(x=>x.n===v);if(c&&((c.c&&c.c.length)||c.l)){S.tpath.push(v);renderScan()}}
  else if(a==="tup"){S.tpath=S.tpath.slice(0,+v);renderScan()}
  else if(a==="sopen"){post("/api/scan/open",{path:v})}
  
  
  else if(a==="spick"){selToggle(v,+el.dataset.s);renderScan()}
  else if(a==="sall"){S.sinfo="";const all=selectable(S.rtab),on=all.length>0&&all.every(x=>S.ssel.has(x.p));all.forEach(x=>{if(on)S.ssel.delete(x.p);else{S.ssel.add(x.p);S.ssz[x.p]=x.s}});renderScan()}
  else if(a==="sbulk"){if(S.ssel.size){S.bk={state:"ready",paths:[...S.ssel]};bkModal()}}
  else if(a==="confirmbulk"){runBulk()}
});
document.addEventListener("input",ev=>{
  if(ev.target.id==="q"){S.q=ev.target.value;renderApps(true)}
  else if(ev.target.id==="isotype"&&S.iso){S.iso.typed=ev.target.value.trim();const p=S.iso.parts.find(x=>x.dev===S.iso.sel),b=document.getElementById("isogo");if(b)b.disabled=!(p&&S.iso.ack&&S.iso.typed===p.nome)}
});
document.addEventListener("change",ev=>{
  const id=ev.target.id;
  if(id==="sort"){S.sort=ev.target.value;renderApps()}
  else if(id==="days"||id==="dayscfg"){S.cfg.dias_sem_uso=+ev.target.value;post("/api/config",{dias_sem_uso:S.cfg.dias_sem_uso});S.view==="apps"?renderApps():renderSettings()}
});
const __splashStart=Date.now();
function hideSplash(){
  const s=document.getElementById("splash");
  if(!s||s.dataset.done)return;
  s.dataset.done="1";
  const wait=Math.max(0,1200-(Date.now()-__splashStart));
  setTimeout(()=>{s.classList.add("hide");setTimeout(()=>{if(s.parentNode)s.remove()},700)},wait);
}
setTimeout(hideSplash,4500);

(async function init(){
  try{
    const p=await api("/api/ping");S.dry=p.dry;setInterval(()=>api("/api/ping").catch(()=>{}),5000);
    try{S.cfg=Object.assign(S.cfg,await api("/api/config"))}catch(e){}
    S.disks=(await api("/api/disks")).disks;S.disk=(S.disks.find(d=>d.mount==="/")||S.disks[0]||{}).mount;
    const c=await api("/api/cats");S.cats=c.cats;S.folders=c.folders;render();
    loadApps();scanPoll();loadTrash();
    loadSizes(S.cats.map(x=>x.key).concat(S.folders.map(x=>x.key)));
  }catch(e){
    try{render()}catch(_){ }
  }finally{
    hideSplash();
  }
})();
</script></body></html>
'''


# ======================================================================
# janela própria (em vez de aba do navegador)
# ======================================================================
DICA_QT = "Dica: para abrir como janela nativa, instale: sudo pacman -S python-pyqt6 python-pyqt6-webengine"
NAVEGADORES_CHROMIUM = ["chromium", "google-chrome-stable", "google-chrome", "brave", "brave-browser",
                        "microsoft-edge-stable", "vivaldi-stable", "vivaldi"]



def abrir_janela_chromium(url):
    """Janela sem abas/barra de endereço (--app). Devolve quanto tempo ficou aberta, ou None."""
    exe = next((shutil.which(n) for n in NAVEGADORES_CHROMIUM if shutil.which(n)), None)
    if not exe:
        return None
    perfil = DATA_DIR / "chromium"
    perfil.mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    try:
        subprocess.run([exe, f"--app={url}", f"--user-data-dir={perfil}", "--window-size=1040,800",
                        "--no-first-run", "--no-default-browser-check"],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError:
        return None
    return time.time() - t0


def esperar(thread, srv, usar_vigia):
    if usar_vigia:
        threading.Thread(target=vigia, args=(srv,), daemon=True).start()
    try:
        while thread.is_alive():
            thread.join(0.5)
    except KeyboardInterrupt:
        pass


# ======================================================================
# instalar / desinstalar no menu de aplicativos
# ======================================================================
BIN_DEST = HOME / ".local/bin/linux-clean-space"
DESKTOP_DEST = HOME / ".local/share/applications/linux-clean-space.desktop"
# Caminhos da identidade antiga, usados apenas para limpeza na desinstalação.
BIN_ANTIGO = HOME / ".local/bin/armazenamento"
DESKTOP_ANTIGO = HOME / ".local/share/applications/cachy-storage.desktop"
DATA_DIR_ANTIGO = HOME / ".local/share/cachy-storage"


def instalar():
    BIN_DEST.parent.mkdir(parents=True, exist_ok=True)
    base = Path(__file__).parent
    launcher = base / "main.py"
    backend_src = base / "armazenamento.py"
    origem = launcher if launcher.exists() else Path(__file__).resolve()
    shutil.copy2(origem, BIN_DEST)
    BIN_DEST.chmod(0o755)
    extra_backend = BIN_DEST.parent / "armazenamento.py"
    if launcher.exists() and backend_src.exists():
        # Instalação desktop: mantém backend ao lado do launcher instalado
        if backend_src.resolve() != extra_backend.resolve():
            shutil.copy2(backend_src, extra_backend)
            extra_backend.chmod(0o755)
    DESKTOP_DEST.parent.mkdir(parents=True, exist_ok=True)
    try:
        ICON_DEST.parent.mkdir(parents=True, exist_ok=True)
        ICON_DEST.write_text(LOGO_SVG, encoding="utf-8")
        if tem("gtk-update-icon-cache"):
            run(["gtk-update-icon-cache", "-f", "-t", str(ICON_DEST.parents[2])])
    except Exception:
        pass
    exec_cmd = f'"{BIN_DEST}"' if " " in str(BIN_DEST) else str(BIN_DEST)
    DESKTOP_DEST.write_text(
        "[Desktop Entry]\n"
        "Type=Application\n"
        "Name=Linux Clean Space\n"
        "Name[pt_BR]=Linux Clean Space\n"
        "GenericName=Storage manager\n"
        "GenericName[pt_BR]=Gerenciador de armazenamento\n"
        "Comment=Analyze disk usage and clean safe caches\n"
        "Comment[pt_BR]=Analise o uso do disco e limpe caches com segurança\n"
        f"Exec={exec_cmd}\n"
        "Icon=linux-clean-space\n"
        "Terminal=false\n"
        "Categories=System;\n"
        "Keywords=storage;disk;cleanup;space;manager;linux;armazenamento;limpeza;\n"
        "StartupNotify=true\n"
        "StartupWMClass=linux-clean-space\n",
        encoding="utf-8")
    if tem("update-desktop-database"):
        run(["update-desktop-database", str(DESKTOP_DEST.parent)])
    print(f"Instalado!\n  programa: {BIN_DEST}\n  atalho:   {DESKTOP_DEST}")
    print("Procure por 'Linux Clean Space' no menu de aplicativos (pode levar alguns segundos para aparecer).")
    print("Para fixar na barra de tarefas: clique com o botão direito no item do menu > Fixar.")


def desinstalar():
    for p in (BIN_DEST, BIN_DEST.parent / "armazenamento.py", DESKTOP_DEST, ICON_DEST,
              BIN_ANTIGO, BIN_ANTIGO.parent / "armazenamento.py", DESKTOP_ANTIGO):
        try:
            p.unlink()
            print(f"Removido: {p}")
        except FileNotFoundError:
            pass
    for cache in BIN_DEST.parent.glob("__pycache__/armazenamento.*.pyc"):
        try:
            cache.unlink()
        except OSError:
            pass
    shutil.rmtree(DATA_DIR, ignore_errors=True)
    shutil.rmtree(DATA_DIR_ANTIGO, ignore_errors=True)
    if tem("update-desktop-database"):
        run(["update-desktop-database", str(DESKTOP_DEST.parent)])
    if tem("gtk-update-icon-cache"):
        run(["gtk-update-icon-cache", "-f", "-t", str(ICON_DEST.parents[2])])
    print("Pronto.")


def desinstalar_agora():
    """Chamado pelo botão em Configurações: remove atalho, cópia instalada e dados, e fecha o app."""
    if DRY:
        return {"ok": True, "dry": True}

    def _fim():
        time.sleep(1.2)  # deixa a resposta chegar à janela
        try:
            desinstalar()
            if tem("update-desktop-database"):
                run(["update-desktop-database", str(DESKTOP_DEST.parent)])
        finally:
            os._exit(0)
    threading.Thread(target=_fim, daemon=True).start()
    return {"ok": True, "dry": False}


INSTANCE = {"lock": None}


def _adquirir_instancia():
    """Uma instância por usuário. Devolve (arquivo, None) ou (None, dados da instância existente)."""
    _garantir_dir_privado(DATA_DIR)
    caminho = DATA_DIR / "instance.lock"
    try:
        f = open(caminho, "a+", encoding="utf-8")
        os.chmod(caminho, 0o600)
        fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return None, _ler_json(DATA_DIR / "instance.json", {})
    try:
        f.seek(0)
        f.truncate()
        f.write(str(os.getpid()))
        f.flush()
        os.fsync(f.fileno())
    except OSError:
        pass
    INSTANCE["lock"] = f
    return f, None


def _liberar_instancia():
    info = _ler_json(DATA_DIR / "instance.json", {})
    if isinstance(info, dict) and info.get("pid") == os.getpid():
        try:
            (DATA_DIR / "instance.json").unlink()
        except OSError:
            pass
    f = INSTANCE.get("lock")
    if f:
        try:
            fcntl.flock(f.fileno(), fcntl.LOCK_UN)
            f.close()
        except OSError:
            pass
        INSTANCE["lock"] = None


def _run_server(args):
    """Inicia o servidor HTTP e retorna (srv, url, servidor_thread). Usado por main.py."""
    global PORT, DRY, KEEP_ALIVE, CATS, PASTAS
    CATS = montar_categorias()
    PASTAS = montar_pastas()
    threading.Thread(target=construir_indice_icones, daemon=True).start()
    try:
        srv = ThreadingHTTPServer(("127.0.0.1", args.port), H)
    except OSError as e:
        print(f"Não consegui abrir o servidor local na porta {args.port}: {e}", file=sys.stderr)
        return None, None, None
    PORT = srv.server_address[1]
    url = f"http://127.0.0.1:{PORT}/?t={TOKEN}"
    try:
        _gravar_json(DATA_DIR / "instance.json", {"pid": os.getpid(), "url": url, "t": int(time.time())})
    except OSError:
        pass
    servidor = threading.Thread(target=srv.serve_forever, daemon=True)
    servidor.start()
    return srv, url, servidor


def main():
    global PORT, DRY, KEEP_ALIVE, CATS, PASTAS
    ap = argparse.ArgumentParser(description="Linux Clean Space — Storage manager for Linux")
    ap.add_argument("--no-browser", action="store_true", help="não abre nada, só imprime o endereço")
    ap.add_argument("--dry-run", action="store_true", help="limpar só simula")
    ap.add_argument("--keep-alive", action="store_true", help="não encerra ao fechar a janela/aba")
    ap.add_argument("--instalar", action="store_true", help="cria o atalho no menu de aplicativos")
    ap.add_argument("--desinstalar", action="store_true", help="remove o atalho e a cópia instalada")
    ap.add_argument("--port", type=int, default=0)
    ap.add_argument("--versao", action="store_true", help="mostra a versão e sai")
    args = ap.parse_args()
    if args.versao:
        print(f"Linux Clean Space {VERSAO}")
        return 0
    if args.instalar:
        return instalar()
    if args.desinstalar:
        return desinstalar()
    DRY, KEEP_ALIVE = args.dry_run, args.keep_alive

    trava, existente = _adquirir_instancia()
    if not trava:
        url = existente.get("url") if isinstance(existente, dict) else ""
        if url:
            print(f"O Linux Clean Space já está aberto em: {url}")
        else:
            print("O Linux Clean Space já está em execução.")
        return 0

    try:
        srv, url, servidor = _run_server(args)
        if srv is None:
            return 1
        vigia_ativo = not KEEP_ALIVE

        if args.no_browser:
            print(f"Linux Clean Space rodando em: {url}\nCtrl+C para encerrar.", flush=True)
            esperar(servidor, srv, vigia_ativo)
        else:
            # Modo compatibilidade: abre no navegador padrão (para uso sem PyWebView)
            print(f"Abrindo no navegador. Se não abrir, use: {url}", flush=True)
            webbrowser.open(url)
            esperar(servidor, srv, not KEEP_ALIVE)
        return 0
    finally:
        _liberar_instancia()


if __name__ == "__main__":
    # Desativado para forçar o uso do main.py (launcher desktop)
    # sys.exit(main())
    print("Por favor, execute o aplicativo usando o 'main.py' ou o atalho do menu.")
    print("O modo navegador legado foi desativado para garantir a experiência desktop.")
    sys.exit(1)
