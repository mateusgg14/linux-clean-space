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
import concurrent.futures
import fcntl
import glob
import hashlib
import heapq
import hmac
import json
try:
    import celular as _celular
except ImportError:
    from . import celular as _celular  # type: ignore[no-redef]
import errno
import os
import re
import secrets
import shlex
import shutil
import signal
import stat
import struct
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
    """Gera (caminho, bytes em disco) dos arquivos elegíveis com scandir iterativo. Não segue symlinks."""
    corte = time.time() - idade * 86400
    excl_set = set(excl) if excl else ()
    vistos = set()
    fila = [os.fspath(raiz)]
    while fila:
        pasta = fila.pop()
        try:
            with os.scandir(pasta) as entradas:
                for entrada in entradas:
                    p = entrada.path
                    if excl_set and p in excl_set:
                        continue
                    try:
                        st = entrada.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    modo = st.st_mode
                    if stat.S_ISSOCK(modo) or stat.S_ISFIFO(modo):
                        continue
                    if stat.S_ISDIR(modo):
                        fila.append(p)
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
        except OSError:
            continue


# Cache curto para contagens de pastas: evita contar o mesmo cache repetidamente
# quando a visão geral, detalhes e prévias consultam a mesma localização.
_TAM_CACHE = {}
_TAM_GENERATION = 0
_TAM_LOCK = threading.RLock()
_TAM_LOCKS = {}
_TAM_TTL = 12.0


def invalidar_cache_tamanhos():
    global _TAM_GENERATION
    with _TAM_LOCK:
        _TAM_GENERATION += 1
        _TAM_CACHE.clear()


def tamanho_dir(raiz):
    """Conta blocos alocados com scandir iterativo, sem recursão e sem lstat duplicado.

    Não segue links simbólicos, ignora sockets/ FIFOs e conta hardlinks uma só vez,
    mantendo as regras da função arquivos().
    """
    caminho = os.path.abspath(os.fspath(raiz))
    agora = time.monotonic()
    with _TAM_LOCK:
        cache = _TAM_CACHE.get(caminho)
        if cache and agora - cache[0] < _TAM_TTL:
            return cache[1]
        geracao = _TAM_GENERATION
        lock = _TAM_LOCKS.setdefault(caminho, threading.Lock())
    with lock:
        agora = time.monotonic()
        with _TAM_LOCK:
            cache = _TAM_CACHE.get(caminho)
            if cache and agora - cache[0] < _TAM_TTL:
                return cache[1]
        try:
            if not os.path.isdir(caminho):
                return 0
        except OSError:
            return 0
        total = 0
        vistos = set()
        fila = [caminho]
        while fila:
            pasta = fila.pop()
            try:
                with os.scandir(pasta) as entradas:
                    for entrada in entradas:
                        try:
                            st = entrada.stat(follow_symlinks=False)
                        except OSError:
                            continue
                        modo = st.st_mode
                        if stat.S_ISSOCK(modo) or stat.S_ISFIFO(modo):
                            continue
                        if stat.S_ISDIR(modo):
                            fila.append(entrada.path)
                            continue
                        if st.st_nlink > 1:
                            chave = (st.st_dev, st.st_ino)
                            if chave in vistos:
                                continue
                            vistos.add(chave)
                        total += st.st_blocks * 512
            except OSError:
                continue
        with _TAM_LOCK:
            # Não guardar uma contagem iniciada antes de uma limpeza/invalidação.
            if geracao == _TAM_GENERATION:
                _TAM_CACHE[caminho] = (time.monotonic(), total)
            if len(_TAM_CACHE) > 256:
                mais_antiga = min(_TAM_CACHE, key=lambda k: _TAM_CACHE[k][0])
                _TAM_CACHE.pop(mais_antiga, None)
        return total


_SIZE_API_CACHE = {}
_SIZE_API_GENERATION = 0
_SIZE_API_LOCK = threading.RLock()
_SIZE_API_LOCKS = {}
_SIZE_API_TTL = 15.0


def tamanho_api(key):
    with _SIZE_API_LOCK:
        cache = _SIZE_API_CACHE.get(key)
        if cache and time.monotonic() - cache[0] < _SIZE_API_TTL:
            return cache[1]
        lock = _SIZE_API_LOCKS.setdefault(key, threading.Lock())
    # Uma única contagem por categoria, mesmo se a tela e os detalhes pedirem juntos.
    with lock:
        with _SIZE_API_LOCK:
            cache = _SIZE_API_CACHE.get(key)
            if cache and time.monotonic() - cache[0] < _SIZE_API_TTL:
                return cache[1]
            geracao = _SIZE_API_GENERATION
        if key in CATS:
            valor = CATS[key].tamanho()
        elif key in PASTAS:
            valor = tamanho_dir(PASTAS[key]["path"])
        else:
            raise KeyError("categoria inválida")
        with _SIZE_API_LOCK:
            if geracao == _SIZE_API_GENERATION:
                _SIZE_API_CACHE[key] = (time.monotonic(), valor)
            if len(_SIZE_API_CACHE) > 128:
                antiga = min(_SIZE_API_CACHE, key=lambda k: _SIZE_API_CACHE[k][0])
                _SIZE_API_CACHE.pop(antiga, None)
        return valor


def _sobrepoe_caminho(a, b):
    a_n = os.path.normpath(a)
    b_n = os.path.normpath(b)
    return a_n == b_n or a_n.startswith(b_n.rstrip("/") + "/") or b_n.startswith(a_n.rstrip("/") + "/")


def invalidar_tamanhos():
    global _SIZE_API_GENERATION
    invalidar_cache_tamanhos()
    with _SIZE_API_LOCK:
        _SIZE_API_GENERATION += 1
        _SIZE_API_CACHE.clear()


def invalidar_tamanhos_caminhos(caminhos=(), key=None):
    """Invalida apenas entradas de cache ligadas aos caminhos/categoria alterados."""
    alvos = [os.path.abspath(os.fspath(c)) for c in caminhos if c]
    if not alvos and key is None:
        invalidar_tamanhos()
        return
    global _TAM_GENERATION, _SIZE_API_GENERATION
    if alvos:
        with _TAM_LOCK:
            _TAM_GENERATION += 1
            for k in [k for k in _TAM_CACHE if any(_sobrepoe_caminho(k, a) for a in alvos)]:
                _TAM_CACHE.pop(k, None)
    with _SIZE_API_LOCK:
        _SIZE_API_GENERATION += 1
        if key is not None:
            _SIZE_API_CACHE.pop(key, None)
        for k in list(_SIZE_API_CACHE):
            if k in PASTAS and alvos and any(_sobrepoe_caminho(PASTAS[k]["path"], a) for a in alvos):
                _SIZE_API_CACHE.pop(k, None)
            elif k in CATS:
                c = CATS[k]
                c_paths = getattr(c, "caminhos", None)
                if c_paths and alvos and any(_sobrepoe_caminho(cp, a) for cp in c_paths for a in alvos):
                    _SIZE_API_CACHE.pop(k, None)
                elif not c_paths and k == key:
                    _SIZE_API_CACHE.pop(k, None)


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
    for u in ("B", "KiB", "MiB", "GiB", "TiB"):
        if n < 1024 or u == "TiB":
            return (f"{n:.0f} {u}" if u == "B" else f"{n:.1f} {u}")
        n /= 1024
    return f"{n:.1f} TiB"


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
_NOMES_CACHE = {
    "bravesoftware": "Brave", "mozilla": "Firefox", "google-chrome": "Google Chrome",
    "google-chrome-beta": "Google Chrome Beta", "google-chrome-unstable": "Google Chrome Dev",
    "chromium": "Chromium", "vivaldi": "Vivaldi", "opera": "Opera", "microsoft-edge": "Microsoft Edge",
    "spotify": "Spotify", "discord": "Discord", "mesa_shader_cache": "Cache de shaders (Mesa)",
    "mesa_shader_cache_db": "Cache de shaders (Mesa)", "nvidia": "NVIDIA", "pip": "pip (Python)",
    "yay": "yay (AUR)", "paru": "paru (AUR)", "fontconfig": "Fontconfig", "ms-playwright": "Playwright",
    "electron": "Electron", "jetbrains": "JetBrains", "thumbnails": "Miniaturas",
}
_DESKTOP_IDX = None
_DESKTOP_ICONE = {}


def _indice_desktop():
    """nome-do-arquivo.desktop -> (Name, StartupWMClass), lido uma vez."""
    global _DESKTOP_IDX
    if _DESKTOP_IDX is not None:
        return _DESKTOP_IDX
    idx = {}
    for pasta in ("/usr/share/applications", str(HOME / ".local/share/applications"),
                  "/var/lib/flatpak/exports/share/applications",
                  str(HOME / ".local/share/flatpak/exports/share/applications")):
        try:
            arqs = os.listdir(pasta)
        except OSError:
            continue
        for f in arqs:
            if not f.endswith(".desktop"):
                continue
            nome = wm = ic = None
            try:
                with open(os.path.join(pasta, f), encoding="utf-8", errors="replace") as fh:
                    for ln in fh:
                        if ln.startswith("Name=") and nome is None:
                            nome = ln[5:].strip()
                        elif ln.startswith("StartupWMClass=") and wm is None:
                            wm = ln.split("=", 1)[1].strip()
                        elif ln.startswith("Icon=") and ic is None:
                            ic = ln[5:].strip()
            except OSError:
                continue
            if nome:
                idx.setdefault(f[:-8], (nome, wm))
                if ic:
                    _DESKTOP_ICONE.setdefault(f[:-8], ic)
    _DESKTOP_IDX = idx
    return idx


def nome_flatpak(app_id):
    d = _indice_desktop().get(app_id)
    if d:
        return d[0]
    ult = app_id.split(".")[-1]
    return ult[:1].upper() + ult[1:]


def _impacto_cache(nome):
    """Classifica o impacto prático de limpar uma subpasta de ~/.cache."""
    nl = str(nome or "").lower()
    if nl in (
        "thumbnails", "fontconfig", "mesa_shader_cache", "mesa_shader_cache_db",
        "gstreamer-1.0", "sessions", "plasma_theme", "ksvg-elements",
    ) or nl.startswith(("ksycoca", "icon-cache", "qtshadercache", "shader", "radv_builtin_shaders")):
        return ("rapido", "Recria na hora")
    if nl in (
        "yay", "paru", "pip", "uv", "huggingface", "torch", "cargo", "gradle",
        "go-build", "gomod", "npm", "yarn", "pnpm", "jetbrains", "mozilla",
        "google-chrome", "chromium", "bravesoftware", "electron", "ccache",
        "bazel", "maven", "conda", "poetry", "steam", "nvidia", "wine",
        "winetricks", "flatpak", "pacman", "tracker3", "ms-playwright",
    ) or nl.startswith(("google-chrome-", "chromium-", "jetbrains-", "mozilla-")):
        return ("lento", "Pode baixar/compilar de novo")
    return ("revisar", "Revisar")


_CACHE_REAL_NOMES = {
    "cache", "code cache", "gpucache", "shadercache", "grshadercache",
    "graphitedawncache", "cache_data", "cache2", "dawncache", "webcache",
    "mediacache", "httpcache", "startupcache",
}
_PERFIL_NOMES = {
    "default", "local storage", "indexeddb", "users", "cookies", "login data",
    "session storage", "webstorage", "localstorage", "profile", "profiles",
}

def _detectar_perfil(pasta, max_depth=3):
    """True se a pasta parece perfil de app (login/extensões), não cache descartável."""
    fila = [(str(pasta), 0)]
    vistos = 0
    while fila and vistos < 4000:
        atual, prof = fila.pop()
        try:
            with os.scandir(atual) as it:
                entradas = list(it)
        except OSError:
            continue
        for e in entradas:
            vistos += 1
            if e.name.lower() in _PERFIL_NOMES:
                return True
            if prof < max_depth:
                try:
                    if e.is_dir() and not e.is_symlink():
                        fila.append((e.path, prof + 1))
                except OSError:
                    pass
    return False

def _subpastas_cache_real(pasta, max_depth=4):
    """Subpastas que são cache de verdade dentro de um perfil (Cache, GPUCache...)."""
    achadas, fila = [], [(str(pasta), 0)]
    while fila:
        atual, prof = fila.pop()
        try:
            with os.scandir(atual) as it:
                entradas = list(it)
        except OSError:
            continue
        for e in entradas:
            try:
                if not e.is_dir(follow_symlinks=False):
                    continue
            except OSError:
                continue
            if e.name.lower() in _CACHE_REAL_NOMES:
                achadas.append(e.path)
            elif prof < max_depth:
                fila.append((e.path, prof + 1))
    return sorted(achadas)

def _config_lista(chave):
    try:
        v = ler_config().get(chave, [])
    except Exception:  # noqa: BLE001 - config ainda nao definida em import parcial
        return []
    return v if isinstance(v, list) else []

def _exclusoes():
    return [str(x) for x in _config_lista("exclusoes")]

def _apps_protegidos():
    return {str(x) for x in _config_lista("apps_protegidos")}

def _app_protegido(kind, ident):
    if f"{kind}:{ident}" in _apps_protegidos():
        return True
    return kind == "pacman" and ident in {str(x) for x in _config_lista("protegidos_extra")}

def _caminho_excluido(caminho, excl=None):
    p = os.path.normpath(str(caminho))
    for ex in (_exclusoes() if excl is None else excl):
        exn = os.path.normpath(str(ex))
        if p == exn or p.startswith(exn + os.sep):
            return True
    return False

def _processos_texto(termos):
    termos = [t.lower() for t in termos if t and len(str(t)) >= 4]
    if not termos:
        return []
    pids = []
    for proc in Path("/proc").iterdir():
        if not proc.name.isdigit() or int(proc.name) == os.getpid():
            continue
        texto = ""
        try:
            texto = (proc / "comm").read_text(errors="ignore").lower()
            texto += " " + (proc / "cmdline").read_bytes().decode("utf-8", "replace").lower()
        except OSError:
            pass
        if any(t in texto for t in termos):
            pids.append(int(proc.name))
    return pids

def _app_aberto(kind, ident, nome=""):
    if kind == "flatpak":
        return bool(_processos_texto([str(ident).lower()]))
    base = str(nome or ident).lower().replace("software", "").strip()
    termos = {base, str(ident).lower().split(".")[-1]}
    apelidos = {"brave": "brave", "google-chrome": "chrome", "chromium": "chromium",
                "mozilla": "firefox", "microsoft-edge": "msedge", "code": "code"}
    for k, v in apelidos.items():
        if k in base or k in str(ident).lower():
            termos.add(v)
    return bool(_processos_texto(sorted(termos)))

def _estimar_limpeza(cat, only=None):
    """Calcula o espaço estimado de limpeza sem apagar arquivos nem alterar DRY."""
    if only is not None and isinstance(cat, ArquivosCat):
        return sum(s for _, it in cat._it(only) for _, s in it)
    val = cat.tamanho()
    return int(val or 0)


def nome_amigavel_cache(pasta):
    """Nome do app a partir da pasta em ~/.cache (ex.: BraveSoftware -> Brave)."""
    baixo = pasta.lower()
    if baixo in _NOMES_CACHE:
        return _NOMES_CACHE[baixo]
    for stem, (nome, wm) in _indice_desktop().items():
        sl = stem.lower()
        if sl == baixo or sl.startswith(baixo + "-") or baixo in sl.split(".") or (wm and wm.lower() == baixo):
            return nome
    bonito = pasta.replace("_", " ").replace("-", " ")
    return bonito[:1].upper() + bonito[1:] if bonito.islower() else bonito


_ALIAS_ICONE = {
    "bravesoftware": ["brave-browser", "brave"], "mozilla": ["firefox"], "google-chrome": ["google-chrome"],
    "chromium": ["chromium"], "code": ["visual-studio-code", "vscode", "code"],
    "spotify": ["spotify-client", "spotify"], "discord": ["discord"], "microsoft-edge": ["microsoft-edge"],
    "nvidia": ["nvidia"], "electron": ["electron"], "jetbrains": ["jetbrains-toolbox"], "pip": ["python"],
    "thumbnails": ["image-x-generic"], "fontconfig": ["preferences-desktop-font"],
}


def _escolher_icone(cand):
    if ICON_READY.is_set():
        for c in cand:
            if c in ICON_INDEX or (c.startswith("/") and os.path.isfile(c)):
                return c
        return ""
    return cand[0] if cand else ""


def icone_de(pasta):
    """Nome de ícone provável para uma pasta de ~/.cache (ex.: BraveSoftware -> brave-browser)."""
    baixo = pasta.lower()
    cand = list(_ALIAS_ICONE.get(baixo, [])) + [pasta, baixo]
    for stem, (_nome, wm) in _indice_desktop().items():
        sl = stem.lower()
        if sl == baixo or sl.startswith(baixo + "-") or baixo in sl.split(".") or (wm and wm.lower() == baixo):
            ic = _DESKTOP_ICONE.get(stem)
            if ic:
                cand.append(ic)
    return _escolher_icone(cand)


def icone_flatpak(app_id):
    _indice_desktop()
    cand = [app_id]
    ic = _DESKTOP_ICONE.get(app_id)
    if ic:
        cand.append(ic)
    return _escolher_icone(cand)


class Cat:
    root = False
    restauravel = False  # True = a limpeza vai para a lixeira do sistema (dá para restaurar)
    icon = "folder"
    risco = "seguro"  # "seguro" recria sozinho; "confira" revisar; item pode ser "perfil"
    sub_sel = False   # True = os detalhes têm itens que podem ser marcados um a um
    ultimos_itens_lixeira = ()  # itens movidos na última limpeza (para "Desfazer esta limpeza")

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

    def detalhes_itens(self):
        return [{"nome": n, "size": t} for n, t in self.detalhes()]

    def prever(self):
        itens = [{"nome": n, "size": t} for n, t in self.detalhes()]
        return {"items": itens, "mais": 0}


class ArquivosCat(Cat):
    restauravel = True  # arquivos do usuário: vão para a lixeira, não apagam de vez
    perfil_aware = False

    def __init__(self, key, nome, desc, caminhos, icon="folder", excl=(), idade=0, so_meus=False, sub_sel=False, risco=None, perfil_aware=False):
        super().__init__(key, nome, desc)
        if risco:
            self.risco = risco
        self.perfil_aware = perfil_aware
        self.sub_sel = sub_sel
        self.icon = icon
        self.caminhos = [str(p) for p in caminhos]
        self.excl = tuple(str(p) for p in excl)
        self.idade, self.so_meus = idade, so_meus
        # trava de segurança: nunca aceitar raiz, home, caminhos do sistema ou sensíveis
        for p in self.caminhos:
            rp = Path(p).resolve()
            if rp == Path("/tmp") and self.so_meus and self.idade >= 1:
                continue  # único caminho raso permitido: só seus arquivos, com idade mínima
            if (rp == Path("/") or rp == HOME or len(rp.parts) < 3
                    or _eh_caminho_sistema(str(rp)) or _caminho_sensivel_usuario(str(rp))):
                raise ValueError(f"caminho perigoso recusado: {p}")

    def referencia(self):
        return self.caminhos[0] if self.caminhos else str(HOME)

    def _excl_todas(self):
        return tuple(dict.fromkeys(list(self.excl) + _exclusoes()))

    def _protegido_item(self, item_id):
        if self.key == "flatpakcache":
            return _app_protegido("flatpak", item_id)
        alvo = str(item_id).lower()
        for entrada in _apps_protegidos():
            kind, _, ident = entrada.partition(":")
            if ident.lower() == alvo or ident.lower().split(".")[-1] == alvo.replace("software", ""):
                return True
        return alvo in {str(x).lower() for x in _config_lista("protegidos_extra")}

    def _aberto_item(self, item_id, rotulo=""):
        if self.key == "flatpakcache":
            return _app_aberto("flatpak", item_id, rotulo)
        return _app_aberto("cache", item_id, rotulo or nome_amigavel_cache(str(item_id)))

    def _topo(self, only=None):
        """[(id, caminho, manter_pasta)] dos itens de 1o nivel desta categoria."""
        base = self.caminhos[0] if self.caminhos else None
        if not base or not os.path.isdir(base):
            return []
        saida = []
        try:
            with os.scandir(base) as it:
                for e in it:
                    if only is not None and e.name not in only:
                        continue
                    if e.is_dir(follow_symlinks=False) and not _caminho_excluido(e.path, self._excl_todas()):
                        saida.append((e.name, e.path, False))
        except OSError:
            pass
        return saida

    def _arquivos_topo(self):
        base = self.caminhos[0] if self.caminhos else None
        if not base or self.key != "cache":
            return []
        saida = []
        try:
            with os.scandir(base) as it:
                for e in it:
                    if not e.is_dir(follow_symlinks=False) and not _caminho_excluido(e.path, self._excl_todas()):
                        saida.append(e.path)
        except OSError:
            pass
        return saida

    def _alvos(self, only=None):
        """[(caminho, manter_pasta, item_id)] seguros para limpar.

        Perfil detectado: so subpastas de cache real. Protegido, excluido
        ou app aberto: fora da limpeza.
        """
        out = []
        for iid, path, manter in self._topo(only):
            if self._protegido_item(iid) or _caminho_excluido(path):
                continue
            if self._aberto_item(iid):
                continue
            if _detectar_perfil(path):
                for sub in _subpastas_cache_real(path):
                    if not _caminho_excluido(sub):
                        out.append((sub, True, iid))
            else:
                out.append((path, manter, iid))
        return out

    def _tam_alvo(self, path, manter):
        if manter:
            return sum(s for _, s in arquivos(path, self._excl_todas(), self.idade, self.so_meus))
        return self._dir_size_fast(path)

    def _subpastas(self, only):
        """Pastas de 1º nível escolhidas -> [(caminho, manter_a_pasta)].
        Ignora qualquer id que não seja uma pasta real (não atalho) logo abaixo da base."""
        base = self.caminhos[0] if self.caminhos else None
        if not base or not os.path.isdir(base):
            return []
        real_base = os.path.realpath(base)
        saida = []
        for nome in dict.fromkeys(only or []):
            if (not isinstance(nome, str) or nome in ("", ".", "..") or "/" in nome or "\0" in nome):
                continue
            p = os.path.join(base, nome)
            if (os.path.islink(p) or not os.path.isdir(p) or _caminho_excluido(p, self._excl_todas())
                    or os.path.dirname(os.path.realpath(p)) != real_base):
                continue
            saida.append((p, False))
        return saida

    def _it(self, only=None):
        if self.perfil_aware:
            for p, _manter, _iid in self._alvos(only):
                yield p, arquivos(p, self._excl_todas(), self.idade, self.so_meus)
            if only is None:
                for p in self._arquivos_topo():
                    yield p, [(p, os.lstat(p).st_blocks * 512)]
            return
        if only is not None:
            for p, _ in self._subpastas(only):
                yield p, arquivos(p, self._excl_todas(), self.idade, self.so_meus)
            return
        for raiz in self.caminhos:
            if os.path.isdir(raiz):
                yield raiz, arquivos(raiz, self._excl_todas(), self.idade, self.so_meus)

    def _dir_size_fast(self, pasta):
        excl = self._excl_todas()
        if self.idade == 0 and not self.so_meus and not any(
                ex == pasta or ex.startswith(pasta.rstrip("/") + "/") for ex in excl):
            return tamanho_dir(pasta)
        return sum(s for _, s in arquivos(pasta, excl, self.idade, self.so_meus))

    def tamanho(self):
        if self.perfil_aware:
            total = sum(self._tam_alvo(p, m) for p, m, _ in self._alvos())
            total += sum(os.lstat(p).st_blocks * 512 for p in self._arquivos_topo())
            return total
        if self.idade == 0 and not self.so_meus and not self._excl_todas():
            return sum(tamanho_dir(r) for r in self.caminhos if os.path.isdir(r))
        return sum(s for _, it in self._it() for _, s in it)

    def limpar(self, only=None):
        """Move o conteúdo para a lixeira do sistema (restaurável na aba Lixeira).

        Pastas de 1º nível viram um item só na lixeira. Categorias com filtro
        de idade/dono (/tmp) movem arquivo a arquivo, só os elegíveis, para a
        lixeira da pasta pessoal. Item que não der para mover fica no lugar
        (nunca apaga de vez como plano B).
        """
        if only is not None and not self.sub_sel:
            raise ValueError("esta categoria não aceita seleção por item")
        self.ultimos_itens_lixeira = []
        if DRY:
            return sum(s for _, it in self._it(only) for _, s in it)
        liberado = 0
        hist = []

        def mover(caminho, forcar_home=False):
            nonlocal liberado
            try:
                dest, inf, tamanho = mover_limpeza_para_lixeira(caminho, forcar_home=forcar_home)
            except (RuntimeError, OSError):
                return False
            liberado += tamanho
            hist.append((caminho, dest, inf, tamanho, "limpeza:" + self.key, None))
            return True

        def mover_conteudo(raiz):
            try:
                with os.scandir(raiz) as it:
                    entradas = list(it)
            except OSError:
                return
            for e in entradas:
                caminho = e.path
                if _caminho_excluido(caminho, self._excl_todas()):
                    continue
                try:
                    st = e.stat(follow_symlinks=False)
                except OSError:
                    continue
                if stat.S_ISSOCK(st.st_mode) or stat.S_ISFIFO(st.st_mode):
                    continue
                if any(ex.startswith(caminho.rstrip("/") + "/") for ex in self._excl_todas()):
                    if e.is_dir() and not e.is_symlink():
                        mover_conteudo(caminho)
                    continue
                mover(caminho)

        if self.perfil_aware:
            for caminho, manter, _iid in self._alvos(only):
                if manter:
                    mover_conteudo(caminho)
                else:
                    mover(caminho)
            if only is None:
                for caminho in self._arquivos_topo():
                    mover(caminho)
        elif only is not None:
            for caminho, manter in self._subpastas(only):
                if manter:
                    mover_conteudo(caminho)
                else:
                    mover(caminho)
        elif self.idade or self.so_meus:
            for raiz, it in self._it():
                for caminho, _s in list(it):
                    mover(caminho, forcar_home=True)
                # pastas que ficaram vazias somem; restaurar recria a pasta pai
                for d, _, _ in os.walk(raiz, topdown=False):
                    if d == raiz:
                        continue
                    try:
                        if os.lstat(d).st_uid == UID:
                            os.rmdir(d)
                    except OSError:
                        pass
        else:
            for raiz in self.caminhos:
                if os.path.isdir(raiz) and not os.path.islink(raiz):
                    mover_conteudo(raiz)
        if hist:
            _historico_lixeira_add_muitos(hist)
        self.ultimos_itens_lixeira = [
            {"id": _trash_id(inf), "orig": str(origem), "trash": str(dest), "size": int(tam)}
            for origem, dest, inf, tam, _scope, _gid in hist]
        return liberado

    def detalhes(self):
        if self.perfil_aware:
            return [(i["rotulo"], i["size"]) for i in self.detalhes_itens()[:12]]
        saida = []
        base = self.caminhos[0] if self.caminhos else None
        if not base or not os.path.isdir(base):
            return saida
        try:
            with os.scandir(base) as it:
                for e in it:
                    if e.is_dir(follow_symlinks=False) and not _caminho_excluido(e.path, self._excl_todas()):
                        saida.append((e.name, self._dir_size_fast(e.path)))
        except OSError:
            pass
        return sorted(saida, key=lambda x: -x[1])[:12]

    def detalhes_itens(self):
        if not self.sub_sel:
            return super().detalhes_itens()
        saida = []
        for iid, path, manter in self._topo():
            rotulo = nome_flatpak(iid) if self.key == "flatpakcache" else nome_amigavel_cache(iid)
            perfil = _detectar_perfil(path)
            protegido = self._protegido_item(iid)
            aberto = self._aberto_item(iid, rotulo)
            if protegido or aberto:
                t = 0
            elif perfil:
                t = sum(self._tam_alvo(sub, True) for sub in _subpastas_cache_real(path)
                        if not _caminho_excluido(sub))
            else:
                t = self._tam_alvo(path, manter)
            imp, imp_lbl = _impacto_cache(iid)
            if perfil:
                imp, imp_lbl = "perfil", "Perfil — confira"
            elif protegido:
                imp, imp_lbl = "perfil", "Protegido"
            elif aberto:
                imp, imp_lbl = "revisar", "App aberto — será pulado"
            casa = str(HOME)
            item = {"id": iid, "nome": iid, "rotulo": rotulo, "size": t,
                    "icon": icone_flatpak(iid) if self.key == "flatpakcache" else icone_de(iid),
                    "impacto": imp, "impacto_rotulo": imp_lbl,
                    "risco": "perfil" if perfil else ("confira" if imp in ("revisar", "lento") else "seguro"),
                    "perfil": perfil, "protegido": protegido, "aberto": aberto,
                    "caminho": ("~" + path[len(casa):]) if path.startswith(casa + "/") else path,
                    "aviso": ("Parece perfil do app (login/extensões): só o cache de verdade entra, "
                              "o perfil fica." if perfil else
                              "Protegido por você: fora de qualquer limpeza." if protegido else
                              "App aberto: será pulado nesta limpeza." if aberto else "")}
            if t > 0 or perfil or protegido or aberto:
                saida.append(item)
        return sorted(saida, key=lambda x: -x["size"])[:300]

    def prever(self, limite=25, only=None):
        if self.perfil_aware:
            itens = []
            for i in self.detalhes_itens():
                if only is not None and i["id"] not in only:
                    continue
                itens.append({"nome": i["rotulo"], "size": i["size"], "caminho": i["caminho"],
                              "aviso": i["aviso"], "risco": i["risco"]})
            return {"items": itens[:limite], "mais": max(0, len(itens) - limite),
                    "nota": "Perfil/login/extensões não são limpos por padrão; só cache de verdade. "
                            "App aberto ou protegido é pulado."}
        grandes, total = [], 0
        for _raiz, it in self._it(only):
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
    sub_sel = True
    risco = "confira"
    perfil_aware = True

    def __init__(self):
        caches = []
        for p in glob.glob(str(HOME / ".var/app/*/cache")):
            if not os.path.isdir(p) or os.path.islink(p):
                continue
            rp = os.path.realpath(p)
            if (_eh_caminho_sistema(rp) or _caminho_sensivel_usuario(rp)
                    or not rp.startswith(os.path.realpath(str(HOME / ".var/app")) + "/")):
                continue
            caches.append(p)
        Cat.__init__(self, "flatpakcache", "Cache dos apps Flatpak",
                     "Confira antes: alguns apps guardam perfil/login aqui. Só cache de verdade é limpo; perfil fica")
        self.icon = "package"
        self.caminhos, self.excl, self.idade, self.so_meus = caches, (), 0, False

    def _topo(self, only=None):
        return [(Path(p).parent.name, p, True) for p in self.caminhos
                if only is None or Path(p).parent.name in only]

    def _subpastas(self, only):
        validos = {Path(p).parent.name: p for p in self.caminhos}
        return [(validos[n], True) for n in dict.fromkeys(only or []) if isinstance(n, str) and n in validos]


class PacmanCat(Cat):
    root = True
    icon = "package"

    def __init__(self):
        desc = ("Versões antigas de pacotes baixados; mantém as 2 mais recentes"
                if tem("paccache") else
                "Cache de pacotes baixados (sem paccache: remove todas as versões antigas)")
        super().__init__("pacman", "Cache de pacotes (pacman)", desc)
        self.risco = "seguro" if tem("paccache") else "confira"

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
            r["nota"] = (
                "Versões antigas de pacotes já baixados; as 2 mais recentes de cada um ficam guardadas."
                if tem("paccache") else
                "Atenção: o utilitário paccache não está instalado. A limpeza usará pacman -Sc, "
                "removendo versões antigas sem manter cópias para rollback.")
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
        pre = pre_remover_orfaos("orfao")
        if pre.get("ok"):
            itens = [{"nome": i["name"], "size": i["size"]} for i in pre["items"][:25]]
            return {"items": itens, "mais": max(0, len(pre["items"]) - 25),
                    "nota": "Uma lista para reinstalar será salva em removidos-*.txt na pasta de dados do app."}
        return {"items": [{"nome": n, "size": t} for n, t in self.detalhes()[:25]],
                "mais": max(0, len(self._dados()[0]) - 25),
                "nota": "Uma lista para reinstalar será salva em removidos-*.txt na pasta de dados do app."}

    def limpar(self):
        if DRY:
            tam, _ = self._dados()
            return sum(tam.values())
        pre = pre_remover_orfaos("orfao")
        if not pre["ok"]:
            raise RuntimeError(pre["error"])
        _salvar_lista_removidos(pre["pkgs"])
        como_root(["pacman", "-Rns", "--noconfirm"] + pre["pkgs"])
        self._cache = (0.0, {}, [])
        APPS_CACHE["data"] = None
        return pre["size"]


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



# ---------- mais espaço: kernels/snapshots/containers (Confira) ----------
def _kernels_instalados(modules_dir="/usr/lib/modules"):
    """{pacote: versão} a partir de /usr/lib/modules/*/pkgbase."""
    out = {}
    try:
        for d in os.scandir(modules_dir):
            try:
                pkg = (Path(d.path) / "pkgbase").read_text().strip()
            except OSError:
                continue
            if pkg and re.fullmatch(r"[A-Za-z0-9@._+-]+", pkg):
                out[pkg] = d.name
    except OSError:
        pass
    return out


def _kernels_extras(kernels, em_uso, protegidos=()):
    """Kernels removíveis: mantém o em uso + 1 reserva (LTS se houver), mínimo 2."""
    if len(kernels) <= 2:
        return []
    manter = set()
    if em_uso in kernels:
        manter.add(em_uso)
    reserva = next((k for k in kernels if k.endswith("-lts") and k not in manter), None)
    if reserva is None:
        reserva = next((k for k in kernels if k not in manter), None)
    if reserva:
        manter.add(reserva)
    return sorted(k for k in kernels if k not in manter and k not in set(protegidos))


class KernelsAntigosCat(Cat):
    """Kernels além do em uso + 1 reserva. Nunca o atual, nunca menos de 2."""
    root = True
    risco = "confira"
    icon = "package"

    def __init__(self):
        super().__init__("kernels", "Kernels antigos",
                         "Mantém o kernel em uso e um reserva; só oferece os extras além de 2")

    def _extras(self):
        kernels = _kernels_instalados()
        em_uso = next((pkg for pkg, ver in kernels.items() if ver == os.uname().release), "")
        protegidos = set(_config_lista("protegidos_extra"))
        extras = _kernels_extras(kernels, em_uso, protegidos)
        # companheiros do mesmo kernel (headers/módulos), se instalados
        instalados = set(run(["pacman", "-Qq"]).split()) if tem("pacman") else set()
        pkgs = []
        for k in extras:
            pkgs.append(k)
            for suf in ("-headers", "-nvidia-open", "-nvidia", "-broadcom-wl"):
                if k + suf in instalados and k + suf not in protegidos:
                    pkgs.append(k + suf)
        return extras, pkgs

    def tamanho(self):
        _, pkgs = self._extras()
        total = 0
        for nome in pkgs:
            m = re.search(r"Installed Size\s*:\s*([\d.,]+)\s*(\w+)", run(["pacman", "-Qi", nome]))
            total += to_bytes(m.group(1), m.group(2)) if m else 0
        return total

    def detalhes(self):
        extras, pkgs = self._extras()
        return [(f"{p} (kernel extra além do em uso + reserva)", 0) for p in pkgs]

    def prever(self):
        extras, pkgs = self._extras()
        return {"items": [{"nome": p, "size": 0} for p in pkgs], "mais": 0,
                "nota": "O kernel em uso e um reserva nunca são removidos. Confira: sem esses kernels extras você não inicia por eles."}

    def limpar(self):
        extras, pkgs = self._extras()
        if not pkgs:
            return 0
        tam = self.tamanho()
        if not DRY:
            como_root(["pacman", "-Rns", "--noconfirm"] + pkgs)
            APPS_CACHE["data"] = None
        return tam


def _snapshots_removiveis(ids, manter=2):
    """Mantém os `manter` mais recentes; nunca o 0 (sistema atual)."""
    ordenados = sorted(i for i in ids if i > 0)
    return ordenados[:-manter] if len(ordenados) > manter else []


class SnapshotsCat(Cat):
    """Snapshots antigos do Snapper: mantém os 2 mais recentes."""
    root = True
    risco = "confira"
    icon = "clock"

    def __init__(self):
        super().__init__("snapshots", "Snapshots antigos do sistema",
                         "Pontos de restauração do Snapper; mantém os 2 mais recentes")

    def tamanho(self):
        return None  # listar exige senha; não pedir só para medir

    def prever(self):
        return {"items": [], "mais": 0,
                "nota": "Ao confirmar, o Linux pede a senha, os snapshots são listados e só os antigos além dos 2 mais recentes são apagados. Confira: sem eles você não volta o sistema para essas datas."}

    def limpar(self):
        if DRY:
            return 0
        saida = como_root(["snapper", "list"])
        ids = []
        for ln in saida.splitlines():
            c = [x.strip() for x in ln.split("|")]
            if c and c[0].isdigit():
                ids.append(int(c[0]))
        remover = _snapshots_removiveis(ids, manter=2)
        if remover:
            como_root(["snapper", "delete"] + [str(i) for i in remover])
        return 0


class ContainersCat(Cat):
    """Imagens paradas do Docker/Podman. Volumes nunca são tocados."""
    risco = "confira"
    icon = "package"

    def __init__(self, binario):
        self.binario = binario
        super().__init__("containers_" + binario, f"Imagens paradas ({binario})",
                         "Imagens sem container usando; volumes e dados ficam intactos")

    def tamanho(self):
        return None

    def prever(self):
        return {"items": [], "mais": 0,
                "nota": f"Só imagens paradas do {self.binario} são removidas. Volumes, containers e dados não são tocados. Confira: imagem removida precisa baixar de novo."}

    def limpar(self):
        if not DRY:
            r = subprocess.run([self.binario, "image", "prune", "-f"],
                               capture_output=True, text=True, env=ENV)
            if r.returncode != 0:
                raise RuntimeError((r.stderr or "falhou").strip()[-300:])
        return 0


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


class DownloadsIncompletosCat(Cat):
    """Arquivos de download interrompidos/parciais há mais de 24h em ~/Downloads e pastas de runners."""
    _INCOMP_RE = re.compile(r"(\.part|\.crdownload|\.download|\.aria2|\.\$\$\d+(?:\$PART)?|\.(?:tar\.gz|tar\.xz|zip)\.tmp)$", re.I)
    icon = "download"
    risco = "seguro"
    restauravel = True

    def __init__(self):
        super().__init__(
            "incompletos",
            "Downloads incompletos",
            "Downloads interrompidos há mais de 24h (~/Downloads e launchers de jogos). Movidos para a Lixeira.",
        )

    def referencia(self):
        return str(HOME)

    def _arquivos(self):
        limite = time.time() - 86400
        raizes = [(HOME / "Downloads", "Downloads")]
        for r, lbl, _lch in _game_runner_roots():
            raizes.append((r, lbl))
        vistos_dir, arqs = set(), []
        for raiz, lbl in raizes:
            if not raiz.is_dir():
                continue
            try:
                rr = str(raiz.resolve())
            except OSError:
                continue
            if rr in vistos_dir:
                continue
            vistos_dir.add(rr)
            try:
                for ent in raiz.iterdir():
                    if not ent.is_file() or ent.is_symlink():
                        continue
                    if not self._INCOMP_RE.search(ent.name):
                        continue
                    try:
                        st = ent.stat()
                    except OSError:
                        continue
                    if st.st_mtime > limite or st.st_size <= 0:
                        continue
                    arqs.append((ent, st.st_size, lbl))
            except OSError:
                continue
        return arqs

    def tamanho(self):
        return sum(sz for _p, sz, _l in self._arquivos())

    def detalhes(self):
        grupos = {}
        for p, sz, lbl in self._arquivos():
            m = re.match(r"^(.+?\.(?:tar\.gz|tar\.xz|tar\.zst|zip))\.\$\$\d+", p.name, re.I)
            chave = (str(p.parent), m.group(1) if m else p.name, lbl)
            g = grupos.setdefault(chave, {"size": 0, "n": 0})
            g["size"] += sz
            g["n"] += 1
        out = []
        for (pasta, nome, lbl), g in grupos.items():
            rot = f"{nome} ({g['n']} partes)" if g["n"] > 1 else nome
            out.append({"nome": f"{rot} · {lbl}", "size": g["size"], "caminho": pasta})
        out.sort(key=lambda x: x["size"], reverse=True)
        return out[:30]

    def previa(self, only=None):
        itens = self.detalhes()
        return {"items": [{"nome": x["nome"], "size": x["size"], "caminho": x.get("caminho", ""), "risco": "seguro"}
                          for x in itens[:20]],
                "mais": max(0, len(itens) - 20),
                "nota": "Apenas downloads parados há mais de 24h. Movidos para a Lixeira."}

    def limpar(self, only=None):
        arqs = self._arquivos()
        if DRY:
            return sum(sz for _p, sz, _l in arqs)
        movidos, total = [], 0
        self.ultimos_itens_lixeira = []
        for p, sz, _lbl in arqs:
            try:
                dest, inf, tam = mover_limpeza_para_lixeira(str(p))
                movidos.append((str(p), dest, inf, tam, "", None))
                total += int(tam)
            except (RuntimeError, OSError):
                pass
        if movidos:
            _historico_lixeira_add_muitos(movidos)
            self.ultimos_itens_lixeira = [
                {"id": _trash_id(inf), "orig": o, "trash": str(d), "size": int(t)}
                for o, d, inf, t, _s, _g in movidos
            ]
        return total


def montar_categorias():
    shaders_home = steam_shader_caches()
    cats = [
        ArquivosCat("cache", "Cache de aplicativos",
                    "~/.cache (menos miniaturas). Confira: pode incluir login/extensões de alguns apps; perfil não é limpo por padrão",
                    [HOME / ".cache"], icon="folder", excl=[HOME / ".cache/thumbnails", HOME / ".cache/spicetify"], sub_sel=True,
                    risco="confira", perfil_aware=True),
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
    if (HOME / ".bun/install/cache").is_dir():
        cats.append(ArquivosCat("bun", "Cache do Bun", "Pacotes baixados; o Bun baixa de novo se precisar",
                                [HOME / ".bun/install/cache"], icon="package", risco="confira"))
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
    cats.append(DownloadsIncompletosCat())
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
    if tem("pacman") and len(_kernels_instalados()) > 2:
        cats.append(KernelsAntigosCat())
    if tem("snapper"):
        cats.append(SnapshotsCat())
    for _bin in ("docker", "podman"):
        if tem(_bin):
            cats.append(ContainersCat(_bin))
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
        with open("/proc/mounts", encoding="utf-8", errors="replace") as fh:
            linhas = fh.read().splitlines()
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
        # modelo e tipo (SSD/HD/NVMe) a partir do sysfs, sem depender de lsblk
        modelo, tipo = "", ""
        nome = os.path.basename(os.path.realpath(dev))
        base = Path("/sys/class/block") / nome
        pai = base.parent if (base / "partition").exists() else base
        # /sys/class/block/<part> é symlink; o pai real é o disco
        try:
            real = base.resolve()
            pai = real.parent if (real / "partition").exists() else real
        except OSError:
            pai = base
        for cand in (pai / "device" / "model", base / "device" / "model"):
            try:
                modelo = cand.read_text(encoding="utf-8", errors="ignore").strip()
                if modelo:
                    break
            except OSError:
                pass
        if nome.startswith("nvme") or pai.name.startswith("nvme"):
            tipo = "NVMe"
        else:
            try:
                rot = (pai / "queue" / "rotational").read_text().strip()
                tipo = "HD" if rot == "1" else "SSD"
            except OSError:
                tipo = ""
        discos.append({"mount": mnt, "fs": fs, "dev": dev,
                       "label": "Sistema (/)" if mnt == "/" else mnt,
                       "modelo": modelo, "tipo": tipo,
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
def _nome_dep(txt):
    """Remove restrições de versão (python>=3.12, glibc<2.40) do nome do pacote."""
    return re.split(r"[<>=]", txt, 1)[0].strip()


GRUPOS_SISTEMA = frozenset({
    "base", "base-devel", "plasma", "plasma-meta", "gnome", "gnome-extra",
    "xfce4", "mate", "cinnamon", "xorg", "xorg-apps", "xorg-drivers", "cachyos",
})


def _classificar_sistema(nome, groups, prot_why):
    """Classifica se um pacote pacman pertence ao sistema operacional."""
    if prot_why == "sistema":
        return (True, "Pacote essencial do sistema")
    gset = set(groups or ())
    hit = sorted(gset & GRUPOS_SISTEMA)
    if hit:
        return (True, "Grupo do sistema (" + ", ".join(hit[:2]) + ")")
    if re.match(
        r"^(linux|systemd|plasma|kwin|sddm|gdm|lightdm|nvidia|lib32-nvidia|mesa|pipewire|"
        r"wireplumber|dbus|cachyos|grub|limine|mkinitcpio|polkit|networkmanager|wayland|"
        r"xorg|cryptsetup|lvm2|btrfs-progs|efibootmgr|amd-ucode|intel-ucode)(-|$)",
        nome,
    ):
        return (True, "Componente do sistema operacional")
    return (False, "")


def parse_pacman():
    out = run(["pacman", "-Qi"], 180)
    extras = set(ler_config().get("protegidos_extra", []))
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
        deps = d.get("Depends On", "None")
        opt = d.get("Optional For", "None")
        raw_grp = d.get("Groups", "None")
        groups = [] if raw_grp in ("None", "") else [g.strip() for g in raw_grp.split() if g.strip()]
        raw_url = d.get("URL", "").strip()
        url = raw_url if raw_url.startswith(("https://", "http://")) else ""
        pw = protecao_de(d["Name"], extras)
        eh_sis, sis_motivo = _classificar_sistema(d["Name"], groups, pw)
        pkgs.append({
            "name": d["Name"], "version": d.get("Version", ""), "desc": d.get("Description", ""),
            "size": to_bytes(tam.group(1), tam.group(2)) if tam else 0,
            "date": data,
            "reason": "explicit" if "Explicitly" in d.get("Install Reason", "") else "dep",
            "req": [] if req in ("None", "") else [_nome_dep(x) for x in req.split() if _nome_dep(x)],
            "deps": [] if deps in ("None", "") else [_nome_dep(x) for x in deps.split() if _nome_dep(x)],
            "optfor": [] if opt in ("None", "") else [_nome_dep(x) for x in opt.split() if _nome_dep(x)],
            "groups": groups, "url": url,
            "is_system": eh_sis, "system_why": sis_motivo,
            "app": False, "display": "", "icon": "", "protect_why": pw,
            "protected": bool(pw), "ids": [], "bins": [],
        })
    return pkgs


def parse_desktop_files(pastas=("/usr/share/applications", "/usr/local/share/applications")):
    """Lê os .desktop e devolve {caminho: {name, icon}} só de apps visíveis."""
    lang = (os.environ.get("LANG") or "pt_BR.UTF-8").split(".")[0]
    chaves = [f"Name[{lang}]", f"Name[{lang.split('_')[0]}]", "Name"]
    res = {}
    for pasta in pastas:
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
                            "exec": dados.get("Exec", ""),
                            "id": os.path.basename(arq)}
            except OSError:
                continue
    return res


_INTERPRETADORES = re.compile(r"^(python[\d.]*|bash|sh|zsh|fish|node|java|perl|ruby|wine|wine64)$")


def _alvo_do_exec(ex):
    """(arquivo do programa ou None, via_interpretador, argumentos) a partir de Exec=."""
    try:
        partes = shlex.split(ex)
    except ValueError:
        partes = ex.split()
    while partes and (os.path.basename(partes[0]) == "env" or partes[0].startswith("-")
                      or re.match(r"^[A-Za-z_]\w*=", partes[0])):
        partes.pop(0)
    if not partes:
        return None, False, []
    cmd, args = os.path.expanduser(partes[0]), partes[1:]
    busca = os.environ.get("PATH", os.defpath) + os.pathsep + str(HOME / ".local/bin")
    exe = cmd if os.path.isabs(cmd) else shutil.which(cmd, path=busca)
    if _INTERPRETADORES.match(os.path.basename(cmd)):
        script = next((a for a in args if os.path.isabs(a) and os.path.isfile(a)), None)
        return script, True, args
    return (exe if exe and os.path.isfile(exe) else None), False, args


def _tamanho_manual(alvo):
    """Pasta própria do programa, quando reconhecível; senão, só o arquivo."""
    real = os.path.realpath(alvo)
    for base in ("/opt", HOME / ".local/opt", HOME / ".local/share", HOME / "Applications"):
        base = os.path.realpath(str(base))
        if not real.startswith(base + os.sep):
            continue
        partes = os.path.relpath(real, base).split(os.sep)
        if len(partes) > 1 and partes[0] not in ("applications", "Steam", "flatpak", "Trash"):
            return tamanho_dir(os.path.join(base, partes[0]))
    try:
        return os.stat(real).st_blocks * 512
    except OSError:
        return 0


def parse_manual():
    """Atalhos da conta do usuário que não vêm do pacman nem do Flatpak. Somente leitura."""
    do_sistema = set()
    for pasta in ("/usr/share/applications", "/usr/local/share/applications",
                  "/var/lib/flatpak/exports/share/applications",
                  str(HOME / ".local/share/flatpak/exports/share/applications")):
        do_sistema.update(os.path.basename(a) for a in glob.glob(pasta + "/*.desktop"))
    itens, contados = [], set()
    atalhos = parse_desktop_files((str(HOME / ".local/share/applications"),))
    for arq, d in sorted(atalhos.items()):
        if d["id"] in do_sistema:  # cópia personalizada de um atalho já existente
            continue
        ex = d["exec"]
        alvo, interpretado, args = _alvo_do_exec(ex)
        # web apps, jogos abertos por outro programa e apps Flatpak
        if any(a.startswith(("--app-id=", "--app=", "steam://", "lutris:", "heroic://")) for a in args) \
                or d["bin"] in ("", "steam", "xdg-open") or re.search(r"(^|[\s/])flatpak\s+run\b", ex):
            continue
        real = os.path.realpath(alvo) if alvo else ""
        if real and not interpretado:
            if real.startswith(("/usr/bin/", "/usr/lib/", "/usr/share/", "/bin/")):
                continue
            if real.startswith(("/opt/", "/usr/local/")) and tem("pacman") \
                    and " is owned by " in run(["pacman", "-Qo", real], 30):
                continue
        tam = 0
        if real and real not in contados:
            contados.add(real)
            tam = _tamanho_manual(real)
        itens.append({"id": d["id"], "name": d["name"], "icon": d["icon"], "bin": d["bin"],
                      "path": alvo or "", "shortcut": arq, "size": tam,
                      "protected": _app_protegido("manual", d["id"]),
                      "protect_why": "voce" if _app_protegido("manual", d["id"]) else ""})
    return itens + _appimages_soltos(contados)


def _appimages_soltos(conhecidos):
    """AppImages sem atalho no menu, nas pastas onde costumam ficar."""
    achados = []
    for pasta in ("", "Applications", "AppImages", "Downloads", ".local/bin", ".local/opt"):
        base = HOME / pasta
        padroes = ["*"] + (["*/*"] if pasta in ("Applications", ".local/opt") else [])
        for padrao in padroes:
            for arq in sorted(base.glob(padrao)):
                if arq.suffix.lower() != ".appimage" or arq.is_symlink() or not arq.is_file():
                    continue
                real = os.path.realpath(arq)
                if real in conhecidos:
                    continue
                conhecidos.add(real)
                achados.append({"id": "arquivo:" + str(arq), "name": arq.stem, "icon": "", "bin": arq.name,
                                "path": str(arq), "shortcut": "", "size": _tamanho_manual(str(arq)),
                                "protected": _app_protegido("manual", "arquivo:" + str(arq)),
                                "protect_why": "voce" if _app_protegido("manual", "arquivo:" + str(arq)) else ""})
    return achados


def _processos_do_programa(caminhos):
    """PIDs cujo executável, argumento ou AppImage é um dos caminhos."""
    alvos = {os.path.realpath(c) for c in caminhos if c}
    pids = []
    for proc in Path("/proc").iterdir():
        if not proc.name.isdigit() or int(proc.name) == os.getpid():
            continue
        usados = []
        try:
            usados.append(os.readlink(proc / "exe"))
        except OSError:
            pass
        try:
            usados += (proc / "cmdline").read_bytes().decode("utf-8", "replace").split("\0")[:4]
            for var in (proc / "environ").read_bytes().split(b"\0"):
                if var.startswith(b"APPIMAGE="):
                    usados.append(os.fsdecode(var[9:]))
        except OSError:
            pass
        for u in usados:
            if u.startswith("/"):
                real = os.path.realpath(u)
                if any(real == a or real.startswith(a + os.sep) for a in alvos):
                    pids.append(int(proc.name))
                    break
    return pids


def _info_processos(pids):
    """Nome e onde cada processo parece estar (bandeja/segundo plano), p/ o aviso."""
    infos = []
    for pid in pids:
        nome, onde = "", "em execução"
        try:
            nome = (Path("/proc") / str(pid) / "comm").read_text().strip()
            args = (Path("/proc") / str(pid) / "cmdline").read_bytes().decode(
                "utf-8", "replace").split("\0")
            junto = " ".join(args).lower()
            if any(x in junto for x in ("--tray", "tray", "--background", "minimi")):
                onde = "bandeja do sistema"
            elif os.getppid() != pid:
                try:
                    ppid = int((Path("/proc") / str(pid) / "stat").read_text().rsplit(") ", 1)[1].split()[1])
                    if ppid == 1:
                        onde = "segundo plano"
                except (OSError, ValueError, IndexError):
                    pass
        except OSError:
            pass
        infos.append({"pid": pid, "nome": nome or "processo", "onde": onde})
    return infos

def _dentro_da_home(caminho):
    return os.path.abspath(caminho).startswith(os.path.abspath(str(HOME)) + os.sep)


def _pasta_propria(real):
    """Pasta que só pertence a este programa (~/.local/opt/X, ~/Applications/X, ~/.local/share/X)."""
    for base in (".local/opt", "Applications", ".local/share"):
        base = os.path.realpath(str(HOME / base))
        if real.startswith(base + os.sep):
            partes = os.path.relpath(real, base).split(os.sep)
            if len(partes) > 1 and partes[0] not in ("applications", "Steam", "flatpak", "Trash", "bin",
                                                     "icons", "AppImages", "linux-clean-space"):
                return os.path.join(base, partes[0])
    return None


def _eh_script(caminho):
    try:
        with open(caminho, "rb") as f:
            return f.read(2) == b"#!"
    except OSError:
        return True


def pre_remover_manual(ident):
    """Lista exata do que iria para a lixeira. Nada é alterado aqui."""
    if _app_protegido("manual", ident):
        return {"ok": False, "error": "Este aplicativo está na sua lista de proteção."}
    apps = parse_manual()
    app = next((m for m in apps if m["id"] == ident), None)
    if not app:
        return {"ok": False, "error": "Aplicativo desconhecido."}
    alvo = app["path"]
    real = os.path.realpath(alvo) if alvo else ""
    nomes_proprios = {str(app["bin"]).lower(), app["name"].lower(), ident.lower()}
    if any("linux-clean-space" in n or "linux clean space" in n for n in nomes_proprios):
        return {"ok": False, "error": "O Linux Clean Space não remove a si mesmo."}
    if not alvo and app["shortcut"]:
        return {"ok": False, "error": "Não encontrei o programa deste atalho. Confira o atalho antes de apagar.",
                "pasta": os.path.dirname(app["shortcut"])}
    if not _dentro_da_home(alvo) or not _dentro_da_home(real):
        return {"ok": False, "error": "O programa fica fora da sua pasta pessoal. Remova manualmente.",
                "pasta": os.path.dirname(alvo)}
    if not os.path.lexists(alvo):
        return {"ok": False, "error": "Não encontrei o programa deste atalho. Confira o atalho antes de apagar.",
                "pasta": os.path.dirname(alvo)}
    eh_script = _eh_script(real)
    eh_link = os.path.islink(alvo)

    itens, vistos = [], set()

    def add(caminho, papel, marcado=True):
        caminho = os.path.abspath(caminho)
        if caminho in vistos or not os.path.lexists(caminho) or not _dentro_da_home(caminho):
            return
        if any(caminho.startswith(i["path"] + os.sep) for i in itens):
            return
        for i in itens:
            try:
                if os.path.samefile(caminho, i["path"]):
                    return
            except OSError:
                pass
        vistos.add(caminho)
        tam = tamanho_dir(caminho) if os.path.isdir(caminho) and not os.path.islink(caminho) \
            else os.lstat(caminho).st_blocks * 512
        itens.append({"path": caminho, "name": os.path.basename(caminho), "papel": papel, "size": tam, "marcado": marcado, "opcional": not marcado})

    pasta = None if eh_script else _pasta_propria(real)
    raiz = pasta or real
    atalhos = []
    for origem, papel in ((".local/share/applications", "Atalho do menu"),
                          (".config/autostart", "Inicia junto com o sistema")):
        for arq in sorted((HOME / origem).glob("*.desktop")):
            for d in parse_desktop_files_brutos(arq):
                outro = _alvo_do_exec(d)[0]
                if outro and (os.path.realpath(outro) == real
                              or (not eh_script and os.path.realpath(outro).startswith(raiz + os.sep))):
                    atalhos.append((str(arq), papel))
    if eh_script:
        proprios = {os.path.abspath(app["shortcut"])} if app["shortcut"] else set()
        compartilhados = [a for a, _ in atalhos
                          if os.path.abspath(a) not in proprios
                          and os.path.basename(a) != ident]
        if compartilhados:
            nomes = ", ".join(_nome_do_desktop(a) for a in compartilhados)
            return {"ok": False,
                    "error": f"Este script também é usado por outro atalho ({nomes}). "
                             "Remova esse atalho primeiro ou remova manualmente, "
                             "para não quebrar o outro programa.",
                    "pasta": os.path.dirname(alvo)}
    if eh_script and eh_link:
        add(alvo, "Link do programa")
    elif eh_script:
        add(real, "Script do programa")
        add(alvo, "Comando")
    else:
        add(pasta or real, "Pasta do programa" if pasta else "Programa")
        add(alvo, "Comando")
    for arq, papel in atalhos:
        add(arq, papel)
    if app["shortcut"]:
        add(app["shortcut"], "Atalho do menu")
    base_nomes = set()
    for x in (str(app["bin"]), app["name"], ident[:-8] if ident.endswith(".desktop") else app["name"]):
        x = x.lower()
        base_nomes |= {x, x.replace(" ", "-"), x.replace(" ", "")}
    for rotulo, base in (("Configurações", ".config"), ("Cache", ".cache"), ("Dados", ".local/share")):
        try:
            existentes = os.listdir(HOME / base)
        except OSError:
            continue
        for n in existentes:
            if len(n) >= 4 and n.lower() in base_nomes and n not in ("applications", "autostart", "icons"):
                add(HOME / base / n, rotulo, marcado=False)
    avisos = []
    if eh_script and eh_link:
        avisos.append("O comando é um link para um script: só o link e o atalho acima vão para a "
                      "Lixeira; o script apontado por ele fica onde está.")
    elif eh_script:
        avisos.append("Este programa é um script: só o script e o atalho acima vão para a Lixeira. "
                      "Outros arquivos dele podem ficar no computador.")
        try:
            if os.stat(real).st_nlink > 1:
                avisos.append("Este script tem outro nome no disco (link físico); esse outro nome fica.")
        except OSError:
            pass
    if any(real in _ler_texto(u) or alvo in _ler_texto(u) for u in (HOME / ".config/systemd/user").glob("*.service")):
        avisos.append("Há um serviço do systemd apontando para este programa; ele não será alterado.")
    pids = _processos_do_programa([raiz, alvo])
    if pids:
        return {"ok": False, "aberto": True, "processos": _info_processos(pids),
                "error": "O programa está aberto."}
    return {"ok": True, "items": itens, "avisos": avisos, "script": eh_script,
            "size": sum(i["size"] for i in itens if i["marcado"])}


def _ler_texto(arq):
    try:
        return Path(arq).read_text(encoding="utf-8", errors="ignore")[:20000]
    except OSError:
        return ""


def _nome_do_desktop(arq):
    for ln in _ler_texto(arq).splitlines():
        if ln.startswith("Name="):
            return ln[5:].strip() or os.path.basename(arq)
    return os.path.basename(arq)


def parse_desktop_files_brutos(arq):
    """Linhas Exec= de um .desktop, inclusive os ocultos."""
    return [ln[5:].strip() for ln in _ler_texto(arq).splitlines() if ln.startswith("Exec=")][:1]


def _vivo(pid):
    try:
        estado = (Path("/proc") / str(pid) / "stat").read_text().rsplit(") ", 1)[1].split()[0]
        return estado != "Z"
    except (OSError, IndexError):
        return False

def fechar_manual(ident, forcar=False, espera=5.0):
    """Fecha o programa manual aberto (SIGTERM; SIGKILL só se forcar=True).

    Só mexe em processos do próprio usuário que casam com o programa da
    prévia. Não remove nada: quem chama volta para a prévia depois.
    """
    app = next((m for m in parse_manual() if m["id"] == ident), None)
    if not app:
        return {"ok": False, "error": "Aplicativo desconhecido."}
    nomes = {str(app["bin"]).lower(), app["name"].lower(), ident.lower()}
    if any("linux-clean-space" in n or "linux clean space" in n for n in nomes):
        return {"ok": False, "error": "O Linux Clean Space não fecha a si mesmo."}
    alvo = app["path"]
    real = os.path.realpath(alvo) if alvo else ""
    if not alvo or not _dentro_da_home(alvo) or not _dentro_da_home(real):
        return {"ok": False, "error": "O programa fica fora da sua pasta pessoal."}
    raiz = real if _eh_script(real) else (_pasta_propria(real) or real)
    pids = []
    for pid in _processos_do_programa([raiz, alvo]):
        if pid <= 1 or pid in (os.getpid(), os.getppid()):
            continue
        try:
            dono = (Path("/proc") / str(pid)).stat().st_uid
        except OSError:
            continue
        if dono == UID:
            pids.append(pid)
    if not pids:
        return {"ok": True, "fechados": 0}
    if DRY:
        return {"ok": True, "fechados": 0, "dry": True}
    for pid in pids:
        try:
            os.kill(pid, signal.SIGKILL if forcar else signal.SIGTERM)
        except OSError:
            pass
    limite = time.time() + max(0.1, espera)
    vivos = [pid for pid in pids if _vivo(pid)]
    while vivos and time.time() < limite:
        time.sleep(0.1)
        vivos = [pid for pid in pids if _vivo(pid)]
    if vivos:
        return {"ok": False, "aberto": True, "travado": not forcar,
                "processos": _info_processos(vivos),
                "error": "Ele não fechou sozinho." if not forcar
                         else "Não consegui fechar o programa."}
    return {"ok": True, "fechados": len(pids)}

def abrir_pasta_manual(ident):
    """Abre no gerenciador de arquivos a pasta do programa manual.

    O caminho vem da varredura (parse_manual), nunca de texto livre do
    cliente: o cliente só manda o id do aplicativo listado.
    """
    app = next((m for m in parse_manual() if m["id"] == ident), None)
    if not app:
        return {"ok": False, "error": "Aplicativo desconhecido."}
    alvo = app["path"] or app["shortcut"]
    pasta = os.path.dirname(alvo) if alvo else ""
    if not pasta or not os.path.isdir(pasta):
        return {"ok": False, "error": "Não encontrei a pasta deste programa."}
    if DRY:
        return {"ok": True, "dry": True, "pasta": pasta}
    if not tem("xdg-open"):
        return {"ok": False, "error": "xdg-open não encontrado"}
    subprocess.Popen(["xdg-open", pasta], stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL)
    return {"ok": True, "pasta": pasta}



def _lancar_programa(cmd):
    """Abre um programa sem shell, solto do Clean Space. Dry-run não abre."""
    if DRY:
        return {"ok": True, "dry": True}
    try:
        subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         stdin=subprocess.DEVNULL, start_new_session=True)
    except OSError as e:
        return {"ok": False, "error": f"Não foi possível abrir o programa: {e}"}
    return {"ok": True}


def abrir_app(kind, ident, inst=""):
    """Abre/lança um aplicativo da lista, conforme a origem.

    O cliente só manda kind/id de um item listado; o comando é montado aqui
    a partir da varredura (nunca de texto livre), sem shell.
    """
    ident = str(ident or "")
    if kind == "manual":
        app = next((m for m in parse_manual() if m["id"] == ident), None)
        if not app:
            return {"ok": False, "error": "Aplicativo desconhecido."}
        atalho = app.get("shortcut") or ""
        if atalho and os.path.isfile(atalho):
            if tem("gio"):
                return _lancar_programa(["gio", "launch", atalho])
            if tem("gtk-launch") and re.fullmatch(r"[A-Za-z0-9._-]+\.desktop", ident):
                return _lancar_programa(["gtk-launch", ident[:-len(".desktop")]])
            return {"ok": False, "error": "Não encontrei como abrir este atalho."}
        alvo = app.get("path") or ""
        if alvo and os.path.isfile(alvo):
            if not os.access(alvo, os.X_OK):
                return {"ok": False,
                        "error": "O arquivo do programa não está marcado como executável."}
            return _lancar_programa([alvo])
        return {"ok": False, "error": "Não encontrei o programa deste item."}
    if kind == "pacman":
        dados = coletar_apps()
        pkg = next((x for x in dados["pacman"]
                    if x["name"] == ident and x.get("app")), None)
        if not pkg:
            return {"ok": False, "error": "Aplicativo desconhecido."}
        ids = [i for i in pkg.get("ids") or []
               if re.fullmatch(r"[A-Za-z0-9._-]+\.desktop", i)]
        if not ids:
            return {"ok": False, "error": "Este pacote não tem atalho de aplicativo."}
        if tem("gtk-launch"):
            return _lancar_programa(["gtk-launch", ids[0][:-len(".desktop")]])
        if tem("gio"):
            for pasta in ("/usr/share/applications", "/usr/local/share/applications"):
                arq = os.path.join(pasta, ids[0])
                if os.path.isfile(arq):
                    return _lancar_programa(["gio", "launch", arq])
        return {"ok": False, "error": "Não encontrei como abrir este aplicativo."}
    if kind == "flatpak":
        if not re.fullmatch(r"[A-Za-z0-9._-]+", ident):
            return {"ok": False, "error": "Aplicativo desconhecido."}
        dados = coletar_apps()
        app = next((x for x in dados["flatpak"] if x["id"] == ident
                    and x.get("kind") == "app"
                    and (not inst or x.get("inst") == inst)), None)
        if not app:
            return {"ok": False, "error": "Aplicativo desconhecido."}
        if not tem("flatpak"):
            return {"ok": False, "error": "flatpak não encontrado"}
        cmd = ["flatpak", "run"]
        if app.get("inst") in ("user", "system"):
            cmd.append("--" + app["inst"])
        cmd.append(ident)
        return _lancar_programa(cmd)
    return {"ok": False, "error": "Aplicativo desconhecido."}

def remover_manual(ident, extras=()):
    """Manda para a lixeira o que a prévia listou; opcionais só se pedidos."""
    pre = pre_remover_manual(ident)
    if not pre["ok"]:
        raise RuntimeError(pre["error"])
    escolhidos = [i for i in pre["items"] if i["marcado"] or i["path"] in set(extras or ())]
    if DRY:
        return sum(i["size"] for i in escolhidos)
    movidos, erro = [], None
    remover_manual.ultimos_itens = []
    for i in escolhidos:  # programa primeiro: se falhar, o atalho continua no menu
        try:
            dest, inf, tam = mover_limpeza_para_lixeira(i["path"])
            movidos.append((i["path"], dest, inf, tam, "", None))
        except (RuntimeError, OSError) as e:
            erro = f"{i['path']}: {e}"
            break
    if movidos:
        _historico_lixeira_add_muitos(movidos)
    remover_manual.ultimos_itens = [
        {"id": _trash_id(inf), "orig": str(o), "trash": str(d), "size": int(t)}
        for o, d, inf, t, _scope, _gid in movidos]
    APPS_CACHE["data"] = None
    if erro:
        raise RuntimeError(f"Parei em {erro}. O que já foi movido pode ser restaurado na Lixeira.")
    return sum(m[3] for m in movidos)


def parse_flatpak():
    """Lista apps e runtimes, preservando ramo/arquitetura e referências de uso.

    Runtimes de ramos diferentes não são versões duplicadas: um app pode depender
    legitimamente de 25.08 enquanto outro usa 26.08.
    """
    itens = []
    for tipo, flag in (("app", "--app"), ("runtime", "--runtime")):
        extra = "runtime" if tipo == "app" else "ref"
        cols = f"application,name,version,installation,size,branch,arch,{extra}"
        out = run(["flatpak", "list", flag, f"--columns={cols}"], 60)
        for ln in out.splitlines():
            p = ln.split("\t")
            if len(p) < 8 or p[0].strip() in ("Application ID", "") or " " in p[0].strip():
                continue
            m = re.match(r"\s*([\d.,]+)\s*(bytes|B|kB|KB|MB|GB|TB)", p[4])
            mult = {"bytes": 1, "B": 1, "kB": 1e3, "KB": 1e3, "MB": 1e6, "GB": 1e9, "TB": 1e12}
            tam = int(float(m.group(1).replace(",", ".")) * mult[m.group(2)]) if m else 0
            item = {"id": p[0].strip(), "name": p[1].strip() or p[0].strip(), "version": p[2].strip(),
                    "inst": p[3].strip(), "size": tam, "kind": tipo, "branch": p[5].strip(),
                    "arch": p[6].strip(), "runtime": "", "ref": ""}
            if tipo == "app":
                item["protected"] = _app_protegido("flatpak", item["id"])
                item["protect_why"] = "voce" if item["protected"] else ""
                item["runtime"] = p[7].strip()
                d_path = HOME / ".var/app" / item["id"]
                item["data_size"] = tamanho_dir(d_path) if d_path.is_dir() else 0
                item["url"] = f"https://flathub.org/apps/{item['id']}"
            else:
                ref = p[7].strip() or f"{item['id']}/{item['arch']}/{item['branch']}"
                item["ref"] = ref if ref.startswith("runtime/") else "runtime/" + ref
                item["used_by"] = []
                item["extension_of"] = []
                item["data_size"] = 0
                item["url"] = ""
            itens.append(item)

    # Relaciona cada runtime base aos apps que o declaram. As extensões são
    # lidas pelo Flatpak (fonte autoritativa), sem tentar adivinhar pelo nome.
    runtimes = {r["ref"]: r for r in itens if r["kind"] == "runtime" and r.get("ref")}
    runtime_roots = {}
    for app in (x for x in itens if x["kind"] == "app" and x.get("runtime")):
        ref = app["runtime"]
        ref = ref if ref.startswith("runtime/") else "runtime/" + ref
        runtime_roots.setdefault(ref, []).append(app["name"])
        if ref in runtimes:
            runtimes[ref]["used_by"].append(app["name"])

    for ref, app_names in runtime_roots.items():
        info = run(["flatpak", "info", "--show-extensions", ref], 30)
        for ext_ref in re.findall(r"(runtime/[A-Za-z0-9._+-]+/[A-Za-z0-9._+-]+/[A-Za-z0-9._+-]+)", info):
            if ext_ref == ref:
                continue
            ext = runtimes.get(ext_ref)
            if ext:
                for app_name in app_names:
                    if app_name not in ext["used_by"]:
                        ext["used_by"].append(app_name)
                parent = ref.split("/", 2)[1]
                if parent not in ext["extension_of"]:
                    ext["extension_of"].append(parent)
    return itens


APPS_CACHE = {"data": None}
APPS_LOCK = threading.Lock()


def _grafo_dependencias(pkgs):
    """Marca, para cada pacote, quais aplicativos instalados dependem dele.

    A dependência é transitiva: se o app A depende de B e B depende de C, C
    também é usado por A. Isso permite dizer que um pacote (python, ffmpeg...)
    está em uso quando o aplicativo que o utiliza está aberto.
    """
    por_nome = {p["name"]: p for p in pkgs}
    dep_map = {p["name"]: [d for d in p.get("deps", []) if d in por_nome] for p in pkgs}
    usa = {}
    for p in pkgs:
        if not p.get("app"):
            continue
        vistos, fila = set(), list(dep_map.get(p["name"], []))
        while fila:
            n = fila.pop()
            if n in vistos:
                continue
            vistos.add(n)
            fila.extend(dep_map.get(n, []))
        for n in vistos:
            usa.setdefault(n, set()).add(p["name"])
    for p in pkgs:
        apps = sorted(usa.get(p["name"], []))
        p["apps_usando"] = apps
        p["nvia"] = len(apps)
        p["orfao"] = False
    # Dependência inútil = instalada só como dependência, não é app, ninguém a usa de forma
    # opcional e TODOS os pacotes que a exigem também são inúteis (cadeia inteira, ponto fixo).
    inuteis = {p["name"] for p in pkgs if not p["app"] and p["reason"] == "dep" and not p.get("protected")
               and not p.get("optfor") and not p["apps_usando"]}
    req = {p["name"]: p["req"] for p in pkgs}
    mudou = True
    while mudou:
        mudou = False
        for n in list(inuteis):
            if any(r not in inuteis for r in req.get(n, [])):
                inuteis.discard(n)
                mudou = True
    for p in pkgs:
        p["orfao"] = p["name"] in inuteis
    # Segunda camada: pacotes que só sobrevivem por serem "opcionais" de outro (pacman -Qdtt).
    # Ninguém exige, nenhum app instalado os usa de verdade, mas o dono pode querer o recurso extra.
    # Por isso ficam separados e nunca entram no botão "Remover todas".
    cand = {p["name"] for p in pkgs if not p["app"] and p["reason"] == "dep" and not p.get("protected")
            and not p["apps_usando"] and p["name"] not in inuteis}
    mudou = True
    while mudou:
        mudou = False
        for n in list(cand):
            if any(r not in inuteis and r not in cand for r in req.get(n, [])):
                cand.discard(n)
                mudou = True
    for p in pkgs:
        p["opcional_sem_uso"] = p["name"] in cand
    return pkgs


def _consultar_orfaos_pacman(opcionais=False):
    """Consulta o próprio pacman como segunda fonte independente, sem alterar o sistema.

    -Qdtq: dependências que não são exigidas por nenhum pacote.
    -Qdttq: inclui também dependências opcionais (por isso exige revisão).
    Retorna None quando a consulta falha, para nunca confundir erro com lista vazia.
    """
    if not tem("pacman"):
        return None
    cmd = ["pacman", "-Qdttq" if opcionais else "-Qdtq"]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=45, env=ENV)
    except (OSError, subprocess.TimeoutExpired):
        return None
    # pacman retorna 1 quando a consulta não encontra nenhum pacote; sem
    # stdout/stderr isso é um resultado vazio válido, não uma falha de auditoria.
    if r.returncode != 0 and not (r.returncode == 1 and not r.stdout.strip() and not r.stderr.strip()):
        return None
    return {ln.strip() for ln in r.stdout.splitlines()
            if re.fullmatch(r"[A-Za-z0-9@._+-]+", ln.strip())}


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
            _grafo_dependencias(pkgs)
            # Confirma candidatos por duas fontes independentes: grafo local e pacman.
            # Divergências ficam em revisão; nunca viram remoção automática.
            grafo_orfaos = {p["name"] for p in pkgs if p.get("orfao")}
            grafo_opcionais = {p["name"] for p in pkgs if p.get("opcional_sem_uso")}
            nativos_orfaos = _consultar_orfaos_pacman(False)
            nativos_opcionais = _consultar_orfaos_pacman(True)
            if nativos_orfaos is not None:
                nativos_opcionais_only = ((nativos_opcionais or set()) - nativos_orfaos
                                           if nativos_opcionais is not None else set())
                diverg_orfaos = grafo_orfaos ^ nativos_orfaos
                diverg_opcionais = (grafo_opcionais ^ nativos_opcionais_only
                                     if nativos_opcionais is not None else set(grafo_opcionais))
                for p in pkgs:
                    nome = p["name"]
                    p["orfao_grafo"] = nome in grafo_orfaos
                    p["orfao"] = nome in grafo_orfaos and nome in nativos_orfaos
                    p["orfao_revisao"] = nome in diverg_orfaos
                    p["opcional_grafo"] = nome in grafo_opcionais
                    p["opcional_pacman"] = nome in nativos_opcionais_only
                    p["opcional_sem_uso"] = nome in grafo_opcionais and nome in nativos_opcionais_only
                    p["opcional_revisao"] = nome in diverg_opcionais
                auditoria = {
                    "completa": nativos_opcionais is not None,
                    "grafo_orfaos": len(grafo_orfaos),
                    "pacman_orfaos": len(nativos_orfaos),
                    "confirmados": len(grafo_orfaos & nativos_orfaos),
                    "revisao": len(diverg_orfaos) + len(diverg_opcionais),
                    "opcionais_grafo": len(grafo_opcionais),
                    "opcionais_pacman": len(nativos_opcionais_only),
                    "fontes": ["grafo de dependências", "pacman -Qdtq", "pacman -Qdttq"],
                }
            else:
                auditoria = {
                    "completa": False, "grafo_orfaos": len(grafo_orfaos),
                    "pacman_orfaos": None, "confirmados": 0, "revisao": len(grafo_orfaos) + len(grafo_opcionais),
                    "opcionais_grafo": len(grafo_opcionais), "opcionais_pacman": None,
                    "fontes": ["grafo de dependências"],
                }
                for p in pkgs:
                    p["orfao_grafo"] = bool(p.get("orfao"))
                    p["orfao"] = False
                    p["orfao_revisao"] = bool(p.get("orfao_grafo"))
                    p["opcional_grafo"] = bool(p.get("opcional_sem_uso"))
                    p["opcional_sem_uso"] = False
                    p["opcional_pacman"] = False
                    p["opcional_revisao"] = bool(p.get("opcional_grafo"))
        else:
            auditoria = {"completa": False, "grafo_orfaos": 0, "pacman_orfaos": None,
                         "confirmados": 0, "revisao": 0, "opcionais_grafo": 0,
                         "opcionais_pacman": None, "fontes": []}
        flat = parse_flatpak() if tem("flatpak") else []
        manual = parse_manual()
        game_runners = parse_game_runners()
        apps = [p for p in pkgs if p.get("app")]
        deps = [p for p in pkgs if not p.get("app")]
        data = {"pacman": pkgs, "flatpak": flat, "manual": manual, "game_runners": game_runners, "auditoria": auditoria,
                "home": str(HOME),
                "pacman_total": sum(p["size"] for p in pkgs),
                "flatpak_total": sum(f["size"] for f in flat),
                "apps_count": len(apps), "apps_total": sum(p["size"] for p in apps),
                "deps_count": len(deps), "deps_total": sum(p["size"] for p in deps),
                "orfaos_count": sum(1 for p in pkgs if p.get("orfao")),
                "orfaos_total": sum(p["size"] for p in pkgs if p.get("orfao")),
                "opcionais_count": sum(1 for p in pkgs if p.get("opcional_sem_uso")),
                "opcionais_total": sum(p["size"] for p in pkgs if p.get("opcional_sem_uso")),
                "protegidos_count": sum(1 for p in pkgs if p.get("protected"))}
        APPS_CACHE["data"] = data
        return data


def _game_runner_roots():
    return [
        (HOME / ".local/share/Steam/compatibilitytools.d", "Steam", "steam"),
        (HOME / ".steam/root/compatibilitytools.d", "Steam", "steam"),
        (HOME / ".var/app/com.valvesoftware.Steam/.local/share/Steam/compatibilitytools.d", "Steam (Flatpak)", "steam"),
        (HOME / ".local/share/bottles/runners", "Bottles", "bottles"),
        (HOME / ".var/app/com.usebottles.bottles/data/bottles/runners", "Bottles (Flatpak)", "bottles"),
        (HOME / ".config/heroic/tools/proton", "Heroic", "heroic"),
        (HOME / ".config/heroic/tools/wine", "Heroic", "heroic"),
        (HOME / ".var/app/com.heroicgameslauncher.hgl/config/heroic/tools/proton", "Heroic (Flatpak)", "heroic"),
        (HOME / ".var/app/com.heroicgameslauncher.hgl/config/heroic/tools/wine", "Heroic (Flatpak)", "heroic"),
        (HOME / ".local/share/lutris/runners/wine", "Lutris", "lutris"),
        (HOME / ".var/app/net.lutris.Lutris/data/lutris/runners/wine", "Lutris (Flatpak)", "lutris"),
    ]


def _steam_app_names():
    """Mapa appid -> nome real do jogo a partir dos appmanifest_*.acf da Steam."""
    nomes = {}
    for lib in steam_bibliotecas():
        sa = Path(lib) / "steamapps"
        if not sa.is_dir():
            continue
        try:
            for acf in sa.glob("appmanifest_*.acf"):
                try:
                    txt = acf.read_text(encoding="utf-8", errors="ignore")
                except OSError:
                    continue
                m_id = re.search(r'"appid"\s+"(\d+)"', txt)
                m_nm = re.search(r'"name"\s+"([^"]+)"', txt)
                if m_id and m_nm:
                    nomes[m_id.group(1)] = m_nm.group(1)
        except OSError:
            continue
    return nomes


def _steam_compat_usage():
    """Lê CompatToolMapping do config.vdf da Steam (nativo e Flatpak)."""
    uso = {}
    nomes = _steam_app_names()
    for vdf in (HOME / ".local/share/Steam/config/config.vdf",
                HOME / ".var/app/com.valvesoftware.Steam/.local/share/Steam/config/config.vdf"):
        if not vdf.is_file():
            continue
        try:
            txt = vdf.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        pos = txt.find('"CompatToolMapping"')
        if pos < 0:
            continue
        sub = txt[pos:pos + 250000]
        # Cada entrada tem "appid" { "name" "GE-Proton..." ... }
        for m in re.finditer(r'"(\d+)"\s*\{([^{}]*)\}', sub):
            appid, bloco = m.group(1), m.group(2)
            mn = re.search(r'"name"\s+"([^"]+)"', bloco)
            if not mn:
                continue
            tool = mn.group(1).strip()
            if not tool:
                continue
            rot = "Padrão da Steam" if appid == "0" else nomes.get(appid, f"Jogo Steam #{appid}")
            uso.setdefault(tool.lower(), [])
            if rot not in uso[tool.lower()]:
                uso[tool.lower()].append(rot)
    return uso


def _bottles_runner_usage():
    """Lê bottle.yml das garrafas do Bottles (nativo e Flatpak)."""
    uso = {}
    total_garrafas = 0
    for base in (HOME / ".local/share/bottles/bottles",
                 HOME / ".var/app/com.usebottles.bottles/data/bottles/bottles"):
        if not base.is_dir():
            continue
        try:
            for d in base.iterdir():
                yml = d / "bottle.yml"
                if not d.is_dir() or not yml.is_file():
                    continue
                total_garrafas += 1
                try:
                    txt = yml.read_text(encoding="utf-8", errors="ignore")
                except OSError:
                    continue
                m = re.search(r"^Runner:\s*(.+)$", txt, re.M)
                if m:
                    rn = m.group(1).strip().strip("'\"")
                    if rn:
                        uso.setdefault(rn.lower(), []).append(d.name)
        except OSError:
            continue
    return uso, total_garrafas


def _heroic_runner_usage():
    """Lê config.json e GamesConfig/*.json do Heroic (nativo e Flatpak)."""
    uso = {}
    for base in (HOME / ".config/heroic",
                 HOME / ".var/app/com.heroicgameslauncher.hgl/config/heroic"):
        if not base.is_dir():
            continue
        arquivos = [(base / "config.json", "Padrão do Heroic")]
        gdir = base / "GamesConfig"
        if gdir.is_dir():
            try:
                for jf in gdir.glob("*.json"):
                    arquivos.append((jf, f"Heroic ({jf.stem})"))
            except OSError:
                pass
        for arq, rot in arquivos:
            if not arq.is_file():
                continue
            try:
                raw = arq.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            for m in re.finditer(r'"(?:name|bin)"\s*:\s*"([^"]+)"', raw):
                val = m.group(1).strip()
                if not val:
                    continue
                # Extrai nome da pasta se for caminho (/.../tools/proton/<nome>/...)
                pm = re.search(r"/tools/(?:proton|wine)/([^/]+)", val)
                chave = (pm.group(1) if pm else val).lower()
                uso.setdefault(chave, [])
                if rot not in uso[chave]:
                    uso[chave].append(rot)
    return uso


def _lutris_runner_usage():
    """Lê ~/.config/lutris/games/*.yml (nativo e Flatpak)."""
    uso = {}
    for gdir in (HOME / ".config/lutris/games",
                 HOME / ".var/app/net.lutris.Lutris/config/lutris/games"):
        if not gdir.is_dir():
            continue
        try:
            for yf in gdir.glob("*.yml"):
                try:
                    txt = yf.read_text(encoding="utf-8", errors="ignore")
                except OSError:
                    continue
                m = re.search(r"^\s*version:\s*(.+)$", txt, re.M)
                if m:
                    rn = m.group(1).strip().strip("'\"")
                    if rn:
                        uso.setdefault(rn.lower(), []).append(yf.stem)
        except OSError:
            continue
    return uso


def _runner_version_key(nome: str):
    """Extrai (família_normalizada, tupla_versao) para detectar versões antigas do mesmo Proton/runner."""
    low = re.sub(r"-x86_64$", "", nome.lower()).strip()
    m = re.match(r"^([a-z][a-z0-9._-]*?)[-_]?(\d+(?:[.-]\d+)*)$", low)
    if not m:
        return (None, ())
    fam = re.sub(r"[-_.]+$", "", m.group(1))
    nums = tuple(int(x) for x in re.findall(r"\d+", m.group(2)))
    return (fam, nums)


def _incomplete_group_files(raiz: Path, prefixo: str):
    """Lista arquivos de um download incompleto que correspondem ao prefixo dentro de raiz."""
    arqs = []
    try:
        for ent in raiz.iterdir():
            if ent.is_file() and not ent.is_symlink() and ent.name.startswith(prefixo):
                if re.search(r"(\.\$\$\d+|\$PART|\.part|\.tmp)$", ent.name, re.I):
                    arqs.append(ent)
    except OSError:
        pass
    return arqs


def _gamerunner_permitido(caminho: str):
    """Confirma que o caminho é uma subpasta direta ou download incompleto em pasta conhecida de runners."""
    if str(caminho).startswith("incomplete::"):
        partes = str(caminho).split("::", 2)
        if len(partes) != 3 or not partes[2] or "/" in partes[2]:
            return None
        try:
            r_alvo = Path(partes[1]).resolve()
        except OSError:
            return None
        for raiz, label, _lch in _game_runner_roots():
            try:
                r_real = raiz.resolve()
            except OSError:
                continue
            if r_alvo == r_real:
                arqs = _incomplete_group_files(r_real, partes[2])
                if arqs:
                    return (r_real, label, arqs, partes[2])
        return None
    try:
        alvo = Path(caminho).resolve()
    except OSError:
        return None
    if not alvo.is_dir():
        return None
    for raiz, label, _lch in _game_runner_roots():
        try:
            r_real = raiz.resolve()
        except OSError:
            continue
        if alvo.parent == r_real:
            return (alvo, label, None, alvo.name)
    return None


def parse_game_runners():
    """Lista Protons customizados, runners opcionais e downloads incompletos (Steam, Bottles, Heroic, Lutris)."""
    steam_uso = _steam_compat_usage()
    bottles_uso, bottles_n = _bottles_runner_usage()
    heroic_uso = _heroic_runner_usage()
    lutris_uso = _lutris_runner_usage()

    vistos = set()
    itens = []
    for raiz, label, launcher in _game_runner_roots():
        if not raiz.is_dir():
            continue
        try:
            r_real = raiz.resolve()
        except OSError:
            continue
        if str(r_real) in vistos:
            continue
        vistos.add(str(r_real))
        try:
            entries = list(r_real.iterdir())
        except OSError:
            continue

        # 1. Downloads parciais/interrompidos (ex.: GE-Proton11-5-x86_64.tar.gz.$$0..50$PART)
        incomp = {}
        for ent in entries:
            if not ent.is_file() or ent.is_symlink():
                continue
            m_inc = re.match(r"^(.+?\.(?:tar\.gz|tar\.xz|tar\.zst|zip))(?:\.\$\$\d+(?:\$PART)?|\.part|\.tmp)$", ent.name, re.I)
            if not m_inc:
                m_inc = re.match(r"^(.+?)(?:\.part|\.tmp)$", ent.name, re.I)
            if m_inc:
                pref = m_inc.group(1)
                incomp.setdefault(pref, []).append(ent)
        for pref, arqs in incomp.items():
            tot_sz = 0
            mtime = 0
            for a in arqs:
                try:
                    st = a.stat()
                    tot_sz += st.st_size
                    mtime = max(mtime, int(st.st_mtime))
                except OSError:
                    pass
            if tot_sz <= 0:
                continue
            iid = f"incomplete::{r_real}::{pref}"
            prot = _app_protegido("gamerunner", iid)
            itens.append({
                "id": iid,
                "name": f"{pref} ({len(arqs)} parte{'s' if len(arqs) != 1 else ''})",
                "source": label,
                "launcher": launcher,
                "path": str(r_real),
                "size": tot_sz,
                "date": datetime.fromtimestamp(mtime).strftime("%Y-%m-%d") if mtime else "",
                "protected": prot,
                "protect_why": "voce" if prot else "",
                "used_by": [],
                "used_label": "Download incompleto",
                "used_cls": "warn",
                "older": False,
                "duplicate": False,
                "incomplete": True,
            })

        # 2. Pastas de runners instalados
        root_runners = []
        for ent in entries:
            if ent.name.startswith(".") or ent.is_symlink() or not ent.is_dir():
                continue
            try:
                p_real = str(ent.resolve())
                st = ent.stat()
                dt = datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d")
            except OSError:
                continue
            if p_real in vistos:
                continue
            vistos.add(p_real)
            prot = _app_protegido("gamerunner", p_real)
            nm_low = ent.name.lower()
            nm_base = re.sub(r"-x86_64$", "", nm_low)
            used_by = []
            if launcher == "steam":
                used_by = list(dict.fromkeys(steam_uso.get(nm_low, []) + steam_uso.get(nm_base, [])))
                used_lbl = ("Padrão da Steam" if used_by == ["Padrão da Steam"]
                            else (f"Usado em {len(used_by)} jogo(s)" if used_by else "Nenhum jogo configurado"))
            elif launcher == "bottles":
                used_by = list(dict.fromkeys(bottles_uso.get(nm_low, []) + bottles_uso.get(nm_base, [])))
                used_lbl = (f"Usado em {len(used_by)} garrafa(s)" if used_by
                            else ("Nenhuma garrafa criada" if bottles_n == 0 else "Nenhuma garrafa usa"))
            elif launcher == "heroic":
                used_by = list(dict.fromkeys(heroic_uso.get(nm_low, []) + heroic_uso.get(nm_base, [])))
                used_lbl = (f"Usado no Heroic ({len(used_by)})" if used_by else "Nenhum jogo usa")
            else:
                used_by = list(dict.fromkeys(lutris_uso.get(nm_low, []) + lutris_uso.get(nm_base, [])))
                used_lbl = (f"Usado em {len(used_by)} jogo(s)" if used_by else "Nenhum jogo usa")
            obj = {
                "id": p_real,
                "name": ent.name,
                "source": label,
                "launcher": launcher,
                "path": p_real,
                "size": tamanho_dir(ent),
                "date": dt,
                "protected": prot,
                "protect_why": "voce" if prot else "",
                "used_by": used_by,
                "used_label": used_lbl,
                "used_cls": "okb" if used_by else "velho",
                "older": False,
                "duplicate": False,
                "incomplete": False,
            }
            root_runners.append(obj)

        # Detecta duplicados (mesmo nome ignorando maiúsculas) e versões mais antigas na mesma pasta
        por_low = {}
        por_fam = {}
        for r in root_runners:
            por_low.setdefault(r["name"].lower(), []).append(r)
            fam, ver = _runner_version_key(r["name"])
            if fam and ver:
                por_fam.setdefault(fam, []).append((ver, r))
        for grupo in por_low.values():
            if len(grupo) > 1:
                for r in grupo:
                    r["duplicate"] = True
        for grupo in por_fam.values():
            if len(grupo) > 1:
                max_v = max(v for v, _ in grupo)
                for v, r in grupo:
                    if v < max_v:
                        r["older"] = True
        itens.extend(root_runners)

    itens.sort(key=lambda x: x["size"], reverse=True)
    return itens


def pre_remover_gamerunner(caminho: str):
    ok = _gamerunner_permitido(caminho)
    if not ok:
        return {"ok": False, "error": "Runner de jogo não encontrado ou fora das pastas conhecidas."}
    alvo, label, arqs, nome = ok
    if _app_protegido("gamerunner", str(caminho)):
        return {"ok": False, "error": "Este item está na sua lista de proteção. Desproteja antes de remover."}
    if arqs is not None:
        sz = sum(a.stat().st_size for a in arqs if a.exists())
        return {"ok": True, "size": sz, "nome": f"{nome} ({len(arqs)} parte(s))",
                "source": label, "path": str(alvo), "lixeira": True, "incomplete": True}
    return {"ok": True, "size": tamanho_dir(alvo), "nome": alvo.name, "source": label, "path": str(alvo), "lixeira": True}


def remover_gamerunner(caminho: str):
    ok = _gamerunner_permitido(caminho)
    if not ok:
        raise RuntimeError("Runner de jogo não encontrado ou fora das pastas conhecidas.")
    alvo, _label, arqs, nome = ok
    if _app_protegido("gamerunner", str(caminho)):
        raise RuntimeError("Este item está na sua lista de proteção. Desproteja antes de remover.")
    if arqs is not None:
        if DRY:
            return sum(a.stat().st_size for a in arqs if a.exists())
        movidos, total = [], 0
        for a in arqs:
            if not a.exists():
                continue
            dest, inf, tam = mover_limpeza_para_lixeira(str(a))
            movidos.append((str(a), dest, inf, tam, "", None))
            total += int(tam)
        if movidos:
            _historico_lixeira_add_muitos(movidos)
            registrar_limpeza("limpeza", f"Download incompleto: {nome} (para a lixeira)", total,
                              itens=[{"id": _trash_id(inf), "orig": o, "trash": str(d), "size": int(t)}
                                     for o, d, inf, t, _s, _g in movidos])
        APPS_CACHE["data"] = None
        return total
    pre = pre_remover_gamerunner(caminho)
    if DRY:
        return pre["size"]
    dest, inf, tam = mover_limpeza_para_lixeira(pre["path"])
    _historico_lixeira_add_muitos([(pre["path"], dest, inf, tam, "", None)])
    registrar_limpeza("limpeza", f"Runner de jogos: {pre['nome']} (para a lixeira)", int(tam),
                      itens=[{"id": _trash_id(inf), "orig": pre["path"],
                              "trash": str(dest), "size": int(tam)}])
    APPS_CACHE["data"] = None
    return int(tam)


# ---------- desinstalar apps ----------
PROTEGIDOS = re.compile(
    r"^(base|base-devel|linux|linux-.*|linux-firmware.*|amd-ucode|intel-ucode|systemd.*|pacman.*"
    r"|glibc|gcc-libs|lib32-glibc|ca-certificates.*|nss|filesystem|bash|coreutils|cryptsetup|lvm2"
    r"|util-linux.*|shadow|sudo|polkit.*|grub|limine|refind|efibootmgr|mkinitcpio.*|dracut|btrfs-progs"
    r"|nvidia.*|lib32-nvidia.*|cachyos-.*|mesa|xorg-.*|wayland|sddm.*|gdm|lightdm"
    r"|plasma-desktop|plasma-meta|plasma-workspace|kwin|gnome-shell|hyprland|sway|xfce4-session"
    r"|networkmanager|iwd|wpa_supplicant|python|python-gobject|python-pyqt6.*|python-pyside6.*"
    r"|gtk3|webkit2gtk-4\.1|fish|dbus.*|pipewire.*|wireplumber)$")
NOME_OK = re.compile(r"^[A-Za-z0-9@._+-]+$")


def _salvar_lista_removidos(pkgs):
    """Salva a lista de pacotes removidos em DATA_DIR com permissão 0600 para facilitar rollback."""
    try:
        _garantir_dir_privado(DATA_DIR)
        arq = DATA_DIR / ("removidos-" + time.strftime("%Y%m%d-%H%M%S") + ".txt")
        fd = os.open(arq, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write("\n".join(pkgs) + "\n")
        os.chmod(arq, 0o600)
        return str(arq)
    except OSError:
        return None

def protecao_de(nome, extras=None):
    """Motivo da proteção ('sistema', 'voce') ou '' se o pacote pode ser removido.

    Ferramentas de terminal (git etc.) não têm proteção própria: pacotes instalados por você
    nunca entram na limpeza de órfãos, e o que eles exigem fica de fora pelo grafo de dependências.
    """
    if PROTEGIDOS.match(nome):
        return "sistema"
    if extras is None:
        extras = set(ler_config().get("protegidos_extra", []))
    return "voce" if nome in extras else ""


_APP_DATA_ALIASES = {
    "heroic-games-launcher-bin": [(".config", "heroic"), (".cache", "heroic")],
    "heroic-games-launcher": [(".config", "heroic"), (".cache", "heroic")],
    "steam": [(".local/share", "Steam"), (".cache", "Steam")],
    "visual-studio-code-bin": [(".config", "Code"), (".cache", "Code")],
    "code": [(".config", "Code - OSS"), (".cache", "Code - OSS")],
    "discord": [(".config", "discord"), (".cache", "discord")],
    "spotify": [(".config", "spotify"), (".cache", "spotify")],
    "lutris": [(".local/share", "lutris"), (".config", "lutris"), (".cache", "lutris")],
    "bottles": [(".local/share", "bottles"), (".cache", "bottles")],
}


def _pastas_dados_app(kind: str, ident: str):
    """Lista pastas de dados/caches/runners do usuário pertencentes a um app Flatpak ou pacman."""
    if not ident or "/" in ident or ".." in ident or "\n" in ident:
        return []
    candidatos = []
    if kind == "flatpak":
        p = HOME / ".var/app" / ident
        if p.is_dir() and not p.is_symlink():
            candidatos.append(p)
    elif kind == "pacman":
        pares = list(_APP_DATA_ALIASES.get(ident, []))
        if not pares:
            pares = [(".local/share", ident), (".config", ident), (".cache", ident)]
        for base, nome in pares:
            p = HOME / base / nome
            if p.is_dir() and not p.is_symlink():
                candidatos.append(p)
    vistos, out = set(), []
    for p in candidatos:
        try:
            rp = str(p.resolve())
        except OSError:
            continue
        if rp in vistos or not rp.startswith(str(HOME) + "/"):
            continue
        vistos.add(rp)
        sz = tamanho_dir(p)
        if sz > 0:
            out.append({"path": rp, "size": sz})
    return out


def pre_desinstalar_pacman(nome):
    pacotes = coletar_apps()["pacman"]
    if not NOME_OK.match(nome) or nome not in {p["name"] for p in pacotes}:
        return {"ok": False, "error": "Pacote desconhecido."}
    if _app_aberto("pacman", nome):
        return {"ok": False, "aberto": True, "error": "O programa está aberto. Feche-o antes de desinstalar."}
    motivo = protecao_de(nome)
    if motivo == "voce":
        return {"ok": False, "error": "Este pacote está na sua lista de proteção."}
    if motivo:
        return {"ok": False, "error": "Este pacote é essencial para o sistema e não pode ser removido por aqui."}
    r = subprocess.run(["pacman", "-Rsp", "--print-format", "%n", nome], capture_output=True, text=True, env=ENV)
    if r.returncode != 0:
        msg, deps = explicar_erro_pacman(r.stderr or r.stdout)
        return {"ok": False, "error": msg, "deps": deps}
    pkgs = [ln.strip() for ln in r.stdout.splitlines() if NOME_OK.match(ln.strip())]
    if nome not in pkgs:
        pkgs.insert(0, nome)
    bloqueados_sis = [n for n in pkgs if PROTEGIDOS.match(n)]
    if bloqueados_sis:
        return {"ok": False, "error": "A remoção levaria um pacote essencial junto: " + ", ".join(bloqueados_sis)}
    extras_prot = set(ler_config().get("protegidos_extra", []))
    bloqueados_voce = [n for n in pkgs if n in extras_prot]
    if bloqueados_voce:
        return {"ok": False, "error": "A remoção levaria pacote(s) da sua lista de proteção: " + ", ".join(bloqueados_voce)}
    por_nome = {p["name"]: p for p in pacotes}
    app = por_nome.get(nome, {"name": nome, "size": 0})
    removidos = set(pkgs)

    def item(n, papel, motivo=""):
        q = por_nome.get(n, {})
        return {"name": n, "display": q.get("display") or n, "size": q.get("size", 0),
                "version": q.get("version", ""), "desc": q.get("desc", ""),
                "papel": papel, "motivo": motivo}

    # Dependências exclusivas: o pacman -Rsp já calculou a cadeia que só
    # existe por causa deste aplicativo (recursivo). Sai junto na opção
    # recomendada; se ficar, vira órfã.
    exclusivas = sorted((item(n, "dependencia", "Só este aplicativo usa")
                         for n in pkgs if n != nome), key=lambda x: -x["size"])
    # Dependências diretas que ficam: compartilhadas com outros programas,
    # do sistema, protegidas ou instaladas explicitamente pela pessoa.
    mantidas = []
    for n in app.get("deps", []):
        if n in removidos or n not in por_nome:
            continue
        q = por_nome[n]
        outros_apps = [por_nome[a].get("display") or a
                       for a in q.get("apps_usando", []) if a != nome and a not in removidos]
        outros_req = [x for x in q.get("req", []) if x != nome and x not in removidos]
        if q.get("protect_why") == "voce":
            motivo = "Está na sua lista de proteção"
        elif q.get("protected") or q.get("is_system"):
            motivo = "Componente do sistema"
        elif outros_apps:
            motivo = "Usado também por " + ", ".join(outros_apps[:3]) + ("…" if len(outros_apps) > 3 else "")
        elif outros_req:
            motivo = "Exigido também por " + ", ".join(outros_req[:3]) + ("…" if len(outros_req) > 3 else "")
        elif q.get("reason") == "explicit":
            motivo = "Instalado por você"
        else:
            motivo = "Compartilhado com o sistema"
        mantidas.append(item(n, "mantida", motivo))
    mantidas.sort(key=lambda x: -x["size"])
    size_com = sum(por_nome.get(n, {}).get("size", 0) for n in pkgs)
    data_dirs = _pastas_dados_app("pacman", nome)
    data_size = sum(d["size"] for d in data_dirs)
    return {"ok": True, "pkgs": pkgs, "size": size_com,
            "app": item(nome, "aplicativo"),
            "items": [item(nome, "aplicativo")] + exclusivas,
            "deps_exclusivas": exclusivas,
            "deps_mantidas": mantidas,
            "total_deps_diretas": len([n for n in app.get("deps", []) if n in por_nome]),
            "data_size": data_size, "data_dirs": data_dirs,
            "size_so_app": app.get("size", 0),
            "size_com_deps": size_com}


def pre_desinstalar_flatpak(ident):
    """Prévia Flatpak: mostra o runtime e se ele é compartilhado ou exclusivo."""
    flat = coletar_apps()["flatpak"]
    item = next((f for f in flat if f["id"] == ident and f["kind"] == "app"), None)
    if not item:
        return {"ok": False, "error": "Aplicativo Flatpak desconhecido."}
    if _app_protegido("flatpak", ident):
        return {"ok": False, "error": "Este aplicativo está na sua lista de proteção."}
    if _app_aberto("flatpak", ident, item.get("name", "")):
        return {"ok": False, "aberto": True, "error": "O programa está aberto. Feche-o antes de desinstalar."}
    ref = item.get("runtime") or ""
    if ref and not ref.startswith("runtime/"):
        ref = "runtime/" + ref
    rt = next((f for f in flat if f["kind"] == "runtime" and f.get("ref") == ref), None)
    outros = [f["name"] for f in flat
              if f["kind"] == "app" and f["id"] != ident
              and (f.get("runtime") or "").removeprefix("runtime/") == ref.removeprefix("runtime/")]
    runtime = None
    if rt:
        runtime = {"name": rt["name"], "id": rt["id"], "ref": ref, "size": rt["size"],
                   "version": rt.get("version", ""), "branch": rt.get("branch", ""),
                   "outros": outros, "exclusivo": not outros}
    size_com = item["size"] + (rt["size"] if rt and not outros else 0)
    data_dirs = _pastas_dados_app("flatpak", ident)
    data_size = sum(d["size"] for d in data_dirs) if data_dirs else item.get("data_size", 0)
    return {"ok": True, "pkgs": [ident], "size": size_com,
            "app": {"name": ident, "display": item["name"], "size": item["size"],
                    "version": item.get("version", ""), "papel": "aplicativo"},
            "items": [{"name": ident, "display": item["name"], "size": item["size"],
                       "papel": "aplicativo"}],
            "runtime": runtime, "data_size": data_size, "data_dirs": data_dirs,
            "size_so_app": item["size"], "size_com_deps": size_com}


def pre_remover_orfaos(campo="orfao"):
    """Lista as dependências sem uso (cadeia completa) e confere com o pacman antes de remover.

    campo="orfao": ninguém usa nem como opcional. campo="opcional_sem_uso": só opcionais de alguém.
    """
    pacotes = coletar_apps()["pacman"]
    extras_prot = set(ler_config().get("protegidos_extra", []))
    sel = [p for p in pacotes if p.get(campo) and NOME_OK.match(p["name"]) and not protecao_de(p["name"], extras_prot)]
    if not sel:
        return {"ok": False, "error": "Não há dependências sem uso agora."}
    nomes = [p["name"] for p in sel]
    r = subprocess.run(["pacman", "-Rnsp", "--print-format", "%n"] + nomes, capture_output=True, text=True, env=ENV)
    if r.returncode != 0:
        msg, deps = explicar_erro_pacman(r.stderr or r.stdout)
        return {"ok": False, "error": msg, "deps": deps}
    saida = [ln.strip() for ln in r.stdout.splitlines() if NOME_OK.match(ln.strip())]
    bloqueados = [n for n in saida if protecao_de(n, extras_prot)]
    if bloqueados:
        return {"ok": False, "error": "A remoção atingiria pacote(s) protegido(s): " + ", ".join(bloqueados[:8])}
    extras = [n for n in saida if n not in set(nomes)]
    if extras:
        return {"ok": False, "error": "A remoção levaria outros pacotes junto: " + ", ".join(extras[:8])}
    itens = sorted(({"name": p["name"], "size": p["size"],
                     "optfor": p.get("optfor", [])[:4]} for p in sel), key=lambda x: -x["size"])
    return {"ok": True, "pkgs": nomes, "items": itens, "size": sum(i["size"] for i in itens)}


def _url_consulta_app(kind, ident):
    """Monta URL oficial ou de busca para consulta manual do usuário no navegador."""
    if kind == "flatpak":
        if not re.fullmatch(r"[A-Za-z0-9_-]+(\.[A-Za-z0-9_-]+)+", ident or ""):
            raise RuntimeError("Identificador Flatpak inválido.")
        return f"https://flathub.org/apps/{quote(ident, safe='.-_')}"
    if kind == "pacman":
        if not NOME_OK.match(ident or ""):
            raise RuntimeError("Nome de pacote inválido.")
        q = quote(f"{ident} arch linux package system or app", safe="")
        return f"https://duckduckgo.com/?q={q}"
    raise RuntimeError("Tipo de aplicativo inválido.")


def abrir_consulta_app(corpo):
    """Abre a página/pesquisa do aplicativo no navegador apenas por clique do usuário."""
    kind = str(corpo.get("kind", ""))
    ident = str(corpo.get("id", ""))
    url = _url_consulta_app(kind, ident)
    if not tem("xdg-open"):
        return {"ok": False, "error": "xdg-open não encontrado", "url": url}
    subprocess.Popen(["xdg-open", url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return {"ok": True, "url": url}


def alternar_protecao_app(corpo):
    """Protege/desprotege app (pacman, Flatpak, manual) ou pasta de cache."""
    kind = str(corpo.get("kind", "pacman")).strip() or "pacman"
    ident = str(corpo.get("id", "")).strip()
    proteger = bool(corpo.get("protect", True))
    if kind == "cache":
        if not ident or "/" in ident or ident in (".", ".."):
            return {"ok": False, "error": "Pasta de cache inválida."}
        caminho = str(HOME / ".cache" / ident)
        cfg = ler_config()
        excl = list(cfg.get("exclusoes", []))
        if proteger and caminho not in excl:
            excl.append(caminho)
        elif not proteger and caminho in excl:
            excl.remove(caminho)
        novo = gravar_config({"exclusoes": excl})
        return {"ok": True, "exclusoes": novo["exclusoes"], "protected": caminho in novo["exclusoes"]}
    if kind not in ("pacman", "flatpak", "manual", "gamerunner") or not ident or "\n" in ident or len(ident) > 300:
        return {"ok": False, "error": "Aplicativo inválido."}
    if kind == "pacman":
        if not NOME_OK.match(ident):
            return {"ok": False, "error": "Nome de pacote inválido."}
        if PROTEGIDOS.match(ident):
            return {"ok": False, "error": "Pacotes essenciais do sistema já são protegidos automaticamente."}
    cfg = ler_config()
    entrada = f"{kind}:{ident}"
    apps = list(cfg.get("apps_protegidos", []))
    extras = list(cfg.get("protegidos_extra", []))
    if proteger:
        if entrada not in apps:
            apps.append(entrada)
        if kind == "pacman" and ident not in extras:
            extras.append(ident)
    else:
        if entrada in apps:
            apps.remove(entrada)
        if kind == "pacman" and ident in extras:
            extras.remove(ident)
    novo = gravar_config({"apps_protegidos": apps, "protegidos_extra": extras})
    return {"ok": True, "apps_protegidos": novo["apps_protegidos"],
            "protegidos_extra": novo["protegidos_extra"],
            "protected": entrada in novo["apps_protegidos"]}

def desinstalar_app(corpo):
    tipo, ident = corpo.get("kind", ""), corpo.get("id", "")
    com_deps = corpo.get("com_deps", True) is not False
    remover_dados = bool(corpo.get("remove_data"))
    if tipo == "pacman":
        pre = pre_desinstalar_pacman(ident)
        if not pre["ok"]:
            raise RuntimeError(pre["error"] + (" (" + ", ".join(pre["deps"][:8]) + ")" if pre.get("deps") else ""))
        if not DRY:
            _salvar_lista_removidos(pre["pkgs"] if com_deps else [ident])
            try:
                # -Rns: app + dependências exclusivas. -Rn: só o app, as
                # dependências ficam instaladas (podem virar órfãs depois).
                como_root(["pacman", "-Rns" if com_deps else "-Rn", "--noconfirm", ident])
            except RuntimeError as e:
                msg, deps = explicar_erro_pacman(str(e))
                raise RuntimeError(msg + (" (" + ", ".join(deps[:8]) + ")" if deps else ""))
        liberado = pre["size_com_deps"] if com_deps else pre["size_so_app"]
    elif tipo in ("orfaos", "opcionais"):
        pre = pre_remover_orfaos("orfao" if tipo == "orfaos" else "opcional_sem_uso")
        if not pre["ok"]:
            raise RuntimeError(pre["error"] + (" (" + ", ".join(pre["deps"][:8]) + ")" if pre.get("deps") else ""))
        if not DRY:
            _salvar_lista_removidos(pre["pkgs"])
            try:
                como_root(["pacman", "-Rns", "--noconfirm"] + pre["pkgs"])
            except RuntimeError as e:
                msg, deps = explicar_erro_pacman(str(e))
                raise RuntimeError(msg + (" (" + ", ".join(deps[:8]) + ")" if deps else ""))
        liberado = pre["size"]
    elif tipo == "manual":
        liberado = remover_manual(ident, corpo.get("extras"))
    elif tipo == "gamerunner":
        liberado = remover_gamerunner(ident)
    elif tipo == "flatpak":
        pre = pre_desinstalar_flatpak(ident)
        if not pre["ok"]:
            raise RuntimeError(pre["error"])
        item = next(f for f in coletar_apps()["flatpak"] if f["id"] == ident and f["kind"] == "app")
        escopo = "--user" if item["inst"] == "user" else "--system"
        liberado = item["size"]
        if not DRY:
            r = subprocess.run(["flatpak", "uninstall", "-y", "--noninteractive", escopo, ident],
                               capture_output=True, text=True, env=ENV)
            if r.returncode != 0:
                raise RuntimeError((r.stderr or r.stdout or "o flatpak falhou").strip()[-400:])
            rt = pre.get("runtime")
            if com_deps and rt and rt["exclusivo"]:
                # Runtime só deste app: pode sair junto. Se falhar, o app já
                # foi removido; não transforma isso em erro da desinstalação.
                r2 = subprocess.run(["flatpak", "uninstall", "-y", "--noninteractive", escopo, rt["ref"]],
                                    capture_output=True, text=True, env=ENV)
                if r2.returncode == 0:
                    liberado += rt["size"]
        elif com_deps and pre.get("runtime") and pre["runtime"]["exclusivo"]:
            liberado += pre["runtime"]["size"]
    else:
        raise RuntimeError("Tipo inválido.")
    if remover_dados and tipo in ("flatpak", "pacman"):
        pastas = _pastas_dados_app(tipo, ident)
        if DRY:
            liberado += sum(d["size"] for d in pastas)
        else:
            movidos, total_d = [], 0
            for d in pastas:
                try:
                    dest, inf, tam = mover_limpeza_para_lixeira(d["path"])
                    movidos.append((d["path"], dest, inf, tam, "", None))
                    total_d += int(tam)
                except (RuntimeError, OSError):
                    pass
            if movidos:
                _historico_lixeira_add_muitos(movidos)
                registrar_limpeza("limpeza", f"Dados/runners de {ident} (para a lixeira)", total_d,
                                  itens=[{"id": _trash_id(inf), "orig": o, "trash": str(d), "size": int(t)}
                                         for o, d, inf, t, _s, _g in movidos])
                liberado += total_d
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
AUTOR = "Mateus Bastos Santos e Rian Santos Terra Carlete"
VERSAO = "1.3.0"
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
DIAS_OPCOES = (1, 2, 3, 7, 14, 30, 60, 90, 180, 365)
TEMAS = ("escuro",)
IDIOMAS = ("pt", "en", "es")
PRIVATE_TMP = DATA_DIR / "tmp"
CSP_NONCE = secrets.token_urlsafe(16)
CONFIG_PADRAO = {
    "dias_sem_uso": 30,
    "tema": "escuro",
    "idioma": "pt",
    "segundo_plano": False,
    "analise_segundo_plano": True,
    "notificacoes": True,
    "alerta_disco_pct": 85,
    "intervalo_analise_h": 6,
    "iniciar_com_sistema": False,
    "boas_vindas_visto": False,
    "protegidos_extra": [],
    "apps_protegidos": [],
    "exclusoes": [],
    "scan_pastas": [],
    "limites": {"dup_min_mb": 10, "big_min_mb": 1, "old_min_mb": 50, "old_dias": 180},
}
ALERTA_PCT_OPCOES = (75, 80, 85, 90, 95)
INTERVALO_BG_OPCOES = (1, 6, 12, 24)


def _lista_protegidos(valor):
    """Só nomes de pacote válidos, sem repetição, no máximo 200."""
    if not isinstance(valor, list):
        return []
    out = []
    for v in valor:
        if isinstance(v, str) and re.fullmatch(r"[A-Za-z0-9@._+-]{1,80}", v) and v not in out:
            out.append(v)
    return out[:200]


def _lista_apps_protegidos(valor):
    if not isinstance(valor, list):
        return []
    out = []
    for v in valor:
        if isinstance(v, str) and re.fullmatch(r"(pacman|flatpak|manual):[^\n\x00]{1,300}", v) and v not in out:
            out.append(v)
    return out[:200]

def _eh_caminho_sistema(ap, permitir_ponto_media=False):
    ap = os.path.normpath(ap)
    parts = Path(ap).parts
    if len(parts) < 3:
        return True
    if ap == "/run" or ap.startswith("/run/"):
        min_parts = 5 if permitir_ponto_media else 6
        return not (len(parts) >= min_parts and parts[1] == "run" and parts[2] == "media")
    return any(ap == p or ap.startswith(p + "/") for p in PREFIXOS_SISTEMA)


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
    if p == Path("/") or _eh_caminho_sistema(str(p), permitir_ponto_media=True):
        return None
    return str(p)


def _lista_caminhos_config(valor, limite=200):
    if not isinstance(valor, list):
        return []
    out = []
    for v in valor:
        p = _limpar_caminho_config(v)
        if p and p not in out:
            out.append(p)
            if len(out) >= limite:
                break
    return out


def _validar_limites(valor, base=None):
    lim = dict(base or CONFIG_PADRAO["limites"])
    if not isinstance(valor, dict):
        return lim
    regras = {
        "dup_min_mb": (1, 10240),
        "big_min_mb": (1, 10240),
        "old_min_mb": (1, 10240),
        "old_dias": (1, 3650),
    }
    for k, (lo, hi) in regras.items():
        v = valor.get(k)
        if isinstance(v, int) and not isinstance(v, bool):
            lim[k] = max(lo, min(hi, v))
    return lim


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
        if d.get("tema") in TEMAS:
            cfg["tema"] = d["tema"]
        if d.get("idioma") in IDIOMAS:
            cfg["idioma"] = d["idioma"]
        if isinstance(d.get("segundo_plano"), bool):
            cfg["segundo_plano"] = d["segundo_plano"]
        if isinstance(d.get("analise_segundo_plano"), bool):
            cfg["analise_segundo_plano"] = d["analise_segundo_plano"]
        if isinstance(d.get("notificacoes"), bool):
            cfg["notificacoes"] = d["notificacoes"]
        if isinstance(d.get("alerta_disco_pct"), int) and d.get("alerta_disco_pct") in ALERTA_PCT_OPCOES:
            cfg["alerta_disco_pct"] = d["alerta_disco_pct"]
        if isinstance(d.get("intervalo_analise_h"), int) and d.get("intervalo_analise_h") in INTERVALO_BG_OPCOES:
            cfg["intervalo_analise_h"] = d["intervalo_analise_h"]
        if isinstance(d.get("iniciar_com_sistema"), bool):
            cfg["iniciar_com_sistema"] = d["iniciar_com_sistema"]
        if isinstance(d.get("boas_vindas_visto"), bool):
            cfg["boas_vindas_visto"] = d["boas_vindas_visto"]
        cfg["protegidos_extra"] = _lista_protegidos(d.get("protegidos_extra"))
        cfg["apps_protegidos"] = _lista_apps_protegidos(d.get("apps_protegidos"))
        cfg["exclusoes"] = _lista_caminhos_config(d.get("exclusoes"), 200)
        cfg["scan_pastas"] = _lista_caminhos_config(d.get("scan_pastas"), 50)
        cfg["limites"] = _validar_limites(d.get("limites"), cfg["limites"])
    return cfg


def opcoes_prontas_config():
    """Sugestões prontas de pacotes instalados e pastas reais da HOME para Proteções pessoais."""
    populares = [
        "firefox", "chromium", "brave-bin", "google-chrome", "steam", "discord",
        "obs-studio", "gimp", "kdenlive", "blender", "vlc", "spotify",
        "docker", "podman", "neovim", "vim", "code", "visual-studio-code-bin",
        "postgresql", "mariadb", "git", "python", "nodejs", "libreoffice-fresh", "thunderbird",
    ]
    pkgs = []
    if tem("pacman"):
        out = run(["pacman", "-Qq"], 10)
        instalados = set(out.splitlines())
        pkgs = [p for p in populares if p in instalados]
    if not pkgs:
        pkgs = ["firefox", "steam", "docker", "neovim", "code", "postgresql", "obs-studio", "vlc", "gimp", "git"]
    prioridade = [
        "Documentos", "Documents", "Projetos", "Projects", "Work", "Trabalho",
        "Vídeos", "Videos", "Imagens", "Pictures", "Músicas", "Music",
        "Jogos", "Games", "AppImages", "Backups", "Downloads",
    ]
    pastas = []
    try:
        nomes = sorted([e.name for e in os.scandir(HOME) if not e.name.startswith(".") and e.is_dir(follow_symlinks=False)])
        pri_set = set(prioridade)
        ordenados = [n for n in prioridade if n in nomes] + [n for n in nomes if n not in pri_set]
        pastas = [f"~/{n}" for n in ordenados[:18]]
    except OSError:
        pastas = ["~/Documentos", "~/Projetos", "~/Vídeos", "~/Imagens", "~/Downloads"]
    return {"packages": pkgs, "folders": pastas}


def _sync_autostart(ativar: bool, home=None) -> bool:
    """Cria ou remove ~/.config/autostart/linux-clean-space.desktop para iniciar na bandeja."""
    base = Path(home) if home is not None else HOME
    dest = base / ".config/autostart/linux-clean-space.desktop"
    if not ativar:
        try:
            dest.unlink()
        except FileNotFoundError:
            pass
        return True
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        appimage = os.environ.get("APPIMAGE") or ""
        if appimage and os.path.exists(appimage):
            exec_cmd = f'"{appimage}" --background' if " " in appimage else f"{appimage} --background"
        elif shutil.which("linux-clean-space"):
            exec_cmd = "linux-clean-space --background"
        else:
            main_py = Path(__file__).parent / "main.py"
            exec_cmd = f'python3 "{main_py}" --background'
        dest.write_text(
            "[Desktop Entry]\n"
            "Type=Application\n"
            "Name=Linux Clean Space\n"
            "Comment=Monitoramento leve de armazenamento em segundo plano\n"
            f"Exec={exec_cmd}\n"
            "Icon=linux-clean-space\n"
            "Terminal=false\n"
            "X-GNOME-Autostart-enabled=true\n",
            encoding="utf-8",
        )
        return True
    except OSError:
        return False


def gravar_config(novo):
    cfg = ler_config()
    if not isinstance(novo, dict):
        return cfg
    if isinstance(novo.get("dias_sem_uso"), int) and novo.get("dias_sem_uso") in DIAS_OPCOES:
        cfg["dias_sem_uso"] = novo["dias_sem_uso"]
    if novo.get("tema") in TEMAS:
        cfg["tema"] = novo["tema"]
    if novo.get("idioma") in IDIOMAS:
        cfg["idioma"] = novo["idioma"]
    if isinstance(novo.get("segundo_plano"), bool):
        cfg["segundo_plano"] = novo["segundo_plano"]
    if isinstance(novo.get("analise_segundo_plano"), bool):
        cfg["analise_segundo_plano"] = novo["analise_segundo_plano"]
    if isinstance(novo.get("notificacoes"), bool):
        cfg["notificacoes"] = novo["notificacoes"]
    if isinstance(novo.get("alerta_disco_pct"), int) and novo.get("alerta_disco_pct") in ALERTA_PCT_OPCOES:
        cfg["alerta_disco_pct"] = novo["alerta_disco_pct"]
    if isinstance(novo.get("intervalo_analise_h"), int) and novo.get("intervalo_analise_h") in INTERVALO_BG_OPCOES:
        cfg["intervalo_analise_h"] = novo["intervalo_analise_h"]
    if isinstance(novo.get("iniciar_com_sistema"), bool):
        cfg["iniciar_com_sistema"] = novo["iniciar_com_sistema"]
        _sync_autostart(cfg["iniciar_com_sistema"] and cfg["segundo_plano"])
    elif "segundo_plano" in novo and not cfg["segundo_plano"] and cfg.get("iniciar_com_sistema"):
        cfg["iniciar_com_sistema"] = False
        _sync_autostart(False)
    if isinstance(novo.get("boas_vindas_visto"), bool):
        cfg["boas_vindas_visto"] = novo["boas_vindas_visto"]
    if "protegidos_extra" in novo:
        cfg["protegidos_extra"] = _lista_protegidos(novo.get("protegidos_extra"))
        APPS_CACHE["data"] = None  # a proteção muda o que aparece como removível
    if "apps_protegidos" in novo:
        cfg["apps_protegidos"] = _lista_apps_protegidos(novo.get("apps_protegidos"))
        APPS_CACHE["data"] = None
    if "exclusoes" in novo:
        cfg["exclusoes"] = _lista_caminhos_config(novo.get("exclusoes"), 200)
        invalidar_cache_tamanhos()
    if "scan_pastas" in novo:
        cfg["scan_pastas"] = _lista_caminhos_config(novo.get("scan_pastas"), 50)
    if "limites" in novo:
        cfg["limites"] = _validar_limites(novo.get("limites"), cfg["limites"])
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


def _itens_limpeza_validos(itens):
    """Sanitiza a lista de itens de uma limpeza (o que foi para a lixeira)."""
    saida = []
    if not isinstance(itens, (list, tuple)):
        return saida
    for x in itens[:2000]:
        if not isinstance(x, dict):
            continue
        iid, orig, trash = str(x.get("id") or ""), str(x.get("orig") or ""), str(x.get("trash") or "")
        if not iid or not orig or not trash:
            continue
        try:
            tam = int(x.get("size") or 0)
        except (TypeError, ValueError):
            tam = 0
        saida.append({"id": iid[:64], "orig": orig, "trash": trash, "size": max(0, tam)})
    return saida


def registrar_limpeza(tipo, nome, liberado, itens=None):
    """Registra a limpeza. Se ela foi para a lixeira, guarda os itens para
    permitir "Desfazer esta limpeza" enquanto eles estiverem na lixeira.
    Entradas antigas (sem id/itens) continuam válidas: só não são desfazíveis."""
    itens_ok = _itens_limpeza_validos(itens)
    if DRY or (not liberado or liberado <= 0) and not itens_ok:
        return None
    h = _ler_json(HIST_LIMP, [])
    if not isinstance(h, list):
        h = []
    entrada = {"id": secrets.token_hex(8), "t": int(time.time()), "tipo": tipo,
               "nome": str(nome)[:80], "freed": int(liberado or 0), "b": _boot_id()}
    if itens_ok:
        entrada["itens"] = itens_ok
    h.append(entrada)
    try:
        _gravar_json(HIST_LIMP, h[-1000:])
    except OSError:
        pass
    return entrada


def desfazer_limpeza(limpeza_id):
    """Restaura os itens daquela limpeza que ainda estão na lixeira.

    Item cujo local original já foi ocupado fica na lixeira e é relatado;
    a limpeza só é marcada como desfeita quando não resta item restaurável.
    """
    h = _ler_json(HIST_LIMP, [])
    if not isinstance(h, list):
        h = []
    entrada = next((x for x in h if isinstance(x, dict) and x.get("id") == str(limpeza_id)), None)
    if entrada is None:
        raise RuntimeError("Esta limpeza não está no histórico (ou é antiga demais para desfazer).")
    itens = _itens_limpeza_validos(entrada.get("itens"))
    if not itens:
        raise RuntimeError("Esta limpeza não foi para a lixeira, então não dá para desfazer por aqui.")
    if entrada.get("desfeita_em"):
        raise RuntimeError("Esta limpeza já foi desfeita.")
    entradas = lixeira_entradas()
    por_id = {x["id"]: x for x in entradas}
    restaurados, falhas, restantes = 0, [], 0
    for item in itens:
        if item["id"] not in por_id:
            continue  # já saiu da lixeira (restaurado ou esvaziado)
        try:
            restaurar_lixeira(item["id"], _entradas=entradas)
            restaurados += 1
        except RuntimeError as e:
            falhas.append(f"{os.path.basename(item['orig'])}: {e}")
            restantes += 1
    if not DRY and restantes == 0 and restaurados:
        entrada["desfeita_em"] = int(time.time())
        entrada["restaurados"] = restaurados
        try:
            _gravar_json(HIST_LIMP, h[-1000:])
        except OSError:
            pass
    return {"ok": True, "dry": DRY, "restaurados": restaurados,
            "falhas": falhas, "restantes": restantes,
            "desfeita": bool(entrada.get("desfeita_em"))}


def _historico_da_sessao(x, boot, btime):
    """O histórico de limpezas vive só até o PC desligar: descarta o que é de outra sessão."""
    eb = x.get("b")
    if eb and boot:
        return eb == boot
    return not btime or x["t"] >= btime


HIST_DIAS = 30


def resumo_historico():
    bruto = _ler_json(HIST_LIMP, [])
    validos = [x for x in (bruto if isinstance(bruto, list) else [])
               if isinstance(x, dict) and isinstance(x.get("freed"), int) and isinstance(x.get("t"), int)]
    corte = int(time.time()) - HIST_DIAS * 86400
    h = [x for x in validos if x["t"] >= corte]
    if len(h) != len(validos):
        try:
            _gravar_json(HIST_LIMP, h[-1000:])
        except OSError:
            pass
    agora = datetime.now()
    ini_mes = datetime(agora.year, agora.month, 1).timestamp()
    trash_times = [int(e.get("when") or 0) for e in lixeira_entradas()]

    def publico(x):
        # não devolve os caminhos dos itens; só o que a tela precisa para o botão Desfazer
        itens = _itens_limpeza_validos(x.get("itens"))
        ainda = sum(1 for i in itens if os.path.lexists(i["trash"]))
        nome_l = str(x.get("nome") or "").lower()
        desfazivel = bool(x.get("id") and itens and ainda and not x.get("desfeita_em"))
        can_undo = desfazivel or bool(
            "para a lixeira" in nome_l and not x.get("desfeita_em")
            and any(abs(tw - int(x["t"])) <= 120 for tw in trash_times)
        )
        return {"id": str(x.get("id") or ""), "t": x["t"], "tipo": x.get("tipo", ""),
                "nome": x.get("nome", ""), "freed": x["freed"],
                "n_itens": len(itens), "ainda_lixeira": ainda,
                "desfeita": bool(x.get("desfeita_em")),
                "desfazivel": desfazivel,
                "can_undo": can_undo}

    return {"total": sum(x["freed"] for x in h),
            "mes": sum(x["freed"] for x in h if x["t"] >= ini_mes),
            "n": len(h), "dias": HIST_DIAS,
            "items": [publico(x) for x in reversed(h[-50:])]}


def desfazer_lote_historico(t_ref: int):
    """Restaura todos os itens da lixeira movidos próximos ao timestamp t_ref (janela de 120s)."""
    try:
        t_ref = int(t_ref)
    except (TypeError, ValueError):
        return {"ok": False, "error": "Lote inválido."}
    entradas = lixeira_entradas()
    alvo = [e for e in entradas if abs(int(e.get("when") or 0) - t_ref) <= 120]
    if not alvo:
        return {"ok": False, "error": "Nenhum item deste lote ainda está na Lixeira (pode já ter sido restaurado ou esvaziado)."}
    if DRY:
        return {"ok": True, "dry": True, "restored": len(alvo), "errors": []}
    ok_n, erros, paths_rest = 0, [], []
    for e in alvo:
        try:
            r = restaurar_lixeira(e["id"])
        except Exception as exc:  # noqa: BLE001
            r = {"ok": False, "error": str(exc)}
        if r.get("ok"):
            ok_n += 1
            if e.get("orig"):
                paths_rest.append(str(e["orig"]))
        else:
            erros.append(f"{e.get('name', e['id'])}: {r.get('error', 'erro')}")
    if ok_n > 0:
        with _TAM_LOCK:
            _TAM_CACHE.clear()
        if paths_rest:
            invalidar_tamanhos_caminhos(paths_rest)
    return {
        "ok": ok_n > 0,
        "dry": False,
        "restored": ok_n,
        "errors": erros,
        "error": "; ".join(erros) if (ok_n == 0 and erros) else "",
    }


_LAST_EXPORT_DIR = [""]


def exportar_relatorio_arquivo(nome: str, conteudo: str, escolher_pasta: bool = True):
    """Salva relatório .md/.txt deixando o usuário escolher o destino (kdialog/zenity) ou em ~/Downloads."""
    nome_seg = re.sub(r"[^A-Za-z0-9._-]+", "-", str(nome or "relatorio.md")).strip(".-") or "relatorio.md"
    if not nome_seg.endswith((".md", ".txt")):
        nome_seg += ".md"
    downloads = HOME / "Downloads"
    padrao = (downloads if downloads.is_dir() else HOME) / nome_seg
    destino = padrao
    if escolher_pasta:
        escolhido = ""
        try:
            if tem("kdialog"):
                r = subprocess.run(
                    ["kdialog", "--getsavefilename", str(padrao), "*.md *.txt|Relatório Markdown/Texto"],
                    capture_output=True, text=True, timeout=120,
                )
                if r.returncode != 0:
                    return {"ok": False, "cancelled": True}
                escolhido = (r.stdout or "").strip()
            elif tem("zenity"):
                r = subprocess.run(
                    ["zenity", "--file-selection", "--save", "--confirm-overwrite", f"--filename={padrao}"],
                    capture_output=True, text=True, timeout=120,
                )
                if r.returncode != 0:
                    return {"ok": False, "cancelled": True}
                escolhido = (r.stdout or "").strip()
        except (OSError, subprocess.TimeoutExpired):
            escolhido = ""
        if escolhido:
            try:
                p_esc = Path(escolhido).resolve()
                if p_esc == HOME or str(p_esc).startswith(str(HOME) + "/"):
                    destino = p_esc
                else:
                    return {"ok": False, "error": "Por segurança, salve o relatório dentro da sua pasta pessoal."}
            except OSError:
                return {"ok": False, "error": "Caminho de destino inválido."}
    try:
        destino.parent.mkdir(parents=True, exist_ok=True)
        destino.write_text(str(conteudo or ""), encoding="utf-8")
        _LAST_EXPORT_DIR[0] = str(destino.parent)
        return {"ok": True, "path": str(destino), "dir": str(destino.parent)}
    except OSError as exc:
        return {"ok": False, "error": str(exc)}


def auditoria_markdown():
    """Gera log de auditoria local em Markdown para consulta ou exportação."""
    res = resumo_historico()
    linhas = [
        f"# Log de auditoria — Linux Clean Space v{VERSAO}",
        f"Gerado em: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
        f"Total liberado nos últimos {res['dias']} dias: {_fmt_bytes(res['total'])} ({res['n']} registro(s))",
        "",
        "| Data | Tipo | Categoria / Ação | Espaço |",
        "|---|---|---|---|",
    ]
    for it in res.get("items", []):
        dt = datetime.fromtimestamp(it["t"]).strftime("%Y-%m-%d %H:%M")
        linhas.append(f"| {dt} | {it.get('tipo', 'limpeza')} | {it.get('nome', '—')} | {_fmt_bytes(it.get('freed', 0))} |")
    return {"ok": True, "items": res.get("items", []), "total": res["total"], "n": res["n"], "markdown": "\n".join(linhas)}


# ---------- monitoramento leve em segundo plano + notificações ----------
BG_MONITOR_PATH = DATA_DIR / "bg-monitor.json"
BG_COOLDOWN_S = 24 * 3600
BG_LOCK = threading.Lock()
BG_STATE = {"last_run": 0, "recs": [], "dismissed_at": 0}


def _notificar_sistema(titulo: str, corpo: str) -> bool:
    if DRY or not tem("notify-send"):
        return False
    try:
        subprocess.Popen(
            ["notify-send", "-a", "Linux Clean Space", "-i", "linux-clean-space", titulo, corpo],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        return True
    except OSError:
        return False


def executar_analise_segundo_plano(forcar: bool = False):
    """Checagem leve (<1s): espaço em disco, caches seguros, órfãos e SMART. Nunca apaga nada."""
    cfg = ler_config()
    if not forcar and (not cfg.get("segundo_plano") or not cfg.get("analise_segundo_plano", True)):
        return {"ok": True, "skipped": True, "recs": BG_STATE["recs"], "last_run": BG_STATE["last_run"]}
    agora = int(time.time())
    lim_pct = int(cfg.get("alerta_disco_pct") or 85)
    recs = []

    # 1. Espaço em disco acima do limite
    try:
        for d in listar_discos():
            tot = int(d.get("total") or 0)
            used = int(d.get("used") or 0)
            if tot > 0:
                pct = round((used / tot) * 100)
                if pct >= lim_pct:
                    recs.append({
                        "id": f"disk:{d['mount']}",
                        "kind": "disk",
                        "level": "warn" if pct < 93 else "err",
                        "title": f"Disco {d.get('label') or d['mount']} com {pct}% em uso",
                        "desc": f"Restam {_fmt_bytes(int(d.get('free') or 0))} livres (limite configurado: {lim_pct}%).",
                        "action": "home",
                    })
    except Exception:  # noqa: BLE001
        pass

    # 2. Caches seguros acumulados (>= 2 GiB)
    try:
        seg_bytes = 0
        for k, c in CATS.items():
            if (c.risco or "seguro") == "seguro" and not c.root:
                try:
                    seg_bytes += int(tamanho_api(k) or 0)
                except Exception:  # noqa: BLE001
                    pass
        if seg_bytes >= 2 * (1024 ** 3):
            recs.append({
                "id": "cache:safe",
                "kind": "cache",
                "level": "info",
                "title": f"{_fmt_bytes(seg_bytes)} em caches seguros prontos para revisão",
                "desc": "Arquivos recriáveis que podem ser revisados e movidos para a Lixeira com segurança.",
                "action": "home",
            })
    except Exception:  # noqa: BLE001
        pass

    # 3. Pacotes órfãos (Arch/CachyOS)
    try:
        if tem("pacman"):
            out = run(["pacman", "-Qdtq"], 6)
            orfaos = [x.strip() for x in out.splitlines() if x.strip()]
            if len(orfaos) >= 3:
                recs.append({
                    "id": "pkg:orphans",
                    "kind": "orphans",
                    "level": "info",
                    "title": f"{len(orfaos)} dependências órfãs detectadas",
                    "desc": "Pacotes instalados como dependência que nenhum aplicativo usa mais.",
                    "action": "apps",
                })
    except Exception:  # noqa: BLE001
        pass

    # 4. Alerta SMART rápido
    try:
        for hd in hd_listar():
            sm = hd_smart_rapido(hd["dev"])
            if sm.get("ok") and sm.get("nivel") in ("atencao", "risco"):
                recs.append({
                    "id": f"smart:{hd['dev']}",
                    "kind": "smart",
                    "level": "err" if sm.get("nivel") == "risco" else "warn",
                    "title": f"Alerta de saúde em {hd.get('modelo') or hd['nome']}",
                    "desc": (sm.get("avisos") or [sm.get("titulo") or "Verifique a aba Integridade do disco."])[0],
                    "action": "hd",
                })
    except Exception:  # noqa: BLE001
        pass

    # Anti-spam: cooldown de 24h por ID de alerta para notificações
    salvo = _ler_json(BG_MONITOR_PATH, {})
    notified = salvo.get("notified", {}) if isinstance(salvo, dict) else {}
    novos_notif = []
    for r in recs:
        ult = int(notified.get(r["id"]) or 0)
        if forcar or (agora - ult) >= BG_COOLDOWN_S:
            novos_notif.append(r)
            notified[r["id"]] = agora

    if novos_notif and cfg.get("notificacoes", True) and (forcar or cfg.get("segundo_plano")):
        primeiro = novos_notif[0]
        extra = f" (+{len(novos_notif) - 1} recomendação)" if len(novos_notif) > 1 else ""
        _notificar_sistema(primeiro["title"] + extra, primeiro["desc"])

    with BG_LOCK:
        BG_STATE.update({"last_run": agora, "recs": recs})
    try:
        _gravar_json(BG_MONITOR_PATH, {"last_run": agora, "notified": notified, "recs": recs})
    except OSError:
        pass
    return {"ok": True, "last_run": agora, "recs": recs, "notified": len(novos_notif)}


def bg_status():
    with BG_LOCK:
        st = dict(BG_STATE)
    if not st["last_run"]:
        salvo = _ler_json(BG_MONITOR_PATH, {})
        if isinstance(salvo, dict):
            st["last_run"] = int(salvo.get("last_run") or 0)
            if not st["recs"] and isinstance(salvo.get("recs"), list):
                st["recs"] = salvo["recs"]
    return {"ok": True, "last_run": st["last_run"], "recs": st["recs"]}


def bg_dispensar():
    with BG_LOCK:
        BG_STATE["recs"] = []
        BG_STATE["dismissed_at"] = int(time.time())
    salvo = _ler_json(BG_MONITOR_PATH, {})
    if isinstance(salvo, dict):
        salvo["recs"] = []
        try:
            _gravar_json(BG_MONITOR_PATH, salvo)
        except OSError:
            pass
    return {"ok": True}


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
            .replace("__CSP_NONCE__", CSP_NONCE)
            .replace("__LOTTIE_JS__", _descompacta(LOTTIE_JS_B64).decode("utf-8")))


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

    def add(ev, ts, src, onde=""):
        if ts and ts > 0:
            ev.append((ts, src, onde))

    def fechar(ev):
        ev = [e for e in ev if e[0] > 0]
        if not ev:
            return {"ts": None, "src": "", "now": False, "onde": "", "ev": []}
        ev.sort(key=lambda e: e[0], reverse=True)
        ts, src, onde = ev[0]
        evidencias = [{"ts": int(min(e[0], agora)), "src": e[1], "onde": e[2]} for e in ev[:5]]
        return {"ts": int(min(ts, agora)), "src": src, "now": any(e[1] == "em execução" for e in ev),
                "onde": onde or "", "ev": evidencias}

    for p in dados["pacman"]:
        if not p["app"]:
            continue
        ev = []
        if any(b[:15] in rodando for b in p["bins"]):
            add(ev, agora, "em execução", "processo em execução")
        for i in p["ids"]:
            if i in kde:
                add(ev, kde[i], "atalhos do KDE", i)
        for b in p["bins"]:
            if b in hist:
                add(ev, hist[b], "histórico do terminal", shutil.which(b) or b)
        for n in _nomes_candidatos(p):
            for chave in ("cfg", "cache", "share", "state", "home"):
                m = mapas[chave]
                cam = m.get(n)
                if cam:
                    add(ev, mt(cam), "arquivos do aplicativo", cam)
                elif len(n) >= 4:
                    for k, v in m.items():
                        if k.startswith(n):
                            add(ev, mt(v), "arquivos do aplicativo", v)
            rc = mapas["cfg"].get(n + "rc")
            if rc:
                add(ev, mt(rc), "configurações do aplicativo", rc)
        if not ev and atime_ok:
            for b in p["bins"]:
                exe = shutil.which(b)
                if exe:
                    try:
                        add(ev, os.stat(exe).st_atime, "acesso ao programa", exe)
                    except OSError:
                        pass
        res["pacman:" + p["name"]] = fechar(ev)

    for f in dados["flatpak"]:
        if f["kind"] != "app":
            continue
        ev = []
        if f["id"] in flat_rodando:
            add(ev, agora, "em execução", "processo em execução")
        if f["id"] + ".desktop" in kde:
            add(ev, kde[f["id"] + ".desktop"], "atalhos do KDE", f["id"] + ".desktop")
        cam = HOME / ".var/app" / f["id"]
        if cam.is_dir():
            add(ev, mt(str(cam), limite=3000, prof=3), "arquivos do aplicativo", str(cam))
        res["flatpak:" + f["id"]] = fechar(ev)

    for m in dados["manual"]:
        ev = []
        if m["path"] and _processos_do_programa([m["path"]]):
            add(ev, agora, "em execução", "processo em execução")
        if m["id"] in kde:
            add(ev, kde[m["id"]], "atalhos do KDE", m["id"])
        res["manual:" + m["id"]] = fechar(ev)

    # Dependências: o uso é herdado dos aplicativos que precisam delas.
    for p in dados["pacman"]:
        if p["app"]:
            continue
        apps = p.get("apps_usando") or []
        evs = [res.get("pacman:" + a) for a in apps]
        now = any(e and e.get("now") for e in evs)
        ts = max((e.get("ts") for e in evs if e and e.get("ts")), default=None)
        onde = ""
        if apps:
            for a in apps:
                ea = res.get("pacman:" + a) or {}
                if ea.get("onde"):
                    onde = ea["onde"]
                    break
        src = ("usado por " + ", ".join(apps[:3]) + ("..." if len(apps) > 3 else "")) if apps else ""
        res["pacman:" + p["name"]] = {"ts": ts, "src": src, "now": now, "onde": onde,
                                      "ev": [], "via": apps[:8], "nvia": len(apps)}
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
LIXO_WEAK_N = 80
LIXO_NODE_MIN = 20 << 20
LIXO_INCOMPLETO = (".part", ".crdownload", ".download", ".partial", ".!qb", ".aria2")
LIXO_TEMP = (".swp", ".swo", ".tmp", "~")
LIXO_INSTALADOR = (".deb", ".rpm", ".msi", ".exe", ".pkg.tar.zst", ".pkg.tar.xz")
# pastas de jogos/Wine: nunca sugerir nada de lá (links e pastas "estranhas" fazem parte do prefixo)
LIXO_SKIP = ("dosdevices", "drive_c", "compatdata", "pfx", "steamapps", "faugus", "wine", "proton",
             "prefix", "bottles", "lutris", "heroic")
_LIXO_SKIP_EXACT = frozenset(LIXO_SKIP)
BIG_MIN = 1 << 20
OLD_MIN = 50 << 20
OLD_DIAS = 180
DUP_MIN = 10 << 20
DUP_MAX = 200000
HASH_CACHE_PATH = DATA_DIR / "hash-cache.json"
HASH_CACHE_MAX = 8000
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


def _cache_antigo(tamanho, ultima_atividade, agora):
    """Critério conservador: >=100 MiB e sem atividade por pelo menos 30 dias."""
    return tamanho >= (100 << 20) and ultima_atividade > 0 and agora - ultima_atividade >= 30 * 86400


def _cache_targets():
    """Diretórios de cache conhecidos; candidatos são apenas sinalizados para revisão."""
    candidatos = [
        HOME / ".cache/yay", HOME / ".cache/paru", HOME / ".cache/pip",
        HOME / ".cache/uv", HOME / ".cache/mesa_shader_cache",
        HOME / ".cache/mesa_shader_cache_db", HOME / ".cache/fontconfig",
        HOME / ".cache/thumbnails", HOME / ".cache/mozilla",
        HOME / ".cache/BraveSoftware", HOME / ".cache/google-chrome",
        HOME / ".cache/chromium", HOME / ".cache/electron",
        HOME / ".cache/JetBrains", HOME / ".npm/_cacache",
        HOME / ".cargo/registry/cache", HOME / ".gradle/caches",
        HOME / "go/pkg/mod/cache/download",
        HOME / ".nv/GLCache", HOME / ".nv/ComputeCache",
    ]
    candidatos.extend(Path(p) for p in glob.glob(str(HOME / ".var/app/*/cache")))
    try:
        candidatos.extend(Path(p) for p in steam_shader_caches())
    except Exception:
        pass
    return {str(p) for p in candidatos if p.is_dir() and not p.is_symlink()}


def _download_dirs():
    dirs = []
    p = PASTAS.get("dir:downloads", {}).get("path")
    for cand in (p, str(HOME / "Downloads"), str(HOME / "Transferências")):
        if cand and cand != str(HOME) and cand != "/" and cand not in dirs:
            dirs.append(cand)
    return tuple(dirs)


def _segmento_skip_lixo(nome):
    nl = nome.lower()
    return nl in _LIXO_SKIP_EXACT or nl.startswith((".wine", "wine-", "proton-"))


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
        self.dirs_vistos = set()
        self.tipos = {}
        self.por_tipo = {}
        self.big, self.old, self.cands = [], [], []
        self.cands_by_size = {}
        self.dup_truncated = False
        self.lixo = []
        self.lixo_fraco = []
        self.cache_roots = _cache_targets()
        self.cache_latest = {p: 0.0 for p in self.cache_roots}
        self.download_dirs = _download_dirs()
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
    """Outros discos, bind mounts e sistemas de arquivos virtuais dentro da raiz (não entram na varredura)."""
    montagens = []
    try:
        with open("/proc/mounts") as f:
            for ln in f:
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
    excl = {mnt for dev, mnt, fs in montagens
            if mnt != raiz_n and mnt.startswith(prefixo) and (fs not in REAIS or dev != dev_raiz)}

    # Detecta bind mounts e montagens sobrepostas de subvolumes Btrfs no mesmo dispositivo.
    try:
        info = []
        with open("/proc/self/mountinfo") as f:
            for ln in f:
                if " - " not in ln:
                    continue
                esq, dir_ = ln.split(" - ", 1)
                ep = esq.split()
                dp = dir_.split()
                if len(ep) >= 5 and len(dp) >= 2:
                    majmin = ep[2]
                    fs_root = ep[3].replace("\\040", " ")
                    mnt = ep[4].replace("\\040", " ")
                    fs = dp[0]
                    info.append((majmin, fs_root, mnt, fs))
        donos_i = [x for x in info if raiz_n == x[2] or (raiz_n + "/").startswith(x[2].rstrip("/") + "/")]
        dono_i = max(donos_i, key=lambda x: len(x[2])) if donos_i else None
        if dono_i:
            maj_raiz, root_raiz = dono_i[0], dono_i[1]
            for majmin, fs_root, mnt, fs in info:
                if mnt == raiz_n or not mnt.startswith(prefixo) or mnt in excl:
                    continue
                if mnt.startswith(("/run/timeshift", "/var/lib/docker", "/var/lib/containers")):
                    excl.add(mnt)
                    continue
                if majmin == maj_raiz and fs in REAIS:
                    if fs_root == "/" and root_raiz != "/":
                        excl.add(mnt)
                    elif fs_root == root_raiz or fs_root.startswith(root_raiz.rstrip("/") + "/"):
                        excl.add(mnt)
    except OSError:
        pass
    return excl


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
    # Itens com tamanho > 0 têm heap próprio; itens de 0 bytes (pastas vazias/atalhos) vão em fila separada.
    if item[0] <= 0 and hasattr(ctx, "lixo_fraco"):
        if len(ctx.lixo_fraco) < LIXO_WEAK_N:
            ctx.lixo_fraco.append(item)
        return
    _heap_push(ctx.lixo, item, LIXO_N)


def _motivo_lixo(nome, caminho, st, agora, download_dirs=()):
    n = nome.lower()
    dias = (agora - st.st_mtime) / 86400
    if n.endswith(LIXO_INCOMPLETO) and dias >= 3:
        return ("Download incompleto", False)
    if n.endswith("~") and dias >= 14:
        return ("Cópia de backup temporária (~)", True)
    if n.endswith((".swp", ".swo", ".tmp")) and dias >= 14:
        return ("Arquivo temporário esquecido", False)
    if nome.startswith(("core", "hs_err_pid")) and (re.fullmatch(r"core(\.\d+)?", nome) or re.fullmatch(r"hs_err_pid\d+\.log", nome)):
        return ("Relatório de travamento", False)
    if n.endswith(LIXO_INSTALADOR) and download_dirs and any(
            caminho == d or caminho.startswith(d.rstrip("/") + "/") for d in download_dirs) \
            and dias >= (60 if n.endswith((".exe", ".msi")) else 30):
        return ("Instalador antigo (já instalou?)", True)
    return None


def _lixo_flatpak(ctx):
    # dados de apps Flatpak que já foram desinstalados (~/.var/app/<id> ficou para trás)
    if not tem("flatpak"):
        return
    try:
        r = subprocess.run(["flatpak", "list", "--columns=application"],
                           capture_output=True, text=True, timeout=30, env=ENV)
    except (OSError, subprocess.TimeoutExpired):
        return
    if r.returncode != 0:
        return
    instalados = {l.strip() for l in r.stdout.splitlines() if re.fullmatch(r"[A-Za-z0-9_.-]+", l.strip())}
    base = HOME / ".var/app"
    if not base.is_dir():
        return
    try:
        candidatos = [e for e in os.scandir(base)
                      if e.is_dir(follow_symlinks=False) and e.name not in instalados
                      and re.fullmatch(r"[A-Za-z0-9_-]+(\.[A-Za-z0-9_-]+)+", e.name)]
        # Se flatpak list voltou vazio mas há vários diretórios em ~/.var/app,
        # evita sugerir tudo em caso de retorno anômalo do comando.
        if not instalados and len(candidatos) > 1:
            return
        for e in candidatos:
            if SCAN_CANCEL.is_set():
                raise Cancelado()
            # Confirma com `flatpak info` antes de sugerir remoção como sobra.
            try:
                chk = subprocess.run(["flatpak", "info", e.name],
                                     capture_output=True, text=True, timeout=10, env=ENV)
                if chk.returncode == 0:
                    continue
            except (OSError, subprocess.TimeoutExpired):
                continue
            _lixo_add(ctx, (tamanho_dir(e.path), e.path, e.stat(follow_symlinks=False).st_mtime,
                            "Dados de app Flatpak já desinstalado", True))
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
                        if e.is_dir() and not e.is_symlink():
                            if e.path not in ctx.excl and e.name != ".snapshots":
                                pilha.append(e.path)
                            continue
                    except OSError:
                        continue
                    ctx.n_cont += 1
        except OSError:
            pass


def _varrer(path, nome, prof, ctx):
    """Percorre a árvore de pastas de forma iterativa. Devolve (tamanho em disco, nó enxuto)."""
    raiz_pula = any(_segmento_skip_lixo(part) for part in Path(path).parts if part not in ("/", ""))
    raiz_frame = {
        "path": path, "nome": nome, "prof": prof,
        "pula": raiz_pula, "cache_root": None,
        "total": 0, "soltos": 0, "n_ent": 0, "filhos": [],
        "parent": None, "dir_mtime": ctx.agora, "ok": True,
    }
    pilha = [("enter", raiz_frame)]
    dirs_vistos = getattr(ctx, "dirs_vistos", set())
    dl_dirs = getattr(ctx, "download_dirs", ())
    cands_by_size = getattr(ctx, "cands_by_size", None)
    resultado_raiz = (0, {"n": nome, "s": 0, "c": [], "r": 0, "l": 0})
    home_str = str(HOME)

    while pilha:
        fase, frame = pilha.pop()
        cur_path = frame["path"]
        if fase == "enter":
            if SCAN_CANCEL.is_set():
                raise Cancelado()
            try:
                st_d = os.stat(cur_path, follow_symlinks=False)
                chave_d = (st_d.st_dev, st_d.st_ino)
                if chave_d in dirs_vistos:
                    continue
                dirs_vistos.add(chave_d)
                frame["dir_mtime"] = st_d.st_mtime
            except OSError:
                ctx.erros += 1
                frame["ok"] = False
                pilha.append(("exit", frame))
                continue

            ctx.cur = cur_path
            ctx.dirs += 1
            ctx.prog.amostrar()
            active_cache = cur_path if cur_path in ctx.cache_roots else frame["cache_root"]
            children = []

            try:
                it = os.scandir(cur_path)
            except OSError:
                ctx.erros += 1
                frame["ok"] = False
                pilha.append(("exit", frame))
                continue

            with it:
                for e in it:
                    frame["n_ent"] += 1
                    if (frame["n_ent"] & 255) == 0:
                        if SCAN_CANCEL.is_set():
                            raise Cancelado()
                        ctx.cur = e.path
                        ctx.prog.amostrar()
                    try:
                        eh_dir = e.is_dir(follow_symlinks=False)
                    except OSError:
                        continue
                    if eh_dir:
                        if e.path in ctx.excl or e.name == ".snapshots":
                            continue
                        if frame["prof"] >= 160:
                            ctx.erros += 1
                            continue
                        child_pula = (frame["pula"] or e.name.startswith(".")
                                      or e.name == "node_modules" or _segmento_skip_lixo(e.name))
                        children.append({
                            "path": e.path, "nome": e.name, "prof": frame["prof"] + 1,
                            "pula": child_pula, "cache_root": active_cache,
                            "total": 0, "soltos": 0, "n_ent": 0, "filhos": [],
                            "parent": frame, "dir_mtime": ctx.agora, "ok": True,
                        })
                        continue

                    ctx.files += 1
                    if e.path in ctx.excl:
                        continue
                    try:
                        st = e.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    if active_cache and st.st_mtime > ctx.cache_latest.get(active_cache, 0.0):
                        ctx.cache_latest[active_cache] = st.st_mtime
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
                    frame["total"] += tam
                    frame["soltos"] += tam
                    tipo = EXT2TIPO.get(os.path.splitext(e.name)[1][1:].lower(), "outros")
                    acc = ctx.tipos.get(tipo)
                    if acc is None:
                        ctx.tipos[tipo] = [tam, 1]
                    else:
                        acc[0] += tam
                        acc[1] += 1
                    if not frame["pula"] and not e.name.startswith("."):
                        if regular:
                            mot = _motivo_lixo(e.name, e.path, st, ctx.agora, dl_dirs)
                            if mot:
                                _lixo_add(ctx, (tam, e.path, st.st_mtime, mot[0], mot[1]))
                        elif not os.path.exists(e.path):
                            _lixo_add(ctx, (0, e.path, st.st_mtime,
                                            "Atalho quebrado (aponta para algo que não existe mais)", True))
                    if regular:
                        _heap_push(ctx.por_tipo.setdefault(tipo, []), (tam, e.path, st.st_mtime), TIPO_N)
                        if tam >= ctx.big_min:
                            _heap_push(ctx.big, (tam, e.path, st.st_mtime), BIG_N)
                            if tam >= ctx.old_min and st.st_mtime < ctx.t_old:
                                _heap_push(ctx.old, (tam, e.path, st.st_mtime), OLD_N)
                        if ctx.dup and st.st_size >= ctx.dup_min:
                            if cands_by_size is not None:
                                sz = st.st_size
                                prev = cands_by_size.get(sz)
                                if prev is None:
                                    if len(cands_by_size) < DUP_MAX:
                                        cands_by_size[sz] = e.path
                                    else:
                                        ctx.dup_truncated = True
                                elif isinstance(prev, str):
                                    cands_by_size[sz] = [prev, e.path]
                                else:
                                    prev.append(e.path)
                            elif len(ctx.cands) < DUP_MAX:
                                ctx.cands.append((st.st_size, e.path))

            pilha.append(("exit", frame))
            for ch in reversed(children):
                pilha.append(("enter", ch))
        else:
            total = frame["total"]
            soltos = frame["soltos"]
            filhos = frame["filhos"]
            parent = frame["parent"]
            if frame["ok"]:
                if (frame["nome"] == "node_modules" and parent and not parent["pula"]
                        and total >= LIXO_NODE_MIN):
                    pkg_json = os.path.join(parent["path"], "package.json")
                    try:
                        mp = os.stat(pkg_json).st_mtime
                        has_pkg = True
                    except OSError:
                        mp = ctx.agora
                        has_pkg = False
                    if has_pkg and ctx.agora - max(frame["dir_mtime"], mp) > 60 * 86400:
                        _lixo_add(ctx, (total, cur_path, frame["dir_mtime"],
                                        "Dependências de projeto parado (o npm baixa de novo)", True))
                if cur_path in ctx.cache_roots:
                    ultima = max(frame["dir_mtime"], ctx.cache_latest.get(cur_path, 0.0))
                    if _cache_antigo(total, ultima, ctx.agora):
                        _lixo_add(ctx, (total, cur_path, ultima,
                                        "Cache conhecido grande sem atividade há 30+ dias (revisar antes de limpar)", True))
                if (frame["n_ent"] == 0 and not frame["pula"] and frame["prof"] >= 2
                        and os.path.dirname(cur_path) != home_str):
                    if ctx.agora - frame["dir_mtime"] > 30 * 86400:
                        _lixo_add(ctx, (0, cur_path, frame["dir_mtime"], "Pasta vazia", True))
            filhos.sort(key=lambda x: -x["s"])
            mant = [f for f in filhos[:12] if f["s"] >= (1 << 20)]
            resto = total - soltos - sum(f["s"] for f in mant)
            nodo = {"n": frame["nome"], "s": total, "c": mant, "r": max(0, resto), "l": soltos}
            if parent is not None:
                parent["total"] += total
                parent["filhos"].append(nodo)
            else:
                resultado_raiz = (total, nodo)
    return resultado_raiz


def _hash_arquivo(path, limite, contador, lock=None):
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
            if lock is not None:
                with lock:
                    contador[0] += len(b)
                    SCAN["fase"]["prog"].amostrar()
            else:
                contador[0] += len(b)
                SCAN["fase"]["prog"].amostrar()
        if limite is None:
            try:
                os.posix_fadvise(f.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)
            except (AttributeError, OSError):
                pass
    return h.digest()


def _hash_amostra(path, tam, contador, lock=None):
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
            if lock is not None:
                with lock:
                    contador[0] += len(b)
                    SCAN["fase"]["prog"].amostrar()
            else:
                contador[0] += len(b)
                SCAN["fase"]["prog"].amostrar()
    return h.digest()


def _disco_rotacional(raiz):
    try:
        st_dev = os.stat(raiz).st_dev
        maj, min_ = os.major(st_dev), os.minor(st_dev)
        if maj == 0:
            return False
        for rel in (f"/sys/dev/block/{maj}:{min_}/queue/rotational",
                    f"/sys/dev/block/{maj}:{min_}/../queue/rotational"):
            try:
                with open(rel) as f:
                    return f.read().strip() == "1"
            except OSError:
                continue
    except OSError:
        pass
    return False


def _ler_hash_cache():
    d = _ler_json(HASH_CACHE_PATH, {})
    items = d.get("items") if isinstance(d, dict) else None
    if not isinstance(items, dict):
        return {}
    out = {}
    for k, v in items.items():
        if isinstance(k, str) and isinstance(v, list) and len(v) == 2 and isinstance(v[1], str):
            out[k] = [float(v[0]), v[1]]
    return out


def _gravar_hash_cache(cache):
    if len(cache) > HASH_CACHE_MAX:
        top = sorted(cache.items(), key=lambda kv: kv[1][0], reverse=True)[:HASH_CACHE_MAX]
        cache = dict(top)
    try:
        _gravar_json(HASH_CACHE_PATH, {"v": 1, "items": cache})
    except OSError:
        pass


def _assinatura_extents(path):
    """Retorna (st_dev, extents) se o FS suportar FIEMAP completo; senão None."""
    FS_IOC_FIEMAP = 0xC020660B
    FIEMAP_EXTENT_LAST = 0x1
    FIEMAP_EXTENT_DATA_INLINE = 0x200
    max_ext = 32
    try:
        with open(path, "rb", buffering=0) as f:
            st = os.fstat(f.fileno())
            buf = bytearray(32 + max_ext * 56)
            struct.pack_into("QQII", buf, 0, 0, 1 << 60, 0, max_ext)
            fcntl.ioctl(f.fileno(), FS_IOC_FIEMAP, buf)
            mapped = struct.unpack_from("I", buf, 20)[0]
            if mapped == 0 or mapped >= max_ext:
                return None
            exts = []
            for i in range(mapped):
                off = 32 + i * 56
                logical, physical, length, flags = struct.unpack_from("QQQ16xI", buf, off)
                if (flags & FIEMAP_EXTENT_DATA_INLINE) or physical == 0:
                    return None
                exts.append((logical, physical, length))
                if i == mapped - 1 and not (flags & FIEMAP_EXTENT_LAST):
                    return None
            return (st.st_dev, tuple(exts))
    except OSError:
        return None


def _filtrar_reflinks(ps):
    """Remove cópias CoW/reflink (que compartilham exatamente os mesmos blocos físicos no disco)."""
    if len(ps) < 2:
        return ps
    vistos = set()
    saida = []
    for i, p in enumerate(ps):
        sig = _assinatura_extents(p)
        if sig is None:
            if i == 0:
                return ps
            saida.append(p)
            continue
        if sig in vistos:
            continue
        vistos.add(sig)
        saida.append(p)
    return saida


_DUP_SKIP_RE = re.compile(
    r"(/compatdata/[^/]+/pfx/|/drive_c/windows/|/compatibilitytools\.d/"
    r"|/bottles/runners/|/heroic/tools/|/lutris/runners/|/steamapps/common/Proton"
    r"|/umu/|/steamrt\d*/|/SteamLinuxRuntime)",
    re.I,
)


def _achar_duplicados(ctx, fase):
    por_tam = {}
    cands_by_size = getattr(ctx, "cands_by_size", None)
    if isinstance(cands_by_size, dict) and cands_by_size:
        for tam, v in cands_by_size.items():
            if isinstance(v, list) and len(v) > 1:
                limpos = [p for p in v if not _DUP_SKIP_RE.search(p)]
                if len(limpos) > 1:
                    por_tam[tam] = limpos
        cands_by_size.clear()
    for tam, p in getattr(ctx, "cands", []):
        if not _DUP_SKIP_RE.search(p):
            por_tam.setdefault(tam, []).append(p)
    ctx.cands = []
    grupos = [(t, ps) for t, ps in por_tam.items() if len(ps) > 1]
    cont = [0]
    lock_c = threading.Lock()
    workers = 1 if _disco_rotacional(ctx.raiz) else 4
    fase["sub"] = "triagem rápida"
    fase["prog"] = Prog(lambda: (cont[0], sum(len(ps) for _, ps in grupos) * 65536 * 3))
    sub = {}
    tarefas_amostra = [(t, p) for t, ps in grupos for p in ps]
    if workers > 1 and len(tarefas_amostra) > 1:
        with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
            futs = {pool.submit(_hash_amostra, p, t, cont, lock_c): (t, p) for t, p in tarefas_amostra}
            for fut in concurrent.futures.as_completed(futs):
                if SCAN_CANCEL.is_set():
                    raise Cancelado()
                t, p = futs[fut]
                try:
                    h = fut.result()
                    sub.setdefault((t, h), []).append(p)
                except Cancelado:
                    raise
                except OSError:
                    continue
    else:
        for t, p in tarefas_amostra:
            try:
                sub.setdefault((t, _hash_amostra(p, t, cont)), []).append(p)
            except OSError:
                continue

    cand2 = [(k[0], ps) for k, ps in sub.items() if len(ps) > 1]
    total_b = sum(t * len(ps) for t, ps in cand2)
    cont2 = [0]
    fase["sub"] = "conferindo o conteúdo"
    fase["prog"] = Prog(lambda: (cont2[0], total_b))
    hash_cache = _ler_hash_cache()
    cache_sujo = False
    agora_ts = time.time()
    iguais = {}
    a_ler = []
    for t, ps in cand2:
        for p in ps:
            try:
                st = os.lstat(p)
                ckey = f"{st.st_dev}:{st.st_ino}:{st.st_size}:{st.st_mtime_ns}"
            except OSError:
                continue
            hit = hash_cache.get(ckey)
            if hit is not None:
                try:
                    digest = bytes.fromhex(hit[1])
                    hit[0] = agora_ts
                    iguais.setdefault((t, digest), []).append(p)
                    with lock_c:
                        cont2[0] += t
                        SCAN["fase"]["prog"].amostrar()
                    continue
                except ValueError:
                    pass
            a_ler.append((t, p, ckey))

    if a_ler:
        if workers > 1 and len(a_ler) > 1:
            with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
                futs = {pool.submit(_hash_arquivo, p, None, cont2, lock_c): (t, p, ckey) for t, p, ckey in a_ler}
                for fut in concurrent.futures.as_completed(futs):
                    if SCAN_CANCEL.is_set():
                        raise Cancelado()
                    t, p, ckey = futs[fut]
                    try:
                        digest = fut.result()
                        iguais.setdefault((t, digest), []).append(p)
                        hash_cache[ckey] = [agora_ts, digest.hex()]
                        cache_sujo = True
                    except Cancelado:
                        raise
                    except OSError:
                        continue
        else:
            for t, p, ckey in a_ler:
                try:
                    digest = _hash_arquivo(p, None, cont2)
                    iguais.setdefault((t, digest), []).append(p)
                    hash_cache[ckey] = [agora_ts, digest.hex()]
                    cache_sujo = True
                except OSError:
                    continue

    if cache_sujo:
        _gravar_hash_cache(hash_cache)

    res = []
    for (t, _), ps in iguais.items():
        ps = [p for p in sorted(ps) if os.path.exists(p)]
        ps = _filtrar_reflinks(ps)
        if len(ps) > 1:
            res.append((t, ps))
    res.sort(key=lambda g: -g[0] * (len(g[1]) - 1))
    return res


_PASTAS_SENSIVEIS_TOP = frozenset({".ssh", ".gnupg", ".pki", ".kube", ".aws", ".password-store"})
_PASTAS_SENSIVEIS_SUB = (
    ".local/share/keyrings",
    ".local/share/linux-clean-space",
    ".docker/config.json",
    ".netrc",
    ".git-credentials",
)


def _caminho_sensivel_usuario(ap):
    home = os.path.realpath(str(HOME))
    data_real = os.path.realpath(str(DATA_DIR))
    ap_n = os.path.normpath(ap)
    if ap_n == home or ap_n == data_real or ap_n.startswith(data_real + "/"):
        return True
    for info in PASTAS.values():
        p_real = os.path.realpath(info["path"])
        if ap_n == p_real:
            return True
    if ap_n.startswith(home + "/"):
        rel = ap_n[len(home) + 1:]
        primeiro = rel.split("/", 1)[0]
        if primeiro in _PASTAS_SENSIVEIS_TOP:
            return True
        if any(rel == sub or rel.startswith(sub + "/") for sub in _PASTAS_SENSIVEIS_SUB):
            return True
    return False


def motivo_bloqueio(path, _pai_cache=None):
    """None = dá para mover para a lixeira (se preciso, liberando a escrita de itens que são seus).
    Caso contrário devolve (codigo, explicação em português)."""
    try:
        if not os.path.isabs(path):
            return ("invalido", "Caminho inválido.")
        ap = os.path.abspath(path)
        if _eh_caminho_sistema(ap):
            return ("sistema", "Arquivo do sistema: o app não mexe nisso. Use o gerenciador de pacotes ou o terminal como administrador.")
        if _caminho_sensivel_usuario(ap):
            return ("sensivel", "Pasta sensível (chaves, senhas ou pasta principal): protegida pelo app.")
        home = str(HOME)
        if ap.startswith(home + "/.local/share/Trash/"):
            return ("lixeira", "Este item já está na lixeira.")
        if any(part == ".Trash" or part.startswith(".Trash-") for part in Path(ap).parts):
            return ("lixeira", "Este item já está na lixeira.")
        pai = os.path.dirname(ap)
        pai_real = os.path.realpath(pai)
        ap_via_pai = os.path.join(pai_real, os.path.basename(ap))
        st = os.lstat(ap)
        eh_link = stat.S_ISLNK(st.st_mode)
        rp = ap_via_pai if eh_link else os.path.realpath(ap)
        if _eh_caminho_sistema(ap_via_pai) or _eh_caminho_sistema(rp):
            return ("sistema", "Arquivo do sistema: o app não mexe nisso. Use o gerenciador de pacotes ou o terminal como administrador.")
        if _caminho_sensivel_usuario(ap_via_pai) or _caminho_sensivel_usuario(rp):
            return ("sensivel", "Pasta sensível (chaves, senhas ou pasta principal): protegida pelo app.")
        if rp.startswith(os.path.realpath(home) + "/.local/share/Trash/"):
            return ("lixeira", "Este item já está na lixeira.")
        if st.st_uid != UID:
            return ("outro_dono", "Pertence a outro usuário (em geral o root): você não tem permissão para movê-lo.")
        if _pai_cache is not None and pai in _pai_cache:
            pai_ok = _pai_cache[pai]
        else:
            pai_ok = True
            if not os.access(pai, os.W_OK | os.X_OK):
                # a pasta é somente-leitura: se for sua, dá para liberar a escrita só durante a operação
                pai_ok = (os.stat(pai).st_uid == UID)
            if _pai_cache is not None:
                _pai_cache[pai] = pai_ok
        if not pai_ok:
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
    pai_cache = {}

    def _lib(p):
        b = motivo_bloqueio(p, _pai_cache=pai_cache)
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
        d = {"p": p, "t": ok, "m": m, "nome": os.path.basename(p),
             "pasta": os.path.dirname(p) or "/"}
        if x:
            d["x"] = x
        return d

    def _lixo_item(x):
        t, p, m, w = x[:4]
        d = dict(item(t, p, m), w=w)
        if len(x) > 4 and x[4]:
            d["r"] = True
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
    lixo_itens = sorted(ctx.lixo, reverse=True) + sorted(
        getattr(ctx, "lixo_fraco", []), key=lambda x: (-x[2], x[1]))
    return {"scope": cfg["key"], "label": cfg["label"], "root": cfg["raiz"], "home": str(HOME),
            "quando": int(time.time()), "seg": round(seg, 1), "arquivos": ctx.files, "pastas": ctx.dirs,
            "bytes": ctx.bytes, "erros": ctx.erros, "arvore": arvore,
            "limites": {"dup_min_mb": ctx.dup_min >> 20, "big_min_mb": ctx.big_min >> 20,
                        "old_min_mb": ctx.old_min >> 20, "old_dias": ctx.old_dias},
            "lixo": [_lixo_item(x) for x in lixo_itens],
            "big": [item(*x) for x in sorted(ctx.big, reverse=True)],
            "old": [item(*x) for x in sorted(ctx.old, reverse=True)],
            "tipos": tipos, "dup_ran": dups is not None,
            "tipo_arqs": {k: [item(t, p, m) for t, p, m in sorted(v, reverse=True)]
                          for k, v in ctx.por_tipo.items()},
            "dups": {"grupos": grupos, "desperdicio": desperdicio, "total_grupos": len(dups or []),
                     "outros_grupos": max(0, len(dups or []) - len(grupos)),
                     "outros_desperdicio": outros_desc,
                     "total_arqs": sum(len(ps) for _, ps in (dups or [])),
                     "truncado": bool(getattr(ctx, "dup_truncated", False))}}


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
    t0 = time.monotonic()
    try:
        hist = ler_hist().get(key)
        cfg_l = ler_config()
        excl = set(montagens_excluidas(raiz)) | set(cfg_l.get("exclusoes", [])) | lixeira_caminhos()
        ctx = Ctx(raiz, excl, cfg["dup"], cfg.get("limites") or cfg_l.get("limites"))
        # Uma única passagem: a antiga contagem inicial percorria toda a pasta
        # pessoal e depois repetia o percurso completo para analisar os arquivos.
        # Na primeira execução mostramos progresso indeterminado + contadores reais.
        nomes = ["Verificando arquivos"] + (["Procurando duplicados"] if cfg["dup"] else [])
        SCAN.update({"fases": nomes, "ctx": ctx})
        if hist and hist.get("files"):
            ctx.total_files = hist["files"]
        elif cfg["tipo"] == "disk" and cfg.get("usado"):
            ctx.total_bytes = cfg["usado"]
        ctx.prog = Prog(ctx.medir)
        SCAN["fase"] = {"i": 0, "nome": "Verificando arquivos", "sub": "análise em passagem única",
                        "prog": ctx.prog, "varrer": True}

        t_v = time.monotonic()
        _, arvore = _varrer(raiz, raiz, 0, ctx)
        ctx.t_varrer = time.monotonic() - t_v
        if cfg["tipo"] == "home":
            _lixo_flatpak(ctx)
        dups = None
        if cfg["dup"]:
            fase = {"i": 1, "nome": "Procurando duplicados", "sub": "", "prog": Prog(lambda: (0, None))}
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


def _esquecer_muitos_no_resultado(paths):
    """Remove um lote de itens dos resultados em memória e grava o arquivo salvo uma única vez."""
    dados = RESULTADO.get("dados")
    if not isinstance(dados, dict):
        return {}
    removidos = set(paths)
    if not removidos:
        dups = dados.get("dups") or {}
        return {"grupos": len(dups.get("grupos", [])), "desperdicio": int(dups.get("desperdicio", 0)),
                "total_grupos": int(dups.get("total_grupos", 0)),
                "total_arqs": int(dups.get("total_arqs", 0))}
    for chave in ("lixo", "big", "old"):
        dados[chave] = [x for x in dados.get(chave, []) if x.get("p") not in removidos]
    for k, v in list((dados.get("tipo_arqs") or {}).items()):
        dados["tipo_arqs"][k] = [x for x in v if x.get("p") not in removidos]
    dups = dados.setdefault("dups", {"grupos": []})
    grupos = []
    for g in dups.get("grupos", []):
        antes_arqs = g.get("arqs", [])
        depois_arqs = [a for a in antes_arqs if a.get("p") not in removidos]
        qtd_rem = len(antes_arqs) - len(depois_arqs)
        n = int(g.get("n", len(antes_arqs)))
        if qtd_rem > 0:
            rem_efetivos = min(qtd_rem, max(0, n - 1))
            dups["desperdicio"] = max(0, int(dups.get("desperdicio", 0)) - int(g.get("size", 0)) * rem_efetivos)
            n = max(0, n - qtd_rem)
            dups["total_arqs"] = max(0, int(dups.get("total_arqs", 0)) - qtd_rem)
        g["arqs"] = depois_arqs
        g["n"] = n
        g["mais"] = max(0, n - len(depois_arqs))
        if n > 1:
            grupos.append(g)
        elif qtd_rem > 0:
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


def _esquecer_no_resultado(path):
    """Remove o item dos resultados em memória e do arquivo salvo (depois de ir para a lixeira)."""
    return _esquecer_muitos_no_resultado([path])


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
        with open("/proc/mounts", encoding="utf-8", errors="replace") as fh:
            linhas = fh.read().splitlines()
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
        res = []
        for b in bases:
            try:
                if (b / "files").is_dir() and (b / "info").is_dir():
                    res.append(b)
            except OSError:
                continue
        return res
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


def _trash_destino(path, forcar_home=False):
    """Escolhe a lixeira do mesmo sistema de arquivos e cria files/ e info/."""
    alvo = Path(os.path.abspath(path))
    try:
        mesmo_home = os.stat(alvo).st_dev == os.stat(HOME).st_dev
    except OSError:
        mesmo_home = False
    if forcar_home or mesmo_home:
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


def _historico_lixeira_add_muitos(itens):
    if not itens:
        return
    h = _ler_json(TRASH_HIST, [])
    if not isinstance(h, list):
        h = []
    agora_t = int(time.time())
    for orig, trash, info, size, scope, gid in itens:
        h.append({"id": _trash_id(info), "orig": str(orig), "trash": str(trash), "info": str(info),
                  "size": int(size), "t": agora_t, "scope": str(scope or ""), "gid": gid})
    try:
        _gravar_json(TRASH_HIST, h[-2000:])
    except OSError:
        pass


def _historico_lixeira_add(orig, trash, info, size, scope="", gid=None):
    _historico_lixeira_add_muitos([(orig, trash, info, size, scope, gid)])


def _validar_envio_lixeira(path):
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
        outras_vivas = [q for q in RESULT_GROUPS.get(gid, []) if q != path and os.path.lexists(q)]
        if (g and int(g.get("n", len(g.get("arqs", [])))) <= 1) or not outras_vivas:
            raise RuntimeError("Esta é a última cópia existente no disco: ela precisa ficar.")
    return gid


def _executar_envio_lixeira(path, forcar_home=False):
    base, files, info = _trash_destino(path, forcar_home=forcar_home)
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
    return dest, inf


def mover_limpeza_para_lixeira(path, forcar_home=False):
    """Move um item da limpeza da tela inicial para a lixeira do sistema.

    Diferente de mover_para_lixeira (verificação profunda), não exige o item
    estar na lista da última verificação: quem chama já validou a categoria.
    Devolve (destino, info, tamanho); levanta RuntimeError/OSError se não der.
    """
    ap = os.path.abspath(path)
    if not os.path.lexists(ap):
        raise RuntimeError("O item já não existe.")
    if _caminho_sensivel_usuario(ap):
        raise RuntimeError("Pasta sensível: protegida pelo app.")
    if _eh_caminho_sistema(ap) and not ap.startswith("/tmp/"):
        raise RuntimeError("Arquivo do sistema: o app não mexe nisso.")
    if any(part == ".Trash" or part.startswith(".Trash-") for part in Path(ap).parts):
        raise RuntimeError("Este item já está na lixeira.")
    if os.lstat(ap).st_uid != UID:
        raise RuntimeError("Pertence a outro usuário.")
    tamanho = _tamanho_lixeira(ap)
    dest, inf = _executar_envio_lixeira(ap, forcar_home=forcar_home)
    return dest, inf, tamanho


def _mover_para_lixeira_impl(path):
    gid = _validar_envio_lixeira(path)
    tamanho = _tamanho_lixeira(path)
    if DRY:
        return {"ok": True, "dry": True, "size": tamanho, "dups": None}
    dest, inf = _executar_envio_lixeira(path)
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


def mover_lote_para_lixeira(paths):
    """Move vários itens para a lixeira em uma única transação de histórico e resultado."""
    if not isinstance(paths, list) or not all(isinstance(p, str) for p in paths):
        raise RuntimeError("Lista de caminhos inválida.")
    unicos = list(dict.fromkeys(paths))[:1000]
    dados = RESULTADO.get("dados") or {}
    scope = dados.get("scope", "")
    movidos = []
    hist_itens = []
    erros = []
    freed = 0
    for p in unicos:
        try:
            gid = _validar_envio_lixeira(p)
            tamanho = _tamanho_lixeira(p)
            if DRY:
                freed += tamanho
                movidos.append(p)
                continue
            dest, inf = _executar_envio_lixeira(p)
            freed += tamanho
            movidos.append(p)
            hist_itens.append((p, dest, inf, tamanho, scope, gid))
            RESULT_PATHS.pop(p, None)
            if gid is not None and gid in RESULT_GROUPS:
                RESULT_GROUPS[gid] = [q for q in RESULT_GROUPS[gid] if q != p]
        except RuntimeError as e:
            erros.append({"path": p, "error": str(e)})
        except OSError as e:
            erros.append({"path": p, "error": _texto_erro_fs(e, p)})
    dups = None
    if not DRY and movidos:
        _historico_lixeira_add_muitos(hist_itens)
        dups = _esquecer_muitos_no_resultado(movidos)
        invalidar_tamanhos_caminhos(movidos)
    return {"ok": True, "dry": DRY, "moved": movidos, "count": len(movidos),
            "freed": freed, "errors": erros, "dups": dups,
            "itens": [{"id": _trash_id(inf), "orig": str(o), "trash": str(d), "size": int(t)}
                      for o, d, inf, t, _scope, _gid in hist_itens]}


def restaurar_lixeira(item_id, _entradas=None):
    item = next((x for x in (_entradas if _entradas is not None else lixeira_entradas())
                 if x["id"] == item_id), None)
    if not item:
        raise RuntimeError("Este item já não está na lixeira.")
    orig = os.path.abspath(item["orig"])
    if _eh_caminho_sistema(orig) or _caminho_sensivel_usuario(orig):
        raise RuntimeError("O local original não pode ser restaurado por aqui.")
    if os.path.lexists(orig):
        # pasta vazia recriada pelo app não bloqueia: ela sai e a da lixeira volta
        vazio = (os.path.isdir(orig) and not os.path.islink(orig)
                 and os.path.isdir(item["trash"]) and not os.path.islink(item["trash"])
                 and not os.listdir(orig))
        if not vazio:
            raise RuntimeError("Já existe um arquivo nesse local. Mova ou renomeie o outro antes de restaurar.")
        if not DRY:
            os.rmdir(orig)
    pai = os.path.dirname(orig)
    pai_real = os.path.realpath(pai)
    if pai != "/tmp" and (_eh_caminho_sistema(pai_real) or _caminho_sensivel_usuario(pai_real)):
        raise RuntimeError("A pasta original é protegida e não pode receber restauração por aqui.")
    if not os.path.isdir(pai):
        # pasta pai sumiu (ex.: o cache inteiro foi para a lixeira): recria
        if DRY:
            return {"ok": True, "dry": True, "path": orig}
        try:
            os.makedirs(pai, mode=0o755, exist_ok=True)
        except OSError:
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


def esvaziar_lixeira(ids=None, confirmacao=None):
    # Esvaziar TUDO é irreversível: exige a confirmação reforçada da tela
    # (digitar ESVAZIAR + segurar o botão). Itens selecionados não exigem.
    if ids is None and str(confirmacao or "").strip().upper() != "ESVAZIAR":
        raise RuntimeError("Confirmação reforçada necessária: digite ESVAZIAR e segure o botão.")
    total, erros = 0, []
    if ids is not None:
        alvo = {str(x) for x in ids if x}
        for item in lixeira_entradas():
            if item.get("id") not in alvo:
                continue
            p = Path(item["trash"])
            inf = Path(item["info"])
            try:
                total += int(item.get("size") or _tamanho_lixeira(p))
                if DRY:
                    continue
                if not p.is_symlink() and p.is_dir():
                    shutil.rmtree(p)
                elif p.exists() or p.is_symlink():
                    p.unlink()
            except OSError as exc:
                erros.append(f"{p.name}: {exc}")
                continue
            try:
                inf.unlink()
            except OSError:
                pass
        return {"freed": total, "erros": erros}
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
                if e.is_dir() and not e.is_symlink():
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
HELPER_BIN_HD = "/usr/lib/linux-clean-space/helper-hd"
HELPER_BIN_ISO = "/usr/lib/linux-clean-space/helper-iso"
MSG_SEM_HELPER = (
    "O auxiliar privilegiado do sistema não está instalado. "
    "Este recurso exige o pacote nativo (.pkg.tar.zst ou .deb); "
    "no AppImage ou rodando direto do código-fonte ele fica desativado por segurança."
)


def _helper_disponivel(caminho):
    return os.path.isfile(caminho) and os.access(caminho, os.X_OK)


def _novo_cancel_file(prefixo):
    _garantir_dir_privado(PRIVATE_TMP)
    return str(PRIVATE_TMP / f"{prefixo}-{secrets.token_hex(12)}")


def hd_listar():
    out = run(["lsblk", "-dnb", "-P", "-o", "NAME,SIZE,TYPE,ROTA,MODEL,TRAN,SERIAL,WWN"], 15)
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
                       "modelo": d.get("MODEL", "").strip(), "tran": d.get("TRAN", ""),
                       "serial": d.get("SERIAL", "").strip(), "wwn": d.get("WWN", "").strip()})
    return discos


HD_HIST = DATA_DIR / "hd-history.json"


def hd_chave(d):
    """Identidade estável do disco: não muda quando o Linux troca sdX por sdy."""
    base = (d.get("wwn") or d.get("serial") or "").strip()
    if not base:
        base = "-".join(str(x) for x in (d.get("modelo", ""), d.get("size", 0), d.get("dev", "")) if x)
    base = re.sub(r"[^A-Za-z0-9._-]+", "-", base).strip("-")
    return base or str(d.get("dev", ""))


def hd_registro():
    d = _ler_json(HD_HIST, {})
    return d if isinstance(d, dict) else {}


def _hd_resumo(ent):
    if not isinstance(ent, dict):
        return None
    sm = ent.get("smart") or {}
    return {"quando": ent.get("quando"), "mode": ent.get("mode"), "state": ent.get("state"),
            "bad": ent.get("bad", 0), "slow": ent.get("slow", 0), "t": ent.get("t", 0),
            "erro": ent.get("erro", ""), "nivel": sm.get("nivel") if isinstance(sm, dict) else None}


def hd_ultimas(d, reg=None):
    reg = reg if isinstance(reg, dict) else hd_registro()
    ent = reg.get(hd_chave(d))
    if not isinstance(ent, dict):
        ent = next((v for v in reg.values() if isinstance(v, dict) and v.get("dev") == d.get("dev")), None)
    if not isinstance(ent, dict):
        return {}
    checks = ent.get("checks") or {}
    return {k: _hd_resumo(v) for k, v in checks.items() if isinstance(v, dict)}


def hd_resultado_salvo(dev=""):
    """Resultados completos (básica e profunda) já gravados para o disco escolhido."""
    d = next((x for x in hd_listar() if x["dev"] == dev), None)
    reg = hd_registro()
    ent = reg.get(hd_chave(d)) if d else None
    if not isinstance(ent, dict):
        ent = next((v for v in reg.values() if isinstance(v, dict) and v.get("dev") == dev), None)
    if not isinstance(ent, dict):
        return None
    checks = {k: v for k, v in (ent.get("checks") or {}).items() if isinstance(v, dict)}
    if not checks:
        return None
    return {"id": ent.get("id"), "nome": ent.get("nome"), "dev": ent.get("dev"), "tipo": ent.get("tipo"),
            "modelo": ent.get("modelo"), "checks": checks, "historico": (ent.get("historico") or [])[:20]}


def hd_salvar_resultado(st):
    """Guarda o resultado por disco e por tipo de verificação (básica/profunda)."""
    if not isinstance(st, dict) or st.get("state") not in ("done", "cancelled", "error"):
        return
    ident = st.get("id") or hd_chave(st)
    if not ident:
        return
    reg = hd_registro()
    item = reg.get(ident) if isinstance(reg.get(ident), dict) else {}
    ent = {k: st.get(k) for k in ("dev", "nome", "tipo", "modelo", "mode", "state", "cols", "cells",
                                  "nc", "done", "cell", "size", "bytes", "vel", "pos", "bad", "slow",
                                  "t", "erro", "smart", "diag")}
    ent["id"] = ident
    ent["quando"] = int(time.time())
    checks = item.get("checks") if isinstance(item.get("checks"), dict) else {}
    checks[ent.get("mode") or "basic"] = ent
    hist = item.get("historico") if isinstance(item.get("historico"), list) else []
    hist.insert(0, {k: ent.get(k) for k in ("mode", "state", "bad", "slow", "t", "quando", "erro")})
    item.update({"id": ident, "dev": st.get("dev"), "nome": st.get("nome"), "tipo": st.get("tipo"),
                 "modelo": st.get("modelo"), "checks": checks, "historico": hist[:40]})
    reg[ident] = item
    try:
        _gravar_json(HD_HIST, reg)
    except OSError:
        pass


def _fmt_tempo_disco(horas):
    """Formata horas ligado com dias (<1 mês), meses (>=1 mês) e anos (>=1 ano)."""
    try:
        h = max(0, int(horas))
    except (TypeError, ValueError):
        return ""
    h_str = f"{h:,} h".replace(",", ".")
    dias = h // 24
    if dias < 1:
        return h_str
    if dias >= 365:
        anos = dias // 365
        meses = (dias % 365) // 30
        a_txt = "1 ano" if anos == 1 else f"{anos} anos"
        if meses > 0:
            m_txt = "1 mês" if meses == 1 else f"{meses} meses"
            return f"{h_str} (~{a_txt} e {m_txt})"
        return f"{h_str} (~{a_txt})"
    if dias >= 30:
        meses = dias // 30
        rem_d = dias % 30
        m_txt = "1 mês" if meses == 1 else f"{meses} meses"
        if rem_d >= 5:
            d_txt = "1 dia" if rem_d == 1 else f"{rem_d} dias"
            return f"{h_str} (~{m_txt} e {d_txt})"
        return f"{h_str} (~{m_txt})"
    d_txt = "1 dia" if dias == 1 else f"{dias} dias"
    return f"{h_str} (~{d_txt})"


def hd_limpar_cache(dev=""):
    """Remove o cache/histórico salvo de verificações de disco (um disco ou todos)."""
    if DRY:
        return {"ok": True, "dry": True, "removed": 0}
    reg = hd_registro()
    removed = 0
    if dev:
        d = next((x for x in hd_listar() if x["dev"] == dev), None)
        chaves = set()
        if d:
            chaves.add(hd_chave(d))
        for k, v in list(reg.items()):
            if k in chaves or (isinstance(v, dict) and v.get("dev") == dev):
                reg.pop(k, None)
                removed += 1
        with HD_LOCK:
            if HD.get("state") != "running" and HD.get("dev") == dev:
                HD.clear()
                HD["state"] = "idle"
    else:
        removed = len(reg)
        reg = {}
        with HD_LOCK:
            if HD.get("state") != "running":
                HD.clear()
                HD["state"] = "idle"
    try:
        if reg:
            _gravar_json(HD_HIST, reg)
        elif HD_HIST.exists():
            HD_HIST.unlink()
    except OSError as e:
        return {"ok": False, "error": str(e)}
    return {"ok": True, "dry": False, "removed": removed}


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
        itens.append(["Tempo ligado", _fmt_tempo_disco(horas)])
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
            "modelo": d.get("model_name", ""), "temp_c": temp, "horas": horas,
            "bad_sectors": (realoc or 0) + (pend or 0) + (offl or 0) if any(x is not None for x in (realoc, pend, offl)) else None,
            "num": {"passou": passou, "realoc": realoc or 0, "pend": pend or 0, "offl": offl or 0,
                    "merr": merr or 0, "ssd": bool(ssd)}}


def _parse_udisks_kv(texto):
    dados = {}
    for ln in (texto or "").splitlines():
        m = re.match(r"^\s+([A-Za-z0-9_]+):\s*(.*)$", ln)
        if m:
            k, v = m.group(1), m.group(2).strip()
            if len(v) >= 2 and v[0] == "'" and v[-1] == "'":
                v = v[1:-1]
            dados[k] = v
    return dados


def _udisks_drive_info(d):
    """Lê propriedades UDisks2 do disco sem precisar de root."""
    if not tem("udisksctl"):
        return {}
    dev = d.get("dev", "")
    nome = d.get("nome", "")
    serial = (d.get("serial") or "").strip()
    modelo = (d.get("modelo") or "").strip()

    drive_id = ""
    binfo = run(["udisksctl", "info", "-b", dev], 4)
    m = re.search(r"Drive:\s+'(/org/freedesktop/UDisks2/drives/([^']+))'", binfo or "")
    if m:
        drive_id = m.group(2)

    if not drive_id and tem("gdbus"):
        intro = run(["gdbus", "introspect", "--system", "--dest", "org.freedesktop.UDisks2",
                     "--object-path", "/org/freedesktop/UDisks2/drives"], 4)
        nos = re.findall(r"node\s+([^\s{;]+)\s*\{", intro or "")
        ctrl = re.sub(r"n\d+$", "", nome) if nome.startswith("nvme") else nome
        for no in nos:
            if serial and serial in no:
                drive_id = no
                break
        if not drive_id:
            for no in nos:
                kv = _parse_udisks_kv(run(["udisksctl", "info", "-d", no], 4))
                if serial and kv.get("Serial", "").strip() == serial:
                    return kv
                sk = kv.get("SortKey", "")
                if ctrl and (sk.endswith("/" + ctrl) or sk.endswith(ctrl)):
                    return kv
                if modelo and kv.get("Model", "").strip() == modelo:
                    return kv

    if not drive_id:
        return {}
    return _parse_udisks_kv(run(["udisksctl", "info", "-d", drive_id], 4))


def _sysfs_disk_info(d):
    """Lê sensores e metadados básicos do disco via sysfs/hwmon sem privilégios."""
    nome = d.get("nome", "")
    out = {}
    if not nome:
        return out
    try:
        disc = Path(f"/sys/block/{nome}/queue/discard_max_bytes").read_text(encoding="utf-8").strip()
        out["trim"] = int(disc) > 0
    except (OSError, ValueError):
        pass
    for fw_p in (Path(f"/sys/block/{nome}/device/firmware_rev"), Path(f"/sys/block/{nome}/device/rev")):
        try:
            fw = fw_p.read_text(encoding="utf-8").strip()
            if fw:
                out["firmware"] = fw
                break
        except OSError:
            pass
    temp_globs = []
    if nome.startswith("nvme"):
        ctrl = re.sub(r"n\d+$", "", nome)
        temp_globs.append(Path(f"/sys/class/nvme/{ctrl}"))
    temp_globs.append(Path(f"/sys/block/{nome}/device"))
    for base in temp_globs:
        try:
            for tp in sorted(base.glob("hwmon*/temp*_input")) + sorted(base.glob("hwmon/hwmon*/temp*_input")):
                val = int(tp.read_text(encoding="utf-8").strip())
                c = round(val / 1000)
                if 5 <= c <= 115:
                    out["temp_c"] = c
                    break
        except (OSError, ValueError):
            continue
        if "temp_c" in out:
            break
    return out


def hd_smart_rapido(dev):
    """Diagnóstico SMART e sensores sem privilégio (UDisks2 + sysfs/hwmon)."""
    d = next((x for x in hd_listar() if x["dev"] == dev), None)
    if not d:
        return {"ok": False, "erro": "Disco inválido."}
    ud = _udisks_drive_info(d)
    sf = _sysfs_disk_info(d)

    temp_c = None
    if ud.get("SmartTemperature"):
        try:
            tk = float(ud["SmartTemperature"])
            if 250.0 <= tk <= 400.0:
                temp_c = round(tk - 273.15)
        except ValueError:
            pass
    if temp_c is None and "temp_c" in sf:
        temp_c = sf["temp_c"]

    horas = None
    if ud.get("SmartPowerOnHours"):
        try:
            h = int(float(ud["SmartPowerOnHours"]))
            if h >= 0:
                horas = h
        except ValueError:
            pass
    elif ud.get("SmartPowerOnSeconds"):
        try:
            s = int(float(ud["SmartPowerOnSeconds"]))
            if s >= 0:
                horas = s // 3600
        except ValueError:
            pass

    bad_sectors = None
    if ud.get("SmartNumBadSectors") not in (None, "", "-1"):
        try:
            v = int(ud["SmartNumBadSectors"])
            if v >= 0:
                bad_sectors = v
        except ValueError:
            pass

    attr_fail = 0
    try:
        attr_fail = max(0, int(ud.get("SmartNumAttributesFailing") or 0))
    except ValueError:
        pass
    attr_past = 0
    try:
        attr_past = max(0, int(ud.get("SmartNumAttributesFailedInThePast") or 0))
    except ValueError:
        pass

    crit_nvme = (ud.get("SmartCriticalWarning") or "").strip()
    if crit_nvme.lower() in ("", "0", "none", "[]"):
        crit_nvme = ""
    smart_failing = ud.get("SmartFailing", "").lower() == "true"
    selftest_raw = (ud.get("SmartSelftestStatus") or "").strip().lower()
    selftest_map = {
        "success": "Aprovado",
        "inprogress": "Em andamento",
        "aborted": "Cancelado",
        "interrupted": "Interrompido",
        "fatal": "Falha crítica",
        "error_unknown": "Erro desconhecido",
        "error_electrical": "Erro elétrico",
        "error_servo": "Erro mecânico",
        "error_read": "Erro de leitura",
        "error_handling": "Erro de manuseio",
    }
    selftest_txt = selftest_map.get(selftest_raw, selftest_raw.capitalize() if selftest_raw else "")

    firmware = (ud.get("Revision") or sf.get("firmware") or "").strip()
    nvme_rev = (ud.get("NVMeRevision") or "").strip()
    interface = f"NVMe {nvme_rev}" if nvme_rev else ((d.get("tran") or "").upper() or d.get("tipo", ""))
    trim = sf.get("trim")
    write_cache = ud.get("WriteCacheEnabled", "").lower()

    tem_smart_ud = bool(
        ud.get("SmartSupported", "").lower() == "true"
        or nvme_rev
        or ud.get("SmartUpdated")
        or temp_c is not None
        or horas is not None
    )

    ordem = {"ok": 0, "atencao": 1, "risco": 2}
    nivel, avisos = "ok", []

    def aviso(n, msg):
        nonlocal nivel
        avisos.append(msg)
        if ordem[n] > ordem[nivel]:
            nivel = n

    if smart_failing or attr_fail > 0:
        aviso("risco", "O autodiagnóstico SMART sinalizou falha. Faça backup dos dados importantes.")
    if crit_nvme:
        aviso("risco", f"O controlador NVMe emitiu um alerta crítico ({crit_nvme}).")
    if bad_sectors and bad_sectors > 0:
        aviso("atencao", f"{bad_sectors} setor(es) defeituoso(s) registrado(s) pelo disco.")
    if attr_past > 0:
        aviso("atencao", f"{attr_past} atributo(s) SMART já falharam anteriormente.")
    if temp_c is not None and temp_c >= 65:
        aviso("atencao", f"Temperatura elevada ({temp_c} °C). Verifique a ventilação do gabinete.")
    if selftest_raw.startswith(("error", "fatal")):
        aviso("risco", f"O último autoteste SMART reportou problema ({selftest_txt}).")

    ssd = d.get("tipo") in ("SSD", "NVMe") or ud.get("RotationRate") == "0"
    passou = False if (smart_failing or crit_nvme or attr_fail > 0) else (True if tem_smart_ud else None)

    itens = []
    if passou is not None:
        itens.append(["Autodiagnóstico (SMART)", "Aprovado" if passou else "REPROVADO"])
    if temp_c is not None:
        itens.append(["Temperatura", f"{temp_c} °C"])
    if horas is not None:
        itens.append(["Tempo ligado", _fmt_tempo_disco(horas)])
    if bad_sectors is not None:
        itens.append(["Setores defeituosos", str(bad_sectors)])
    if selftest_txt:
        itens.append(["Último autoteste", selftest_txt])
    if interface:
        itens.append(["Interface", interface])
    if firmware:
        itens.append(["Firmware", firmware])
    if trim is not None and ssd:
        itens.append(["TRIM (otimização SSD)", "Suportado" if trim else "Não suportado"])
    if write_cache in ("true", "false"):
        itens.append(["Cache de escrita", "Ativo" if write_cache == "true" else "Desativado"])

    fonte = "UDisks2" if ud else ("sysfs" if sf else "lsblk")
    titulo = {"ok": "Saudável", "atencao": "Atenção", "risco": "Risco de falha"}[nivel]
    return {
        "ok": bool(itens),
        "nivel": nivel,
        "titulo": titulo,
        "avisos": avisos,
        "itens": itens,
        "modelo": ud.get("Model") or d.get("modelo", ""),
        "fonte": fonte,
        "temp_c": temp_c,
        "horas": horas,
        "bad_sectors": bad_sectors,
        "selftest": selftest_txt,
        "firmware": firmware,
        "interface": interface,
        "trim": trim,
        "num": {
            "passou": passou,
            "realoc": bad_sectors or 0,
            "pend": 0,
            "offl": 0,
            "merr": 1 if crit_nvme else 0,
            "ssd": bool(ssd),
        },
    }


def _hd_worker(dev, mode, cancel_file=None):
    if not _helper_disponivel(HELPER_BIN_HD):
        with HD_LOCK:
            HD.update({"state": "error", "erro": MSG_SEM_HELPER})
        return
    cancel_file = cancel_file or _novo_cancel_file("hd-cancel")
    with HD_LOCK:
        HD["cancel_file"] = cancel_file
    try:
        if os.path.lexists(cancel_file):
            os.unlink(cancel_file)
    except OSError:
        pass
    cmd = ["pkexec", HELPER_BIN_HD, dev, mode, str(HD_CELLS), cancel_file]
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
            with HD_LOCK:
                estado_final = HD.get("state")
                dev_final = HD.get("dev")
            if estado_final in ("done", "cancelled", "error") and dev_final:
                hd_salvar_resultado(hd_status(dev_final))
        except Exception:  # noqa: BLE001 - o resultado já está na tela; salvar é um extra
            pass
        try:
            if cancel_file and os.path.lexists(cancel_file):
                os.unlink(cancel_file)
        except OSError:
            pass


def hd_iniciar(dev, mode):
    d = next((x for x in hd_listar() if x["dev"] == dev), None)
    if not d or mode not in ("basic", "deep"):
        return {"ok": False, "error": "Disco inválido."}
    if not tem("pkexec"):
        return {"ok": False, "error": "pkexec não encontrado (instale o pacote polkit)."}
    if not _helper_disponivel(HELPER_BIN_HD):
        return {"ok": False, "error": MSG_SEM_HELPER}
    cancel_file = _novo_cancel_file("hd-cancel")
    with SCAN_LOCK:
        with HD_LOCK, ISO_LOCK:
            if HD.get("state") == "running" or ISO.get("state") == "running":
                return {"ok": False, "error": "Já existe uma verificação em andamento."}
            HD.clear()
            HD.update({"state": "running", "dev": dev, "nome": d["nome"], "tipo": d["tipo"], "modelo": d["modelo"],
                       "id": hd_chave(d), "mode": mode, "tam_disco": d["size"], "nc": 0, "cells": bytearray(),
                       "done": 0, "bytes": 0, "rt": 0.0, "cur": -1, "vel": 0.0, "t0": time.monotonic(),
                       "smart": None, "erro": "", "cancel_file": cancel_file})
    threading.Thread(target=_hd_worker, args=(dev, mode, cancel_file), daemon=True).start()
    return {"ok": True}


def hd_cancelar():
    with HD_LOCK:
        if HD.get("state") != "running":
            return {"ok": True}
        cancel_file = HD.get("cancel_file")
    if cancel_file:
        _touch_cancel(cancel_file)
    return {"ok": True}


def hd_status(dev=""):
    with HD_LOCK:
        st = HD.get("state", "idle")
        if st == "idle":
            dados = None
        else:
            dados = dict(HD)
            dados["cells"] = bytes(HD.get("cells") or b"")
            if st != "running" and not dados.get("t_fim"):
                dados["t_fim"] = time.monotonic()
                HD["t_fim"] = dados["t_fim"]
    if dados is None:
        out = {"state": "idle"}
        salvos = hd_resultado_salvo(dev)
        if salvos:
            out["saved"] = salvos
        return out
    cells = dados["cells"]
    nc, done = dados.get("nc", 0), dados.get("done", 0)
    cell = dados.get("cell", 0)
    bad = sum(1 for c in cells if c == 3)
    slow = sum(1 for c in cells if c == 2)
    t = (dados.get("t_fim") or time.monotonic()) - dados.get("t0", time.monotonic())
    eta = None
    if st == "running" and done > 2 and dados.get("rt"):
        eta = dados["rt"] / done * (nc - done)
    out = {"state": st, "dev": dados.get("dev"), "nome": dados.get("nome"), "tipo": dados.get("tipo"),
            "id": dados.get("id"), "modelo": dados.get("modelo"), "mode": dados.get("mode"),
            "cols": HD_COLS, "cells": "".join(map(str, cells)),
            "nc": nc, "done": done, "cell": cell, "cur": dados.get("cur", -1), "size": dados.get("size", 0),
            "bytes": dados.get("bytes", 0), "vel": round(dados.get("vel", 0.0), 1),
            "pos": min(dados.get("size", 0), done * cell),
            "bad": bad, "slow": slow, "t": round(t), "eta": eta, "smart": dados.get("smart"),
            "smart_hist": smart_historico(str(dados.get("dev") or "")),
            "erro": dados.get("erro", ""), "direct": dados.get("direct", True)}
    if st != "running" and out.get("smart") is not None:
        out["diag"] = hd_diagnostico(out)
    if st != "running" and dev:
        salvos = hd_resultado_salvo(dev)
        if salvos:
            out["saved"] = salvos
    return out


# ======================================================================
# recomendação e isolamento de blocos defeituosos (bad blocks)
# ======================================================================
ISO = {"state": "idle"}
ISO_LOCK = threading.RLock()
RE_PART = r"sd[a-z]+[0-9]+|vd[a-z]+[0-9]+|nvme[0-9]+n[0-9]+p[0-9]+|mmcblk[0-9]+p[0-9]+"
# pontos de montagem do sistema: partição montada em qualquer um deles NUNCA é formatada
MONTAGENS_PROTEGIDAS = ("/", "/home", "/boot", "/boot/efi", "/efi", "/usr", "/var", "/etc", "/opt", "/srv", "/root", "/nix")
PREFIXOS_MONTAGEM_PROTEGIDA = ("/boot/", "/usr/", "/var/", "/etc/", "/opt/", "/srv/", "/root/", "/nix/")
FSTYPES_PROTEGIDOS = frozenset({"crypto_LUKS", "LVM2_member", "linux_raid_member", "swap"})
PARTTYPE_ESP = "c12a7328-f81f-11d2-ba4b-00a0c93ec93b"


def _montagem_protegida(m):
    return m in MONTAGENS_PROTEGIDAS or any(m.startswith(p) for p in PREFIXOS_MONTAGEM_PROTEGIDA)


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
        j = json.loads(run(["lsblk", "-J", "-b", "-o", "NAME,PATH,SIZE,FSTYPE,PARTTYPE,LABEL,TYPE,MOUNTPOINTS,UUID", dev], 15) or "{}")
    except ValueError:
        return []
    swaps = set()
    try:
        with open("/proc/swaps", encoding="utf-8") as f:
            for ln in f.read().splitlines()[1:]:
                if ln.strip():
                    tok = ln.split()[0]
                    swaps.add(tok)
                    swaps.add(os.path.realpath(tok))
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
            path_part = f.get("path") or "/dev/" + nome
            fstype = (f.get("fstype") or "").strip()
            parttype = (f.get("parttype") or "").strip().lower()
            motivo = ""
            if path_part in swaps or os.path.realpath(path_part) in swaps or "[SWAP]" in mps:
                motivo = "é a memória de troca (swap) do sistema"
            elif any(_montagem_protegida(m) for m in mps):
                motivo = "está em uso pelo sistema (" + ", ".join(m for m in mps if _montagem_protegida(m)) + ")"
            elif f.get("children"):
                motivo = "está em uso por outro dispositivo (LVM/RAID/criptografia)"
            elif parttype == PARTTYPE_ESP:
                motivo = "é a partição de inicialização EFI (ESP)"
            elif fstype in FSTYPES_PROTEGIDOS:
                motivo = f"contém estrutura protegida ({fstype})"
            pastas, livre = [], None
            if mps:
                try:
                    livre = shutil.disk_usage(mps[0]).free
                except OSError:
                    livre = None
                try:
                    with os.scandir(mps[0]) as it:
                        pastas = sorted(e.name for e in it
                                        if not e.name.startswith(".")
                                        and e.is_dir(follow_symlinks=False))[:12]
                except OSError:
                    pastas = []
            out.append({"dev": path_part, "nome": nome, "size": int(f.get("size") or 0),
                        "fs": fstype, "label": f.get("label") or "", "mounts": mps,
                        "pastas": pastas, "livre": livre,
                        "bloqueada": bool(motivo), "motivo": motivo,
                        "isolada": reg.get(f.get("uuid") or "") if f.get("uuid") else None})
    return out


def _iso_worker(part, label, cancel_file=None):
    if not _helper_disponivel(HELPER_BIN_ISO):
        with ISO_LOCK:
            ISO.update({"state": "error", "erro": MSG_SEM_HELPER})
        return
    cancel_file = cancel_file or _novo_cancel_file("iso-cancel")
    with ISO_LOCK:
        ISO["cancel_file"] = cancel_file
    try:
        if os.path.lexists(cancel_file):
            os.unlink(cancel_file)
    except OSError:
        pass
    cmd = ["pkexec", HELPER_BIN_ISO, part, label, cancel_file]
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
            if cancel_file and os.path.lexists(cancel_file):
                os.unlink(cancel_file)
        except OSError:
            pass


def iso_iniciar(part, confirmacao, backup_ok=False):
    for t in ("pkexec", "mkfs.ext4", "badblocks"):
        if not tem(t):
            return {"ok": False, "error": f"{t} não encontrado (pacote polkit/e2fsprogs)."}
    if not DRY and not _helper_disponivel(HELPER_BIN_ISO):
        return {"ok": False, "error": MSG_SEM_HELPER}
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
    if backup_ok is not True:
        return {"ok": False, "error": "Confirme que fez backup do que importa nesta partição "
                                      "(ou que não há nada importante nela) antes de formatar."}
    cancel_file = _novo_cancel_file("iso-cancel")
    with SCAN_LOCK:
        with HD_LOCK, ISO_LOCK:
            if HD.get("state") == "running" or ISO.get("state") == "running":
                return {"ok": False, "error": "Já existe uma verificação ou isolamento em andamento."}
            ISO.clear()
            ISO.update({"state": "running", "dev": part, "nome": pt["nome"], "size": pt["size"],
                        "fase": "Aguardando autorização...", "pct": None, "elapsed": "0:00", "errs": 0,
                        "erro": "", "t0": time.monotonic(), "dry": DRY, "cancel_file": cancel_file})
    if DRY:
        with ISO_LOCK:
            ISO.update({"state": "done", "mapeados": 0, "fase": "simulação"})
        return {"ok": True, "dry": True}
    threading.Thread(target=_iso_worker, args=(part, pt["label"], cancel_file), daemon=True).start()
    return {"ok": True}


def iso_cancelar():
    with ISO_LOCK:
        if ISO.get("state") != "running":
            return {"ok": True}
        cancel_file = ISO.get("cancel_file")
    if cancel_file:
        _touch_cancel(cancel_file)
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
    return {"ok": True, "items": itens, "historico": smart_historico(dev), "smart": hd_resumo_smart(bruto)}


def hd_verificar_smart(dev):
    """Executa leitura SMART/sensores sem privilégio e salva no histórico do disco."""
    d = next((x for x in hd_listar() if x["dev"] == dev), None)
    if not d:
        return {"ok": False, "error": "Disco inválido."}
    sm = hd_smart_rapido(dev)
    num = sm.get("num") or {}
    bad = int(num.get("realoc") or 0) + int(num.get("pend") or 0) + int(num.get("offl") or 0) + int(num.get("merr") or 0)
    st = {
        "state": "done", "dev": dev, "nome": d["nome"], "tipo": d["tipo"], "modelo": sm.get("modelo") or d["modelo"],
        "id": hd_chave(d), "mode": "smart", "size": d["size"], "nc": 0, "done": 0, "cell": 0, "cells": "",
        "cols": HD_COLS, "bytes": 0, "vel": 0.0, "pos": 0, "bad": bad, "slow": 0, "t": 0, "erro": "",
        "smart": sm,
    }
    if not DRY:
        hd_salvar_resultado(st)
    return {"ok": True, "dry": DRY, "smart": sm, "saved": hd_resultado_salvo(dev)}


REPO_SLUG = "mateusgg14/linux-clean-space"
REPO_URL = f"https://github.com/{REPO_SLUG}"
UPDATE_INTERVAL = 1800  # 30 minutos
UPDATE_CACHE = {"ts": 0.0, "data": None}
UPDATE_LOCK = threading.Lock()


def _parse_ver(v):
    nums = [int(x) for x in re.findall(r"\d+", str(v or ""))[:4]]
    while len(nums) < 3:
        nums.append(0)
    return tuple(nums)


def verificar_atualizacao(forcar=False):
    """Consulta a última release no GitHub (cache de 30 min, sem telemetria)."""
    agora = time.monotonic()
    with UPDATE_LOCK:
        if not forcar and UPDATE_CACHE["data"] and (agora - UPDATE_CACHE["ts"]) < UPDATE_INTERVAL:
            return dict(UPDATE_CACHE["data"])
    api_url = f"https://api.github.com/repos/{REPO_SLUG}/releases/latest"
    try:
        import urllib.request
        req = urllib.request.Request(
            api_url,
            headers={"Accept": "application/vnd.github+json", "User-Agent": f"Linux-Clean-Space/{VERSAO}"},
        )
        with urllib.request.urlopen(req, timeout=8) as resp:
            rel = json.loads(resp.read().decode("utf-8", "replace"))
        tag = str(rel.get("tag_name") or "").strip()
        ultima = tag.lstrip("vV")
        disponivel = bool(ultima) and _parse_ver(ultima) > _parse_ver(VERSAO)
        html_url = str(rel.get("html_url") or f"{REPO_URL}/releases")
        asset_url = ""
        asset_name = ""
        sha_url = ""
        for a in (rel.get("assets") or []):
            nm = str(a.get("name") or "")
            dl = str(a.get("browser_download_url") or "")
            if nm.endswith(".AppImage") and dl.startswith(f"{REPO_URL}/releases/") and not asset_url:
                asset_url = dl
                asset_name = nm
            elif nm == "SHA256SUMS" and dl.startswith(f"{REPO_URL}/releases/"):
                sha_url = dl
        notas = str(rel.get("body") or "").strip()[:800]
        res = {
            "ok": True, "atual": VERSAO, "ultima": ultima or VERSAO, "tag": tag,
            "disponivel": disponivel, "url": html_url, "asset_url": asset_url,
            "asset_name": asset_name, "sha256sums_url": sha_url,
            "notas": notas, "appimage": bool(os.environ.get("APPIMAGE")),
            "checked_at": int(time.time()),
        }
        with UPDATE_LOCK:
            UPDATE_CACHE["ts"] = agora
            UPDATE_CACHE["data"] = res
        return dict(res)
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "atual": VERSAO, "disponivel": False, "url": REPO_URL, "error": str(e)}


def abrir_github(url=""):
    alvo = str(url or "").strip() or REPO_URL
    if not (alvo == REPO_URL or alvo.startswith(REPO_URL + "/")):
        return {"ok": False, "error": "URL fora do repositório oficial."}
    if not tem("xdg-open"):
        return {"ok": False, "error": "xdg-open não encontrado"}
    subprocess.Popen(["xdg-open", alvo], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return {"ok": True, "url": alvo}


def _verificar_sha256_arquivo(caminho: str, nome_asset: str, sha_texto: str) -> tuple[bool, str]:
    """Confere o SHA-256 do arquivo baixado contra o conteúdo do SHA256SUMS da release."""
    esperado = ""
    for ln in (sha_texto or "").splitlines():
        parts = ln.strip().split()
        if len(parts) >= 2 and parts[-1].lstrip("*") == nome_asset:
            esperado = parts[0].lower()
            break
    if not esperado or not re.fullmatch(r"[0-9a-f]{64}", esperado):
        return False, f"Hash SHA-256 de {nome_asset} não encontrado em SHA256SUMS."
    h = hashlib.sha256()
    with open(caminho, "rb") as f:
        for bloco in iter(lambda: f.read(1 << 16), b""):
            h.update(bloco)
    atual = h.hexdigest().lower()
    if not hmac.compare_digest(atual, esperado):
        return False, "Falha na verificação SHA-256: o arquivo baixado não confere com a release oficial."
    return True, atual


def _atualizar_desktop_appimage(old_path: str, new_path: str):
    """Atualiza Exec= nos atalhos .desktop locais (menu e autostart) após renomear o AppImage."""
    if not old_path or not new_path or old_path == new_path:
        return
    for dfile in (HOME / ".local/share/applications/linux-clean-space.desktop",
                  HOME / ".config/autostart/linux-clean-space.desktop"):
        try:
            if not dfile.is_file():
                continue
            txt = dfile.read_text(encoding="utf-8", errors="ignore")
            if old_path in txt:
                dfile.write_text(txt.replace(old_path, new_path), encoding="utf-8")
        except OSError:
            pass


def aplicar_atualizacao():
    """Atualiza o AppImage em uso com verificação de SHA-256, renomeando para a nova versão e atualizando .desktop."""
    info = verificar_atualizacao(forcar=True)
    if not info.get("ok"):
        return {"ok": False, "error": info.get("error") or "Não foi possível consultar atualizações."}
    if not info.get("disponivel"):
        return {"ok": True, "disponivel": False, "restart_required": False, "version": VERSAO}
    appimage_path = os.environ.get("APPIMAGE") or ""
    asset_url = info.get("asset_url") or ""
    asset_name = info.get("asset_name") or os.path.basename(asset_url)
    sha_url = info.get("sha256sums_url") or ""
    if DRY:
        return {"ok": True, "dry": True, "restart_required": True, "version": info["ultima"]}
    if appimage_path and asset_url.startswith(f"{REPO_URL}/releases/") and os.access(os.path.dirname(appimage_path) or ".", os.W_OK):
        pasta = os.path.dirname(appimage_path) or "."
        nome_novo = re.sub(r"[^A-Za-z0-9._-]+", "-", os.path.basename(asset_name or "")).strip(".-")
        destino = os.path.join(pasta, nome_novo) if (nome_novo and nome_novo.endswith(".AppImage")) else appimage_path
        tmp = destino + ".new"
        try:
            import urllib.request
            req = urllib.request.Request(asset_url, headers={"User-Agent": f"Linux-Clean-Space/{VERSAO}"})
            with urllib.request.urlopen(req, timeout=90) as resp, open(tmp, "wb") as f:
                shutil.copyfileobj(resp, f)
            if os.path.getsize(tmp) < 100_000:
                raise RuntimeError("Arquivo baixado parece incompleto.")
            sha_ok = False
            if sha_url.startswith(f"{REPO_URL}/releases/"):
                sreq = urllib.request.Request(sha_url, headers={"User-Agent": f"Linux-Clean-Space/{VERSAO}"})
                with urllib.request.urlopen(sreq, timeout=20) as sresp:
                    sha_txt = sresp.read().decode("utf-8", "replace")
                ok_h, msg_h = _verificar_sha256_arquivo(tmp, asset_name, sha_txt)
                if not ok_h:
                    raise RuntimeError(msg_h)
                sha_ok = True
            os.chmod(tmp, 0o755)
            os.replace(tmp, destino)
            if destino != appimage_path:
                _atualizar_desktop_appimage(appimage_path, destino)
                try:
                    if os.path.exists(appimage_path):
                        os.unlink(appimage_path)
                except OSError:
                    pass
            return {"ok": True, "restart_required": True, "version": info["ultima"],
                    "sha256_verified": sha_ok, "path": destino}
        except Exception as e:  # noqa: BLE001
            try:
                if os.path.exists(tmp):
                    os.unlink(tmp)
            except OSError:
                pass
            return {"ok": False, "error": str(e)}
    abrir_github(info.get("url") or f"{REPO_URL}/releases")
    return {"ok": True, "manual": True, "restart_required": False, "url": info.get("url"), "version": info["ultima"]}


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
            return self._send(200, LOGO_SVG.encode("utf-8"), "image/svg+xml",
                              extra={"Content-Security-Policy": "sandbox"})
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
            extra = {"Content-Security-Policy": "sandbox"} if ext == "svg" else None
            return self._send(200, dados, ctype, extra=extra)
        if not self._auth():
            return self._send(403, {"error": "token"})
        try:
            if u.path == "/api/tux-lottie.json":
                return self._send(200, _descompacta(TUX_LOTTIE_B64), "application/json")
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
                    "cats": [{"key": c.key, "nome": c.nome, "desc": c.desc, "root": c.root, "icon": c.icon, "risco": c.risco, "sub": c.sub_sel,
                              "lixeira": bool(getattr(c, "restauravel", False)),
                              "mount": disco_de(c.referencia(), _mounts)}
                             for c in CATS.values()],
                    "folders": [dict(p, mount=disco_de(p["path"], _mounts)) for p in PASTAS.values()]})
            if u.path == "/api/size":
                key = q.get("key", [""])[0]
                try:
                    return self._send(200, {"size": tamanho_api(key)})
                except KeyError:
                    return self._send(404, {"error": "categoria inválida"})
            if u.path == "/api/details":
                key = q.get("key", [""])[0]
                if key in CATS:
                    if CATS[key].sub_sel:
                        return self._send(200, {"items": CATS[key].detalhes_itens()})
                    det = CATS[key].detalhes()
                elif key in PASTAS:
                    det = []
                    try:
                        for e in os.scandir(PASTAS[key]["path"]):
                            try:
                                if e.is_dir() and not e.is_symlink():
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
            if u.path == "/api/config/presets":
                return self._send(200, opcoes_prontas_config())
            if u.path == "/api/history":
                return self._send(200, resumo_historico())
            if u.path == "/api/audit":
                return self._send(200, auditoria_markdown())
            if u.path == "/api/bg/status":
                return self._send(200, bg_status())
            if u.path == "/api/preview":
                c = CATS.get(q.get("key", [""])[0])
                if not c:
                    return self._send(404, {"error": "categoria inválida"})
                bruto = q.get("only", [None])[0]
                if bruto is not None:
                    try:
                        only = json.loads(bruto)
                    except ValueError:
                        only = None
                    if (not c.sub_sel or not isinstance(only, list) or not only
                            or not all(isinstance(x, str) for x in only)):
                        return self._send(400, {"error": "seleção inválida"})
                    return self._send(200, c.prever(only=only))
                return self._send(200, c.prever())
            if u.path == "/api/usage":
                iniciar_uso(q.get("refresh", ["0"])[0] == "1")
                feito = USO["estado"] == "done"
                return self._send(200, {"estado": USO["estado"], "dados": USO["dados"] if feito else {}, "erro": USO["erro"]})
            if u.path == "/api/hd/disks":
                discos = hd_listar()
                reg = hd_registro()
                for d in discos:
                    d["ultima"] = hd_ultimas(d, reg)
                return self._send(200, {
                    "disks": discos,
                    "helper_hd": _helper_disponivel(HELPER_BIN_HD),
                    "helper_iso": _helper_disponivel(HELPER_BIN_ISO),
                })
            if u.path == "/api/hd/status":
                return self._send(200, hd_status(q.get("dev", [""])[0]))
            if u.path == "/api/hd/health":
                return self._send(200, hd_smart_rapido(q.get("dev", [""])[0]))
            if u.path == "/api/update/check":
                return self._send(200, verificar_atualizacao(q.get("force", ["0"])[0] == "1"))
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
            if u.path == "/api/phone/devices":
                return self._send(200, _celular.listar_dispositivos())
            if u.path == "/api/phone/overview":
                return self._send(200, _celular.visao_geral(q.get("serial", [""])[0]))
            if u.path == "/api/phone/apps":
                return self._send(200, _celular.listar_apps(q.get("serial", [""])[0]))
            if u.path == "/api/phone/trash":
                return self._send(200, _celular.listar_lixeira(q.get("serial", [""])[0]))
            if u.path == "/api/phone/scan/status":
                return self._send(200, _celular.scan_status())
            if u.path == "/api/phone/scan/result":
                d = _celular.scan_resultado()
                return self._send(200, {"ok": bool(d), "dados": d})
            if u.path == "/api/uninstall_preview":
                if q.get("kind", [""])[0] in ("orfaos", "opcionais"):
                    return self._send(200, pre_remover_orfaos("orfao" if q["kind"][0] == "orfaos" else "opcional_sem_uso"))
                if q.get("kind", [""])[0] == "flatpak":
                    return self._send(200, pre_desinstalar_flatpak(q.get("id", [""])[0]))
                if q.get("kind", [""])[0] == "manual":
                    return self._send(200, pre_remover_manual(q.get("id", [""])[0]))
                if q.get("kind", [""])[0] == "gamerunner":
                    return self._send(200, pre_remover_gamerunner(q.get("id", [""])[0]))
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
            only = corpo.get("only")
            if only is not None and (not cat.sub_sel or not isinstance(only, list) or not only
                                     or not all(isinstance(x, str) for x in only)):
                return self._send(400, {"ok": False, "error": "seleção inválida"})
            if not CLEAN_LOCK.acquire(blocking=False):
                return self._send(200, {"ok": False, "error": "outra limpeza em andamento"})
            try:
                sim_dry = DRY or (corpo.get("dry") is True)
                if sim_dry and not DRY:
                    liberado = _estimar_limpeza(cat, only)
                    return self._send(200, {"ok": True, "freed": liberado, "estimated": liberado,
                                            "delta": None, "nota": "", "dry": True})
                antes = _livre_em(cat.referencia())
                liberado = (cat.limpar(only) if only is not None else cat.limpar()) or 0
                if not DRY:
                    c_alvos = getattr(cat, "caminhos", None) or ([cat.DIR] if hasattr(cat, "DIR") else ())
                    invalidar_tamanhos_caminhos(c_alvos, key=key)
                depois = _livre_em(cat.referencia())
                real = None
                if not DRY and antes is not None and depois is not None:
                    real = max(0, depois - antes)
                freed = liberado if (DRY or real is None) else real
                nota = ""
                if real is not None and liberado > real + (8 << 20):
                    nota = ("O espaço livre não mudou tanto quanto os arquivos somavam; "
                            "snapshots do btrfs ou arquivos em uso podem segurar o espaço.")
                foi_lixeira = bool(getattr(cat, "restauravel", False)) and not DRY
                if foi_lixeira:
                    # mover para a lixeira no mesmo disco não libera espaço ainda
                    freed = liberado
                    nota = ("Foi para a lixeira: dá para restaurar na aba Lixeira. "
                            "O espaço só libera de vez ao esvaziar a lixeira.")
                registrar_limpeza("limpeza", cat.nome + (" (para a lixeira)" if foi_lixeira else "")
                                  + (" (itens selecionados)" if only is not None else ""), freed,
                                  itens=(getattr(cat, "ultimos_itens_lixeira", [])
                                         if foi_lixeira else None))
                return self._send(200, {"ok": True, "freed": freed, "estimated": liberado,
                                        "delta": real, "nota": nota, "dry": DRY,
                                        "lixeira": foi_lixeira})
            except Exception as e:  # noqa: BLE001
                return self._send(200, {"ok": False, "error": str(e)})
            finally:
                CLEAN_LOCK.release()
        if u.path == "/api/config":
            return self._send(200, gravar_config(corpo))
        if u.path == "/api/history/undo":
            if not CLEAN_LOCK.acquire(blocking=False):
                return self._send(200, {"ok": False, "error": "outra limpeza em andamento"})
            try:
                if corpo.get("id"):
                    r = desfazer_limpeza(str(corpo.get("id", "")))
                    if not DRY:
                        invalidar_tamanhos()
                    return self._send(200, r)
                return self._send(200, desfazer_lote_historico(corpo.get("t")))
            except Exception as e:  # noqa: BLE001
                return self._send(200, {"ok": False, "error": str(e)})
            finally:
                CLEAN_LOCK.release()
        if u.path == "/api/export-file":
            return self._send(200, exportar_relatorio_arquivo(
                str(corpo.get("name", "relatorio.md")),
                str(corpo.get("content", "")),
                escolher_pasta=bool(corpo.get("choose", True)),
            ))
        if u.path == "/api/open-export-dir":
            d = _LAST_EXPORT_DIR[0]
            if d and os.path.isdir(d) and tem("xdg-open"):
                subprocess.Popen(["xdg-open", d], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                return self._send(200, {"ok": True})
            return self._send(200, {"ok": False})
        if u.path == "/api/refresh-sizes":
            with _TAM_LOCK:
                _TAM_CACHE.clear()
            return self._send(200, {"ok": True})
        if u.path == "/api/bg/scan-now":
            return self._send(200, executar_analise_segundo_plano(forcar=True))
        if u.path == "/api/bg/dismiss":
            return self._send(200, bg_dispensar())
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
            return self._send(200, iso_iniciar(str(corpo.get("part", "")), str(corpo.get("confirm", "")),
                                               backup_ok=corpo.get("backup") is True))
        if u.path == "/api/hd/iso/cancel":
            return self._send(200, iso_cancelar())
        if u.path == "/api/scan/start":
            return self._send(200, scan_iniciar(corpo.get("scope", ""), corpo.get("dup")))
        if u.path == "/api/scan/cancel":
            SCAN_CANCEL.set()
            return self._send(200, {"ok": True})
        if u.path in ("/api/scan/trash", "/api/scan/open"):
            if u.path.endswith("trash"):
                if not CLEAN_LOCK.acquire(blocking=False):
                    return self._send(200, {"ok": False, "error": "outra limpeza em andamento"})
                try:
                    alvo = str(corpo.get("path", ""))
                    r = mover_para_lixeira(alvo)
                    if not DRY:
                        invalidar_tamanhos_caminhos([alvo])
                        registrar_limpeza("verificacao", "Verificação profunda (para a lixeira)",
                                          r.get("size", 0),
                                          itens=[{"id": r.get("id", ""), "orig": alvo,
                                                  "trash": r.get("trash", ""),
                                                  "size": r.get("size", 0)}])
                    return self._send(200, dict(r, ok=True))
                except Exception as e:  # noqa: BLE001
                    return self._send(200, {"ok": False, "error": str(e)})
                finally:
                    CLEAN_LOCK.release()
            try:
                scan_abrir(str(corpo.get("path", "")))
                return self._send(200, {"ok": True})
            except Exception as e:  # noqa: BLE001
                return self._send(200, {"ok": False, "error": str(e)})
        if u.path == "/api/scan/trash-bulk":
            if not CLEAN_LOCK.acquire(blocking=False):
                return self._send(200, {"ok": False, "error": "outra limpeza em andamento"})
            try:
                r = mover_lote_para_lixeira(corpo.get("paths", []))
                if not DRY and r.get("itens"):
                    registrar_limpeza("verificacao", "Verificação profunda (para a lixeira)",
                                      r.get("freed", 0), itens=r.get("itens"))
                return self._send(200, dict(r, ok=True))
            except Exception as e:  # noqa: BLE001
                return self._send(200, {"ok": False, "error": str(e)})
            finally:
                CLEAN_LOCK.release()
        if u.path == "/api/trash/restore":
            if not CLEAN_LOCK.acquire(blocking=False):
                return self._send(200, {"ok": False, "error": "outra limpeza em andamento"})
            try:
                r = restaurar_lixeira(str(corpo.get("id", "")))
                if r.get("ok") and not DRY:
                    invalidar_tamanhos_caminhos([r.get("path", "")])
                return self._send(200, r)
            except Exception as e:  # noqa: BLE001
                return self._send(200, {"ok": False, "error": str(e)})
            finally:
                CLEAN_LOCK.release()
        if u.path == "/api/trash/empty":
            if not CLEAN_LOCK.acquire(blocking=False):
                return self._send(200, {"ok": False, "error": "outra limpeza em andamento"})
            try:
                ids = corpo.get("ids") if isinstance(corpo, dict) else None
                if ids is not None and not isinstance(ids, list):
                    return self._send(200, {"ok": False, "error": "lista de itens inválida"})
                r = esvaziar_lixeira(ids=ids, confirmacao=corpo.get("confirm"))
                if not DRY:
                    invalidar_tamanhos()
                desc = f"Esvaziou {len(ids)} item(ns) da lixeira" if ids else "Esvaziou a lixeira"
                registrar_limpeza("lixeira", desc, r["freed"])
                return self._send(200, dict(r, ok=True, dry=DRY))
            except Exception as e:  # noqa: BLE001
                return self._send(200, {"ok": False, "error": str(e)})
            finally:
                CLEAN_LOCK.release()
        if u.path == "/api/hd/selftest":
            return self._send(200, smart_iniciar(str(corpo.get("dev", "")), str(corpo.get("tipo", ""))))
        if u.path == "/api/hd/selftest/log":
            return self._send(200, smart_log(str(corpo.get("dev", ""))))
        if u.path == "/api/hd/check-smart":
            return self._send(200, hd_verificar_smart(str(corpo.get("dev", ""))))
        if u.path == "/api/hd/clear-cache":
            return self._send(200, hd_limpar_cache(str(corpo.get("dev", ""))))
        if u.path == "/api/open-data":
            if tem("xdg-open"):
                subprocess.Popen(["xdg-open", str(DATA_DIR)], stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL)
                return self._send(200, {"ok": True})
            return self._send(200, {"ok": False, "error": "xdg-open não encontrado"})
        if u.path == "/api/open-github":
            return self._send(200, abrir_github(str(corpo.get("url", ""))))
        if u.path == "/api/update/apply":
            return self._send(200, aplicar_atualizacao())
        if u.path == "/api/app-protect":
            return self._send(200, alternar_protecao_app(corpo))
        if u.path == "/api/app-lookup":
            try:
                return self._send(200, abrir_consulta_app(corpo))
            except Exception as e:  # noqa: BLE001
                return self._send(200, {"ok": False, "error": str(e)})
        if u.path == "/api/manual/close":
            try:
                return self._send(200, fechar_manual(str(corpo.get("id", "")),
                                                     forcar=corpo.get("forcar") is True))
            except Exception as e:  # noqa: BLE001
                return self._send(200, {"ok": False, "error": str(e)})
        if u.path == "/api/app-open":
            try:
                return self._send(200, abrir_app(str(corpo.get("kind", "")),
                                                 str(corpo.get("id", "")),
                                                 str(corpo.get("inst", ""))))
            except Exception as e:  # noqa: BLE001
                return self._send(200, {"ok": False, "error": str(e)})
        if u.path == "/api/manual/open-folder":
            try:
                if corpo.get("kind") == "gamerunner":
                    ok = _gamerunner_permitido(str(corpo.get("id", "")))
                    if not ok:
                        return self._send(200, {"ok": False, "error": "Runner não encontrado."})
                    pasta = str(ok[0])
                    if not tem("xdg-open"):
                        return self._send(200, {"ok": False, "error": "xdg-open não encontrado."})
                    subprocess.Popen(["xdg-open", pasta], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                    return self._send(200, {"ok": True})
                return self._send(200, abrir_pasta_manual(str(corpo.get("id", ""))))
            except Exception as e:  # noqa: BLE001
                return self._send(200, {"ok": False, "error": str(e)})
        if u.path == "/api/uninstall":
            if not CLEAN_LOCK.acquire(blocking=False):
                return self._send(200, {"ok": False, "error": "outra operação em andamento"})
            try:
                liberado = desinstalar_app(corpo)
                registrar_limpeza("app", "Removeu dependências sem uso" if corpo.get("kind") == "orfaos"
                                 else "Removeu pacotes opcionais sem uso" if corpo.get("kind") == "opcionais"
                                 else "Desinstalou " + str(corpo.get("id", ""))[:60], liberado,
                                 itens=(getattr(remover_manual, "ultimos_itens", [])
                                        if corpo.get("kind") == "manual" else None))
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
        if u.path == "/api/phone/connect":
            return self._send(200, _celular.conectar_wifi(str(corpo.get("addr", ""))))
        if u.path == "/api/phone/pair":
            return self._send(200, _celular.parear_wifi(str(corpo.get("addr", "")), str(corpo.get("code", ""))))
        if u.path == "/api/phone/disconnect":
            return self._send(200, _celular.desconectar_wifi(str(corpo.get("serial", ""))))
        if u.path == "/api/phone/thumbs/clean":
            return self._send(200, _celular.limpar_miniaturas(str(corpo.get("serial", "")), dry=DRY))
        if u.path == "/api/phone/apps/uninstall":
            return self._send(200, _celular.desinstalar_app(str(corpo.get("serial", "")), str(corpo.get("package", "")), dry=DRY))
        if u.path == "/api/phone/scan/start":
            return self._send(200, _celular.scan_iniciar(str(corpo.get("serial", "")), bool(corpo.get("dups", True))))
        if u.path == "/api/phone/scan/cancel":
            return self._send(200, _celular.scan_cancelar())
        if u.path == "/api/phone/trash/move":
            return self._send(200, _celular.mover_para_lixeira(str(corpo.get("serial", "")), corpo.get("paths", []), dry=DRY))
        if u.path == "/api/phone/trash/restore":
            return self._send(200, _celular.restaurar_lixeira(str(corpo.get("serial", "")), corpo.get("ids", []), dry=DRY))
        if u.path == "/api/phone/trash/empty":
            ids = corpo.get("ids")
            return self._send(200, _celular.esvaziar_lixeira(str(corpo.get("serial", "")), ids=ids if isinstance(ids, list) else None, dry=DRY))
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
# Animacao Lottie do Tux (primeira geracao do Lottie AI, 6s/180 frames,
# 'Tux Tosses Trash Happy Hop') + player lottie-web 5.12.2 (MIT, (c) Bodymovin/
# Airbnb), embutidos comprimidos: o app toca 100% offline, sem CDN.
import base64 as _b64, zlib as _zlib
def _descompacta(txt):
    return _zlib.decompress(_b64.b64decode(txt))
TUX_LOTTIE_B64 = (
    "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"
    "vGtk3IYjx8mOecJDbFr5ZGdQqjryh3C29v0Z1uFQ989fx05A38M3IT4hgmuRs6O9E48QpRxFtbtGHje1ECcS4iuU4eH8IhZNba25"
    "wQTjcj7vvuuSm835QCN9mz4F7qm3VZAYuqde1O/QHV7zvrXz02apueAxnEq9UUtqYnaqUjs8REw9b36ng6vhj9ozgLsGROxGSyJ9"
    "SwCS+C0eREvtVksRkh10EGw7FFPGbJGY/B1G1YD+YOL23RorNsbh6enKBOr57UqYDpjMvxw19NCTzm30P2Nlkuox2PPuT+y1DlCx"
    "Y61gpBn1b34II3Tc3of2j+buDNPlNCevZIt7yjxTbz9MQWmsgvotEapriiFCPZMpZqhnYP3DewwDG8DEqXsMZeRkXUa+4D4D4vvU"
    "dLZ5+FbZ36bzrmub23barN7250Xd9ovxs9+aWbOsu2by5kvb3b/55R9vPnx98097E7zJbMNZ3RZ37j6ka+/arp7+Pv+8vGn++LoA"
    "mLP7rltcvX1781fZLrqbcr68eztrvqxu5hN46ECwsgQdELztlnU7aya/TO/mS3jup/bmX82krbP1+v8QOSN1"
)
LOTTIE_JS_B64 = (
    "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"
    "QIkO8WEm/+f/ARqR48M="
)

HTML = r'''<!doctype html>
<html lang="pt-BR"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Linux Clean Space</title>
<script nonce="__CSP_NONCE__">document.documentElement.dataset.theme="dark";document.documentElement.style.colorScheme="dark";try{localStorage.removeItem("lcs-theme")}catch(e){}</script>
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
.det{max-height:320px;overflow:auto}
.det .subrow{display:flex;align-items:center;gap:10px;padding:6px 6px;margin:0 -6px;border-radius:7px;cursor:pointer;color:var(--fg)}
.det .subrow:hover{background:var(--hover)}
.det .subrow input{margin:0;flex:none}
.det .subrow .sn{flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-weight:550}
.det .subrow .sn em{font-style:normal;font-weight:400;color:var(--faint);margin-left:8px;font-size:11.5px}
.det .subrow .ss{flex:none;color:var(--mut);font-variant-numeric:tabular-nums}
.imp{flex:none;font-size:10.5px;font-weight:600;padding:2px 7px;border-radius:999px;border:1px solid transparent;white-space:nowrap}
.imp-rapido{background:rgba(46,184,114,.14);color:#2eb872;border-color:rgba(46,184,114,.28)}
.imp-lento{background:rgba(76,141,255,.14);color:#6aa3ff;border-color:rgba(76,141,255,.28)}
.imp-revisar{background:rgba(245,166,35,.15);color:#f5a623;border-color:rgba(245,166,35,.3)}
.imp-perfil{background:rgba(244,114,182,.16);color:#f472b6;border-color:rgba(244,114,182,.35)}
/* actionbar */
.actionbar{position:fixed;left:var(--sw);right:0;bottom:0;background:color-mix(in srgb,var(--bg) 86%,transparent);backdrop-filter:saturate(140%) blur(10px);-webkit-backdrop-filter:saturate(140%) blur(10px);border-top:1px solid var(--line);padding:12px 24px;z-index:6}
.actionbar .in{max-width:1680px;margin:0 auto;display:flex;align-items:center;gap:12px}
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
.hist{border-color:color-mix(in srgb,var(--acc) 32%,var(--line));background:linear-gradient(180deg,color-mix(in srgb,var(--acc) 6%,var(--card)) 0%,var(--card) 100%)}
.hist-compact{border-color:color-mix(in srgb,var(--acc) 34%,var(--line));background:linear-gradient(90deg,color-mix(in srgb,var(--acc) 8%,var(--card)) 0%,var(--card) 100%);transition:border-color .16s ease,transform .16s ease}
.hist-compact:hover{border-color:var(--accb)}
.hist-compact .ti{background:var(--accs);color:var(--accsfg);border-color:var(--accb)}
.hist .ht2{display:flex;justify-content:space-between;align-items:center;gap:12px;flex-wrap:wrap;margin-bottom:14px}
.hist .ht-left{display:flex;align-items:center;gap:10px}
.hist .ht-ic{width:34px;height:34px;border-radius:10px;background:var(--accs);color:var(--accsfg);border:1px solid var(--accb);display:grid;place-items:center;flex:none}
.hist .ht-ic svg{width:17px;height:17px}
.hist .ht2 b{font-size:15px;font-weight:700;color:var(--fg)}
.hist .ht-sub{font-size:12px;color:var(--mut);margin-top:1px}
.tiles{display:grid;grid-template-columns:repeat(3,1fr);gap:10px}
.tile{background:var(--card2);border:1px solid var(--line);border-radius:12px;padding:13px 15px;display:flex;flex-direction:column;gap:3px;transition:border-color .15s ease,transform .15s ease}
.tile:hover{border-color:var(--line2);transform:translateY(-1px)}
.tile.hi{border-color:color-mix(in srgb,var(--ok) 34%,var(--line));background:color-mix(in srgb,var(--ok) 7%,var(--card2))}
.tile.hi b{color:var(--ok)}
.tile b{font-size:22px;font-weight:700;color:var(--fg);letter-spacing:-.35px;line-height:1.2;font-variant-numeric:tabular-nums}
.tile span{color:var(--mut);font-size:12px}
.hist .bars i{transition:transform .16s ease,filter .16s ease;cursor:pointer}
.hist .bars i:hover{transform:scaleY(1.08);filter:brightness(1.25)}
.hl{margin-top:14px;border-top:1px solid var(--line);padding-top:10px;font-size:12.5px;max-height:280px;overflow:auto;display:flex;flex-direction:column;gap:4px}
.hl .hl-row{display:flex;align-items:center;gap:12px;padding:8px 10px;border-radius:9px;background:var(--card2);border:1px solid transparent;transition:background .14s ease,border-color .14s ease}
.hl .hl-row:hover{background:var(--hover);border-color:var(--line)}
.hl .hd{color:var(--faint);width:108px;flex:none;font-variant-numeric:tabular-nums;font-size:12px}
.hl .hn{flex:1;min-width:0;display:flex;align-items:center;gap:8px;flex-wrap:wrap;color:var(--fg);font-weight:500}
.hl .hn-txt{overflow:hidden;text-overflow:ellipsis;white-space:nowrap;max-width:100%}
.hl .hz{font-weight:700;color:var(--ok);font-variant-numeric:tabular-nums;flex:none}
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
.app-lead{display:flex;align-items:center;gap:10px}
.app-chk{width:16px;height:16px;flex:none;cursor:pointer;accent-color:var(--acc);margin:0}
.app-chk-sp{width:16px;height:16px;flex:none;display:inline-block}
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
.modal{background:var(--card);border:1px solid var(--line);border-radius:16px;padding:22px;max-width:560px;width:100%;max-height:88vh;overflow:auto;box-shadow:0 24px 48px rgba(0,0,0,.32);position:relative}
.modal-scroll-down{position:sticky;bottom:6px;margin-left:auto;margin-top:-36px;display:grid;place-items:center;width:36px;height:36px;border-radius:50%;background:var(--acc);color:#fff;border:1px solid rgba(255,255,255,.18);box-shadow:0 8px 22px rgba(0,0,0,.48);cursor:pointer;z-index:6;transition:transform .16s ease,background .16s ease}
.modal-scroll-down:hover{background:#5c98ff;transform:translateY(2px)}
.modal-scroll-down[hidden]{display:none}
.g-temp{position:relative;height:7px;border-radius:999px;background:linear-gradient(90deg,#3b82f6 0%,#22c55e 38%,#f59e0b 70%,#ef4444 100%);margin-top:8px}
.g-pin{position:absolute;top:50%;width:12px;height:12px;border-radius:50%;background:#fff;border:2px solid #0b0e14;box-shadow:0 1px 6px rgba(0,0,0,.6);transform:translate(-50%,-50%)}
.g-bar{height:7px;border-radius:999px;background:var(--track);overflow:hidden;margin-top:8px}
.g-fill{height:100%;border-radius:999px;transition:width .25s ease}
.g-lbl{display:flex;align-items:center;justify-content:space-between;gap:6px;margin-top:5px;font-size:11px;font-weight:600}
.g-pill{display:inline-flex;align-items:center;gap:5px;margin-top:7px;padding:2px 8px;border-radius:999px;font-size:11px;font-weight:650}
.g-pill.ok{background:color-mix(in srgb,var(--ok) 14%,transparent);color:var(--ok);border:1px solid color-mix(in srgb,var(--ok) 30%,transparent)}
.g-pill.warn{background:color-mix(in srgb,var(--warn) 14%,transparent);color:var(--warn);border:1px solid color-mix(in srgb,var(--warn) 30%,transparent)}
.g-pill.err{background:color-mix(in srgb,var(--err) 14%,transparent);color:var(--err);border:1px solid color-mix(in srgb,var(--err) 30%,transparent)}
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
.dup-grid{display:flex;flex-direction:column;gap:8px;margin-top:10px}
.dup-copy{display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap;border:1px solid var(--line);border-radius:10px;padding:10px 14px;background:var(--card2);min-width:0;transition:border-color .14s ease,background .14s ease}
.dup-copy.is-sel{border-color:color-mix(in srgb,var(--err) 52%,var(--line));background:color-mix(in srgb,var(--err) 10%,var(--card2))}
.dup-copy .dup-left{display:flex;align-items:center;gap:10px;flex:1;min-width:220px}
.dup-copy .dup-meta{min-width:0;flex:1}
.dup-copy .dp{font-weight:600;font-size:13px;color:var(--fg);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.dup-copy .dc{font-size:12px;color:var(--mut);margin-top:2px}
.dup-copy .dr{display:flex;gap:8px;align-items:center;flex-wrap:wrap;flex:none}
.tr-sec{margin-top:10px}.tr-sec h5{margin:0 0 6px;font-size:12.5px;color:var(--fg)}
.tr-sec ul{margin:0;padding-left:18px;color:var(--mut);font-size:12.5px;max-height:150px;overflow:auto}
.holdbtn{position:relative;overflow:hidden;isolation:isolate}
.holdbtn::after{content:"";position:absolute;inset:0;width:0;background:rgba(255,255,255,.28);z-index:-1}
.holdbtn.holding::after{width:100%;transition:width 1.2s linear}
.iso-prev{border:1px solid var(--line);border-radius:10px;padding:10px 12px;margin-top:10px;background:var(--hover)}
.iso-prev .chips{margin-top:6px}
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
/* ===== 3.0 — acabamento macOS (claro/escuro) ===== */
:root{
  color-scheme:dark;
  --bg:#0c0c0e;--side:rgba(20,20,23,.82);--card:#151518;--card2:#1c1c20;--card3:#101013;
  --hover:#1e1e22;--hover2:#28282d;
  --fg:#f5f5f7;--mut:#a1a1a6;--faint:#7d7d84;--line:#26262b;--line2:#35353b;--track:#26262b;
  --acc:#0a84ff;--accfg:#fff;--accs:rgba(10,132,255,.14);--accsfg:#8ec5ff;--accb:rgba(10,132,255,.28);
  --ok:#30d158;--oks:rgba(48,209,88,.13);--okfg:#8ee6a3;--okb:rgba(48,209,88,.25);
  --warn:#ffd60a;--warns:rgba(255,214,10,.12);--warnb:rgba(255,214,10,.24);
  --err:#ff453a;--errs:rgba(255,69,58,.13);--errsfg:#ffb4ae;--errb:rgba(255,69,58,.25);
  --sh:0 1px 2px rgba(0,0,0,.16);--sw:248px;--r:12px;--rsm:8px;--pad:16px 18px;
}
html,body{background:var(--bg)}
body{font-size:13.5px;line-height:1.5;letter-spacing:-.01em}
#side{background:var(--side);backdrop-filter:saturate(180%) blur(20px);-webkit-backdrop-filter:saturate(180%) blur(20px);border-right:1px solid color-mix(in srgb,var(--line) 70%,transparent);padding:14px 10px}
.brand{font-size:15px;font-weight:650;padding:6px 10px 14px;gap:9px;letter-spacing:-.2px}
.brand img{width:26px;height:26px;border-radius:7px}
.nav{min-height:34px;border-radius:7px;padding:6px 9px;font-size:13px;gap:9px}
.nav svg{width:18px;height:18px;stroke-width:1.8}
.nav:hover{background:color-mix(in srgb,var(--hover) 72%,transparent)}
.nav.on{background:var(--hover2);color:var(--fg);border-color:transparent;box-shadow:none}
.nav.on svg{color:var(--acc)}
.nav.on::before{display:none}
.nav .nb{background:color-mix(in srgb,var(--fg) 8%,transparent);border-color:transparent;border-radius:5px;font-size:11px;line-height:17px;padding:0 5px}
.nav.on .nb{background:var(--accs);color:var(--accsfg)}
.nsec{font-size:10.5px;letter-spacing:.55px;padding:13px 10px 5px;color:var(--faint)}
#main{margin-left:var(--sw)}
#app{max-width:1680px;width:100%;padding:28px 36px 120px}
.crumb{font-size:22px;font-weight:700;letter-spacing:-.5px;margin:0 0 20px;gap:6px}
.crumb span{font-weight:500;color:var(--faint)}
.crumb i{color:var(--faint);font-weight:400}
.pagehead{display:flex;align-items:flex-end;justify-content:space-between;gap:14px;flex-wrap:wrap;margin-bottom:14px}
.page-title{font-size:20px;font-weight:700;letter-spacing:-.35px}
.page-sub{font-size:12.5px;color:var(--mut);margin-top:3px;line-height:1.5}
.card{background:var(--card);border:1px solid var(--line);border-radius:var(--r);padding:var(--pad);margin-bottom:10px;box-shadow:var(--sh)}
.card.compact{padding:12px 14px}
.card-head.mb{margin-bottom:12px}
.card-title{font-size:14px;font-weight:650}
.card-sub{font-size:12.5px}
.toolbar{gap:7px}
.tools{gap:8px;margin-bottom:12px}
.tools input,.tools select,select.sel{background:var(--card);border:1px solid var(--line2);border-radius:8px;padding:7px 11px;font-size:13px;min-height:34px;box-shadow:0 1px 0 rgba(0,0,0,.02)}
.tools input{min-width:200px}
.tools input::placeholder{color:var(--faint)}
.btn{border-radius:8px;padding:6px 12px;font-size:12.5px;font-weight:550;min-height:31px;box-shadow:0 1px 1px rgba(0,0,0,.05)}
.btn.sm{min-height:26px;padding:4px 9px;font-size:11.5px;border-radius:6px}
.btn.pri{background:var(--acc);border-color:transparent;box-shadow:0 1px 2px rgba(0,0,0,.16)}
.btn.pri:hover{filter:brightness(1.08)}
.btn.danger{background:var(--err);border-color:transparent}
.btn.dng{background:var(--errs);color:var(--errsfg);border-color:var(--errb)}
.btn:disabled{opacity:.4}
.chip{border-radius:7px;padding:5px 11px;font-size:12.5px;min-height:29px;border-color:var(--line2);background:transparent}
.chip:hover{background:var(--hover)}
.chip.on{background:var(--acc);color:#fff;border-color:transparent;font-weight:550}
.chip .cnt{opacity:.62;margin-left:5px;font-size:10.5px}
.segctl{display:inline-flex;background:var(--card2);border:1px solid var(--line);border-radius:9px;padding:2px;gap:2px;flex-wrap:wrap}
.segctl button{border:0;background:transparent;color:var(--mut);font:inherit;font-size:12.5px;font-weight:500;padding:5px 11px;border-radius:7px;cursor:pointer;line-height:1.4}
.segctl button:hover{color:var(--fg)}
.segctl button.on{background:var(--card);color:var(--fg);box-shadow:0 1px 2px rgba(0,0,0,.12);font-weight:600}
.stickybar{position:sticky;top:0;z-index:4;padding:10px 0 8px;margin:0 -2px 4px;background:color-mix(in srgb,var(--bg) 86%,transparent);backdrop-filter:saturate(160%) blur(14px);-webkit-backdrop-filter:saturate(160%) blur(14px)}
.search{position:relative;flex:1;min-width:200px}
.search svg{position:absolute;left:10px;top:50%;transform:translateY(-50%);width:15px;height:15px;fill:none;stroke:var(--faint);stroke-width:2;pointer-events:none}
.search input{padding-left:32px;width:100%}
.fbar{padding:12px 14px;display:flex;flex-direction:column;gap:10px}
.fb-tools{display:flex;gap:8px;align-items:center}
.fb-tools .search{flex:1;min-width:0}
.fb-tools .search input{width:100%;min-width:0;min-height:34px;background:var(--card);border:1px solid var(--line2);border-radius:8px;padding:7px 11px 7px 32px;font:inherit;font-size:13px;color:var(--fg)}
.fb-tools .search input:focus{outline:2px solid rgba(76,141,255,.28);outline-offset:0;border-color:var(--accb)}
.fb-tools .search input::placeholder{color:var(--faint)}
.fb-filters{display:flex;flex-wrap:wrap;align-items:center;gap:8px 20px}
.fgrp{display:flex;align-items:center;gap:8px;flex-wrap:wrap}
.flab{font-size:10.5px;font-weight:650;letter-spacing:.06em;text-transform:uppercase;color:var(--faint)}
.fsum{margin-left:auto;display:flex;align-items:center;gap:12px;font-size:12.5px;color:var(--mut);white-space:nowrap}
.segctl .cnt{opacity:.55;margin-left:6px;font-size:10.5px;font-weight:500}
.segpair{display:inline-flex;align-items:center;border-radius:7px}
.segpair.on{background:var(--card);box-shadow:0 1px 2px rgba(0,0,0,.12)}
.segpair>button{padding-right:3px}
.segpair>button.on{background:transparent;box-shadow:none}
.selwrap{position:relative;display:inline-flex;align-items:center}
.selwrap select{appearance:none;-webkit-appearance:none;cursor:pointer;background:var(--card);color:var(--fg);border:1px solid var(--line2);border-radius:8px;padding:6px 30px 6px 11px;font:inherit;font-size:13px;min-height:34px;line-height:1.3}
.selwrap select:focus{outline:2px solid rgba(76,141,255,.28);outline-offset:0;border-color:var(--accb)}
.selwrap::after{content:"";position:absolute;right:12px;top:50%;width:5px;height:5px;border-right:1.6px solid var(--mut);border-bottom:1.6px solid var(--mut);transform:translateY(-70%) rotate(45deg);pointer-events:none}
.selwrap.mini select{border:0;background:transparent;box-shadow:none;min-height:0;padding:4px 18px 4px 2px;font-size:12.5px;font-weight:600;color:var(--mut)}
.selwrap.mini::after{right:6px;width:4px;height:4px}
.segpair.on .selwrap.mini select{color:var(--fg)}
@media(max-width:820px){.fsum{margin-left:0;width:100%;justify-content:space-between}}
.list{background:var(--card);border:1px solid var(--line);border-radius:var(--r);overflow:hidden;margin-bottom:12px;box-shadow:var(--sh)}
.list>.card,.list>.frow,.list>.trrow{border:0;border-top:1px solid var(--line);border-radius:0;margin:0;box-shadow:none;background:transparent}
.list>.card:first-child,.list>.frow:first-child,.list>.trrow:first-child{border-top:0}
.list>.card:hover,.list>.frow:hover,.list>.trrow:hover{background:var(--hover)}
.list .app{padding:11px 14px}
.app{gap:12px}
.aic{width:36px;height:36px;border-radius:9px;background:var(--card2);border-color:var(--line)}
.aic img{inset:2px;width:30px;height:30px;border-radius:6px}
.aic.rt{background:var(--accs);color:var(--accsfg);border-color:var(--accb)}
.app .t{font-size:13.5px;font-weight:600}
.app .s,.app .d{font-size:11.5px}
.app .r{min-width:100px;gap:5px}
.app .r .sz2{font-size:13px}
.uwhere{font-size:11px;color:var(--faint);margin-top:2px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.uwhere b{color:var(--mut);font-weight:500}
.badge{font-size:10.5px;padding:1px 7px;border-radius:6px;background:var(--card2);border-color:var(--line)}
.pill{background:var(--accs);border-color:var(--accb);color:var(--accsfg);font-size:10.5px;padding:3px 8px;border-radius:6px}
.actionbar{background:color-mix(in srgb,var(--bg) 84%,transparent);border-top:1px solid var(--line);padding:10px 24px}
.actionbar .in{gap:10px}
.actionbar .btn{min-height:32px}
.hero{padding:18px 20px;border-radius:var(--r)}
.hero .hs b{font-size:22px}
.hero .ht{font-size:12px;text-transform:uppercase;letter-spacing:.4px}
.tiles{gap:8px}
.tile{border-radius:10px;padding:11px 13px;background:var(--card2)}
.tile b{font-size:24px}
.grp{margin:16px 2px 6px}
.lst{border-radius:var(--r)}
.lst .grp,.lst .grp.tg{padding:12px 14px}
.lst .card{padding:12px 14px 12px 24px}
.hdopts{gap:8px}
.hdopts .card{padding:16px 18px}
.hdgrid i{height:10px;border-radius:2px}
.hdside{width:200px}
.hdstat{gap:5px 10px}
.hdkv div{padding:5px 0}
.isop{padding:14px 16px}
.tip{border-radius:9px;padding:9px 12px;font-size:12px}
.banner{border-radius:9px;padding:9px 12px;font-size:12.5px}
.modal{border-radius:14px;padding:20px;box-shadow:0 30px 70px rgba(0,0,0,.4)}
.modalbg{background:rgba(0,0,0,.42);backdrop-filter:blur(6px);-webkit-backdrop-filter:blur(6px)}
.empty{padding:32px 18px}
.det,.hl,.pv,.smart-hist{border-color:var(--line)}
.hdlast{display:flex;flex-direction:column;margin-top:8px}
.hlrow{display:flex;align-items:center;gap:12px;padding:9px 0;border-top:1px solid var(--line)}
.hlrow:first-child{border-top:0}
.hlrow>div:first-child{flex:1;min-width:0;display:flex;flex-direction:column}
.hlrow b{font-size:12.5px;font-weight:600}
.hlrow span{font-size:11.5px;color:var(--mut)}
.hlrow .hlres{font-size:12px;color:var(--mut);text-align:right}
.hlrow .btn{flex:none}
.hdgrid i.c1,.hdleg i.c1{background:var(--ok)}
.hdgrid i.c2,.hdleg i.c2{background:var(--warn)}
.hdgrid i.c3,.hdleg i.c3{background:var(--err)}
.about{border-radius:var(--r)}
.about-hero{border-bottom-color:var(--line)}
.about-body{padding:16px 18px}
.afeat{background:var(--card2)}
.splash-title{letter-spacing:-.8px}
.legend span{border-bottom-color:var(--line)}
.tr2{border-bottom-color:var(--line)}
.det{border-top-color:var(--line)}
.hist .hl{border-top-color:var(--line)}
.frow .r small{color:var(--mut)}
::-webkit-scrollbar{width:10px;height:10px}
::-webkit-scrollbar-thumb{background:color-mix(in srgb,var(--mut) 28%,transparent);border-radius:99px;border:3px solid transparent;background-clip:content-box}
::-webkit-scrollbar-track{background:transparent}
@media(max-width:900px){#app{padding:24px 20px 120px}}
@media(max-width:820px){:root{--sw:64px}#side{padding:10px 6px}.nav{justify-content:center;padding:8px}.nav .nt,.nav .nb,.brand span{display:none}.brand{justify-content:center;padding:6px 0 10px}#app{padding:20px 14px 120px}.pagehead{align-items:flex-start}}
/* ===== Categorias em estilo de app de celular ===== */
.lst.cats{background:transparent;border:0;box-shadow:none;border-radius:0;overflow:visible;display:flex;flex-direction:column;gap:12px;margin:18px 0 10px}
.lst.cats .lg{border:1px solid var(--line);border-radius:22px;background:linear-gradient(180deg,color-mix(in srgb,var(--tc) 9%,var(--card)),var(--card) 100px);box-shadow:var(--sh);overflow:hidden;transition:border-color .15s}
.lst.cats .lg+.lg{border-top:1px solid var(--line)}
.lst.cats .lg:hover{border-color:color-mix(in srgb,var(--tc) 38%,var(--line))}
.lst.cats .grp,.lst.cats .grp.tg{padding:16px;gap:14px;align-items:center}
.lst.cats .grp.tg:hover{background:transparent}
.lst.cats .grp.tg:active{background:color-mix(in srgb,var(--tc) 8%,transparent)}
.lst.cats .gi{width:48px;height:48px;border-radius:15px}
.lst.cats .gi svg{width:24px;height:24px}
.lst.cats .gx{gap:3px}
.lst.cats .grp .gt{font-size:16px;font-weight:650;letter-spacing:-.2px}
.lst.cats .grp .gs{white-space:normal;line-height:1.35;font-size:12.5px;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden}
.lst.cats .gbar{display:block;height:4px;border-radius:999px;background:var(--track);margin-top:8px;overflow:hidden}
.lst.cats .gbar i{display:block;height:100%;border-radius:inherit;background:var(--tc);transition:width .3s}
.lst.cats .gr{display:flex;flex-direction:column;align-items:flex-end;gap:7px;flex:none}
.lst.cats .grp .gz{font-size:17px;font-weight:700;letter-spacing:-.3px;min-width:0}
.lst.cats .grp .gm{display:inline-flex;align-items:center;padding:4px 11px;margin:0;border-radius:999px;border:1px solid var(--accb);background:var(--accs);color:var(--accsfg);font-size:11.5px;font-weight:600;line-height:1.2;white-space:nowrap;cursor:pointer}
.lst.cats .grp .gm:hover{background:var(--accb)}
.lst.cats .card{margin:0;padding:14px 16px;border-top:1px solid var(--line);background:transparent}
@media (max-width:560px){.lst.cats .grp .gs{-webkit-line-clamp:3}.lst.cats .grp,.lst.cats .grp.tg{padding:14px 12px;gap:11px}}
/* ===== Bolhas ===== */
.bub{padding:22px 18px 16px;margin:18px 0 10px;border-radius:26px;background:radial-gradient(120% 80% at 50% -10%,color-mix(in srgb,var(--ok) 9%,var(--card)),var(--card) 68%)}
.bub .bh{text-align:center}
.bub .bt{font-size:18px;font-weight:700;letter-spacing:-.3px}
.bub .bg{color:var(--ok);font-size:24px}
.bub .bs{font-size:13px;color:var(--mut);margin-top:4px;line-height:1.4}
.bub .bw{display:flex;flex-wrap:wrap;justify-content:center;align-items:center;gap:14px 16px;padding:22px 2px 10px;min-height:150px}
.bb{--bc:var(--ok);display:flex;flex-direction:column;align-items:center;gap:6px;width:max(var(--d),96px);margin-top:var(--o);padding:0;border:0;background:none;font:inherit;color:var(--fg);cursor:pointer;-webkit-tap-highlight-color:transparent}
.bb.b-warn{--bc:var(--warn)}.bb.b-man{--bc:var(--acc)}
.bb .bo{position:relative;width:var(--d);height:var(--d);border-radius:50%;display:flex;align-items:center;justify-content:center;color:var(--bc);background:radial-gradient(circle at 32% 26%,color-mix(in srgb,var(--bc) 34%,transparent),color-mix(in srgb,var(--bc) 9%,transparent) 72%);border:1.5px solid color-mix(in srgb,var(--bc) 48%,transparent);transition:transform .22s cubic-bezier(.3,1.6,.5,1),box-shadow .22s,background .22s}
.bb.b-man .bo{border-style:dashed}
.bb .bo svg{width:calc(var(--d)*.4);height:calc(var(--d)*.4);fill:none;stroke:currentColor;stroke-width:1.7;stroke-linecap:round;stroke-linejoin:round}
.bb:hover .bo{transform:scale(1.05)}
.bb:active .bo{transform:scale(.93)}
.bb.on .bo{color:#fff;border-color:transparent;background:radial-gradient(circle at 32% 26%,color-mix(in srgb,var(--bc) 62%,#fff),var(--bc) 74%);box-shadow:0 12px 30px -10px color-mix(in srgb,var(--bc) 85%,transparent),inset 0 2px 0 rgba(255,255,255,.35);transform:scale(1.06)}
.bb.on.part .bo{border:2px dashed rgba(255,255,255,.7)}
.bb .bk{position:absolute;top:-2px;right:-2px;width:24px;height:24px;border-radius:50%;background:#fff;color:var(--bc);font-style:normal;font-weight:800;font-size:14px;display:flex;align-items:center;justify-content:center;box-shadow:0 2px 8px rgba(0,0,0,.35)}
.bb.pop .bo{animation:bbpop .38s cubic-bezier(.3,1.6,.5,1)}
@keyframes bbpop{0%{transform:scale(.82)}60%{transform:scale(1.14)}100%{transform:scale(1.06)}}
.bb em{font-style:normal;font-size:12.5px;font-weight:650;text-align:center;line-height:1.2;max-width:100%;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden}
.bb small{font-size:11.5px;color:var(--mut);margin-top:-3px}
.bb:focus-visible .bo{outline:2px solid var(--acc);outline-offset:3px}
.bb:disabled{opacity:.55;cursor:default}
@media (prefers-reduced-motion:reduce){.bb .bo,.bb.pop .bo{animation:none;transition:none}}
/* ===== Painel unificado, pílulas e raio-X ===== */
.bub .be{font-size:11px;font-weight:700;letter-spacing:.8px;text-transform:uppercase;color:var(--mut);margin-bottom:4px}
.bub .bq{margin:14px auto 0;border-radius:999px;padding:11px 24px}
.bub .bundo{display:inline-flex;align-items:center;gap:6px;margin:0;padding:6px 12px;border:1px solid var(--line2);border-radius:9px;background:var(--card2);color:var(--fg);font:inherit;font-size:12.5px;font-weight:600;cursor:pointer;transition:background .15s,border-color .15s}
.bub .bundo:hover:not(:disabled){background:var(--hover);border-color:var(--accb)}
.bb.foc .bo{box-shadow:0 0 0 3px color-mix(in srgb,var(--bc) 30%,transparent)}
.bb.foc.on .bo{box-shadow:0 0 0 3px color-mix(in srgb,var(--bc) 30%,transparent),0 12px 30px -10px color-mix(in srgb,var(--bc) 85%,transparent),inset 0 2px 0 rgba(255,255,255,.35)}
.bchips{display:flex;flex-wrap:wrap;justify-content:center;gap:10px;margin-top:14px}
.gch{--bc:var(--ok);display:flex;align-items:center;gap:10px;padding:9px 12px;border-radius:16px;border:1.5px solid color-mix(in srgb,var(--bc) 38%,var(--line));background:color-mix(in srgb,var(--bc) 7%,transparent);color:var(--fg);font:inherit;text-align:left;cursor:pointer;transition:background-color .15s,border-color .15s}
.gch.b-warn{--bc:var(--warn)}.gch.b-man{--bc:var(--acc)}
.gch:hover{background:color-mix(in srgb,var(--bc) 14%,transparent)}
.gch.on{background:color-mix(in srgb,var(--bc) 16%,transparent);border-color:var(--bc)}
.gch.static{cursor:default;border-style:dashed}.gch.static:hover{background:color-mix(in srgb,var(--bc) 7%,transparent)}
.gch .dt{width:11px;height:11px;border-radius:50%;background:var(--bc);flex:none;box-shadow:0 0 0 4px color-mix(in srgb,var(--bc) 18%,transparent)}
.gch .gtx{display:flex;flex-direction:column;line-height:1.25}
.gch .gtx b{font-size:13px;font-weight:650}.gch .gtx small{font-size:11.5px;color:var(--mut)}
.gch .gck{width:22px;height:22px;border-radius:50%;border:1.5px solid color-mix(in srgb,var(--bc) 50%,transparent);display:flex;align-items:center;justify-content:center;font-size:13px;font-weight:800;color:var(--bc);flex:none}
.gch.on .gck{background:var(--bc);border-color:var(--bc);color:#fff}
.gch.static .gck{display:none}
.gch:disabled{opacity:.55;cursor:default}
.bdet.card{--bc:var(--ok);margin:12px 0 10px;padding:16px;border-radius:22px;border:1px solid color-mix(in srgb,var(--bc) 28%,var(--line));background:linear-gradient(180deg,color-mix(in srgb,var(--bc) 8%,var(--card)),var(--card) 90px)}
.bdet.b-warn{--bc:var(--warn)}
.bdet .bdh{display:flex;align-items:center;gap:14px}
.bdet .bdo{width:52px;height:52px;border-radius:50%;flex:none;display:flex;align-items:center;justify-content:center;color:#fff;background:radial-gradient(circle at 32% 26%,color-mix(in srgb,var(--bc) 62%,#fff),var(--bc) 74%);box-shadow:0 10px 24px -10px color-mix(in srgb,var(--bc) 85%,transparent),inset 0 2px 0 rgba(255,255,255,.35)}
.bdet .bdo svg{width:24px;height:24px;fill:none;stroke:currentColor;stroke-width:1.8;stroke-linecap:round;stroke-linejoin:round}
.bdet .bdm{flex:1;min-width:0}
.bdet .bdt{font-size:16px;font-weight:700;letter-spacing:-.2px}
.bdet .bdd{font-size:12.5px;color:var(--mut);line-height:1.4;margin-top:2px}
.bdet .bdr{display:flex;flex-direction:column;align-items:flex-end;gap:8px;flex:none}
.bdet .bdr b{font-size:17px;font-weight:700;letter-spacing:-.3px}
.sw{position:relative;width:48px;height:28px;padding:0;border:1px solid var(--line2);border-radius:999px;background:var(--track);cursor:pointer;transition:background-color .18s,border-color .18s;flex:none}
.sw i{position:absolute;top:2px;left:2px;width:22px;height:22px;border-radius:50%;background:#fff;box-shadow:0 1px 4px rgba(0,0,0,.4);transition:transform .2s cubic-bezier(.3,1.5,.5,1)}
.sw.on{background:var(--bc,var(--acc));border-color:var(--bc,var(--acc))}.sw.on i{transform:translateX(20px)}
.sw.on.part{background:repeating-linear-gradient(135deg,var(--bc) 0 6px,color-mix(in srgb,var(--bc) 55%,transparent) 6px 12px)}
.sw:disabled{opacity:.55;cursor:default}
.sw:focus-visible,.bdl:focus-visible,.gch:focus-visible{outline:2px solid var(--acc);outline-offset:2px}
.bdet .bdw{margin-top:12px;padding:8px 12px;border-radius:12px;font-size:12.5px;background:var(--warns);color:var(--warn)}
.bdet .bdl{display:block;margin:12px 0 0;padding:6px 0;background:none;border:0;color:var(--accsfg);font:inherit;font-size:13px;font-weight:600;cursor:pointer}
.bdet .det{margin-top:6px}
.vlink{display:block;margin:6px auto 16px;background:none;border:0;color:var(--faint);font:inherit;font-size:12px;cursor:pointer;text-decoration:underline;text-underline-offset:3px}
.vlink:hover{color:var(--mut)}
/* ===== v3: tanque, legenda e cartão da bolha ===== */
.bub .tank{height:7px;max-width:380px;width:100%;margin:8px 0 6px;border-radius:99px;background:var(--track);overflow:hidden}
.bub .tank i{display:block;height:100%;border-radius:99px;background:linear-gradient(90deg,#3b82f6,#60a5fa);transition:width .35s cubic-bezier(.3,1.2,.5,1)}
.bleg{display:flex;flex-wrap:wrap;justify-content:center;gap:6px 18px;margin-top:12px;font-size:12px;color:var(--mut)}
.bleg span{display:inline-flex;align-items:center;gap:6px}
.bleg i{width:9px;height:9px;border-radius:50%;background:var(--ok)}
.bleg .g2 i{background:var(--warn)}.bleg .g3 i{background:var(--acc)}
.bdet .be{font-size:11px;font-weight:700;letter-spacing:.8px;text-transform:uppercase;color:var(--mut);margin-bottom:2px}
.bdet .bsz{margin-left:8px;font-size:14px;font-weight:600;color:var(--mut)}
.bdet .bda{display:flex;align-items:center;flex-wrap:wrap;gap:8px 16px;margin-top:14px}
.bdet .bdb{border-radius:999px;padding:9px 20px}
.bdet .bda .bdl{margin:0;padding:6px 0}
/* ===== v4: lista dos marcados e fotos dos apps ===== */
.bdet .bdh2{margin:14px 0 4px;font-size:12.5px;color:var(--mut)}
.det .subrow .aic{flex:none;width:34px;height:34px;border-radius:9px}
.det .subrow .aic img{inset:2px;width:28px;height:28px}
.mk.card{margin:10px 0;padding:14px 16px;border-radius:22px}
.mk .mkh{display:flex;justify-content:space-between;align-items:baseline;font-size:12.5px;color:var(--mut);margin-bottom:4px}
.mk .mkh b{font-size:14px;color:var(--fg)}
.mk .mkr{--bc:var(--ok);display:flex;align-items:center;gap:6px;border-top:1px solid var(--line)}
.mk .mkr.b-warn{--bc:var(--warn)}
.mk .mkh+.mkr{border-top:0}
.mk .mkb{flex:1;min-width:0;display:flex;align-items:center;gap:12px;padding:9px 0;background:none;border:0;color:var(--fg);font:inherit;text-align:left;cursor:pointer}
.mk .mki{width:30px;height:30px;border-radius:50%;flex:none;display:flex;align-items:center;justify-content:center;color:var(--bc);background:color-mix(in srgb,var(--bc) 16%,transparent)}
.mk .mki svg{width:16px;height:16px;fill:none;stroke:currentColor;stroke-width:1.8;stroke-linecap:round;stroke-linejoin:round}
.mk .mkt{flex:1;min-width:0;display:flex;flex-direction:column;line-height:1.25}
.mk .mkt b{font-size:13.5px;font-weight:650}.mk .mkt small{font-size:11.5px;color:var(--mut)}
.mk .mkz{flex:none;font-size:13.5px;font-weight:650;font-variant-numeric:tabular-nums}
.mk .mkx{flex:none;width:28px;height:28px;border-radius:50%;border:0;background:var(--hover);color:var(--mut);font-size:12px;cursor:pointer}
.mk .mkx:hover{color:var(--fg)}
.mk .mkq{display:flex;justify-content:space-between;align-items:baseline;border-top:1px solid var(--line2);margin-top:4px;padding-top:10px;font-size:13px;color:var(--mut)}
.mk .mkq b{font-size:17px;color:var(--ok)}
.mk button:focus-visible{outline:2px solid var(--acc);outline-offset:2px}
/* ===== v5: abas, linhas finas ===== */
.ptabs{display:flex;gap:4px;width:max-content;max-width:100%;margin:12px auto 0;padding:4px;border-radius:999px;background:var(--hover)}
.ptabs button{border:0;background:none;color:var(--mut);font:inherit;font-size:13px;font-weight:600;padding:7px 16px;border-radius:999px;cursor:pointer}
.ptabs button.on{background:var(--card);color:var(--fg);box-shadow:0 1px 4px rgba(0,0,0,.25)}
.ptabs button:focus-visible{outline:2px solid var(--acc);outline-offset:2px}
.ptabs+.card{margin-top:8px}
/* ---- v6: herói, gaveta, chips, seletor ---- */
.vsw{display:inline-flex;gap:2px;width:max-content;margin:0;padding:3px;border-radius:999px;background:var(--hover);border:1px solid var(--line)}
.vsw button{border:0;background:none;color:var(--mut);font:inherit;font-size:12.5px;font-weight:600;padding:6px 14px;border-radius:999px;cursor:pointer}
.vsw button.on{background:var(--card);color:var(--fg);box-shadow:0 1px 4px rgba(0,0,0,.25)}
.vsw button:focus-visible{outline:2px solid var(--acc);outline-offset:2px}
.bub .hx .hl{font-size:11.5px;font-weight:700;letter-spacing:1px;text-transform:uppercase;color:var(--mut)}
.bub .hx .hn{font-size:34px;font-weight:800;letter-spacing:-1px;line-height:1.1;color:var(--acc);font-variant-numeric:tabular-nums;margin-top:2px}
.bsafe{display:inline-flex;align-items:center;gap:8px;margin:0;padding:9px 18px;border:1px solid rgba(96,165,250,.35);border-radius:10px;background:linear-gradient(180deg,#3b82f6,#2563eb);color:#ffffff;font:inherit;font-size:13.5px;font-weight:650;cursor:pointer;box-shadow:0 6px 18px -8px rgba(59,130,246,.6);transition:transform .15s,filter .15s,box-shadow .15s}
.bsafe:hover:not(:disabled){transform:translateY(-1px);filter:brightness(1.08);box-shadow:0 10px 22px -10px rgba(59,130,246,.75)}.bsafe:active{transform:scale(.98)}
.bsafe:disabled{opacity:.55;cursor:default}
.mkc{display:flex;flex-wrap:wrap;justify-content:center;gap:6px;margin:12px auto 0;max-width:560px}
.mkc .ch{--bc:var(--ok);display:inline-flex;align-items:center;border-radius:999px;overflow:hidden;background:color-mix(in srgb,var(--bc) 14%,transparent);border:1px solid color-mix(in srgb,var(--bc) 38%,transparent)}
.mkc .ch.b-warn{--bc:var(--warn)}
.mkc .ch button{border:0;background:none;color:var(--fg);font:inherit;font-size:12px;padding:5px 6px 5px 12px;cursor:pointer}
.mkc .ch button+button{padding:5px 11px 5px 4px;color:var(--mut)}
.mkc .ch button+button:hover{color:var(--fg)}
.mkc .ch button:focus-visible{outline:2px solid var(--acc);outline-offset:-2px}
.bb .bv{margin-top:2px;padding:4px 11px;border-radius:999px;font-size:11.5px;font-weight:650;color:var(--accsfg);background:color-mix(in srgb,var(--acc) 15%,transparent);cursor:pointer;white-space:nowrap}
.bb .bv:hover{background:color-mix(in srgb,var(--acc) 28%,transparent)}
.bb .bi{position:absolute;top:-3px;left:-3px;width:22px;height:22px;border-radius:50%;background:var(--card);border:1px solid var(--line);color:var(--mut);font:italic 700 12px Georgia,serif;display:flex;align-items:center;justify-content:center;cursor:pointer;z-index:2}
.bb .bi:hover{color:var(--fg);border-color:var(--bc)}
.bb.on .bo::after{content:"";position:absolute;inset:-7px;border-radius:50%;border:2px solid var(--bc);opacity:0;pointer-events:none;animation:bring 2s ease-out infinite}
@keyframes bring{0%{opacity:.55;transform:scale(.96)}100%{opacity:0;transform:scale(1.1)}}
@media (prefers-reduced-motion:reduce){.bb.on .bo::after{animation:none}}
.bleg button{display:inline-flex;align-items:center;gap:6px;background:none;border:0;color:var(--mut);font:inherit;font-size:12px;padding:3px 9px;border-radius:999px;cursor:pointer}
.bleg button:hover{background:var(--hover);color:var(--fg)}
.sheetbg{position:fixed;inset:0;z-index:14;background:rgba(0,0,0,.5);animation:sfade .2s ease-out}
.sheet{position:fixed;left:var(--sw);right:0;bottom:0;z-index:15;max-width:640px;margin:0 auto;max-height:82vh;overflow:auto;padding:10px 16px 20px;border-radius:26px 26px 0 0;background:var(--card);border:1px solid var(--line);border-bottom:0;box-shadow:0 -24px 60px -24px rgba(0,0,0,.7);animation:sup .26s cubic-bezier(.2,.9,.3,1)}
.sheet .sgrip{width:40px;height:4px;border-radius:9px;background:var(--line);margin:0 auto 10px}
.sheet .sx{position:absolute;top:14px;right:16px;width:30px;height:30px;border-radius:50%;border:0;background:var(--hover);color:var(--mut);font-size:13px;cursor:pointer}
.sheet .sx:hover{color:var(--fg)}
.sheet .bdet.card{margin:0;padding:6px 4px 4px;border:0;background:none;box-shadow:none}
.sheet .bdet .bdm{padding-right:34px}
@keyframes sfade{from{opacity:0}to{opacity:1}}
@keyframes sup{from{transform:translateY(40px);opacity:0}to{transform:none;opacity:1}}
@media (prefers-reduced-motion:reduce){.sheet,.sheetbg{animation:none}}
@media(max-width:820px){.sheet{left:var(--sw)}}
/* ---- v8: dependências inúteis ---- */
.orfb.card{display:flex;align-items:center;gap:14px;margin:12px 0;padding:14px 16px;border-radius:18px;border:1px solid color-mix(in srgb,var(--warn) 32%,var(--line));background:linear-gradient(180deg,color-mix(in srgb,var(--warn) 8%,var(--card)),var(--card))}
.orfb.ok{border-color:color-mix(in srgb,var(--ok) 30%,var(--line));background:linear-gradient(180deg,color-mix(in srgb,var(--ok) 7%,var(--card)),var(--card))}
.orfb .orfi{width:42px;height:42px;border-radius:50%;flex:none;display:flex;align-items:center;justify-content:center;color:var(--warn);background:color-mix(in srgb,var(--warn) 16%,transparent)}
.orfb.ok .orfi{color:var(--ok);background:color-mix(in srgb,var(--ok) 16%,transparent)}
.orfb .orfi svg{width:20px;height:20px;fill:none;stroke:currentColor;stroke-width:1.8;stroke-linecap:round;stroke-linejoin:round}
.orfb .orft{flex:1;min-width:0;display:flex;flex-direction:column;gap:2px}
.orfb .orft b{font-size:14.5px}
.orfb .orft span{font-size:12.5px;color:var(--mut);line-height:1.4}
.orfb .orfa{display:flex;gap:8px;flex:none;flex-wrap:wrap;justify-content:flex-end}
.card.app.orf{box-shadow:inset 3px 0 0 var(--warn)}
.app .s .u.inutil{--c:var(--warn)}
.orfl{max-height:240px;overflow:auto;list-style:none;padding:0;margin:10px 0 0}
.orfl li{display:flex;justify-content:space-between;gap:12px;padding:6px 2px;border-bottom:1px solid var(--line2);font-size:13px}
.orfl li em{font-style:normal;color:var(--mut);font-variant-numeric:tabular-nums}
@media(max-width:700px){.orfb.card{flex-wrap:wrap}.orfb .orfa{width:100%}}


.trow{display:flex;align-items:center;gap:12px;margin:10px 0;padding:10px 16px;border-radius:16px;border:1px solid var(--line);background:var(--card)}
.trow .ti{width:30px;height:30px;border-radius:50%;flex:none;display:flex;align-items:center;justify-content:center;background:var(--hover);color:var(--mut)}
.trow .ti svg{width:16px;height:16px;fill:none;stroke:currentColor;stroke-width:1.8;stroke-linecap:round;stroke-linejoin:round}
.trow .tx{flex:1;min-width:0;display:flex;flex-direction:column;line-height:1.25}
.trow .tx b{font-size:13.5px;font-weight:650}.trow .tx small{font-size:11.5px;color:var(--mut)}
.trow .tz{flex:none;font-size:13.5px;font-weight:650}
.trow .link{margin:0;flex:none}
/* ===== refinamento v2: leitura rápida, estados claros, foco visível ===== */
:root{--vio:#a78bfa;--teal:#2dd4bf}
/* lista de apps: mais respiro, linhas que reagem ao mouse, separadores finos */
.list .card.app{padding:14px 18px;gap:14px;border-radius:0;border:0;border-bottom:1px solid var(--line);margin:0;transition:background .12s}
.list .card.app:last-child{border-bottom:0}
.list .card.app:hover{background:var(--hover)}
.list .card.app .t{font-size:14px}
.list .card.app .s{margin-top:4px;display:flex;flex-wrap:wrap;align-items:center;gap:4px 6px;white-space:normal}
.list .card.app .d{margin-top:4px;font-size:12px}
.list .card.app .uwhere{margin-top:3px}
.aic{width:40px;height:40px;border-radius:11px}
.aic img{inset:3px;width:34px;height:34px}
.app .r{min-width:112px;gap:7px}
.app .r .sz2{font-size:14px;font-weight:650;font-variant-numeric:tabular-nums}
/* selos de estado: cada um com uma cor e um significado só */
.pill{font-size:11px;font-weight:600;letter-spacing:.1px;padding:4px 10px;border-radius:999px;display:inline-flex;align-items:center;gap:5px;cursor:help}
.pill.prot{color:var(--faint);background:var(--hover);border-color:var(--line2)}
.pill.term{color:var(--teal);background:color-mix(in srgb,var(--teal) 12%,transparent);border-color:color-mix(in srgb,var(--teal) 28%,transparent)}
.pill.okb{color:var(--okfg);background:var(--oks);border-color:var(--okb)}
.pill.warn{color:var(--warn);background:var(--warns);border-color:var(--warnb)}
.pill.prot::before,.pill.term::before{content:"";width:9px;height:9px;flex:none;background:currentColor;opacity:.85;-webkit-mask:url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24' fill='none' stroke='black' stroke-width='3' stroke-linecap='round' stroke-linejoin='round'%3E%3Crect x='4' y='11' width='16' height='10' rx='2'/%3E%3Cpath d='M8 11V7a4 4 0 0 1 8 0v4'/%3E%3C/svg%3E") center/contain no-repeat;mask:url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24' fill='none' stroke='black' stroke-width='3' stroke-linecap='round' stroke-linejoin='round'%3E%3Crect x='4' y='11' width='16' height='10' rx='2'/%3E%3Cpath d='M8 11V7a4 4 0 0 1 8 0v4'/%3E%3C/svg%3E") center/contain no-repeat}
.app .s .u.opc{--c:var(--vio)}
/* faixas de aviso: órfãs (âmbar, ação direta) x opcionais (violeta, revisão manual) */
.orfb.card{border-radius:16px;padding:16px 18px;gap:16px}
.orfb.opc{border-color:color-mix(in srgb,var(--vio) 34%,var(--line));background:linear-gradient(180deg,color-mix(in srgb,var(--vio) 8%,var(--card)),var(--card))}
.orfb.opc .orfi{color:var(--vio);background:color-mix(in srgb,var(--vio) 16%,transparent)}
.card.app.opcl{box-shadow:inset 3px 0 0 var(--vio)}
.orfb .orft b{font-size:15px;letter-spacing:-.15px}
.orfb .orft span{font-size:12.5px;line-height:1.5}
@media(max-width:760px){.orfb.card{flex-wrap:wrap}.orfb .orfa{width:100%;justify-content:stretch}.orfb .orfa .btn{flex:1}}
/* modal de remoção em lote */
.orfl{max-height:260px;border:1px solid var(--line);border-radius:10px;padding:2px 12px;background:var(--card3)}
.orfl li{padding:8px 0;align-items:baseline}
.orfl li:last-child{border-bottom:0}
.orfl li small{font-size:11.5px}
/* barra de filtros e botões */
.fbar{border-radius:14px}
.segctl button{padding:6px 12px;transition:background .12s,color .12s}
.btn{min-height:34px}
.btn.dng:not(:disabled){background:color-mix(in srgb,var(--err) 13%,transparent);border-color:color-mix(in srgb,var(--err) 50%,var(--line));color:#ff7b72;font-weight:600}
.btn.dng:not(:disabled):hover{background:color-mix(in srgb,var(--err) 24%,transparent);border-color:var(--err);color:#ffd5d2}
.btn.dng:disabled{opacity:.38;background:transparent;border-color:var(--line);color:var(--faint)}
.apps-summary{display:grid;grid-template-columns:repeat(auto-fit,minmax(300px,1fr));gap:10px;margin:12px 0}
.asum.card{display:flex;align-items:center;flex-wrap:wrap;gap:11px;padding:11px 14px;border-radius:14px;border:1px solid var(--line);background:var(--card)}
.asum.warn{border-color:color-mix(in srgb,var(--warn) 34%,var(--line));background:linear-gradient(180deg,color-mix(in srgb,var(--warn) 7%,var(--card)),var(--card))}
.asum.opc{border-color:color-mix(in srgb,var(--vio) 30%,var(--line));background:linear-gradient(180deg,color-mix(in srgb,var(--vio) 6%,var(--card)),var(--card))}
.asum .ai{width:34px;height:34px;border-radius:10px;flex:none;display:flex;align-items:center;justify-content:center;background:var(--hover);color:var(--mut)}
.asum.warn .ai{background:color-mix(in srgb,var(--warn) 16%,transparent);color:var(--warn)}
.asum.opc .ai{background:color-mix(in srgb,var(--vio) 15%,transparent);color:var(--vio)}
.asum .ai svg{width:17px;height:17px;fill:none;stroke:currentColor;stroke-width:1.8;stroke-linecap:round;stroke-linejoin:round}
.asum .at{flex:1;min-width:0;display:flex;flex-direction:column;gap:1px}
.asum .at b{font-size:13px;letter-spacing:-.1px;line-height:1.35}
.asum .at span{font-size:11.5px;color:var(--mut);line-height:1.4}
.asum .aa{display:flex;gap:6px;flex:none;margin-left:auto}
.asum .aa .btn{min-height:28px;padding:4px 10px;font-size:11.5px;border-radius:8px}
.u.sys{background:color-mix(in srgb,var(--acc) 14%,transparent);color:#7cb2ff;border:1px solid color-mix(in srgb,var(--acc) 30%,transparent)}
.app-btnrow{display:flex;align-items:center;gap:6px;flex-wrap:wrap;justify-content:flex-end}
.btn.subtle{background:transparent;border-color:var(--line);color:var(--mut);min-height:28px;padding:4px 9px;border-radius:8px;font-size:11px}
.btn.subtle:hover{background:var(--hover);color:var(--fg);border-color:var(--line2)}
.btn.subtle.locked{color:var(--ok);border-color:color-mix(in srgb,var(--ok) 36%,var(--line))}
.modo-sw{display:inline-flex;align-items:center;border:1px solid var(--line);border-radius:9px;padding:2px;background:var(--card2);gap:2px}
.modo-sw button{border:0;background:transparent;color:var(--mut);font:inherit;font-size:11.5px;font-weight:550;padding:4px 9px;border-radius:7px;cursor:pointer}
.modo-sw button.on{background:var(--hover);color:var(--fg)}
.app-extra{margin-top:8px;padding-top:8px;border-top:1px solid var(--line);font-size:12px;color:var(--mut);line-height:1.45}
.scan-hero{display:flex;align-items:flex-start;justify-content:space-between;gap:16px;flex-wrap:wrap}
.scan-hero-main{flex:1;min-width:240px}
.scan-hero-lead{font-size:15.5px;line-height:1.45;color:var(--fg);margin-top:4px}
.scan-hero-free{display:flex;align-items:center;gap:8px;padding:8px 12px;border-radius:10px;background:var(--hover);border:1px solid var(--line);font-size:12.5px;color:var(--mut);white-space:nowrap}
.scan-hero-free b{color:var(--ok);font-size:14px}
.topf-list{display:flex;flex-direction:column;gap:8px;margin-top:10px}
.topf-row{display:flex;align-items:center;gap:12px;padding:10px 12px;border:1px solid var(--line);border-radius:11px;background:var(--card2);cursor:pointer;width:100%;text-align:left;color:var(--fg);font:inherit}
.topf-row:hover{background:var(--hover);border-color:var(--line2)}
.topf-row .tf-m{flex:1;min-width:0}
.topf-row .tf-t{display:flex;justify-content:space-between;gap:8px;font-size:13px;font-weight:600;margin-bottom:5px}
.topf-row .tf-t span:last-child{font-variant-numeric:tabular-nums;color:var(--fg);font-weight:650}
.topf-row .tf-p{font-size:11.5px;color:var(--mut);min-width:36px;text-align:right;font-variant-numeric:tabular-nums}
.apps-slim-bar{display:flex;align-items:center;justify-content:space-between;gap:10px;padding:9px 14px;margin:10px 0;border-radius:12px;border:1px solid color-mix(in srgb,var(--warn) 32%,var(--line));background:color-mix(in srgb,var(--warn) 6%,var(--card));font-size:12.5px}
.btn:focus-visible,.segctl button:focus-visible,.chip:focus-visible,.nav:focus-visible,.link:focus-visible{outline:2px solid var(--acc);outline-offset:2px}
@media(prefers-reduced-motion:reduce){*{animation-duration:.01ms!important;transition-duration:.01ms!important}}

/* Redesign pontual dos itens: Sistema > Aplicativos instalados */
.list .card.app.app-item{display:grid;grid-template-columns:68px minmax(0,1fr) auto;align-items:center;gap:14px;padding:15px 18px;min-height:84px;border-bottom:1px solid var(--line);background:var(--card);transition:background .15s,border-color .15s}
.list .card.app.app-item:hover{background:var(--hover)}
.app-item .aic.aic-pkg{background:var(--card2);border:1px solid var(--line);color:var(--mut)}
.app-item .aic.aic-pkg svg{width:19px;height:19px;stroke:currentColor;fill:none;stroke-width:1.7}
.app-item .app-item-main{min-width:0}
.app-item .app-item-heading{display:flex;align-items:center;justify-content:space-between;gap:12px;min-width:0}
.app-item .app-item-heading .t{font-size:14px;font-weight:700;line-height:1.35;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.app-item .app-item-ver{font-size:11.5px;font-weight:500;color:var(--mut);margin-left:6px}
.app-item .pill{display:inline-flex;align-items:center;gap:5px}
.app-item .pill svg{width:12px;height:12px;flex:none;stroke:currentColor;fill:none;stroke-width:2}
.tabs-note{font-size:11.5px;color:var(--mut);margin-top:4px}
.apps-stats{display:flex;gap:8px;flex-wrap:wrap;align-items:stretch}
.apps-stat{display:flex;flex-direction:column;gap:1px;padding:8px 14px;border:1px solid var(--line);border-radius:12px;background:var(--card2);min-width:104px}
.apps-stat b{font-size:16px;font-weight:700;color:var(--fg);font-variant-numeric:tabular-nums;line-height:1.2}
.apps-stat span{font-size:11.5px;color:var(--mut)}
.apps-bar-wrap{margin-top:10px;max-width:520px}
.apps-bar{display:flex;height:8px;border-radius:99px;overflow:hidden;background:var(--hover);border:1px solid var(--line)}
.apps-bar i{display:block;height:100%}
.apps-bar .ab-apps{background:var(--acc)}
.apps-bar .ab-rest{background:color-mix(in srgb,var(--mut) 55%,transparent)}
.apps-bar-leg{display:flex;gap:14px;flex-wrap:wrap;margin-top:6px;font-size:11.5px;color:var(--mut);font-variant-numeric:tabular-nums}
.apps-bar-leg i{display:inline-block;width:8px;height:8px;border-radius:99px;margin-right:5px}
.apps-bar-leg .lg-apps{background:var(--acc)}
.apps-bar-leg .lg-rest{background:color-mix(in srgb,var(--mut) 55%,transparent)}
.apps-deps{margin-top:6px;font-size:11.5px;color:var(--mut)}
.apps-help{display:inline-flex;align-items:center;justify-content:center;width:18px;height:18px;border-radius:99px;border:1px solid var(--line2);color:var(--mut);font-size:11px;font-weight:700;cursor:help;align-self:center}
.drybar{position:sticky;top:0;z-index:20;display:flex;align-items:center;justify-content:center;gap:10px;padding:9px 18px;background:color-mix(in srgb,var(--warn) 16%,var(--card));border-bottom:1px solid color-mix(in srgb,var(--warn) 45%,var(--line));color:var(--fg);font-size:12.5px;line-height:1.35}
.drybar[hidden]{display:none}
.drybar svg{width:16px;height:16px;flex:none;stroke:var(--warn);fill:none;stroke-width:2}
.drybar b{color:var(--warn);font-weight:700}
.drybar-modal{display:flex;align-items:center;gap:8px;padding:8px 12px;margin:-4px 0 12px;border-radius:10px;background:color-mix(in srgb,var(--warn) 14%,var(--card2));border:1px solid color-mix(in srgb,var(--warn) 40%,var(--line));font-size:12px;color:var(--fg)}
.drybar-modal svg{width:15px;height:15px;flex:none;stroke:var(--warn);fill:none;stroke-width:2}
.trashbar{position:fixed;left:var(--sw);right:0;bottom:0;z-index:15;display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap;padding:12px 28px;background:color-mix(in srgb,var(--card) 94%,var(--bg));border-top:1px solid var(--line2);backdrop-filter:blur(8px)}
.trashbar-info{font-size:13px;font-weight:600;font-variant-numeric:tabular-nums}
.trashbar-acts{display:flex;align-items:center;gap:8px;flex-wrap:wrap}
.tr-tools{display:flex;align-items:center;gap:8px;flex-wrap:wrap;margin-top:10px}
.tr-tools .srch{flex:1;min-width:180px}
.tr-path{margin-top:6px;padding:6px 8px;border-radius:8px;background:var(--card2);font-size:11.5px;color:var(--mut);word-break:break-all}
.home-cta{display:flex;align-items:center;gap:10px;flex-wrap:wrap}
.home-cta-txt{font-size:12.5px;color:var(--mut)}
.home-cta-txt b{color:var(--ok)}
.legend .legbtn{display:flex;align-items:center;gap:7px;width:100%;padding:5px 7px;margin:0 -7px;border:1px solid transparent;border-radius:8px;background:transparent;color:inherit;font:inherit;font-size:12.5px;text-align:left;cursor:pointer;transition:background .15s,border-color .15s}
.legend .legbtn:hover{background:var(--hover)}
.legend .legbtn.on{background:var(--accs);border-color:var(--accb)}
.legend .legbtn .leg-sz{margin-left:auto;font-variant-numeric:tabular-nums;color:var(--fg);font-weight:600}
.segdetail{margin-top:10px;padding:10px 12px;border-radius:10px;background:var(--card2);border:1px solid var(--line2);font-size:12.5px;line-height:1.45;display:flex;align-items:flex-start;justify-content:space-between;gap:12px;flex-wrap:wrap}
.segdetail p{margin:3px 0 0;color:var(--mut)}
.vsw-wrap{display:inline-flex;align-items:center;gap:10px;flex-wrap:wrap}
.vsw-lbl{font-size:12px;color:var(--mut)}
.clean-head{display:flex;align-items:flex-start;justify-content:space-between;gap:14px;flex-wrap:wrap;margin-bottom:14px}
.clean-head .bt{font-size:18px;font-weight:700;letter-spacing:-.2px;text-align:left;margin:0}
.clean-head .bs{font-size:12.5px;color:var(--mut);text-align:left;margin:4px 0 0;line-height:1.45}
.clean-bar{display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap;margin:10px 0 12px}
.bub.card{padding:20px;margin-top:16px}
.bub .bh{text-align:left;margin:0;flex:1;min-width:260px}
.bub .mkc{justify-content:flex-start;margin:0 0 14px;max-width:none}
.bub .bleg{display:flex;align-items:center;gap:8px;flex-wrap:wrap;margin:0}
.sz-tabs{display:inline-flex;gap:3px;padding:3px;border-radius:10px;background:var(--hover);border:1px solid var(--line)}
.sz-tabs button{border:0;background:none;color:var(--mut);font:inherit;font-size:12px;font-weight:600;padding:5px 11px;border-radius:7px;cursor:pointer;transition:background .15s,color .15s}
.sz-tabs button.on{background:var(--card);color:var(--fg);box-shadow:0 1px 3px rgba(0,0,0,.25)}
.mgroup{margin-top:14px}
.mgroup:first-of-type{margin-top:4px}
.mgroup-head{display:flex;align-items:center;justify-content:space-between;gap:10px;margin:0 0 10px;padding-bottom:6px;border-bottom:1px solid var(--line)}
.mgroup-head h4{margin:0;font-size:12.5px;font-weight:700;letter-spacing:.04em;text-transform:uppercase;color:var(--mut)}
.mgroup-head span{font-size:12px;color:var(--mut);font-variant-numeric:tabular-nums}
.bub .mosaic.mosaic-light{grid-template-columns:repeat(auto-fill,minmax(190px,1fr));gap:9px}
.mtile.light{padding:10px 12px;min-height:88px;gap:6px;border-radius:11px}
.mtile.light .mic{width:26px;height:26px;border-radius:7px}
.mtile.light .mtop svg{width:14px;height:14px}
.mtile.light .mchk{width:19px;height:19px;border-radius:6px;font-size:11px}
.mtile.light em{font-size:12.5px}
.mtile.light .msz{font-size:16px;font-weight:750;margin-top:0}
.mtile.light .mfoot{padding-top:6px;gap:6px}
.mtile.light small{font-size:10.5px}
.mtile.light .bv{padding:3px 8px;font-size:10.5px;border-radius:6px}
.hd-kpis{display:grid;grid-template-columns:repeat(auto-fit,minmax(135px,1fr));gap:10px;margin:14px 0 12px}
.hd-kpi{padding:11px 13px;border-radius:11px;background:var(--card2);border:1px solid var(--line)}
.hd-kpi span{display:block;font-size:11px;color:var(--mut);text-transform:uppercase;letter-spacing:.04em}
.hd-kpi b{display:block;margin-top:4px;font-size:17px;font-weight:750;font-variant-numeric:tabular-nums;color:var(--fg)}
.hd-pill{display:inline-flex;align-items:center;gap:6px;padding:4px 10px;border-radius:999px;font-size:12px;font-weight:650}
.hd-pill svg{width:14px;height:14px;flex:none}
.hd-pill.ok{background:var(--oks);color:var(--okfg);border:1px solid var(--okb)}
.hd-pill.atencao{background:var(--warns);color:var(--warn);border:1px solid var(--warnb)}
.hd-pill.risco{background:var(--errs);color:var(--errsfg);border:1px solid var(--errb)}
.hd-setup{margin-top:12px;padding:12px 15px;border-radius:12px;background:var(--card);border:1px solid var(--line2);font-size:12.5px;color:var(--mut)}
.hd-setup summary{cursor:pointer;font-weight:600;color:var(--fg);list-style:none;display:flex;align-items:center;gap:8px}
.hd-setup summary svg{width:16px;height:16px;flex:none;color:var(--acc)}
.hd-setup summary::-webkit-details-marker{display:none}
.hd-setup p{margin:8px 0 0;line-height:1.5}
.help-tip{position:relative;display:inline-flex;align-items:center;justify-content:center;width:19px;height:19px;border-radius:999px;border:1px solid var(--line2);background:var(--card2);color:var(--mut);font-size:11px;font-weight:750;cursor:help;padding:0;vertical-align:middle;transition:border-color .15s,color .15s}
.help-tip:hover,.help-tip:focus-visible{border-color:var(--accb);color:var(--fg);outline:none}
.help-tip .help-pop{display:none;position:absolute;left:50%;bottom:calc(100% + 8px);transform:translateX(-50%);width:max-content;max-width:290px;padding:9px 11px;border-radius:9px;background:#111622;border:1px solid var(--line2);box-shadow:0 12px 30px rgba(0,0,0,.5);color:var(--fg);font-size:12px;font-weight:450;line-height:1.45;text-align:left;z-index:40;pointer-events:none;white-space:normal}
.help-tip:hover .help-pop,.help-tip:focus-visible .help-pop{display:block}
.hd-more-wrap{position:relative;display:inline-flex}
.hd-more-menu{position:absolute;left:0;top:calc(100% + 6px);min-width:230px;padding:5px;border-radius:10px;background:#111622;border:1px solid var(--line2);box-shadow:0 12px 28px rgba(0,0,0,.45);display:flex;flex-direction:column;gap:2px;z-index:30}
.hd-more-menu button{all:unset;box-sizing:border-box;width:100%;padding:8px 10px;border-radius:7px;font-size:12.5px;color:var(--fg);cursor:pointer;display:flex;align-items:center;justify-content:space-between;gap:8px}
.hd-more-menu button:hover,.hd-more-menu button:focus-visible{background:var(--hover);outline:none}
.hd-details-row{display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap;margin-top:8px}
.hd-surf-card{margin-top:12px}
.hd-surf-top{display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap}
.hd-surf-unavail{margin-top:12px;padding:12px 15px;border-radius:12px;background:var(--card);border:1px solid var(--line2);display:flex;flex-direction:column;gap:8px}
.hd-surf-unavail-row{display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap}
.hd-surf-unavail-left{display:flex;align-items:center;gap:8px;font-size:13px;font-weight:600;color:var(--fg)}
.hd-surf-unavail-left svg{width:16px;height:16px;color:var(--mut);flex:none}
.hd-surf-unavail details{font-size:12.5px;color:var(--mut)}
.hd-surf-unavail summary{cursor:pointer;color:var(--acc);font-weight:600;list-style:none}
.hd-surf-unavail summary::-webkit-details-marker{display:none}
.hd-surf-unavail p{margin:8px 0 0;line-height:1.5}
.ph-hero{display:grid;grid-template-columns:repeat(auto-fit,minmax(160px,1fr));gap:10px;margin-top:12px}
.ph-stat{padding:12px 14px;border-radius:11px;background:var(--card2);border:1px solid var(--line)}
.ph-stat span{display:block;font-size:11px;color:var(--mut);text-transform:uppercase;letter-spacing:.04em}
.ph-stat b{display:block;margin-top:4px;font-size:16px;font-weight:700;color:var(--fg);font-variant-numeric:tabular-nums}
.ph-bar-row{display:flex;align-items:center;gap:12px;padding:10px 0;border-top:1px solid var(--line)}
.ph-bar-row:first-child{border-top:0}
.ph-bar-main{flex:1;min-width:0}
.ph-bar-top{display:flex;justify-content:space-between;gap:10px;font-size:13.5px}
.ph-bar-track{height:6px;border-radius:999px;background:var(--track);margin-top:6px;overflow:hidden}
.ph-bar-track i{display:block;height:100%;background:var(--acc);border-radius:999px}
.ph-connect-row{display:flex;gap:8px;flex-wrap:wrap;align-items:center;margin-top:12px}
.ph-connect-row input{flex:1;min-width:210px;background:var(--card2);border:1px solid var(--line2);color:var(--fg);padding:9px 12px;border-radius:9px;font:inherit;font-size:13.5px}
.ph-connect-row input:focus{outline:none;border-color:var(--accb)}
.ph-app-row{display:flex;align-items:center;justify-content:space-between;gap:12px;padding:11px 14px;border-top:1px solid var(--line)}
.ph-app-row:first-child{border-top:0}
.ph-app-meta{min-width:0;flex:1}
.ph-app-meta b{display:block;font-size:14px;color:var(--fg);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.ph-app-meta small{display:block;font-size:11.5px;color:var(--mut);font-family:ui-monospace,SFMono-Regular,Menlo,monospace;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.ph-step-list{margin:10px 0 0;padding-left:18px;display:flex;flex-direction:column;gap:8px;color:var(--fg);font-size:13px;line-height:1.5}
.ph-step-list li small{display:block;color:var(--mut);margin-top:2px}
.banner.warn{background:var(--warns);border-color:var(--warnb);color:var(--warn)}
.scan-scopes{display:grid;grid-template-columns:repeat(auto-fill,minmax(210px,1fr));gap:10px;margin:10px 0 14px}
.scan-scope{display:flex;align-items:flex-start;gap:10px;padding:12px 14px;border-radius:11px;background:var(--card2);border:1px solid var(--line);color:var(--fg);cursor:pointer;text-align:left;font:inherit;transition:border-color .15s,background .15s}
.scan-scope:hover{border-color:var(--line2);background:var(--hover)}
.scan-scope.on{border-color:var(--acc);background:var(--accs)}
.scan-scope svg{width:18px;height:18px;flex:none;color:var(--acc);margin-top:2px}
.scan-scope b{display:block;font-size:13.5px;font-weight:650}
.scan-scope small{display:block;font-size:11.5px;color:var(--mut);margin-top:2px;word-break:break-all}
.scan-what{display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));gap:8px;margin-top:12px}
.scan-what>div{padding:10px 12px;border-radius:10px;background:var(--card2);border:1px solid var(--line);font-size:12px;color:var(--mut)}
.scan-what b{display:block;color:var(--fg);font-size:12.5px;margin-bottom:2px}
.aic.has-img,.un-ic.has-img{background:transparent!important;border-color:transparent!important;color:transparent!important;overflow:visible}
.aic.has-img img,.un-ic.has-img img{inset:0!important;width:100%!important;height:100%!important;object-fit:contain}
.hd-saved-card{border-color:var(--line2);background:linear-gradient(180deg,color-mix(in srgb,var(--acc) 5%,var(--card)),var(--card))}
.hd-saved-card .hdlast{display:flex;flex-direction:column;gap:8px;margin-top:12px}
.hd-saved-card .hlrow{display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap;padding:12px 14px;border-radius:11px;background:var(--card2);border:1px solid var(--line);transition:border-color .15s,background-color .15s}
.hd-saved-card .hlrow:first-child{border-top:1px solid var(--line)}
.hd-saved-card .hlrow:hover{border-color:var(--accb);background:var(--hover)}
.hd-saved-card .hlrow>div.hl-left{display:flex;flex-direction:row;align-items:center;gap:12px;min-width:0;flex:1}
.hd-saved-card .hl-ic{width:36px;height:36px;border-radius:10px;display:grid;place-items:center;flex:none;background:var(--accs);color:var(--acc);border:1px solid var(--accb)}
.hd-saved-card .hl-ic svg{width:18px;height:18px}
.hd-saved-card .hl-meta{display:flex;flex-direction:column;gap:2px;min-width:0;text-align:left}
.hd-saved-card .hl-meta b{font-size:13.5px;font-weight:650;color:var(--fg)}
.hd-saved-card .hl-meta span{font-size:12px;color:var(--mut)}
.hd-saved-card .hl-acts{display:flex;align-items:center;gap:10px;flex-wrap:wrap}
.hd-saved-card .hl-acts .hd-pill span{color:inherit;font-size:12px}
.btn.sm svg{width:14px;height:14px;flex:none;vertical-align:-2px;margin-right:4px}
.nav.nav-upd{margin:0 0 8px;background:color-mix(in srgb,var(--acc) 16%,var(--card2));border:1px solid var(--accb);color:#bfdbfe;font-weight:650}
.nav.nav-upd:hover{background:color-mix(in srgb,var(--acc) 26%,var(--card2));color:#fff}
.nav.nav-upd.restart{background:color-mix(in srgb,var(--ok) 16%,var(--card2));border-color:var(--okb);color:var(--okfg)}
.nav.nav-gh{color:var(--mut);font-weight:600;margin-bottom:2px}
.nav.nav-gh:hover{color:var(--fg);background:var(--hover)}
.nav.nav-gh .gh-arrow{margin-left:auto;font-size:13px;opacity:.75}
html[data-side="mini"] .nav.nav-gh .gh-arrow{display:none}
.hd-dis-why{margin-top:8px;font-size:11.5px;color:var(--mut);line-height:1.4}
.danger-zone{margin-top:12px;padding:12px 15px;border-radius:12px;border:1px solid color-mix(in srgb,var(--err) 35%,var(--line));background:color-mix(in srgb,var(--err) 6%,var(--card))}
.danger-zone summary{cursor:pointer;font-weight:650;color:var(--errsfg);font-size:13px}
.app-item .app-item-size-inline{display:none;font-size:12px;font-weight:700;color:var(--fg);font-variant-numeric:tabular-nums;white-space:nowrap}
.app-item .s{display:flex;flex-wrap:wrap;align-items:center;gap:5px 7px;margin-top:6px;white-space:normal}
.app-item .s .u{padding:3px 8px;border-radius:999px;font-size:10.5px;line-height:1.35}
.app-item .s{font-size:12.5px;color:var(--mut)}
.app-item .meta-txt{font-size:12.5px;color:var(--mut);overflow-wrap:anywhere}
.opill{--c:var(--mut);display:inline-flex;align-items:center;gap:5px;padding:2.5px 9px;border-radius:999px;font-size:11px;font-weight:650;line-height:1.5;color:var(--c);background:color-mix(in srgb,var(--c) 13%,transparent);border:1px solid color-mix(in srgb,var(--c) 32%,transparent);white-space:nowrap}
.opill::before{content:"";width:6px;height:6px;border-radius:50%;background:var(--c);flex:none}
.opill.op-manual{--c:#f472b6}.opill.op-appimage{--c:var(--warn)}.opill.op-pacman{--c:var(--acc)}.opill.op-flatpak{--c:var(--teal)}
.pathchip{display:inline-flex;align-items:center;gap:2px;max-width:100%;padding:2px 3px 2px 9px;border-radius:8px;background:var(--card2);border:1px solid var(--line2)}
.pathchip .pth{font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;font-size:12px;color:var(--fg);overflow:hidden;text-overflow:ellipsis;white-space:nowrap;max-width:340px}
.pathchip .pbtn{display:inline-flex;align-items:center;justify-content:center;width:24px;height:24px;padding:0;border:0;border-radius:6px;background:transparent;color:var(--mut);cursor:pointer}
.pathchip .pbtn:hover{background:var(--hover);color:var(--fg)}
.pathchip .pbtn svg{width:13px;height:13px}
.app-item .d{margin-top:6px;font-size:12px;line-height:1.45;color:var(--mut);display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden;text-overflow:ellipsis}
.app-item .uwhere{margin-top:5px;font-size:11px;line-height:1.4;color:var(--mut);white-space:normal}
.app-item .uwhere b{color:var(--fg);font-weight:600}
.app-item .app-item-actions{display:flex;flex-direction:column;align-items:flex-end;justify-content:center;gap:8px;min-width:112px}
.app-item .app-item-actions .sz2{font-size:14px;font-weight:750;letter-spacing:-.2px;font-variant-numeric:tabular-nums;white-space:nowrap}
.app-item .app-item-actions .pill{white-space:nowrap}
.app-item .app-item-actions .btn{min-height:30px;padding:5px 12px;border-radius:9px;font-size:11.5px}
@media(max-width:620px){
 .list .card.app.app-item{grid-template-columns:60px minmax(0,1fr);gap:10px;padding:13px 12px;min-height:0}
 .app-item .aic{width:36px;height:36px}
 .app-item .app-item-heading .t{white-space:normal}
 .app-item .app-item-size-inline{display:block}
 .app-item .app-item-actions{grid-column:2;flex-direction:row;align-items:center;justify-content:flex-start;min-width:0;margin-top:2px}
 .app-item .app-item-actions .sz2{display:none}
}

/* Avançado: mesma estética, leitura compacta em tabela */
.apps-summary.adv-summary{grid-template-columns:repeat(auto-fit,minmax(280px,1fr));gap:8px;margin:10px 0}
.apps-summary.adv-summary .asum.card{padding:9px 12px}
.apps-summary.adv-summary .asum .ai{width:30px;height:30px;border-radius:9px}
.list.adv-list .adv-head{display:grid;grid-template-columns:68px minmax(0,1fr) auto;gap:14px;padding:8px 18px;background:var(--card2);border-bottom:1px solid var(--line);color:var(--mut);font-size:10.5px;font-weight:650;letter-spacing:.06em;text-transform:uppercase}
.list.adv-list .adv-head span:last-child{text-align:right}
.list.adv-list .card.app.app-item{grid-template-columns:34px minmax(0,1fr) auto;gap:12px;padding:9px 16px;min-height:58px}
.list.adv-list .app-item .aic{width:34px;height:34px;border-radius:9px}
.list.adv-list .app-item .aic img{inset:2px;width:28px;height:28px}
.list.adv-list .app-item .s{margin-top:3px}
.list.adv-list .app-item .app-item-actions{flex-direction:row;align-items:center;justify-content:flex-end;gap:9px;min-width:0}
.list.adv-list .app-item .app-item-actions .sz2{min-width:72px;text-align:right}
.list.adv-list .app-group{display:flex;align-items:center;justify-content:space-between;gap:12px;padding:9px 16px;background:color-mix(in srgb,var(--acc) 7%,var(--card));border-bottom:1px solid var(--line);font-size:12.5px}
.list.adv-list .app-group b{font-size:13px}
.list.adv-list .app-group span{color:var(--mut)}
.list.adv-list .app-group strong{font-variant-numeric:tabular-nums;white-space:nowrap}
.list.adv-list .card.app.app-item.in-group{box-shadow:inset 3px 0 0 color-mix(in srgb,var(--acc) 55%,transparent)}
@media(max-width:620px){
 .list.adv-list .adv-head{display:none}
 .list.adv-list .card.app.app-item{grid-template-columns:34px minmax(0,1fr);padding:10px 12px}
 .list.adv-list .app-item .app-item-actions{grid-column:2;justify-content:flex-start}
 .list.adv-list .app-item .app-item-actions .sz2{display:none}
 .list.adv-list .app-group{padding:9px 12px}
}
/* Organização avançado 2026-12-26 */
.apps-tabs-row{display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap;margin:0 0 12px}
.apps-tabs-row .modo-sw{margin-left:auto}
.segctl .cnt{opacity:.92;background:rgba(255,255,255,.16);border-radius:999px;padding:0 7px;margin-left:7px;font-size:11px;font-weight:700;font-variant-numeric:tabular-nums}
.segctl button:not(.on) .cnt{background:var(--hover);color:var(--mut)}
.semreg-chip{flex:none;border:1px solid var(--line2);background:var(--card2);color:var(--mut);border-radius:999px;padding:6px 12px;font:inherit;font-size:12px;font-weight:600;cursor:pointer;white-space:nowrap}
.semreg-chip:hover{color:var(--fg);border-color:var(--accb)}
.semreg-chip.on{background:var(--accs);color:var(--accsfg);border-color:var(--accb)}
.fb-hint{font-size:11.5px;color:var(--faint)}
.stickybar{top:0;z-index:6}
.app-item{cursor:pointer}
.app-item .aic{width:40px;height:40px;flex:none}
.list.adv-list .app-item .aic{width:40px;height:40px}
.list.adv-list .app-item .aic img{inset:3px;width:32px;height:32px}
.aic.has-img img{object-fit:contain}
.meta-cols{display:grid;grid-template-columns:minmax(120px,auto) minmax(0,1fr);gap:4px 12px;align-items:center;width:100%}
.mc-orig{display:flex;flex-wrap:wrap;gap:5px;align-items:center}
.mc-info{display:flex;flex-wrap:wrap;gap:4px 7px;align-items:center;min-width:0}
.szwrap{display:flex;flex-direction:column;align-items:flex-end;gap:4px;min-width:78px}
.szbar{width:72px;height:4px;border-radius:999px;background:var(--track,var(--hover));overflow:hidden}
.szbar i{display:block;height:100%;border-radius:999px;background:var(--acc)}
.app-btnrow{display:flex;align-items:center;gap:7px}
.app-btnrow .btn:disabled{opacity:.42;cursor:not-allowed}
.apps-empty{display:flex;flex-direction:column;align-items:center;gap:6px}
.apps-empty b{color:var(--fg);font-size:15px}
.apps-empty .ae-ic{width:44px;height:44px;border-radius:12px;display:grid;place-items:center;background:var(--hover);color:var(--mut)}
.apps-empty .ae-ic svg{width:21px;height:21px}
@media(max-width:760px){.meta-cols{grid-template-columns:1fr}.semreg-chip{order:3}}



/* Movimento e dinamismo: entrada em cascata, micro-interações e brilho */
body,#side,.card,.lst,.modal{transition:background-color .25s ease,border-color .25s ease,color .25s ease}
#app.anim-in>*{animation:dynRise .38s cubic-bezier(.2,.8,.25,1) both}
#app.anim-in>*:nth-child(2){animation-delay:.035s}
#app.anim-in>*:nth-child(3){animation-delay:.07s}
#app.anim-in>*:nth-child(4){animation-delay:.105s}
#app.anim-in>*:nth-child(5){animation-delay:.14s}
#app.anim-in>*:nth-child(6){animation-delay:.175s}
#app.anim-in>*:nth-child(7){animation-delay:.21s}
#app.anim-in>*:nth-child(n+8){animation-delay:.24s}
@keyframes dynRise{from{opacity:0;transform:translateY(10px)}to{opacity:1;transform:none}}
.nav svg{transition:transform .18s cubic-bezier(.3,1.5,.5,1),color .15s}
.nav:hover svg{transform:scale(1.12)}
.nav:active svg{transform:scale(.94)}
.nav.on svg{animation:dynPop .32s cubic-bezier(.3,1.6,.5,1)}
@keyframes dynPop{0%{transform:scale(.82)}60%{transform:scale(1.16)}100%{transform:scale(1)}}
.brand img{transition:transform .25s cubic-bezier(.3,1.5,.5,1)}
.brand:hover img{transform:scale(1.08) rotate(-4deg)}
.btn,.chip,.segctl button,.vsw button{position:relative;overflow:hidden;transition:background-color .15s,border-color .15s,color .15s,transform .12s ease,box-shadow .18s ease}
.btn:hover:not(:disabled),.chip:hover{transform:translateY(-1px)}
.btn:active:not(:disabled),.chip:active,.segctl button:active,.vsw button:active{transform:scale(.97)}
.btn.pri:hover:not(:disabled),.bsafe:hover{box-shadow:0 8px 22px -10px var(--acc)}
.btn.danger:hover:not(:disabled){box-shadow:0 8px 22px -10px var(--err)}
.ripple{position:absolute;border-radius:50%;background:currentColor;opacity:.16;pointer-events:none;transform:translate(-50%,-50%) scale(0);animation:dynRipple .55s ease-out forwards}
@keyframes dynRipple{to{transform:translate(-50%,-50%) scale(1);opacity:0}}
@media(hover:hover) and (pointer:fine){
  .ins,.gch,.lst.cats .lg{transition:background-color .16s,border-color .16s,transform .16s ease,box-shadow .18s ease}
  .ins:hover,.gch:hover,.lst.cats .lg:hover{transform:translateY(-2px);box-shadow:0 12px 28px -18px rgba(0,0,0,.55)}
  .list .card.app.app-item{transition:background-color .15s,border-color .15s,transform .15s ease}
  .list .card.app.app-item:hover{transform:translateX(3px)}
  .frow.clk:hover,.tr2.clk:hover{transform:translateX(2px)}
}
.frow.clk,.tr2.clk{transition:background-color .15s,transform .15s ease}
.modalbg{animation:dynFade .18s ease both}
.modal{animation:dynModal .24s cubic-bezier(.2,.9,.3,1.08) both}
@keyframes dynFade{from{opacity:0}to{opacity:1}}
@keyframes dynModal{from{opacity:0;transform:translateY(12px) scale(.98)}to{opacity:1;transform:none}}
.actionbar{animation:dynBar .26s cubic-bezier(.2,.9,.3,1) both;transition:left .22s ease}
@keyframes dynBar{from{opacity:0;transform:translateY(14px)}to{opacity:1;transform:none}}
.bar .seg,.lst.cats .gbar i,.bub .tank i{position:relative;overflow:hidden}
.bar .seg::after,.lst.cats .gbar i::after,.bub .tank i::after{content:"";position:absolute;inset:0;background:linear-gradient(100deg,transparent 20%,rgba(255,255,255,.28) 50%,transparent 80%);transform:translateX(-110%);animation:dynShine 2.6s ease-in-out infinite}
@keyframes dynShine{0%,55%{transform:translateX(-110%)}90%,100%{transform:translateX(110%)}}

/* Seletor de discos: cartões SSD/HD com uso e espaço livre */
.disksel{display:grid;grid-template-columns:repeat(auto-fit,minmax(280px,1fr));gap:14px;margin:0 0 16px}
.diskcard{display:flex;gap:14px;align-items:center;text-align:left;width:100%;padding:14px 16px;border-radius:14px;border:1px solid var(--line);background:linear-gradient(180deg,var(--card),var(--card2));color:var(--fg);cursor:pointer;transition:border-color .18s,box-shadow .18s,transform .18s}
.diskcard:hover{border-color:var(--accb);transform:translateY(-1px)}
.diskcard.on{border-color:var(--acc);box-shadow:0 0 0 1px var(--acc),0 10px 26px -18px var(--acc)}
.dc-ic{flex:0 0 auto;width:44px;height:44px;border-radius:12px;display:grid;place-items:center;background:var(--accs);color:var(--acc);border:1px solid var(--accb)}
.dc-ic svg{width:22px;height:22px;fill:none;stroke:currentColor;stroke-width:1.8;stroke-linecap:round;stroke-linejoin:round}
.dc-main{flex:1;min-width:0;display:flex;flex-direction:column;gap:5px}
.dc-top{display:flex;align-items:center;gap:8px}
.dc-top b{font-size:15px}
.dc-check{font-size:11px;font-weight:700;color:var(--ok);background:color-mix(in srgb,var(--ok) 14%,transparent);border:1px solid color-mix(in srgb,var(--ok) 35%,transparent);padding:2px 8px;border-radius:999px}
.dc-pct{margin-left:auto;font-weight:800;color:var(--mut)}
.dc-bar{display:block;height:7px;border-radius:999px;background:var(--track);overflow:hidden}
.dc-bar i{display:block;height:100%;border-radius:999px;background:linear-gradient(90deg,var(--acc),var(--ok))}
.dc-sub{font-size:12.5px;color:var(--mut);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.dc-mnt{font-size:11.5px;color:var(--faint)}

/* Design polish: configurações e acabamento geral (mesma estética) */
::selection{background:color-mix(in srgb,var(--acc) 45%,transparent)}
::-webkit-scrollbar{width:10px;height:10px}
::-webkit-scrollbar-thumb{background:var(--line2);border-radius:999px;border:2px solid var(--bg)}
::-webkit-scrollbar-track{background:transparent}
:focus-visible{outline:2px solid var(--acc);outline-offset:2px}
.crumb{font-size:26px;letter-spacing:-.02em}
h3{display:flex;align-items:center;gap:12px;letter-spacing:.14em;margin:28px 2px 10px}
h3::after{content:"";flex:1;height:1px;background:linear-gradient(90deg,var(--line2),transparent)}
.card{border-radius:16px;background:linear-gradient(180deg,color-mix(in srgb,var(--card2) 55%,var(--card)),var(--card));box-shadow:0 14px 34px -26px rgba(0,0,0,.8);transition:border-color .18s ease,transform .18s ease,box-shadow .18s ease}
.card:not(.app):hover{border-color:color-mix(in srgb,var(--acc) 32%,var(--line));box-shadow:0 18px 40px -28px rgba(0,0,0,.9)}
.segctl{display:inline-flex;gap:3px;padding:3px;border:1px solid var(--line2);border-radius:999px;background:var(--card3)}
.segctl button{border:0;background:transparent;color:var(--mut);padding:7px 14px;border-radius:999px;cursor:pointer;font:inherit;font-size:13px;font-weight:550;transition:background .16s ease,color .16s ease,box-shadow .16s ease,transform .12s ease}
.segctl button:hover{color:var(--fg)}
.segctl button.on{background:linear-gradient(180deg,color-mix(in srgb,var(--acc) 88%,#fff),var(--acc));color:#fff;box-shadow:0 8px 20px -10px var(--acc)}
.sel{appearance:none;border:1px solid var(--line2);background:var(--card2);color:var(--fg);border-radius:999px;padding:8px 34px 8px 16px;font:inherit;font-size:13.5px;font-weight:550;cursor:pointer;background-image:linear-gradient(45deg,transparent 50%,var(--mut) 50%),linear-gradient(135deg,var(--mut) 50%,transparent 50%);background-position:calc(100% - 18px) 55%,calc(100% - 13px) 55%;background-size:5px 5px;background-repeat:no-repeat}
.sel:hover{border-color:color-mix(in srgb,var(--acc) 40%,var(--line2))}
textarea{border-radius:12px!important;line-height:1.55;resize:vertical;transition:border-color .16s ease,box-shadow .16s ease}
textarea:focus{outline:none;border-color:var(--acc)!important;box-shadow:0 0 0 3px var(--accs)}
.tip{border-left:3px solid var(--acc);background:var(--accs);border-radius:0 12px 12px 0;padding:10px 14px;color:var(--mut);font-size:12.5px;line-height:1.55}
code{background:var(--hover);border:1px solid var(--line);border-radius:6px;padding:1px 6px;font-size:12px}
.savebar{position:sticky;bottom:14px;z-index:4;display:flex;align-items:center;gap:14px;margin:16px 0 4px;padding:12px 14px;border:1px solid var(--line2);border-radius:16px;background:color-mix(in srgb,var(--bg) 82%,transparent);backdrop-filter:saturate(150%) blur(12px);-webkit-backdrop-filter:saturate(150%) blur(12px);box-shadow:0 18px 44px -24px rgba(0,0,0,.9)}
.savebar[hidden]{display:none!important}
.btn{border-radius:10px}
.btn.pri{background:linear-gradient(180deg,color-mix(in srgb,var(--acc) 88%,#fff),var(--acc));box-shadow:0 10px 24px -12px var(--acc)}
.btn.danger{background:linear-gradient(180deg,color-mix(in srgb,var(--err) 88%,#fff),var(--err));color:#fff;border-color:transparent;box-shadow:0 10px 24px -12px var(--err)}
.nav{border-radius:12px}
.about{overflow:hidden;padding:0}
.about-hero{display:flex;gap:16px;align-items:center;padding:22px;background:radial-gradient(560px 220px at 12% -40%,color-mix(in srgb,var(--acc) 34%,transparent),transparent 65%),linear-gradient(135deg,color-mix(in srgb,var(--acc) 16%,var(--card2)),var(--card));border-bottom:1px solid var(--line)}
.about-mark{width:58px;height:58px;flex:none;display:flex;align-items:center;justify-content:center;border-radius:17px;background:color-mix(in srgb,var(--acc) 18%,var(--card));border:1px solid var(--accb);color:var(--acc);box-shadow:0 14px 30px -16px var(--acc)}
.about-mark svg{width:30px;height:30px}
.about-title{font-size:21px;font-weight:700;letter-spacing:-.02em}
.about-tag{color:var(--mut);margin-top:2px}
.about-credit{color:var(--mut);font-size:12.5px;margin-top:6px}
.about-body{padding:18px 22px 6px}
.about-lead{color:var(--mut);line-height:1.65;margin:0 0 16px}
.about-lead b{color:var(--fg)}
.about-feats{display:grid;grid-template-columns:repeat(auto-fit,minmax(210px,1fr));gap:10px}
.afeat{display:flex;gap:11px;padding:13px;border:1px solid var(--line);border-radius:14px;background:var(--card2);transition:border-color .16s ease,transform .16s ease}
.afeat:hover{border-color:color-mix(in srgb,var(--acc) 36%,var(--line));transform:translateY(-2px)}
.afeat b{display:block;font-size:13.5px;margin-bottom:2px}
.afeat span{color:var(--mut);font-size:12.5px;line-height:1.45}
.afi{width:34px;height:34px;flex:none;display:flex;align-items:center;justify-content:center;border-radius:10px;background:var(--accs);border:1px solid var(--accb);color:var(--acc)}
.afi svg{width:18px;height:18px}
.about-free{display:flex;gap:12px;margin-top:14px;padding:15px;border-radius:14px;border:1px solid color-mix(in srgb,var(--ok) 38%,var(--line));background:linear-gradient(135deg,color-mix(in srgb,var(--ok) 15%,var(--card)),var(--card));color:var(--mut);line-height:1.6}
.about-free b{color:var(--fg)}
.afree-ic{width:34px;height:34px;flex:none;display:flex;align-items:center;justify-content:center;border-radius:10px;background:color-mix(in srgb,var(--ok) 16%,var(--card));border:1px solid color-mix(in srgb,var(--ok) 40%,var(--line));color:var(--ok)}
.afree-ic svg{width:18px;height:18px}
.about-terms{margin-top:12px;padding:14px;border:1px solid var(--line);border-radius:14px;background:var(--card3);color:var(--mut);font-size:12.5px;line-height:1.6}
.about-terms b{display:block;color:var(--fg);font-size:13.5px;margin-bottom:3px}
.about-foot{display:flex;flex-wrap:wrap;gap:8px 18px;justify-content:space-between;margin-top:16px;padding:13px 22px;border-top:1px solid var(--line);background:var(--card3);color:var(--faint);font-size:12px}
@media(max-width:640px){.about-hero{padding:18px}.about-body{padding:16px 18px 4px}.savebar{bottom:8px}}
/* Intuitivo: largura, menu explicativo, disco no menu, salvar só quando muda */
body::before{content:"";position:fixed;inset:0;pointer-events:none;background:radial-gradient(900px 420px at 70% -10%,color-mix(in srgb,var(--acc) 9%,transparent),transparent 65%);z-index:0}
#main{position:relative;z-index:1}
.nav .nt small{display:block}
.nav{padding:8px 10px}
.sethead{display:inline-flex;align-items:center;gap:10px}
.setic{width:32px;height:32px;flex:none;display:inline-flex;align-items:center;justify-content:center;border-radius:10px;background:var(--accs);border:1px solid var(--accb);font-size:16px}
.setic.danger{background:color-mix(in srgb,var(--err) 14%,var(--card));border-color:color-mix(in srgb,var(--err) 35%,var(--line))}
.desc{color:color-mix(in srgb,var(--fg) 68%,var(--mut))}
.sel{min-width:118px;background-color:var(--card2)}
.btn.pri:disabled{opacity:.45;box-shadow:none;cursor:default;transform:none!important}
#cfgstate{font-weight:550}
@media(min-width:1500px){#app{max-width:1760px;padding:30px 44px 120px}}



input[type="checkbox"]{transition:transform .14s cubic-bezier(.3,1.6,.5,1)}
input[type="checkbox"]:checked{transform:scale(1.14)}
input[type="search"],input[type="text"],.sel{transition:border-color .15s,box-shadow .18s ease,background-color .15s}
input[type="search"]:focus,input[type="text"]:focus,.sel:focus{box-shadow:0 0 0 3px var(--accs)}
details.un-sec .un-list{animation:dynRise .22s ease both}
.badge,.pill{transition:transform .14s ease}
.app-item:hover .badge,.app-item:hover .pill{transform:translateY(-1px)}

/* Barra lateral recolhível: só os símbolos, com botão para mostrar tudo */
#side{transition:width .22s ease,padding .22s ease}
#main{transition:margin-left .22s ease}
.brandrow{display:flex;align-items:center;gap:4px;min-height:46px;margin-bottom:10px}
.brandrow .brand{flex:1;min-width:0;padding:6px 8px}
.sidetoggle{flex:none;width:32px;height:32px;border:1px solid transparent;background:transparent;color:var(--mut);border-radius:8px;cursor:pointer;display:flex;align-items:center;justify-content:center;transition:background .15s,color .15s,transform .22s ease}
.sidetoggle:hover{background:var(--hover);color:var(--fg)}
.sidetoggle svg{width:18px;height:18px;fill:none;stroke:currentColor;stroke-width:1.8;stroke-linecap:round;stroke-linejoin:round}
html[data-side="mini"]{--sw:64px}
html[data-side="mini"] #side{padding:16px 8px}
html[data-side="mini"] .brandrow{flex-direction:row;justify-content:center;min-height:46px;margin-bottom:10px}
html[data-side="mini"] .brand{display:none}
html[data-side="mini"] .brand span,html[data-side="mini"] .nsec,html[data-side="mini"] .nav .nt,html[data-side="mini"] .nav .nb{display:none}
html[data-side="mini"] .nav{justify-content:center;padding:9px 0;min-height:38px}
html[data-side="mini"] .nav .okd{position:absolute;top:6px;right:7px;margin:0}
html[data-side="mini"] .sidetoggle{transform:rotate(180deg);border-color:var(--line);background:var(--hover)}
@media(max-width:820px){.sidetoggle{display:none}}

/* Desinstalação: revisão de dependências, escolha e animação */
.modal:has(.un-wrap){max-width:680px}
.un-wrap{animation:unIn .22s ease both;padding:4px 2px}
.un-head .un-alert{margin-left:auto;flex:none;width:34px;height:34px;border-radius:50%;display:flex;align-items:center;justify-content:center;color:#f5b544;background:color-mix(in srgb,#f5b544 13%,transparent);border:1px solid color-mix(in srgb,#f5b544 42%,var(--line))}
.un-head .un-alert svg{width:18px;height:18px;fill:none;stroke:currentColor;stroke-width:2;stroke-linecap:round;stroke-linejoin:round}
.un-aberto{background:var(--card2);border:1px solid var(--line);border-radius:12px;padding:14px 16px;font-size:13.5px;line-height:1.55;color:var(--mut)}
.un-aberto b{color:var(--fg)}
.un-procs{list-style:none;margin:10px 0 0;padding:10px 0 0;border-top:1px solid var(--line)}
.un-procs li{display:flex;justify-content:space-between;gap:12px;padding:3px 0;font-size:12.5px}
.un-procs .onde{color:#f5b544;white-space:nowrap}
.un-err-body{color:var(--mut);font-size:13.5px;line-height:1.55;word-break:break-word;padding:2px 0 4px}
@keyframes unIn{from{opacity:0;transform:translateY(8px) scale(.985)}to{opacity:1;transform:none}}
.un-head{display:flex;align-items:center;gap:13px;margin-bottom:14px}
.un-ic{width:48px;height:48px;flex:none;border-radius:13px;background:var(--hover);border:1px solid var(--line);display:flex;align-items:center;justify-content:center;font-size:19px;font-weight:700;color:var(--mut);position:relative;overflow:hidden}
.un-ic img{position:absolute;inset:5px;width:38px;height:38px;object-fit:contain}
.un-ic svg{width:23px;height:23px;fill:none;stroke:currentColor;stroke-width:1.7;stroke-linecap:round;stroke-linejoin:round}
.un-head h4{margin:0;font-size:18px}
.un-sub{color:var(--mut);font-size:12.5px;margin-top:2px}
.un-sum{display:grid;grid-template-columns:repeat(3,1fr);gap:8px;margin:12px 0}
.un-sum>div{background:var(--card2);border:1px solid var(--line);border-radius:12px;padding:10px 12px}
.un-sum b{display:block;font-size:16px;letter-spacing:-.2px;font-variant-numeric:tabular-nums}
.un-sum span{color:var(--mut);font-size:11.5px;line-height:1.35;display:block;margin-top:2px}
.un-rec{display:flex;gap:10px;align-items:flex-start;background:color-mix(in srgb,var(--ok) 9%,var(--card));border:1px solid color-mix(in srgb,var(--ok) 32%,var(--line));border-radius:12px;padding:11px 13px;font-size:13px;line-height:1.45;margin:12px 0}
.un-rec svg{width:18px;height:18px;flex:none;margin-top:1px;fill:none;stroke:var(--ok);stroke-width:2;stroke-linecap:round;stroke-linejoin:round}
.un-choices{display:grid;grid-template-columns:1fr 1fr;gap:8px;margin:12px 0}
.un-choice{text-align:left;font:inherit;color:var(--fg);background:var(--card2);border:1px solid var(--line);border-radius:13px;padding:12px 13px;cursor:pointer;transition:border-color .15s,background .15s,transform .15s}
.un-choice:hover{transform:translateY(-1px)}
.un-choice.on{border-color:var(--acc);background:color-mix(in srgb,var(--acc) 9%,var(--card2));box-shadow:inset 0 0 0 1px var(--acc)}
.un-choice b{font-size:13.5px;display:flex;align-items:center;gap:7px}
.un-choice .dot{width:15px;height:15px;border-radius:50%;border:2px solid var(--line2);flex:none;position:relative}
.un-choice.on .dot{border-color:var(--acc)}
.un-choice.on .dot::after{content:"";position:absolute;inset:2px;border-radius:50%;background:var(--acc)}
.un-choice small{display:block;color:var(--mut);font-size:12px;line-height:1.45;margin-top:6px}
.un-choice .un-free{display:block;margin-top:8px;font-weight:700;font-size:13px}
.un-badge{font-size:10px;font-weight:700;letter-spacing:.04em;text-transform:uppercase;color:var(--okfg);background:var(--oks);border:1px solid var(--okb);padding:2px 7px;border-radius:999px}
.un-sec{border:1px solid var(--line);border-radius:12px;background:var(--card3);margin-top:10px;overflow:hidden}
.un-sec summary{cursor:pointer;padding:11px 13px;font-size:13px;font-weight:650;list-style:none;display:flex;justify-content:space-between;gap:10px}
.un-sec summary::-webkit-details-marker{display:none}
.un-sec summary span{color:var(--mut);font-weight:500}
.un-list{list-style:none;margin:0;padding:0 13px;max-height:218px;overflow:auto;border-top:1px solid var(--line)}
.un-list li{display:flex;align-items:baseline;justify-content:space-between;gap:12px;padding:8px 0;border-bottom:1px solid var(--line2);font-size:13px}
.un-list li:last-child{border-bottom:0}
.un-list .nm{font-weight:600}
.un-list small{display:block;color:var(--mut);font-size:11.5px;margin-top:1px}
.un-list em{font-style:normal;color:var(--mut);font-variant-numeric:tabular-nums;white-space:nowrap}
.un-empty{padding:11px 13px;color:var(--mut);font-size:13px;border-top:1px solid var(--line)}
.un-bar{height:8px;border-radius:99px;background:var(--hover);overflow:hidden;margin:16px 0 8px}
.un-bar i{display:block;height:100%;width:38%;border-radius:99px;background:linear-gradient(90deg,var(--acc),var(--ok));animation:unBar 1.15s ease-in-out infinite}
@keyframes unBar{0%{transform:translateX(-110%)}55%{transform:translateX(95%)}100%{transform:translateX(275%)}}
.un-run-ic{animation:unPulse 1.2s ease-in-out infinite}
@keyframes unPulse{0%,100%{transform:scale(1)}50%{transform:scale(1.06)}}
.un-run-list li{animation:unFade .5s ease both}
.un-run-list li .nm{text-decoration:line-through;text-decoration-color:color-mix(in srgb,var(--err) 65%,transparent)}
@keyframes unFade{from{opacity:.35}to{opacity:.72}}
.un-skel{height:13px;border-radius:6px;background:linear-gradient(90deg,var(--hover),var(--card2),var(--hover));background-size:200% 100%;animation:unShimmer 1.2s linear infinite;margin:10px 0}
@keyframes unShimmer{from{background-position:180% 0}to{background-position:-20% 0}}
.un-done{text-align:center;padding:8px 0 2px}
.un-check{width:64px;height:64px;margin:4px auto 12px}
.un-check circle{fill:none;stroke:var(--ok);stroke-width:2.4;stroke-dasharray:166;stroke-dashoffset:166;animation:unDraw .55s ease forwards}
.un-check path{fill:none;stroke:var(--ok);stroke-width:3.4;stroke-linecap:round;stroke-linejoin:round;stroke-dasharray:48;stroke-dashoffset:48;animation:unDraw .4s .35s ease forwards}
@keyframes unDraw{to{stroke-dashoffset:0}}
@media(max-width:620px){.un-sum{grid-template-columns:1fr}.un-choices{grid-template-columns:1fr}}

/* Verificação profunda: visualização de armazenamento e categorias */
#app:has(.tcard) .tcard{display:grid;grid-template-columns:minmax(210px,260px) minmax(0,1fr);align-items:start;gap:25px;padding:22px}
#app:has(.tcard) .tring{width:224px;height:224px;margin:8px auto 0;position:sticky;top:18px}
#app:has(.tcard) .tring .rc b{font-size:27px;letter-spacing:-.8px}
#app:has(.tcard) .tring .rc span{font-size:12px}
#app:has(.tcard) .tl{min-width:0;gap:7px}
#app:has(.tcard) .tr2.tg{display:grid;grid-template-columns:36px minmax(0,1fr) 16px;align-items:center;gap:12px;padding:12px 11px;margin:0;border:1px solid var(--line);border-radius:13px;background:color-mix(in srgb,var(--card2) 52%,transparent);transition:background .16s,border-color .16s,transform .16s}
#app:has(.tcard) .tr2.tg:hover{background:var(--hover);border-color:var(--line2);transform:translateY(-1px)}
#app:has(.tcard) .tr2.tg .ti{width:36px;height:36px;border-radius:11px}
#app:has(.tcard) .tr2.tg .tn{font-size:13px;font-weight:650;letter-spacing:-.1px}
#app:has(.tcard) .tr2.tg .tsz{font-size:14px;font-weight:750;font-variant-numeric:tabular-nums}
#app:has(.tcard) .tr2.tg .tt{align-items:center;margin-bottom:8px}
#app:has(.tcard) .tr2.tg .bar{height:6px;border-radius:99px;overflow:hidden}
#app:has(.tcard) .tr2.tg .seg{border-radius:99px;min-width:3px}
#app:has(.tcard) .tr2.tg .ts{font-size:11px;margin-top:6px}
#app:has(.tcard) .tr2.tg .ich{width:16px;height:16px;stroke:var(--mut);transition:transform .16s,stroke .16s}
#app:has(.tcard) .tr2.tg:hover .ich{transform:translateX(2px);stroke:var(--acc)}
#app:has(.tcard) .tfoot{margin-top:5px;padding:13px 14px;border-style:solid;background:color-mix(in srgb,var(--ok) 5%,transparent)}
#app:has(.tcard) .tfoot b{font-variant-numeric:tabular-nums}
.scan-file-list .card.frow{display:grid;grid-template-columns:20px minmax(0,1fr) auto auto;align-items:center;gap:12px;padding:13px 15px;border-radius:11px;margin-bottom:7px;transition:background .15s,border-color .15s}
.scan-file-list .card.frow:hover{background:var(--hover)}
.scan-file-list .card.frow .mid{min-width:0}
.scan-file-list .card.frow .t{font-size:13px;font-weight:650;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.scan-file-list .card.frow .s{font-size:11px;margin-top:4px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.scan-file-list .card.frow .r{font-size:13px;font-weight:750;font-variant-numeric:tabular-nums;white-space:nowrap}
.scan-file-list .card.frow .btn{white-space:nowrap;border-radius:9px}
@media(max-width:760px){
 #app:has(.tcard) .tcard{grid-template-columns:1fr;gap:12px;padding:15px}
 #app:has(.tcard) .tring{width:174px;height:174px;margin:0 auto 8px;position:static}
 #app:has(.tcard) .tring .rc b{font-size:23px}
 .scan-file-list .card.frow{grid-template-columns:18px minmax(0,1fr) auto;gap:9px;padding:11px}
 .scan-file-list .card.frow .btn{grid-column:2/-1;justify-self:start}
}
@media(max-width:420px){
 #app:has(.tcard) .tr2.tg{grid-template-columns:32px minmax(0,1fr) 13px;gap:8px;padding:10px 8px}
 #app:has(.tcard) .tr2.tg .ti{width:32px;height:32px}
 #app:has(.tcard) .tr2.tg .tsz{font-size:12px}
}



/* Pacote clear+intuitivo+animado: bolhas alinhadas, nomes inteiros, movimento */
.bub .bw{align-items:flex-end}
.bb em{-webkit-line-clamp:3;min-height:2.4em;overflow-wrap:break-word}
.bb{animation:bbin .45s cubic-bezier(.3,1.4,.5,1) both}
@keyframes bbin{from{opacity:0;transform:translateY(14px) scale(.92)}to{opacity:1;transform:none}}
.dc-bar i{width:var(--w,0%);animation:dcfill .8s cubic-bezier(.3,1,.4,1) both}
@keyframes dcfill{from{width:0}to{width:var(--w,0%)}}
.diskcard{animation:bbin .4s ease both}
.card.disk{animation:bbin .45s ease both}
.bub .bq{transition:transform .18s,box-shadow .18s}
.bub .bq:hover{transform:translateY(-1px) scale(1.02)}
.ringwrap .rc b{font-variant-numeric:tabular-nums}
@media (prefers-reduced-motion:reduce){.bb,.diskcard,.card.disk,.dc-bar i{animation:none}}


/* Bolhas v2: tamanho dentro da bolha grande, ver dentro discreto, enchimento */
.bb .bo{flex-direction:column;gap:2px;overflow:hidden}
.bb .bsz2{font-size:calc(var(--d)*.16);font-weight:800;letter-spacing:-.5px;color:var(--fg);font-variant-numeric:tabular-nums}
.bb.on .bsz2{color:#fff}
.bb .bv{opacity:.5;background:none!important;transition:opacity .18s}
.bb:hover .bv,.bb:focus-visible .bv{opacity:1}
.bb .bo::after{content:"";position:absolute;inset:0;border-radius:50%;background:linear-gradient(180deg,color-mix(in srgb,var(--bc) 55%,#fff),var(--bc));transform:scaleY(0);transform-origin:bottom;transition:transform .45s cubic-bezier(.3,1,.4,1);z-index:0}
.bb.on .bo::after{transform:scaleY(1)}
.bb .bo svg,.bb .bsz2{position:relative;z-index:1}
.bb .bk{z-index:2}
@media (prefers-reduced-motion:reduce){.bb .bo::after{transition:none}}










/* Animação do pinguim na abertura: balança, pula e joga brilho */
#splash .tux{animation:tux-waddle 1.15s ease-in-out infinite;transform-origin:50% 92%}
@keyframes tux-waddle{0%,100%{transform:translateY(0) rotate(-3.5deg)}25%{transform:translateY(-13px) rotate(0deg) scale(1.03)}50%{transform:translateY(0) rotate(3.5deg)}75%{transform:translateY(-13px) rotate(0deg) scale(1.03)}}
.splash-inner{position:relative}
.splash-inner::before,.splash-inner::after{content:"✨";position:absolute;top:6px;font-size:22px;opacity:0;animation:tux-spark 1.15s ease-in-out infinite}
.splash-inner::before{left:calc(50% - 108px)}
.splash-inner::after{right:calc(50% - 108px);animation-delay:.55s}
@keyframes tux-spark{0%,100%{opacity:0;transform:translateY(8px) scale(.7) rotate(-14deg)}45%{opacity:1;transform:translateY(-10px) scale(1.15) rotate(10deg)}}
.splash-dots{display:flex;gap:7px;justify-content:center;margin-top:18px}
.splash-dots i{width:8px;height:8px;border-radius:50%;background:var(--acc);opacity:.35;animation:tux-dot 1.05s ease-in-out infinite}
.splash-dots i:nth-child(2){animation-delay:.18s}.splash-dots i:nth-child(3){animation-delay:.36s}
@keyframes tux-dot{0%,100%{opacity:.3;transform:translateY(0)}45%{opacity:1;transform:translateY(-6px)}}
@media (prefers-reduced-motion:reduce){#splash .tux,.splash-inner::before,.splash-inner::after,.splash-dots i{animation:none}}


/* Mosaico compacto e legível: cartões organizados sem sobrecarga visual */
.bub .mosaic{display:grid;grid-template-columns:repeat(auto-fill,minmax(240px,1fr));gap:12px;margin-top:4px}
@media(max-width:640px){.bub .mosaic{grid-template-columns:1fr}}
.mtile{position:relative;display:flex;flex-direction:column;gap:8px;border:1px solid var(--line2);border-radius:14px;padding:14px 15px;text-align:left;color:var(--fg);background:var(--card2);cursor:pointer;min-height:126px;overflow:hidden;transition:transform .16s,border-color .16s,background-color .16s,box-shadow .16s;font:inherit}
.mtile:hover{transform:translateY(-2px);border-color:color-mix(in srgb,var(--acc) 45%,var(--line2));background:var(--hover)}
.mtile:focus-visible{outline:2px solid var(--acc);outline-offset:2px}
.mtile.m-ok{border-left:3px solid var(--ok);background:linear-gradient(180deg,color-mix(in srgb,var(--ok) 7%,var(--card2)),var(--card2))}
.mtile.m-warn{border-left:3px solid var(--warn);background:linear-gradient(180deg,color-mix(in srgb,var(--warn) 8%,var(--card2)),var(--card2))}
.mtile.m-man{border-left:3px solid var(--faint);background:var(--card2)}
.mtile .mtop{display:flex;align-items:center;gap:10px;width:100%}
.mtile .mic{width:32px;height:32px;border-radius:9px;display:grid;place-items:center;flex:none;background:rgba(255,255,255,.06);color:var(--fg)}
.mtile.m-ok .mic{background:color-mix(in srgb,var(--ok) 15%,transparent);color:var(--ok)}
.mtile.m-warn .mic{background:color-mix(in srgb,var(--warn) 16%,transparent);color:var(--warn)}
.mtile.m-man .mic{background:rgba(255,255,255,.06);color:var(--mut)}
.mtile .mtop svg{width:17px;height:17px;flex:none;fill:none;stroke:currentColor;stroke-width:1.9;stroke-linecap:round;stroke-linejoin:round}
.mtile .mchk{margin-left:auto;width:22px;height:22px;border-radius:7px;border:1.5px solid var(--line2);display:grid;place-items:center;font-size:12px;font-weight:800;flex:none;color:transparent;background:rgba(0,0,0,.2);transition:background .15s,border-color .15s,color .15s}
.mtile.on{border-color:var(--acc);box-shadow:0 0 0 1px var(--acc),0 10px 24px -18px var(--acc)}
.mtile.on .mchk{background:var(--acc);color:#fff;border-color:var(--acc)}
.mtile em{display:block;font-style:normal;font-weight:650;font-size:13.5px;line-height:1.3;color:var(--fg);flex:1;min-width:0}
.mtile .msz{display:block;font-size:22px;font-weight:800;letter-spacing:-.4px;line-height:1.15;color:var(--fg);font-variant-numeric:tabular-nums;margin-top:2px}
.mtile .mfoot{display:flex;align-items:center;justify-content:space-between;gap:8px;margin-top:auto;padding-top:9px;border-top:1px solid var(--line);width:100%}
.mtile small{font-size:11.5px;color:var(--mut);line-height:1.3;opacity:1}
.mtile .bv{display:inline-flex;align-items:center;gap:3px;padding:4px 10px;border-radius:8px;background:var(--accs);border:1px solid var(--accb);color:var(--accsfg);font-size:11.5px;font-weight:650;text-decoration:none;white-space:nowrap;flex:none;transition:background .15s,color .15s}
.mtile .bv:hover{background:color-mix(in srgb,var(--acc) 26%,transparent);color:#fff}
.mtile.paper{background:linear-gradient(160deg,#fffdf4,#e9e3d0)!important;color:#334155;transform:rotate(-2deg) scale(.97);box-shadow:0 18px 34px rgba(0,0,0,.4)}
.mtile.paper:before{content:"";position:absolute;inset:0;background:repeating-linear-gradient(180deg,transparent 0 21px,rgba(100,116,139,.3) 21px 22px);pointer-events:none}
.mtile.crumple{animation:mtcrum .55s ease forwards}
@keyframes mtcrum{35%{transform:scale(.7) rotate(7deg)}70%{transform:scale(.38) rotate(-13deg);border-radius:44%}100%{transform:scale(.15) rotate(22deg);border-radius:50%;opacity:.08}}
.pengtop{display:flex;align-items:center;gap:16px;margin:2px 0 4px;padding:14px 16px;border:1px solid rgba(255,255,255,.09);border-radius:16px;background:linear-gradient(135deg,rgba(34,197,94,.10),rgba(255,255,255,.03))}
.pengstage{width:240px;height:196px;flex:none;position:relative;overflow:hidden;border-radius:14px}
#penglottie{width:240px;height:240px;margin-top:-24px;filter:drop-shadow(0 12px 16px rgba(0,0,0,.45))}
.trashlevel{height:8px;border-radius:99px;background:rgba(255,255,255,.12);margin-top:8px;max-width:340px;overflow:hidden}
.trashlevel i{display:block;height:100%;width:0;border-radius:99px;background:linear-gradient(90deg,#22c55e,#4ade80);transition:width .8s cubic-bezier(.3,.8,.3,1)}
.trashitems{display:flex;flex-wrap:wrap;gap:6px;margin-top:7px}
.trashitems span{background:rgba(74,222,128,.14);border:1px solid rgba(74,222,128,.45);color:#bbf7d0;border-radius:999px;padding:3px 10px;font-size:12.5px;font-weight:650;animation:chipin .45s cubic-bezier(.3,1.4,.5,1)}
@keyframes chipin{from{opacity:0;transform:translateY(8px) scale(.85)}}
.papersheet{position:absolute;z-index:999;pointer-events:none;border-radius:8px;background:linear-gradient(160deg,#fffdf4,#e9e3d0);box-shadow:0 18px 34px rgba(0,0,0,.45);overflow:hidden}
.papersheet:before{content:"";position:absolute;inset:0;background:repeating-linear-gradient(180deg,transparent 0 17px,rgba(100,116,139,.32) 17px 18px)}
.paperball{position:absolute;z-index:999;width:44px;height:44px;border-radius:50%;pointer-events:none;background:radial-gradient(circle at 34% 30%,#ffffff,#e7e2d2 52%,#b8b09a 88%);box-shadow:inset -6px -7px 12px rgba(100,90,60,.35),0 14px 22px rgba(0,0,0,.45)}
.paperball:before,.paperball:after{content:"";position:absolute;inset:7px;border-radius:46% 54% 58% 42%;border:1.5px solid rgba(120,110,85,.4);transform:rotate(24deg)}
.paperball:after{transform:rotate(-32deg) scale(.72)}
@media (prefers-reduced-motion:reduce){.mtile{animation:none}.mtile.crumple{animation:none;opacity:.2}.trashlevel i{transition:none}}

/* tela bonitinha antes da senha (polkit do sistema vem depois) */
.senha-wrap{text-align:center;padding:6px 4px 2px}
.senha-tux{position:relative;width:128px;height:128px;margin:2px auto 10px}
.senha-tux img{width:128px;height:128px;object-fit:contain;animation:senhaBob 2.2s ease-in-out infinite}
.senha-lock{position:absolute;right:2px;bottom:6px;width:44px;height:44px;border-radius:50%;background:var(--acc);color:#fff;display:flex;align-items:center;justify-content:center;box-shadow:0 8px 20px rgba(0,0,0,.35);animation:senhaLock 2.2s ease-in-out infinite}
.senha-lock svg{width:22px;height:22px}
@keyframes senhaBob{0%,100%{transform:translateY(0) rotate(-1.5deg)}50%{transform:translateY(-7px) rotate(1.5deg)}}
@keyframes senhaLock{0%,100%{transform:scale(1)}50%{transform:scale(1.1) rotate(-6deg)}}
.senha-wrap h4{font-size:19px;margin-bottom:6px}
.senha-wrap .btns{justify-content:center}
@media (prefers-reduced-motion:reduce){.senha-tux img,.senha-lock{animation:none}}

</style></head><body>
<div id="splash" aria-hidden="true">
  <div class="splash-inner">
    <img class="tux" src="/logo.svg" alt="Linux Clean Space" width="140" height="140">
    <div class="splash-title">Linux Clean Space</div>
    <div class="splash-sub">Storage manager for Linux</div>
    <div class="splash-dots"><i></i><i></i><i></i></div>
  </div>
</div>

<a class="skip" href="#app">Pular para o conteúdo</a>
<div id="side" role="navigation" aria-label="Seções do aplicativo"></div><div id="main"><div id="drybar" class="drybar" role="status" aria-live="polite" hidden></div><main id="app" tabindex="-1"></main></div><div id="modal"></div><div id="live" class="sr-only" aria-live="polite" aria-atomic="true"></div>
<script nonce="__CSP_NONCE__">__LOTTIE_JS__</script>
<script nonce="__CSP_NONCE__">
const T="__TOKEN__",AUTOR="__AUTOR__",VERSAO="__VERSAO__";
const $=s=>document.querySelector(s);
const esc=s=>String(s==null?"":s).replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const fmt=n=>{if(n==null)return "?";const u=["B","KiB","MiB","GiB","TiB"];let i=0;n=Math.max(0,Number(n));while(n>=1024&&i<4){n/=1024;i++}return (i===0?n.toFixed(0):n.toFixed(1).replace(".",","))+" "+u[i]};
const fmtNominal=n=>{if(!n||n<1e9)return "";const gb=Number(n)/1e9;if(gb>=1000){const tb=gb/1000;return (tb>=10?Math.round(tb):Number(tb.toFixed(1)).toString().replace(".",","))+" TB"}const comuns=[64,120,128,240,250,256,480,500,512,960,1000];const prox=comuns.find(c=>Math.abs(c-gb)/c<=0.06);return (prox||Math.round(gb))+" GB"};
const fmtDisk=n=>{const nom=fmtNominal(n);return nom?`${fmt(n)} (${nom})`:fmt(n)};
const num=n=>Number(n||0).toLocaleString("pt-BR");
function fmtDur(s){s=Math.max(0,Math.round(s));if(s<5)return "alguns segundos";if(s<60)return s+" s";const m=Math.floor(s/60),r=s%60;if(m<10)return m+" min"+(r?" "+String(r).padStart(2,"0")+" s":"");if(m<60)return m+" min";return Math.floor(m/60)+" h "+(m%60)+" min"}
function clock(s){s=Math.max(0,Math.round(s));const m=Math.floor(s/60);return m+":"+String(s%60).padStart(2,"0")}
function ago(ts){const d=Math.floor((Date.now()/1000-ts)/86400);if(d<=0)return "hoje";if(d===1)return "ontem";if(d<60)return "há "+d+" dias";if(d<730)return "há "+Math.round(d/30)+" meses";return "há "+Math.round(d/365)+" anos"}
const daysSince=ts=>Math.floor((Date.now()/1000-ts)/86400);
const short=p=>{const h=(S.result&&S.result.home)||(S.apps&&S.apps.home);return h&&(p===h||p.startsWith(h+"/"))?"~"+p.slice(h.length):p};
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
refresh:'<path d="M21 12a9 9 0 1 1-2.64-6.36"/><polyline points="21 3 21 9 15 9"/>',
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
theme:'<circle cx="12" cy="12" r="9"/><path d="M12 3a9 9 0 0 1 0 18z" style="fill:currentColor;stroke:none"/>',
info:'<circle cx="12" cy="12" r="10"/><line x1="12" y1="16" x2="12" y2="12"/><line x1="12" y1="8" x2="12.01" y2="8"/>'};
IC.pulse='<polyline points="22 12 18 12 15 21 9 3 6 12 2 12"/>';
IC.github='<path d="M9 19c-5 1.5-5-2.5-7-3m14 6v-3.87a3.37 3.37 0 0 0-.94-2.61c3.14-.35 6.44-1.54 6.44-7A5.44 5.44 0 0 0 20 4.77 5.07 5.07 0 0 0 19.91 1S18.73.65 16 2.48a13.38 13.38 0 0 0-7 0C6.27.65 5.09 1 5.09 1A5.07 5.07 0 0 0 5 4.77a5.44 5.44 0 0 0-1.5 3.78c0 5.42 3.3 6.61 6.44 7A3.37 3.37 0 0 0 9 18.13V22"/>';
IC.trash='<polyline points="3 6 5 6 21 6"/><path d="M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6"/><path d="M10 11v6M14 11v6"/><path d="M9 6V4a1 1 0 0 1 1-1h4a1 1 0 0 1 1 1v2"/>';
IC.copy='<rect x="9" y="9" width="13" height="13" rx="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/>';
IC.expand='<polyline points="15 3 21 3 21 9"/><polyline points="9 21 3 21 3 15"/><line x1="21" y1="3" x2="14" y2="10"/><line x1="3" y1="21" x2="10" y2="14"/>';
IC.lock='<rect x="4" y="11" width="16" height="10" rx="2"/><path d="M8 11V7a4 4 0 0 1 8 0v4"/><circle cx="12" cy="16" r="1.6"/>';
IC.shield='<path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/><polyline points="9 12 11 14 15 10"/>';
IC.alert='<path d="M10.29 3.86L1.82 18a2 2 0 0 0 1.71 3h16.94a2 2 0 0 0 1.71-3L13.71 3.86a2 2 0 0 0-3.42 0z"/><line x1="12" y1="9" x2="12" y2="13"/><line x1="12" y1="17" x2="12.01" y2="17"/>';
IC.panel='<rect x="3" y="4" width="18" height="16" rx="2"/><line x1="9.5" y1="4" x2="9.5" y2="20"/><polyline points="16.5 9.5 14 12 16.5 14.5"/>';
IC.phone='<rect x="5" y="2" width="14" height="20" rx="2" ry="2"/><line x1="12" y1="18" x2="12.01" y2="18"/>';
IC.wifi='<path d="M5 12.55a11 11 0 0 1 14.08 0"/><path d="M1.42 9a16 16 0 0 1 21.16 0"/><path d="M8.53 16.11a6 6 0 0 1 6.95 0"/><line x1="12" y1="20" x2="12.01" y2="20"/>';
IC.userfolder='<path d="M22 19a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h5l2 3h9a2 2 0 0 1 2 2z"/><circle cx="12" cy="12.5" r="2"/><path d="M8.5 18c.6-1.6 1.9-2.5 3.5-2.5s2.9.9 3.5 2.5"/>';
const svg=n=>`<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">${IC[n]||IC.folder}</svg>`;
const appIc=y=>{const t=String(y.rotulo||y.nome||"?").trim();return `<span class="aic">${esc((t[0]||"?").toUpperCase())}${y.icon?`<img loading="lazy" alt="" src="/icon?n=${encodeURIComponent(y.icon)}">`:""}</span>`};
function firstOpen(k){const c=S.cats.find(x=>x.key===k);if(!c||!c.sub)return;S.seen=S.seen||new Set();if(!S.seen.has(k)){S.seen.add(k);S.open.add(k)}}
async function loadDet(k){if(!S.open.has(k)||S.det[k])return;const r=await api("/api/details?key="+encodeURIComponent(k));S.det[k]=r.items||[];if(S.view==="home")renderHome()}
const ico=n=>`<div class="ico">${svg(n)}</div>`;

let S={view:"home",disks:[],disk:"/",cats:[],folders:[],sizes:{},sel:new Set(),status:{},open:new Set(),det:{},subex:{},last:null,cleaning:false,
  apps:null,tab:"apps",q:"",sort:"size",uf:"all",sf:"all",usoDias:null,fk:"all",rows:[],appsLimit:100,use:{state:"idle",data:{}},un:null,
  modo:"simples",filtersOpen:false,appOpen:new Set(),showTipos:false,
  sideMini:(()=>{try{return localStorage.getItem("lcs-side-mini")==="1"}catch(e){return false}})(),
  cfg:{dias_sem_uso:30,tema:"escuro",idioma:"pt",segundo_plano:false},dry:false,update:null,updateApplied:false,
  trashSel:new Set(),trashOpen:new Set(),trashQ:"",trashSort:"size",segOpen:"",sizeTab:"all",
  scan:{state:"idle"},scope:"home",dup:false,rview:"idle",result:null,rtab:"home",tpath:[],tr:null,scanErr:"",ssel:new Set(),ssz:{},sinfo:"",bk:null,
  smartLog:null,cfgMsg:""};
S.hd={disks:null,dev:"",st:{state:"idle"},err:"",savedMode:"",follow:true};
S.iso=null;
S.phone={adbOk:true,devices:null,mdns:[],serial:"",tab:"overview",overview:null,apps:null,appFilter:"user",appQ:"",trash:null,trashSel:new Set(),scan:{state:"idle"},scanRes:null,scanTab:"folders",scanDups:true,scanSel:new Set(),scanSz:{},msg:"",msgOk:true,busy:false,wifiAddr:"",pairAddr:"",pairCode:""};
S.cfgPresets=null;S.cfgShowPkg=false;S.cfgShowDir=false;S.bg={recs:[],last_run:0};S.bgMsg="";
const curDisk=()=>S.disks.find(d=>d.mount===S.disk)||S.disks[0];
const DIAS=[1,2,3,7,14,30,60,90,180,365];
function themePref(){return "escuro"}
function applyTheme(){document.documentElement.dataset.theme="dark";document.documentElement.style.colorScheme="dark";S.cfg=S.cfg||{};S.cfg.tema="escuro"}


/* ---------- idioma: Português / English ---------- */
const I18N={
"Visão geral":"Overview","Aplicativos instalados":"Installed apps","Verificação profunda":"Deep scan","Lixeira":"Trash","Integridade do disco":"Disk health","Aparência":"Appearance","Configurações":"Settings","Espaço":"Space","Análise":"Analysis","Sistema":"System","Automático":"Automatic","Claro":"Light","Escuro":"Dark","Tema":"Theme","Idioma":"Language","Português":"Português","English":"English",
"Espaço e limpeza dos discos":"Disk space and cleanup","Pacotes, Flatpaks e manuais":"Packages, Flatpaks and manual","Grandes, duplicados e lixo":"Large, duplicate and junk files","Restaurar ou esvaziar":"Restore or empty","Estado e saúde do disco":"Disk status and health","Recolher menu (só ícones)":"Collapse menu (icons only)","Mostrar menu completo":"Show full menu","Recolher menu, mostrar só ícones":"Collapse menu, show icons only",
"Automático acompanha a aparência do sistema. A escolha vale para esta janela e para a próxima abertura.":"Automatic follows the system appearance. The choice applies to this window and the next launch.",
"Português é o padrão. English e Español traduzem a interface na hora e a escolha fica salva para a próxima abertura.":"Portuguese is the default language. English translates the interface right away and the choice is saved for the next launch.",
"Aplicativos":"Apps","Considerar aplicativo sem uso após":"Consider an app unused after","Define o filtro “Não usado há N dias” na aba Aplicativos.":"Sets the “Not used for N days” filter in the Apps tab.",
"O último uso é estimado a partir de processos em execução, atalhos, histórico do terminal e arquivos na pasta pessoal. Dependências herdam o uso dos aplicativos que precisam delas.":"Last use is estimated from running processes, shortcuts, terminal history and files in your home folder. Dependencies inherit the use of the apps that need them.",
"Proteções pessoais":"Personal protections","Pacotes protegidos (um por linha ou separados por vírgula)":"Protected packages (one per line or comma-separated)","Pacotes listados aqui não podem ser removidos nem como dependência de outro pacote.":"Packages listed here cannot be removed, not even as another package's dependency.",
"Pastas ignoradas na verificação profunda (uma por linha)":"Folders ignored in the deep scan (one per line)","Essas pastas não entram na varredura nem nas sugestões de limpeza. Caminhos relativos ou de sistema são ignorados.":"These folders are left out of the scan and cleanup suggestions. Relative or system paths are ignored.",
"Dados":"Data","Configurações e históricos":"Settings and history","Abrir pasta":"Open folder","Armazenados em":"Stored in","(somente seu usuário). Remover essa pasta restaura o padrão.":"(your user only). Removing this folder restores the defaults.",
"Salvar configurações":"Save settings","Configurações salvas.":"Settings saved.","Desinstalar":"Uninstall","Desinstalar Linux Clean Space":"Uninstall Linux Clean Space","Desinstalar…":"Uninstall…","Remove atalho, programa instalado e dados do aplicativo. Nenhum arquivo pessoal é apagado.":"Removes the shortcut, the installed program and app data. No personal files are deleted.",
"Sobre":"About","Espaço, limpeza e saúde do disco — em português, para Linux.":"Disk space, cleanup and health — for Linux.","Criado por":"Created by","com o uso de":"with","inteligência artificial":"artificial intelligence","no desenvolvimento.":"in development.","Brasil":"Brazil",
"Visão do espaço":"Space overview","Pastas, categorias e gráficos para saber onde o disco está sendo usado.":"Folders, categories and charts to see where the disk is being used.","Limpeza segura":"Safe cleanup","Caches, temporários e lixeira, sempre com confirmação.":"Caches, temporary files and trash, always with confirmation.","Arquivos grandes, antigos, duplicados e lixo provável.":"Large, old, duplicate and likely junk files.","Saúde do disco":"Disk health","SMART e teste de superfície do HD/SSD.":"SMART and surface test for HDD/SSD.","Tamanhos, uso recente e desinstalação em um só lugar.":"Sizes, recent use and uninstalling in one place.","Privacidade":"Privacy","Tudo roda no seu PC. Nada é enviado para fora.":"Everything runs on your PC. Nothing is sent out.",
"Gratuito, para usar e modificar.":"Free to use and modify.","Termos de uso":"Terms of use","Dados do app:":"App data:","Histórico de limpezas mantido por 30 dias.":"Cleanup history kept for 30 days.",
"Cancelar":"Cancel","Fechar":"Close","Salvar":"Save","Remover":"Remove","Limpar agora":"Clean now","Desmarcar":"Unselect","Selecionar tudo":"Select all","Ver detalhes":"View details","Ocultar detalhes":"Hide details","Abrir pasta":"Open folder","Mais opções":"More options","Atualizar":"Refresh","Voltar":"Back","Continuar":"Continue","Confirmar":"Confirm","Sim":"Yes","Não":"No","Todos":"All","Nenhum":"None","Outros":"Others","Total":"Total","Livre":"Free","Usado":"Used","Tamanho":"Size","Nome":"Name","Data":"Date","Versão":"Version","Origem":"Origin","Estado":"State","Buscar":"Search","Filtros":"Filters","Limpar filtros":"Clear filters","Ordenar":"Sort","Maior tamanho":"Largest size","Menor tamanho":"Smallest size","Mais recente":"Most recent","Simples":"Simple","Avançado":"Advanced","Modo simulação":"Simulation mode","modo simulação":"simulation mode",
"Dependências":"Dependencies","Pacotes":"Packages","Aplicativo":"App","Dependência":"Dependency","Protegido":"Protected","Necessário":"Required","Requerido":"Required","Órfão":"Orphan","Órfãos":"Orphans","Opcional":"Optional","Sistema":"System","Usuário":"User","Instalado por você":"Installed by you","Sem uso direto registrado":"No direct use recorded","Sem registro de uso":"No use recorded","Uso desconhecido":"Unknown use","Nunca usado":"Never used","Último uso":"Last used","Último sinal":"Last signal","apps sem registro de uso":"apps with no use recorded","dependências órfãs":"orphan dependencies","pacotes opcionais sem uso":"unused optional packages","Ver órfãos":"View orphans","Ver opcionais":"View optionals",
"Buscar aplicativo ou pacote…":"Search app or package…","Buscar ou filtrar: tamanho:>100mb origem:sistema":"Search or filter: size:>100mb origin:system","Nenhum item encontrado.":"No items found.","Carregando…":"Loading…","Carregando aplicativos…":"Loading apps…","Atualizando aplicativos e uso...":"Updating apps and usage...","Desinstalar aplicativo":"Uninstall app","Proteger":"Protect","Desproteger":"Unprotect","Consultar na internet":"Look up online","Abrir no navegador":"Open in browser",
"Verificando dependências…":"Checking dependencies…","Conferindo o que sai junto, o que é compartilhado e o que deve ficar.":"Checking what leaves together, what is shared and what should stay.","espaço liberado na opção escolhida":"space freed with the chosen option","pacote sai":"package leaves","pacotes saem":"packages leave","dependências ficam no sistema":"dependencies stay on the system",
"App + dependências exclusivas":"App + exclusive dependencies","Só o aplicativo":"App only","Recomendado":"Recommended","Sai junto":"Leaves together","Fica no sistema":"Stays on the system","dependências compartilhadas":"shared dependencies","Nenhuma dependência exclusiva.":"No exclusive dependencies.","Nenhuma dependência compartilhada.":"No shared dependencies.","Nada sai junto.":"Nothing leaves together.","Só este aplicativo usa":"Only this app uses it","Componente do sistema":"System component","Compartilhado com o sistema":"Shared with the system","Está na sua lista de proteção":"On your protection list","Só o aplicativo":"App only",
"Desinstalando…":"Uninstalling…","Não foi possível continuar":"Could not continue","Quem precisa dele:":"Who needs it:","Se quiser mesmo remover, desinstale esses primeiro. Se não sabe o que são, é melhor deixar como está.":"If you really want to remove it, uninstall those first. If you don't know what they are, better leave it as is.",
"Seguro":"Safe","Revisar":"Review","Seguro de limpar":"Safe to clean","Confira antes":"Check first","Arquivos recriáveis pelo sistema. Remoção segura.":"Files the system can recreate. Safe to remove.","Pode afetar algo que você usa. Revise os detalhes antes de limpar.":"May affect something you use. Review the details before cleaning.","pede senha":"asks for password","limpando...":"cleaning...","✓ limpo":"✓ cleaned",
"Aplicativos e sistema":"Apps and system","Temporários e cache":"Temporary files and cache","Suas pastas":"Your folders","Bolhas":"Bubbles","Mosaico":"Mosaic","O pinguim pega, amassa e joga cada bloco marcado na lixeira.":"The penguin grabs, crumples and tosses each selected block into the trash.","Lixeira vazia":"Trash empty","limpos nesta sessão":"cleaned this session","na lixeira":"in the trash","item":"item","itens":"items","Toque num bloco para marcar. Quanto maior o bloco, mais espaço ele ocupa.":"Tap a block to select it. The bigger the block, the more space it takes.","Lista":"List","ver dentro ›":"look inside ›","abrir":"open","para liberar":"to free","escolhida":"selected","escolhidas":"selected",
"Caches de aplicativos":"App caches","Cache do navegador":"Browser cache","Miniaturas":"Thumbnails","Arquivos temporários":"Temporary files","Lixeira do sistema":"System trash","Logs do sistema (journal)":"System logs (journal)","Pacotes antigos do pacman":"Old pacman packages","Flatpak sem uso":"Unused Flatpak","Runtimes Flatpak sem uso":"Unused Flatpak runtimes",
"Arquivos grandes":"Large files","Arquivos antigos":"Old files","Duplicados":"Duplicates","Lixo provável":"Likely junk","Pastas maiores":"Largest folders","Tipos de arquivo":"File types","Verificação básica":"Basic check","Verificação completa":"Full check","Iniciar verificação":"Start check","Parar":"Stop","Resultado":"Result","Última verificação":"Last check","Sem problemas":"No problems","Falhas de leitura":"Read failures","Blocos lentos":"Slow blocks","Temperatura":"Temperature","Horas ligado":"Power-on hours","Saúde":"Health","Modelo":"Model","Tipo":"Type","Disco":"Disk","Partição":"Partition",
"Restaurar":"Restore","Esvaziar lixeira":"Empty trash","Itens na lixeira":"Items in trash","Mover para lixeira":"Move to trash","Excluir definitivamente":"Delete permanently","Atenção:":"Attention:","Atenção":"Attention","Confira:":"Check:","Dica:":"Tip:","Erro":"Error","Pronto":"Done","Concluído":"Completed","Em andamento":"In progress","Aguardando":"Waiting"
};

Object.assign(I18N,{
"Lendo os aplicativos instalados...":"Reading installed apps...","Categorias":"Categories","órfão":"orphan","órfãos":"orphans","opcional":"optional","opcionais":"optional",
"Nenhum pacote exige estes itens. Confira a lista antes de remover.":"No package requires these items. Check the list before removing.","Nenhum pacote exige. Confira antes.":"No package requires them. Check first.",
"Ver":"View","Tudo":"Everything","Revisar e remover":"Review and remove","Recursos extras opcionais de outros pacotes.":"Optional extra features of other packages.","Recurso extra opcional.":"Optional extra feature.",
"Sem sinal de abertura recente; não prova que sejam inúteis.":"No recent launch signal; that does not prove they are useless.","Não prova que sejam inúteis.":"That does not prove they are useless.","Filtrar":"Filter",
"Auditoria precisa de revisão":"Audit needs review","Varredura cruzada concluída · tudo em ordem":"Cross-check complete · all good","Mostrar tudo":"Show all","Ver quais":"See which",
"Em uso agora":"In use now","Não usado há":"Not used for","Dias sem uso":"Days unused","Filtrar por origem":"Filter by origin","Protegidos":"Protected","Tipo":"Type","Filtrar por tipo":"Filter by type","Apps":"Apps","Runtimes":"Runtimes",
"Buscar aplicativo ou pacote":"Search app or package","Pesquisar aplicativos":"Search apps","Ordenar por":"Sort by","Nome (A–Z)":"Name (A–Z)","Mais recentes":"Most recent","Mais tempo sem uso":"Longest unused",
"Reler pacotes e uso":"Re-read packages and usage","Uso":"Usage","Filtrar por uso":"Filter by usage","calculando uso...":"calculating usage...","Calculando uso...":"Calculating usage...",
"Nenhum aplicativo encontrado com estes filtros.":"No apps found with these filters.","Pacote":"Package","Estado · Tamanho":"State · Size","Componente do sistema operacional":"Operating system component",
"Nenhum aplicativo instalado usa este pacote.":"No installed app uses this package.","Há uma versão mais nova instalada.":"A newer version is installed.","Versão antiga":"Old version","Usado por:":"Used by:","Em execução":"Running","Dados pessoais:":"Personal data:",
"Pesquisar na web":"Search the web","Proteger pacote":"Protect package","Mostrar mais 100":"Show 100 more","item":"item","itens":"items","exibidos":"shown","protegidos/necessários":"protected/required",
"Espaço livre":"Free space","Disponível":"Available","O que você quer limpar?":"What do you want to clean?","Marque só os apps que quiser limpar:":"Tick only the apps you want to clean:",
"Toque numa bolha para marcar. Quanto maior a bolha, mais espaço ela ocupa.":"Tap a bubble to select it. The bigger the bubble, the more space it takes.","Só você decide (toque abre a pasta)":"You decide (tap opens the folder)",
"Procurando o que dá para limpar…":"Looking for things to clean…","Não há nada para apagar agora.":"Nothing to delete right now.","Você vai liberar":"You will free","Histórico de limpezas":"Cleanup history",
"Quando você limpar algo, o registro aparece aqui.":"When you clean something, the record shows up here.","neste mês":"this month","Pular para o conteúdo":"Skip to content",
"A lixeira está vazia.":"The trash is empty.","Dá para restaurar ou esvaziar de vez":"You can restore or empty it for good","Não há como desfazer. Se quiser recuperar algo, use “Restaurar” antes.":"There is no undo. To recover something, use “Restore” first.",
"Local de verificação":"Scan location","Nova verificação":"New scan","Procurar também arquivos duplicados":"Also look for duplicate files","Selecionar cópias extras":"Select extra copies","Simular (não apaga)":"Simulate (deletes nothing)",
"Nenhum lixo provável encontrado.":"No likely junk found.","grupos de cópias idênticas · cerca de":"groups of identical copies · about","O que será movido:":"What will be moved:","serão liberados.":"will be freed.",
"Como usuário comum, algumas pastas do sistema podem não ser legíveis; os tamanhos são aproximados.":"As a regular user, some system folders may not be readable; sizes are approximate.",
"Esta verificação é antiga e não incluiu busca por lixo. Inicie uma nova verificação para obter esses resultados.":"This scan is old and did not include a junk search. Start a new scan to get those results.",
"Esta verificação é anterior à lista por tipo. Inicie uma nova verificação para ver os arquivos de cada tipo.":"This scan predates the by-type list. Start a new scan to see the files of each type.",
"Diagnóstico SMART":"SMART diagnosis","Teste rápido":"Quick test","Iniciar verificação básica":"Start basic check","Iniciar verificação profunda":"Start deep check","Ver último resultado":"View last result","Não testado":"Not tested",
"Saudável":"Healthy","Crítico":"Critical","Faça backup imediato":"Back up immediately","Posição":"Position","Lendo diagnóstico SMART do disco...":"Reading the disk SMART diagnosis...",
"Ainda não há resultado salvo para este disco. A primeira verificação fica guardada aqui automaticamente.":"No saved result for this disk yet. The first check is stored here automatically.",
"Ficam guardados por disco. Ao trocar de SSD/HD, não precisa repetir a verificação.":"Kept per disk. When you switch SSD/HDD, you do not need to repeat the check.",
"Lê o diagnóstico SMART e testa uma amostra de cada região. Boa visão geral da saúde em cerca de 1 minuto.":"Reads the SMART diagnosis and tests a sample of each region. Good health overview in about 1 minute.",
"Verificação cancelada.":"Check cancelled.","Verificação em andamento em":"Check running on","Cancelar operação":"Cancel operation","Aguardando autorização e preparando...":"Waiting for authorization and preparing...",
"Auxiliar privilegiado não instalado:":"Privileged helper not installed:","não está instalado.":"is not installed.","Escolha a partição:":"Choose the partition:","sem partição.":"without a partition.",
"Este disco não tem partições. Crie uma partição e tente novamente.":"This disk has no partitions. Create a partition and try again.",
"Isto APAGA todos os dados da partição escolhida.":"This ERASES all data on the chosen partition.","Remoção definitiva:":"Permanent removal:",
"Cuidado: isto pode afetar algo que você usa. Confira os itens antes.":"Careful: this may affect something you use. Check the items first.",
"Itens protegidos não podem ser movidos por aqui. Se forem seus, ajuste a permissão da pasta (":"Protected items cannot be moved from here. If they are yours, adjust the folder permission (",
"Não foi possível desinstalar":"Could not uninstall","Não foi possível esvaziar":"Could not empty","o programa deixará de funcionar. Confira a lista acima antes de continuar.":"the program will stop working. Check the list above before continuing.",
"Recomendado: remover junto.":"Recommended: remove together.","O runtime deve ficar.":"The runtime should stay.","Pacotes que serão removidos":"Packages that will be removed","Nenhum pacote exige estes itens.":"No package requires these items.",
"Recursos extras que nenhum programa exige.":"Extra features that no program requires.","espaço liberado":"space freed","pacotes que saem":"packages leaving","programas afetados":"programs affected","Nada para remover.":"Nothing to remove.",
"Suas configurações na pasta pessoal não são apagadas.":"Your settings in your home folder are not deleted.","O que remover":"What to remove",
"para reinstalar depois. Suas configurações na pasta pessoal não são apagadas. Pode ser solicitada sua senha.":"to reinstall later. Your settings in your home folder are not deleted. Your password may be requested.",
"Visão geral › Runtimes Flatpak sem uso":"Overview › Unused Flatpak runtimes","Modo simulação ativo: nenhuma remoção real será feita.":"Simulation mode on: nothing will actually be removed."
});

Object.assign(I18N,{"Instalado manualmente":"Manually installed","Só leitura":"Read only","A remoção de aplicativos instalados manualmente ainda não é feita por aqui.":"Removing manually installed apps is not supported here yet."});
Object.assign(I18N,{"Instalados manualmente":"Manually installed","Vai para a Lixeira":"Goes to the Trash","AppImage sem atalho no menu.":"AppImage without a menu shortcut."});
Object.assign(I18N,{"O programa está aberto.":"The program is open.","Ele precisa fechar antes de ir para a Lixeira. Salve o que estiver aberto nele; depois eu fecho e continuo daqui.":"It needs to close before going to the Trash. Save anything open in it; then I will close it and continue from here.","Ele não fechou sozinho. Forçar o fechamento pode perder o que não foi salvo.":"It did not close on its own. Forcing it closed may lose unsaved work.","em execução":"running","bandeja do sistema":"system tray","segundo plano":"background","processo":"process"});
const I18N_RE=[
 [/^(\d[\d.]*)\s+itens?\s+·\s+(.+?)\s+exibidos(?:\s+·\s+(.+?)\s+protegidos\/necessários)?$/,(m,a,b,c)=>a+" items · "+b+" shown"+(c?" · "+c+" protected/required":"")],
 [/^(\d[\d.]*)\s+aplicativos$/,(m,a)=>a+" apps"],[/^(\d[\d.]*)\s+dependências$/,(m,a)=>a+" dependencies"],
 [/^Não usado há (\d+) dias$/,(m,a)=>"Not used for "+a+" days"],[/^App relacionado sem uso há (\d+) dias$/,(m,a)=>"Related app not used for "+a+" days"],
 [/^Usado por (\d+) apps?$/,(m,a)=>"Used by "+a+" app"+(a==="1"?"":"s")],[/^Requerido por (\d+) pacote\(s\)$/,(m,a)=>"Required by "+a+" package(s)"],
 [/^Usado também por (.+)$/,(m,a)=>"Also used by "+a],[/^Exigido também por (.+)$/,(m,a)=>"Also required by "+a],
 [/^Libera (.+)$/,(m,a)=>"Frees "+a],[/^Desinstalar · (.+)$/,(m,a)=>"Uninstall · "+a],[/^Remover · (.+)$/,(m,a)=>"Remove · "+a],
 [/^(\d+) dias?$/,(m,a)=>a+(a==="1"?" day":" days")],[/^há (\d+) dias?$/,(m,a)=>a+(a==="1"?" day ago":" days ago")],
 [/^Aparência: (.+) · clique para alternar$/,(m,a)=>"Appearance: "+(I18N[a]||a)+" · click to switch"],
 [/^Aparência: (.+)$/,(m,a)=>"Appearance: "+(I18N[a]||a)]
];
I18N_RE.push(
 [/^(\d[\d.]*)\s+(órfãos?|opcionais|pacotes órfãos|apps sem registro de uso)\s+·\s+(.+)$/,(m,a,b,c)=>a+" "+({ "órfão":"orphan","órfãos":"orphans","opcionais":"optional","pacotes órfãos":"orphan packages","apps sem registro de uso":"apps with no use recorded"}[b]||b)+" · "+c],
 [/^(.+?)\s+usa\s+(\d+)\s+dependências abaixo$/,(m,a,b)=>a+" uses "+b+" dependencies below"],
 [/^Instalado em (.+)$/,(m,a)=>"Installed on "+a],
 [/^Opcional de (.+)$/,(m,a)=>"Optional for "+a],
 [/^Removendo (\d+) pacotes? · cerca de (.+)$/,(m,a,b)=>"Removing "+a+" package(s) · about "+b],
 [/^e mais (\d+) pacotes…$/,(m,a)=>"and "+a+" more packages…"],
 [/^Não foi possível estimar o uso: (.+)$/,(m,a)=>"Could not estimate usage: "+a],
 [/^Filtros \((\d+)\)$/,(m,a)=>"Filters ("+a+")"]
);
I18N_RE.push([/^Fechar o (.+) e continuar$/,(m,a)=>"Close "+a+" and continue"],[/^Forçar fechamento de (.+) e continuar$/,(m,a)=>"Force close "+a+" and continue"],[/^Fechando o (.+)…$/,(m,a)=>"Closing "+a+"…"]);

const I18N_ES={
"Visão geral":"Resumen","Aplicativos instalados":"Aplicaciones instaladas","Verificação profunda":"Análisis profundo","Lixeira":"Papelera","Integridade do disco":"Salud del disco","Aparência":"Apariencia","Configurações":"Configuración","Espaço":"Espacio","Análise":"Análisis","Sistema":"Sistema","Automático":"Automático","Claro":"Claro","Escuro":"Oscuro","Tema":"Tema","Idioma":"Idioma",
"Espaço e limpeza dos discos":"Espacio y limpieza de discos","Pacotes, Flatpaks e manuais":"Paquetes, Flatpaks y manuales","Grandes, duplicados e lixo":"Grandes, duplicados y basura","Restaurar ou esvaziar":"Restaurar o vaciar","Estado e saúde do disco":"Estado y salud del disco","Recolher menu (só ícones)":"Contraer menú (solo iconos)","Mostrar menu completo":"Mostrar menú completo","Recolher menu, mostrar só ícones":"Contraer menú, mostrar solo iconos",
"Automático acompanha a aparência do sistema. A escolha vale para esta janela e para a próxima abertura.":"Automático sigue la apariencia del sistema. La elección vale para esta ventana y la próxima apertura.",
"Português é o padrão. English e Español traduzem a interface na hora e a escolha fica salva para a próxima abertura.":"Portugués es el predeterminado. English y Español traducen la interfaz al instante y la elección queda guardada para la próxima apertura.",
"Aplicativos":"Aplicaciones","Considerar aplicativo sem uso após":"Considerar una aplicación sin uso después de","Define o filtro “Não usado há N dias” na aba Aplicativos.":"Define el filtro «Sin uso hace N días» en la pestaña Aplicaciones.",
"O último uso é estimado a partir de processos em execução, atalhos, histórico do terminal e arquivos na pasta pessoal. Dependências herdam o uso dos aplicativos que precisam delas.":"El último uso se estima desde procesos en ejecución, accesos directos, historial de la terminal y archivos de tu carpeta personal. Las dependencias heredan el uso de las aplicaciones que las necesitan.",
"Proteções pessoais":"Protecciones personales","Pacotes protegidos (um por linha ou separados por vírgula)":"Paquetes protegidos (uno por línea o separados por comas)","Pacotes listados aqui não podem ser removidos nem como dependência de outro pacote.":"Los paquetes listados aquí no pueden eliminarse, ni siquiera como dependencia de otro paquete.",
"Pastas ignoradas na verificação profunda (uma por linha)":"Carpetas ignoradas en el análisis profundo (una por línea)","Essas pastas não entram na varredura nem nas sugestões de limpeza. Caminhos relativos ou de sistema são ignorados.":"Estas carpetas quedan fuera del análisis y de las sugerencias de limpieza. Las rutas relativas o del sistema se ignoran.",
"Dados":"Datos","Configurações e históricos":"Configuración e historial","Abrir pasta":"Abrir carpeta","Armazenados em":"Guardados en","(somente seu usuário). Remover essa pasta restaura o padrão.":"(solo tu usuario). Eliminar esta carpeta restaura los valores predeterminados.",
"Salvar configurações":"Guardar configuración","Configurações salvas.":"Configuración guardada.","Desinstalar":"Desinstalar","Desinstalar Linux Clean Space":"Desinstalar Linux Clean Space","Desinstalar…":"Desinstalar…","Remove atalho, programa instalado e dados do aplicativo. Nenhum arquivo pessoal é apagado.":"Elimina el acceso directo, el programa instalado y los datos de la aplicación. No se borra ningún archivo personal.",
"Sobre":"Acerca de","Espaço, limpeza e saúde do disco — em português, para Linux.":"Espacio, limpieza y salud del disco, para Linux.","Criado por":"Creado por","com o uso de":"con","inteligência artificial":"inteligencia artificial","no desenvolvimento.":"en el desarrollo.","Brasil":"Brasil",
"Visão do espaço":"Vista del espacio","Pastas, categorias e gráficos para saber onde o disco está sendo usado.":"Carpetas, categorías y gráficos para saber dónde se usa el disco.","Limpeza segura":"Limpieza segura","Caches, temporários e lixeira, sempre com confirmação.":"Cachés, temporales y papelera, siempre con confirmación.","Arquivos grandes, antigos, duplicados e lixo provável.":"Archivos grandes, antiguos, duplicados y posible basura.","Saúde do disco":"Salud del disco","SMART e teste de superfície do HD/SSD.":"SMART y prueba de superficie del HDD/SSD.","Tamanhos, uso recente e desinstalação em um só lugar.":"Tamaños, uso reciente y desinstalación en un solo lugar.","Privacidade":"Privacidad","Tudo roda no seu PC. Nada é enviado para fora.":"Todo funciona en tu PC. Nada se envía fuera.",
"Gratuito, para usar e modificar.":"Gratuito, para usar y modificar.","Termos de uso":"Términos de uso","Dados do app:":"Datos de la app:","Histórico de limpezas mantido por 30 dias.":"Historial de limpiezas conservado por 30 días.",
"Cancelar":"Cancelar","Fechar":"Cerrar","Salvar":"Guardar","Remover":"Eliminar","Limpar agora":"Limpiar ahora","Desmarcar":"Desmarcar","Selecionar tudo":"Seleccionar todo","Ver detalhes":"Ver detalles","Ocultar detalhes":"Ocultar detalles","Mais opções":"Más opciones","Atualizar":"Actualizar","Voltar":"Volver","Continuar":"Continuar","Confirmar":"Confirmar","Sim":"Sí","Não":"No","Todos":"Todos","Nenhum":"Ninguno","Outros":"Otros","Total":"Total","Livre":"Libre","Usado":"Usado","Tamanho":"Tamaño","Nome":"Nombre","Data":"Fecha","Versão":"Versión","Origem":"Origen","Estado":"Estado","Buscar":"Buscar","Filtros":"Filtros","Limpar filtros":"Limpiar filtros","Ordenar":"Ordenar","Maior tamanho":"Mayor tamaño","Menor tamanho":"Menor tamaño","Mais recente":"Más reciente","Simples":"Simple","Avançado":"Avanzado","Modo simulação":"Modo simulación","modo simulação":"modo simulación",
"Dependências":"Dependencias","Pacotes":"Paquetes","Aplicativo":"Aplicación","Dependência":"Dependencia","Protegido":"Protegido","Necessário":"Necesario","Requerido":"Requerido","Órfão":"Huérfano","Órfãos":"Huérfanos","Opcional":"Opcional","Usuário":"Usuario","Instalado por você":"Instalado por ti","Sem uso direto registrado":"Sin uso directo registrado","Sem registro de uso":"Sin registro de uso","Uso desconhecido":"Uso desconocido","Nunca usado":"Nunca usado","Último uso":"Último uso","Último sinal":"Última señal","apps sem registro de uso":"apps sin registro de uso","dependências órfãs":"dependencias huérfanas","pacotes opcionais sem uso":"paquetes opcionales sin uso","Ver órfãos":"Ver huérfanos","Ver opcionais":"Ver opcionales",
"Buscar aplicativo ou pacote…":"Buscar aplicación o paquete…","Buscar ou filtrar: tamanho:>100mb origem:sistema":"Buscar o filtrar: tamaño:>100mb origen:sistema","Nenhum item encontrado.":"No se encontraron elementos.","Carregando…":"Cargando…","Carregando aplicativos…":"Cargando aplicaciones…","Atualizando aplicativos e uso...":"Actualizando aplicaciones y uso...","Desinstalar aplicativo":"Desinstalar aplicación","Proteger":"Proteger","Desproteger":"Desproteger","Consultar na internet":"Consultar en internet","Abrir no navegador":"Abrir en el navegador",
"Verificando dependências…":"Verificando dependencias…","Conferindo o que sai junto, o que é compartilhado e o que deve ficar.":"Comprobando qué sale junto, qué se comparte y qué debe quedarse.","espaço liberado na opção escolhida":"espacio liberado con la opción elegida","pacote sai":"paquete sale","pacotes saem":"paquetes salen","dependências ficam no sistema":"dependencias se quedan en el sistema",
"App + dependências exclusivas":"App + dependencias exclusivas","Só o aplicativo":"Solo la aplicación","Recomendado":"Recomendado","Sai junto":"Sale junto","Fica no sistema":"Se queda en el sistema","dependências compartilhadas":"dependencias compartidas","Nenhuma dependência exclusiva.":"Ninguna dependencia exclusiva.","Nenhuma dependência compartilhada.":"Ninguna dependencia compartida.","Nada sai junto.":"Nada sale junto.","Só este aplicativo usa":"Solo esta aplicación lo usa","Componente do sistema":"Componente del sistema","Compartilhado com o sistema":"Compartido con el sistema","Está na sua lista de proteção":"Está en tu lista de protección",
"Desinstalando…":"Desinstalando…","Não foi possível continuar":"No se pudo continuar","Quem precisa dele:":"Quién lo necesita:","Se quiser mesmo remover, desinstale esses primeiro. Se não sabe o que são, é melhor deixar como está.":"Si realmente quieres eliminarlo, desinstala esos primero. Si no sabes qué son, mejor déjalo como está.",
"Seguro":"Seguro","Revisar":"Revisar","Seguro de limpar":"Seguro de limpiar","Confira antes":"Revisa antes","Arquivos recriáveis pelo sistema. Remoção segura.":"Archivos que el sistema puede recrear. Eliminación segura.","Pode afetar algo que você usa. Revise os detalhes antes de limpar.":"Puede afectar algo que usas. Revisa los detalles antes de limpiar.","pede senha":"pide contraseña","limpando...":"limpiando...","✓ limpo":"✓ limpio",
"Aplicativos e sistema":"Aplicaciones y sistema","Temporários e cache":"Temporales y caché","Suas pastas":"Tus carpetas","Bolhas":"Burbujas","Mosaico":"Mosaico","O pinguim pega, amassa e joga cada bloco marcado na lixeira.":"El pingüino agarra, arruga y tira cada bloque marcado a la papelera.","Lixeira vazia":"Papelera vacía","limpos nesta sessão":"limpiados en esta sesión","na lixeira":"en la papelera","item":"elemento","itens":"elementos","Toque num bloco para marcar. Quanto maior o bloco, mais espaço ele ocupa.":"Toca un bloque para marcarlo. Cuanto más grande, más espacio ocupa.","Lista":"Lista","ver dentro ›":"ver dentro ›","abrir":"abrir","para liberar":"para liberar","escolhida":"elegida","escolhidas":"elegidas",
"Caches de aplicativos":"Cachés de aplicaciones","Cache do navegador":"Caché del navegador","Miniaturas":"Miniaturas","Arquivos temporários":"Archivos temporales","Lixeira do sistema":"Papelera del sistema","Logs do sistema (journal)":"Registros del sistema (journal)","Pacotes antigos do pacman":"Paquetes antiguos de pacman","Flatpak sem uso":"Flatpak sin uso","Runtimes Flatpak sem uso":"Runtimes Flatpak sin uso",
"Arquivos grandes":"Archivos grandes","Arquivos antigos":"Archivos antiguos","Duplicados":"Duplicados","Lixo provável":"Posible basura","Pastas maiores":"Carpetas más grandes","Tipos de arquivo":"Tipos de archivo","Verificação básica":"Verificación básica","Verificação completa":"Verificación completa","Iniciar verificação":"Iniciar verificación","Parar":"Detener","Resultado":"Resultado","Última verificação":"Última verificación","Sem problemas":"Sin problemas","Falhas de leitura":"Fallos de lectura","Blocos lentos":"Bloques lentos","Temperatura":"Temperatura","Horas ligado":"Horas encendido","Saúde":"Salud","Modelo":"Modelo","Tipo":"Tipo","Disco":"Disco","Partição":"Partición",
"Restaurar":"Restaurar","Esvaziar lixeira":"Vaciar papelera","Itens na lixeira":"Elementos en la papelera","Mover para lixeira":"Mover a la papelera","Excluir definitivamente":"Eliminar definitivamente","Atenção:":"Atención:","Atenção":"Atención","Confira:":"Revisa:","Dica:":"Consejo:","Erro":"Error","Pronto":"Listo","Concluído":"Completado","Em andamento":"En curso","Aguardando":"Esperando",
"Lendo os aplicativos instalados...":"Leyendo las aplicaciones instaladas...","Categorias":"Categorías","órfão":"huérfano","órfãos":"huérfanos","opcional":"opcional","opcionais":"opcionales",
"Nenhum pacote exige estes itens. Confira a lista antes de remover.":"Ningún paquete requiere estos elementos. Revisa la lista antes de eliminar.","Nenhum pacote exige. Confira antes.":"Ningún paquete los requiere. Revisa antes.",
"Ver":"Ver","Tudo":"Todo","Revisar e remover":"Revisar y eliminar","Recursos extras opcionais de outros pacotes.":"Funciones extra opcionales de otros paquetes.","Recurso extra opcional.":"Función extra opcional.",
"Sem sinal de abertura recente; não prova que sejam inúteis.":"Sin señal de apertura reciente; no prueba que sean inútiles.","Não prova que sejam inúteis.":"No prueba que sean inútiles.","Filtrar":"Filtrar",
"Auditoria precisa de revisão":"La auditoría necesita revisión","Varredura cruzada concluída · tudo em ordem":"Comprobación cruzada completa · todo en orden","Mostrar tudo":"Mostrar todo","Ver quais":"Ver cuáles",
"Em uso agora":"En uso ahora","Não usado há":"Sin uso hace","Dias sem uso":"Días sin uso","Filtrar por origem":"Filtrar por origen","Protegidos":"Protegidos","Filtrar por tipo":"Filtrar por tipo","Apps":"Apps","Runtimes":"Runtimes",
"Buscar aplicativo ou pacote":"Buscar aplicación o paquete","Pesquisar aplicativos":"Buscar aplicaciones","Ordenar por":"Ordenar por","Nome (A–Z)":"Nombre (A–Z)","Mais recentes":"Más recientes","Mais tempo sem uso":"Más tiempo sin uso",
"Reler pacotes e uso":"Volver a leer paquetes y uso","Uso":"Uso","Filtrar por uso":"Filtrar por uso","calculando uso...":"calculando uso...","Calculando uso...":"Calculando uso...",
"Nenhum aplicativo encontrado com estes filtros.":"No se encontraron aplicaciones con estos filtros.","Pacote":"Paquete","Estado · Tamanho":"Estado · Tamaño","Componente do sistema operacional":"Componente del sistema operativo",
"Nenhum aplicativo instalado usa este pacote.":"Ninguna aplicación instalada usa este paquete.","Há uma versão mais nova instalada.":"Hay una versión más nueva instalada.","Versão antiga":"Versión antigua","Usado por:":"Usado por:","Em execução":"En ejecución","Dados pessoais:":"Datos personales:",
"Pesquisar na web":"Buscar en la web","Proteger pacote":"Proteger paquete","Mostrar mais 100":"Mostrar 100 más","item":"elemento","itens":"elementos","exibidos":"mostrados","protegidos/necessários":"protegidos/necesarios",
"Espaço livre":"Espacio libre","Disponível":"Disponible","O que você quer limpar?":"¿Qué quieres limpiar?","Marque só os apps que quiser limpar:":"Marca solo las apps que quieras limpiar:",
"Toque numa bolha para marcar. Quanto maior a bolha, mais espaço ela ocupa.":"Toca una burbuja para marcarla. Cuanto más grande, más espacio ocupa.","Só você decide (toque abre a pasta)":"Tú decides (tocar abre la carpeta)",
"Procurando o que dá para limpar…":"Buscando qué se puede limpiar…","Não há nada para apagar agora.":"No hay nada que borrar ahora.","Você vai liberar":"Vas a liberar","Histórico de limpezas":"Historial de limpiezas",
"Quando você limpar algo, o registro aparece aqui.":"Cuando limpies algo, el registro aparecerá aquí.","neste mês":"este mes","Pular para o conteúdo":"Saltar al contenido",
"A lixeira está vazia.":"La papelera está vacía.","Dá para restaurar ou esvaziar de vez":"Puedes restaurar o vaciarla del todo","Não há como desfazer. Se quiser recuperar algo, use “Restaurar” antes.":"No se puede deshacer. Para recuperar algo, usa «Restaurar» antes.",
"Local de verificação":"Lugar del análisis","Nova verificação":"Nuevo análisis","Procurar também arquivos duplicados":"Buscar también archivos duplicados","Selecionar cópias extras":"Seleccionar copias extra","Simular (não apaga)":"Simular (no borra)",
"Nenhum lixo provável encontrado.":"No se encontró posible basura.","grupos de cópias idênticas · cerca de":"grupos de copias idénticas · cerca de","O que será movido:":"Qué se moverá:","serão liberados.":"se liberarán.",
"Como usuário comum, algumas pastas do sistema podem não ser legíveis; os tamanhos são aproximados.":"Como usuario común, algunas carpetas del sistema pueden no leerse; los tamaños son aproximados.",
"Esta verificação é antiga e não incluiu busca por lixo. Inicie uma nova verificação para obter esses resultados.":"Este análisis es antiguo y no incluyó búsqueda de basura. Inicia uno nuevo para obtener esos resultados.",
"Esta verificação é anterior à lista por tipo. Inicie uma nova verificação para ver os arquivos de cada tipo.":"Este análisis es anterior a la lista por tipo. Inicia uno nuevo para ver los archivos de cada tipo.",
"Diagnóstico SMART":"Diagnóstico SMART","Teste rápido":"Prueba rápida","Iniciar verificação básica":"Iniciar verificación básica","Iniciar verificação profunda":"Iniciar verificación profunda","Ver último resultado":"Ver último resultado","Não testado":"No probado",
"Saudável":"Saludable","Crítico":"Crítico","Faça backup imediato":"Haz una copia de seguridad inmediata","Posição":"Posición","Lendo diagnóstico SMART do disco...":"Leyendo el diagnóstico SMART del disco...",
"Ainda não há resultado salvo para este disco. A primeira verificação fica guardada aqui automaticamente.":"Aún no hay resultado guardado para este disco. La primera verificación se guarda aquí automáticamente.",
"Ficam guardados por disco. Ao trocar de SSD/HD, não precisa repetir a verificação.":"Se guardan por disco. Al cambiar de SSD/HDD, no hace falta repetir la verificación.",
"Lê o diagnóstico SMART e testa uma amostra de cada região. Boa visão geral da saúde em cerca de 1 minuto.":"Lee el diagnóstico SMART y prueba una muestra de cada región. Buena vista de salud en cerca de 1 minuto.",
"Verificação cancelada.":"Verificación cancelada.","Verificação em andamento em":"Verificación en curso en","Cancelar operação":"Cancelar operación","Aguardando autorização e preparando...":"Esperando autorización y preparando...",
"Auxiliar privilegiado não instalado:":"Ayudante privilegiado no instalado:","não está instalado.":"no está instalado.","Escolha a partição:":"Elige la partición:","sem partição.":"sin partición.",
"Este disco não tem partições. Crie uma partição e tente novamente.":"Este disco no tiene particiones. Crea una partición e inténtalo de nuevo.",
"Isto APAGA todos os dados da partição escolhida.":"Esto BORRA todos los datos de la partición elegida.","Remoção definitiva:":"Eliminación definitiva:",
"Cuidado: isto pode afetar algo que você usa. Confira os itens antes.":"Cuidado: esto puede afectar algo que usas. Revisa los elementos antes.",
"Itens protegidos não podem ser movidos por aqui. Se forem seus, ajuste a permissão da pasta (":"Los elementos protegidos no pueden moverse desde aquí. Si son tuyos, ajusta el permiso de la carpeta (",
"Não foi possível desinstalar":"No se pudo desinstalar","Não foi possível esvaziar":"No se pudo vaciar","o programa deixará de funcionar. Confira a lista acima antes de continuar.":"el programa dejará de funcionar. Revisa la lista de arriba antes de continuar.",
"Recomendado: remover junto.":"Recomendado: eliminar junto.","O runtime deve ficar.":"El runtime debe quedarse.","Pacotes que serão removidos":"Paquetes que se eliminarán","Nenhum pacote exige estes itens.":"Ningún paquete requiere estos elementos.",
"Recursos extras que nenhum programa exige.":"Funciones extra que ningún programa requiere.","espaço liberado":"espacio liberado","pacotes que saem":"paquetes que salen","programas afetados":"programas afectados","Nada para remover.":"Nada que eliminar.",
"Suas configurações na pasta pessoal não são apagadas.":"Tu configuración en la carpeta personal no se borra.","O que remover":"Qué eliminar",
"para reinstalar depois. Suas configurações na pasta pessoal não são apagadas. Pode ser solicitada sua senha.":"para reinstalar después. Tu configuración en la carpeta personal no se borra. Puede pedirse tu contraseña.",
"Visão geral › Runtimes Flatpak sem uso":"Resumen › Runtimes Flatpak sin uso","Modo simulação ativo: nenhuma remoção real será feita.":"Modo simulación activo: no se hará ninguna eliminación real."
};
Object.assign(I18N_ES,{"Instalado manualmente":"Instalado manualmente","Só leitura":"Solo lectura","A remoção de aplicativos instalados manualmente ainda não é feita por aqui.":"Todavía no se pueden eliminar aquí las aplicaciones instaladas manualmente."});
Object.assign(I18N_ES,{"Instalados manualmente":"Instalados manualmente","Vai para a Lixeira":"Va a la papelera","AppImage sem atalho no menu.":"AppImage sin acceso en el menú."});
Object.assign(I18N_ES,{"O programa está aberto.":"El programa está abierto.","Ele precisa fechar antes de ir para a Lixeira. Salve o que estiver aberto nele; depois eu fecho e continuo daqui.":"Necesita cerrarse antes de ir a la papelera. Guarda lo que tengas abierto en él; luego lo cierro y sigo desde aquí.","Ele não fechou sozinho. Forçar o fechamento pode perder o que não foi salvo.":"No se cerró solo. Forzar el cierre puede perder lo que no se haya guardado.","em execução":"en ejecución","bandeja do sistema":"bandeja del sistema","segundo plano":"segundo plano","processo":"proceso"});
const I18N_RE_ES=[
 [/^(\d[\d.]*)\s+itens?\s+·\s+(.+?)\s+exibidos(?:\s+·\s+(.+?)\s+protegidos\/necessários)?$/,(m,a,b,c)=>a+" elementos · "+b+" mostrados"+(c?" · "+c+" protegidos/necesarios":"")],
 [/^(\d[\d.]*)\s+aplicativos$/,(m,a)=>a+" aplicaciones"],[/^(\d[\d.]*)\s+dependências$/,(m,a)=>a+" dependencias"],
 [/^Não usado há (\d+) dias$/,(m,a)=>"Sin uso hace "+a+" días"],[/^App relacionado sem uso há (\d+) dias$/,(m,a)=>"App relacionada sin uso hace "+a+" días"],
 [/^Usado por (\d+) apps?$/,(m,a)=>"Usado por "+a+" app"+(a==="1"?"":"s")],[/^Requerido por (\d+) pacote\(s\)$/,(m,a)=>"Requerido por "+a+" paquete(s)"],
 [/^Usado também por (.+)$/,(m,a)=>"Usado también por "+a],[/^Exigido também por (.+)$/,(m,a)=>"Exigido también por "+a],
 [/^Libera (.+)$/,(m,a)=>"Libera "+a],[/^Desinstalar · (.+)$/,(m,a)=>"Desinstalar · "+a],[/^Remover · (.+)$/,(m,a)=>"Eliminar · "+a],
 [/^(\d+) dias?$/,(m,a)=>a+(a==="1"?" día":" días")],[/^há (\d+) dias?$/,(m,a)=>"hace "+a+(a==="1"?" día":" días")],
 [/^Aparência: (.+) · clique para alternar$/,(m,a)=>"Apariencia: "+(I18N_ES[a]||a)+" · clic para cambiar"],
 [/^(\d[\d.]*)\s+(órfãos?|opcionais|pacotes órfãos|apps sem registro de uso)\s+·\s+(.+)$/,(m,a,b,c)=>a+" "+({"órfão":"huérfano","órfãos":"huérfanos","opcionais":"opcionales","pacotes órfãos":"paquetes huérfanos","apps sem registro de uso":"apps sin registro de uso"}[b]||b)+" · "+c],
 [/^(.+?)\s+usa\s+(\d+)\s+dependências abaixo$/,(m,a,b)=>a+" usa "+b+" dependencias abajo"],
 [/^Instalado em (.+)$/,(m,a)=>"Instalado el "+a],[/^Opcional de (.+)$/,(m,a)=>"Opcional de "+a],
 [/^Removendo (\d+) pacotes? · cerca de (.+)$/,(m,a,b)=>"Eliminando "+a+" paquete(s) · cerca de "+b],
 [/^e mais (\d+) pacotes…$/,(m,a)=>"y "+a+" paquetes más…"],
 [/^Não foi possível estimar o uso: (.+)$/,(m,a)=>"No se pudo estimar el uso: "+a],
 [/^Filtros \((\d+)\)$/,(m,a)=>"Filtros ("+a+")"]
];
I18N_RE_ES.push([/^Fechar o (.+) e continuar$/,(m,a)=>"Cerrar "+a+" y continuar"],[/^Forçar fechamento de (.+) e continuar$/,(m,a)=>"Forzar cierre de "+a+" y continuar"],[/^Fechando o (.+)…$/,(m,a)=>"Cerrando "+a+"…"]);

Object.assign(I18N,{
"Estado geral":"Overall status","Capacidade":"Capacity","em uso":"in use","Sistema (/)":"System (/)","Armazenamento":"Storage",
"Modo simulação (--dry-run)":"Simulation mode (--dry-run)","Nada será apagado ou alterado de verdade.":"Nothing will actually be deleted or changed.","nenhuma alteração real será feita.":"no real changes will be made.",
"Recorte: aplicativos principais (pacman + Flatpak + instalados manualmente). Os totais das abas são recortes do mesmo conjunto e não se somam.":"View: main applications (pacman + Flatpak + manually installed). Tab totals are views of the same set and do not add up.",
"Recorte: aplicativos e runtimes Flatpak. Runtimes compartilhados são listados uma vez.":"View: Flatpak apps and runtimes. Shared runtimes are listed once.",
"Recorte: bibliotecas e dependências do pacman (incluídas também na aba Pacotes).":"View: pacman libraries and dependencies (also included in Packages).",
"Recorte: todos os pacotes do pacman (aplicativos + dependências; não soma com a aba Aplicativos).":"View: all pacman packages (apps + dependencies; does not add to Apps).",
"Esvaziar tudo":"Empty all","Esvaziar selecionados":"Empty selected","Restaurar selecionados":"Restore selected","Buscar na lixeira...":"Search trash...","Ver caminho":"Show path","Ocultar caminho":"Hide path","Selecionar tudo":"Select all","Desmarcar tudo":"Clear selection","Desmarcar":"Clear",
"Ver categorias como:":"View categories as:","Abrir Aplicativos":"Open Apps","Abrir Flatpak":"Open Flatpak","Abrir Verificação profunda":"Open Deep Scan","Marcar o que é seguro":"Select what is safe",
"Arquivos pesados":"Heavy files","Arquivos mais leves":"Lighter files",
"Atualizar e salvar SMART":"Refresh and save SMART","Autoteste rápido (~2 min)":"Quick self-test (~2 min)","Diagnóstico completo (smartctl)":"Full diagnostics (smartctl)","Como ativar testes de superfície bloco a bloco (opcional)":"How to enable block-by-block surface tests (optional)","Zona de perigo — diagnóstico e isolamento de blocos defeituosos":"Danger zone — bad-block diagnostics and isolation","Abrir":"Open","item(ns)":"item(s)",
"Toque em look inside › para ver o que cada bolha guarda.":"Tap look inside › to see what each bubble holds.","Toque em ver dentro › para ver o que cada bolha guarda.":"Tap look inside › to see what each bubble holds.",
"Marcar o que é seguro":"Select what is safe","Recria sozinho":"Recreates itself","Veja antes de apagar":"Check before deleting",
"Pacotes órfãos":"Orphan packages","Downloads de programação (npm)":"Programming downloads (npm)","Gráficos da placa NVIDIA":"NVIDIA graphics cache","Gráficos de jogos (Steam)":"Game graphics (Steam)","Cache de pacotes (pacman)":"Package cache (pacman)","Temporários dos apps Flatpak":"Flatpak app temporary files","Dados temporários dos apps":"App temporary data","Arquivos temporários":"Temporary files","Miniaturas de imagens":"Image thumbnails","Área de trabalho":"Desktop","Documentos":"Documents","Downloads":"Downloads","Imagens":"Pictures","Músicas":"Music","Vídeos":"Videos","Pasta pessoal":"Home folder",
"os testes de superfície e o isolamento de blocos exigem o pacote nativo (.pkg.tar.zst ou .deb) com a policy do Polkit instalada no sistema. No AppImage ou executando direto do código-fonte, essas operações ficam desativadas por segurança.":"surface tests and bad-block isolation require the native package (.pkg.tar.zst or .deb) with the Polkit policy installed on the system. In the AppImage or running from source, these operations stay disabled for safety.",
"Lê o disco inteiro, bloco por bloco, identificando falhas e leituras lentas.":"Reads the whole disk, block by block, finding failures and slow reads.","Tempo estimado:":"Estimated time:",
"Somente leitura: nada é gravado ou apagado. Pode ser solicitada senha de administrador. O uso do computador pode ficar mais lento durante a verificação.":"Read-only: nothing is written or deleted. An administrator password may be requested. The computer may slow down during the check.",
"Resultados salvos deste disco":"Saved results for this disk","Ver resultado":"View result","Falhou":"Failed","Cancelada":"Cancelled","Concluída":"Completed","Básica":"Basic","Profunda":"Deep","resultado antigo":"old result",
"Aqui fica o que a limpeza e a verificação moveram para a lixeira. Restaurar devolve ao lugar de onde foi movido. Esvaziar é definitivo e libera o espaço de vez. A lixeira de outros discos também aparece aqui quando estiver montada.":"This is where cleanup and the deep scan put what they moved to the trash. Restore returns it to where it was moved from. Emptying is permanent and frees the space for good. Trash from other disks also appears here when mounted.",
"vai para a lixeira":"goes to the trash","apaga de vez":"deleted for good","lixeira · restaurável":"trash · restorable","Vai para a lixeira: dá para restaurar depois na aba Lixeira.":"Goes to the trash: you can restore it later in the Trash tab.","Apaga de vez, sem volta: não dá para restaurar.":"Deleted for good, no way back: it cannot be restored.","O que dá para restaurar vai para a aba Lixeira. O que é do sistema (pacotes, logs) apaga de vez — o bloco avisa.":"What can be restored goes to the Trash tab. System stuff (packages, logs) is deleted for good — the block tells you.","Vai para a lixeira:":"Goes to the trash:","dá para restaurar depois na aba Lixeira. O espaço só libera de vez ao esvaziar a lixeira.":"you can restore it later in the Trash tab. Space is only freed for good when you empty the trash.","Parte vai para a lixeira":"Part goes to the trash","(dá para restaurar na aba Lixeira) e":"(restorable in the Trash tab) and","parte apaga de vez":", part is deleted for good","sem volta. Cada item abaixo avisa.":"with no way back. Each item below tells you.","Remoção definitiva:":"Permanent removal:","estes itens apagam de vez, sem volta, e não vão para a Lixeira.":"these items are deleted for good, with no way back, and do not go to the Trash.","foi para a lixeira — dá para restaurar na aba Lixeira; o espaço libera de vez ao esvaziar":"went to the trash — you can restore it in the Trash tab; space is freed for good when you empty it",
"Analise o local escolhido para encontrar pastas grandes, arquivos antigos, tipos de arquivo, duplicados e lixo esquecido. Nada é apagado nesta etapa.":"Scan the chosen location to find large folders, old files, file types, duplicates and forgotten junk. Nothing is deleted at this step.",
"Minha pasta pessoal":"My home folder","(mais demorado)":"(takes longer)","Última verificação:":"Last scan:","hoje":"today","arquivos":"files","Estimativa desta vez:":"Estimate this time:","alguns segundos":"a few seconds","~alguns segundos":"~a few seconds",
"Atualizar SMART":"Refresh SMART","Mais opções ▾":"More options ▾","Mais detalhes técnicos ▾":"More technical details ▾","Ocultar detalhes técnicos ▴":"Hide technical details ▴","Ver histórico de autotestes":"View self-test history","Disco saudável — nenhum sinal de falha detectado.":"Healthy disk — no signs of failure detected.","Teste de superfície bloco a bloco":"Block-by-block surface test","Requer pacote nativo":"Requires native package","Como ativar ▾":"How to enable ▾","Teste de superfície":"Surface test","Iniciar verificação":"Start check","Básico (~1 min)":"Basic (~1 min)",
"Dispositivos":"Devices","Celular":"Phone","Celular (Android)":"Phone (Android)","Conectado via ADB":"Connected via ADB","USB ou Wi-Fi (ADB)":"USB or Wi-Fi (ADB)","Conectar celular Android":"Connect Android phone","Como conectar?":"How to connect?","Conectar Wi-Fi":"Connect Wi-Fi","Atualizar":"Refresh","Parear pela 1ª vez (Android 11+ com código de 6 dígitos)":"Pair for the first time (Android 11+ with 6-digit code)","Parear":"Pair","ADB não encontrado neste computador":"ADB not found on this computer","Verificar novamente":"Check again","Lixeira do celular":"Phone trash","Desconectar Wi-Fi":"Disconnect Wi-Fi","Bateria":"Battery","Carregando":"Charging","Descarregando":"Discharging","Completa":"Full","Limpeza rápida: Miniaturas da galeria":"Quick cleanup: Gallery thumbnails","Limpar miniaturas":"Clean thumbnails","Principais pastas do armazenamento interno":"Largest internal storage folders","Usuário":"User","Protegido":"Protected","Buscar aplicativo ou pacote...":"Search app or package...","Verificação profunda do celular":"Phone deep scan","Procurar duplicados":"Find duplicates","Pastas":"Folders","Arquivos grandes":"Large files","Duplicados":"Duplicates","Lixo provável":"Likely junk","Selecionar cópias extras (manter mais antiga)":"Select extra copies (keep oldest)","Selecionar cópias extras (manter mais recente)":"Select extra copies (keep newest)","Mover para lixeira":"Move to trash","A lixeira do celular está vazia.":"Phone trash is empty.","Como conectar seu celular Android":"How to connect your Android phone","Ativado":"Enabled","Desativado":"Disabled",
"Opções prontas ▾":"Quick options ▾","Ocultar opções prontas ▴":"Hide quick options ▴","Registro histórico (somente leitura)":"Historical record (read-only)","Celular bloqueado:":"Phone locked:","Celulares detectados automaticamente na rede Wi-Fi (mDNS):":"Phones automatically discovered on Wi-Fi (mDNS):",
"Simular":"Simulate","Exportar relatório":"Export report","Histórico e auditoria":"History & audit","Histórico e auditoria local":"Local history & audit","Exportar auditoria (.md)":"Export audit (.md)","Desfazer lote":"Undo batch","Segundo plano, análises e atualizações":"Background, analysis & updates","Análises automáticas em segundo plano":"Automatic background analysis","Notificações do sistema":"System notifications","Iniciar minimizado com o sistema":"Start minimized with system","Analisar agora":"Analyze now","Guia de boas-vindas":"Welcome guide","Bem-vindo ao Linux Clean Space":"Welcome to Linux Clean Space","Entendi, começar":"Got it, get started","Recomendações da análise em segundo plano":"Background analysis recommendations","Dispensar":"Dismiss","Revisar":"Review"
});
Object.assign(I18N_ES,{
"Estado geral":"Estado general","Capacidade":"Capacidad","em uso":"en uso","Sistema (/)":"Sistema (/)","Armazenamento":"Almacenamiento",
"Modo simulação (--dry-run)":"Modo simulación (--dry-run)","Nada será apagado ou alterado de verdade.":"No se borrará ni cambiará nada de verdad.","nenhuma alteração real será feita.":"no se realizará ningún cambio real.",
"Recorte: aplicativos principais (pacman + Flatpak + instalados manualmente). Os totais das abas são recortes do mesmo conjunto e não se somam.":"Vista: aplicaciones principales (pacman + Flatpak + instaladas manualmente). Los totales de las pestañas son vistas del mismo conjunto y no se suman.",
"Recorte: aplicativos e runtimes Flatpak. Runtimes compartilhados são listados uma vez.":"Vista: aplicaciones y runtimes Flatpak. Los runtimes compartidos se listan una vez.",
"Recorte: bibliotecas e dependências do pacman (incluídas também na aba Pacotes).":"Vista: bibliotecas y dependencias de pacman (incluidas también en Paquetes).",
"Recorte: todos os pacotes do pacman (aplicativos + dependências; não soma com a aba Aplicativos).":"Vista: todos los paquetes de pacman (aplicaciones + dependencias; no se suma con Aplicaciones).",
"Esvaziar tudo":"Vaciar todo","Esvaziar selecionados":"Vaciar seleccionados","Restaurar selecionados":"Restaurar seleccionados","Buscar na lixeira...":"Buscar en la papelera...","Ver caminho":"Ver ruta","Ocultar caminho":"Ocultar ruta","Selecionar tudo":"Seleccionar todo","Desmarcar tudo":"Desmarcar todo","Desmarcar":"Desmarcar",
"Ver categorias como:":"Ver categorías como:","Abrir Aplicativos":"Abrir Aplicaciones","Abrir Flatpak":"Abrir Flatpak","Abrir Verificação profunda":"Abrir Análisis profundo","Marcar o que é seguro":"Marcar lo seguro",
"Arquivos pesados":"Archivos pesados","Arquivos mais leves":"Archivos más ligeros",
"Atualizar SMART":"Actualizar SMART","Mais opções ▾":"Más opciones ▾","Mais detalhes técnicos ▾":"Más detalles técnicos ▾","Ocultar detalhes técnicos ▴":"Ocultar detalles técnicos ▴","Ver histórico de autotestes":"Ver historial de autopruebas","Disco saudável — nenhum sinal de falha detectado.":"Disco saludable — sin señales de fallo detectadas.","Teste de superfície bloco a bloco":"Prueba de superficie bloque a bloque","Requer pacote nativo":"Requiere paquete nativo","Como ativar ▾":"Cómo activar ▾","Teste de superfície":"Prueba de superficie","Iniciar verificação":"Iniciar verificación","Básico (~1 min)":"Básico (~1 min)",
"Dispositivos":"Dispositivos","Celular":"Teléfono","Celular (Android)":"Teléfono (Android)","Conectado via ADB":"Conectado por ADB","USB ou Wi-Fi (ADB)":"USB o Wi-Fi (ADB)","Conectar celular Android":"Conectar teléfono Android","Como conectar?":"¿Cómo conectar?","Conectar Wi-Fi":"Conectar Wi-Fi","Atualizar":"Actualizar","Parear pela 1ª vez (Android 11+ com código de 6 dígitos)":"Emparejar por primera vez (Android 11+ con código de 6 dígitos)","Parear":"Emparejar","ADB não encontrado neste computador":"ADB no encontrado en este equipo","Verificar novamente":"Comprobar de nuevo","Lixeira do celular":"Papelera del teléfono","Desconectar Wi-Fi":"Desconectar Wi-Fi","Bateria":"Batería","Carregando":"Cargando","Descarregando":"Descargando","Completa":"Completa","Limpeza rápida: Miniaturas da galeria":"Limpieza rápida: Miniaturas de la galería","Limpar miniaturas":"Limpiar miniaturas","Principais pastas do armazenamento interno":"Carpetas principales del almacenamiento interno","Usuário":"Usuario","Protegido":"Protegido","Buscar aplicativo ou pacote...":"Buscar aplicación o paquete...","Verificação profunda do celular":"Análisis profundo del teléfono","Procurar duplicados":"Buscar duplicados","Pastas":"Carpetas","Arquivos grandes":"Archivos grandes","Duplicados":"Duplicados","Lixo provável":"Basura probable","Selecionar cópias extras (manter mais antiga)":"Seleccionar copias extra (mantener más antigua)","Selecionar cópias extras (manter mais recente)":"Seleccionar copias extra (mantener más reciente)","Mover para lixeira":"Mover a la papelera","A lixeira do celular está vazia.":"La papelera del teléfono está vacía.","Como conectar seu celular Android":"Cómo conectar tu teléfono Android","Ativado":"Activado","Desativado":"Desactivado",
"Opções prontas ▾":"Opciones rápidas ▾","Ocultar opções prontas ▴":"Ocultar opciones rápidas ▴","Registro histórico (somente leitura)":"Registro histórico (solo lectura)","Celular bloqueado:":"Teléfono bloqueado:","Celulares detectados automaticamente na rede Wi-Fi (mDNS):":"Teléfonos detectados automáticamente en Wi-Fi (mDNS):",
"Simular":"Simular","Exportar relatório":"Exportar informe","Histórico e auditoria":"Historial y auditoría","Histórico e auditoria local":"Historial y auditoría local","Exportar auditoria (.md)":"Exportar auditoría (.md)","Desfazer lote":"Deshacer lote","Segundo plano, análises e atualizações":"Segundo plano, análisis y actualizaciones","Análises automáticas em segundo plano":"Análisis automáticos en segundo plano","Notificações do sistema":"Notificaciones del sistema","Iniciar minimizado com o sistema":"Iniciar minimizado con el sistema","Analisar agora":"Analizar ahora","Guia de boas-vindas":"Guía de bienvenida","Bem-vindo ao Linux Clean Space":"Bienvenido a Linux Clean Space","Entendi, começar":"Entendido, empezar","Recomendações da análise em segundo plano":"Recomendaciones del análisis en segundo plano","Dispensar":"Descartar","Revisar":"Revisar",
"Atualizar e salvar SMART":"Actualizar y guardar SMART","Autoteste rápido (~2 min)":"Autoprueba rápida (~2 min)","Diagnóstico completo (smartctl)":"Diagnóstico completo (smartctl)","Como ativar testes de superfície bloco a bloco (opcional)":"Cómo activar pruebas de superficie bloque a bloque (opcional)","Zona de perigo — diagnóstico e isolamento de blocos defeituosos":"Zona de peligro — diagnóstico y aislamiento de bloques defectuosos","Abrir":"Abrir","item(ns)":"elemento(s)",
"Toque em ver dentro › para ver o que cada bolha guarda.":"Toca ver dentro › para ver qué guarda cada burbuja.",
"Marcar o que é seguro":"Marcar lo seguro","Recria sozinho":"Se recrea solo","Veja antes de apagar":"Revisa antes de borrar",
"Pacotes órfãos":"Paquetes huérfanos","Downloads de programação (npm)":"Descargas de programación (npm)","Gráficos da placa NVIDIA":"Gráficos de la tarjeta NVIDIA","Gráficos de jogos (Steam)":"Gráficos de juegos (Steam)","Cache de pacotes (pacman)":"Caché de paquetes (pacman)","Temporários dos apps Flatpak":"Temporales de apps Flatpak","Dados temporários dos apps":"Datos temporales de las apps","Miniaturas de imagens":"Miniaturas de imágenes","Área de trabalho":"Escritorio","Documentos":"Documentos","Imagens":"Imágenes","Músicas":"Música","Vídeos":"Videos","Pasta pessoal":"Carpeta personal",
"os testes de superfície e o isolamento de blocos exigem o pacote nativo (.pkg.tar.zst ou .deb) com a policy do Polkit instalada no sistema. No AppImage ou executando direto do código-fonte, essas operações ficam desativadas por segurança.":"las pruebas de superficie y el aislamiento de bloques exigen el paquete nativo (.pkg.tar.zst o .deb) con la policy de Polkit instalada en el sistema. En el AppImage o ejecutando desde el código fuente, estas operaciones quedan desactivadas por seguridad.",
"Lê o disco inteiro, bloco por bloco, identificando falhas e leituras lentas.":"Lee todo el disco, bloque por bloque, identificando fallos y lecturas lentas.","Tempo estimado:":"Tiempo estimado:",
"Somente leitura: nada é gravado ou apagado. Pode ser solicitada senha de administrador. O uso do computador pode ficar mais lento durante a verificação.":"Solo lectura: nada se escribe ni se borra. Puede pedirse contraseña de administrador. El ordenador puede ir más lento durante la verificación.",
"Resultados salvos deste disco":"Resultados guardados de este disco","Ver resultado":"Ver resultado","Falhou":"Falló","Cancelada":"Cancelada","Concluída":"Completada","Básica":"Básica","Profunda":"Profunda","resultado antigo":"resultado antiguo",
"Aqui fica o que a limpeza e a verificação moveram para a lixeira. Restaurar devolve ao lugar de onde foi movido. Esvaziar é definitivo e libera o espaço de vez. A lixeira de outros discos também aparece aqui quando estiver montada.":"Aquí queda lo que la limpieza y la verificación movieron a la papelera. Restaurar lo devuelve al lugar de donde se movió. Vaciar es definitivo y libera el espacio del todo. La papelera de otros discos también aparece aquí cuando está montada.",
"vai para a lixeira":"va a la papelera","apaga de vez":"se borra del todo","lixeira · restaurável":"papelera · restaurable","Vai para a lixeira: dá para restaurar depois na aba Lixeira.":"Va a la papelera: puedes restaurarlo después en la pestaña Papelera.","Apaga de vez, sem volta: não dá para restaurar.":"Se borra del todo, sin vuelta: no se puede restaurar.","O que dá para restaurar vai para a aba Lixeira. O que é do sistema (pacotes, logs) apaga de vez — o bloco avisa.":"Lo que se puede restaurar va a la pestaña Papelera. Lo del sistema (paquetes, registros) se borra del todo — el bloque avisa.","Vai para a lixeira:":"Va a la papelera:","dá para restaurar depois na aba Lixeira. O espaço só libera de vez ao esvaziar a lixeira.":"puedes restaurarlo después en la pestaña Papelera. El espacio solo se libera del todo al vaciar la papelera.","Parte vai para a lixeira":"Parte va a la papelera","(dá para restaurar na aba Lixeira) e":"(restaurable en la pestaña Papelera) y","parte apaga de vez":", parte se borra del todo","sem volta. Cada item abaixo avisa.":"sin vuelta. Cada elemento de abajo avisa.","Remoção definitiva:":"Eliminación definitiva:","estes itens apagam de vez, sem volta, e não vão para a Lixeira.":"estos elementos se borran del todo, sin vuelta, y no van a la Papelera.","foi para a lixeira — dá para restaurar na aba Lixeira; o espaço libera de vez ao esvaziar":"fue a la papelera — puedes restaurarlo en la pestaña Papelera; el espacio se libera del todo al vaciarla",
"Analise o local escolhido para encontrar pastas grandes, arquivos antigos, tipos de arquivo, duplicados e lixo esquecido. Nada é apagado nesta etapa.":"Analiza el lugar elegido para encontrar carpetas grandes, archivos antiguos, tipos de archivo, duplicados y basura olvidada. Nada se borra en este paso.",
"Minha pasta pessoal":"Mi carpeta personal","(mais demorado)":"(tarda más)","Última verificação:":"Último análisis:","hoje":"hoy","arquivos":"archivos","Estimativa desta vez:":"Estimación esta vez:","alguns segundos":"unos segundos","~alguns segundos":"~unos segundos"
});
Object.assign(I18N,{"aplicativos":"apps","no total":"in total","Sistema/deps/runtimes":"System/deps/runtimes","Aplicativos principais (pacman + Flatpak + instalados manualmente). Os totais das abas são recortes do mesmo conjunto e não se somam.":"Main applications (pacman + Flatpak + manually installed). Tab totals are views of the same set and do not add up.","Aplicativos e runtimes Flatpak. Runtimes compartilhados são listados uma vez.":"Flatpak apps and runtimes. Shared runtimes are listed once.","Bibliotecas e dependências do pacman (incluídas também na aba Pacotes).":"pacman libraries and dependencies (also included in Packages).","Todos os pacotes do pacman (aplicativos + dependências; não soma com a aba Aplicativos).":"All pacman packages (apps + dependencies; does not add to Apps)."});
Object.assign(I18N_ES,{"aplicativos":"aplicaciones","no total":"en total","Sistema/deps/runtimes":"Sistema/deps/runtimes","Aplicativos principais (pacman + Flatpak + instalados manualmente). Os totais das abas são recortes do mesmo conjunto e não se somam.":"Aplicaciones principales (pacman + Flatpak + instaladas manualmente). Los totales de las pestañas son vistas del mismo conjunto y no se suman.","Aplicativos e runtimes Flatpak. Runtimes compartilhados são listados uma vez.":"Aplicaciones y runtimes Flatpak. Los runtimes compartidos se listan una vez.","Bibliotecas e dependências do pacman (incluídas também na aba Pacotes).":"Bibliotecas y dependencias de pacman (incluidas también en Paquetes).","Todos os pacotes do pacman (aplicativos + dependências; não soma com a aba Aplicativos).":"Todos los paquetes de pacman (aplicaciones + dependencias; no se suma con Aplicaciones)."});
Object.assign(I18N,{"Buscar aplicativo...":"Search app...","sem uso":"unused","Manuais":"Manual","Agrupar por origem":"Group by origin","Nenhum aplicativo encontrado":"No apps found","Tente outro termo ou limpe os filtros para ver tudo de novo.":"Try another term or clear the filters to see everything again.","Filtros de texto na busca: tamanho:>100mb · origem:sistema · usado-por:nome · estado:orfao":"Text filters in search: tamanho:>100mb · origem:sistema · usado-por:name · estado:orfao","apps sem registro de uso. Não prova que sejam inúteis.":"apps with no use recorded. That does not prove they are useless."});
Object.assign(I18N_ES,{"Buscar aplicativo...":"Buscar aplicación...","sem uso":"sin uso","Manuais":"Manuales","Agrupar por origem":"Agrupar por origen","Nenhum aplicativo encontrado":"No se encontraron aplicaciones","Tente outro termo ou limpe os filtros para ver tudo de novo.":"Prueba otro término o limpia los filtros para ver todo de nuevo.","Filtros de texto na busca: tamanho:>100mb · origem:sistema · usado-por:nome · estado:orfao":"Filtros de texto en la búsqueda: tamanho:>100mb · origem:sistema · usado-por:nombre · estado:orfao","apps sem registro de uso. Não prova que sejam inúteis.":"apps sin registro de uso. No prueba que sean inútiles."});
I18N_RE.push(
 [/^✨ Marcar o que é seguro · (.+)$/,(m,a)=>"✨ Select what is safe · "+a],
 [/^Lixeira · (\d+) itens$/,(m,a)=>"Trash · "+a+" items"],
 [/^(.+?) · HD de (.+)$/,(m,a,b)=>a+" · HDD "+b],
 [/^durou (.+)$/,(m,a)=>"took "+a],
 [/^(\d+)% em uso$/,(m,a)=>a+"% in use"],
 [/^([\d.]+) arquivos\.$/,(m,a)=>a+" files."]
);
I18N_RE_ES.push(
 [/^✨ Marcar o que é seguro · (.+)$/,(m,a)=>"✨ Marcar lo seguro · "+a],
 [/^Lixeira · (\d+) itens$/,(m,a)=>"Papelera · "+a+" elementos"],
 [/^(.+?) · HD de (.+)$/,(m,a,b)=>a+" · HDD de "+b],
 [/^durou (.+)$/,(m,a)=>"duró "+a],
 [/^([\d.]+) arquivos\.$/,(m,a)=>a+" archivos."],
 [/^(\d+)% em uso$/,(m,a)=>a+"% en uso"]
);

Object.assign(I18N,{
 "Visão geral":"Overview","Detalhes do disco":"Disk details","Usado":"Used","Disponível":"Available","Saudável":"Healthy","Atenção":"Warning","Crítico":"Critical",
 "O que você quer limpar?":"What would you like to clean?",
 "Clique num cartão para marcar para limpeza ou em Ver dentro › para conferir os itens antes.":"Click a card to mark it for cleanup, or click Inspect › to review items first.",
 "Clique num cartão para marcar para limpeza ou em ":"Click a card to mark it for cleanup, or ",
 " para conferir os itens antes.":" to review items first.",
 "Você vai liberar":"You will free","Limpar agora":"Clean now","Limpando…":"Cleaning…","Tudo limpo por aqui":"All clean here","Não há arquivos temporários para apagar agora.":"There are no temporary files to delete right now.",
 "Recria sozinho":"Rebuilds itself","Revisar antes":"Review first","Pastas pessoais (só abrir)":"Personal folders (open only)","Somente leitura":"Read-only","Apaga de vez":"Permanent delete","Parcial":"Partial",
 "Ver dentro ›":"Inspect ›","Abrir pasta ›":"Open folder ›","Abrir pasta":"Open folder",
 "Aplicativos e sistema":"Apps & system","Temporários e cache":"Temporary & cache","Suas pastas":"Your folders","Outros":"Other",
 "Dados temporários dos apps":"App temporary data","Temporários dos apps Flatpak":"Flatpak app temp data","Downloads de programação (npm)":"Dev downloads (npm)","Gráficos da placa NVIDIA":"NVIDIA shader cache","Gráficos de jogos (Steam)":"Steam game shaders","Miniaturas de imagens":"Image thumbnails",
 "Mosaico":"Mosaic","Lista":"List","Simples":"Simple","Avançado":"Advanced","Filtros":"Filters","Atualizar":"Refresh","Desinstalar":"Uninstall","Remover":"Remove",
 "Necessário":"Required","Protegido":"Protected","Requerido":"Required","Órfão":"Orphan","Opcional":"Optional","Versão antiga":"Old version",
 "Ver detalhes":"View details","Ocultar detalhes":"Hide details","Pesquisar na web":"Search the web","Proteger pacote":"Protect package","Desproteger":"Unprotect",
 "Maior tamanho":"Largest first","Mais recentes":"Most recent","Mais tempo sem uso":"Least recently used","Nome (A–Z)":"Name (A–Z)",
 "A lixeira está vazia.":"Trash is empty.","Nenhum item encontrado na lixeira com este filtro.":"No trash items match this filter.",
 "Nada vem marcado por padrão. Selecione itens abaixo para restaurar ou esvaziar apenas os escolhidos, ou use “Esvaziar tudo” para limpar toda a lixeira de vez.":"Nothing is pre-selected. Pick items below to restore or empty only what you chose, or use “Empty all” to clear the entire trash permanently.",
 "Esvaziar toda a lixeira?":"Empty the entire trash?","Restaurar":"Restore","Cancelar":"Cancel","Fechar":"Close","Confirmar limpeza":"Confirm cleanup",
 "Integridade do disco":"Disk health","Temperatura":"Temperature","Tempo ligado":"Power-on time","Setores ruins":"Bad sectors","Setores defeituosos":"Bad sectors","Autoteste":"Self-test",
 "Autodiagnóstico (SMART)":"Self-diagnosis (SMART)","Aprovado":"Passed","REPROVADO":"FAILED","Último autoteste":"Last self-test","Interface":"Interface","Firmware":"Firmware",
 "TRIM (otimização SSD)":"TRIM (SSD optimization)","Suportado":"Supported","Não suportado":"Not supported","Cache de escrita":"Write cache","Ativo":"Enabled","Desativado":"Disabled",
 "Vezes que foi ligado":"Power cycles","Setores trocados por reservas":"Reallocated sectors","Setores pendentes":"Pending sectors","Setores sem conserto":"Uncorrectable sectors",
 "Erros no cabo/conexão (CRC)":"Cable/interface errors (CRC)","Erros de mídia (NVMe)":"Media errors (NVMe)","Vida útil restante":"Remaining life",
 "Saúde: Saudável":"Health: Healthy","Saúde: Atenção":"Health: Warning","Saúde: Risco de falha":"Health: Failure risk",
 "Atualizar histórico":"Refresh history","Ver histórico":"View history","Lendo...":"Reading...",
 "Teste de superfície (básico)":"Surface test (basic)","Teste de superfície (profundo)":"Surface test (deep)",
 "Testa leitura de amostras em cada região do disco em cerca de 1 minuto (somente leitura).":"Samples read speed across every disk region in about 1 minute (read-only).",
 "Lê o disco inteiro bloco por bloco para detectar falhas e áreas lentas.":"Reads the entire disk block by block to detect failures and slow areas.",
 "Iniciar verificação básica":"Start basic check","Iniciar verificação profunda":"Start deep check",
 "Resultados salvos deste disco":"Saved results for this disk","Ficam guardados por disco. Ao trocar de SSD/HD, os resultados anteriores são preservados.":"Stored per disk. Switching between SSDs/HDDs preserves previous results.",
 "Apagar cache":"Clear cache","Apagar cache de verificações?":"Clear check cache?","Ver resultado":"View result","Ver resultado ›":"View result ›","Voltar ao resumo":"Back to summary","Sem problemas":"No issues","Selecionar seguros":"Select safe","Desmarcar seguros":"Clear safe",
 "Verificação básica":"Basic check","Verificação profunda":"Deep check","Diagnóstico SMART":"SMART diagnostics",
 "Resultado da verificação básica":"Basic check result","Resultado da verificação profunda":"Deep check result","Resultado salvo · verificação básica":"Saved result · basic check","Resultado salvo · verificação profunda":"Saved result · deep check",
 "Todos os blocos testados foram lidos sem problemas.":"All tested blocks were read without errors.","A verificação básica testa amostras; para análise completa use a profunda.":"Basic check tests samples; use deep check for a full scan.",
 "Diagnóstico SMART e sensores verificados sem alertas.":"SMART diagnostics and sensors checked with no alerts.",
 "Ok":"OK","Lento":"Slow","Com falha":"Failed","Não testado":"Untested","Falhas":"Failures","Lentos":"Slow","Velocidade":"Speed","Posição":"Position","Decorrido":"Elapsed",
 "Leitura via UDisks2":"Read via UDisks2","Leitura via sysfs":"Read via sysfs","Leitura via smartctl":"Read via smartctl",
 "Configurações":"Settings","Idioma":"Language","Aplicativos":"Applications","Proteções pessoais":"Personal protections","Dados":"Data","Sobre":"About",
 "Português é o padrão. English e Español traduzem a interface na hora e a escolha fica salva para a próxima abertura.":"Portuguese is the default. English and Español translate the interface immediately and your choice is saved.",
 "Considerar aplicativo sem uso após":"Consider app unused after","Define o filtro “Não usado há N dias” na aba Aplicativos.":"Sets the “Unused for N days” filter in the Apps tab.",
 "Pacotes protegidos (um por linha ou separados por vírgula)":"Protected packages (one per line or comma-separated)","Pastas ignoradas na verificação profunda (uma por linha)":"Folders ignored in deep scan (one per line)",
 "Configurações e históricos":"Settings and history","Salvar configurações":"Save settings","Voltar ao padrão":"Reset to defaults","Desfazer":"Undo","Alterações não salvas":"Unsaved changes","Tudo salvo":"All saved",
 "✓ Configurações salvas e valendo agora.":"✓ Settings saved and active now.",
 "Desinstalar Linux Clean Space":"Uninstall Linux Clean Space","Desinstalar…":"Uninstall…",
 "Limpeza rápida do sistema":"Quick system cleanup","Remove só o que é seguro e recriável do sistema, sempre com confirmação. Cache de aplicativo/perfil não entra aqui.":"Removes only regenerable system caches and temporary files, always asking for confirmation first.",
 "Apagar cache do sistema":"Clear system cache","Apagar temporários do sistema":"Clear system temp files","Apagar cache e temporários":"Clear cache & temp files",
 "Apagar cache do sistema?":"Clear system cache?","Apagar temporários do sistema?":"Clear system temporary files?","Apagar cache e temporários do sistema?":"Clear system cache and temporary files?",
 "Só categorias seguras entram aqui (cache de aplicativo e perfil ficam de fora). Confira a lista: parte pode ir para a lixeira e parte apaga de vez.":"Only regenerable files from these categories will be cleaned. No personal documents are deleted.",
 "Limpando...":"Cleaning...","Limpeza concluída":"Cleanup complete","Simulação concluída":"Simulation complete",
 "Segundo plano e atualizações":"Background & updates","Manter ativo em segundo plano":"Keep running in background",
 "Quando ativado, fechar a janela mantém o ícone do aplicativo na bandeja do sistema (painel) e continua verificando atualizações do repositório a cada 30 minutos.":"When enabled, closing the window keeps the app icon in the system tray (panel) and keeps checking the repository for updates every 30 minutes.",
 "Verificar atualizações agora":"Check for updates now","Verificando...":"Checking...","Você já está na versão mais recente.":"You are already on the latest version.","Não foi possível verificar agora.":"Could not check right now.",
 "Atualizar aplicativo":"Update app","Reiniciar para aplicar":"Restart to apply","Nova versão pronta":"New version ready","Atualizar agora":"Update now","Depois":"Later","Ver no GitHub ↗":"View on GitHub ↗","Entendi":"Got it"
});

Object.assign(I18N_ES,{
 "Visão geral":"Resumen","Detalhes do disco":"Detalles del disco","Usado":"Usado","Disponível":"Disponible","Saudável":"Saludable","Atenção":"Atención","Crítico":"Crítico",
 "O que você quer limpar?":"¿Qué quieres limpiar?",
 "Clique num cartão para marcar para limpeza ou em Ver dentro › para conferir os itens antes.":"Haz clic en una tarjeta para marcarla o en Ver dentro › para revisar los elementos antes.",
 "Clique num cartão para marcar para limpeza ou em ":"Haz clic en una tarjeta para marcarla o en ",
 " para conferir os itens antes.":" para revisar los elementos antes.",
 "Você vai liberar":"Vas a liberar","Limpar agora":"Limpiar ahora","Limpando…":"Limpiando…","Tudo limpo por aqui":"Todo limpio por aquí","Não há arquivos temporários para apagar agora.":"No hay archivos temporales para borrar ahora.",
 "Recria sozinho":"Se recrea solo","Revisar antes":"Revisar antes","Pastas pessoais (só abrir)":"Carpetas personales (solo abrir)","Somente leitura":"Solo lectura","Apaga de vez":"Borrado permanente","Parcial":"Parcial",
 "Ver dentro ›":"Ver dentro ›","Abrir pasta ›":"Abrir carpeta ›","Abrir pasta":"Abrir carpeta",
 "Aplicativos e sistema":"Aplicaciones y sistema","Temporários e cache":"Temporales y caché","Suas pastas":"Tus carpetas","Outros":"Otros",
 "Dados temporários dos apps":"Datos temporales de apps","Temporários dos apps Flatpak":"Temporales de apps Flatpak","Downloads de programação (npm)":"Descargas de desarrollo (npm)","Gráficos da placa NVIDIA":"Caché de shaders NVIDIA","Gráficos de jogos (Steam)":"Shaders de juegos (Steam)","Miniaturas de imagens":"Miniaturas de imágenes",
 "Mosaico":"Mosaico","Lista":"Lista","Simples":"Simple","Avançado":"Avanzado","Filtros":"Filtros","Atualizar":"Actualizar","Desinstalar":"Desinstalar","Remover":"Eliminar",
 "Necessário":"Necesario","Protegido":"Protegido","Requerido":"Requerido","Órfão":"Huérfano","Opcional":"Opcional","Versão antiga":"Versión antigua",
 "Ver detalhes":"Ver detalles","Ocultar detalhes":"Ocultar detalles","Pesquisar na web":"Buscar en la web","Proteger pacote":"Proteger paquete","Desproteger":"Desproteger",
 "Maior tamanho":"Mayor tamaño","Mais recentes":"Más recientes","Mais tempo sem uso":"Más tiempo sin uso","Nome (A–Z)":"Nombre (A–Z)",
 "A lixeira está vazia.":"La papelera está vacía.","Nenhum item encontrado na lixeira com este filtro.":"Ningún elemento coincide con este filtro.",
 "Nada vem marcado por padrão. Selecione itens abaixo para restaurar ou esvaziar apenas os escolhidos, ou use “Esvaziar tudo” para limpar toda a lixeira de vez.":"Nada viene marcado por defecto. Selecciona elementos abajo para restaurar o vaciar solo los elegidos, o usa “Vaciar todo” para vaciar la papelera permanentemente.",
 "Esvaziar toda a lixeira?":"¿Vaciar toda la papelera?","Restaurar":"Restaurar","Cancelar":"Cancelar","Fechar":"Cerrar","Confirmar limpeza":"Confirmar limpieza",
 "Integridade do disco":"Salud del disco","Temperatura":"Temperatura","Tempo ligado":"Tiempo encendido","Setores ruins":"Sectores dañados","Setores defeituosos":"Sectores defectuosos","Autoteste":"Autoprueba",
 "Autodiagnóstico (SMART)":"Autodiagnóstico (SMART)","Aprovado":"Aprobado","REPROVADO":"REPROBADO","Último autoteste":"Última autoprueba","Interface":"Interfaz","Firmware":"Firmware",
 "TRIM (otimização SSD)":"TRIM (optimización SSD)","Suportado":"Soportado","Não suportado":"No soportado","Cache de escrita":"Caché de escritura","Ativo":"Activo","Desativado":"Desactivado",
 "Vezes que foi ligado":"Ciclos de encendido","Setores trocados por reservas":"Sectores reasignados","Setores pendentes":"Sectores pendientes","Setores sem conserto":"Sectores incorregibles",
 "Erros no cabo/conexão (CRC)":"Errores de cable/conexión (CRC)","Erros de mídia (NVMe)":"Errores de medio (NVMe)","Vida útil restante":"Vida útil restante",
 "Saúde: Saudável":"Salud: Saludable","Saúde: Atenção":"Salud: Atención","Saúde: Risco de falha":"Salud: Riesgo de fallo",
 "Atualizar histórico":"Actualizar historial","Ver histórico":"Ver historial","Lendo...":"Leyendo...",
 "Teste de superfície (básico)":"Prueba de superficie (básica)","Teste de superfície (profundo)":"Prueba de superficie (profunda)",
 "Testa leitura de amostras em cada região do disco em cerca de 1 minuto (somente leitura).":"Prueba muestras de lectura en cada región del disco en ~1 minuto (solo lectura).",
 "Lê o disco inteiro bloco por bloco para detectar falhas e áreas lentas.":"Lee el disco entero bloque por bloque para detectar fallos y zonas lentas.",
 "Iniciar verificação básica":"Iniciar verificación básica","Iniciar verificação profunda":"Iniciar verificación profunda",
 "Resultados salvos deste disco":"Resultados guardados de este disco","Ficam guardados por disco. Ao trocar de SSD/HD, os resultados anteriores são preservados.":"Se guardan por disco. Al cambiar entre SSD/HDD, los resultados anteriores se conservan.",
 "Apagar cache":"Borrar caché","Apagar cache de verificações?":"¿Borrar caché de verificaciones?","Ver resultado":"Ver resultado","Ver resultado ›":"Ver resultado ›","Voltar ao resumo":"Volver al resumen","Sem problemas":"Sin problemas","Selecionar seguros":"Seleccionar seguros","Desmarcar seguros":"Desmarcar seguros",
 "Verificação básica":"Verificación básica","Verificação profunda":"Verificación profunda","Diagnóstico SMART":"Diagnóstico SMART",
 "Resultado da verificação básica":"Resultado de la verificación básica","Resultado da verificação profunda":"Resultado de la verificación profunda","Resultado salvo · verificação básica":"Resultado guardado · verificación básica","Resultado salvo · verificação profunda":"Resultado guardado · verificación profunda",
 "Todos os blocos testados foram lidos sem problemas.":"Todos los bloques probados se leyeron sin problemas.","A verificação básica testa amostras; para análise completa use a profunda.":"La verificación básica prueba muestras; usa la profunda para un análisis completo.",
 "Diagnóstico SMART e sensores verificados sem alertas.":"Diagnóstico SMART y sensores verificados sin alertas.",
 "Ok":"OK","Lento":"Lento","Com falha":"Con fallo","Não testado":"Sin probar","Falhas":"Fallos","Lentos":"Lentos","Velocidade":"Velocidad","Posição":"Posición","Decorrido":"Transcurrido",
 "Leitura via UDisks2":"Lectura vía UDisks2","Leitura via sysfs":"Lectura vía sysfs","Leitura via smartctl":"Lectura vía smartctl",
 "Configurações":"Configuración","Idioma":"Idioma","Aplicativos":"Aplicaciones","Proteções pessoais":"Protecciones personales","Dados":"Datos","Sobre":"Acerca de",
 "Português é o padrão. English e Español traduzem a interface na hora e a escolha fica salva para a próxima abertura.":"Portugués es el predeterminado. English y Español traducen la interfaz al instante y la elección se guarda.",
 "Considerar aplicativo sem uso após":"Considerar aplicación sin uso tras","Define o filtro “Não usado há N dias” na aba Aplicativos.":"Define el filtro “Sin uso hace N días” en la pestaña Aplicaciones.",
 "Pacotes protegidos (um por linha ou separados por vírgula)":"Paquetes protegidos (uno por línea o separados por coma)","Pastas ignoradas na verificação profunda (uma por linha)":"Carpetas ignoradas en análisis profundo (una por línea)",
 "Configurações e históricos":"Configuración e historiales","Salvar configurações":"Guardar configuración","Voltar ao padrão":"Restaurar valores","Desfazer":"Deshacer","Alterações não salvas":"Cambios sin guardar","Tudo salvo":"Todo guardado",
 "✓ Configurações salvas e valendo agora.":"✓ Configuración guardada y activa ahora.",
 "Desinstalar Linux Clean Space":"Desinstalar Linux Clean Space","Desinstalar…":"Desinstalar…",
 "Limpeza rápida do sistema":"Limpieza rápida del sistema","Remove apenas caches e arquivos temporários recriáveis do sistema, sempre com confirmação antes de apagar.":"Elimina solo cachés y archivos temporales recreables del sistema, siempre pidiendo confirmación antes.",
 "Apagar cache do sistema":"Borrar caché del sistema","Apagar temporários do sistema":"Borrar temporales del sistema","Apagar cache e temporários":"Borrar caché y temporales",
 "Apagar cache do sistema?":"¿Borrar caché del sistema?","Apagar temporários do sistema?":"¿Borrar archivos temporales del sistema?","Apagar cache e temporários do sistema?":"¿Borrar caché y temporales del sistema?",
 "Apenas arquivos recriáveis destas categorias serão limpos. Nenhum documento pessoal é apagado.":"Solo se limpiarán archivos recreables de estas categorías. No se borra ningún documento personal.",
 "Limpando...":"Limpiando...","Limpeza concluída":"Limpieza completada","Simulação concluída":"Simulación completada",
 "Segundo plano e atualizações":"Segundo plano y actualizaciones","Manter ativo em segundo plano":"Mantener activo en segundo plano",
 "Quando ativado, fechar a janela mantém o ícone do aplicativo na bandeja do sistema (painel) e continua verificando atualizações do repositório a cada 30 minutos.":"Al activarlo, cerrar la ventana mantiene el icono en la bandeja del sistema (panel) y sigue buscando actualizaciones cada 30 minutos.",
 "Verificar atualizações agora":"Buscar actualizaciones ahora","Verificando...":"Comprobando...","Você já está na versão mais recente.":"Ya tienes la versión más reciente.","Não foi possível verificar agora.":"No se pudo comprobar ahora.",
 "Atualizar aplicativo":"Actualizar aplicación","Reiniciar para aplicar":"Reiniciar para aplicar","Nova versão pronta":"Nueva versión lista","Atualizar agora":"Actualizar ahora","Depois":"Después","Ver no GitHub ↗":"Ver en GitHub ↗","Entendi":"Entendido"
});

I18N_RE.push(
 [/^Marcar o que é seguro · (.+)$/,(m,a)=>"Select what is safe · "+a],
 [/^Dá para liberar (.+) com segurança$/,(m,a)=>"You can safely free "+a],
 [/^Todos \((\d+)\)$/,(m,a)=>"All ("+a+")"],
 [/^Pesados \((\d+)\)$/,(m,a)=>"Heavy ("+a+")"],
 [/^Mais leves \((\d+)\)$/,(m,a)=>"Lighter ("+a+")"],
 [/^(\d+) item\(ns\) selecionado\(s\)$/,(m,a)=>a+" selected item(s)"],
 [/^(\d+) item\(ns\)$/,(m,a)=>a+" item(s)"],
 [/^(\d+) (item|itens)$/,(m,a)=>a+(a==="1"?" item":" items")],
 [/^Compartilhado · (\d+) apps?$/,(m,a)=>"Shared · "+a+(a==="1"?" app":" apps")],
 [/^(.+?) · (SSD|NVMe|HD) de (.+)$/,(m,a,b,c)=>a+" · "+(b==="HD"?"HDD":b)+" "+c],
 [/^Cada bloco = (.+)$/,(m,a)=>"Each block = "+a],
 [/^Estimativa: (.+)\.$/,(m,a)=>"Estimate: "+a+"."],
 [/^(\d+) dias?$/,(m,a)=>a+(a==="1"?" day":" days")],
 [/^~(\d+) anos? e (\d+) m(?:ês|eses)$/,(m,a,b)=>"~"+a+(a==="1"?" year":" years")+" and "+b+(b==="1"?" month":" months")],
 [/^~(\d+) anos?$/,(m,a)=>"~"+a+(a==="1"?" year":" years")],
 [/^~(\d+) m(?:ês|eses) e (\d+) dias?$/,(m,a,b)=>"~"+a+(a==="1"?" month":" months")+" and "+b+(b==="1"?" day":" days")],
 [/^~(\d+) m(?:ês|eses)$/,(m,a)=>"~"+a+(a==="1"?" month":" months")],
 [/^~(\d+) dias?$/,(m,a)=>"~"+a+(a==="1"?" day":" days")],
 [/^([\d.]+ h) \(~(\d+) anos? e (\d+) m(?:ês|eses)\)$/,(m,h,a,b)=>h+" (~"+a+(a==="1"?" year":" years")+" and "+b+(b==="1"?" month":" months")+")"],
 [/^([\d.]+ h) \(~(\d+) anos?\)$/,(m,h,a)=>h+" (~"+a+(a==="1"?" year":" years")+")"],
 [/^([\d.]+ h) \(~(\d+) m(?:ês|eses) e (\d+) dias?\)$/,(m,h,a,b)=>h+" (~"+a+(a==="1"?" month":" months")+" and "+b+(b==="1"?" day":" days")+")"],
 [/^([\d.]+ h) \(~(\d+) m(?:ês|eses)\)$/,(m,h,a)=>h+" (~"+a+(a==="1"?" month":" months")+")"],
 [/^([\d.]+ h) \(~(\d+) dias?\)$/,(m,h,a)=>h+" (~"+a+(a==="1"?" day":" days")+")"]
);

I18N_RE_ES.push(
 [/^Marcar o que é seguro · (.+)$/,(m,a)=>"Marcar lo seguro · "+a],
 [/^Dá para liberar (.+) com segurança$/,(m,a)=>"Puedes liberar "+a+" con seguridad"],
 [/^Todos \((\d+)\)$/,(m,a)=>"Todos ("+a+")"],
 [/^Pesados \((\d+)\)$/,(m,a)=>"Pesados ("+a+")"],
 [/^Mais leves \((\d+)\)$/,(m,a)=>"Más ligeros ("+a+")"],
 [/^(\d+) item\(ns\) selecionado\(s\)$/,(m,a)=>a+" elemento(s) seleccionado(s)"],
 [/^(\d+) item\(ns\)$/,(m,a)=>a+" elemento(s)"],
 [/^(\d+) (item|itens)$/,(m,a)=>a+(a==="1"?" elemento":" elementos")],
 [/^Compartilhado · (\d+) apps?$/,(m,a)=>"Compartido · "+a+(a==="1"?" app":" apps")],
 [/^(.+?) · (SSD|NVMe|HD) de (.+)$/,(m,a,b,c)=>a+" · "+(b==="HD"?"HDD":b)+" de "+c],
 [/^Cada bloco = (.+)$/,(m,a)=>"Cada bloque = "+a],
 [/^Estimativa: (.+)\.$/,(m,a)=>"Estimación: "+a+"."],
 [/^(\d+) dias?$/,(m,a)=>a+(a==="1"?" día":" días")],
 [/^~(\d+) anos? e (\d+) m(?:ês|eses)$/,(m,a,b)=>"~"+a+(a==="1"?" año":" años")+" y "+b+(b==="1"?" mes":" meses")],
 [/^~(\d+) anos?$/,(m,a)=>"~"+a+(a==="1"?" año":" años")],
 [/^~(\d+) m(?:ês|eses) e (\d+) dias?$/,(m,a,b)=>"~"+a+(a==="1"?" mes":" meses")+" y "+b+(b==="1"?" día":" días")],
 [/^~(\d+) m(?:ês|eses)$/,(m,a)=>"~"+a+(a==="1"?" mes":" meses")],
 [/^~(\d+) dias?$/,(m,a)=>"~"+a+(a==="1"?" día":" días")],
 [/^([\d.]+ h) \(~(\d+) anos? e (\d+) m(?:ês|eses)\)$/,(m,h,a,b)=>h+" (~"+a+(a==="1"?" año":" años")+" y "+b+(b==="1"?" mes":" meses")+")"],
 [/^([\d.]+ h) \(~(\d+) anos?\)$/,(m,h,a)=>h+" (~"+a+(a==="1"?" año":" años")+")"],
 [/^([\d.]+ h) \(~(\d+) m(?:ês|eses) e (\d+) dias?\)$/,(m,h,a,b)=>h+" (~"+a+(a==="1"?" mes":" meses")+" y "+b+(b==="1"?" día":" días")+")"],
 [/^([\d.]+ h) \(~(\d+) m(?:ês|eses)\)$/,(m,h,a)=>h+" (~"+a+(a==="1"?" mes":" meses")+")"],
 [/^([\d.]+ h) \(~(\d+) dias?\)$/,(m,h,a)=>h+" (~"+a+(a==="1"?" día":" días")+")"]
);

Object.assign(I18N,{"Manual":"Manual","Copiar caminho":"Copy path","Caminho copiado":"Path copied","Abrir pasta do programa":"Open program folder","Não foi possível abrir a pasta":"Could not open the folder","Instalado manualmente, fora do gerenciador de pacotes":"Manually installed, outside the package manager","Programa em arquivo AppImage":"Program in an AppImage file","Instalado via Flatpak":"Installed via Flatpak","Instalado pelo pacman (gerenciador de pacotes)":"Installed via pacman (package manager)"});
Object.assign(I18N,{"Script do programa":"Program script","Link do programa":"Program link","Pasta do programa":"Program folder","Programa":"Program","Comando":"Command","Atalho do menu":"Menu shortcut","Inicia junto com o sistema":"Starts with the system","Cache":"Cache","Confira a lista. Dá para restaurar na Lixeira; o espaço só é liberado quando ela for esvaziada.":"Check the list. You can restore from the Trash; space is only freed when it is emptied.","Este programa é um script: só o script e o atalho acima vão para a Lixeira. Outros arquivos dele podem ficar no computador.":"This program is a script: only the script and the shortcut above go to the Trash. Other files of it may stay on the computer.","O comando é um link para um script: só o link e o atalho acima vão para a Lixeira; o script apontado por ele fica onde está.":"The command is a link to a script: only the link and the shortcut above go to the Trash; the script it points to stays where it is.","Este script tem outro nome no disco (link físico); esse outro nome fica.":"This script has another name on disk (hard link); that other name stays.","Há um serviço do systemd apontando para este programa; ele não será alterado.":"There is a systemd service pointing to this program; it will not be changed."});
Object.assign(I18N_ES,{"Script do programa":"Script del programa","Link do programa":"Enlace del programa","Pasta do programa":"Carpeta del programa","Programa":"Programa","Comando":"Comando","Atalho do menu":"Acceso del menú","Inicia junto com o sistema":"Inicia con el sistema","Cache":"Caché","Confira a lista. Dá para restaurar na Lixeira; o espaço só é liberado quando ela for esvaziada.":"Revisa la lista. Puedes restaurar desde la papelera; el espacio solo se libera al vaciarla.","Este programa é um script: só o script e o atalho acima vão para a Lixeira. Outros arquivos dele podem ficar no computador.":"Este programa es un script: solo el script y el acceso de arriba van a la papelera. Otros archivos suyos pueden quedar en la computadora.","O comando é um link para um script: só o link e o atalho acima vão para a Lixeira; o script apontado por ele fica onde está.":"El comando es un enlace a un script: solo el enlace y el acceso de arriba van a la papelera; el script al que apunta se queda donde está.","Este script tem outro nome no disco (link físico); esse outro nome fica.":"Este script tiene otro nombre en el disco (enlace físico); ese otro nombre se queda.","Há um serviço do systemd apontando para este programa; ele não será alterado.":"Hay un servicio de systemd apuntando a este programa; no se modificará."});
I18N_RE.push([/^Este script também é usado por outro atalho \((.+)\)\. Remova esse atalho primeiro ou remova manualmente, para não quebrar o outro programa\.$/,(m,a)=>"This script is also used by another shortcut ("+a+"). Remove that shortcut first or remove it manually, so you do not break the other program."]);
I18N_RE_ES.push([/^Este script também é usado por outro atalho \((.+)\)\. Remova esse atalho primeiro ou remova manualmente, para não quebrar o outro programa\.$/,(m,a)=>"Este script también lo usa otro acceso ("+a+"). Elimina primero ese acceso o elimínalo manualmente, para no romper el otro programa."]);
Object.assign(I18N_ES,{"Manual":"Manual","Copiar caminho":"Copiar ruta","Caminho copiado":"Ruta copiada","Abrir pasta do programa":"Abrir carpeta del programa","Não foi possível abrir a pasta":"No se pudo abrir la carpeta","Instalado manualmente, fora do gerenciador de pacotes":"Instalado manualmente, fuera del gestor de paquetes","Programa em arquivo AppImage":"Programa en archivo AppImage","Instalado via Flatpak":"Instalado vía Flatpak","Instalado pelo pacman (gerenciador de pacotes)":"Instalado con pacman (gestor de paquetes)"});
Object.assign(I18N,{"Não foi possível abrir o programa":"Could not open the program","Modo simulação: nada foi aberto.":"Simulation mode: nothing was opened."});
Object.assign(I18N_ES,{"Não foi possível abrir o programa":"No se pudo abrir el programa","Modo simulação: nada foi aberto.":"Modo simulación: no se abrió nada."});
I18N_RE.push([/^Abrindo (.+)…$/,(m,a)=>"Opening "+a+"…"],[/^Abrir (.+)$/,(m,a)=>"Open "+a]);
I18N_RE_ES.push([/^Abrindo (.+)…$/,(m,a)=>"Abriendo "+a+"…"],[/^Abrir (.+)$/,(m,a)=>"Abrir "+a]);
Object.assign(I18N,{"Preciso da sua senha":"I need your password","Para mexer em partes do sistema, o Linux vai pedir a sua senha na janela dele. É só confirmar lá.":"To change system parts, Linux will ask for your password in its own window. Just confirm there.","Se cancelar, nada é apagado.":"If you cancel, nothing is deleted.","Continuar":"Continue"});
Object.assign(I18N,{"Perfil — confira":"Profile — check","Confira":"Check","Seguro":"Safe","App aberto — será pulado":"App open — will be skipped","Protegido":"Protected","Aplicativo protegido":"App protected","Item protegido":"Item protected","Proteção removida":"Protection removed","Confira item a item: alguns apps guardam login e extensões aqui. Perfil não é limpo por padrão.":"Check item by item: some apps keep logins and extensions here. Profiles are not cleaned by default.","Confira item a item: perfil, login e extensões ficam de fora; só cache de verdade é limpo.":"Check item by item: profiles, logins and extensions are left out; only real cache is cleaned."});
Object.assign(I18N_ES,{"Preciso da sua senha":"Necesito tu contraseña","Para mexer em partes do sistema, o Linux vai pedir a sua senha na janela dele. É só confirmar lá.":"Para cambiar partes del sistema, Linux pedirá tu contraseña en su propia ventana. Solo confírmala allí.","Se cancelar, nada é apagado.":"Si cancelas, no se borra nada.","Continuar":"Continuar"});
Object.assign(I18N_ES,{"Perfil — confira":"Perfil — revisa","Confira":"Revisa","Seguro":"Seguro","App aberto — será pulado":"App abierta — se omitirá","Protegido":"Protegido","Aplicativo protegido":"Aplicación protegida","Item protegido":"Elemento protegido","Proteção removida":"Protección eliminada","Confira item a item: alguns apps guardam login e extensões aqui. Perfil não é limpo por padrão.":"Revisa elemento por elemento: algunas apps guardan inicios de sesión y extensiones aquí. El perfil no se limpia por defecto.","Confira item a item: perfil, login e extensões ficam de fora; só cache de verdade é limpo.":"Revisa elemento por elemento: perfiles, inicios de sesión y extensiones quedan fuera; solo se limpia la caché real."});

Object.assign(I18N,{"Kernels antigos":"Old kernels","Mantém o kernel em uso e um reserva; só oferece os extras além de 2":"Keeps the running kernel and one fallback; only offers extras beyond 2","Snapshots antigos do sistema":"Old system snapshots","Pontos de restauração do Snapper; mantém os 2 mais recentes":"Snapper restore points; keeps the 2 most recent","Cache do Bun":"Bun cache","Pacotes baixados; o Bun baixa de novo se precisar":"Downloaded packages; Bun downloads them again if needed"});
Object.assign(I18N_ES,{"Kernels antigos":"Kernels antiguos","Mantém o kernel em uso e um reserva; só oferece os extras além de 2":"Mantiene el kernel en uso y uno de reserva; solo ofrece los extras más allá de 2","Snapshots antigos do sistema":"Snapshots antiguos del sistema","Pontos de restauração do Snapper; mantém os 2 mais recentes":"Puntos de restauración de Snapper; mantiene los 2 más recientes","Cache do Bun":"Caché de Bun","Pacotes baixados; o Bun baixa de novo se precisar":"Paquetes descargados; Bun los descarga de nuevo si hace falta"});
I18N_RE.push([/^Imagens paradas \((.+)\)$/,(m,a)=>"Unused images ("+a+")"]);
I18N_RE_ES.push([/^Imagens paradas \((.+)\)$/,(m,a)=>"Imágenes sin uso ("+a+")"]);
Object.assign(I18N,{"Desfazer esta limpeza":"Undo this cleanup","Desfazer":"Undo","Esta limpeza já foi desfeita":"This cleanup was already undone","Restaurar os itens desta limpeza?":"Restore the items from this cleanup?","Eles voltam da lixeira para o lugar original. Se já existir algo no lugar, esse item fica na lixeira.":"They return from the trash to their original place. If something is already there, that item stays in the trash.","Itens restaurados":"Items restored","Segure para esvaziar tudo":"Hold to empty everything","Digite ESVAZIAR para liberar o botão":"Type ESVAZIAR to enable the button","Maiores itens":"Largest items","Mais recentes":"Most recent","Parecem perfil de app":"Look like app profiles","Confira: pode ter login, extensões ou dados do app.":"Check: may contain logins, extensions or app data.","Já fiz backup do que importa nesta partição (ou não há nada importante nela)":"I backed up what matters on this partition (or there is nothing important on it)","Prévia da partição":"Partition preview","Rótulo":"Label","Sem rótulo":"No label","Montagem":"Mount point","Não montada":"Not mounted","Pastas principais":"Main folders","Nenhuma pasta visível (ou partição não montada)":"No visible folders (or partition not mounted)","Espaço livre":"Free space","Tamanho":"Size","Entendi: há perfil de app nesta limpeza e só o cache de verdade será limpo; o perfil fica.":"I understand: there is an app profile in this cleanup and only real cache will be cleaned; the profile stays.","Aguardando a prévia para conferir perfil...":"Waiting for the preview to check for profiles...","Cópia que fica":"Copy that stays","Vai para a lixeira":"Goes to the trash","Apagar esta cópia":"Delete this copy","Pasta":"Folder","Caminho completo":"Full path","Comparar cópias lado a lado":"Compare copies side by side","modificado":"modified","Dependências de jogos":"Gaming deps","Protegidos":"Protected","Ver protegidos":"View protected","Itens protegidos":"Protected items","Caches e pastas protegidas":"Protected caches & folders","Aplicativos protegidos":"Protected apps","Pacotes protegidos":"Protected packages","Downloads incompletos":"Incomplete downloads","Download incompleto":"Incomplete download","Protons e runners":"Protons & runners","Bibliotecas e sistema":"Libraries & system","Incluir dados, caches e runners do aplicativo":"Include app data, caches & runners","Verificar atualizações":"Check for updates","Ver histórico ▾":"View history ▾","Recolher ▴":"Collapse ▴","Ver lista ▾":"Show list ▾","Ocultar lista ▴":"Hide list ▴","Exportar auditoria (.md)":"Export audit log (.md)","Desfazer lote":"Undo batch","Versão mais antiga":"Older version","Duplicado":"Duplicate","Nenhuma garrafa criada":"No bottles created","Nenhuma garrafa usa":"No bottle uses it","Nenhum jogo configurado":"No games configured","Nenhum jogo usa":"No game uses it","Padrão da Steam":"Steam default","Histórico e auditoria local":"Local history & audit","Atualizar":"Refresh","Simular":"Simulate","Selecionar sem uso":"Select unused","Remover selecionados":"Remove selected","Vão para a Lixeira (restauráveis)":"Moving to Trash (restorable)","Desinstalar pelo sistema":"System uninstall","Recolher cópias ▴":"Collapse copies ▴","Normal":"Normal","Morno":"Warm","Quente":"Hot","Uso leve":"Light use","Uso moderado":"Moderate use","Uso prolongado":"Extended use","Sem falhas":"No failures"});
Object.assign(I18N_ES,{"Desfazer esta limpeza":"Deshacer esta limpieza","Desfazer":"Deshacer","Esta limpeza já foi desfeita":"Esta limpieza ya fue deshecha","Restaurar os itens desta limpeza?":"¿Restaurar los elementos de esta limpieza?","Eles voltam da lixeira para o lugar original. Se já existir algo no lugar, esse item fica na lixeira.":"Vuelven de la papelera a su lugar original. Si ya hay algo allí, ese elemento se queda en la papelera.","Itens restaurados":"Elementos restaurados","Segure para esvaziar tudo":"Mantén presionado para vaciar todo","Digite ESVAZIAR para liberar o botão":"Escribe ESVAZIAR para habilitar el botón","Maiores itens":"Elementos más grandes","Mais recentes":"Más recientes","Parecem perfil de app":"Parecen perfiles de app","Confira: pode ter login, extensões ou dados do app.":"Revisa: puede tener inicios de sesión, extensiones o datos de la app.","Já fiz backup do que importa nesta partição (ou não há nada importante nela)":"Ya hice copia de lo importante en esta partición (o no hay nada importante en ella)","Prévia da partição":"Vista previa de la partición","Rótulo":"Etiqueta","Sem rótulo":"Sin etiqueta","Montagem":"Punto de montaje","Não montada":"No montada","Pastas principais":"Carpetas principales","Nenhuma pasta visível (ou partição não montada)":"Ninguna carpeta visible (o partición no montada)","Espaço livre":"Espacio libre","Tamanho":"Tamaño","Entendi: há perfil de app nesta limpeza e só o cache de verdade será limpo; o perfil fica.":"Entendido: hay un perfil de app en esta limpieza y solo se limpiará la caché real; el perfil se queda.","Aguardando a prévia para conferir perfil...":"Esperando la vista previa para revisar perfiles...","Cópia que fica":"Copia que se queda","Vai para a lixeira":"Va a la papelera","Apagar esta cópia":"Borrar esta copia","Pasta":"Carpeta","Caminho completo":"Ruta completa","Comparar cópias lado a lado":"Comparar copias lado a lado","modificado":"modificado","Dependências de jogos":"Deps. de juegos","Protegidos":"Protegidos","Ver protegidos":"Ver protegidos","Itens protegidos":"Elementos protegidos","Caches e pastas protegidas":"Cachés y carpetas protegidas","Aplicativos protegidos":"Aplicaciones protegidas","Pacotes protegidos":"Paquetes protegidos","Downloads incompletos":"Descargas incompletas","Download incompleto":"Descarga incompleta","Protons e runners":"Protons y runners","Bibliotecas e sistema":"Bibliotecas y sistema","Incluir dados, caches e runners do aplicativo":"Incluir datos, cachés y runners de la app","Verificar atualizações":"Buscar actualizaciones","Ver histórico ▾":"Ver historial ▾","Recolher ▴":"Contraer ▴","Ver lista ▾":"Ver lista ▾","Ocultar lista ▴":"Ocultar lista ▴","Exportar auditoria (.md)":"Exportar auditoría (.md)","Desfazer lote":"Deshacer lote","Versão mais antiga":"Versión más antigua","Duplicado":"Duplicado","Nenhuma garrafa criada":"Sin botellas creadas","Nenhuma garrafa usa":"Ninguna botella lo usa","Nenhum jogo configurado":"Sin juegos configurados","Nenhum jogo usa":"Ningún juego lo usa","Padrão da Steam":"Predeterminado de Steam","Histórico e auditoria local":"Historial y auditoría local","Atualizar":"Actualizar","Simular":"Simular","Selecionar sem uso":"Seleccionar sin uso","Remover selecionados":"Eliminar seleccionados","Vão para a Lixeira (restauráveis)":"Van a la Papelera (restaurables)","Desinstalar pelo sistema":"Desinstalar por el sistema","Recolher cópias ▴":"Contraer copias ▴","Normal":"Normal","Morno":"Tibio","Quente":"Caliente","Uso leve":"Uso ligero","Uso moderado":"Uso moderado","Uso prolongado":"Uso prolongado","Sem falhas":"Sin fallos"});
I18N_RE.push([/^(\d+) item\(ns\) ainda na lixeira$/,(m,a)=>a+" item(s) still in the trash"]);
I18N_RE_ES.push([/^(\d+) item\(ns\) ainda na lixeira$/,(m,a)=>a+" elemento(s) aún en la papelera"]);

function langPref(){const i=S.cfg&&S.cfg.idioma;return i==="en"||i==="es"?i:"pt"}
function trText(t){
  if(!t||!t.trim())return t;
  const lead=t.match(/^\s*/)[0],trail=t.match(/\s*$/)[0],core=t.trim();
  const dict=langPref()==="es"?I18N_ES:I18N, res=langPref()==="es"?I18N_RE_ES:I18N_RE;
  let out=dict[core];
  if(!out){for(const [re,fn] of res){const m=core.match(re);if(m){out=fn(m,...m.slice(1));break}}}
  if(!out&&core.includes(" · "))out=core.split(" · ").map(x=>trText(x)).join(" · ");
  if(!out&&core.includes(": ")){const i=core.indexOf(": "),pre=core.slice(0,i);if(dict[pre])out=dict[pre]+": "+trText(core.slice(i+2))}
  if(!out)out=core;
  const meses=langPref()==="es"?{jan:"ene",fev:"feb",mar:"mar",abr:"abr",mai:"may",jun:"jun",jul:"jul",ago:"ago",set:"sep",out:"oct",nov:"nov",dez:"dic"}:{jan:"Jan",fev:"Feb",mar:"Mar",abr:"Apr",mai:"May",jun:"Jun",jul:"Jul",ago:"Aug",set:"Sep",out:"Oct",nov:"Nov",dez:"Dec"};
  out=out.replace(/\bde (jan|fev|mar|abr|mai|jun|jul|ago|set|out|nov|dez)\./g,(m,a)=>meses[a]);
  if(langPref()==="en")out=out.replace(/(\d),(\d)\s*(B|KB|MB|GB|TB|KiB|MiB|GiB|TiB)\b/g,"$1.$2 $3");
  return lead+out+trail;
}
let _trBusy=false;
function translateNode(node){
  if(langPref()==="pt"||!node)return;
  if(node.nodeType===3){
    const el=node.parentElement;
    if(!el||el.closest("textarea,code,script,style,[data-no-i18n]"))return;
    const novo=trText(node.nodeValue);
    if(novo!==node.nodeValue)node.nodeValue=novo;
    return;
  }
  if(node.nodeType!==1||node.closest("textarea,code,script,style,[data-no-i18n]"))return;
  const walker=document.createTreeWalker(node,NodeFilter.SHOW_TEXT);
  const nodes=[];let n;while(n=walker.nextNode())nodes.push(n);
  for(const t of nodes)translateNode(t);
  const els=node.matches&&node.matches("[title],[aria-label],[placeholder]")?[node]:[];
  if(node.querySelectorAll)els.push(...node.querySelectorAll("[title],[aria-label],[placeholder]"));
  for(const el of els){
    if(el.closest("textarea,code,script,style,[data-no-i18n]"))continue;
    for(const at of ["title","aria-label","placeholder"]){
      const v=el.getAttribute(at);if(v){const novo=trText(v);if(novo!==v)el.setAttribute(at,novo)}
    }
  }
}
function translateDom(root){
  if(langPref()==="pt"||_trBusy)return;_trBusy=true;
  try{translateNode(root||document.body)}finally{_trBusy=false}
}
function applyLang(pref){
  const p=pref==="en"||pref==="es"?pref:"pt";
  S.cfg=S.cfg||{};S.cfg.idioma=p;
  document.documentElement.lang=p==="pt"?"pt-BR":p;
  document.documentElement.dataset.lang=p;
  try{localStorage.setItem("lcs-lang",p)}catch(e){}
  if(p!=="pt")translateDom(document.body);
}
try{
  new MutationObserver(records=>{
    if(langPref()==="pt"||_trBusy)return;_trBusy=true;
    try{
      for(const r of records){
        if(r.type==="characterData")translateNode(r.target);
        else for(const n of r.addedNodes)translateNode(n);
      }
    }finally{_trBusy=false}
  }).observe(document.body,{childList:true,subtree:true,characterData:true});
}catch(e){}

/* ---------- barra lateral ---------- */
const NAV=[["home","Visão geral","home","Espaço e limpeza dos discos"],["apps","Aplicativos instalados","grid","Pacotes, Flatpaks e manuais"],["scan","Verificação profunda","search","Grandes, duplicados e lixo"],["trash","Lixeira","trash","Restaurar ou esvaziar"],["hd","Integridade do disco","pulse","Estado e saúde do disco"]];
function sideHtml(){
  const hdSt=()=>{const st=S.hd&&S.hd.st;if(!st)return "";
    if(st.state==="running")return "Verificação em andamento";
    if(st.state==="done")return st.bad>0?"Falhas de leitura encontradas":st.slow>0?"Blocos lentos encontrados":"Última verificação sem problemas";
    const sv=st.saved&&st.saved.checks;if(sv){const c=sv.deep||sv.basic;if(c)return c.state==="done"?(c.bad>0?"Última verificação: falhas":"Última verificação: sem problemas"):c.state==="cancelled"?"Última verificação cancelada":"Última verificação com erro"}
    return ""};
  const badge=n=>{
    if(n[0]==="apps"&&S.apps)return `<span class="nb">${S.apps.pacman.filter(p=>p.app).length+S.apps.flatpak.filter(f=>f.kind==="app").length+(S.apps.manual||[]).length}</span>`;
    const t=n[0]==="hd"?hdSt():"",st=S.hd&&S.hd.st;
    if(t)return `<span class="okd${st.bad>0?" e":st.slow>0?" w":""}" title="${esc(t)}"></span>`;
    return "";
  };
  const lbl=n=>n[0]==="hd"&&hdSt()?n[1]+": "+hdSt():n[1];
  const b=n=>`<button class="nav${S.view===n[0]?" on":""}" data-a="view" data-v="${n[0]}" title="${esc(n[1])}" aria-label="${esc(lbl(n))}"${S.view===n[0]?' aria-current="page"':""}>${svg(n[2])}<span class="nt">${n[1]}${n[3]?`<small>${n[3]}</small>`:""}</span>${badge(n)}</button>`;
  const mini=!!S.sideMini;
  const toggle=`<button type="button" class="sidetoggle" data-a="sidetoggle" title="${mini?"Mostrar menu completo":"Recolher menu (só ícones)"} · Ctrl+B" aria-label="${mini?"Mostrar menu completo":"Recolher menu, mostrar só ícones"}" aria-expanded="${!mini}">${svg("panel")}</button>`;
  const updBtn=S.updateApplied
    ?`<button type="button" class="nav nav-upd restart" data-a="updrestart" title="Atualização instalada — reinicie o aplicativo">${svg("download")}<span class="nt">Reiniciar para aplicar<small>Nova versão pronta</small></span></button>`
    :(S.update&&S.update.disponivel
      ?`<button type="button" class="nav nav-upd" data-a="updmodal" title="Nova versão v${esc(S.update.ultima)} disponível">${svg("download")}<span class="nt">Atualizar aplicativo<small>v${esc(S.update.ultima)} disponível</small></span></button>`
      :"");
  const updCheckBtn=`<button type="button" class="nav nav-gh" data-a="sideupdcheck" title="Verificar se há nova versão disponível">${svg("refresh")}<span class="nt">Verificar atualizações</span></button>`;
  const ghBtn=`<button type="button" class="nav nav-gh" data-a="opengithub" title="Abrir repositório no GitHub">${svg("github")}<span class="nt">GitHub ↗</span></button>`;
  const phReady=(S.phone&&S.phone.devices||[]).some(d=>d.ready);
  const phCnt=(S.phone&&S.phone.trash&&S.phone.trash.count)?S.phone.trash.count:0;
  const phBadge=phReady?`<span class="okd" title="Celular conectado e pronto"></span>${phCnt?`<span class="nb">${phCnt}</span>`:""}`:"";
  const phBtn=`<button class="nav${S.view==="phone"?" on":""}" data-a="view" data-v="phone" title="Celular (Android via ADB)" aria-label="Celular"${S.view==="phone"?' aria-current="page"':""}>${svg("phone")}<span class="nt">Celular<small>${phReady?"Conectado via ADB":"USB ou Wi-Fi (ADB)"}</small></span>${phBadge}</button>`;
  return `<div class="brandrow"><div class="brand"><img src="/logo.svg" alt="" width="30" height="30"><span>Linux Clean Space</span></div>${toggle}</div>${updBtn}<div class="nsec">Espaço</div>${b(NAV[0])}${b(NAV[1])}<div class="nsec">Análise</div>${b(NAV[2])}${b(NAV[3])}${b(NAV[4])}<div class="nsec">Dispositivos</div>${phBtn}<div class="grow"></div>${updCheckBtn}${ghBtn}${b(["settings","Configurações","gear"])}`;
}
function applySide(){document.documentElement.dataset.side=S.sideMini?"mini":"full"}
function toggleSide(){S.sideMini=!S.sideMini;try{localStorage.setItem("lcs-side-mini",S.sideMini?"1":"0")}catch(e){}applySide();syncSide();announce(S.sideMini?"Menu recolhido, só ícones":"Menu completo")}
function syncSide(){applySide();const el=$("#side");if(!el)return;const h=sideHtml();if(el.__h!==h){el.innerHTML=h;el.__h=h}}

/* ---------- visão geral ---------- */
function catsD(){return S.cats.filter(c=>(c.mount||"/")===S.disk)}
function foldersD(){return S.folders.filter(f=>(f.mount||"/")===S.disk)}
function segments(d){
  if(!d||d.mount!=="/"||!S.apps)return null;
  const temp=catsD().reduce((a,c)=>a+(S.sizes[c.key]||0),0),fold=foldersD().reduce((a,c)=>a+(S.sizes[c.key]||0),0);
  let seg=[
    {k:"apps",n:"Aplicativos e sistema",v:S.apps.pacman_total,c:"#4c8dff",desc:"Pacotes instalados pelo gerenciador do sistema (aplicativos e bibliotecas)."},
    {k:"flatpak",n:"Flatpak",v:S.apps.flatpak_total,c:"#a78bfa",desc:"Aplicativos e runtimes compartilhados do Flatpak."},
    {k:"manual",n:"Instalados manualmente",v:(S.apps.manual||[]).reduce((a,m)=>a+(m.size||0),0),c:"#f472b6",desc:"Programas instalados fora do gerenciador de pacotes (tamanho estimado)."},
    {k:"temp",n:"Temporários e cache",v:temp,c:"#f0b429",desc:"Caches recriáveis e logs analisados para limpeza segura abaixo."},
    {k:"folders",n:"Suas pastas",v:fold,c:"#2dd4bf",desc:"Pastas padrão medidas na pasta pessoal (Downloads, Documentos, Imagens, Vídeos, Música). Outras pastas da home entram em Outros."}
  ];
  const sum=seg.reduce((a,s)=>a+s.v,0);
  if(sum>d.used){const k=d.used/sum;seg=seg.map(s=>({...s,v:s.v*k}))}
  seg.push({k:"other",n:"Outros",v:Math.max(0,d.used-seg.reduce((a,s)=>a+s.v,0)),c:"#6b7280",desc:"Tudo o que ocupa espaço fora das categorias acima: jogos (Steam/Heroic), pastas ocultas (~/.local, ~/.var), máquinas virtuais, snapshots ou pastas fora das pastas padrão. Use a Verificação profunda para ver o detalhamento por pasta."});
  return seg;
}
function ringHtml(d,seg){
  const C=364.4,t=d.total||1;let off=0;
  const arcs=(seg||[{v:d.used,c:"#4c8dff"}]).map(s=>{const L=Math.max(0,s.v/t*C),a=`<circle cx="74" cy="74" r="58" stroke="${s.c}" stroke-dasharray="${Math.max(0,L-3).toFixed(1)} ${C}" stroke-dashoffset="${(-off).toFixed(1)}"/>`;off+=L;return a}).join("");
  const pct=Math.round(d.used/t*100);
  return `<div class="ringwrap"><svg width="148" height="148" viewBox="0 0 148 148" role="img" aria-label="${pct}% em uso"><g fill="none" stroke-width="14"><circle cx="74" cy="74" r="58" stroke="var(--track)"/>${arcs}</g></svg><div class="rc"><div><b>${pct}%</b><br><span>em uso</span></div></div></div>`;
}
function renderHome(){if(!S.cleaning)paperCleanup();
  syncSide();
  if(!S.col)S.col=new Set(["man"]);
  if(S.hist===undefined){S.hist=null;loadHist()}
  const d=curDisk(),used=d?d.used:0;
  let h=`<div class="crumb"><span>Visão geral</span></div>`;
  if(S.last&&Date.now()-S.last.t<10300)h+=`<div class="banner done" role="status" style="--el:-${((Date.now()-S.last.t)/1000).toFixed(2)}s"><span class="bck">✓</span><span>${S.dry?"Simulação: eu liberaria ":"Liberei "}${fmt(S.last.freed)}${S.last.note?` <span class="mut" style="font-weight:400">· ${esc(S.last.note)}</span>`:""}${S.last.errs.length?` <span class="err" style="font-weight:400">· ${esc(S.last.errs.join(" · "))}</span>`:""}</span><i class="bbar"></i></div>`;
  if(S.disks.length>1)h+=`<div class="disksel" role="group" aria-label="Escolher disco">${S.disks.map(x=>{const pct=x.total?Math.min(100,Math.round(x.used/x.total*100)):0;const nome=x.mount==="/"?("Sistema"+(x.tipo?" ("+x.tipo+")":"")):(x.mount.split("/").filter(Boolean).pop()||x.mount).toUpperCase()+(x.tipo?" ("+x.tipo+")":"");const sel=x.mount===S.disk;return `<button type="button" class="diskcard${sel?" on":""}" data-a="disk" data-v="${esc(x.mount)}" aria-pressed="${sel}" title="${esc(x.mount)}${x.modelo?" · "+esc(x.modelo):""}"><span class="dc-ic">${svg("disk")}</span><span class="dc-main"><span class="dc-top"><b>${esc(nome)}</b></span><span class="dc-bar"><i style="--w:${pct}%"></i></span><span class="dc-sub">${fmt(x.free)} livres de ${fmt(x.total)}${x.modelo?" · "+esc(x.modelo):""}</span><span class="dc-mnt">${esc(x.mount)}</span></span></button>`}).join("")}</div>`;
  const CD=catsD(),safe=CD.filter(c=>(c.risco||"seguro")==="seguro"),safeLoad=safe.some(c=>S.sizes[c.key]===undefined),safeSz=safe.reduce((a,c)=>a+(S.sizes[c.key]||0),0);
  const topSelKeys=[...S.sel],topSelSz=topSelKeys.reduce((a,k)=>a+selSize(k),0);
  if(d){
    const seg=segments(d), pct=d.total?Math.round(d.used/d.total*100):0;
    const topCta=topSelKeys.length
      ?`<div class="home-cta"><span class="home-cta-txt"><b>${fmt(topSelSz)}</b> selecionados para limpeza</span><button type="button" class="btn pri" data-a="clean" ${S.cleaning?"disabled":""}>${S.cleaning?"Limpando…":"Limpar agora"}</button></div>`
      :(safeSz>0?`<div class="home-cta"><span class="home-cta-txt">Dá para liberar <b>${fmt(safeSz)}</b> com segurança</span></div>`:"");
    const activeSeg=seg&&S.segOpen?seg.find(s=>s.k===S.segOpen):null;
    const segAct=activeSeg?(activeSeg.k==="apps"?`<button type="button" class="btn sm" data-a="view" data-v="apps">Abrir Aplicativos</button>`:activeSeg.k==="flatpak"?`<button type="button" class="btn sm" data-a="segflatpak">Abrir Flatpak</button>`:activeSeg.k==="other"||activeSeg.k==="folders"?`<button type="button" class="btn sm" data-a="view" data-v="scan">Abrir Verificação profunda</button>`:""):"";
    h+=`<div class="card disk">
      <div class="card-head mb">
        <div>
          <h2>Detalhes do disco</h2>
          <div class="desc mt8">Estado geral: ${pct>=90?`<span class="err">Crítico</span>`:pct>=75?`<span style="color:var(--warn)">Atenção</span>`:`<span class="ok">Saudável</span>`}</div>
        </div>
        ${topCta}
      </div>
      <div class="diskbody">${ringHtml(d,seg)}<div style="flex:1;min-width:300px">
      <div class="stats mb12">
        <div class="stat"><div class="k">Usado</div><div class="v">${fmt(d.used)}</div></div>
        <div class="stat"><div class="k">Disponível</div><div class="v ok">${fmt(d.free)}</div></div>
        <div class="stat"><div class="k">Capacidade</div><div class="v" title="Tamanho da partição montada em GiB (base 1024) e equivalente nominal decimal">${fmtDisk(d.total)}</div></div>
      </div>
      `;
    if(seg)h+=`<div class="legend" role="list">${seg.map(s=>`<button type="button" class="legbtn${S.segOpen===s.k?" on":""}" data-a="seginfo" data-v="${s.k}" aria-expanded="${S.segOpen===s.k}" title="Clique para ver o que entra em ${esc(s.n)}"><i class="dot" style="background:${s.c}"></i><span>${esc(s.n)}</span><span class="leg-sz">${fmt(s.v)}</span></button>`).join("")}</div>`;
    else if(d.mount==="/")h+=`<div class="legend"><span><span class="spin"></span> analisando aplicativos...</span></div>`;
    if(activeSeg)h+=`<div class="segdetail"><div><b>${esc(activeSeg.n)} · ${fmt(activeSeg.v)}</b><p>${esc(activeSeg.desc)}</p></div>${segAct}</div>`;
    h+=`</div></div></div>`;
  }
  const eq=b=>{const n=Math.round(b/4194304);return n>=2?` (cerca de ${n.toLocaleString("pt-BR")} fotos)`:""};
  if(!CD.length)h+=`<div class="card"><div class="item">${ico("search")}<div class="body"><div class="top"><span class="nm">Nada para limpar automaticamente aqui</span><button class="btn pri" data-a="scandisk">Verificar este disco</button></div><div class="desc">Este disco não tem caches para limpar. A Verificação profunda mostra arquivos grandes, duplicados e lixo esquecido (movidos para a Lixeira).</div></div></div></div>`;
  const grpH=(key,icon,title,desc,n,fec,todos,sz,loading,selBtn,pc)=>`<div class="grp tg${fec?" fechado":""}" data-a="grp" data-v="${key}" role="button" tabindex="0" aria-expanded="${!fec}"><span class="gi">${svg(icon)}</span><span class="gx"><span class="gl"><span class="gt">${title}</span><span class="gn">${n}</span></span><span class="gs">${desc}</span><span class="gbar" aria-hidden="true"><i style="width:${pc||0}%"></i></span></span><span class="gr"><span class="gz">${loading?`<span class="spin"></span>`:fmt(sz)}</span>${selBtn?`<button class="link gm" data-a="grpsel" data-v="${key}">${todos?"Desmarcar todos":"Marcar todos"}</button>`:""}</span><svg class="chev" viewBox="0 0 24 24"><path d="M6 9l6 6 6-6"/></svg></div>`;
  const allSz=CD.reduce((a,c)=>a+(S.sizes[c.key]||0),0)+foldersD().reduce((a,c)=>a+(S.sizes[c.key]||0),0),pct=v=>allSz&&v>0?Math.max(4,Math.round(v/allSz*100)):0;
  let lst="";
  [["seguro","Seguro de limpar","Arquivos recriáveis pelo sistema. Remoção segura.","ok","shield"],["confira","Confira antes","Pode afetar algo que você usa. Revise os detalhes antes de limpar.","warn","alert"]].forEach(g=>{
    const L=CD.filter(c=>(c.risco||"seguro")===g[0]);if(!L.length)return;
    const gs=L.reduce((a,c)=>a+(S.sizes[c.key]||0),0),gl=L.some(c=>S.sizes[c.key]===undefined);
    const fec=S.col.has(g[0]),todos=L.every(c=>S.sel.has(c.key));
    lst+=`<section class="lg t-${g[3]}">`+grpH(g[0],g[4],g[1],g[2],L.length,fec,todos,gs,gl,true,pct(gs))+(fec?"":L.map(c=>cardHtml(c,used,true)).join(""))+`</section>`;
  });
  if(foldersD().length){const F=foldersD(),fec=S.col.has("man"),fs=F.reduce((a,c)=>a+(S.sizes[c.key]||0),0);
    lst+=`<section class="lg t-man">`+grpH("man","userfolder","Só manual","Suas pastas pessoais (somente leitura). Você decide o que remover.",F.length,fec,false,fs,F.some(c=>S.sizes[c.key]===undefined),false,pct(fs))+(fec?"":F.map(c=>cardHtml(c,used,false)).join(""))+`</section>`}
  const FR={cache:"Dados temporários dos apps",flatpakcache:"Temporários dos apps Flatpak",npm:"Downloads de programação (npm)",nvcache:"Gráficos da placa NVIDIA",steamshader:"Gráficos de jogos (Steam)",thumbs:"Miniaturas de imagens"},fn=c=>FR[c.key]||c.nome;
  const FRD={cache:"Confira item a item: alguns apps guardam login e extensões aqui. Perfil não é limpo por padrão.",flatpakcache:"Confira item a item: perfil, login e extensões ficam de fora; só cache de verdade é limpo.",npm:"Pacotes que o Node já baixou. Só baixa de novo se você precisar.",nvcache:"Gráficos pré-calculados da placa NVIDIA. Recriam sozinhos.",steamshader:"Gráficos pré-calculados dos jogos da Steam. Recriam sozinhos.",thumbs:"Miniaturas das suas imagens. São refeitas quando você abre a pasta."};
  const nf=b=>Math.round(b/4194304);
  const bubs=[...CD.map(c=>[c,(c.risco||"seguro")]),...foldersD().map(c=>[c,"man"])].filter(x=>S.sizes[x[0].key]>0).sort((a,b)=>S.sizes[b[0].key]-S.sizes[a[0].key]),bmax=bubs.length?S.sizes[bubs[0][0].key]:1,ord=[],bLoad=CD.some(c=>S.sizes[c.key]===undefined);
  bubs.forEach((x,i)=>{i%2?ord.push(x):ord.unshift(x)});
  const bub=(x,i,isLight)=>{const c=x[0],k=x[1],sz=S.sizes[c.key],man=k==="man",sel=!man&&S.sel.has(c.key),part=sel&&S.subex[c.key]&&S.subex[c.key].size,cl=k==="seguro"?"ok":k==="confira"?"warn":"man",foc=!man&&fc&&fc[0].key===c.key,at=man?`data-a="openfolder" data-v="${esc(c.key)}" title="Abrir pasta pessoal"`:`data-a="toggle" data-v="${esc(c.key)}" aria-pressed="${sel}" ${S.cleaning?"disabled":""}`;
    const metaTxt=man?"Somente leitura":(k==="seguro"?"Recria sozinho":"Revisar antes")+(man?"":c.lixeira?" · Lixeira":" · Apaga de vez")+(part?" · Parcial":"");
    const footAction=man?`<span class="bv">Abrir pasta ›</span>`:`<span class="bv" role="button" tabindex="0" data-a="focus" data-v="${esc(c.key)}" aria-label="Ver o que tem dentro de ${esc(fn(c))}">Ver dentro ›</span>`;
    return `<button type="button" class="mtile m-${cl}${isLight?" light":""}${sel?" on":""}${foc?" foc":""}" ${at} aria-label="${esc(fn(c))}, ${fmt(sz)}"><div class="mtop"><span class="mic">${svg(c.icon)}</span><em>${esc(fn(c))}</em>${man?"":`<span class="mchk" aria-hidden="true">✓</span>`}</div><div class="msz">${fmt(sz)}</div><div class="mfoot"><small>${metaTxt}</small>${footAction}</div></button>`};
  const HEAVY_MIN=100*1024*1024;
  const heavyBubs=bubs.filter(x=>S.sizes[x[0].key]>=HEAVY_MIN);
  const lightBubs=bubs.filter(x=>S.sizes[x[0].key]<HEAVY_MIN);
  const heavySum=heavyBubs.reduce((a,x)=>a+S.sizes[x[0].key],0);
  const lightSum=lightBubs.reduce((a,x)=>a+S.sizes[x[0].key],0);
  const hasSplit=heavyBubs.length>0&&lightBubs.length>0;
  const st=hasSplit?(S.sizeTab||"all"):"all";
  const szTabs=hasSplit&&!S.vlist?`<div class="sz-tabs" role="tablist" aria-label="Filtrar por peso dos arquivos"><button type="button" role="tab" class="${st==="all"?"on":""}" aria-selected="${st==="all"}" data-a="sizetab" data-v="all">Todos (${bubs.length})</button><button type="button" role="tab" class="${st==="heavy"?"on":""}" aria-selected="${st==="heavy"}" data-a="sizetab" data-v="heavy">Pesados (${heavyBubs.length})</button><button type="button" role="tab" class="${st==="light"?"on":""}" aria-selected="${st==="light"}" data-a="sizetab" data-v="light">Mais leves (${lightBubs.length})</button></div>`:"";
  const fc=S.focus?bubs.find(x=>x[1]!=="man"&&x[0].key===S.focus):null;
  const mk=bubs.filter(x=>x[1]!=="man"&&S.sel.has(x[0].key)),sk=[...S.sel],sEst=sk.reduce((a,q)=>a+selSize(q),0),grpOf=q=>bubs.filter(x=>x[1]===q);
  const fotos=b=>nf(b)>=2?`espaço para cerca de ${nf(b).toLocaleString("pt-BR")} fotos novas`:"";
  const totB=bubs.filter(x=>x[1]!=="man").reduce((a,x)=>a+S.sizes[x[0].key],0),pcT=totB?Math.min(100,Math.round(sEst/totB*100)):0;
  const leg=`<div class="bleg">${grpOf("seguro").length?`<button type="button" class="g1" data-a="bgrp" data-v="seguro" title="Marcar ou desmarcar os itens seguros"><i></i>Recria sozinho</button>`:""}${grpOf("confira").length?`<button type="button" class="g2" data-a="bgrp" data-v="confira" title="Marcar ou desmarcar os itens para revisar"><i></i>Revisar antes</button>`:""}${grpOf("man").length?`<span class="g3"><i></i>Pastas pessoais (só abrir)</span>`:""}</div>`;
  const mkc=mk.length?`<div class="mkc">${mk.map(x=>{const c=x[0],ex=S.subex[c.key]&&S.subex[c.key].size;return `<span class="ch b-${x[1]==="seguro"?"ok":"warn"}"><button type="button" data-a="focus" data-v="${esc(c.key)}">${esc(fn(c))} · <b>${fmt(selSize(c.key))}</b>${ex?" (em parte)":""}</button><button type="button" data-a="unmark" data-v="${esc(c.key)}" aria-label="Tirar ${esc(fn(c))} da limpeza" ${S.cleaning?"disabled":""}>✕</button></span>`}).join("")}</div>`:"";
  let head,cta="";
  if(!bubs.length&&bLoad){head=`<div class="bt">Procurando o que dá para limpar…</div>`}
  else if(!bubs.length){head=`<div class="bt">Tudo limpo por aqui</div><div class="bs">Não há arquivos temporários para apagar agora.</div>`}
  else{
    head=sk.length?`<div class="hx"><div class="hl">Você vai liberar</div><div class="hn" id="cnt">${fmt(S.shownEst||0)}</div><div class="tank" role="img" aria-label="${pcT}% do que dá para limpar está marcado"><i style="width:${pcT}%"></i></div><div class="bs">${sk.length===1?"1 item marcado":sk.length+" itens marcados"} de ${fmt(totB)} liberáveis${fotos(sEst)?" · "+fotos(sEst):""} ${S.dry?`<span class="badge warn">modo simulação</span>`:""}</div></div>`:`<div class="bt">O que você quer limpar?</div><div class="bs">Clique num cartão para marcar para limpeza ou em <b>Ver dentro ›</b> para conferir os itens antes.</div>`;
    if(sk.length)cta=`<div class="clean-bar"><div style="display:flex;align-items:center;gap:10px;flex-wrap:wrap"><button type="button" class="bundo" data-a="clearsel" ${S.cleaning?"disabled":""}>Desmarcar tudo</button>${szTabs}</div>${S.vlist?"":leg}</div>`+mkc;
    else if(safeSz)cta=`<div class="clean-bar"><div style="display:flex;align-items:center;gap:10px;flex-wrap:wrap"><button type="button" class="bsafe" data-a="picksafe" ${S.cleaning||safeLoad?"disabled":""}>Marcar o que é seguro · ${fmt(safeSz)}</button>${szTabs}</div>${S.vlist?"":leg}</div>`;
    else if(!S.vlist)cta=`<div class="clean-bar">${szTabs}${leg}</div>`;
  }
  let mosaicHtml="";
  if(!S.vlist&&bubs.length){
    if(hasSplit){
      if(st==="all"||st==="heavy"){
        mosaicHtml+=`<div class="mgroup"><div class="mgroup-head"><h4>Arquivos pesados</h4><span>${heavyBubs.length} ${heavyBubs.length===1?"item":"itens"} · ${fmt(heavySum)}</span></div><div class="mosaic">${heavyBubs.map((x,i)=>bub(x,i,false)).join("")}</div></div>`;
      }
      if(st==="all"||st==="light"){
        mosaicHtml+=`<div class="mgroup"><div class="mgroup-head"><h4>Arquivos mais leves</h4><span>${lightBubs.length} ${lightBubs.length===1?"item":"itens"} · ${fmt(lightSum)}</span></div><div class="mosaic mosaic-light">${lightBubs.map((x,i)=>bub(x,i,true)).join("")}</div></div>`;
      }
    }else{
      const allLight=heavyBubs.length===0;
      mosaicHtml=`<div class="mosaic${allLight?" mosaic-light":""}">${bubs.map((x,i)=>bub(x,i,allLight)).join("")}</div>`;
    }
  }
  const dtl=x=>{const c=x[0],k=x[1],sz=S.sizes[c.key],sel=S.sel.has(c.key),part=sel&&S.subex[c.key]&&S.subex[c.key].size,cl=k==="seguro"?"ok":"warn",op=S.open.has(c.key),dt=S.det[c.key],st=S.status[c.key]||"",stt=st==="run"?`<span class="mut small">limpando…</span>`:st==="ok"?`<span class="ok small">✓ limpo</span>`:st.startsWith("err:")?`<span class="err small">${esc(st.slice(4))}</span>`:"";
    const rows=op?`<div class="det">${!dt?`<span class="spin"></span>`:(dt.length?dt.map(y=>y.id?`<div class="subrow"><input type="checkbox" data-a="subtoggle" data-k="${esc(c.key)}" data-v="${esc(y.id)}" ${S.sel.has(c.key)&&!(S.subex[c.key]&&S.subex[c.key].has(y.id))?"checked":""} ${S.cleaning?"disabled":""} aria-label="Incluir ${esc(y.rotulo||y.nome)} na limpeza">${appIc(y)}<span class="sn" title="${esc(y.caminho||y.nome)}">${esc(y.rotulo||y.nome)}${y.caminho?`<em>${esc(y.caminho)}</em>`:""}${y.aviso?`<em>${esc(y.aviso)}</em>`:""}</span>${y.impacto?`<span class="imp imp-${esc(y.impacto)}">${esc(y.impacto_rotulo||y.impacto)}</span>`:""}<button type="button" class="btn sm" data-a="protectitem" data-k="${esc(c.key)}" data-v="${esc(y.id)}">${y.protegido?"Desproteger":"Proteger"}</button><span class="ss">${fmt(y.size)}</span></div>`:`<div><span>${esc(y.nome)}</span><span>${fmt(y.size)}</span></div>`).join(""):`<div>(nada para mostrar)</div>`)}</div>`:"";
    const bt=sel?(part?"✓ Marcado em parte · tocar para tirar":"✓ Marcado · tocar para tirar"):"Marcar para limpar";
    return `<div class="bdet card b-${cl}"><div class="bdh"><span class="bdo">${svg(c.icon)}</span><div class="bdm"><div class="be">${sel?"Marcado para limpar":"Ainda não marcado"}${stt?" · ":""}${stt}</div><div class="bdt">${esc(fn(c))}<span class="bsz">${part?fmt(selSize(c.key))+" de "+fmt(sz):fmt(sz)}</span></div><div class="bdd">${esc(FRD[c.key]||c.desc||"")}</div></div></div>${k==="confira"?`<div class="bdw">Cuidado: isto pode afetar algo que você usa. Confira os itens antes.</div>`:""}${c.root?`<div class="bdw">Vai pedir a sua senha.</div>`:""}${c.lixeira?`<div class="bdw">Vai para a lixeira: dá para restaurar depois na aba Lixeira.</div>`:`<div class="bdw">Apaga de vez, sem volta: não dá para restaurar.</div>`}<div class="bda"><button type="button" class="btn${sel?" pri":""} bdb" data-a="toggle" data-v="${esc(c.key)}" aria-pressed="${sel}" ${S.cleaning?"disabled":""}>${bt}</button><button type="button" class="bdl" data-a="details" data-v="${esc(c.key)}" aria-expanded="${op}">${op?(c.sub?"Fechar a lista de apps ▴":"Fechar os itens ▴"):(c.sub?"Ver os apps ▾":"Ver os itens ▾")}</button></div>${op&&c.sub?`<div class="bdh2">Marque só os apps que quiser limpar:</div>`:""}${rows}</div>`};
  const sheet=fc?`<div class="sheetbg" data-a="closefocus"></div><div class="sheet" role="dialog" aria-modal="true" aria-label="${esc(fn(fc[0]))}"><div class="sgrip"></div><button type="button" class="sx" data-a="closefocus" aria-label="Fechar">✕</button>${dtl(fc)}</div>`:"";
  const protN=protectedCount();
  const protBtn=`<button type="button" class="btn sm" data-a="openprot" title="Ver e remover pastas, caches e aplicativos protegidos">Protegidos${protN?` (${protN})`:""}</button>`;
  const sw=lst?`<div class="vsw-wrap">${protBtn}<button type="button" class="btn sm" data-a="refreshhome" ${S.cleaning?"disabled":""} title="Recalcular discos, caches e pastas agora">Atualizar</button><span class="vsw-lbl">Ver categorias como:</span><div class="vsw" role="tablist" aria-label="Modo de exibição"><button type="button" role="tab" class="${S.vlist?"":"on"}" aria-selected="${!S.vlist}" data-a="vmode" data-v="b">Mosaico</button><button type="button" role="tab" class="${S.vlist?"on":""}" aria-selected="${!!S.vlist}" data-a="vmode" data-v="l">Lista</button></div></div>`:`<div class="vsw-wrap">${protBtn}<button type="button" class="btn sm" data-a="refreshhome" ${S.cleaning?"disabled":""} title="Recalcular discos, caches e pastas agora">Atualizar</button></div>`;
  const bubH=(CD.length||bubs.length)?`<div class="bub card"><div class="clean-head"><div class="bh">${head}</div>${sw}</div>${cta}${S.vlist?"":(bubs.length?mosaicHtml:(bLoad?`<div class="bw"><span class="spin"></span></div>`:""))}</div>${S.vlist&&lst?`<div class="lst cats">${lst}</div>`:""}`:"";
  const lstH="";
  h+=bgRecsHtml()+bubH+trashHint()+histHtml()+lstH;
  const keys=[...S.sel],est=keys.reduce((a,k)=>a+selSize(k),0);
  if(keys.length)h+=`<div class="actionbar"><div class="in"><span class="grow mut small"><span class="fw600">${fmt(est)}</span> para liberar · ${keys.length} ${keys.length===1?"escolhida":"escolhidas"} ${S.dry?`<span class="badge warn">modo simulação</span>`:""}</span><button class="btn" data-a="clearsel" ${S.cleaning?"disabled":""}>Desmarcar</button><button class="btn" data-a="simbar" ${S.cleaning?"disabled":""}>Simular</button><button class="btn pri" data-a="clean" ${S.cleaning?"disabled":""}>${S.cleaning?"Limpando…":"Limpar agora"}</button></div></div>`;
  h+=sheet;
  $("#app").innerHTML=h;syncAppIcons($("#app"));S.pop=null;cntAnim(sk.length?sEst:0);
  document.querySelectorAll('input[data-ind="1"]').forEach(e=>{e.indeterminate=true});
}
function cntAnim(to){
  const el=document.getElementById("cnt");
  if(!el){S.shownEst=0;return}
  const from=S.shownEst||0;S.shownEst=to;
  if(from===to||(window.matchMedia&&matchMedia("(prefers-reduced-motion:reduce)").matches)){el.textContent=fmt(to);return}
  const t0=performance.now();
  (function f(t){const e=document.getElementById("cnt");if(!e||S.shownEst!==to)return;const p=Math.min(1,(t-t0)/380),k=1-Math.pow(1-p,3);e.textContent=fmt(from+(to-from)*k);if(p<1)requestAnimationFrame(f)})(t0);
}
function onlyOf(k){const ex=S.subex[k];if(!ex||!ex.size)return null;return (S.det[k]||[]).filter(x=>x.id&&!ex.has(x.id)).map(x=>x.id)}
function onlyQ(k){const o=onlyOf(k);return o&&o.length?"&only="+encodeURIComponent(JSON.stringify(o)):""}
function selSize(k){const base=S.sizes[k]||0,ex=S.subex[k];if(!ex||!ex.size)return base;return Math.max(0,base-(S.det[k]||[]).filter(x=>ex.has(x.id)).reduce((a,x)=>a+x.size,0))}
function cardHtml(c,used,temp){
  const sz=S.sizes[c.key],load=sz===undefined,frac=used&&sz?sz/used:0,st=S.status[c.key]||"";
  let stt="",riskBadge=(c.risco||"seguro")==="seguro"?`<span class="badge okb">Seguro</span>`:`<span class="badge warn">Confira</span>`;
  if(st==="run")stt=` <span class="spin"></span> <span class="mut small">limpando...</span>`;else if(st==="ok")stt=` <span class="ok small">✓ limpo</span>`;else if(st.startsWith("err:"))stt=` <span class="err small">${esc(st.slice(4))}</span>`;
  let h=`<div class="card"><div class="item">`;
  if(temp)h+=`<input type="checkbox" data-a="toggle" data-v="${esc(c.key)}" aria-label="Incluir ${esc(c.nome)} na limpeza" ${S.sel.has(c.key)?"checked":""} ${S.cleaning?"disabled":""}${S.sel.has(c.key)&&S.subex[c.key]&&S.subex[c.key].size?' data-ind="1"':""}>`;
  h+=ico(c.icon)+`<div class="body"><div class="top"><div><span class="nm">${esc(c.nome)}</span> ${riskBadge}${c.root?`<span class="badge">pede senha</span>`:""}${temp?(c.lixeira?`<span class="badge okb">lixeira · restaurável</span>`:`<span class="badge warn">apaga de vez</span>`):""}${stt}<div class="desc">${esc(c.desc)}</div></div><span class="sz">${load?`<span class="spin"></span>`:fmt(sz)}</span></div>`;
  h+=`<div class="bar thin mt10"><div class="seg" style="width:${Math.min(100,frac*100)}%;background:var(--acc)"></div></div>`;
  h+=`<div class="toolbar mt8"><button class="link" data-a="details" data-v="${esc(c.key)}">${S.open.has(c.key)?"Ocultar detalhes":"Ver detalhes"}</button>`;
  if(!temp)h+=`<button class="link" data-a="openfolder" data-v="${esc(c.key)}">Abrir pasta</button>`;
  h+=`</div>`;
  if(S.open.has(c.key)){const dt=S.det[c.key];h+=`<div class="det">${!dt?`<span class="spin"></span>`:(dt.length?dt.map(x=>x.id?`<div class="subrow"><input type="checkbox" data-a="subtoggle" data-k="${esc(c.key)}" data-v="${esc(x.id)}" ${S.sel.has(c.key)&&!(S.subex[c.key]&&S.subex[c.key].has(x.id))?"checked":""} ${S.cleaning?"disabled":""} aria-label="Incluir ${esc(x.rotulo||x.nome)} na limpeza">${appIc(x)}<span class="sn" title="${esc(x.caminho||x.nome)}">${esc(x.rotulo||x.nome)}${x.caminho?`<em>${esc(x.caminho)}</em>`:""}${x.aviso?`<em>${esc(x.aviso)}</em>`:""}</span>${x.impacto?`<span class="imp imp-${esc(x.impacto)}">${esc(x.impacto_rotulo||x.impacto)}</span>`:""}<button type="button" class="btn sm" data-a="protectitem" data-k="${esc(c.key)}" data-v="${esc(x.id)}">${x.protegido?"Desproteger":"Proteger"}</button><span class="ss">${fmt(x.size)}</span></div>`:`<div><span>${esc(x.nome)}</span><span>${fmt(x.size)}</span></div>`).join(""):`<div>(sem detalhes)</div>`)}</div>`}
  return h+`</div></div></div>`;
}

/* ---------- aplicativos ---------- */
function usoInfo(r){
  if(!r.ukey||S.use.state!=="done")return null;
  const u=S.use.data[r.ukey];if(!u)return null;
  const ev=(u.ev||[]).filter(e=>e&&e.ts);
  const tipEv=ev.slice(0,4).map(e=>`${e.src}${e.onde?`: ${short(e.onde)}`:""} — ${new Date(e.ts*1000).toLocaleDateString("pt-BR")}`).join("\n");
  if(u.now)return{txt:"Em uso agora",cls:"okb",tip:"Em execução neste momento."+(u.onde?`\n${short(u.onde)}`:""),onde:u.onde,ev,via:u.via,nvia:u.nvia};
  if(!u.ts){
    if(r.isDep&&r.nvia===0)return{txt:"Sem uso direto registrado",cls:"nada",tip:"Não encontrei abertura direta deste pacote. Ele pode ser exigido por outro pacote; confira o selo ao lado antes de remover.",onde:"",ev:[],via:u.via,nvia:u.nvia};
    return{txt:"Sem registro",cls:"nada",tip:"Não encontrei sinais de uso deste aplicativo."+(u.via&&u.via.length?`\nUsado por: ${u.via.join(", ")}`:""),onde:"",ev:[],via:u.via,nvia:u.nvia};
  }
  const d=daysSince(u.ts),thr=S.usoDias||S.cfg.dias_sem_uso;
  const txt=d<=0?"Usado hoje":d===1?"Usado ontem":(r.isDep?`App relacionado sem uso há ${d} dias`:`Não usado há ${d} dias`);
  const cls=d<=0?"hoje":(d>=thr&&(r.isDep||r.protectWhy)?"nada":d>=thr?"warn":d>=7?"velho":"rec");
  const src=u.src||"sinal de uso";
  const tip=`Último sinal: ${src}${u.onde?`\n${short(u.onde)}`:""}\n${new Date(u.ts*1000).toLocaleDateString("pt-BR")}`+(u.via&&u.via.length?`\nUsado por: ${u.via.slice(0,8).join(", ")}`:"")+(tipEv?`\n\n${tipEv}`:"");
  return{txt,cls,tip,onde:u.onde,ev,via:u.via,nvia:u.nvia};
}
function verNums(r){let s=(r.fver||"").match(/\d+(?:\.\d+)*/);s=s?s[0]:null;if(!s){const t=(r.title||"").match(/version\s+(\d+(?:\.\d+)*)/i);s=t?t[1]:null}return s?s.split(".").map(Number):null}
function cmpVer(a,b){for(let i=0;i<Math.max(a.length,b.length);i++){const d=(a[i]||0)-(b[i]||0);if(d)return d}return 0}
function marcarAntigos(rows){
  const g={};
  rows.forEach(r=>{if(r.fkind!=="runtime")return;const base=(r.title||"").replace(/\s*version\s+\d+(\.\d+)*/i,"").trim(),k=r.fid+"|"+(r.fbranch||"")+"|"+base;(g[k]=g[k]||[]).push(r)});
  Object.values(g).forEach(L=>{if(L.length<2)return;const vs=L.map(verNums);if(vs.some(v=>!v))return;let best=vs[0];vs.forEach(v=>{if(cmpVer(v,best)>0)best=v});L.forEach((r,i)=>{if(cmpVer(vs[i],best)<0)r.antigo=true})})
}
function usageOf(r){return r.ukey&&S.use.state==="done"?(S.use.data[r.ukey]||null):null}
function protLock(p){
  const w=p.protect_why;
  if(w==="terminal")return{l:"Terminal",t:"Ferramenta de terminal protegida (git, curl, compiladores...). Ela e tudo de que ela precisa ficam de fora da limpeza.",cls:"term"};
  if(w==="voce")return{l:"Sua lista",t:"Está na sua lista de proteção.",cls:"term"};
  return{l:"Protegido",t:"Pacote essencial do sistema",cls:"prot"};
}
function origemPills(r){
  const P=[];
  if(r.kind==="manual"){P.push(["op-manual","Manual","Instalado manualmente, fora do gerenciador de pacotes"]);
    if(/\.appimage$/i.test(r.path||""))P.push(["op-appimage","AppImage","Programa em arquivo AppImage"]);}
  else if(r.kind==="gamerunner"){P.push(["op-flatpak",r.source||"Runner","Instalado em "+prettyPath(r.path||"")]);}
  else if(r.kind==="flatpak")P.push(["op-flatpak","Flatpak","Instalado via Flatpak"]);
  else if(r.kind==="pacman")P.push(["op-pacman","pacman","Instalado pelo pacman (gerenciador de pacotes)"]);
  return P.map(p=>`<span class="opill ${p[0]}" title="${esc(p[2])}">${esc(p[1])}</span>`).join("");
}
function caminhoChip(r,i){
  if(r.kind!=="manual"||!r.path)return "";
  return `<span class="pathchip"><span class="pth" title="${esc(r.path)}">${esc(prettyPath(r.path))}</span><button type="button" class="pbtn" data-a="appcopypath" data-v="${i}" title="Copiar caminho" aria-label="Copiar caminho">${svg("copy")}</button><button type="button" class="pbtn" data-a="appopenfolder" data-v="${i}" title="Abrir pasta do programa" aria-label="Abrir pasta do programa">${svg("folder")}</button></span>`;
}
function buildRows(applyUsage){
  const A=S.apps;if(!A)return[];let rows=[];
  const pk=p=>{
    const dep=!p.app,nvia=p.nvia||0,apps=p.apps_usando||[],req=p.req||[];
    const badge=p.is_system?"Sistema":(dep?(nvia?("Usado por "+nvia+" app"+(nvia>1?"s":"")):(req.length?("Requerido por "+req.length+" pacote(s)"):"Sem app associado")):(p.reason==="explicit"?"Instalado por você":"Aplicativo"));
    return {title:p.display||p.name,sub:p.name+" · "+p.version,desc:p.desc,size:p.size,date:p.date,
      badge,isSystem:!!p.is_system,systemWhy:p.system_why||"",groups:p.groups||[],url:p.url||"",
      protectWhy:p.protect_why||"",canProtect:p.protect_why!=="sistema",dataSize:0,
      icon:p.icon||p.name,kind:"pacman",id:p.name,canOpen:!!p.app,ukey:"pacman:"+p.name,isDep:dep,isOrfao:!!p.orfao,isOpc:!!p.opcional_sem_uso,optfor:p.optfor||[],nvia,appsUsando:apps,requiredBy:req,
      actionLabel:dep?"Remover":"Desinstalar",
      lock:p.protected?protLock(p):(dep?(nvia?{l:"Necessário",t:"Usado por: "+apps.slice(0,12).join(", ")+(apps.length>12?"...":""),cls:"okb"}:(req.length?(p.orfao?{l:"Em cadeia",t:"Depende de outro pacote sem uso. Sai junto pela revisão de órfãos.",cls:"okb"}:{l:"Necessário",t:"Requerido por: "+req.slice(0,10).join(", ")+(req.length>10?"...":""),cls:"warn"}):null)):(p.req.length?{l:"Requerido",t:"Outros pacotes dependem dele: "+p.req.slice(0,10).join(", ")+(p.req.length>10?"...":""),cls:"warn"}:null))};
  };
  const fp=f=>{const rTitle=f.kind==="runtime"&&f.branch&&!String(f.name||"").includes(f.branch)?`${f.name} (${f.branch})`:f.name;return{title:rTitle,sub:f.id+(f.version?" · "+f.version:"")+(f.branch?" · ramo "+f.branch:""),desc:f.kind==="runtime"?"Runtime compartilhado do Flatpak":"",size:f.size,date:"",badge:f.kind==="runtime"?"Runtime compartilhado":"Flatpak",isSystem:false,systemWhy:"",groups:[],url:f.url||"",protectWhy:f.protect_why||"",canProtect:f.kind==="app",dataSize:f.data_size||0,icon:f.id,kind:"flatpak",id:f.id,inst:f.inst,canOpen:f.kind==="app",fid:f.id,fkind:f.kind,fver:f.version||"",fbranch:f.branch||"",farch:f.arch||"",fruntime:f.runtime||"",fusedBy:f.used_by||[],fextensions:f.extension_of||[],ukey:f.kind==="app"?"flatpak:"+f.id:"",lock:f.protected?{l:"Sua lista",t:"Está na sua lista de proteção.",cls:"term"}:null,
    actionLabel:"Desinstalar",
    lock:f.kind==="runtime"?{l:(f.used_by&&f.used_by.length)?("Compartilhado · "+f.used_by.length+" app"+(f.used_by.length>1?"s":"")):"Runtime",t:(f.used_by&&f.used_by.length)?("Runtime compartilhado (contado uma vez em Flatpak) — usado por: "+f.used_by.join(", ")+(f.extension_of&&f.extension_of.length?" · extensão do runtime "+f.extension_of.join(", "):"")):"Runtime/extensão gerenciada pelo Flatpak. A falta de referência direta não prova que está sobrando.",cls:"okb"}:null}};
  const mn=m=>({title:m.name,sub:m.path||m.shortcut,desc:m.shortcut?"Instalado manualmente. Atalho: "+m.shortcut:"AppImage sem atalho no menu.",size:m.size,date:"",badge:"Instalado manualmente",isSystem:false,systemWhy:"",groups:[],url:"",protectWhy:m.protect_why||"",canProtect:true,dataSize:0,icon:m.icon||m.id,kind:"manual",path:m.path||m.shortcut||"",id:m.id,canOpen:true,ukey:"manual:"+m.id,actionLabel:"Desinstalar",lock:m.protected?{l:"Sua lista",t:"Está na sua lista de proteção.",cls:"term"}:null});
  const gr=g=>({title:g.name,sub:prettyPath(g.path),desc:g.incomplete?"Download interrompido/parcial deixado pelo launcher ("+g.source+"). Seguro mover para a Lixeira.":"Camada opcional de compatibilidade para jogos ("+g.source+"). Vai para a Lixeira ao remover.",size:g.size,date:g.date||"",badge:g.source||"Proton / Runner",source:g.source||"Proton / Runner",usedBy:g.used_by||[],usedLabel:g.used_label||"",usedCls:g.used_cls||"nada",older:!!g.older,duplicate:!!g.duplicate,incomplete:!!g.incomplete,isSystem:false,systemWhy:"",groups:[],url:"",protectWhy:g.protect_why||"",canProtect:true,dataSize:0,icon:"",kind:"gamerunner",path:g.path,id:g.id,canOpen:false,ukey:"",actionLabel:"Remover",lock:g.protected?{l:"Sua lista",t:"Está na sua lista de proteção.",cls:"term"}:null});
  if(S.tab==="apps")rows=A.pacman.filter(p=>p.app).map(pk).concat(A.flatpak.filter(f=>f.kind==="app").map(fp),(A.manual||[]).map(mn));
  else if(S.tab==="gamedeps"){
    const rList=(A.game_runners||[]).map(gr);
    const sList=A.pacman.filter(isGameDepPkg).map(pk).concat(A.flatpak.filter(isGameDepFp).map(fp));
    if(S.gdf==="runners")rows=rList;
    else if(S.gdf==="sys")rows=sList;
    else rows=rList.concat(sList);
  }
  else if(S.tab==="deps")rows=A.pacman.filter(p=>!p.app).map(pk);
  else if(S.tab==="all")rows=A.pacman.map(pk);
  else{rows=A.flatpak.map(fp);marcarAntigos(rows);if(S.fk==="app")rows=rows.filter(r=>r.fkind==="app");else if(S.fk==="runtime")rows=rows.filter(r=>r.fkind==="runtime")}
  if(S.orfOnly&&S.tab!=="flatpak")rows=rows.filter(r=>r.isOrfao);
  if(S.opcOnly&&S.tab!=="flatpak")rows=rows.filter(r=>r.isOpc);
  if(S.sf==="sys")rows=rows.filter(r=>r.isSystem);
  else if(S.sf==="user")rows=rows.filter(r=>!r.isSystem);
  else if(S.sf==="prot")rows=rows.filter(r=>r.protectWhy==="sistema"||r.protectWhy==="voce");
  let q=S.q.trim().toLowerCase();
  if(q){
    const texto=[];
    q.split(/\s+/).filter(Boolean).forEach(tok=>{
      const m=tok.match(/^(tamanho|origem|usado-por|estado):(.+)$/);
      if(!m){texto.push(tok);return}
      const v=m[2];
      if(m[1]==="tamanho"){
        const sm=v.match(/^([<>]=?|=)?(\d+(?:[.,]\d+)?)(kib|mib|gib|tib|kb|mb|gb|tb|b)?$/);
        if(sm){const mult={b:1,kb:1024,kib:1024,mb:1024**2,mib:1024**2,gb:1024**3,gib:1024**3,tb:1024**4,tib:1024**4}[sm[3]||"mib"],lim=parseFloat(sm[2].replace(",","."))*mult,op=sm[1]||">=";
          rows=rows.filter(r=>op===">"?r.size>lim:op===">="?r.size>=lim:op==="<"?r.size<lim:op==="<="?r.size<=lim:r.size===lim)}
      }else if(m[1]==="origem"){
        if(v==="sistema")rows=rows.filter(r=>r.isSystem);
        else if(v==="usuario"||v==="usuário")rows=rows.filter(r=>!r.isSystem);
        else if(v==="protegidos"||v==="protegido")rows=rows.filter(r=>r.protectWhy==="sistema"||r.protectWhy==="voce");
        else if(v==="flatpak")rows=rows.filter(r=>r.kind==="flatpak");
      }else if(m[1]==="usado-por"){
        rows=rows.filter(r=>((r.appsUsando||[]).concat(r.requiredBy||[]).concat(r.fusedBy||[])).some(n=>n.toLowerCase().includes(v)));
      }else if(m[1]==="estado"){
        if(v==="orfao"||v==="órfao")rows=rows.filter(r=>r.isOrfao);
        else if(v==="opcional")rows=rows.filter(r=>r.isOpc);
        else if(v==="protegido")rows=rows.filter(r=>!!r.protectWhy);
        else if(v==="necessario"||v==="necessário")rows=rows.filter(r=>r.lock&&r.lock.l==="Necessário");
        else if(v==="antigo")rows=rows.filter(r=>r.antigo);
      }
    });
    q=texto.join(" ");
  }
  if(q)rows=rows.filter(r=>(r.title+" "+r.sub+" "+r.desc).toLowerCase().includes(q));
  if(applyUsage&&S.uf!=="all"&&S.use.state==="done"){
    const thr=S.usoDias||S.cfg.dias_sem_uso;
    rows=rows.filter(r=>{if(!r.ukey)return false;const u=usageOf(r);
      if(S.uf==="now")return !!(u&&u.now);
      if(S.uf==="old")return !!(u&&u.ts&&!u.now&&daysSince(u.ts)>=thr);
      if(S.uf==="none")return !(u&&u.ts)&&!(u&&u.now);
      return true});
  }
  const k=r=>{const u=usageOf(r);if(!u)return 0;if(u.now)return 9e12+1;return u.ts||1};
  if(S.sort==="size")rows.sort((a,b)=>b.size-a.size);else if(S.sort==="name")rows.sort((a,b)=>a.title.localeCompare(b.title));
  else if(S.sort==="uso")rows.sort((a,b)=>k(a)-k(b));else rows.sort((a,b)=>(b.date||"").localeCompare(a.date||""));
  return rows;
}
const GAME_DEP_RE=/^(proton|wine|winetricks|dxvk|vkd3d|umu-launcher|gamescope|gamemode|mangohud|goverlay|vkbasalt|protontricks|steamtinkerlaunch|steam-native|steam-devices|cachyos-gaming|lib32-(vulkan|mesa|nvidia|amdvlk|sdl|openal|gamemode|mangohud|vkd3d|dxvk|pipewire|libpulse|alsa|gnutls|gst|freetype|fontconfig|nss|gtk|libva|libvdpau|ocl|opencl|libglvnd)|vulkan-|mesa\b|mesa-|nvidia-utils|amdvlk|mingw-w64|sdl2|sdl3|openal|faudio|xpadneo|xone|joycond|openxr|monado|obs-vkcapture|shaderc|spirv-|glslang)/i;
const GAME_DEP_FP_RE=/(VulkanLayer|MangoHud|vkBasalt|gamescope|Proton|Wine|Steam\.CompatibilityTool|org\.winehq)/i;
function isGameDepPkg(p){
  const n=String(p.name||"");
  const d=String(p.desc||"");
  if(GAME_DEP_RE.test(n))return true;
  if(/\b(proton|wine|dxvk|vkd3d|vulkan|gamescope|gamemode|mangohud|steam runtime|direct3d|directx)\b/i.test(d))return true;
  return false;
}
function isGameDepFp(f){
  const s=String(f.id||"")+" "+String(f.name||"");
  return GAME_DEP_FP_RE.test(s);
}
function modoSw(){
  const m=S.modo==="avancado"?"avancado":"simples";
  return `<div class="modo-sw" role="group" aria-label="Modo de exibição"><button type="button" class="${m==="simples"?"on":""}" data-a="setmodo" data-v="simples" aria-pressed="${m==="simples"}">Simples</button><button type="button" class="${m==="avancado"?"on":""}" data-a="setmodo" data-v="avancado" aria-pressed="${m==="avancado"}">Avançado</button></div>`;
}
function singleBadge(r,u){
  if(r.isSystem)return {txt:"Sistema",cls:"sys",tip:r.systemWhy||"Componente do sistema operacional"};
  if(r.protectWhy==="voce")return {txt:"Protegido",cls:"hoje",tip:"Está na sua lista de proteção."};
  if(r.isOrfao)return {txt:"Órfão",cls:"inutil",tip:"Nenhum pacote exige este item."};
  if(r.isOpc)return {txt:"Opcional",cls:"opc",tip:"Recurso extra opcional de outros pacotes."};
  if(r.antigo)return {txt:"Versão antiga",cls:"velho",tip:"Há uma versão mais nova instalada."};
  if(u)return {txt:u.txt,cls:u.cls,tip:u.tip};
  if(r.badge==="Flatpak")return {txt:"Flatpak",cls:"nada",tip:"Aplicativo Flatpak"};
  return null;
}
function renderApps(keepFocus){syncSide();
  let h=`<div class="crumb">Aplicativos instalados</div>`;
  if(!S.apps){$("#app").innerHTML=h+`<div class="card"><div class="empty"><span class="spin"></span> Lendo os aplicativos instalados...</div></div>`;return}
  const av=S.modo==="avancado";
  const tabs=[["apps","Aplicativos"],["flatpak","Flatpak"],["gamedeps","Dependências de jogos"],["deps","Dependências"],["all","Pacotes"]];
  const base=buildRows(false),thr=S.usoDias||S.cfg.dias_sem_uso;
  const counts={all:base.length,now:0,old:0,none:0};
  if(S.use.state==="done")base.forEach(r=>{if(!r.ukey)return;const u=usageOf(r);if(u&&u.now)counts.now++;else if(u&&u.ts&&daysSince(u.ts)>=thr)counts.old++;else if(!(u&&u.ts)&&!(u&&u.now))counts.none++});
  S.rows=S.uf!=="all"&&S.use.state==="done"?base.filter(r=>{if(!r.ukey)return false;const u=usageOf(r);if(S.uf==="now")return !!(u&&u.now);if(S.uf==="old")return !!(u&&u.ts&&!u.now&&daysSince(u.ts)>=thr);if(S.uf==="none")return !(u&&u.ts)&&!(u&&u.now);return true}):base;
  const visibleRows=S.rows.slice(0,Math.max(50,S.appsLimit||100));
  const total=S.rows.reduce((a,r)=>a+r.size,0),lockedTotal=S.rows.filter(r=>r.lock).reduce((a,r)=>a+r.size,0),A=S.apps;
  const nPk=A.pacman.filter(p=>p.app).length,nGd=(A.game_runners||[]).length+A.pacman.filter(isGameDepPkg).length+A.flatpak.filter(isGameDepFp).length,tabN={apps:nPk+A.flatpak.filter(f=>f.kind==="app").length+(A.manual||[]).length,gamedeps:nGd,deps:A.pacman.length-nPk,all:A.pacman.length,flatpak:A.flatpak.length};
  const manualSum=(A.manual||[]).reduce((a,m)=>a+(m.size||0),0);
  const totalAll=A.pacman_total+A.flatpak_total+manualSum;
  const appsSum=(A.apps_total||0)+A.flatpak.filter(f=>f.kind==="app").reduce((a,f)=>a+(f.size||0),0)+manualSum;
  const restSum=Math.max(0,totalAll-appsSum);
  const tabExplain={
    apps:"Aplicativos principais (pacman + Flatpak + instalados manualmente). Os totais das abas são recortes do mesmo conjunto e não se somam.",
    flatpak:"Aplicativos e runtimes Flatpak. Runtimes compartilhados são listados uma vez.",
    gamedeps:"Camadas de compatibilidade, bibliotecas gráficas e pacotes que fazem jogos rodarem no Linux (Proton, Wine, Vulkan, DXVK, lib32, MangoHud, Gamescope, etc.).",
    deps:"Bibliotecas e dependências do pacman (incluídas também na aba Pacotes).",
    all:"Todos os pacotes do pacman (aplicativos + dependências; não soma com a aba Aplicativos)."
  }[S.tab]||"";
  const pctApps=totalAll>0?Math.min(100,Math.max(0,appsSum/totalAll*100)):0;
  const headLeft=av
    ?`<div><div class="apps-stats"><div class="apps-stat"><b>${num(tabN.apps)}</b><span>aplicativos</span></div><div class="apps-stat"><b>${num(A.flatpak.length)}</b><span>Flatpak</span></div><div class="apps-stat"><b>${fmt(totalAll)}</b><span>no total</span></div>${tabExplain?`<span class="apps-help" title="${esc(tabExplain)}" aria-label="${esc(tabExplain)}">?</span>`:""}</div><div class="apps-bar-wrap"><div class="apps-bar" role="img" aria-label="Apps ${fmt(appsSum)} · Sistema/deps/runtimes ${fmt(restSum)}"><i class="ab-apps" style="width:${pctApps.toFixed(1)}%"></i><i class="ab-rest" style="width:${(100-pctApps).toFixed(1)}%"></i></div><div class="apps-bar-leg"><span><i class="lg-apps"></i>Apps · ${fmt(appsSum)}</span><span><i class="lg-rest"></i>Sistema/deps/runtimes · ${fmt(restSum)}</span></div><div class="apps-deps">${num(A.deps_count||0)} dependências</div></div></div>`
    :`<div><div class="page-sub">${num(S.rows.length)} ${S.rows.length===1?"item":"itens"} · <span class="fw600">${fmt(total)}</span>${tabExplain?` <span class="apps-help" title="${esc(tabExplain)}" aria-label="${esc(tabExplain)}">?</span>`:""}</div></div>`;
  h+=`<div class="pagehead">${headLeft}</div><div class="apps-tabs-row"><div class="segctl" role="tablist" aria-label="Categorias">${tabs.map(t=>`<button role="tab" aria-selected="${S.tab===t[0]}" class="${S.tab===t[0]?"on":""}" data-a="apptab" data-v="${t[0]}">${t[1]}${av?`<span class="cnt">${num(tabN[t[0]])}</span>`:""}</button>`).join("")}</div>${modoSw()}</div>`;
  const nO=A.orfaos_count||0,nOp=A.opcionais_count||0;
  const semReg=S.use.state==="done"?base.filter(r=>r.ukey&&!r.isDep&&!((usageOf(r)||{}).ts)&&!((usageOf(r)||{}).now)):[];
  const semRegTotal=semReg.reduce((a,r)=>a+(r.size||0),0);
  if(S.tab!=="flatpak"){
    if(av){
      const cards=[];
      if(nO)cards.push(`<div class="asum warn card"><div class="ai">${svg("package")}</div><div class="at"><b>${num(nO)} ${nO===1?"órfão":"órfãos"} · ${fmt(A.orfaos_total||0)}</b><span title="Nenhum pacote exige estes itens. Confira a lista antes de remover.">Nenhum pacote exige. Confira antes.</span></div><div class="aa"><button class="btn" data-a="orfview">${S.orfOnly?"Tudo":"Ver"}</button><button class="btn" data-a="orphans">Revisar e remover</button></div></div>`);
      if(nOp)cards.push(`<div class="asum opc card"><div class="ai">${svg("package")}</div><div class="at"><b>${num(nOp)} ${nOp===1?"opcional":"opcionais"} · ${fmt(A.opcionais_total||0)}</b><span title="Recursos extras opcionais de outros pacotes.">Recurso extra opcional.</span></div><div class="aa"><button class="btn" data-a="opcview">${S.opcOnly?"Tudo":"Ver"}</button><button class="btn" data-a="opcionais">Revisar</button></div></div>`);
      if(cards.length)h+=`<div class="apps-summary adv-summary">${cards.join("")}</div>`;
      else if(S.tab==="deps"){
        const au=A.auditoria||{};
        if(!au.completa||au.revisao)h+=`<div class="orfb opc card"><div class="orfi">${svg("shield")}</div><div class="orft"><b>Auditoria precisa de revisão</b><span>Não há dependências confirmadas para remoção, mas ${num(au.revisao||0)} divergência(s) entre o grafo e o pacman precisam ser verificadas. Nenhum desses pacotes será recomendado para remoção.</span></div></div>`;
        else h+=`<div class="orfb ok card"><div class="orfi">${svg("shield")}</div><div class="orft"><b>Varredura cruzada concluída · tudo em ordem</b><span>Grafo de dependências e pacman confirmaram que não há dependências órfãs. ${num(A.protegidos_count||0)} pacotes essenciais estão protegidos.</span></div></div>`;
      }
    }else if(nO){
      h+=`<div class="apps-slim-bar"><span><b>${num(nO)} ${nO===1?"pacote órfão":"pacotes órfãos"}</b> · ${fmt(A.orfaos_total||0)} sem uso por outros programas.</span><div style="display:flex;gap:8px;flex:none"><button class="btn subtle" data-a="orfview">${S.orfOnly?"Mostrar tudo":"Ver quais"}</button><button class="btn subtle" data-a="orphans">Revisar e remover</button></div></div>`;
    }
  }
  const cntU=t=>t!=="all"&&S.use.state==="done"?`<span class="cnt">${num(counts[t])}</span>`:"";
  const segUso=[["all","Todos"],["now","Em uso agora"],["old","Não usado há"],["none","Sem registro de uso"]].map(([k,l])=>{
    const on=S.uf===k;
    if(k==="old")return `<span class="segpair${on?" on":""}"><button class="${on?"on":""}" data-a="uf" data-v="old" aria-pressed="${on}">${l}${cntU("old")}</button><span class="selwrap mini"><select id="usodias" aria-label="Dias sem uso">${DIAS.map(n=>`<option value="${n}"${n===thr?" selected":""}>${n} dia${n>1?"s":""}</option>`).join("")}</select></span></span>`;
    return `<button class="${on?"on":""}" data-a="uf" data-v="${k}" aria-pressed="${on}">${l}${cntU(k)}</button>`}).join("");
  const segOrigem=S.tab!=="flatpak"?`<div class="fgrp"><span class="flab">Origem</span><div class="segctl" role="group" aria-label="Filtrar por origem">${[["all","Tudo"],["user","Usuário"],["sys","Sistema"],["prot","Protegidos"]].map(t=>`<button class="${S.sf===t[0]?"on":""}" data-a="sf" data-v="${t[0]}" aria-pressed="${S.sf===t[0]}">${t[1]}</button>`).join("")}</div></div>`:"";
  const segTipo=S.tab==="flatpak"?`<div class="fgrp"><span class="flab">Tipo</span><div class="segctl" role="group" aria-label="Filtrar por tipo">${[["all","Tudo"],["app","Apps"],["runtime","Runtimes"]].map(t=>`<button class="${S.fk===t[0]?"on":""}" data-a="fk" data-v="${t[0]}" aria-pressed="${S.fk===t[0]}">${t[1]}</button>`).join("")}</div></div>`:"";
  const nFilt=(S.uf!=="all"?1:0)+(S.sf!=="all"?1:0)+(S.fk!=="all"?1:0)+(S.orfOnly?1:0)+(S.opcOnly?1:0);
  const filtrado=S.q||nFilt>0;
  const mostrarFiltros=S.filtersOpen||nFilt>0;
  h+=`<div class="stickybar"><div class="card compact fbar">`
    +`<div class="fb-tools"><div class="search">${svg("search")}<input id="q" placeholder="Buscar aplicativo..." value="${esc(S.q)}" aria-label="Pesquisar aplicativos"></div>${semReg.length&&S.tab!=="flatpak"?`<button type="button" class="semreg-chip${S.uf==="none"?" on":""}" data-a="uf" data-v="${S.uf==="none"?"all":"none"}" title="${num(semReg.length)} apps sem registro de uso. Não prova que sejam inúteis.">${num(semReg.length)} sem uso · ${fmt(semRegTotal)}</button>`:""}<span class="selwrap"><select id="sort" aria-label="Ordenar por">${[["size","Maior tamanho"],["name","Nome (A–Z)"],["date","Mais recentes"],["uso","Mais tempo sem uso"],["origem","Agrupar por origem"]].map(o=>`<option value="${o[0]}"${S.sort===o[0]?" selected":""}>${o[1]}</option>`).join("")}</select></span><button class="btn${mostrarFiltros?" on":""}" data-a="togglefilters" aria-expanded="${mostrarFiltros}">Filtros${nFilt?` (${nFilt})`:""}</button><button class="btn" data-a="appsrefresh" title="Reler pacotes e uso">Atualizar</button></div>`
    +(mostrarFiltros?`<div class="fb-filters"><div class="fb-hint">Filtros de texto na busca: tamanho:&gt;100mb · origem:sistema · usado-por:nome · estado:orfao</div><div class="fgrp"><span class="flab">Uso</span><div class="segctl" role="group" aria-label="Filtrar por uso">${segUso}</div>${S.use.state!=="done"?`<span class="mut small"><span class="spin"></span> calculando uso...</span>`:""}</div>${segOrigem}${segTipo}<div class="fsum"><span>${num(S.rows.length)} ${S.rows.length===1?"item":"itens"} · <span class="fw600">${fmt(total)}</span>${av?" exibidos":""}${av&&lockedTotal?` · ${fmt(lockedTotal)} protegidos/necessários`:""}</span>${filtrado?`<button class="link" data-a="clearfilters">Limpar filtros</button>`:""}</div></div>`:"")
    +`</div></div>`;
  if(S.tab==="flatpak"){const vel=S.rows.filter(r=>r.antigo);if(vel.length)h+=`<div class="tip">${vel.length} runtime(s) em versão antiga (${fmt(vel.reduce((a,r)=>a+r.size,0))}). Se nenhum app usa, dá para remover em <button class="link" data-a="view" data-v="home">Visão geral › Runtimes Flatpak sem uso</button>.</div>`}
  if(S.tab==="gamedeps"){
    const nRun=(A.game_runners||[]).length;
    const nSys=A.pacman.filter(isGameDepPkg).length+A.flatpak.filter(isGameDepFp).length;
    const nUnused=(A.game_runners||[]).filter(g=>!g.protected&&(!(g.used_by&&g.used_by.length)||g.incomplete)).length;
    const gdf=S.gdf||"all";
    h+=`<div class="row between mb10" style="gap:10px;flex-wrap:wrap"><div class="segctl" role="group" aria-label="Filtrar dependências de jogos"><button type="button" class="${gdf==="all"?"on":""}" data-a="gdf" data-v="all">Tudo (${num(nRun+nSys)})</button><button type="button" class="${gdf==="runners"?"on":""}" data-a="gdf" data-v="runners">Protons e runners (${num(nRun)})</button><button type="button" class="${gdf==="sys"?"on":""}" data-a="gdf" data-v="sys">Bibliotecas e sistema (${num(nSys)})</button></div><div class="row" style="gap:8px;flex-wrap:wrap">${nUnused?`<button type="button" class="btn sm" data-a="gdfselunused" title="Marcar apenas runners sem nenhum jogo/garrafa usando e downloads incompletos">Selecionar sem uso (${num(nUnused)})</button>`:""}<span class="mut small">Protons e runners removidos vão para a Lixeira.</span></div></div>`;
  }
  if(!S.rows.length)h+=`<div class="card"><div class="empty apps-empty"><div class="ae-ic">${svg("search")}</div><b>${S.use.state!=="done"?"Calculando uso...":"Nenhum aplicativo encontrado"}</b>${S.use.state==="done"?`<span>Tente outro termo ou limpe os filtros para ver tudo de novo.</span>`:""}${filtrado?"<div class='mt10'><button class='btn' data-a='clearfilters'>Limpar filtros</button></div>":""}</div></div>`;
  else{
    let displayRows=visibleRows.map((r,i)=>({r,i,group:null,inGroup:false}));
    if(S.sort==="origem"){
      const ord={pacman:0,flatpak:1,manual:2},lbl={pacman:"pacman",flatpak:"Flatpak",manual:"Manuais"};
      const sorted=[...displayRows].sort((a,b)=>(ord[a.r.kind]-ord[b.r.kind])||(b.r.size-a.r.size));
      displayRows=sorted.map((x,j)=>({...x,ogroup:(j===0||sorted[j-1].r.kind!==x.r.kind)?{label:lbl[x.r.kind],n:sorted.filter(y=>y.r.kind===x.r.kind).length,total:sorted.filter(y=>y.r.kind===x.r.kind).reduce((a,y)=>a+y.r.size,0)}:null}));
    }
    if(av&&S.tab==="deps"){
      const grupos=new Map();
      displayRows.forEach(x=>{const apps=x.r.appsUsando||[];if(apps.length===1){if(!grupos.has(apps[0]))grupos.set(apps[0],[]);grupos.get(apps[0]).push(x)}});
      const agrupados=new Set([...grupos.values()].filter(L=>L.length>1).flat());
      const unidades=[],vistos=new Set();
      displayRows.forEach(x=>{
        if(agrupados.has(x)){const k=x.r.appsUsando[0];if(vistos.has(k))return;vistos.add(k);const L=grupos.get(k);unidades.push({group:k,items:L,total:L.reduce((a,y)=>a+y.r.size,0)})}
        else unidades.push({group:null,items:[x],total:x.r.size});
      });
      displayRows=unidades.flatMap(u=>u.items.map((x,j)=>({...x,group:u.group&&j===0?u:null,inGroup:!!u.group})));
    }
    const maxSz=Math.max(1,...visibleRows.map(r=>r.size||0));
    h+=`<div class="list${av?" adv-list":""}">`+(av?`<div class="adv-head"><span></span><span>Pacote</span><span>Estado · Tamanho</span></div>`:"")+displayRows.map(({r,i,group,inGroup,ogroup})=>{const u=usoInfo(r);
      const sb=singleBadge(r,u);
      const metaParts=[origemPills(r)];
      if(av){
        if(r.kind==="manual")metaParts.push(caminhoChip(r,i));
        else metaParts.push(`<span class="meta-txt">${esc((r.isDep?r.sub.split(" · ").slice(1).join(" · ")||r.sub:r.sub).replace(/ · /g," • "))}</span>`);
        if(r.isSystem)metaParts.push(`<span class="u sys" title="${esc(r.systemWhy||"Componente do sistema operacional")}">Sistema</span>`);
        else if(r.badge&&(r.kind==="pacman"||r.fkind==="runtime")&&!(r.isDep&&r.nvia))metaParts.push(`<span class="meta-txt">${esc(r.badge)}</span>`);
        if(r.kind==="gamerunner"){
          if(r.usedLabel)metaParts.push(`<span class="u ${r.usedCls||"nada"}" title="${esc(r.usedBy&&r.usedBy.length?"Usado em: "+r.usedBy.join(", "):r.usedLabel)}">${esc(r.usedLabel)}</span>`);
          if(r.older)metaParts.push(`<span class="u velho" title="Há uma versão mais nova deste runner na mesma pasta.">Versão mais antiga</span>`);
          if(r.duplicate)metaParts.push(`<span class="u warn" title="Existe outra pasta com o mesmo nome (diferença apenas de maiúsculas/minúsculas).">Duplicado</span>`);
        }
        if(u)metaParts.push(`<span class="u ${u.cls}" title="${esc(u.tip)}">${esc(u.txt)}</span>`);
        if(r.isOrfao)metaParts.push(`<span class="u inutil" title="Nenhum aplicativo instalado usa este pacote.">Órfão</span>`);
        if(r.isOpc)metaParts.push(`<span class="u opc" title="Ninguém exige este pacote; ele só é um recurso opcional de: ${esc(r.optfor.slice(0,8).join(", ")||"outros pacotes")}.">Opcional</span>`);
        if(r.antigo)metaParts.push(`<span class="u velho" title="Há uma versão mais nova instalada.">Versão antiga</span>`);
      }else{
        if(r.kind==="manual")metaParts.push(caminhoChip(r,i));
        if(r.kind==="gamerunner"){
          if(r.usedLabel)metaParts.push(`<span class="u ${r.usedCls||"nada"}" title="${esc(r.usedBy&&r.usedBy.length?"Usado em: "+r.usedBy.join(", "):r.usedLabel)}">${esc(r.usedLabel)}</span>`);
          if(r.older)metaParts.push(`<span class="u velho" title="Há uma versão mais nova deste runner na mesma pasta.">Versão mais antiga</span>`);
          if(r.duplicate)metaParts.push(`<span class="u warn" title="Existe outra pasta com o mesmo nome (diferença apenas de maiúsculas/minúsculas).">Duplicado</span>`);
        }
        if(sb&&sb.txt!=="Flatpak")metaParts.push(`<span class="u ${sb.cls}" title="${esc(sb.tip)}">${esc(sb.txt)}</span>`);
      }
      const meta=av?`<span class="meta-cols"><span class="mc mc-orig">${origemPills(r)}</span><span class="mc mc-info">${metaParts.slice(1).filter(Boolean).join("")}</span></span>`:metaParts.filter(Boolean).join("");
      const exp=S.appOpen&&S.appOpen.has(r.id);
      let extra=[];
      if(r.desc)extra.push(esc(r.desc));
      if(r.kind==="gamerunner"){
        if(r.usedBy&&r.usedBy.length)extra.push(`<b>Usado em:</b> ${esc(r.usedBy.slice(0,8).join(", "))}${r.usedBy.length>8?` +${r.usedBy.length-8}`:""}`);
        if(r.date)extra.push(`<b>Instalado/atualizado em:</b> ${esc(r.date)}`);
        extra.push(`<b>Local:</b> <code>${esc(prettyPath(r.path||""))}</code> <button type="button" class="link" style="margin:0 0 0 6px" data-a="appopenfolder" data-v="${i}">Abrir pasta</button>`);
      }
      if(!av&&r.kind!=="manual"&&r.kind!=="gamerunner")extra.push(`<span class="mut">${esc(r.sub)}</span>`);
      if(u){
        if(u.via&&u.via.length)extra.push(`<b>Usado por:</b> ${esc(u.via.slice(0,5).join(", "))}${u.via.length>5?` +${u.via.length-5}`:""}`);
        else if(u.onde)extra.push(`<b>${u.now?"Em execução":"Último sinal"}:</b> ${esc(short(u.onde))}`);
      }else if(S.use.state==="done"&&r.isDep&&r.nvia===0){
        extra.push(r.requiredBy&&r.requiredBy.length?`Exigido por: ${esc(r.requiredBy.slice(0,5).join(", "))}${r.requiredBy.length>5?` +${r.requiredBy.length-5}`:""}`:(r.isOpc&&r.optfor.length?`Opcional de ${esc(r.optfor.slice(0,4).join(", "))}`:`Sem app gráfico associado`));
      }
      if(r.dataSize>0)extra.push(`<b>Dados pessoais:</b> ${fmt(r.dataSize)} (mantidos ao desinstalar)`);
      const icon=(r.isDep||r.fkind==="runtime")
        ?`<div class="aic aic-pkg" aria-hidden="true">${svg("package")}</div>`
        :`<div class="aic">${esc((r.title[0]||"?").toUpperCase())}<img loading="lazy" alt="" src="/icon?n=${encodeURIComponent(r.icon)}"></div>`;
      const showDetail=exp&&extra.length>0;
      const groupHead=(ogroup?`<div class="app-group ogroup"><div><b>${esc(ogroup.label)}</b> <span>${ogroup.n} ${ogroup.n===1?"item":"itens"}</span></div><strong>${fmt(ogroup.total)}</strong></div>`:"")+(group?`<div class="app-group"><div><b>${esc(group.group)}</b> <span>usa ${group.items.length} dependências abaixo</span></div><strong>${fmt(group.total)}</strong></div>`:"");
      const lockIcon=r.lock?(r.lock.cls==="warn"?svg("alert"):(r.lock.cls==="okb"?svg("package"):svg("shield"))):"";
      const skey=r.kind+":"+r.id;
      const isChecked=!!(S.appSel&&S.appSel.has(skey));
      const chkHtml=r.lock?`<span class="app-chk-sp" aria-hidden="true"></span>`:`<input type="checkbox" class="app-chk" data-a="apppick" data-v="${i}" ${isChecked?"checked":""} aria-label="Selecionar ${esc(r.title)}">`;
      return groupHead+`<article class="card app app-item${r.isOrfao?" orf":""}${r.isOpc?" opcl":""}${inGroup?" in-group":""}${isChecked?" on":""}" data-a="appexpand" data-v="${esc(r.id)}" title="Ver detalhes de ${esc(r.title)}">
        <div class="app-lead">${chkHtml}${icon}</div>
        <div class="mid app-item-main">
          <div class="app-item-heading"><div class="t" title="${esc(r.title)}">${esc(r.title)}</div><div class="app-item-size-inline">${r.kind==="manual"&&!r.size?"—":fmt(r.size)}</div></div>
          ${meta?`<div class="s">${meta}</div>`:""}
          ${showDetail?`<div class="app-extra">${extra.join("<br>")}</div>`:""}
        </div>
        <div class="r app-item-actions">
          <div class="szwrap"><div class="sz2"${r.date?` title="Instalado em ${esc(r.date)}"`:""}>${r.kind==="manual"&&!r.size?"—":fmt(r.size)}</div><div class="szbar" aria-hidden="true"><i style="width:${Math.max(2,Math.round((r.size||0)/maxSz*100))}%"></i></div></div>
          <div class="app-btnrow">${r.canOpen?`<button class="btn" data-a="appopen" data-v="${i}" title="Abrir ${esc(r.title)}">Abrir</button>`:""}${r.canProtect?`<button class="btn" data-a="appprotect" data-v="${i}" title="Proteger ${esc(r.title)} de limpezas e desinstalação">${r.protectWhy==="voce"?"Desproteger":"Proteger"}</button>`:""}${r.lock?`<span class="pill ${r.lock.cls||""}" title="${esc(r.lock.t)}">${lockIcon}<span>${esc(r.lock.l)}</span></span><button class="btn dng" data-a="noop" disabled title="${esc(r.lock.t)}">${esc(r.actionLabel)}</button>`:`<button class="btn dng" data-a="uninstall" data-v="${i}" title="${esc(r.actionLabel)} ${esc(r.title)}">${esc(r.actionLabel)}</button>`}</div>
        </div>
      </article>`}).join("")+`</div>`;
    if(S.rows.length>visibleRows.length)h+=`<div class="card compact" style="display:flex;align-items:center;justify-content:space-between;gap:12px;margin-top:10px"><span class="mut small">Mostrando ${num(visibleRows.length)} de ${num(S.rows.length)} itens. A lista carrega em partes para manter a janela fluida.</span><button class="btn pri" data-a="appsmore">Mostrar mais 100</button></div>`;
  }
  if(S.use.erro)h+=`<div class="tip">Não foi possível estimar o uso: ${esc(S.use.erro)}</div>`;
  if(S.appSel&&S.appSel.size){
    const selArr=[...S.appSel.values()];
    const selTot=selArr.reduce((a,x)=>a+(x.size||0),0);
    h+=`<div class="actionbar"><div class="in"><span class="grow mut small"><b>${num(selArr.length)}</b> ${selArr.length===1?"item selecionado":"itens selecionados"} · <b>${fmt(selTot)}</b>${S.dry?` <span class="badge warn">modo simulação</span>`:""}</span><button type="button" class="btn" data-a="appclear">Desmarcar tudo</button><button type="button" class="btn danger" data-a="appbulk">Remover selecionados</button></div></div>`;
  }
  $("#app").innerHTML=h;syncAppIcons($("#app"));
  if(keepFocus){const q=$("#q");q.focus();q.setSelectionRange(q.value.length,q.value.length)}
}
function unIcon(r,cls){
  if(r.kind==="orfaos"||r.kind==="opcionais"||r.isDep)return `<div class="un-ic ${cls||""}">${svg("package")}</div>`;
  return `<div class="un-ic ${cls||""}">${esc((r.title[0]||"?").toUpperCase())}<img loading="lazy" alt="" src="/icon?n=${encodeURIComponent(r.icon||r.id)}"></div>`;
}
function unHead(r,sub,cls,alerta){
  return `<div class="un-head">${unIcon(r,cls)}<div><h4>${esc(r.title)}</h4><div class="un-sub">${sub}</div></div>${alerta?`<div class="un-alert" aria-hidden="true">${svg("alert")}</div>`:""}</div>`;
}
function unList(items,empty){
  if(!items||!items.length)return `<div class="un-empty">${empty}</div>`;
  return `<ul class="un-list">${items.map(i=>`<li><span><span class="nm">${esc(i.display||i.name)}</span>${i.motivo?`<small>${esc(i.motivo)}</small>`:""}${i.display&&i.display!==i.name?`<small>${esc(i.name)}${i.version?" · "+esc(i.version):""}</small>`:""}</span><em>${fmt(i.size||0)}</em></li>`).join("")}</ul>`;
}
function unModal(){
  const u=S.un;if(!u){modal("");return}
  const r=u.r;let h="";
  const choice=u.choice||"com";
  const excl=r.kind==="flatpak"?(u.runtime&&u.runtime.exclusivo?[u.runtime]:[]):(u.deps_exclusivas||[]);
  const mantidas=r.kind==="flatpak"?(u.runtime&&!u.runtime.exclusivo?[Object.assign({},u.runtime,{motivo:"Usado também por "+(u.runtime.outros||[]).join(", ")})]:[]):(u.deps_mantidas||[]);
  const sizeCom=u.size_com_deps!=null?u.size_com_deps:(u.size||r.size||0);
  const sizeSo=u.size_so_app!=null?u.size_so_app:(r.size||0);
  const dataAdd=(u.removeData&&u.data_size>0)?u.data_size:0;
  const chosenSize=(choice==="com"?sizeCom:sizeSo)+dataAdd;
  const sai=choice==="com"?(u.items&&u.items.length?u.items:[{name:r.id,display:r.title,size:r.size}]):[{name:r.id,display:r.title,size:sizeSo,motivo:"Só o aplicativo"}];
  if(u.state==="loading"){
    h=`<div class="un-wrap">${unHead(r,"Verificando dependências…","un-run-ic")}<div class="mut">Conferindo o que sai junto, o que é compartilhado e o que deve ficar.</div><div class="un-skel" style="width:82%"></div><div class="un-skel" style="width:64%"></div><div class="un-skel" style="width:73%"></div><div class="un-bar"><i></i></div></div>`;
  }
  else if(u.state==="ready"&&r.kind==="manual"){
    const sel=u.extras||[],tot=u.items.reduce((a,i)=>a+(i.marcado||sel.includes(i.path)?i.size:0),0);
    h=`<div class="un-wrap">${unHead(r,u.script?"Script · Vai para a Lixeira":"Vai para a Lixeira")}<ul class="un-list">${u.items.map((i,j)=>`<li><label class="chk"><input type="checkbox" data-a="unextra" data-v="${j}" ${i.marcado||sel.includes(i.path)?"checked":""} ${i.opcional?"":"disabled"}> <span><span class="nm">${esc(i.papel)}</span><small style="word-break:break-all">${esc(i.path)}</small></span></label><em>${fmt(i.size)}</em></li>`).join("")}</ul>${(u.avisos||[]).map(a=>`<div class="warnbox mt10">${esc(a)}</div>`).join("")}<div class="tip mt10">Confira a lista. Dá para restaurar na Lixeira; o espaço só é liberado quando ela for esvaziada.</div><div class="btns"><button class="btn" data-a="closemodal">Cancelar</button><button class="btn danger" data-a="confirmuninstall">Mover ${fmt(tot)} para a Lixeira</button></div></div>`;
  }
  else if(u.state==="ready"&&(r.kind==="orfaos"||r.kind==="opcionais")){
    const titulo=r.kind==="orfaos"?`Remover ${u.pkgs.length} dependências órfãs?`:`Remover ${u.pkgs.length} ${u.pkgs.length===1?"pacote opcional":"pacotes opcionais"}?`;
    h=`<div class="un-wrap"><div class="un-head"><div class="un-ic">${svg("package")}</div><div><h4>${titulo}</h4><div class="un-sub">${r.kind==="orfaos"?"Nenhum pacote exige estes itens.":"Recursos extras que nenhum programa exige."}</div></div></div>`
      +`<div class="un-sum"><div><b>${fmt(u.size)}</b><span>espaço liberado</span></div><div><b>${num(u.pkgs.length)}</b><span>pacotes que saem</span></div><div><b>0</b><span>programas afetados</span></div></div>`
      +`<details class="un-sec" open><summary>Pacotes que serão removidos <span>${fmt(u.size)}</span></summary>${unList((u.items||[]).map(i=>({name:i.name,size:i.size,motivo:i.optfor&&i.optfor.length?"Opcional de "+i.optfor.join(", "):""})),"Nada para remover.")}</details>`
      +(r.kind==="opcionais"?`<div class="warnbox mt10"><b>Confira:</b> se você usa algum desses programas com o recurso extra (por exemplo, imagens no fastfetch), mantenha o pacote.</div>`:"")
      +`<div class="tip mt10">A lista removida fica salva em <code>removidos-*.txt</code> para reinstalar depois. Suas configurações na pasta pessoal não são apagadas. Pode ser solicitada sua senha.</div>`
      +`<div class="btns"><button class="btn" data-a="closemodal">Cancelar</button><button class="btn danger" data-a="confirmuninstall">Remover · ${fmt(u.size)}</button></div></div>`;
  }
  else if(u.state==="ready"&&r.kind==="gamerunner"){
    h=`<div class="un-wrap">${unHead(r,esc(u.source||r.badge||"Proton / Runner")+" · opcional")}`
      +`<div class="un-sum"><div><b>${fmt(u.size||r.size)}</b><span>movidos para a Lixeira</span></div><div><b>Restaurável</b><span>dá para desfazer depois</span></div></div>`
      +`<div class="tip mt10">Pasta: <code>${esc(prettyPath(u.path||r.path||r.id))}</code><br>Este runner opcional será movido para a <b>Lixeira</b> (não pede senha). Se algum jogo parar de abrir com essa versão, basta restaurar na aba Lixeira.</div>`
      +`<div class="btns"><button class="btn" data-a="closemodal">Cancelar</button><button class="btn danger" data-a="confirmuninstall">Mover para lixeira · ${fmt(u.size||r.size)}</button></div></div>`;
  }
  else if(u.state==="ready"){
    const rec=excl.length
      ?(r.kind==="flatpak"
        ?`<b>Recomendado: remover junto.</b> O runtime só é usado por este aplicativo; se ficar, só ocupa espaço.`
        :`<b>Recomendado: remover junto.</b> ${excl.length===1?"1 dependência só existe":""+excl.length+" dependências só existem"} por causa deste aplicativo. Se ficarem, viram órfãs. As compartilhadas ficam de qualquer jeito.`)
      :(r.kind==="flatpak"
        ?`<b>O runtime deve ficar.</b> Ele é compartilhado com outros aplicativos Flatpak, então só o aplicativo será removido.`
        :`<b>Nenhuma dependência exclusiva.</b> As dependências deste aplicativo são compartilhadas com o sistema ou outros programas, então devem ficar. Só o aplicativo sai.`);
    const choicesHtml=excl.length
      ?`<div class="un-choices" role="radiogroup" aria-label="O que remover">`
        +`<button type="button" class="un-choice${choice==="com"?" on":""}" data-a="unchoice" data-v="com" role="radio" aria-checked="${choice==="com"}"><b><span class="dot"></span>App + dependências exclusivas <span class="un-badge">Recomendado</span></b><small>Remove o aplicativo e o que só ele usa. Dependências compartilhadas e do sistema ficam.</small><span class="un-free">Libera ${fmt(sizeCom)}</span></button>`
        +`<button type="button" class="un-choice${choice==="so"?" on":""}" data-a="unchoice" data-v="so" role="radio" aria-checked="${choice==="so"}"><b><span class="dot"></span>Só o aplicativo</b><small>Mantém todas as dependências instaladas. As exclusivas podem aparecer depois como órfãs.</small><span class="un-free">Libera ${fmt(sizeSo)}</span></button>`
        +`</div>`
      :"";
    const dataBox=u.data_size>0
      ?`<label class="chk mt10" style="padding:12px 14px;border-radius:12px;border:1.5px solid ${u.removeData?"var(--accb)":"color-mix(in srgb,var(--warn) 48%,var(--line))"};background:${u.removeData?"color-mix(in srgb,var(--acc) 12%,var(--card2))":"color-mix(in srgb,var(--warn) 7%,var(--card2))"};align-items:flex-start;gap:12px;cursor:pointer">`
        +`<input type="checkbox" data-a="unremdata" ${u.removeData?"checked":""} style="margin-top:3px;transform:scale(1.15)">`
        +`<span style="flex:1;min-width:0"><div class="row between" style="gap:8px;align-items:center;flex-wrap:wrap"><b>Incluir dados, caches e runners do aplicativo</b><span class="badge ${u.removeData?"okb":"warn"}" style="font-size:12px;padding:3px 9px;font-weight:700">+ ${fmt(u.data_size)}</span></div>`
        +`<div class="mut small" style="margin-top:4px">${(u.data_dirs||[]).length?(u.data_dirs.map(d=>`<code>${esc(prettyPath(d.path))}</code>`).join(" · ")):`<code>~/.var/app/${esc(r.id)}</code>`}</div>`
        +`<div class="small" style="margin-top:4px;color:var(--ok)"><b>Vai para a Lixeira</b> — dá para restaurar depois se precisar de algum save ou configuração.</div></span></label>`
      :"";
    h=`<div class="un-wrap">${unHead(r,esc(r.sub||r.id)+" · revisar antes de desinstalar")}`
      +`<div class="un-sum"><div><b>${fmt(chosenSize)}</b><span>espaço liberado na opção escolhida</span></div><div><b>${num(sai.length)}</b><span>${sai.length===1?"pacote sai":"pacotes saem"}</span></div><div><b>${num(mantidas.length)}</b><span>dependências ficam no sistema</span></div></div>`
      +`<div class="un-rec">${svg("shield")}<div>${rec}</div></div>`
      +choicesHtml
      +dataBox
      +`<details class="un-sec" open><summary>Sai junto <span>${num(sai.length)} · ${fmt(chosenSize)}</span></summary>${unList(sai,"Nada sai junto.")}</details>`
      +`<details class="un-sec"${mantidas.length&&mantidas.length<=8?" open":""}><summary>Fica no sistema <span>${num(mantidas.length)} dependências compartilhadas</span></summary>${unList(mantidas,"Nenhuma dependência compartilhada.")}</details>`
      +`<div class="tip mt10">${u.data_size>0&&u.removeData?"Os dados e runners marcados acima serão movidos para a <b>Lixeira</b> junto com a desinstalação. ":r.kind==="flatpak"?`Os dados pessoais em <code>~/.var/app</code>${u.data_size?` (${fmt(u.data_size)})`:""} continuam guardados. `:"Suas configurações na pasta pessoal não são apagadas. "}A lista do que sair fica salva para reinstalar depois.${r.kind==="pacman"?" Pode ser solicitada sua senha.":""}</div>`
      +`<div class="warnbox mt10"><b>Atenção:</b> o programa deixará de funcionar. Confira a lista acima antes de continuar.</div>`
      +`<div class="btns"><button class="btn" data-a="closemodal">Cancelar</button><button class="btn danger" data-a="confirmuninstall">Desinstalar · ${fmt(chosenSize)}</button></div></div>`;
  }
  else if(u.state==="closing"){
    h=`<div class="un-wrap">${unHead(r,"Fechando o "+esc(r.title)+"…","un-run-ic")}<div class="mut">Pedindo para o programa fechar com calma, sem perder o que foi salvo.</div><div class="un-bar"><i></i></div></div>`;
  }
  else if(u.state==="running"){
    const itens=(r.kind==="orfaos"||r.kind==="opcionais")?(u.items||[]):sai;
    h=`<div class="un-wrap">${unHead(r,"Desinstalando…","un-run-ic")}<div class="mut">Removendo ${num(itens.length)} ${itens.length===1?"pacote":"pacotes"} · cerca de <span class="fw600">${fmt(r.kind==="orfaos"||r.kind==="opcionais"?u.size:chosenSize)}</span>. Pode aparecer um pedido de senha — não feche o aplicativo.</div><div class="un-bar"><i></i></div><div class="un-sec"><summary>Removendo agora</summary><ul class="un-list un-run-list">${itens.slice(0,12).map((i,j)=>`<li style="animation-delay:${j*0.14}s"><span><span class="nm">${esc(i.display||i.name)}</span></span><em>${fmt(i.size||0)}</em></li>`).join("")}${itens.length>12?`<li><span class="mut">e mais ${itens.length-12} pacotes…</span></li>`:""}</ul></div></div>`;
  }
  else if(u.state==="done"){
    const titulo=r.kind==="orfaos"?"Dependências órfãs removidas":r.kind==="opcionais"?"Pacotes opcionais removidos":esc(r.title)+" desinstalado";
    h=`<div class="un-wrap un-done"><svg class="un-check" viewBox="0 0 64 64" aria-hidden="true"><circle cx="32" cy="32" r="26"/><path d="M20 33l8 8 16-17"/></svg><h4>${titulo}${S.dry?" (simulação)":""}</h4><div class="mut">${S.dry?"Modo simulação: nada foi removido.":(r.kind==="manual"||r.kind==="gamerunner")?`Movido para a Lixeira: <span class="fw600">${fmt(u.freed||0)}</span>. O espaço é liberado ao esvaziá-la.`:`Foram liberados cerca de <span class="fw600">${fmt(u.freed!=null?u.freed:chosenSize)}</span>. A lista de aplicativos já foi atualizada.`}</div><div class="btns" style="justify-content:center"><button class="btn pri" data-a="closemodal">Fechar</button></div></div>`;
  }
  else if(u.aberto){
    const procs=(u.processos||[]).map(x=>`<li><span>${esc(x.nome)} <span class="mut">· PID ${x.pid}</span></span><span class="onde">${esc(x.onde)}</span></li>`).join("");
    h=`<div class="un-wrap">${unHead(r,"Não foi possível continuar","",true)}<div class="un-aberto"><b>O programa está aberto.</b> ${u.travado?"Ele não fechou sozinho. Forçar o fechamento pode perder o que não foi salvo.":"Ele precisa fechar antes de ir para a Lixeira. Salve o que estiver aberto nele; depois eu fecho e continuo daqui."}${procs?`<ul class="un-procs">${procs}</ul>`:""}</div><div class="btns"><button class="btn" data-a="closemodal">Cancelar</button>${u.travado?`<button class="btn danger" data-a="unforceclose">Forçar fechamento de ${esc(r.title)} e continuar</button>`:`<button class="btn pri" data-a="unclose">Fechar o ${esc(r.title)} e continuar</button>`}</div></div>`;
  }
  else{
    h=`<div class="un-wrap">${unHead(r,"Não foi possível continuar","",true)}<div class="un-err-body">${esc(u.error||"erro")}</div>${u.deps&&u.deps.length?`<div class="mut small mt10 mb8">Quem precisa dele:</div><ul>${u.deps.slice(0,12).map(n=>`<li>${esc(n)}</li>`).join("")}</ul><div class="mut small">Se quiser mesmo remover, desinstale esses primeiro. Se não sabe o que são, é melhor deixar como está.</div>`:""}<div class="btns"><button class="btn" data-a="closemodal">Fechar</button></div></div>`;
  }
  modal(h);
}
async function startUninstall(r){
  S.un={r,state:"loading",choice:"com"};unModal();
  try{const p=await api("/api/uninstall_preview?kind="+r.kind+"&id="+encodeURIComponent(r.id));
    S.un=p.ok?Object.assign({},p,{r,state:"ready",choice:"com"}):{r,state:"error",error:p.error+(p.pasta?" Pasta: "+p.pasta:""),deps:p.deps,aberto:!!p.aberto,processos:p.processos||[]};
  }catch(e){S.un={r,state:"error",error:String(e)}}
  unModal();
}
async function closeManual(forcar){
  const u=S.un;if(!u||!u.aberto)return;const r=u.r;
  S.un=Object.assign({},u,{state:"closing"});unModal();
  let x={};try{x=await post("/api/manual/close",{id:r.id,forcar:!!forcar})}catch(e){x={ok:false,error:String(e)}}
  if(x.ok){startUninstall(r);return}
  S.un=Object.assign({},u,{state:"error",error:x.error||"erro",aberto:!!x.aberto,travado:!!x.travado,processos:x.processos||u.processos||[]});
  unModal();
}
async function runUninstall(){
  const u=S.un;if(!u||u.state!=="ready")return;const r=u.r;
  if(r.kind==="pacman"&&!(await pedirSenha())){unModal();return}
  S.un=Object.assign({},u,{state:"running"});unModal();
  try{const x=await post("/api/uninstall",{kind:r.kind,id:r.id,inst:r.inst||"",extras:u.extras||[],com_deps:(u.choice||"com")==="com",remove_data:!!u.removeData});
    S.un=x.ok?Object.assign({},u,{state:"done",freed:x.freed}):Object.assign({},u,{state:"error",error:x.error});
  }catch(e){S.un=Object.assign({},u,{state:"error",error:String(e)})}
  unModal();
  if(S.un&&S.un.state==="done"){await loadApps(true);S.use={state:"idle",data:{}};loadUse(true);loadTrash();loadHist();refreshDisks()}
}
function bulkUninstallModal(){
  const items=[...(S.appSel?S.appSel.values():[])];
  if(!items.length){modal("");return}
  const toTrash=items.filter(x=>x.kind==="gamerunner"||x.kind==="manual");
  const toSys=items.filter(x=>x.kind==="pacman"||x.kind==="flatpak");
  const tot=items.reduce((a,x)=>a+(x.size||0),0);
  const li=x=>`<li><span><span class="nm">${esc(x.title)}</span><small>${esc(x.source||x.badge||x.kind)}</small></span><em>${fmt(x.size||0)}</em></li>`;
  let body="";
  if(toTrash.length)body+=`<details class="un-sec" open><summary>Vão para a Lixeira (restauráveis) <span>${num(toTrash.length)} · ${fmt(toTrash.reduce((a,x)=>a+(x.size||0),0))}</span></summary><ul class="un-list">${toTrash.map(li).join("")}</ul></details>`;
  if(toSys.length)body+=`<details class="un-sec" open><summary>Desinstalar pelo sistema <span>${num(toSys.length)} · ${fmt(toSys.reduce((a,x)=>a+(x.size||0),0))}</span></summary><ul class="un-list">${toSys.map(li).join("")}</ul></details>`;
  const dataOpt=toSys.length?`<label class="chk mt10" style="padding:10px 12px;border-radius:10px;border:1px solid ${S.bulkRemData?"var(--accb)":"var(--line)"};background:var(--card2);cursor:pointer"><input type="checkbox" data-a="appbulkdata" ${S.bulkRemData?"checked":""}><span><b>Incluir dados, caches e runners dos aplicativos</b><div class="mut small">Os dados pessoais encontrados (como <code>~/.var/app/...</code>) vão para a <b>Lixeira</b>.</div></span></label>`:"";
  modal(`<div class="un-wrap"><h4>Remover ${num(items.length)} ${items.length===1?"item selecionado":"itens selecionados"}?</h4><div class="mut">Espaço estimado: <b>${fmt(tot)}</b>.${toSys.some(x=>x.kind==="pacman")?" Pode ser solicitada sua senha para pacotes do pacman.":""}</div>${body}${dataOpt}<div class="btns" style="margin-top:14px"><button type="button" class="btn" data-a="closemodal">Cancelar</button><button type="button" class="btn danger" data-a="confirmappbulk">Remover selecionados · ${fmt(tot)}</button></div></div>`);
}
async function runBulkUninstall(){
  const items=[...(S.appSel?S.appSel.values():[])];
  if(!items.length)return;
  if(items.some(x=>x.kind==="pacman")&&!(await pedirSenha())){bulkUninstallModal();return}
  let freed=0,okN=0,errs=[];
  for(let idx=0;idx<items.length;idx++){
    const it=items[idx];
    modal(`<div class="un-wrap"><h4>Removendo ${idx+1} de ${items.length}…</h4><div class="mut"><span class="spin"></span> ${esc(it.title)}</div><div class="un-bar"><i></i></div></div>`);
    try{
      const r=await post("/api/uninstall",{kind:it.kind,id:it.id,inst:it.inst||"",extras:[],com_deps:true,remove_data:!!S.bulkRemData});
      if(r&&r.ok){okN++;freed+=r.freed||0;S.appSel.delete(it.kind+":"+it.id)}
      else errs.push(`${it.title}: ${(r&&r.error)||"erro"}`);
    }catch(e){errs.push(`${it.title}: ${e}`)}
  }
  S.bulkRemData=false;
  modal(`<div class="un-wrap un-done"><h4 class="${errs.length&&!okN?"err":"ok"}">${okN?`✓ ${num(okN)} item(ns) removido(s)`:`Nenhum item removido`}${S.dry?" (simulação)":""}</h4><div class="mut">${S.dry?"Modo simulação: nada foi removido.":`Espaço estimado liberado/movido para a Lixeira: <b>${fmt(freed)}</b>.`}</div>${errs.length?`<div class="err small mt10" style="text-align:left;max-height:140px;overflow:auto">${errs.slice(0,8).map(esc).join("<br>")}</div>`:""}<div class="btns" style="justify-content:center;margin-top:14px"><button type="button" class="btn pri" data-a="closemodal">Fechar</button></div></div>`);
  await loadApps(true);S.use={state:"idle",data:{}};loadUse(true);loadTrash();loadHist();refreshDisks();
}

/* ---------- verificação profunda ---------- */
function renderScan(){
  const sc=S.scan||{state:"idle"};
  let h=`<div class="crumb"><span>Sistema</span><i>›</i>Verificação profunda</div>`;
  if(sc.state==="running")h+=scanRunning(sc);else if(S.rview==="result"&&S.result)h+=scanResult();else h+=scanIdle(sc);
  $("#app").innerHTML=h;
}
function scanScopePretty(e){
  if(e.key==="home")return {title:"Minha pasta pessoal",sub:"~",ic:"userfolder"};
  if(e.key==="disk:/"||e.raiz==="/")return {title:"Disco do sistema",sub:"/",ic:"disk"};
  const base=(e.raiz||e.label||"").split("/").filter(Boolean).pop()||e.label;
  return {title:base.toUpperCase(),sub:e.raiz||e.label,ic:"disk"};
}
function scanIdle(sc){
  const es=sc.escopos||[];if(es.length&&!es.find(e=>e.key===S.scope))S.scope=es[0].key;
  const hist=(sc.hist||{})[S.scope];
  const exclN=(S.cfg&&S.cfg.exclusoes||[]).length;
  let h=`<div class="card"><div class="card-head sm"><div><div class="page-title">Verificação profunda</div><div class="page-sub">Escolha um local para mapear o que mais ocupa espaço. <b>Nada é apagado automaticamente</b> — você revisa tudo antes.</div></div>${hist?`<button class="btn" data-a="scanshow">Ver último resultado ›</button>`:""}</div>`;
  if(sc.state==="cancelled")h+=`<div class="banner bad mt12">Verificação cancelada.</div>`;
  if(sc.state==="error")h+=`<div class="banner bad mt12">A verificação falhou: ${esc(sc.erro)}</div>`;
  if(S.scanErr)h+=`<div class="banner bad mt12">${esc(S.scanErr)}</div>`;
  h+=`<div class="mut small mt14 fw600">1. Escolha onde verificar</div><div class="scan-scopes">${es.map(e=>{const pr=scanScopePretty(e),eh=(sc.hist||{})[e.key];return `<button type="button" class="scan-scope${e.key===S.scope?" on":""}" data-a="scope" data-v="${esc(e.key)}">${svg(pr.ic)}<span><b>${esc(pr.title)}</b><small>${esc(pr.sub)}${eh?" · "+ago(eh.date):""}</small></span></button>`}).join("")}</div>`;
  h+=`<div class="mut small fw600 mb6">2. Opções da análise</div><label class="chk"><input type="checkbox" data-a="dupt" ${S.dup?"checked":""}> <span>Procurar também arquivos duplicados <span class="mut">(compara conteúdo; leva um pouco mais de tempo)</span></span></label>`;
  if(hist)h+=`<div class="tip">Última verificação: <b>${ago(hist.date)}</b> · ${num(hist.files)} arquivos analisados em ${fmtDur(hist.seconds)}. Estimativa agora: <b>~${fmtDur(hist.seconds)}</b>${S.dup?" + duplicados":""}.</div>`;
  else h+=`<div class="tip">Primeira verificação deste local — a estimativa de tempo ficará mais precisa nas próximas vezes.</div>`;
  if(S.scope==="disk:/")h+=`<div class="mut small mt8">Como usuário comum, pastas restritas do sistema são puladas automaticamente.</div>`;
  h+=`<div class="row between mt16" style="gap:10px;flex-wrap:wrap"><div class="toolbar" style="margin:0"><button class="btn pri" data-a="scanstart">Iniciar verificação</button>${hist?`<button class="btn" data-a="scanshow">Abrir último resultado</button>`:""}</div><span class="mut small">${exclN?`${exclN} pasta(s) ignorada(s) · `:"Nenhuma pasta ignorada · "}<button type="button" class="link" data-a="view" data-v="settings">Configurar exclusões ›</button></span></div></div>`;
  h+=`<div class="card"><div class="card-title" style="font-size:14px">O que esta verificação encontra</div><div class="scan-what"><div><b>Maiores pastas</b>Mostra quais pastas ocupam mais espaço para você navegar dentro delas.</div><div><b>Arquivos antigos e grandes</b>Destaca arquivos pesados parados há meses sem uso.</div><div><b>Cópias duplicadas</b>Acha arquivos idênticos e mantém sempre pelo menos 1 cópia segura.</div><div><b>Lixo provável</b>Downloads incompletos, sobras de apps Flatpak e temporários esquecidos.</div></div></div>`;
  return h;
}
function scanRunning(sc){
  const pct=sc.frac==null?null:Math.round(sc.frac*100);
  const hasEta=sc.eta!=null&&sc.frac!=null;
  const fases=sc.fases||[];
  let h=`<div class="card" data-scan-live="1"><div class="card-head sm"><div><div class="page-title">Verificando ${esc(sc.label||"")}</div><div class="card-sub" id="scan-phase">Etapa ${(sc.fase_i||0)+1} de ${Math.max(1,fases.length)} · ${esc(sc.fase_nome||"")}${sc.sub?" ("+esc(sc.sub)+")":""}</div></div><button class="btn" data-a="scancancel">Cancelar</button></div>`;
  h+=`<div class="bar big mt10" id="scan-bar">${pct==null?`<div class="ind"></div>`:`<div class="seg" style="width:${pct}%;background:var(--acc)"></div>`}</div>`;
  h+=`<div class="row2"><span id="scan-pct">${pct==null?"Analisando em passagem única…":pct+"%"}</span><span id="scan-eta">${hasEta?"Restam ~"+fmtDur(sc.eta):(pct==null?"Estimando tempo…":"Calculando tempo restante…")}</span></div>`;
  h+=`<div class="stats mt14"><div class="stat"><div class="k">Decorrido</div><div class="v" id="scan-elapsed">${clock(sc.total_t||0)}</div></div><div class="stat"><div class="k">Restante</div><div class="v" id="scan-remaining">${hasEta?"~ "+fmtDur(sc.eta):"—"}</div></div><div class="stat"><div class="k">Arquivos</div><div class="v" id="scan-files">${num(sc.files)}</div></div><div class="stat"><div class="k">Dados lidos</div><div class="v" id="scan-bytes">${fmt(sc.bytes||0)}</div></div><div class="stat"><div class="k">Velocidade</div><div class="v" id="scan-speed">${sc.vel?num(sc.vel)+" arq/s":"—"}</div></div></div>`;
  h+=`<div class="cur" id="scan-cur" title="${esc(sc.cur||"")}">${esc(sc.cur||"")}</div></div>`;
  if(sc.erros)h+=`<div class="tip">${sc.erros} pasta(s) sem permissão de leitura foram ignoradas.</div>`;
  return h;
}
function nodeChain(){const ch=[S.result.arvore];for(const nm of S.tpath){const c=(ch[ch.length-1].c||[]).find(x=>x.n===nm);if(!c)break;ch.push(c)}return ch}
function scanDiskOf(root){
  return (S.disks||[]).filter(d=>d.mount&&(root===d.mount||root.startsWith(d.mount.replace(/\/$/,"")+"/"))).sort((a,b)=>b.mount.length-a.mount.length)[0]||null;
}
function scanResult(){
  const R=S.result,tab=S.rtab||"home",av=S.modo==="avancado";
  const DK=scanDiskOf(R.root),LIV=DK&&DK.free>0?DK.free:0;
  const lixoRec=sumS((R.lixo||[]).filter(i=>i.t&&!i.r));
  const dupRec=R.dup_ran&&R.dups?(R.dups.desperdicio||0):0;
  const oldRec=sumS(R.old||[]);
  const recTot=lixoRec+dupRec+oldRec;
  const partes=[];
  if(lixoRec>0)partes.push("lixo provável");
  if(dupRec>0)partes.push("duplicados");
  if(oldRec>0)partes.push("arquivos antigos");
  const resumo=recTot>0
    ?`${esc(R.label)} tem <b>${fmt(R.bytes)}</b>. Dá para recuperar cerca de <b>${fmt(recTot)}</b> com ${partes.join(", ")}.`
    :`${esc(R.label)} tem <b>${fmt(R.bytes)}</b>. Nenhum arquivo óbvio para liberar agora.`;
  const sub=av?`<div class="card-sub mt6">${num(R.arquivos)} arquivos em ${num(R.pastas)} pastas · ${fmtDur(R.seg)} · ${ago(R.quando)}${R.erros?` · ${R.erros} pasta(s) sem permissão`:""}</div>`:"";
  const freeBox=LIV>0?`<div class="scan-hero-free"><span>Espaço livre</span><b>${fmt(LIV)}</b></div>`:"";
  let h=`<div class="card"><div class="scan-hero"><div class="scan-hero-main"><div class="scan-hero-lead">${resumo}</div>${sub}</div><div style="display:flex;align-items:center;gap:10px;flex-wrap:wrap">${freeBox}${modoSw()}<button class="btn" data-a="scannew">Nova verificação</button></div></div></div>`;
  if(R.lixo===undefined)h+=`<div class="tip">Esta verificação é antiga e não incluiu busca por lixo. Inicie uma nova verificação para obter esses resultados.</div>`;
  if(tab==="home"){
    const showT=av||S.showTipos;
    return h+insightsView()+topFoldersView()+`<div class="mt10"><button class="btn subtle" data-a="toggletipos">${showT?"Ocultar detalhes por tipo":"Ver detalhes por tipo"}</button></div>`+(showT?typesView():"");
  }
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
  const R=S.result,av=S.modo==="avancado",ks=[];
  if(R.lixo!==undefined)ks.push("lixo");
  if(R.dup_ran)ks.push("dups");
  ks.push("old");
  if(av)ks.push("big","tree");
  return `<div class="ins-grid">${ks.map(k=>{const i=tabInfo(k);return `<button class="ins" style="--c:${i.c}" data-a="rtab" data-v="${k}"><span class="ti">${svg(i.ic)}</span><span class="iv">${esc(i.v)}</span><span class="il">${esc(i.n)}</span><span class="is">${esc(i.s)}</span><svg class="ich" viewBox="0 0 24 24"><path d="M9 6l6 6-6 6"/></svg></button>`}).join("")}</div>`;
}
function topFoldersView(){
  const ar=(S.result&&S.result.arvore)||{};
  const tot=ar.s||1;
  const top=(ar.c||[]).slice().sort((a,b)=>b.s-a.s).slice(0,5);
  if(!top.length)return "";
  const max=top[0].s||1;
  const rows=top.map(c=>{
    const p=tot?Math.round(c.s/tot*100):0;
    const w=Math.max(3,Math.round(c.s/max*100));
    return `<button type="button" class="topf-row" data-a="topfolder" data-v="${esc(c.n)}"><div class="ico mb0">${svg("folder")}</div><div class="tf-m"><div class="tf-t"><span>${esc(c.n)}</span><span>${fmt(c.s)}</span></div><div class="bar thin"><div class="seg" style="width:${w}%;background:var(--acc)"></div></div></div><span class="tf-p">${p}%</span></button>`;
  }).join("");
  return `<div class="card"><div class="row between"><div class="card-title">Maiores pastas</div><button class="link" data-a="rtab" data-v="tree">Explorar todas ›</button></div><div class="topf-list">${rows}</div></div>`;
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
  let h=`<div class="tip"><span class="fw600">${L.length} itens</span>${tot?" · "+fmt(tot):""} · Itens possivelmente esquecidos. Os itens marcados como <span class="badge warn">Revisar</span> (instaladores, projetos, pastas vazias, atalhos, sobras de Flatpak e caches) exigem seleção manual e não entram no botão “Selecionar seguros”.</div>`;
  if(!L.length)return h+`<div class="card"><div class="empty">Nenhum lixo provável encontrado.</div></div>`;
  return h+`<div class="list">`+L.map(it=>{const nm=it.p.split("/").pop(),dir=short(it.p.slice(0,it.p.length-nm.length-1)||"/"),fraco=/^(Pasta vazia|Atalho)/.test(it.w);
    return `<div class="card frow"><input type="checkbox" data-a="spick" data-v="${esc(it.p)}" data-s="${it.s}" ${it.t?"":"disabled"} ${S.ssel.has(it.p)?"checked":""} aria-label="Selecionar ${esc(nm)}" title="${it.t?"":esc(whyTxt(it.x))}"><div class="mid"><div class="t" title="${esc(it.p)}">${esc(nm)}${it.r?` <span class="badge warn">Revisar</span>`:""}</div><div class="s" title="${esc(it.p)}">${esc(dir)} · modificado ${ago(it.m)}</div><div class="mt8"><span class="mot"${fraco?' style="--c:var(--faint)"':""}>${esc(it.w)}</span></div></div><div class="r">${it.s?fmt(it.s):""}</div></div>`}).join("")+`</div>`;
}
function selectable(tab){
  const R=S.result;if(!R)return [];
  if(tab==="lixo")return (R.lixo||[]).filter(i=>i.t&&!i.r).map(i=>({p:i.p,s:i.s}));
  if(tab==="big"||tab==="old")return (R[tab]||[]).filter(i=>i.t).map(i=>({p:i.p,s:i.s}));
  if(tab.startsWith("t:"))return ((R.tipo_arqs||{})[tab.slice(2)]||[]).filter(i=>i.t).map(i=>({p:i.p,s:i.s}));
  if(tab==="dups")return R.dups.grupos.flatMap(g=>g.arqs.slice(1).filter(a=>a.t).map(a=>({p:a.p,s:g.size})));
  return [];
}
function selectableAll(tab){
  const R=S.result;if(!R)return [];
  if(tab==="lixo")return (R.lixo||[]).filter(i=>i.t).map(i=>({p:i.p,s:i.s}));
  return selectable(tab);
}
function selBar(){
  const tab=S.rtab;if(tab!=="big"&&tab!=="old"&&tab!=="dups"&&tab!=="lixo"&&!tab.startsWith("t:"))return "";
  const safeList=selectable(tab),allList=selectableAll(tab),n=S.ssel.size,tot=[...S.ssel].reduce((a,p)=>a+(S.ssz[p]||0),0);
  const safeOn=safeList.length>0&&safeList.every(x=>S.ssel.has(x.p)),allOn=allList.length>0&&allList.every(x=>S.ssel.has(x.p)),busy=S.bk&&S.bk.state==="running";
  const safeBtn=tab==="lixo"&&safeList.length?`<button class="btn" data-a="sall">${safeOn?"Desmarcar seguros":"Selecionar seguros"}</button>`:"";
  const allBtn=`<button class="btn" data-a="sallany" ${allList.length?"":"disabled"}>${allOn?"Desmarcar tudo":"Selecionar tudo"}</button>`;
  const msg=S.sinfo?esc(S.sinfo):(n?`<span class="fw600">${n}</span> selecionado(s) · ~${fmt(tot)} recuperáveis`:"Selecione itens para remover");
  return `<div class="actionbar"><div class="in">${allBtn}${safeBtn}<span class="grow mut small">${msg} ${S.dry?`<span class="badge warn">modo simulação</span>`:""}</span><button class="btn danger" data-a="sbulk" ${n&&!busy?"":"disabled"}>Mover para lixeira</button></div></div>`;
}
function selToggle(p,sz){
  S.sinfo="";
  if(S.ssel.has(p)){S.ssel.delete(p);return}
  const g=((S.result&&S.result.dups&&S.result.dups.grupos)||[]).find(g=>g.arqs.some(a=>a.p===p));
  if(g){
    const restantes=g.arqs.filter(a=>a.p!==p&&!S.ssel.has(a.p)).length;
    if(restantes===0){S.sinfo="Uma cópia de cada grupo de duplicados precisa ficar.";return}
  }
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
    const revSet=new Set(((S.result&&S.result.lixo)||[]).filter(i=>i.r).map(i=>i.p));
    const temRev=ps.some(p=>revSet.has(p));
    const dupGrupos=((S.result&&S.result.dups&&S.result.dups.grupos)||[]).filter(g=>g.arqs.some(a=>ps.includes(a.p)));
    const dupCmp=dupGrupos.length?`<div class="mut small mb8 mt10">Comparar cópias lado a lado:</div>`+dupGrupos.map(g=>`<div class="dup-grid">${g.arqs.map(a=>dupCopyHtml(g,a,true)).join("")}</div>`).join(""):"";
    h=`<h4>Mover ${ps.length} item(ns) para a lixeira?</h4><div class="mut mb8">Cerca de <span class="fw600">${fmt(tot)}</span> serão liberados.</div><div class="mut small mb8">O que será movido:</div><ul style="max-height:240px;overflow:auto">${ps.slice(0,200).map(p=>`<li title="${esc(p)}">${esc(p.split("/").pop())}${revSet.has(p)?` <span class="badge warn">Revisar</span>`:""} — ${fmt(S.ssz[p])} <span class="mut small">· ${esc(short(p.slice(0,p.lastIndexOf("/"))||"/"))}</span></li>`).join("")}${ps.length>200?`<li class="mut">e mais ${ps.length-200}</li>`:""}</ul>${dupCmp}<div class="warnbox mt10"><b>Atenção:</b> ${temRev?"há itens marcados como Revisar na lista; confira com cuidado antes de continuar. ":"estes arquivos podem ser importantes. Confira a lista antes de continuar. "}Eles vão para a lixeira do sistema e dá para restaurá-los em “Lixeira” até você esvaziá-la.${S.dry?" Modo simulação: nada será movido.":""}</div><div class="btns"><button class="btn" data-a="closemodal">Cancelar</button><button class="btn danger" data-a="confirmbulk">Mover para lixeira</button></div>`}
  else if(b.state==="running")h=`<h4>Movendo para a lixeira...</h4><div class="mut"><span class="spin"></span> ${b.i} de ${b.paths.length}</div>`;
  else h=`<h4 class="${b.errs.length?"":"ok"}">${b.errs.length?"Concluído com avisos":"✓ Movido para a lixeira"}${S.dry?" (simulação)":""}</h4><div class="mut mb8">${b.ok} de ${b.paths.length} item(ns) · ${fmt(b.freed)} liberados</div>${b.errs.length?`<div class="err small" style="word-break:break-word">${b.errs.slice(0,6).map(esc).join("<br>")}${b.errs.length>6?"<br>e mais "+(b.errs.length-6):""}</div>${b.errs.some(e=>/permiss|protegid|somente leitura|sistema/i.test(e))?`<div class="tip mt10">Itens protegidos não podem ser movidos por aqui. Se forem seus, ajuste a permissão da pasta (<code>chmod -R u+w</code>) ou apague pelo terminal; se forem do sistema, use o gerenciador de pacotes.</div>`:""}`:""}<div class="btns"><button class="btn pri" data-a="closemodal">Fechar</button></div>`;
  modal(h);
}
async function runBulk(){
  const b=S.bk;if(!b||b.state!=="ready")return;
  S.bk={...b,state:"running",i:0,ok:0,freed:0,errs:[]};bkModal();
  const CHUNK=50;
  for(let idx=0;idx<b.paths.length;idx+=CHUNK){
    const lote=b.paths.slice(idx,idx+CHUNK);
    S.bk.i=Math.min(b.paths.length,idx+lote.length);bkModal();
    try{
      const x=await post("/api/scan/trash-bulk",{paths:lote});
      if(x.ok){
        const mov=x.moved||[];
        S.bk.ok+=mov.length;
        S.bk.freed+=x.freed||0;
        mov.forEach(p=>dropPath(p,x.dups));
        (x.errors||[]).forEach(er=>S.bk.errs.push((er.path||"").split("/").pop()+": "+(er.error||"erro")));
      }else{
        S.bk.errs.push(x.error||"erro");
      }
    }catch(e){
      S.bk.errs.push(String(e));
    }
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
  return h+(rows.length?`<div class="list">${rows.join("")}</div>`:`<div class="card"><div class="empty">Pasta vazia ou sem itens relevantes.</div></div>`);
}
function fileList(items,vazio,antigos){
  if(!items.length)return `<div class="card"><div class="empty">${vazio}</div></div>`;
  return `<div class="list scan-file-list">`+items.map(it=>{const nm=it.p.split("/").pop(),dir=short(it.p.slice(0,it.p.length-nm.length-1)||"/");
    const btn = it.t ? `<button class="btn sm" data-a="sopen" data-v="${esc(it.p)}">Abrir pasta</button>` : `<button class="btn sm" disabled title="${esc(whyTxt(it.x))}">Abrir pasta</button>`;
    return `<div class="card frow"><input type="checkbox" data-a="spick" data-v="${esc(it.p)}" data-s="${it.s}" ${it.t?"":"disabled"} ${S.ssel.has(it.p)?"checked":""} aria-label="Selecionar ${esc(nm)}" title="${it.t?"":esc(whyTxt(it.x))}"><div class="mid"><div class="t" title="${esc(it.p)}">${esc(nm)}</div><div class="s" title="${esc(it.p)}">${esc(dir)} · modificado ${ago(it.m)}</div></div><div class="r">${fmt(it.s)}</div>${btn}</div>`;
  }).join("")+`</div>`;
}
function typesView(){
  const T_=S.result.tipos,tot=T_.reduce((a,t)=>a+t.s,0)||1;
  const rows=T_.map(t=>{const p=t.s/tot*100,c=TCOR[t.k]||"#888";
    return `<div class="tr2 clk tg" role="button" tabindex="0" data-a="rtab" data-v="t:${esc(t.k)}" aria-label="Ver arquivos: ${esc(t.n)}, ${fmt(t.s)}"><span class="ti" style="--c:${c}">${svg(TICN[t.k]||"file")}</span><div class="tm"><div class="tt"><span class="tn">${esc(t.n)}</span><span class="tsz">${fmt(t.s)}</span></div><div class="bar thin"><div class="seg" style="width:${Math.max(.8,p).toFixed(1)}%;background:${c}"></div></div><div class="ts">${num(t.c)} arquivos · ${p>0&&p<1?"<1":Math.round(p)}%</div></div><svg class="ich" viewBox="0 0 24 24"><path d="M9 6l6 6-6 6"/></svg></div>`}).join("");
  return `<div class="card mt10"><div class="card-title mb8">Arquivos por tipo</div><div class="tl">${rows}</div></div>`;
}
function dupCopyHtml(g,a,fixo){
  const nm=a.nome||a.p.split("/").pop(),pasta=a.pasta||a.p.slice(0,a.p.length-nm.length-1)||"/";
  const sel=fixo?((S.bk&&S.bk.paths)||[]).includes(a.p):S.ssel.has(a.p);
  return `<div class="dup-copy${sel?" is-sel":""}"><label class="dup-left" style="cursor:pointer"><input type="checkbox" data-a="spick" data-v="${esc(a.p)}" data-s="${g.size}" aria-label="Apagar esta cópia: ${esc(nm)}" title="${a.t?"":esc(whyTxt(a.x))}" ${(fixo||!a.t)?"disabled":""} ${sel?"checked":""}><div class="dup-meta"><div class="dp" title="${esc(a.p)}">${esc(short(pasta))}</div><div class="dc">${a.m?`modificado ${ago(a.m)}`:""}</div></div></label><div class="dr"><span class="badge ${sel?"warn":"okb"}">${sel?"Vai para a lixeira":"Cópia que fica"}</span><button type="button" class="btn sm" data-a="sopen" data-v="${esc(a.p)}">Abrir pasta</button></div></div>`;
}
function dupsView(){
  const D=S.result.dups;if(!D.grupos.length)return `<div class="card"><div class="empty">Nenhum arquivo duplicado (de ${(S.result.limites&&S.result.limites.dup_min_mb)||10} MB ou mais) foi encontrado.</div></div>`;
  if(!S.dupOpen)S.dupOpen=new Set();
  let h=`<div class="tip"><span class="fw600">${num(D.total_grupos)}</span> grupos de cópias idênticas · cerca de <span class="fw600">${fmt(D.desperdicio)}</span> recuperáveis. Sempre fica pelo menos uma cópia.${D.outros_grupos?` Outros ${num(D.outros_grupos)} grupos menores não são listados.`:""}${D.truncado?" Alguns arquivos extras ficaram fora do limite de memória.": ""}</div>`;
  h+=`<div class="chips tight"><button class="btn" data-a="sdups">Selecionar cópias extras</button><button class="btn" data-a="sdupold">Manter a mais antiga de cada grupo</button></div>`;
  h+=D.grupos.map((g,gi)=>{
    const firstNm=(g.arqs[0]&&(g.arqs[0].nome||g.arqs[0].p.split("/").pop()))||"Arquivo duplicado";
    const open=S.dupOpen.has(gi);
    const vis=open?g.arqs:g.arqs.slice(0,3);
    const extraN=g.arqs.length-vis.length;
    const recSz=Math.max(0,(g.arqs.length-1)*g.size);
    return `<div class="card compact"><div class="row between" style="gap:10px;flex-wrap:wrap;margin-bottom:4px"><div><div class="nm" title="${esc(firstNm)}">${esc(firstNm)}</div><div class="mut small">Comparar cópias lado a lado · ${num(g.n||g.arqs.length)} cópias · ${fmt(g.size)} cada${g.mais?` · ${num(g.mais)} não listada(s)`:""}</div></div><span class="badge">até ${fmt(recSz)} recuperáveis</span></div><div class="dup-grid">${vis.map(a=>dupCopyHtml(g,a)).join("")}</div>${extraN>0?`<button type="button" class="link mt8" data-a="dupmore" data-v="${gi}">Ver mais ${num(extraN)} cópia(s) ▾</button>`:(open&&g.arqs.length>3?`<button type="button" class="link mt8" data-a="dupmore" data-v="${gi}">Recolher cópias ▴</button>`:"")}</div>`;
  }).join("");
  return h;
}

let scanTimer=null;
function updateScanLive(sc){
  const pct=sc.frac==null?null:Math.round(sc.frac*100);
  const eta=sc.eta!=null&&sc.frac!=null;
  const set=(id,value)=>{const e=document.getElementById(id);if(e)e.textContent=String(value)};
  const bar=document.getElementById("scan-bar");
  if(bar){
    const html=pct==null?'<div class="ind"></div>':`<div class="seg" style="width:${pct}%;background:var(--acc)"></div>`;
    if(bar.innerHTML!==html)bar.innerHTML=html;
  }
  set("scan-phase",`Etapa ${(sc.fase_i||0)+1} de ${Math.max(1,(sc.fases||[]).length)} · ${sc.fase_nome||""}${sc.sub?" ("+sc.sub+")":""}`);
  set("scan-pct",pct==null?"Analisando em passagem única…":pct+"%");
  set("scan-eta",eta?"Restam ~"+fmtDur(sc.eta):(pct==null?"Estimando tempo…":"Calculando tempo restante…"));
  set("scan-elapsed",clock(sc.total_t||0));
  set("scan-remaining",eta?"~ "+fmtDur(sc.eta):"—");
  set("scan-files",num(sc.files||0));
  set("scan-bytes",fmt(sc.bytes||0));
  set("scan-speed",sc.vel?num(sc.vel)+" arq/s":"—");
  const cur=document.getElementById("scan-cur");
  if(cur){cur.textContent=sc.cur||"";cur.title=sc.cur||""}
}
async function scanPoll(){
  clearTimeout(scanTimer);let st;try{st=await api("/api/scan/status")}catch(e){return}
  const prev=S.scan&&S.scan.state;
  S.scan=st;
  if(st.state==="running"){
    scanTimer=setTimeout(scanPoll,1200);
    if(S.view==="scan"){
      if(document.querySelector("[data-scan-live]"))updateScanLive(st);
      else renderScan();
    }
    return;
  }
  if(st.state==="done"){
    // Carrega o resultado uma vez; a tela de progresso não é reconstruída a cada poll.
    if(S.rview!=="result"||!S.result||S.result.scope!==st.scope){
      if(await loadResult(st.scope))S.rview="result";
    }
  }
  if(S.view==="scan"&&(prev==="running"||prev!==st.state))renderScan();
}

async function loadResult(scope){const r=await api("/api/scan/result?scope="+encodeURIComponent(scope));if(r.ok){S.result=r.dados;S.tpath=[];S.rtab="home";S.ssel.clear();S.sinfo="";return true}return false}

/* ---------- configurações ---------- */
/* ---------- isolamento de blocos defeituosos ---------- */
function hdIsoPanel(st){
  const g=st.diag;if(!g||st.state==="running")return "";
  const gr=g.nivel==="grave";
  let h=`<details class="danger-zone"><summary>Zona de perigo — diagnóstico e isolamento de blocos defeituosos</summary><div class="card isop${gr?" grave":""}" style="margin-top:10px">`;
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
  if(g.ssd)h+=`<div class="tipx">Este é um SSD/NVMe: o próprio controlador já troca as células ruins, então o isolamento de blocos não está disponível aqui e não traria benefício. Faça backup e, se os erros aumentarem, considere substituir o disco.</div></div></details>`;
  else h+=`<div style="margin-top:12px"><button class="btn danger" data-a="hdiso">${iso.length?"Isolar novamente (formata partição)":"Isolar blocos defeituosos (formata partição)"}</button></div></div></details>`;
  return h;
}
const isoBusy=()=>S.iso&&S.iso.state==="running";
async function isoOpen(){
  const r=await api("/api/hd/parts?dev="+encodeURIComponent(S.hd.dev));
  S.iso={state:"ready",parts:r.parts||[],sel:"",ack:false,backup:false,typed:""};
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
    const p=o.parts.find(x=>x.dev===o.sel),ok=p&&o.ack&&o.backup&&o.typed===p.nome;
    h=`<h4>Isolar blocos defeituosos?</h4><div class="warnbox"><b>Isto APAGA todos os dados da partição escolhida.</b><ol><li>A partição será <b>formatada em ext4</b> e blocos ruins serão mapeados (<code style="display:inline;padding:1px 6px;margin:0">mkfs.ext4 -c</code>).</li><li>Ela será desmontada antes. Partições críticas em uso (<b>/</b>, <b>/home</b>, /boot...) ficam bloqueadas.</li><li>Será solicitada senha de administrador. O processo pode demorar muito em discos grandes.</li></ol></div>`;
    if(!o.parts.length)h+=`<div class="err">Este disco não tem partições. Crie uma partição e tente novamente.</div>`;
    else{
      h+=`<div class="mut small mb8">Escolha a partição:</div>`+o.parts.map(x=>`<label class="pick${x.bloqueada?" off":""}"><input type="radio" name="isopart" data-a="isosel" data-v="${esc(x.dev)}" ${x.dev===o.sel?"checked":""} ${x.bloqueada?"disabled":""}><div class="mid"><div class="nm">${esc(x.nome)} · ${fmt(x.size)}${x.fs?" · "+esc(x.fs):""}${x.label?" · "+esc(x.label):""}${x.isolada?" · ✓ isolada em "+esc(new Date(x.isolada.quando).toLocaleDateString("pt-BR")):""}</div><div class="${x.bloqueada?"err":"mut"} small">${x.bloqueada?"Bloqueada: "+esc(x.motivo):(x.mounts.length?"Montada em "+esc(x.mounts.join(", "))+" (será desmontada)":"Não montada")}</div></div></label>`).join("");
      if(p&&p.isolada)h+=`<div class="warnbox mt12">${esc(p.nome)} já foi isolada em ${esc(new Date(p.isolada.quando).toLocaleDateString("pt-BR"))}. Refazer apaga os dados de novo e só vale a pena se surgiram novos erros.</div>`;
      if(p)h+=`<div class="iso-prev"><div class="nm">Prévia da partição</div><div class="hdkv"><div><span>Tamanho</span><b>${fmt(p.size)}</b></div><div><span>Rótulo</span><b>${esc(p.label||"Sem rótulo")}</b></div><div><span>Montagem</span><b>${p.mounts&&p.mounts.length?esc(p.mounts.join(", ")):"Não montada"}</b></div>${p.livre!=null?`<div><span>Espaço livre</span><b>${fmt(p.livre)}</b></div>`:""}${p.fs?`<div><span>Sistema de arquivos</span><b>${esc(p.fs)}</b></div>`:""}</div><div class="mut small mt8">Pastas principais:</div>${p.pastas&&p.pastas.length?`<div class="chips tight">${p.pastas.map(x=>`<span class="chip">${esc(x)}</span>`).join("")}</div>`:`<div class="mut small">Nenhuma pasta visível (ou partição não montada)</div>`}</div><label class="chk mt12"><input type="checkbox" data-a="isobackup" ${o.backup?"checked":""}><span>Já fiz backup do que importa nesta partição (ou não há nada importante nela)</span></label><label class="chk mt12"><input type="checkbox" data-a="isoack" ${o.ack?"checked":""}><span>Entendo que <b>todos os dados de ${esc(p.nome)} serão apagados</b> permanentemente.</span></label><div class="mut small mt8">Para confirmar, digite <b>${esc(p.nome)}</b>:</div><input type="text" id="isotype" autocomplete="off" spellcheck="false" value="${esc(o.typed)}">`;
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
  if(!(await pedirSenha())){isoModal();return}
  const r=await post("/api/hd/iso/start",{part:o.sel,confirm:o.typed,backup:!!o.backup});
  if(!r.ok){o.state="error";o.error=r.error;isoModal();return}
  o.state="running";o.nome=o.sel.split("/").pop();o.st={};isoModal();isoPoll();
}

/* ---------- integridade do disco ---------- */
let hdTimer=null;
function hdCheckResumo(c){
  if(!c)return null;
  const txt=c.state==="done"?(c.bad>0?`${num(c.bad)} bloco(s) com falha`:(c.slow>0?`${num(c.slow)} bloco(s) lento(s)`:"Sem problemas")):c.state==="cancelled"?"Cancelada":c.state==="error"?"Falhou":"Em andamento";
  const cls=c.state!=="done"?"mut":c.bad>0?"err":c.slow>0?"warn":"ok";
  return {txt,cls,quando:c.quando||0};
}
function hdUltimaTitulo(x){
  const u=x.ultima||{},p=[];
  if(u.smart)p.push("SMART: "+hdCheckResumo(u.smart).txt);
  if(u.basic)p.push("Básica: "+hdCheckResumo(u.basic).txt);
  if(u.deep)p.push("Profunda: "+hdCheckResumo(u.deep).txt);
  return p.join(" · ")||"Leitura ao vivo ativa";
}
function hdSavedPanel(saved){
  if(!saved||!saved.checks)return "";
  const rows=[["deep","Verificação profunda","search"],["basic","Verificação básica","pulse"],["smart","Diagnóstico SMART","shield"]].filter(([k])=>saved.checks[k]).map(([k,lbl,ic])=>{
    const c=saved.checks[k],r=hdCheckResumo(c);
    const antigo=r.quando&&(Date.now()/1000-r.quando)>30*86400;
    const pillCls=r.cls==="err"?"risco":r.cls==="warn"?"atencao":"ok";
    const pillIc=pillCls==="ok"?svg("shield"):svg("alert");
    return `<div class="hlrow"><div class="hl-left"><span class="hl-ic">${svg(ic)}</span><div class="hl-meta"><b>${lbl}${antigo?' <span class="badge warn">resultado antigo</span>':""}</b><span>${r.quando?dtime(r.quando):"data desconhecida"}${c.t?` · durou ${hms(c.t)}`:""}${antigo?" · repita a verificação para um retrato atual":""}</span></div></div><div class="hl-acts"><span class="hd-pill ${pillCls}">${pillIc}<span>${r.txt}</span></span><button class="btn pri sm" data-a="hdshow" data-v="${k}">Ver resultado ›</button></div></div>`;
  }).join("");
  if(!rows)return "";
  return `<div class="card hd-saved-card mt12"><div class="card-head sm"><div><div class="card-title">Resultados salvos deste disco</div><div class="card-sub">Ficam guardados por disco. Ao trocar de SSD/HD, os resultados anteriores são preservados.</div></div><button class="btn danger sm" data-a="hdclearcache" title="Apagar o histórico/cache de verificações salvo para este disco">${svg("trash")}Apagar cache</button></div><div class="hdlast">${rows}</div></div>`;
}
async function hdLoadHealth(dev,force){
  if(!dev)return;
  S.hd.health=S.hd.health||{};
  if(!force&&S.hd.health[dev]&&S.hd.health[dev]._loaded)return;
  S.hd.health[dev]={_loading:true};
  if(S.view==="hd")renderHd();
  try{
    const r=await api("/api/hd/health?dev="+encodeURIComponent(dev));
    S.hd.health[dev]=Object.assign({_loaded:true},r);
  }catch(e){
    S.hd.health[dev]={_loaded:true,ok:false,erro:String(e)};
  }
  if(S.view==="hd")renderHd();
}
async function hdCheckSmart(){
  const dev=S.hd.dev;if(!dev)return;
  S.hd.smartBusy=true;S.hd.smartMsg="Atualizando sensores e diagnóstico SMART...";S.hd.smartOk=true;
  if(S.view==="hd")renderHd();
  try{
    const r=await post("/api/hd/check-smart",{dev});
    S.hd.health=S.hd.health||{};
    if(r.ok&&r.smart)S.hd.health[dev]=Object.assign({_loaded:true},r.smart);
    if(r.saved&&S.hd.st&&S.hd.st.state==="idle")S.hd.st.saved=r.saved;
    S.hd.smartOk=!!r.ok;
    S.hd.smartMsg=r.ok?(r.dry?"Leitura SMART concluída (modo simulação — histórico não salvo).":"Diagnóstico SMART atualizado e salvo no histórico."):(r.error||"Não foi possível ler o SMART.");
    try{const _hr=await api("/api/hd/disks");S.hd.disks=_hr.disks}catch(e){}
  }catch(e){
    S.hd.smartOk=false;S.hd.smartMsg="Falha ao ler sensores: "+e;
  }
  S.hd.smartBusy=false;
  if(S.view==="hd")renderHd();
}
async function hdInit(){
  S.hd.follow=true;
  if(!S.hd.disks){try{const _hr=await api("/api/hd/disks");S.hd.disks=_hr.disks;S.hd.helperHd=_hr.helper_hd!==false;S.hd.helperIso=_hr.helper_iso!==false}catch(e){S.hd.disks=[]}}
  if(!S.hd.dev&&S.hd.disks.length)S.hd.dev=S.hd.disks[0].dev;
  await hdPoll();
  if(S.hd.dev){S.hd.disks.forEach(x=>hdLoadHealth(x.dev,false));smartHist(true)}
}
function updateHdLive(st){
  const set=(id,value)=>{const e=document.getElementById(id);if(e)e.textContent=String(value)};
  const pct=st.nc?Math.round(st.done/st.nc*100):0;
  const fill=document.getElementById("hd-progress-fill");
  if(fill)fill.style.width=pct+"%";
  set("hd-percent",pct+"%");
  set("hd-eta",st.eta!=null?"Restam ~"+fmtDur(st.eta):"calculando...");
  set("hd-bad-pct",(st.done?(st.bad/st.done*100).toFixed(1):"0.0")+" %");
  set("hd-slow",num(st.slow));
  set("hd-speed",st.vel?st.vel.toFixed(0)+" MB/s":"—");
  set("hd-pos",fmt(st.pos));
  set("hd-elapsed",hms(st.t));
  // Atualiza só as células que mudaram, sem recriar centenas de elementos por segundo.
  const grid=document.getElementById("hd-grid");
  if(grid){
    const cells=String(st.cells||"");
    if(grid.children.length!==cells.length){
      grid.replaceChildren(...Array.from(cells,(_,i)=>{const e=document.createElement("i");e.className="c"+cells[i]+(i===st.cur?" cur":"");return e}));
    }else{
      for(let i=0;i<cells.length;i++){
        const cls="c"+cells[i]+(i===st.cur?" cur":"");
        if(grid.children[i].className!==cls)grid.children[i].className=cls;
      }
    }
  }
}
async function hdPoll(){
  clearTimeout(hdTimer);let st;
  try{st=await api("/api/hd/status?dev="+encodeURIComponent(S.hd.dev||""))}catch(e){return}
  const era=S.hd.st&&S.hd.st.state;
  S.hd.st=st;
  if(st.state==="running"){
    if(S.hd.follow)S.hd.dev=st.dev;
    hdTimer=setTimeout(hdPoll,1000);
    if(S.view==="hd"){
      if(document.querySelector("[data-hd-live='1']"))updateHdLive(st);
      else if((S.hd.dev===st.dev&&st.nc)||era!=="running")renderHd();
    }
    return;
  }
  if(era==="running"){
    hdTimer=setTimeout(hdPoll,1200);
    try{S.hd.disks=(await api("/api/hd/disks")).disks}catch(e){}
  }
  if(S.view==="hd"&&(era==="running"||era!==st.state))renderHd();
}
async function hdStart(mode){if(S.hd.helperHd===false)return;if(!(await pedirSenha()))return;S.hd.err="";S.hd.savedMode="";const r=await post("/api/hd/start",{dev:S.hd.dev,mode:mode});if(!r.ok){S.hd.err=r.error||"Não foi possível iniciar.";renderHd();return}await hdPoll()}
async function hdCancel(){await post("/api/hd/cancel");hdPoll()}
const hms=s=>{s=Math.max(0,Math.round(s));const h=Math.floor(s/3600),m=Math.floor(s%3600/60),x=s%60;return (h?h+":"+String(m).padStart(2,"0"):m)+":"+String(x).padStart(2,"0")};
function fmtDiskHours(h){
  h=Math.max(0,Math.round(Number(h||0)));
  const dias=Math.floor(h/24);
  if(dias<1)return "";
  if(dias>=365){const a=Math.floor(dias/365),m=Math.floor((dias%365)/30);const at=a===1?"1 ano":a+" anos";return m>0?`~${at} e ${m===1?"1 mês":m+" meses"}`:`~${at}`}
  if(dias>=30){const m=Math.floor(dias/30),rd=dias%30;const mt=m===1?"1 mês":m+" meses";return rd>=5?`~${mt} e ${rd===1?"1 dia":rd+" dias"}`:`~${mt}`}
  return `~${dias===1?"1 dia":dias+" dias"}`;
}
function hdDiskTitle(disk){
  if(!disk)return "Diagnóstico SMART";
  const base=disk.modelo||disk.nome||"";
  const hasType=disk.tipo&&new RegExp("\\b"+disk.tipo.replace(/[.*+?^${}()|[\]\\]/g,"\\$&")+"\\b","i").test(base);
  return hasType?`${base} · ${fmtDisk(disk.size)}`:`${base} · ${disk.tipo} de ${fmtDisk(disk.size)}`;
}
function hdSmartCard(sm,disk,readOnly,savedWhen){
  if(!sm||sm._loading)return `<div class="card"><div class="mut"><span class="spin"></span> Lendo diagnóstico SMART e sensores do disco...</div></div>`;
  if(!sm.ok){
    if(readOnly)return "";
    return `<div class="card"><div class="card-head sm"><div><div class="card-title">${esc(hdDiskTitle(disk))}</div><div class="card-sub">Este disco não expôs sensores SMART sem privilégio. Você ainda pode tentar a leitura detalhada com <code>smartctl</code>.</div></div></div><div class="smartbtns mt10"><button class="btn pri" data-a="hdchecksmart" ${S.hd.smartBusy?"disabled":""}>Tentar novamente</button><button class="btn" data-a="smartread">Diagnóstico completo (smartctl)</button></div>${S.hd.smartMsg?`<div class="sn-res ${S.hd.smartOk===false?"err":""}" role="status" style="margin-top:8px">${esc(S.hd.smartMsg)}</div>`:""}</div>`;
  }
  const cor={ok:"var(--ok)",atencao:"var(--warn)",risco:"var(--err)"}[sm.nivel]||"var(--ok)";
  const pillIc=sm.nivel==="ok"?svg("shield"):svg("alert");
  const isNvme=!!(disk&&(String(disk.tran||"").toLowerCase()==="nvme"||String(disk.tipo||"").toLowerCase()==="nvme"||String(disk.nome||"").startsWith("nvme")));
  const kpis=[];
  const dupLabels=new Set();
  if(sm.temp_c!=null){
    const t=Number(sm.temp_c),pct=Math.max(4,Math.min(96,Math.round((t-20)/60*100)));
    const hi=isNvme?68:55,md=isNvme?55:45;
    const stLbl=t>hi?"Quente":t>md?"Morno":"Normal";
    const stCor=t>hi?"var(--err)":t>md?"var(--warn)":"var(--ok)";
    const viz=`<div class="g-temp" role="img" aria-label="${t} °C (${stLbl})"><span class="g-pin" style="left:${pct}%"></span></div><div class="g-lbl"><span style="color:${stCor}">${stLbl}</span><span class="mut" style="font-weight:400">${isNvme?"NVMe":"SSD/HD"}</span></div>`;
    kpis.push(["Temperatura",t+" °C",viz]);dupLabels.add("Temperatura");
  }
  if(sm.horas!=null){
    const h=Number(sm.horas),pct=Math.max(4,Math.min(100,Math.round(h/43800*100)));
    const stLbl=h<8760?"Uso leve":h<26280?"Uso moderado":"Uso prolongado";
    const viz=`<div class="g-bar"><div class="g-fill" style="width:${pct}%;background:var(--acc)"></div></div><div class="g-lbl"><span class="mut" style="font-weight:500">${esc(fmtDiskHours(h))}</span><span class="mut" style="font-weight:400">${stLbl}</span></div>`;
    kpis.push(["Tempo ligado",num(h)+" h",viz]);dupLabels.add("Tempo ligado");
  }
  if(sm.bad_sectors!=null){
    const bs=Number(sm.bad_sectors);
    const viz=bs===0
      ?`<span class="g-pill ok">✓ Sem falhas</span>`
      :`<div class="g-bar"><div class="g-fill" style="width:${Math.min(100,Math.max(18,bs*12))}%;background:${bs>=5?"var(--err)":"var(--warn)"}"></div></div><span class="g-pill ${bs>=5?"err":"warn"}">⚠ Atenção</span>`;
    kpis.push(["Setores ruins",num(bs),viz]);dupLabels.add("Setores defeituosos");dupLabels.add("Setores ruins");
  }
  const vidaIt=(sm.itens||[]).find(i=>i[0]==="Vida útil restante");
  if(vidaIt){
    const vp=parseInt(String(vidaIt[1]),10);
    if(!Number.isNaN(vp)){
      const vc=vp<=10?"var(--err)":vp<=25?"var(--warn)":"var(--ok)";
      const viz=`<div class="g-bar"><div class="g-fill" style="width:${Math.max(3,Math.min(100,vp))}%;background:${vc}"></div></div><div class="g-lbl"><span style="color:${vc}">${vp}% restante</span></div>`;
      kpis.push(["Vida útil restante",vp+"%",viz]);dupLabels.add("Vida útil restante");
    }
  }
  if(sm.selftest){
    const sl=String(sm.selftest).toLowerCase();
    const cls=sl.includes("falh")||sl.includes("erro")?"err":sl.includes("aten")?"warn":"ok";
    const ic=cls==="ok"?"✓":cls==="warn"?"⚠":"✕";
    kpis.push(["Autoteste",sm.selftest,`<span class="g-pill ${cls}">${ic} ${esc(sm.selftest)}</span>`]);dupLabels.add("Último autoteste");dupLabels.add("Autoteste");
  }
  const extraItens=(sm.itens||[]).filter(i=>!dupLabels.has(i[0]));
  const hist=!readOnly?(S.hd.smartHist||[]).slice(0,6).map(h=>`<div><b>${esc({short:"Rápido",long:"Completo"}[h.tipo]||h.tipo||"Teste")}</b><span>${h.estado==="concluido"?"concluído":esc(h.estado||"—")} · ${dtime(h.t)}</span></div>`).join(""):"";
  const headTitle=readOnly
    ?(disk?`SMART registrado · ${esc(disk.modelo||disk.nome)}`:"SMART registrado")
    :esc(hdDiskTitle(disk));
  const headSub=readOnly
    ?[disk&&disk.nome?disk.nome:"",savedWhen?"Salvo em "+dtime(savedWhen):""].filter(Boolean).join(" · ")
    :[disk&&disk.modelo?disk.nome:"",sm.fonte?"Leitura via "+sm.fonte:""].filter(Boolean).join(" · ");
  const diagLines=(sm.avisos&&sm.avisos.length)
    ?sm.avisos.map(a=>`<div class="desc" style="color:${cor};margin-top:8px">${esc(a)}</div>`).join("")
    :(sm.nivel==="ok"?`<div class="desc" style="color:var(--ok);margin-top:8px">Disco saudável — nenhum sinal de falha detectado.</div>`:"");
  const showDet=!!S.hd.showDetails;
  const moreOpen=!!S.hd.moreOpen;
  const actions=readOnly
    ?(extraItens.length?`<div class="hd-details-row"><span class="mut small">Registro histórico (somente leitura)</span><button type="button" class="link" data-a="hddetails" aria-expanded="${showDet}">${showDet?"Ocultar detalhes técnicos ▴":"Mais detalhes técnicos ▾"}</button></div>`:"")
    :`<div class="hd-details-row"><div class="smartbtns" style="margin-top:4px"><button class="btn pri" data-a="hdchecksmart" ${S.hd.smartBusy?"disabled":""}>${S.hd.smartBusy?"Lendo...":"Atualizar SMART"}</button><button class="btn" data-a="smartquick">Autoteste rápido (~2 min)</button><div class="hd-more-wrap"><button type="button" class="btn" data-a="hdmore" aria-expanded="${moreOpen}">Mais opções ▾</button>${moreOpen?`<div class="hd-more-menu" role="menu"><button type="button" data-a="smartread">Diagnóstico completo (smartctl)</button><button type="button" data-a="smarthist">${S.hd.smartHist?"Atualizar histórico":"Ver histórico de autotestes"}</button></div>`:""}</div></div>${extraItens.length?`<button type="button" class="link" data-a="hddetails" aria-expanded="${showDet}">${showDet?"Ocultar detalhes técnicos ▴":"Mais detalhes técnicos ▾"}</button>`:""}</div>`;
  return `<div class="card"><div class="card-head sm"><div><div class="card-title">${headTitle}</div>${headSub?`<div class="card-sub">${esc(headSub)}</div>`:""}</div><span class="hd-pill ${esc(sm.nivel||"ok")}">${pillIc}<span>Saúde: ${esc(sm.titulo)}</span></span></div>${diagLines}${kpis.length?`<div class="hd-kpis">${kpis.map(k=>`<div class="hd-kpi"><span>${esc(k[0])}</span><b>${esc(k[1])}</b>${k[2]||""}</div>`).join("")}</div>`:""}${extraItens.length&&showDet?`<div class="hdkv" style="margin-top:8px">${extraItens.map(i=>`<div><span>${esc(i[0])}</span><b>${esc(i[1])}</b></div>`).join("")}</div>`:""}${actions}${!readOnly&&S.hd.smartMsg?`<div class="sn-res ${S.hd.smartOk===false?"err":""}" role="status" style="margin-top:10px">${esc(S.hd.smartMsg)}</div>`:""}${hist?`<div class="smart-hist">${hist}</div>`:""}</div>`;
}
async function smartHist(silent){
  try{const r=await api("/api/hd/selftest?dev="+encodeURIComponent(S.hd.dev));S.hd.smartHist=r.items||[];if(!silent){S.hd.smartOk=true;S.hd.smartMsg=(r.items||[]).length?"Histórico atualizado.":"Nenhum autoteste registrado ainda."}}
  catch(e){S.hd.smartOk=false;S.hd.smartMsg="Não foi possível ler o histórico: "+e}
  if(S.view==="hd")renderHd();
}
async function smartRun(tipo){
  if(!(await pedirSenha()))return;
  S.hd.smartMsg="";let r;try{r=await post("/api/hd/selftest",{dev:S.hd.dev,tipo})}catch(e){r={ok:false,error:String(e)}}
  S.hd.smartOk=!!r.ok;
  S.hd.smartMsg=r.ok?(r.dry?"Modo simulação: o teste não foi iniciado.":(r.mensagem||"Teste iniciado.")):("Não foi possível iniciar: "+(r.error||"erro"));
  await smartHist(true);
}
async function smartRead(){
  if(!(await pedirSenha()))return;
  const dev=S.hd.dev;
  S.hd.smartOk=true;S.hd.smartMsg="Lendo diagnóstico detalhado com smartctl... pode pedir sua senha.";
  if(S.view==="hd")renderHd();
  let r;try{r=await post("/api/hd/selftest/log",{dev})}catch(e){r={ok:false,error:String(e)}}
  S.hd.smartOk=!!r.ok;
  if(r.ok&&r.smart&&r.smart.ok){
    S.hd.health=S.hd.health||{};
    S.hd.health[dev]=Object.assign({_loaded:true,fonte:"smartctl"},S.hd.health[dev]||{},r.smart);
  }
  S.hd.smartMsg=r.ok?(r.dry?"Modo simulação: nada foi lido.":"Diagnóstico detalhado (smartctl) atualizado."):("Não foi possível ler: "+(r.error||"erro"));
  await smartHist(true);
}
function hdResult(st,skipSmart){
  const run=st.state==="running",modo=st.mode==="deep"?"profunda":(st.mode==="smart"?"SMART":"básica"),pct=st.nc?Math.round(st.done/st.nc*100):0;
  let ver="";
  if(st.state==="done"){
    if(st.mode==="smart"){
      const sm=st.smart||{};
      ver=sm.nivel==="risco"?`<span class="err">● Alerta de risco no diagnóstico SMART.</span>`:sm.nivel==="atencao"?`<span style="color:var(--warn)">● Pontos de atenção detectados no SMART.</span>`:`<span class="ok">● Diagnóstico SMART e sensores verificados sem alertas.</span>`;
    }else if(st.bad>0)ver=`<span class="err">● ${num(st.bad)} bloco(s) com falha de leitura.</span> Faça backup dos arquivos importantes e considere substituir o disco.`;
    else if(st.slow>0)ver=`<span style="color:var(--warn)">● Sem falhas de leitura, mas ${num(st.slow)} bloco(s) responderam lentamente.</span> Pode indicar desgaste; repita a verificação depois.`;
    else ver=`<span class="ok">● Todos os blocos testados foram lidos sem problemas.</span>${st.mode==="basic"?" A verificação básica testa amostras; para análise completa use a profunda.":""}`;
  }else if(st.state==="cancelled")ver="Verificação cancelada.";
  else if(st.state==="error")ver=`<span class="err">${esc(st.erro||"A verificação falhou.")}</span>`;
  const _diskObj=(S.hd.disks||[]).find(x=>x.dev===(st.dev||S.hd.dev))||null;
  const _lh=_diskObj&&S.hd.health&&S.hd.health[_diskObj.dev];
  const _smPill=_lh&&_lh.ok&&!st.savedView&&!run?`<span class="hd-pill ${esc(_lh.nivel||"ok")}">${_lh.nivel==="ok"?svg("shield"):svg("alert")}<span>Saúde: ${esc(_lh.titulo)}</span></span>`:"";
  const _resTitle=st.savedView
    ?`${_diskObj?esc(hdDiskTitle(_diskObj))+" · ":""}Verificação ${modo}`
    :run?`Verificação ${modo} em andamento`
    :(_diskObj?esc(hdDiskTitle(_diskObj)):`Resultado da verificação ${modo}`);
  const _resSub=[`Verificação ${modo}`,st.nome||(_diskObj&&_diskObj.nome)||"",st.quando?dtime(st.quando):""].filter(Boolean).join(" · ");
  let h=`<div class="card"><div class="card-head sm"><div><div class="card-title">${_resTitle}</div><div class="card-sub">${esc(_resSub)}</div></div><div class="row" style="gap:8px;align-items:center">${_smPill}${st.savedView?`<button class="link" data-a="hdshow" data-v="">Voltar ao resumo</button>`:run?`<button class="btn" data-a="hdcancel">Cancelar</button>`:""}</div></div>`;
  if(run)h+=`<div class="bar big mt10" id="hd-progress"><div class="seg" id="hd-progress-fill" style="width:${pct}%;background:var(--acc)"></div></div><div class="row2"><span id="hd-percent">${pct}%</span><span id="hd-eta">${st.eta!=null?"Restam ~"+fmtDur(st.eta):"calculando..."}</span></div>`;
  else h+=`<div class="desc mt10 mb12">${ver}</div>`;
  if(st.nc){
    let cells="";for(let i=0;i<st.cells.length;i++)cells+=`<i class="c${st.cells[i]}${run&&i===st.cur?" cur":""}"></i>`;
    const bp=st.done?(st.bad/st.done*100).toFixed(1):"0.0";
    h+=`<div class="hdwrap" data-hd-live="${run?1:0}"><div class="hdgrid" id="hd-grid" style="--cols:${st.cols}">${cells}</div><div class="hdside"><div class="hdleg"><div><i class="c1"></i>Ok</div><div><i class="c2"></i>Lento</div><div><i class="c3"></i>Com falha</div><div><i class="c0"></i>Não testado</div><div class="mut small mt8">Cada bloco = ${fmt(st.cell)}</div></div><div class="hdstat"><span>Falhas</span><b id="hd-bad-pct">${bp} %</b><span>Lentos</span><b id="hd-slow">${num(st.slow)}</b><span>Velocidade</span><b id="hd-speed">${st.vel?st.vel.toFixed(0)+" MB/s":"—"}</b><span>Posição</span><b id="hd-pos">${fmt(st.pos)}</b><span>Decorrido</span><b id="hd-elapsed">${hms(st.t)}</b></div></div></div>`;
  }else if(run)h+=`<div class="mut mt10"><span class="spin"></span> Aguardando autorização e preparando...</div>`;
  return h+`</div>`+(skipSmart?"":hdSmartCard(st.smart,_diskObj,!!st.savedView,st.quando))+(st.savedView?"":hdIsoPanel(st));
}
function renderHd(){syncSide();
  const H=S.hd,st=H.st||{state:"idle"},run=st.state==="running";
  let h=`<div class="crumb"><span>Sistema</span><i>›</i>Integridade do disco</div>`;
  if(H.disks==null){$("#app").innerHTML=h+`<div class="card"><div class="empty"><span class="spin"></span> Procurando discos...</div></div>`;return}
  if(!H.disks.length){$("#app").innerHTML=h+`<div class="card"><div class="empty">Nenhum HD ou SSD encontrado.</div></div>`;return}
  const d=H.disks.find(x=>x.dev===H.dev)||H.disks[0];
  const liveHere=st.state!=="idle"&&st.dev===d.dev;
  const saved=st.saved||null;
  const viewMode=H.savedMode&&saved&&saved.checks&&saved.checks[H.savedMode]?H.savedMode:"";
  const liveHealth=(H.health&&H.health[d.dev])||null;
  const dot=x=>{const u=x.ultima||{},c=u.deep||u.basic||u.smart;const lh=H.health&&H.health[x.dev];if(c){const r=hdCheckResumo(c);return ` <span class="okd${r.cls==="warn"?" w":r.cls==="err"?" e":""}" style="margin:0 0 0 2px;width:6px;height:6px;box-shadow:none"></span>`}if(lh&&lh.ok){return ` <span class="okd${lh.nivel==="atencao"?" w":lh.nivel==="risco"?" e":""}" style="margin:0 0 0 2px;width:6px;height:6px;box-shadow:none"></span>`}return ""};
  h+=`<div class="chips tight mb12">${H.disks.map(x=>{const hasT=x.modelo&&x.tipo&&new RegExp("\\b"+x.tipo+"\\b","i").test(x.modelo);const lbl=x.modelo?(hasT?`${x.modelo} · ${fmt(x.size)}`:`${x.modelo} · ${fmt(x.size)} · ${x.tipo}`):`${x.nome} · ${x.tipo} ${fmt(x.size)}`;return `<button class="chip${x.dev===d.dev?" on":""}" data-a="hdsel" data-v="${esc(x.dev)}" title="${esc(x.dev+" — "+hdUltimaTitulo(x))}">${esc(lbl)}${dot(x)}</button>`}).join("")}</div>`;
  if(H.err&&H.helperHd!==false)h+=`<div class="banner bad">${esc(H.err)}</div>`;
  if(viewMode){
    h+=`<div class="row between mb10"><span class="badge">Resultado salvo em ${esc(d.nome)}</span><button class="link" data-a="hdshow" data-v="">Voltar ao resumo</button></div>`;
    h+=hdResult(Object.assign({},saved.checks[viewMode],{savedView:true,nome:d.nome}));
  }else if(!run){
    const lastSurf=saved&&saved.checks&&(saved.checks.deep||saved.checks.basic);
    const hasSurfResult=!!(liveHere||lastSurf);
    if(!hasSurfResult)h+=hdSmartCard(liveHealth,d);
    const est=d.size/(d.tipo==="HD"?110e6:d.tipo==="SSD"?350e6:1500e6);
    const surfMode=H.surfMode==="deep"?"deep":"basic";
    if(H.helperHd===false){
      h+=`<div class="hd-surf-unavail"><div class="hd-surf-unavail-row"><div class="hd-surf-unavail-left">${svg("disk")}<span>Teste de superfície bloco a bloco</span><span class="badge">Requer pacote nativo</span><button type="button" class="help-tip" aria-label="Sobre o teste de superfície">?<span class="help-pop">Disponível no pacote nativo (.pkg.tar.zst no Arch/CachyOS ou .deb no Ubuntu/Debian) com policy Polkit. A leitura SMART e os autotestes já funcionam normalmente no AppImage.</span></button></div><details><summary>Como ativar ▾</summary><p>A leitura de saúde SMART, temperatura, tempo ligado e autotestes já funcionam normalmente no AppImage. Para habilitar também o teste de superfície bloco a bloco e o isolamento de blocos, instale o pacote nativo do Linux Clean Space (<code>.pkg.tar.zst</code> ou <code>.deb</code>), que inclui o auxiliar em <code>/usr/lib/linux-clean-space</code>.</p></details></div></div>`;
    }else{
      const surfDesc=surfMode==="deep"
        ?`Lê o disco inteiro bloco por bloco para detectar falhas e áreas lentas. Estimativa: ${fmtDur(est)}.`
        :`Testa leitura de amostras em cada região do disco em cerca de 1 minuto (somente leitura).`;
      h+=`<div class="card hd-surf-card"><div class="hd-surf-top"><div><div class="card-title" style="display:flex;align-items:center;gap:8px">Teste de superfície <button type="button" class="help-tip" aria-label="Diferença entre básico e profundo">?<span class="help-pop">Básico testa amostras rápidas em cada região (~1 min). Profundo lê todos os blocos do disco para achar falhas ocultas ou setores lentos. Ambos são somente leitura.</span></button></div><div class="card-sub">${esc(surfDesc)}</div></div><div class="row" style="gap:8px;align-items:center;flex-wrap:wrap"><div class="segctl" role="tablist" aria-label="Modo do teste de superfície"><button type="button" role="tab" class="${surfMode==="basic"?"on":""}" aria-selected="${surfMode==="basic"}" data-a="hdsurfmode" data-v="basic">Básico (~1 min)</button><button type="button" role="tab" class="${surfMode==="deep"?"on":""}" aria-selected="${surfMode==="deep"}" data-a="hdsurfmode" data-v="deep">Profundo (${fmtDur(est)})</button></div><button class="btn pri" data-a="hdstart" data-v="${surfMode}">Iniciar verificação</button></div></div></div>`;
    }
    if(liveHere){
      h+=hdResult(st,true);
      if(saved)h+=hdSavedPanel(saved);
    }else if(saved){
      if(lastSurf)h+=hdResult(Object.assign({},lastSurf,{savedView:false,nome:d.nome,dev:d.dev}),true);
      h+=hdSavedPanel(saved);
    }
  }else if(liveHere){
    h+=hdResult(st);
  }else{
    h+=`<div class="banner">Verificação em andamento em <b>${esc(st.nome||st.dev||"outro disco")}</b>. Você pode acompanhar por lá; este disco mostra o último resultado salvo.</div>`;
    if(saved)h+=hdSavedPanel(saved);
  }
  $("#app").innerHTML=h;
}

async function saveCfg(){
  const seq=(S._cfgSeq=(S._cfgSeq||0)+1);
  const pe=document.getElementById("protcfg"),ex=document.getElementById("exclcfg");
  const corpo={
    dias_sem_uso:S.cfg.dias_sem_uso,tema:themePref(),idioma:langPref(),
    segundo_plano:!!S.cfg.segundo_plano,
    analise_segundo_plano:S.cfg.analise_segundo_plano!==false,
    notificacoes:S.cfg.notificacoes!==false,
    alerta_disco_pct:S.cfg.alerta_disco_pct||85,
    intervalo_analise_h:S.cfg.intervalo_analise_h||6,
    iniciar_com_sistema:!!S.cfg.iniciar_com_sistema,
    boas_vindas_visto:!!S.cfg.boas_vindas_visto,
  };
  if(pe)corpo.protegidos_extra=pe.value.split(/[\n,]+/).map(s=>s.trim()).filter(Boolean);
  if(ex)corpo.exclusoes=ex.value.split(/\n+/).map(s=>s.trim()).filter(Boolean);
  try{const r=await post("/api/config",corpo);if(seq!==S._cfgSeq)return;S.cfg=Object.assign({},S.cfg,r);applyTheme(S.cfg.tema);applyLang(S.cfg.idioma);S.usoDias=S.cfg.dias_sem_uso;S.cfgMsg="✓ Configurações salvas e valendo agora.";announce(S.cfgMsg)}
  catch(e){if(seq!==S._cfgSeq)return;S.cfgMsg="Não foi possível salvar: "+e}
  if(S.view==="settings")renderSettings();
}
function dupSelect(keepOldest){
  S.sinfo="";S.ssel.clear();S.ssz={};
  const ehTemp=p=>/\/(Downloads|Transferências|tmp|Temp)(\/|$)/i.test(p||"");
  ((S.result&&S.result.dups&&S.result.dups.grupos)||[]).forEach(g=>{
    const arqs=(g.arqs||[]).filter(a=>a.t);
    if(!arqs.length)return;
    const pref=arqs.filter(a=>!ehTemp(a.p));
    const cand=pref.length?pref:arqs;
    let manter=cand[0];
    if(keepOldest){const comData=cand.filter(a=>a.m>0);if(comData.length)manter=comData.reduce((a,b)=>a.m<=b.m?a:b)}
    arqs.forEach(a=>{if(a.p!==manter.p){S.ssel.add(a.p);S.ssz[a.p]=g.size}});
  });
  const trunc=((S.result&&S.result.dups&&S.result.dups.grupos)||[]).some(g=>g.mais>0);
  if(!S.ssel.size)S.sinfo="Nenhuma cópia extra pode ser selecionada (só existe uma cópia acessível em cada grupo).";
  else S.sinfo=`${num(S.ssel.size)} arquivo(s) selecionado(s) para a lixeira (priorizando manter cópias fora de Downloads/tmp).${trunc?" Alguns grupos têm mais de 10 cópias; confira antes de confirmar.":""}`;
  renderScan();
}

function renderSettings(){syncSide();
  let h=`<div class="crumb"><span>Sistema</span><i>›</i>Configurações</div>`;
  h+=`<h3>Idioma</h3><div class="card"><div class="top" style="align-items:center"><span class="sethead"><span class="setic">🌐</span><span class="nm" style="font-size:14.5px;font-weight:600">Idioma</span></span><div class="segctl" role="group" aria-label="Idioma">${[["pt","🇧🇷 PT"],["en","🇺🇸 EN"],["es","🇪🇸 ES"]].map(x=>`<button type="button" data-a="langset" data-v="${x[0]}" class="${langPref()===x[0]?"on":""}" aria-pressed="${langPref()===x[0]}" style="font-size:15px;padding:7px 16px">${x[1]}</button>`).join("")}</div></div><div class="desc" style="margin-top:6px">Português é o padrão. English e Español traduzem a interface na hora e a escolha fica salva para a próxima abertura.</div></div>`;
  const bgOn=!!S.cfg.segundo_plano;
  const bgScanOn=S.cfg.analise_segundo_plano!==false;
  const bgNotifOn=S.cfg.notificacoes!==false;
  const bgAutoOn=!!S.cfg.iniciar_com_sistema;
  const bgPct=S.cfg.alerta_disco_pct||85;
  const bgInt=S.cfg.intervalo_analise_h||6;
  const bgSub=bgOn?`<div style="margin-top:14px;padding-top:14px;border-top:1px solid var(--line);display:flex;flex-direction:column;gap:12px">
    <div class="top" style="align-items:center"><div><div class="nm" style="font-size:13.5px;font-weight:600">Análises automáticas em segundo plano</div><div class="desc">Checagem leve de espaço em disco, caches seguros, órfãos e SMART. Nunca apaga nada sozinho.</div></div><span style="display:inline-flex;align-items:center;gap:8px"><span class="small ${bgScanOn?"ok":"mut"}" style="font-weight:600">${bgScanOn?"Ativado":"Desativado"}</span><button type="button" class="sw${bgScanOn?" on":""}" data-a="togglebgscan" role="switch" aria-checked="${bgScanOn}" aria-label="Análises automáticas em segundo plano"><i></i></button></span></div>
    <div class="top" style="align-items:center"><div><div class="nm" style="font-size:13.5px;font-weight:600">Notificações do sistema</div><div class="desc">Envia avisos discretos (com intervalo anti-spam de 24h) quando houver recomendação.</div></div><span style="display:inline-flex;align-items:center;gap:8px"><span class="small ${bgNotifOn?"ok":"mut"}" style="font-weight:600">${bgNotifOn?"Ativado":"Desativado"}</span><button type="button" class="sw${bgNotifOn?" on":""}" data-a="togglebgnotif" role="switch" aria-checked="${bgNotifOn}" aria-label="Notificações do sistema"><i></i></button></span></div>
    <div class="top" style="align-items:center"><div><div class="nm" style="font-size:13.5px;font-weight:600">Iniciar minimizado com o sistema</div><div class="desc">Cria entrada em <code>~/.config/autostart</code> para iniciar na bandeja ao ligar o PC.</div></div><span style="display:inline-flex;align-items:center;gap:8px"><span class="small ${bgAutoOn?"ok":"mut"}" style="font-weight:600">${bgAutoOn?"Ativado":"Desativado"}</span><button type="button" class="sw${bgAutoOn?" on":""}" data-a="toggleautostart" role="switch" aria-checked="${bgAutoOn}" aria-label="Iniciar minimizado com o sistema"><i></i></button></span></div>
    <div class="row" style="gap:16px;flex-wrap:wrap;align-items:center">
      <label class="row" style="gap:8px;font-size:13px"><span>Avisar quando disco passar de</span><select class="sel" id="bgpctcfg">${[75,80,85,90,95].map(n=>`<option value="${n}"${n===bgPct?" selected":""}>${n}%</option>`).join("")}</select></label>
      <label class="row" style="gap:8px;font-size:13px"><span>Frequência</span><select class="sel" id="bgintcfg">${[[1,"A cada 1 hora"],[6,"A cada 6 horas"],[12,"A cada 12 horas"],[24,"1 vez por dia"]].map(x=>`<option value="${x[0]}"${x[0]===bgInt?" selected":""}>${x[1]}</option>`).join("")}</select></label>
    </div>
  </div>`:"";
  h+=`<h3>Segundo plano, análises e atualizações</h3><div class="card"><div class="top" style="align-items:center"><span class="sethead"><span class="setic">🔔</span><span class="nm" style="font-size:14.5px;font-weight:600">Manter ativo em segundo plano</span></span><span style="display:inline-flex;align-items:center;gap:10px"><span class="small ${bgOn?"ok":"mut"}" style="font-weight:600">${bgOn?"Ativado":"Desativado"}</span><button type="button" class="sw${bgOn?" on":""}" data-a="togglebg" role="switch" aria-checked="${bgOn}" aria-label="Manter ativo em segundo plano"><i></i></button></span></div><div class="desc" style="margin-top:6px">Interruptor principal: mantém o ícone na bandeja do sistema, checa atualizações a cada 30 min e habilita análises leves com recomendações.</div>${bgSub}<div style="display:flex;align-items:center;gap:10px;flex-wrap:wrap;margin-top:12px"><button type="button" class="btn" data-a="bgscannow">Analisar agora</button><button type="button" class="btn" data-a="updchecknow">Verificar atualizações agora</button>${S.bgMsg?`<span class="mut small" role="status">${esc(S.bgMsg)}</span>`:""}${S.updStatus?`<span class="mut small" role="status">${esc(S.updStatus)}</span>`:""}</div></div>`;
  h+=`<h3>Aplicativos</h3><div class="card"><div class="top" style="align-items:center"><span class="sethead"><span class="setic">🕐</span><span class="nm" style="font-size:14.5px;font-weight:600">Considerar aplicativo sem uso após</span></span><select class="sel" id="dayscfg">${DIAS.map(n=>`<option value="${n}"${n===S.cfg.dias_sem_uso?" selected":""}>${n} dia${n>1?"s":""}</option>`).join("")}</select></div><div class="desc" style="margin-top:6px">Define o filtro “Não usado há N dias” na aba Aplicativos.</div><div class="tip" style="margin-top:10px">O último uso é estimado a partir de processos em execução, atalhos, histórico do terminal e arquivos na pasta pessoal. Dependências herdam o uso dos aplicativos que precisam delas.</div></div>`;
  const _protList=(S.cfg.protegidos_extra||[]).map(x=>x.trim()).filter(Boolean);
  const _exclList=(S.cfg.exclusoes||[]).map(x=>x.trim()).filter(Boolean);
  const _pr=S.cfgPresets||{packages:[],folders:[]};
  const _pkgChips=S.cfgShowPkg?`<div class="chips tight mt8">${(_pr.packages||[]).length?_pr.packages.map(p=>`<button type="button" class="chip${_protList.includes(p)?" on":""}" data-a="togglepresetpkg" data-v="${esc(p)}">${esc(p)}</button>`).join(""):`<span class="mut small">Carregando opções...</span>`}</div>`:"";
  const _dirChips=S.cfgShowDir?`<div class="chips tight mt8">${(_pr.folders||[]).length?_pr.folders.map(f=>`<button type="button" class="chip${_exclList.includes(f)?" on":""}" data-a="togglepresetdir" data-v="${esc(f)}">${esc(f)}</button>`).join(""):`<span class="mut small">Carregando opções...</span>`}</div>`:"";
  const _protN=protectedCount();
  h+=`<h3>Proteções pessoais</h3><div class="card"><div class="row between" style="gap:8px;flex-wrap:wrap;padding-bottom:12px;margin-bottom:12px;border-bottom:1px solid var(--line)"><div><div class="nm" style="font-size:14.5px;font-weight:600">Itens protegidos (${_protN})</div><div class="desc">Veja tudo o que você marcou como protegido (caches, pastas, aplicativos e pacotes) e remova a proteção quando quiser.</div></div><button type="button" class="btn sm pri" data-a="openprot">Ver protegidos${_protN?` (${_protN})`:""}</button></div><div class="row between" style="gap:8px;flex-wrap:wrap"><label class="nm" for="protcfg" style="font-size:14.5px;font-weight:600">Pacotes protegidos (um por linha ou separados por vírgula)</label><button type="button" class="btn sm" data-a="cfgpresetpkg" aria-expanded="${!!S.cfgShowPkg}">${S.cfgShowPkg?"Ocultar opções prontas ▴":"Opções prontas ▾"}</button></div>${_pkgChips}<textarea id="protcfg" rows="3" placeholder="ex: neovim, docker, postgresql" style="width:100%;box-sizing:border-box;margin-top:8px;padding:8px 10px;border-radius:8px;border:1px solid var(--line2);background:var(--card2);color:var(--fg);font:12.5px ui-monospace,SFMono-Regular,Menlo,monospace">${esc(_protList.join("\n"))}</textarea><div class="desc" style="margin-top:6px">Pacotes listados aqui não podem ser removidos nem como dependência de outro pacote.</div><div class="row between" style="gap:8px;flex-wrap:wrap;margin-top:14px"><label class="nm" for="exclcfg" style="font-size:14.5px;font-weight:600">Pastas ignoradas na verificação profunda (uma por linha)</label><button type="button" class="btn sm" data-a="cfgpresetdir" aria-expanded="${!!S.cfgShowDir}">${S.cfgShowDir?"Ocultar opções prontas ▴":"Opções prontas ▾"}</button></div>${_dirChips}<textarea id="exclcfg" rows="3" placeholder="ex: ~/Work&#10;~/Projetos" style="width:100%;box-sizing:border-box;margin-top:8px;padding:8px 10px;border-radius:8px;border:1px solid var(--line2);background:var(--card2);color:var(--fg);font:12.5px ui-monospace,SFMono-Regular,Menlo,monospace">${esc(_exclList.join("\n"))}</textarea><div class="desc" style="margin-top:6px">Essas pastas não entram na varredura nem nas sugestões de limpeza. Caminhos relativos ou de sistema são ignorados.</div></div>`;
  h+=`<h3>Dados</h3><div class="card"><div class="top" style="align-items:center"><span class="sethead"><span class="setic">🗂️</span><span class="nm" style="font-size:14.5px;font-weight:600">Configurações e históricos</span></span><div style="display:flex;gap:8px;flex-wrap:wrap"><button class="btn" data-a="opendata">Abrir pasta</button><button class="btn" data-a="showwelcome">Guia de boas-vindas</button><button class="btn" data-a="cfgreset" title="Limpar proteções e pastas ignoradas e voltar aos valores padrão">Voltar ao padrão</button></div></div><div class="desc" style="margin-top:6px">Armazenados em <code>~/.local/share/linux-clean-space</code> (somente seu usuário). Remover essa pasta restaura o padrão.</div>${S.cfgMsg?`<div class="sn-res" role="status" style="margin-top:8px">${esc(S.cfgMsg)}</div>`:""}</div>`;
  h+=`<div class="savebar" id="savebar" hidden><button class="btn pri" id="savecfgbtn" data-a="savecfg" disabled>Salvar configurações</button><button class="btn" data-a="cfgundo">Desfazer</button><span class="mut small" id="cfgstate" role="status">Alterações não salvas</span></div>`;
  h+=`<h3>Desinstalar</h3><div class="card"><div class="top" style="align-items:center"><span class="sethead"><span class="setic danger">🗑️</span><span class="nm" style="font-size:14.5px;font-weight:600">Desinstalar Linux Clean Space</span></span><button class="btn danger" data-a="selfuninstall">Desinstalar…</button></div><div class="desc" style="margin-top:6px">Remove atalho, programa instalado e dados do aplicativo. Nenhum arquivo pessoal é apagado.</div><div style="margin-top:14px;padding-top:14px;border-top:1px solid var(--line)"><div class="nm" style="font-size:13.5px;font-weight:600;margin-bottom:6px">Limpeza rápida do sistema</div><div class="desc" style="margin-bottom:10px">Remove apenas caches e arquivos temporários recriáveis do sistema, sempre com confirmação antes de apagar.</div><div style="display:flex;gap:8px;flex-wrap:wrap"><button class="btn" data-a="sysquickclean" data-v="cache">Apagar cache do sistema</button><button class="btn" data-a="sysquickclean" data-v="temp">Apagar temporários do sistema</button><button class="btn pri" data-a="sysquickclean" data-v="both">Apagar cache e temporários</button></div></div></div>`;
  h+=`<h3>Sobre</h3><div class="card about">
  <div class="about-hero">
    <div class="about-mark">${svg("disk")}</div>
    <div class="about-head">
      <div class="about-title">Linux Clean Space <span class="badge">v${esc(VERSAO)}</span></div>
      <div class="about-tag">Espaço, limpeza e saúde do disco — em português, para Linux.</div>
      <div class="about-credit">Criado por <b>${esc(AUTOR)}</b> <svg class="flag" viewBox="0 0 20 14" width="18" height="13" role="img" aria-label="Brasil" style="vertical-align:-2px;border-radius:2px"><title>Brasil</title><rect width="20" height="14" fill="#009c3b"/><path d="M10 1.2L18.4 7L10 12.8L1.6 7Z" fill="#ffdf00"/><circle cx="10" cy="7" r="3.2" fill="#002776"/></svg>, com o uso de <b>inteligência artificial</b> no desenvolvimento.</div>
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
  <div class="about-foot"><span>Dados do app: <code>~/.local/share/linux-clean-space</code></span><span>Histórico de limpezas mantido por 30 dias.</span></div>
</div>`;
  $("#app").innerHTML=h;
  const snap=()=>["dayscfg","protcfg","exclcfg"].map(id=>{const e=document.getElementById(id);return e?e.value:""}).join("\u0001");
  const base=snap(),bar=document.getElementById("savebar"),btn=document.getElementById("savecfgbtn"),st=document.getElementById("cfgstate");
  S._cfgBase={days:String(S.cfg.dias_sem_uso||30),prot:(S.cfg.protegidos_extra||[]).join("\n"),excl:(S.cfg.exclusoes||[]).join("\n")};
  const check=()=>{const dirty=snap()!==base;if(bar)bar.hidden=!dirty;if(btn)btn.disabled=!dirty;if(st)st.textContent=dirty?"Alterações não salvas":"Tudo salvo"};
  ["dayscfg","protcfg","exclcfg"].forEach(id=>{const e=document.getElementById(id);if(e){e.addEventListener("input",check);e.addEventListener("change",check)}});
  check();
}
const SYS_CACHE_KEYS=new Set(["thumbs","npm","nvcache","steamshader","cargo","gradle","go","pacman"]);
const SYS_TEMP_KEYS=new Set(["tmp","journal","coredump"]);
function sysQuickCats(mode){
  const allow=mode==="cache"?SYS_CACHE_KEYS:mode==="temp"?SYS_TEMP_KEYS:new Set([...SYS_CACHE_KEYS,...SYS_TEMP_KEYS]);
  return (S.cats||[]).filter(c=>allow.has(c.key)&&(c.risco||"seguro")==="seguro");
}
function sysQuickModal(mode){
  const cats=sysQuickCats(mode);
  const tit=mode==="cache"?"Apagar cache do sistema?":mode==="temp"?"Apagar temporários do sistema?":"Apagar cache e temporários do sistema?";
  if(!cats.length){modal(`<h4>${tit}</h4><div class="mut">Nenhuma categoria aplicável foi encontrada neste sistema.</div><div class="btns"><button class="btn pri" data-a="closemodal">Fechar</button></div>`);return}
  const list=cats.map(c=>`<li><span>${esc(c.nome)}</span><em>${S.sizes[c.key]!=null?fmt(S.sizes[c.key]):"…"}</em></li>`).join("");
  modal(`<h4>${tit}</h4><div class="mut">Apenas arquivos recriáveis destas categorias serão limpos. Nenhum documento pessoal é apagado.</div><ul class="un-list mt10">${list}</ul><div class="btns"><button class="btn" data-a="closemodal">Cancelar</button><button class="btn danger" data-a="confirmsysquick" data-v="${esc(mode)}">Confirmar limpeza</button></div>`);
}
async function runSysQuickClean(mode){
  const cats=sysQuickCats(mode);
  if(cats.some(c=>c.root)&&!(await pedirSenha())){sysQuickModal(mode);return}
  modal(`<h4>Limpando...</h4><div class="mut"><span class="spin"></span> Aguarde enquanto os itens selecionados são limpos.</div>`);
  let total=0;const errs=[];
  for(const c of cats){
    try{const r=await post("/api/clean",{key:c.key});if(r&&r.ok)total+=r.freed||0;else errs.push(c.nome+": "+((r&&r.error)||"erro"))}
    catch(e){errs.push(c.nome+": "+e)}
  }
  cats.forEach(c=>{S.sizes[c.key]=undefined;S.det[c.key]=undefined});
  loadHist();loadTrash();refreshDisks();loadSizes(cats.map(c=>c.key));
  modal(`<h4 class="${errs.length?"warn":"ok"}">✓ ${S.dry?"Simulação concluída":"Limpeza concluída"}</h4><div class="mut">${S.dry?"Espaço que seria liberado: ":"Espaço liberado: "}<b>${fmt(total)}</b>.${errs.length?`<div class="err mt8">${esc(errs.slice(0,4).join(" · "))}</div>`:""}</div><div class="btns" style="margin-top:14px"><button class="btn pri" data-a="closemodal">Fechar</button></div>`);
}

/* ---------- geral ---------- */
function trashFiltered(){
  const items=(S.trash&&S.trash.items)||[];
  const q=(S.trashQ||"").trim().toLowerCase();
  let list=q?items.filter(it=>(it.name+" "+(it.orig||"")).toLowerCase().includes(q)):items.slice();
  if(S.trashSort==="date")list.sort((a,b)=>(b.when||0)-(a.when||0));
  else if(S.trashSort==="name")list.sort((a,b)=>(a.name||"").localeCompare(b.name||""));
  else list.sort((a,b)=>(b.size||0)-(a.size||0));
  return list;
}
function renderTrash(keepFocus){
  syncSide();
  const T=S.trash||{state:"idle",items:[],total:0,n:0};
  const validIds=new Set((T.items||[]).map(it=>it.id));
  [...S.trashSel].forEach(id=>{if(!validIds.has(id))S.trashSel.delete(id)});
  let h=`<div class="crumb"><span>Sistema</span><i>›</i>Lixeira</div>`;
  if(T.state==="loading"){$("#app").innerHTML=h+`<div class="empty"><span class="spin"></span> Lendo a lixeira...</div>`;return}
  if(T.state==="error")h+=`<div class="banner bad" role="alert">Não consegui ler a lixeira: ${esc(T.err||"erro")}</div>`;
  const list=trashFiltered();
  const allVisSel=list.length>0&&list.every(it=>S.trashSel.has(it.id));
  h+=`<div class="card"><div class="top"><span class="nm">${num(T.n||0)} item(ns) · ${fmt(T.total||0)}</span><div style="display:flex;gap:8px;flex-wrap:wrap"><button class="btn" data-a="trashreload">Atualizar</button><button class="btn danger" data-a="tempty" ${T.n?"":"disabled"}>Esvaziar tudo</button></div></div><div class="desc">Nada vem marcado por padrão. Selecione itens abaixo para restaurar ou esvaziar apenas os escolhidos, ou use “Esvaziar tudo” para limpar toda a lixeira de vez.</div>`;
  if(T.items.length){
    h+=`<div class="tr-tools"><input id="trashq" class="srch" type="search" value="${esc(S.trashQ||"")}" placeholder="Buscar na lixeira..."><select id="trashsort" class="btn" aria-label="Ordenar lixeira">${[["size","Maior tamanho"],["date","Mais recentes"],["name","Nome (A–Z)"]].map(o=>`<option value="${o[0]}"${S.trashSort===o[0]?" selected":""}>${o[1]}</option>`).join("")}</select><button class="btn" data-a="tall">${allVisSel?"Desmarcar tudo":"Selecionar tudo"}</button></div>`;
  }
  h+=`</div>`;
  if(!T.items.length)h+=`<div class="empty">A lixeira está vazia.</div>`;
  else if(!list.length)h+=`<div class="empty">Nenhum item encontrado na lixeira com este filtro.</div>`;
  else h+=`<div class="list">`+list.map(it=>{
    const sel=S.trashSel.has(it.id),open=S.trashOpen.has(it.id);
    return `<div class="card trrow"><input type="checkbox" data-a="tpick" data-v="${esc(it.id)}" ${sel?"checked":""} aria-label="Selecionar ${esc(it.name)}"><div class="mid"><div class="t">${esc(it.name)}</div><div class="s">${dtime(it.when)} · <button type="button" class="link" data-a="topen" data-v="${esc(it.id)}">${open?"Ocultar caminho":"Ver caminho"}</button></div>${open?`<div class="tr-path">${esc(prettyPath(it.orig))}</div>`:""}</div><div class="r" style="display:flex;align-items:center;gap:14px"><span>${fmt(it.size)}</span><button class="btn sm" data-a="trestore" data-v="${esc(it.id)}" ${S.trashBusy?"disabled":""}>Restaurar</button></div></div>`;
  }).join("")+`</div>`;
  if(S.trashSel.size>0){
    const selItems=(T.items||[]).filter(it=>S.trashSel.has(it.id));
    const selSize=selItems.reduce((a,it)=>a+(it.size||0),0);
    h+=`<div class="trashbar" role="region" aria-label="Ações da seleção na lixeira"><span class="trashbar-info">${num(selItems.length)} item(ns) selecionado(s) · ${fmt(selSize)}</span><div class="trashbar-acts"><button class="link" data-a="tclear">Desmarcar</button><button class="btn pri" data-a="trestoresel" ${S.trashBusy?"disabled":""}>Restaurar selecionados</button><button class="btn danger" data-a="temptysel" ${S.trashBusy?"disabled":""}>Esvaziar selecionados</button></div></div>`;
  }
  $("#app").innerHTML=h;
  if(keepFocus){const q=document.getElementById("trashq");if(q){q.focus();q.setSelectionRange(q.value.length,q.value.length)}}
}
function trashParecePerfil(it){
  return /(^|\/)(\.config|\.mozilla|\.var|snap|profile|profiles|Default|Local Storage|Cookies|Login Data)(\/|$)/i.test(it.orig||"")||/perfil|profile/i.test(it.name||"");
}
function trashListasHtml(items){
  if(!items.length)return "";
  const li=it=>`<li title="${esc(it.orig||"")}"><b>${esc(it.name)}</b> · ${fmt(it.size)} · ${dtime(it.when)}<br><span class="mut small">${esc(prettyPath(it.orig||""))}</span></li>`;
  const grandes=[...items].sort((a,b)=>(b.size||0)-(a.size||0)).slice(0,5);
  const recentes=[...items].sort((a,b)=>(b.when||0)-(a.when||0)).slice(0,5);
  const perfil=items.filter(trashParecePerfil).sort((a,b)=>(b.size||0)-(a.size||0)).slice(0,5);
  let h=`<div class="tr-sec"><h5>Maiores itens</h5><ul>${grandes.map(li).join("")}</ul></div>`;
  h+=`<div class="tr-sec"><h5>Mais recentes</h5><ul>${recentes.map(li).join("")}</ul></div>`;
  if(perfil.length)h+=`<div class="tr-sec"><h5>Parecem perfil de app</h5><div class="mut small mb8">Confira: pode ter login, extensões ou dados do app.</div><ul>${perfil.map(li).join("")}</ul></div>`;
  return h;
}
function emptyTrashModal(ids){
  const T=S.trash||{};
  if(ids&&ids.length){
    const selItems=(T.items||[]).filter(it=>ids.includes(it.id));
    const selSize=selItems.reduce((a,it)=>a+(it.size||0),0);
    modal(`<h4>Esvaziar ${num(selItems.length)} item(ns) selecionado(s)?</h4><div class="warnbox"><b>Isto apaga de vez apenas os ${num(selItems.length)} item(ns) selecionados (${fmt(selSize)}).</b> Os demais itens permanecem na lixeira. Não há como desfazer.</div><div class="btns"><button class="btn" data-a="closemodal">Cancelar</button><button class="btn danger" data-a="confirmemptysel">Esvaziar selecionados · ${fmt(selSize)}</button></div>`);
    return;
  }
  modal(`<h4>Esvaziar toda a lixeira?</h4><div class="warnbox"><b>Isto apaga de vez todos os ${num(T.n||0)} item(ns) da lixeira (${fmt(T.total||0)}).</b> Não há como desfazer. Se quiser recuperar algo, use “Restaurar” antes.</div><div class="btns"><button class="btn" data-a="closemodal">Cancelar</button><button class="btn danger" data-a="confirmempty">Esvaziar tudo · ${fmt(T.total||0)}</button></div>`);
}
async function runEmptyTrash(ids){
  const partial=!!(ids&&ids.length);
  modal(`<h4>${partial?"Esvaziando itens selecionados...":"Esvaziando toda a lixeira..."}</h4><div class="mut"><span class="spin"></span> Aguarde.</div>`);
  let r;try{r=await post("/api/trash/empty",partial?{ids}:{confirm:"ESVAZIAR"})}catch(e){r={ok:false,error:String(e)}}
  if(r.ok){
    if(!partial){if(!(r.erros||[]).length)trashReset()}
    if(partial)ids.forEach(id=>S.trashSel.delete(id));else S.trashSel.clear();
    S.trash={state:"idle",items:[],total:0,n:0,err:""};
    announce((partial?"Itens removidos: ":"Lixeira esvaziada: ")+fmt(r.freed||0));
    modal(`<h4 class="ok">✓ ${partial?"Itens selecionados esvaziados":"Lixeira esvaziada"}${S.dry?" (simulação)":""}</h4><div class="mut">${fmt(r.freed||0)} liberados.${(r.erros||[]).length?`<br><span class="err">${(r.erros||[]).length} item(ns) não puderam ser apagados.</span>`:""}</div><div class="btns" style="margin-top:14px"><button class="btn pri" data-a="closemodal">Fechar</button></div>`);
    loadHist();refreshDisks();await loadTrash();
  }
  else modal(`<h4 class="err">Não foi possível esvaziar</h4><div class="err" style="word-break:break-word">${esc(r.error||"erro")}</div><div class="btns" style="margin-top:14px"><button class="btn" data-a="closemodal">Fechar</button></div>`);
}
async function restoreTrashSelected(){
  if(S.trashBusy||!S.trashSel.size)return;
  const ids=[...S.trashSel];S.trashBusy=true;renderTrash();
  let ok=0,erros=[];
  for(const id of ids){
    try{const r=await post("/api/trash/restore",{id});if(r.ok){ok++;S.trashSel.delete(id)}else erros.push(r.error||"erro")}
    catch(e){erros.push(String(e))}
  }
  S.trashBusy=false;
  modal(`<h4 class="${erros.length?"warn":"ok"}">${ok} item(ns) restaurado(s)${S.dry?" (simulação)":""}</h4>${erros.length?`<div class="err">${erros.length} falha(s): ${esc(erros.slice(0,3).join("; "))}</div>`:""}<div class="btns" style="margin-top:14px"><button class="btn pri" data-a="closemodal">Fechar</button></div>`);
  await loadTrash();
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
  const _sync=trashSync();
  if(S.view==="trash")renderTrash();else if(_sync&&S.view==="home")renderHome();
}
function trashHint(){
  const T=S.trash;if(!T||T.state!=="done"||!T.n)return "";
  return `<div class="trow"><span class="ti">${svg("trash")}</span><span class="tx"><b>Lixeira · ${num(T.n)} ${T.n===1?"item":"itens"}</b><small>Dá para restaurar ou esvaziar de vez</small></span><span class="tz">${fmt(T.total||0)}</span><button type="button" class="link" data-a="view" data-v="trash">Abrir</button></div>`;
}
document.addEventListener("pointerdown",e=>{
  const b=e.target.closest&&e.target.closest(".btn,.chip,.segctl button,.vsw button");
  if(!b||b.disabled||(window.matchMedia&&matchMedia("(prefers-reduced-motion:reduce)").matches))return;
  const r=b.getBoundingClientRect(),d=Math.max(r.width,r.height)*2.1,sp=document.createElement("span");
  sp.className="ripple";sp.style.width=sp.style.height=d+"px";
  sp.style.left=(e.clientX-r.left)+"px";sp.style.top=(e.clientY-r.top)+"px";
  b.appendChild(sp);setTimeout(()=>sp.remove(),580);
});
document.addEventListener("keydown",e=>{
  if((e.key==="Enter"||e.key===" ")&&e.target.classList&&e.target.classList.contains("tg")){e.preventDefault();e.target.click();return}
  if(e.key==="Escape"&&S.focus&&S.view==="home"&&!document.querySelector("#modal .modal")){S.focus=null;renderHome();return}
  if(e.key==="Escape"&&document.querySelector("#modal .modal")){
    if((S.un&&S.un.state==="running")||(S.tr&&S.tr.state==="running")||(S.bk&&S.bk.state==="running")||isoBusy())return;
    if(_senhaResolve){senhaResponde(false);return}S.un=null;S.tr=null;S.bk=null;S.iso=null;S.cmKeys=null;S.cmSim=null;modal("");return
  }
  if((e.ctrlKey||e.metaKey)&&e.key.toLowerCase()==="b"&&!/^(INPUT|TEXTAREA|SELECT)$/.test(e.target.tagName)){e.preventDefault();toggleSide();return}
  if(e.key==="/"&&S.view==="apps"&&!/^(INPUT|TEXTAREA|SELECT)$/.test(e.target.tagName)){const q=document.getElementById("q");if(q){e.preventDefault();q.focus()}}
});
function animateView(){const app=$("#app");if(!app)return;app.classList.remove("anim-in");void app.offsetWidth;app.classList.add("anim-in");clearTimeout(S._animT);S._animT=setTimeout(()=>app.classList.remove("anim-in"),750)}
function syncAppIcons(root){
  (root||document).querySelectorAll(".aic img,.un-ic img").forEach(img=>{
    const p=img.parentElement;if(!p)return;
    if(img.complete){if(img.naturalWidth>0)p.classList.add("has-img");else{img.style.display="none";p.classList.remove("has-img")}}
  });
}
document.addEventListener("load",ev=>{const img=ev.target;if(img&&img.tagName==="IMG"&&img.parentElement&&(img.parentElement.classList.contains("aic")||img.parentElement.classList.contains("un-ic")))img.parentElement.classList.add("has-img")},true);
document.addEventListener("error",ev=>{const img=ev.target;if(img&&img.tagName==="IMG"&&img.parentElement&&(img.parentElement.classList.contains("aic")||img.parentElement.classList.contains("un-ic"))){img.style.display="none";img.parentElement.classList.remove("has-img")}},true);
function syncDryBar(){const b=document.getElementById("drybar");if(!b)return;if(S.dry){b.hidden=false;b.innerHTML=`${svg("alert")}<span><b>Modo simulação (--dry-run)</b> · Nada será apagado ou alterado de verdade.</span>`}else{b.hidden=true;b.innerHTML=""}}
/* ---------- celular (Android via ADB) ---------- */
let phoneScanTimer=null;
async function phonePollDevices(silent){
  try{
    const r=await api("/api/phone/devices");
    S.phone.adbOk=r.adb_ok!==false;
    S.phone.devices=r.devices||[];
    S.phone.mdns=r.mdns||[];
    const ready=S.phone.devices.filter(d=>d.ready);
    if(!ready.some(d=>d.serial===S.phone.serial))S.phone.serial=ready.length?ready[0].serial:"";
    syncSide();
    if(!silent&&S.view==="phone")renderPhone();
    if(S.phone.serial&&!S.phone.overview)phoneLoadOverview();
  }catch(e){}
}
async function phoneInit(){
  await phonePollDevices(true);
  if(S.phone.serial){
    phoneLoadOverview();
    phoneLoadTrash();
    phoneScanPoll();
  }
  renderPhone();
}
async function phoneLoadOverview(){
  if(!S.phone.serial)return;
  S.phone.overview={_loading:true};
  if(S.view==="phone")renderPhone();
  try{S.phone.overview=await api("/api/phone/overview?serial="+encodeURIComponent(S.phone.serial))}
  catch(e){S.phone.overview={ok:false,error:String(e)}}
  if(S.view==="phone")renderPhone();
}
async function phoneLoadOverviewSilent(){
  if(!S.phone.serial||!S.phone.overview||S.phone.overview._loading)return;
  try{
    const nv=await api("/api/phone/overview?serial="+encodeURIComponent(S.phone.serial));
    if(nv&&nv.ok){
      const changed=nv.locked!==S.phone.overview.locked||(nv.battery&&S.phone.overview.battery&&nv.battery.level!==S.phone.overview.battery.level);
      S.phone.overview=nv;
      if(changed&&S.view==="phone")renderPhone();
    }
  }catch(e){}
}
async function phoneLoadApps(){
  if(!S.phone.serial)return;
  S.phone.apps={_loading:true};
  if(S.view==="phone")renderPhone();
  try{S.phone.apps=await api("/api/phone/apps?serial="+encodeURIComponent(S.phone.serial))}
  catch(e){S.phone.apps={ok:false,error:String(e)}}
  if(S.view==="phone")renderPhone();
}
async function phoneLoadTrash(){
  if(!S.phone.serial)return;
  try{S.phone.trash=await api("/api/phone/trash?serial="+encodeURIComponent(S.phone.serial))}
  catch(e){S.phone.trash={ok:false,items:[],count:0,total:0}}
  syncSide();
  if(S.view==="phone")renderPhone();
}
async function phoneScanPoll(){
  clearTimeout(phoneScanTimer);
  try{
    const st=await api("/api/phone/scan/status");
    S.phone.scan=st;
    if(st.state==="running"){
      phoneScanTimer=setTimeout(phoneScanPoll,900);
      if(S.view==="phone"&&S.phone.tab==="scan")renderPhone();
      return;
    }
    if(st.has_result&&(!S.phone.scanRes||S.phone.scanRes.serial!==st.serial)){
      const r=await api("/api/phone/scan/result");
      if(r.ok)S.phone.scanRes=r.dados;
    }
    if(S.view==="phone"&&S.phone.tab==="scan")renderPhone();
  }catch(e){}
}
function phoneTutorialModal(){
  modal(`<h4>Como conectar seu celular Android</h4>
    <div class="mut">Tudo funciona sem root usando ADB (o mesmo protocolo do scrcpy), por cabo USB ou Wi-Fi.</div>
    <ol class="ph-step-list">
      <li><b>Ative as Opções do desenvolvedor</b><small>No celular, abra <b>Configurações › Sobre o telefone</b> e toque 7 vezes em <b>Número da compilação</b> (ou Versão do MIUI/One UI).</small></li>
      <li><b>Opção mais fácil — Cabo USB</b><small>Abra <b>Opções do desenvolvedor</b>, ative <b>Depuração USB</b>, conecte o cabo no PC e toque em <b>Permitir</b> na janela que aparecer no celular.</small></li>
      <li><b>Opção sem fio — Depuração por Wi-Fi (Android 11+)</b><small>Com PC e celular no mesmo Wi-Fi, abra <b>Opções do desenvolvedor › Depuração por Wi-Fi</b> e ative.</small></li>
      <li><b>Pareamento na primeira vez</b><small>Toque em <b>Parear dispositivo com código de pareamento</b>, abra <b>Parear pela 1ª vez</b> aqui no app e digite o <b>IP:porta</b> e o <b>código de 6 dígitos</b>.</small></li>
      <li><b>Conectar por Wi-Fi</b><small>Volte à tela de Depuração por Wi-Fi, copie o <b>Endereço IP e porta</b> exibido no topo, cole aqui e clique em <b>Conectar Wi-Fi</b>.</small></li>
    </ol>
    <div class="btns" style="margin-top:16px"><button class="btn pri" data-a="closemodal">Entendi</button></div>`);
}
function phoneDupSelect(keepOldest){
  const P=S.phone;P.scanSel.clear();P.scanSz={};
  ((P.scanRes&&P.scanRes.duplicados&&P.scanRes.duplicados.grupos)||[]).forEach(g=>{
    const fs=g.files||[];if(fs.length<2)return;
    const sorted=[...fs].sort((a,b)=>keepOldest?(a.mtime-b.mtime):(b.mtime-a.mtime));
    sorted.slice(1).forEach(f=>{P.scanSel.add(f.path);P.scanSz[f.path]=f.size});
  });
  renderPhone();
}
function renderPhone(keepFocus){
  syncSide();
  const P=S.phone;
  const fId=keepFocus&&document.activeElement?document.activeElement.id:null;
  const fPos=fId&&document.activeElement.selectionStart!=null?document.activeElement.selectionStart:null;
  let h=`<div class="crumb"><span>Dispositivos</span><i>›</i>Celular (Android)</div>`;
  if(P.devices===null){$("#app").innerHTML=h+`<div class="card"><div class="empty"><span class="spin"></span> Procurando celulares via ADB...</div></div>`;return}
  const ready=P.devices.filter(d=>d.ready);
  const unauth=P.devices.filter(d=>d.unauthorized);
  if(!P.adbOk){
    h+=`<div class="card"><div class="card-title">ADB não encontrado neste computador</div><div class="card-sub mt6">Para analisar e limpar um celular Android pelo PC (USB ou Wi-Fi), instale o pacote <code>adb</code> (Android Platform Tools):</div><div class="codebox mt10">Arch / CachyOS: sudo pacman -S android-tools\nUbuntu / Debian: sudo apt install adb\nFedora: sudo dnf install android-tools</div><div class="mt12"><button class="btn pri" data-a="phrefresh">Verificar novamente</button></div></div>`;
    $("#app").innerHTML=h;return;
  }
  if(!ready.length){
    if(unauth.length){
      h+=`<div class="banner warn"><b>Celular detectado, aguardando permissão:</b> desbloqueie a tela do aparelho (${esc(unauth[0].model)}) e toque em <b>Permitir depuração</b>. Depois clique em <b>Atualizar</b>.</div>`;
    }
    h+=`<div class="card"><div class="card-head sm"><div><div class="card-title">Conectar celular Android</div><div class="card-sub">Conecte por cabo USB com Depuração USB ativada ou informe o endereço Wi-Fi do ADB abaixo. Tudo funciona sem root, apenas no armazenamento interno do usuário.</div></div><button type="button" class="btn" data-a="phtutorial">Como conectar?</button></div>`;
    h+=`<div class="ph-connect-row"><input id="phwifi" type="text" placeholder="IP:porta (ex.: 192.168.1.50:38421)" value="${esc(P.wifiAddr||"")}" aria-label="Endereço IP e porta Wi-Fi"><button type="button" class="btn pri" data-a="phconnect" ${P.busy?"disabled":""}>Conectar Wi-Fi</button><button type="button" class="btn" data-a="phrefresh" ${P.busy?"disabled":""}>Atualizar</button></div>`;
    const mdnsConn=(P.mdns||[]).filter(m=>m.type==="connect");
    if(mdnsConn.length){
      h+=`<div class="mt12"><div class="small mut mb6">Celulares detectados automaticamente na rede Wi-Fi (mDNS):</div><div class="chips tight">${mdnsConn.map(m=>`<button type="button" class="chip" data-a="phmdns" data-v="${esc(m.addr)}" title="${esc(m.name)}">Conectar ${esc(m.addr)}</button>`).join("")}</div></div>`;
    }
    h+=`<details class="hd-setup" style="margin-top:12px"><summary>${svg("wifi")} Parear pela 1ª vez (Android 11+ com código de 6 dígitos)</summary><p>Se for a primeira vez usando Depuração por Wi-Fi, faça o pareamento rápido informando o IP:porta e o código mostrados em <b>Parear dispositivo com código de pareamento</b> no celular.</p><div class="ph-connect-row"><input id="phpairaddr" type="text" placeholder="IP:porta de pareamento" value="${esc(P.pairAddr||"")}"><input id="phpaircode" type="text" placeholder="Código (6 dígitos)" maxlength="6" style="max-width:165px" value="${esc(P.pairCode||"")}"><button type="button" class="btn" data-a="phpair" ${P.busy?"disabled":""}>Parear</button></div></details>`;
    if(P.msg)h+=`<div class="sn-res ${P.msgOk?"":"err"}" role="status" style="margin-top:10px">${esc(P.msg)}</div>`;
    h+=`</div>`;
    $("#app").innerHTML=h;return;
  }
  const dev=ready.find(d=>d.serial===P.serial)||ready[0];
  P.serial=dev.serial;
  if(ready.length>1){
    h+=`<div class="chips tight mb12">${ready.map(d=>`<button class="chip${d.serial===dev.serial?" on":""}" data-a="phsel" data-v="${esc(d.serial)}">${esc(d.model)} · ${d.connection==="wifi"?"Wi-Fi":"USB"}</button>`).join("")}</div>`;
  }
  const trashN=(P.trash&&P.trash.count)||0;
  const userN=(P.apps&&P.apps.ok)?P.apps.user_count:null;
  h+=`<div class="pagehead"><div><div class="page-sub" title="Serial ADB: ${esc(dev.serial)}">${esc(dev.model)} · ${dev.connection==="wifi"?"Conectado via Wi-Fi":"Conectado via USB"}</div></div><div class="row" style="gap:8px;flex-wrap:wrap"><div class="segctl" role="tablist" aria-label="Abas do celular">${[["overview","Visão geral",""],["apps","Aplicativos",userN!=null?userN:""],["scan","Verificação profunda",""],["trash","Lixeira do celular",trashN?trashN:""]].map(t=>`<button type="button" role="tab" class="${P.tab===t[0]?"on":""}" aria-selected="${P.tab===t[0]}" data-a="phtab" data-v="${t[0]}">${t[1]}${t[2]!==""?`<span class="cnt">${t[2]}</span>`:""}</button>`).join("")}</div><button type="button" class="btn sm" data-a="phrefresh">Atualizar</button><button type="button" class="btn sm" data-a="phtutorial">Como conectar?</button></div></div>`;
  if(P.overview&&P.overview.ok&&P.overview.locked){
    h+=`<div class="banner warn" style="margin-bottom:10px"><b>Celular bloqueado:</b> com a tela apagada ou bloqueada no Wi-Fi, a economia de energia do Android pode pausar ou derrubar verificações longas.</div>`;
  }
  if(P.msg)h+=`<div class="sn-res ${P.msgOk?"":"err"}" role="status" style="margin-bottom:10px">${esc(P.msg)}</div>`;

  if(P.tab==="overview"){
    const ov=P.overview;
    if(!ov||ov._loading){
      h+=`<div class="card"><div class="empty"><span class="spin"></span> Lendo armazenamento e sensores do celular...</div></div>`;
    }else if(!ov.ok){
      h+=`<div class="card"><div class="err">${esc(ov.error||"Erro ao ler celular.")}</div><div class="mt10"><button class="btn pri" data-a="phrefresh">Tentar novamente</button></div></div>`;
    }else{
      const st=ov.storage||{total:0,used:0,free:0,pct:0},bt=ov.battery||{};
      const circ=2*Math.PI*42,dash=(Math.min(100,st.pct||0)/100)*circ;
      h+=`<div class="card"><div class="card-head sm"><div><div class="card-title">${esc(ov.model||dev.model)}</div><div class="card-sub">Android ${esc(ov.android||"—")} · Conectado via ${ov.connection==="wifi"?"Wi-Fi":"USB"}</div></div><div class="row" style="gap:8px;flex-wrap:wrap"><button class="btn sm" data-a="phtab" data-v="scan">Verificação profunda</button><button class="btn sm" data-a="phtab" data-v="apps">Aplicativos</button>${ov.trash_count?`<button class="btn sm" data-a="phtab" data-v="trash">Lixeira (${ov.trash_count})</button>`:""}${ov.connection==="wifi"?`<button class="btn sm" data-a="phdisconnect">Desconectar Wi-Fi</button>`:""}</div></div>`;
      const btLvl=bt.level!=null?Math.max(0,Math.min(100,Number(bt.level))):null;
      const btCor=btLvl==null?"var(--acc)":btLvl<=20?"var(--err)":btLvl<=40?"var(--warn)":"var(--ok)";
      const btBar=btLvl!=null?`<div class="g-bar" style="margin-top:6px"><div class="g-fill" style="width:${btLvl}%;background:${btCor}"></div></div>`:"";
      h+=`<div class="row" style="gap:24px;align-items:center;flex-wrap:wrap;margin-top:14px"><svg width="110" height="110" viewBox="0 0 110 110" aria-hidden="true"><circle cx="55" cy="55" r="42" fill="none" stroke="var(--track)" stroke-width="11"/><circle cx="55" cy="55" r="42" fill="none" stroke="var(--acc)" stroke-width="11" stroke-dasharray="${dash.toFixed(1)} ${circ.toFixed(1)}" stroke-linecap="round" transform="rotate(-90 55 55)"/><text x="55" y="53" text-anchor="middle" fill="var(--fg)" font-size="20" font-weight="750">${st.pct||0}%</text><text x="55" y="69" text-anchor="middle" fill="var(--mut)" font-size="10.5">em uso</text></svg><div class="ph-hero" style="flex:1;margin-top:0"><div class="ph-stat"><span>Usado</span><b>${fmt(st.used)}</b></div><div class="ph-stat"><span>Disponível</span><b>${fmt(st.free)}</b></div><div class="ph-stat"><span>Capacidade</span><b>${fmt(st.total)}</b></div><div class="ph-stat"><span>Bateria</span><b>${btLvl!=null?btLvl+"%":"—"}</b>${btBar}<small class="mut" style="font-size:11px;display:block;margin-top:4px">${esc(bt.status||"")}${bt.temp_c!=null?" · "+bt.temp_c+" °C":""}</small></div></div></div></div>`;
      if(ov.thumbs_bytes>=1024){
        h+=`<div class="card"><div class="row between" style="gap:12px;flex-wrap:wrap"><div><div class="card-title">Limpeza rápida: Miniaturas da galeria</div><div class="card-sub">Cache recriável automaticamente pelo celular (${fmt(ov.thumbs_bytes)}). Nenhuma foto ou vídeo original é apagado.</div></div><button class="btn pri" data-a="phthumbs">Limpar miniaturas · ${fmt(ov.thumbs_bytes)}</button></div></div>`;
      }
      const maxF=Math.max(1,...(ov.folders||[]).map(f=>f.size||0));
      h+=`<div class="card"><div class="card-title mb10">Principais pastas do armazenamento interno</div>${(ov.folders||[]).length?ov.folders.map(f=>`<div class="ph-bar-row"><div class="ph-bar-main"><div class="ph-bar-top"><b>${esc(f.name)}</b><span>${fmt(f.size)}</span></div><div class="ph-bar-track"><i style="width:${Math.max(2,Math.round(f.size/maxF*100))}%"></i></div></div></div>`).join(""):`<div class="mut">Nenhuma pasta encontrada.</div>`}</div>`;
    }
  }else if(P.tab==="apps"){
    const ap=P.apps;
    if(!ap||ap._loading){
      h+=`<div class="card"><div class="empty"><span class="spin"></span> Listando aplicativos do celular...</div></div>`;
    }else if(!ap.ok){
      h+=`<div class="card"><div class="err">${esc(ap.error||"Erro ao listar apps.")}</div></div>`;
    }else{
      const q=(P.appQ||"").toLowerCase().trim();
      const base=P.appFilter==="system"?(ap.system||[]):(ap.user||[]);
      const filt=q?base.filter(a=>a.name.toLowerCase().includes(q)||a.package.toLowerCase().includes(q)):base;
      h+=`<div class="card"><div class="row between" style="gap:10px;flex-wrap:wrap;margin-bottom:12px"><div class="row" style="gap:8px;align-items:center"><div class="segctl" role="tablist"><button type="button" role="tab" class="${P.appFilter==="user"?"on":""}" data-a="phappf" data-v="user">Usuário <span class="cnt">${ap.user_count}</span></button><button type="button" role="tab" class="${P.appFilter==="system"?"on":""}" data-a="phappf" data-v="system">Sistema <span class="cnt">${ap.system_count}</span></button></div>${P.appFilter==="user"?`<span class="mut small">Total: ${fmt(ap.user_total)}</span>`:""}<button type="button" class="help-tip" aria-label="Sobre o tamanho dos aplicativos">?<span class="help-pop">Sem root, o Android informa o tamanho disponível pelo sistema (APK); caches privados internos podem variar. Aplicativos do sistema ficam protegidos contra desinstalação.</span></button></div><input id="phappq" class="search" type="search" placeholder="Buscar aplicativo ou pacote..." value="${esc(P.appQ||"")}" style="max-width:280px"></div>`;
      h+=filt.length?filt.slice(0,200).map(a=>`<div class="ph-app-row"><div class="ph-app-meta"><b>${esc(a.name)}</b><small>${esc(a.package)}</small></div><div class="row" style="gap:12px;align-items:center">${a.size?`<span class="mut" style="font-variant-numeric:tabular-nums">${fmt(a.size)}</span>`:""}${a.system?`<span class="badge">Protegido</span>`:`<button type="button" class="btn sm danger" data-a="phuninst" data-v="${esc(a.package)}" data-n="${esc(a.name)}">Desinstalar</button>`}</div></div>`).join(""):`<div class="empty">Nenhum aplicativo encontrado.</div>`;
      h+=`</div>`;
    }
  }else if(P.tab==="scan"){
    const sc=P.scan||{state:"idle"};
    const run=sc.state==="running";
    h+=`<div class="card"><div class="row between" style="gap:12px;flex-wrap:wrap"><div><div class="card-title">Verificação profunda do celular</div><div class="card-sub">Analisa o armazenamento interno em busca de pastas grandes, arquivos grandes, duplicados e lixo provável. Nada é apagado durante a verificação.</div></div><div class="row" style="gap:10px;align-items:center;flex-wrap:wrap">${run?`<button class="btn" data-a="phscancancel">Cancelar</button>`:`<label class="row" style="gap:6px;font-size:13px;cursor:pointer"><input id="phscandups" type="checkbox" ${P.scanDups?"checked":""}> Procurar duplicados</label><button class="btn pri" data-a="phscanstart">Iniciar verificação</button>`}</div></div>`;
    if(run){
      h+=`<div class="bar big mt12"><div class="seg" style="width:${sc.pct||10}%;background:var(--acc)"></div></div><div class="row2 mt6"><span>${esc(sc.stage||"Analisando...")}</span><span>${sc.pct||10}%</span></div>`;
    }else if(sc.state==="error"){
      h+=`<div class="banner bad mt10">${esc(sc.error||"A verificação foi interrompida.")}</div>`;
    }
    h+=`</div>`;
    const res=P.scanRes;
    if(res&&!run){
      const dups=res.duplicados||{grupos:[],desperdicio:0,total_grupos:0};
      h+=`<div class="card"><div class="row between" style="gap:10px;flex-wrap:wrap;margin-bottom:12px"><div class="segctl" role="tablist">${[["folders","Pastas",(res.pastas||[]).length],["big","Arquivos grandes",(res.grandes||[]).length],["dups","Duplicados",dups.total_grupos||0],["junk","Lixo provável",(res.lixo||[]).length]].map(t=>`<button type="button" role="tab" class="${P.scanTab===t[0]?"on":""}" data-a="phscantab" data-v="${t[0]}">${t[1]} <span class="cnt">${t[2]}</span></button>`).join("")}</div><span class="mut small">${num(res.files_count||0)} arquivos · ${fmt(res.total_bytes||0)} · ${res.duration||0}s</span></div>`;
      if(P.scanTab==="folders"){
        const maxP=Math.max(1,...(res.pastas||[]).map(f=>f.size||0));
        h+=(res.pastas||[]).length?res.pastas.map(f=>`<div class="ph-bar-row"><div class="ph-bar-main"><div class="ph-bar-top"><b>${esc(f.name)}</b><span>${fmt(f.size)}</span></div><div class="ph-bar-track"><i style="width:${Math.max(2,Math.round(f.size/maxP*100))}%"></i></div></div></div>`).join(""):`<div class="empty">Nenhuma pasta listada.</div>`;
      }else if(P.scanTab==="big"){
        h+=(res.grandes||[]).length?res.grandes.map(f=>`<label class="ph-app-row" style="cursor:pointer"><div class="row" style="gap:10px;min-width:0;flex:1"><input type="checkbox" data-a="phscanpick" data-v="${esc(f.path)}" data-s="${f.size}" ${P.scanSel.has(f.path)?"checked":""}><div class="ph-app-meta"><b>${esc(f.name)}</b><small>${esc(f.dir)}${f.mtime?" · "+dtime(f.mtime):""}</small></div></div><span class="mut" style="font-variant-numeric:tabular-nums">${fmt(f.size)}</span></label>`).join(""):`<div class="empty">Nenhum arquivo grande encontrado.</div>`;
      }else if(P.scanTab==="dups"){
        if((dups.grupos||[]).length){
          h+=`<div class="row" style="gap:8px;flex-wrap:wrap;margin-bottom:10px"><button class="btn sm" data-a="phdupold">Selecionar cópias extras (manter mais antiga)</button><button class="btn sm" data-a="phdupnew">Selecionar cópias extras (manter mais recente)</button><span class="mut small">Desperdício: ${fmt(dups.desperdicio||0)}</span></div>`;
          h+=dups.grupos.map(g=>`<div class="card" style="background:var(--card2);margin-bottom:8px;padding:12px 14px"><div class="row between mb6"><b>${g.count} cópias idênticas · ${fmt(g.size)} cada</b><span class="mut small">economiza até ${fmt(g.size*(g.count-1))}</span></div>${(g.files||[]).map(f=>`<label class="row between" style="padding:5px 0;gap:10px;cursor:pointer"><span class="row" style="gap:8px;min-width:0"><input type="checkbox" data-a="phscanpick" data-v="${esc(f.path)}" data-s="${f.size}" ${P.scanSel.has(f.path)?"checked":""}><span style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(f.dir)}/<b>${esc(f.name)}</b></span></span><span class="mut small">${f.mtime?dtime(f.mtime):""}</span></label>`).join("")}</div>`).join("");
        }else{
          h+=`<div class="empty">${res.incluir_dups?"Nenhum arquivo duplicado encontrado.":"A busca por duplicados não foi marcada nesta verificação."}</div>`;
        }
      }else if(P.scanTab==="junk"){
        const lj=res.lixo||[];
        if(lj.length){
          const allOn=lj.every(x=>P.scanSel.has(x.path));
          h+=`<div class="row between mb10"><span class="mut small">${lj.length} itens · ${fmt(res.lixo_total||0)}</span><button class="btn sm" data-a="phjunkall">${allOn?"Desmarcar tudo":"Selecionar tudo"}</button></div>`;
          h+=lj.map(f=>`<label class="ph-app-row" style="cursor:pointer"><div class="row" style="gap:10px;min-width:0;flex:1"><input type="checkbox" data-a="phscanpick" data-v="${esc(f.path)}" data-s="${f.size}" ${P.scanSel.has(f.path)?"checked":""}><div class="ph-app-meta"><b>${esc(f.name)}</b><small>${esc(f.dir)} · ${esc(f.motivo||"")}</small></div></div><span class="mut" style="font-variant-numeric:tabular-nums">${fmt(f.size)}</span></label>`).join("");
        }else{
          h+=`<div class="empty">Nenhum lixo provável encontrado.</div>`;
        }
      }
      h+=`</div>`;
      if(P.scanSel.size){
        const tot=[...P.scanSel].reduce((a,p)=>a+(P.scanSz[p]||0),0);
        h+=`<div class="actionbar"><div class="in"><span class="grow mut small"><b>${P.scanSel.size}</b> selecionado(s) · <b>${fmt(tot)}</b></span><button class="btn" data-a="phscanclear">Desmarcar</button><button class="btn pri" data-a="phmovetrash">Mover para lixeira</button></div></div>`;
      }
    }
  }else if(P.tab==="trash"){
    const tr=P.trash||{items:[],count:0,total:0};
    const items=tr.items||[];
    h+=`<div class="card"><div class="card-head sm"><div><div class="card-title">Lixeira do celular</div><div class="card-sub">Pasta dedicada no armazenamento interno (com <code>.nomedia</code> para não aparecer na Galeria). Nada vem pré-marcado.</div></div><span class="badge">${tr.count||0} itens · ${fmt(tr.total||0)}</span></div>`;
    if(!items.length){
      h+=`<div class="empty">A lixeira do celular está vazia.</div>`;
    }else{
      const allT=items.every(i=>P.trashSel.has(i.id));
      h+=`<div class="row between mt10 mb8"><button class="btn sm" data-a="phtrashall">${allT?"Desmarcar tudo":"Selecionar tudo"}</button><button class="btn sm danger" data-a="phtrashemptyall">Esvaziar tudo</button></div>`;
      h+=items.map(i=>`<label class="ph-app-row" style="cursor:pointer"><div class="row" style="gap:10px;min-width:0;flex:1"><input type="checkbox" data-a="phtrashpick" data-v="${esc(i.id)}" ${P.trashSel.has(i.id)?"checked":""}><div class="ph-app-meta"><b>${esc(i.name)}</b><small>${esc(i.orig||"")}${i.when?" · "+dtime(i.when):""}</small></div></div><span class="mut" style="font-variant-numeric:tabular-nums">${fmt(i.size||0)}</span></label>`).join("");
    }
    h+=`</div>`;
    if(P.trashSel.size){
      const selSz=items.filter(i=>P.trashSel.has(i.id)).reduce((a,i)=>a+(i.size||0),0);
      h+=`<div class="actionbar"><div class="in"><span class="grow mut small"><b>${P.trashSel.size}</b> selecionado(s) · <b>${fmt(selSz)}</b></span><button class="btn" data-a="phtrashrestore">Restaurar selecionados</button><button class="btn danger" data-a="phtrashemptysel">Esvaziar selecionados</button></div></div>`;
    }
  }
  $("#app").innerHTML=h;
  if(fId){const fe=document.getElementById(fId);if(fe){fe.focus();if(fPos!=null)try{fe.setSelectionRange(fPos,fPos)}catch(e){}}}
}

function render(){paperCleanup();syncDryBar();const sd=$("#side");sd.__h=sideHtml();sd.innerHTML=sd.__h;({home:renderHome,apps:renderApps,scan:renderScan,trash:renderTrash,hd:renderHd,phone:renderPhone,settings:renderSettings}[S.view]||renderHome)();syncAppIcons($("#app"));if(S._animView!==S.view){S._animView=S.view;animateView()}}
function syncModalScrollBtn(){
  const cur=document.querySelector("#modal .modal");
  const btn=cur&&cur.querySelector(".modal-scroll-down");
  if(!cur||!btn)return;
  const need=cur.scrollHeight-cur.clientHeight>40&&(cur.scrollTop+cur.clientHeight<cur.scrollHeight-28);
  btn.hidden=!need;
}
function modal(html){
  const m=$("#modal");
  const dryBanner=S.dry?`<div class="drybar-modal" role="status">${svg("alert")}<span><b>Modo simulação (--dry-run)</b> — nenhuma alteração real será feita.</span></div>`:"";
  const downBtn=`<button type="button" class="modal-scroll-down" data-a="modalbottom" title="Ir para o final" aria-label="Ir para o final" hidden><svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 5v14"/><path d="M19 12l-7 7-7-7"/></svg></button>`;
  if(!html){m.innerHTML="";return}
  const cur=m.querySelector(".modal");
  if(cur){
    cur.innerHTML=dryBanner+html+downBtn;
    syncAppIcons(m);
    requestAnimationFrame(syncModalScrollBtn);
    return;
  }
  m.innerHTML=`<div class="modalbg" data-a="closemodal"><div class="modal" role="dialog" aria-modal="true" aria-label="Janela de diálogo">${dryBanner}${html}${downBtn}</div></div>`;
  const box=m.querySelector(".modal");
  if(box)box.addEventListener("scroll",syncModalScrollBtn,{passive:true});
  syncAppIcons(m);
  requestAnimationFrame(syncModalScrollBtn);
  const f=m.querySelector("input,select,button:not([disabled]):not(.modal-scroll-down)");
  if(f)setTimeout(()=>f.focus(),30);
}
let _senhaResolve=null;
function pedirSenha(){
  if(S.dry)return Promise.resolve(true);
  return new Promise(res=>{
    _senhaResolve=res;
    modal(`<div class="senha-wrap"><div class="senha-tux"><img src="/logo.svg" alt=""><span class="senha-lock">${svg("lock")}</span></div><h4>Preciso da sua senha</h4><div class="mut">Para mexer em partes do sistema, o Linux vai pedir a sua senha na janela dele. É só confirmar lá.</div><div class="tip mt10">Se cancelar, nada é apagado.</div><div class="btns"><button class="btn" data-a="senhacancel">Cancelar</button><button class="btn pri" data-a="senhacontinue">Continuar</button></div></div>`);
    const b=document.querySelector('[data-a="senhacontinue"]');if(b)setTimeout(()=>b.focus(),40);
  });
}
function senhaResponde(ok){const r=_senhaResolve;_senhaResolve=null;modal("");if(r)r(!!ok)}
function announce(msg){const l=document.getElementById("live");if(l)l.textContent=String(msg||"")}
function prettyPath(p){const h=(S.result&&S.result.home)||(S.apps&&S.apps.home)||"";return h&&p&&(p===h||p.startsWith(h+"/"))?"~"+p.slice(h.length):(p||"")}
function dtime(ts){if(!ts)return "—";const d=new Date(ts*1000);return d.toLocaleDateString("pt-BR",{day:"2-digit",month:"short"})+" "+d.toLocaleTimeString("pt-BR",{hour:"2-digit",minute:"2-digit"})}
async function copy(t){try{await navigator.clipboard.writeText(t)}catch(e){}}
async function loadSizes(keys){
  // Atualiza os valores em paralelo, mas redesenha a tela uma única vez.
  // Antes cada resposta disparava um renderHome completo.
  await pool(keys,3,async k=>{
    try{const r=await api("/api/size?key="+encodeURIComponent(k));S.sizes[k]=r.size==null?null:r.size}
    catch(e){S.sizes[k]=0}
  });
  if(S.view==="home")renderHome();
}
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
  const temPerfil=ks.some(c=>(P[c.key]&&P[c.key].items||[]).some(x=>x.risco==="perfil"))
    ||ks.some(c=>(S.det[c.key]||[]).some(x=>x.perfil&&!(S.subex[c.key]&&S.subex[c.key].has(x.id))));
  const aguardandoPrevia=ks.some(c=>c.risco==="confira"&&!P[c.key]);
  const temRoot=ks.some(c=>c.root);
  const temOrf=ks.some(c=>c.key==="orfaos");
  let h=`<h4>Confirmar limpeza</h4><div class="mut">${warn?"Inclui categorias para conferir: pode afetar login, extensões ou algo que você usa. Perfil não é limpo por padrão e app aberto/protegido é pulado.":"Serão removidos os arquivos selecionados abaixo. Confira a lista antes de continuar."}</div>${ks.every(c=>c.lixeira)?`<div class="mut small mt8"><b>Vai para a lixeira:</b> dá para restaurar depois na aba Lixeira. O espaço só libera de vez ao esvaziar a lixeira.</div>`:ks.some(c=>c.lixeira)?`<div class="mut small mt8"><b>Parte vai para a lixeira</b> (dá para restaurar na aba Lixeira) e <b>parte apaga de vez</b>, sem volta. Cada item abaixo avisa.</div>`:`<div class="mut small mt8"><b>Remoção definitiva:</b> estes itens apagam de vez, sem volta, e não vão para a Lixeira.</div>`}`;
  if(warn||temRoot){
    h+=`<div class="warnbox mt8"><b>Atenção:</b> ${warn?"há itens marcados como <b>Confira</b> ou <b>Perfil</b> — veja caminho e impacto na prévia abaixo antes de continuar.":"esta limpeza pede senha de administrador para alterar dados do sistema."}${temOrf?" A lista de pacotes órfãos será salva em <code>removidos-*.txt</code> para reinstalação se precisar.":""}</div>`;
  }
  h+=`<div class="pvl">`;
  h+=ks.map(c=>{
    const p=P[c.key],open=O.has(c.key);let body="";
    if(open){
      if(!p)body=`<div class="pv"><span class="spin"></span> Listando arquivos...</div>`;
      else{const it=p.items||[];
        body=`<div class="pv">${p.nota?`<div><span>${esc(p.nota)}</span></div>`:""}${it.length?it.map(x=>`<div><span title="${esc(x.caminho||x.nome)}">${esc(x.nome)}${x.caminho?` <em>${esc(x.caminho)}</em>`:""}${x.aviso?` <em>${esc(x.aviso)}</em>`:""}${x.risco?` <span class="badge ${x.risco==="seguro"?"okb":"warn"}">${x.risco==="perfil"?"Perfil":x.risco==="confira"?"Confira":"Seguro"}</span>`:""}</span><span>${fmt(x.size)}</span></div>`).join(""):`<div><span>${esc(p.error||"Sem lista de arquivos para esta categoria.")}</span></div>`}${p.mais>0?`<div><span>e mais ${p.mais} arquivo(s)...</span></div>`:""}</div>`}
    }
    return `<div class="pvi"><button class="pvh" data-a="prevtoggle" data-v="${esc(c.key)}"><span class="caret">${open?"▾":"▸"}</span><span class="pvn">${esc(c.nome)}${c.root?` <span class="badge">pede senha</span>`:""}${c.lixeira?` <span class="badge okb">lixeira · restaurável</span>`:` <span class="badge warn">apaga de vez</span>`}${c.risco==="confira"?` <span class="badge warn">Confira</span>`:""}${S.subex[c.key]&&S.subex[c.key].size?` <span class="badge">${onlyOf(c.key).length} de ${(S.det[c.key]||[]).filter(x=>x.id).length} itens</span>`:""}</span><span class="pvz">${fmt(selSize(c.key))}</span></button>${body}</div>`}).join("");
  h+=`</div>`;
  if(temPerfil)h+=`<label class="chk mt12"><input type="checkbox" data-a="cmperfilack" ${S.cmPerfilAck?"checked":""}><span>Entendi: há perfil de app nesta limpeza e só o cache de verdade será limpo; o perfil fica.</span></label>`;
  if(aguardandoPrevia)h+=`<div class="mut small mt8"><span class="spin"></span> Aguardando a prévia para conferir perfil...</div>`;
  h+=`<div class="tip mt10">Dica: feche navegadores antes de limpar caches. Alguns apps podem demorar mais na próxima abertura.${S.dry?" <span class=\"fw600\">Modo simulação:</span> nada será apagado.":""}</div>`;
  if(S.cmSim)h+=`<div class="banner mt10" role="status">${S.cmSim.running?`<span class="spin"></span> Simulando...`:esc(S.cmSim.msg)}</div>`;
  h+=`<div class="btns"><button class="btn" data-a="closemodal">Cancelar</button><button class="btn" data-a="exportprev" title="Salvar relatório em Markdown antes de apagar">Exportar relatório</button><button class="btn" data-a="simclean" ${S.cmSim&&S.cmSim.running?"disabled":""}>Simular (não apaga)</button><button class="btn ${warn?"danger":"pri"}" data-a="confirmclean" ${(aguardandoPrevia||(temPerfil&&!S.cmPerfilAck))?"disabled":""}>Limpar selecionados</button></div>`;
  modal(h);
  const m2=document.querySelector(".modal");if(m2)m2.scrollTop=st;
}
async function runSimClean(){
  if(!S.cmKeys||!S.cmKeys.length)return;
  S.cmSim={running:true,msg:""};cleanModal();
  let total=0,errs=[];
  for(const k of S.cmKeys){
    try{const only=onlyOf(k),r=await post("/api/clean",only?{key:k,only,dry:true}:{key:k,dry:true});if(r.ok)total+=r.freed||0;else errs.push(r.error||"erro")}
    catch(e){errs.push(String(e))}
  }
  S.cmSim={running:false,msg:errs.length?`Simulação concluída com avisos: ~${fmt(total)} seriam liberados (${errs[0]}). Nada foi apagado.`:`Simulação concluída: cerca de ${fmt(total)} seriam liberados. Nada foi apagado.`};
  cleanModal();
}
async function dlText(nome,conteudo){
  try{
    const r=await post("/api/export-file",{name:nome,content:conteudo,choose:true});
    if(r&&r.cancelled)return;
    if(r&&r.ok){
      modal(`<h4 class="ok">✓ Relatório salvo</h4><div class="mut">Arquivo salvo em:<br><code>${esc(r.path)}</code></div><div class="btns" style="margin-top:14px"><button class="btn" data-a="openexpdir">Abrir pasta</button><button class="btn pri" data-a="closemodal">Fechar</button></div>`);
      return;
    }
    if(r&&r.error){
      modal(`<h4>Não foi possível salvar</h4><div class="err">${esc(r.error)}</div><div class="btns" style="margin-top:14px"><button class="btn pri" data-a="closemodal">Fechar</button></div>`);
      return;
    }
  }catch(e){}
  const blob=new Blob([conteudo],{type:"text/markdown;charset=utf-8"});
  const u=URL.createObjectURL(blob),a=document.createElement("a");
  a.href=u;a.download=nome;document.body.appendChild(a);a.click();a.remove();
  setTimeout(()=>URL.revokeObjectURL(u),1000);
}
function exportPreviewReport(){
  const ks=(S.cmKeys||[]).map(k=>S.cats.find(c=>c.key===k)).filter(Boolean);
  const tot=ks.reduce((a,c)=>a+selSize(c.key),0);
  const lines=[
    "# Relatório pré-limpeza — Linux Clean Space v"+VERSAO,
    "Data: "+new Date().toLocaleString("pt-BR"),
    "Modo: "+(S.dry?"Simulação (--dry-run)":"Normal (prévia antes da exclusão)"),
    "Espaço estimado a liberar: "+fmt(tot),
    "",
    "| Categoria | Destino | Risco | Estimativa |",
    "|---|---|---|---|",
    ...ks.map(c=>`| ${c.nome} | ${c.lixeira?"Lixeira (restaurável)":"Definitivo"} | ${c.risco==="confira"?"Revisar":"Seguro"} | ${fmt(selSize(c.key))} |`),
    "",
    "_Gerado antes de qualquer exclusão. Nenhum documento pessoal entra na limpeza automática._"
  ];
  dlText("relatorio-pre-limpeza.md",lines.join("\n"));
  announce("Relatório pré-limpeza exportado.");
}
function protectedCount(){
  const excl=(S.cfg.exclusoes||[]).filter(Boolean);
  const apps=(S.cfg.apps_protegidos||[]).filter(Boolean);
  const appIds=new Set(apps.filter(x=>x.startsWith("pacman:")).map(x=>x.slice(7)));
  const pkgs=(S.cfg.protegidos_extra||[]).filter(x=>x&&!appIds.has(x));
  return excl.length+apps.length+pkgs.length;
}
function protectedModal(){
  const excl=(S.cfg.exclusoes||[]).filter(Boolean);
  const apps=(S.cfg.apps_protegidos||[]).filter(Boolean);
  const appIds=new Set(apps.filter(x=>x.startsWith("pacman:")).map(x=>x.slice(7)));
  const pkgs=(S.cfg.protegidos_extra||[]).filter(x=>x&&!appIds.has(x));
  const total=excl.length+apps.length+pkgs.length;
  let body="";
  if(!total){
    body=`<div class="empty" style="padding:20px 10px">Nenhum item protegido ainda.<br><span class="small mut">Quando você clicar em <b>Proteger</b> em um cache ou aplicativo, ele aparece aqui.</span></div>`;
  }else{
    if(excl.length){
      body+=`<div class="mt12"><div class="fw600 small mut mb8">Caches e pastas protegidas (${excl.length})</div><div class="hl" style="margin-top:0;border-top:0;padding-top:0;max-height:180px">${excl.map(p=>`<div class="hl-row"><span class="hn" title="${esc(p)}"><span class="hn-txt">${esc(prettyPath(p))}</span></span><button type="button" class="btn sm" data-a="unprotexcl" data-v="${esc(p)}">Desproteger</button></div>`).join("")}</div></div>`;
    }
    if(apps.length){
      body+=`<div class="mt12"><div class="fw600 small mut mb8">Aplicativos protegidos (${apps.length})</div><div class="hl" style="margin-top:0;border-top:0;padding-top:0;max-height:180px">${apps.map(e=>{const i=e.indexOf(":");const k=i>0?e.slice(0,i):"app",id=i>0?e.slice(i+1):e;return `<div class="hl-row"><span class="hn" title="${esc(e)}"><span class="hn-txt">${esc(id)}</span><span class="badge">${esc(k)}</span></span><button type="button" class="btn sm" data-a="unprotapp" data-v="${esc(e)}">Desproteger</button></div>`}).join("")}</div></div>`;
    }
    if(pkgs.length){
      body+=`<div class="mt12"><div class="fw600 small mut mb8">Pacotes protegidos (${pkgs.length})</div><div class="hl" style="margin-top:0;border-top:0;padding-top:0;max-height:180px">${pkgs.map(p=>`<div class="hl-row"><span class="hn" title="${esc(p)}"><span class="hn-txt">${esc(p)}</span><span class="badge">pacman</span></span><button type="button" class="btn sm" data-a="unprotpkg" data-v="${esc(p)}">Desproteger</button></div>`).join("")}</div></div>`;
    }
  }
  modal(`<h4>Itens protegidos (${total})</h4><div class="mut">Estes caches, pastas e aplicativos são ignorados nas limpezas e protegidos contra remoção acidental.</div>${body}<div class="btns" style="margin-top:16px"><button type="button" class="btn pri" data-a="closemodal">Fechar</button></div>`);
}
function welcomeModal(){
  modal(`<h4>Bem-vindo ao Linux Clean Space</h4>
    <div class="mut">Antes de começar, conheça as travas de segurança do aplicativo:</div>
    <ol class="ph-step-list">
      <li><b>Nada pessoal é apagado automaticamente</b><small>Documentos, fotos e configurações ficam fora da limpeza — apenas caches e temporários recriáveis entram por padrão.</small></li>
      <li><b>Lixeira restaurável</b><small>Arquivos do usuário vão para a aba <b>Lixeira</b> (no PC e no celular), permitindo restaurar depois ou desfazer por lote no histórico.</small></li>
      <li><b>Modo simulação sempre à mão</b><small>Use o botão <b>Simular</b> ao lado de <b>Limpar agora</b> (ou abra com <code>--dry-run</code>) para testar sem apagar nada de verdade.</small></li>
    </ol>
    <div class="btns" style="margin-top:16px"><button class="btn pri" data-a="closewelcome">Entendi, começar</button></div>`);
}
async function loadBgStatus(){try{S.bg=await api("/api/bg/status")}catch(e){}if(S.view==="home")renderHome()}
function bgRecsHtml(){
  if(!S.cfg.segundo_plano||S.cfg.analise_segundo_plano===false)return "";
  const recs=(S.bg&&S.bg.recs)||[];
  if(!recs.length)return "";
  return `<div class="card" style="border-color:var(--accb);background:color-mix(in srgb,var(--acc) 6%,var(--card))"><div class="row between mb8"><b style="font-size:14px">Recomendações da análise em segundo plano</b><button type="button" class="link" data-a="bgdismiss">Dispensar</button></div>${recs.map(r=>`<div class="row between" style="padding:7px 0;border-top:1px solid var(--line);gap:10px;flex-wrap:wrap"><div><b style="font-size:13px">${esc(r.title)}</b><div class="mut small">${esc(r.desc)}</div></div><button type="button" class="btn sm" data-a="bgreview" data-v="${esc(r.action||"home")}">Revisar</button></div>`).join("")}</div>`;
}
async function loadHist(){try{S.hist=await api("/api/history")}catch(e){}if(S.view==="home")renderHome()}
function histHtml(){
  const H=S.hist;if(!H||H.error)return "";
  if(H.n&&!S.histFull){
    const desfaz=(H.items||[]).filter(x=>x.desfazivel||x.can_undo).length;
    return `<div class="trow hist-compact"><span class="ti">${svg("pulse")}</span><span class="tx"><b>Histórico e auditoria local</b><small><b style="color:var(--ok)">${fmt(H.total)}</b> liberados · ${H.n} ${H.n===1?"limpeza":"limpezas"} · ${fmt(H.mes)} neste mês${desfaz?` · ${desfaz} restaurável`:""}</small></span><button type="button" class="btn sm pri" data-a="histfull">Ver histórico ▾</button></div>`;
  }
  const dt=t=>{const d=new Date(t*1000);return d.toLocaleDateString("pt-BR",{day:"2-digit",month:"short"})+" "+d.toLocaleTimeString("pt-BR",{hour:"2-digit",minute:"2-digit"})};
  let h=`<div class="card hist"><div class="ht2"><div class="ht-left"><span class="ht-ic">${svg("pulse")}</span><div><b>Histórico e auditoria local</b><div class="ht-sub">Registro local dos últimos ${H.dias||90} dias · desfazer por lote e auditoria exportável</div></div></div><div class="row" style="gap:8px;flex-wrap:wrap">${H.n?`<button type="button" class="btn sm" data-a="exportaudit">Exportar auditoria (.md)</button>`:""}</div></div>`;
  const bars=H.n?(()=>{const L=H.items.slice(0,12).reverse(),mx=Math.max(1,...L.map(x=>x.freed));return `<div class="tile tchart"><div class="bars" role="img" aria-label="Espaço liberado nas últimas ${L.length} limpezas">${L.map((x,i)=>`<i class="${i===L.length-1?"n":""}" title="${esc(x.nome)} (${dt(x.t)}): ${fmt(x.freed)}" style="height:${Math.max(8,Math.round(x.freed/mx*100))}%"></i>`).join("")}</div><span>últimas ${L.length} ${L.length===1?"limpeza":"limpezas"}</span></div>`})():"";
  h+=`<div class="tiles${H.n?" w4":""}"><div class="tile hi"><b>${fmt(H.total)}</b><span>liberados no total</span></div><div class="tile"><b>${fmt(H.mes)}</b><span>neste mês</span></div><div class="tile"><b>${H.n}</b><span>${H.n===1?"limpeza":"limpezas"}</span></div>${bars}</div>`;
  if(!H.n)h+=`<div class="mut small" style="margin-top:10px">Quando você limpar algo, o registro aparece aqui.</div>`;
  if(S.histOpen&&H.n)h+=`<div class="hl">${H.items.map(x=>{
    const badge=x.desfeita?`<span class="badge okb">Desfeita</span>`:x.desfazivel?`<span class="badge">${num(x.ainda_lixeira)} na lixeira</span>`:x.can_undo?`<span class="badge">Na lixeira</span>`:"";
    const undoBtn=x.desfazivel?`<button type="button" class="btn sm" data-a="histundo" data-v="${esc(x.id)}">Desfazer lote</button>`:x.can_undo?`<button type="button" class="btn sm" data-a="undobatch" data-v="${x.t}">Desfazer lote</button>`:"";
    return `<div class="hl-row"><span class="hd">${dt(x.t)}</span><span class="hn" title="${esc(x.nome)}"><span class="hn-txt">${esc(x.nome)}</span>${badge}</span>${undoBtn}<span class="hz">${fmt(x.freed)}</span></div>`;
  }).join("")}</div>`;
  return h+(H.n?`<div class="row between mt12" style="gap:10px;flex-wrap:wrap"><span class="mut small">Tudo fica salvo apenas neste computador, sem telemetria.</span><div class="row" style="gap:8px"><button type="button" class="btn sm" data-a="histfull">Recolher ▴</button><button type="button" class="btn sm ${S.histOpen?"":"pri"}" data-a="histtoggle">${S.histOpen?"Ocultar lista ▴":"Ver lista ▾"}</button></div></div>`:"")+`</div>`;
}

const waitMs=ms=>new Promise(r=>setTimeout(r,ms));
function trashReset(){
  /* esvaziou a lixeira de verdade: historico/contador do pinguim zeram junto */
  S.trashItems=[];
  const f=document.getElementById("trashfill");if(f)f.setAttribute("transform","translate(0 96)");
  document.querySelectorAll("[data-tb]").forEach(e=>e.classList.remove("show"));
  const c=document.getElementById("trashcount");if(c)c.textContent="Lixeira vazia";
  const lst=document.getElementById("trashitems");if(lst)lst.innerHTML="";
  const lv=document.getElementById("trashlevel");if(lv)lv.style.width="0%";
}
function trashSync(){
  /* reconcilia o registro da sessao com a lixeira real: se ela esta vazia
     (esvaziada/restaurada na aba ou fora do app), os itens restauraveis somem */
  const T=S.trash;
  if(!T||T.state!=="done"||T.n)return false;
  const antes=(S.trashItems||[]).length;
  S.trashItems=(S.trashItems||[]).filter(x=>!x.lix);
  return S.trashItems.length!==antes;
}
function trashUpdate(bytes,nome,lix){
  /* registro visual da sessao; o conteudo real fica na aba Lixeira (restauravel) */
  S.trashItems=S.trashItems||[];S.trashItems.push({nome:nome||"Item limpo",bytes:bytes||0,lix:!!lix});
  const tN=S.trashItems.length,tB=S.trashItems.reduce((a,x)=>a+(x.bytes||0),0);
  const show=Math.min(12,tN*3),pct=show/12*100;
  const f=document.getElementById("trashfill");if(f)f.setAttribute("transform","translate(0 "+(96-pct*.96)+")");
  document.querySelectorAll("[data-tb]").forEach((e,i)=>e.classList.toggle("show",i<show));
  const c=document.getElementById("trashcount");
  if(c)c.textContent=fmt(tB)+" limpos nesta sessão · "+tN+" "+(tN===1?"item":"itens");
  const lst=document.getElementById("trashitems");
  if(lst)lst.innerHTML=S.trashItems.map(x=>`<span>${esc(x.nome)} · ${fmt(x.bytes)}</span>`).join("");
  const lv=document.getElementById("trashlevel");if(lv)lv.style.width=pct+"%";
}
function paperCleanup(){document.querySelectorAll(".papersheet,.paperball").forEach(e=>e.remove())}
window.addEventListener("resize",()=>{paperCleanup()});
let _pengAnim=null,_pengData=null,_pengBusy=false;
async function mountPeng(){
  const box=document.getElementById("penglottie");
  if(!box||typeof lottie==="undefined")return;
  if(_pengAnim){try{_pengAnim.destroy()}catch(e){}_pengAnim=null}
  try{
    if(!_pengData)_pengData=await api("/api/tux-lottie.json");
    if(!document.body.contains(box))return;
    _pengAnim=lottie.loadAnimation({container:box,renderer:"svg",loop:false,autoplay:false,animationData:_pengData});
    /* idle calmo: parado num quadro com o Tux visivel; a acao toca ao limpar */
    _pengAnim.goToAndStop(0,true);
  }catch(e){}
}
function playPeng(){
  return new Promise(res=>{
    if(!_pengAnim){res();return}
    let done=false;const fin=()=>{if(!done){done=true;res()}};
    try{
      _pengAnim.goToAndPlay(0,true);
      _pengAnim.addEventListener("complete",fin);
      setTimeout(fin,6500);
    }catch(e){fin()}
  });
}
async function pengThrow(k,bytes,nome){
  /* So roda depois da senha/exclusao (doClean chama apos sucesso).
     O bloco vira folha, voa ate o palco e a animacao Lottie do Tux
     (pega, amassa, joga na lixeira, pulinho) toca uma vez. */
  paperCleanup();
  const tile=document.querySelector('.mtile[data-a="toggle"][data-v="'+CSS.escape(k)+'"]'),peng=document.getElementById("peng");
  const _cat=(S.cats||[]).find(c=>c.key===k),_lix=!!(_cat&&_cat.lixeira);
  let counted=false;const count=()=>{if(!counted){counted=true;trashUpdate(bytes,nome,_lix)}};
  const reduced=window.matchMedia&&matchMedia("(prefers-reduced-motion:reduce)").matches;
  if(reduced||!peng){if(tile)tile.style.visibility="hidden";count();return}
  try{
    if(tile){
      const rr=tile.getBoundingClientRect(),pr=peng.getBoundingClientRect();
      const sx=window.scrollX||0,sy=window.scrollY||0;
      const hx=pr.left+pr.width*.52,hy=pr.top+pr.height*.62;
      tile.classList.add("paper");await waitMs(320);
      if(S.view!=="home"||!document.body.contains(tile)){count();return}
      const sheet=document.createElement("div");sheet.className="papersheet";
      sheet.style.left=(rr.left+sx)+"px";sheet.style.top=(rr.top+sy)+"px";
      sheet.style.width=rr.width+"px";sheet.style.height=rr.height+"px";
      document.body.appendChild(sheet);tile.style.visibility="hidden";
      const fly=sheet.animate([
        {transform:"translate(0,0) rotate(-2deg) scale(1)",opacity:1},
        {transform:`translate(${(hx-rr.left-rr.width/2)*.55}px,${(hy-rr.top-rr.height/2)*.55-64}px) rotate(7deg) scale(.45)`,opacity:1,offset:.55},
        {transform:`translate(${hx-rr.left-rr.width/2}px,${hy-rr.top-rr.height/2}px) rotate(-4deg) scale(.22)`,opacity:0}
      ],{duration:780,easing:"cubic-bezier(.3,.8,.25,1)",fill:"forwards"});
      try{await fly.finished}catch(e){}
      sheet.remove();
      if(S.view!=="home"){count();return}
    }
    const tocando=playPeng();
    await waitMs(4700);count(); /* bolinha ja caiu na lixeira da animacao (quadro ~141 de 180) */
    await tocando;
  }finally{
    paperCleanup();count();
  }
}
async function doClean(){
  if(S.cleaning)return;
  if([...S.sel].some(k=>{const c=S.cats.find(x=>x.key===k);return c&&c.root})&&!(await pedirSenha()))return;
  const keys=[...S.sel];let total=0,foiLixeira=false;const errs=[],falhas=[];S.cleaning=true;S.last=null;S.focus=null;
  renderHome();
  for(const k of keys){S.status[k]="run";renderHome();
    /* 1) senha/autorizacao e exclusao primeiro: nenhuma animacao antes disso */
    let r=null;const nome=(S.cats.find(c=>c.key===k)||{}).nome||k,antes=selSize(k);
    try{const only=onlyOf(k);r=await post("/api/clean",only?{key:k,only}:{key:k})}catch(e){r={ok:false,error:String(e)}}
    if(r&&r.ok){total+=r.freed||0;if(r.lixeira)foiLixeira=true;S.status[k]="ok";
    }else{S.status[k]="err:"+((r&&r.error)||"erro");falhas.push(k);
      errs.push(nome+": "+((r&&r.error)||"erro"));
      /* senha cancelada: para aqui, sem animacao e sem pedir senha de novo pros outros */
      if(/autoriza|senha|cancelad/i.test((r&&r.error)||"")){keys.slice(keys.indexOf(k)+1).forEach(x=>falhas.push(x));break}
    }
  }
  S.cleaning=false;S.sel=new Set(falhas);S.subex={};S.last={freed:total,errs,t:Date.now(),note:foiLixeira?"foi para a lixeira — dá para restaurar na aba Lixeira; o espaço libera de vez ao esvaziar":""};clearTimeout(S.lt);S.lt=setTimeout(()=>{S.last=null;if(S.view==="home")renderHome()},10400);keys.filter(k=>!falhas.includes(k)).forEach(k=>{S.sizes[k]=undefined;S.det[k]=undefined});renderHome();
  S.prev={};loadHist();loadTrash();await refreshDisks();await loadSizes(keys.filter(k=>!falhas.includes(k)));
}
document.addEventListener("click",async ev=>{
  const _outHdMenu=S.hd&&S.hd.moreOpen&&!ev.target.closest(".hd-more-wrap");
  const el=ev.target.closest("[data-a]");if(!el){if(_outHdMenu){S.hd.moreOpen=false;if(S.view==="hd")renderHd()}return}if(_outHdMenu&&el.dataset.a!=="hdmore")S.hd.moreOpen=false;if(el.classList.contains("modalbg")&&ev.target!==el)return;
  const a=el.dataset.a,v=el.dataset.v;
  if(el.tagName==="BUTTON"&&el.disabled)return;
  if(a==="view"){S.focus=null;S.view=v;render();if(v==="home"){loadHist();loadTrash()}if(v==="apps"){if(!S.apps)loadApps();loadUse()}if(v==="scan")scanPoll();if(v==="hd")hdInit();if(v==="trash")loadTrash();if(v==="phone")phoneInit()}
  else if(a==="phrefresh"){S.phone.msg="";S.phone.overview=null;S.phone.apps=null;await phoneInit()}
  else if(a==="phtutorial"){phoneTutorialModal()}
  else if(a==="phsel"){S.phone.serial=v;S.phone.overview=null;S.phone.apps=null;S.phone.trash=null;S.phone.scanSel.clear();S.phone.trashSel.clear();phoneInit()}
  else if(a==="phtab"){S.phone.tab=v;S.phone.msg="";renderPhone();if(v==="overview"&&!S.phone.overview)phoneLoadOverview();if(v==="apps"&&!S.phone.apps)phoneLoadApps();if(v==="trash")phoneLoadTrash();if(v==="scan")phoneScanPoll()}
  else if(a==="phconnect"){const ip=(document.getElementById("phwifi")||{}).value||S.phone.wifiAddr;S.phone.wifiAddr=ip;S.phone.busy=true;S.phone.msg="Conectando...";S.phone.msgOk=true;renderPhone();const r=await post("/api/phone/connect",{addr:ip});S.phone.busy=false;S.phone.msgOk=!!r.ok;S.phone.msg=r.ok?(r.message||"Conectado!"):(r.error||"Não foi possível conectar.");await phoneInit()}
  else if(a==="phmdns"){S.phone.wifiAddr=v;S.phone.busy=true;S.phone.msg="Conectando a "+v+"...";S.phone.msgOk=true;renderPhone();const r=await post("/api/phone/connect",{addr:v});S.phone.busy=false;S.phone.msgOk=!!r.ok;S.phone.msg=r.ok?(r.message||"Conectado!"):(r.error||"Não foi possível conectar.");await phoneInit()}
  else if(a==="cfgpresetpkg"){S.cfgShowPkg=!S.cfgShowPkg;if(S.cfgShowPkg&&!S.cfgPresets){api("/api/config/presets").then(r=>{S.cfgPresets=r;if(S.view==="settings")renderSettings()}).catch(()=>{})}renderSettings()}
  else if(a==="cfgpresetdir"){S.cfgShowDir=!S.cfgShowDir;if(S.cfgShowDir&&!S.cfgPresets){api("/api/config/presets").then(r=>{S.cfgPresets=r;if(S.view==="settings")renderSettings()}).catch(()=>{})}renderSettings()}
  else if(a==="togglepresetpkg"){const pe=document.getElementById("protcfg");if(pe){const cur=pe.value.split(/[\n,]+/).map(s=>s.trim()).filter(Boolean);const nxt=cur.includes(v)?cur.filter(x=>x!==v):cur.concat([v]);pe.value=nxt.join("\n");S.cfg.protegidos_extra=nxt;pe.dispatchEvent(new Event("input",{bubbles:true}));el.classList.toggle("on",nxt.includes(v))}}
  else if(a==="togglepresetdir"){const ex=document.getElementById("exclcfg");if(ex){const cur=ex.value.split(/\n+/).map(s=>s.trim()).filter(Boolean);const nxt=cur.includes(v)?cur.filter(x=>x!==v):cur.concat([v]);ex.value=nxt.join("\n");S.cfg.exclusoes=nxt;ex.dispatchEvent(new Event("input",{bubbles:true}));el.classList.toggle("on",nxt.includes(v))}}
  else if(a==="simbar"){if(!S.sel.size)return;S.cmKeys=[...S.sel];S.cmOpen=new Set();S.prev={};S.cmSim=null;runSimClean()}
  else if(a==="exportprev"){exportPreviewReport()}
  else if(a==="openexpdir"){post("/api/open-export-dir",{})}
  else if(a==="refreshhome"){if(S.cleaning)return;await post("/api/refresh-sizes",{});S.sizes={};S.det={};renderHome();await refreshDisks();await loadTrash();await loadHist();await loadSizes(S.cats.map(x=>x.key).concat(S.folders.map(x=>x.key)));if(S.focus)loadDet(S.focus);announce("Tamanhos atualizados.")}
  else if(a==="exportaudit"){try{const r=await api("/api/audit");if(r&&r.markdown)await dlText("auditoria-linux-clean-space.md",r.markdown);announce("Log de auditoria exportado.")}catch(e){}}
  else if(a==="undobatch"){modal(`<h4>Desfazendo lote...</h4><div class="mut"><span class="spin"></span> Restaurando itens da lixeira.</div>`);let r;try{r=await post("/api/history/undo",{t:+v})}catch(e){r={ok:false,error:String(e)}}if(r.ok){modal(`<h4 class="ok">✓ Lote restaurado${r.dry?" (simulação)":""}</h4><div class="mut">${r.restored||0} item(ns) devolvido(s) às pastas originais.</div>${(r.errors||[]).length?`<div class="err small mt8">${r.errors.slice(0,5).map(esc).join("<br>")}</div>`:""}<div class="btns" style="margin-top:14px"><button class="btn pri" data-a="closemodal">Fechar</button></div>`);S.cats.forEach(c=>{S.sizes[c.key]=undefined;S.det[c.key]=undefined});await loadTrash();await loadHist();await refreshDisks();await loadSizes(S.cats.map(x=>x.key));if(S.view==="home")renderHome()}else{modal(`<h4 class="err">Não foi possível desfazer</h4><div class="mut">${esc(r.error||"erro")}</div><div class="btns" style="margin-top:14px"><button class="btn pri" data-a="closemodal">Fechar</button></div>`)}}
  else if(a==="togglebgscan"){S.cfg.analise_segundo_plano=!(S.cfg.analise_segundo_plano!==false);saveCfg();renderSettings()}
  else if(a==="togglebgnotif"){S.cfg.notificacoes=!(S.cfg.notificacoes!==false);saveCfg();renderSettings()}
  else if(a==="toggleautostart"){S.cfg.iniciar_com_sistema=!S.cfg.iniciar_com_sistema;saveCfg();renderSettings()}
  else if(a==="bgscannow"){S.bgMsg="Analisando...";if(S.view==="settings")renderSettings();const r=await post("/api/bg/scan-now",{});S.bg={recs:r.recs||[],last_run:r.last_run||0};S.bgMsg=(r.recs&&r.recs.length)?`${r.recs.length} recomendação(ões) encontrada(s).`:"Tudo em ordem — nenhuma recomendação agora.";if(S.view==="settings")renderSettings();if(S.view==="home")renderHome()}
  else if(a==="bgdismiss"){await post("/api/bg/dismiss",{});S.bg.recs=[];renderHome()}
  else if(a==="bgreview"){const dest=v||"home";if(dest==="home"&&S.view==="home"){const b=document.querySelector(".bub");if(b)b.scrollIntoView({behavior:"smooth",block:"start"})}else{S.view=dest;render();if(S.view==="apps"&&!S.apps)loadApps();if(S.view==="hd")hdInit()}}
  else if(a==="showwelcome"){welcomeModal()}
  else if(a==="closewelcome"){modal("");if(!S.cfg.boas_vindas_visto){S.cfg.boas_vindas_visto=true;post("/api/config",{boas_vindas_visto:true}).catch(()=>{})}}
  else if(a==="phpair"){const pa=(document.getElementById("phpairaddr")||{}).value||S.phone.pairAddr,pc=(document.getElementById("phpaircode")||{}).value||S.phone.pairCode;S.phone.pairAddr=pa;S.phone.pairCode=pc;S.phone.busy=true;S.phone.msg="Pareando...";S.phone.msgOk=true;renderPhone();const r=await post("/api/phone/pair",{addr:pa,code:pc});S.phone.busy=false;S.phone.msgOk=!!r.ok;S.phone.msg=r.ok?(r.message||"Pareado! Agora informe o IP:porta principal e clique em Conectar Wi-Fi."):(r.error||"Falha no pareamento.");renderPhone()}
  else if(a==="phdisconnect"){const r=await post("/api/phone/disconnect",{serial:S.phone.serial});S.phone.msgOk=!!r.ok;S.phone.msg=r.ok?"Wi-Fi desconectado.":"Não foi possível desconectar.";S.phone.overview=null;S.phone.apps=null;S.phone.trash=null;await phonePollDevices(false)}
  else if(a==="phthumbs"){const sz=(S.phone.overview&&S.phone.overview.thumbs_bytes)||0;modal(`<h4>Limpar miniaturas da galeria?</h4><div class="mut">Isto remove <b>${fmt(sz)}</b> de miniaturas recriáveis em <code>DCIM/.thumbnails</code> e <code>Pictures/.thumbnails</code>. Suas fotos e vídeos originais não serão tocados.</div><div class="btns" style="margin-top:14px"><button class="btn" data-a="closemodal">Cancelar</button><button class="btn pri" data-a="phconfirmthumbs">Limpar miniaturas</button></div>`)}
  else if(a==="phconfirmthumbs"){modal("");const r=await post("/api/phone/thumbs/clean",{serial:S.phone.serial});S.phone.msgOk=!!r.ok;S.phone.msg=r.ok?(r.dry?`Simulação: liberaria ${fmt(r.freed||0)}.`:`Miniaturas limpas · ${fmt(r.freed||0)} liberados.`):(r.error||"Erro ao limpar.");phoneLoadOverview()}
  else if(a==="phappf"){S.phone.appFilter=v;renderPhone()}
  else if(a==="phuninst"){const nm=el.dataset.n||v;modal(`<h4>Desinstalar aplicativo do celular?</h4><div class="mut">Deseja desinstalar <b>${esc(nm)}</b> (<code>${esc(v)}</code>) do celular? Esta ação não pode ser desfeita pelo app.</div><div class="btns" style="margin-top:14px"><button class="btn" data-a="closemodal">Cancelar</button><button class="btn danger" data-a="phconfirmuninst" data-v="${esc(v)}">Desinstalar</button></div>`)}
  else if(a==="phconfirmuninst"){modal("");const r=await post("/api/phone/apps/uninstall",{serial:S.phone.serial,package:v});S.phone.msgOk=!!r.ok;S.phone.msg=r.ok?(r.dry?`Simulação: ${v} não foi desinstalado.`:`Aplicativo ${v} desinstalado.`):(r.error||"Erro ao desinstalar.");phoneLoadApps()}
  else if(a==="phscanstart"){const cb=document.getElementById("phscandups");if(cb)S.phone.scanDups=!!cb.checked;S.phone.scanSel.clear();S.phone.scanSz={};S.phone.scanRes=null;const r=await post("/api/phone/scan/start",{serial:S.phone.serial,dups:S.phone.scanDups});if(!r.ok){S.phone.msgOk=false;S.phone.msg=r.error||"Erro ao iniciar."}phoneScanPoll();renderPhone()}
  else if(a==="phscancancel"){await post("/api/phone/scan/cancel",{});phoneScanPoll()}
  else if(a==="phscantab"){S.phone.scanTab=v;renderPhone()}
  else if(a==="phscanpick"){if(S.phone.scanSel.has(v))S.phone.scanSel.delete(v);else{S.phone.scanSel.add(v);S.phone.scanSz[v]=+el.dataset.s||0}renderPhone()}
  else if(a==="phscanclear"){S.phone.scanSel.clear();renderPhone()}
  else if(a==="phdupold"){phoneDupSelect(true)}
  else if(a==="phdupnew"){phoneDupSelect(false)}
  else if(a==="phjunkall"){const lj=(S.phone.scanRes&&S.phone.scanRes.lixo)||[];const on=lj.length>0&&lj.every(x=>S.phone.scanSel.has(x.path));lj.forEach(x=>{if(on)S.phone.scanSel.delete(x.path);else{S.phone.scanSel.add(x.path);S.phone.scanSz[x.path]=x.size}});renderPhone()}
  else if(a==="phmovetrash"){const n=S.phone.scanSel.size;const tot=[...S.phone.scanSel].reduce((a,p)=>a+(S.phone.scanSz[p]||0),0);modal(`<h4>Mover para a lixeira do celular?</h4><div class="mut"><b>${n}</b> arquivo(s) (${fmt(tot)}) serão movidos para a lixeira restaurável do celular. Você poderá restaurá-los depois na aba <b>Lixeira do celular</b>.</div><div class="btns" style="margin-top:14px"><button class="btn" data-a="closemodal">Cancelar</button><button class="btn pri" data-a="phconfirmmove">Mover para lixeira</button></div>`)}
  else if(a==="phconfirmmove"){modal("");const paths=[...S.phone.scanSel];const r=await post("/api/phone/trash/move",{serial:S.phone.serial,paths});S.phone.msgOk=!!r.ok;S.phone.msg=r.ok?(r.dry?`Simulação: ${r.moved} arquivo(s) iriam para a lixeira.`:`${r.moved} arquivo(s) movidos para a lixeira do celular.`):(r.error||"Erro ao mover.");S.phone.scanSel.clear();phoneLoadTrash();phoneLoadOverview();renderPhone()}
  else if(a==="phtrashpick"){if(S.phone.trashSel.has(v))S.phone.trashSel.delete(v);else S.phone.trashSel.add(v);renderPhone()}
  else if(a==="phtrashall"){const its=(S.phone.trash&&S.phone.trash.items)||[];const on=its.length>0&&its.every(i=>S.phone.trashSel.has(i.id));its.forEach(i=>{if(on)S.phone.trashSel.delete(i.id);else S.phone.trashSel.add(i.id)});renderPhone()}
  else if(a==="phtrashrestore"){const ids=[...S.phone.trashSel];modal(`<h4>Restaurar itens da lixeira?</h4><div class="mut"><b>${ids.length}</b> item(ns) serão devolvidos às pastas originais no celular.</div><div class="btns" style="margin-top:14px"><button class="btn" data-a="closemodal">Cancelar</button><button class="btn pri" data-a="phconfirmrestore">Restaurar</button></div>`)}
  else if(a==="phconfirmrestore"){modal("");const r=await post("/api/phone/trash/restore",{serial:S.phone.serial,ids:[...S.phone.trashSel]});S.phone.msgOk=!!r.ok;S.phone.msg=r.ok?(r.dry?`Simulação: ${r.restored} item(ns) seriam restaurados.`:`${r.restored} item(ns) restaurados.`):(r.error||"Erro ao restaurar.");S.phone.trashSel.clear();phoneLoadTrash()}
  else if(a==="phtrashemptysel"){const ids=[...S.phone.trashSel];modal(`<h4>Apagar selecionados de vez?</h4><div class="mut"><b>${ids.length}</b> item(ns) da lixeira do celular serão apagados permanentemente, sem volta.</div><div class="btns" style="margin-top:14px"><button class="btn" data-a="closemodal">Cancelar</button><button class="btn danger" data-a="phconfirmemptysel">Esvaziar selecionados</button></div>`)}
  else if(a==="phconfirmemptysel"){modal("");const r=await post("/api/phone/trash/empty",{serial:S.phone.serial,ids:[...S.phone.trashSel]});S.phone.msgOk=!!r.ok;S.phone.msg=r.ok?(r.dry?`Simulação: liberaria ${fmt(r.freed||0)}.`:`Esvaziado · ${fmt(r.freed||0)} liberados.`):(r.error||"Erro ao esvaziar.");S.phone.trashSel.clear();phoneLoadTrash()}
  else if(a==="phtrashemptyall"){const tr=S.phone.trash||{count:0,total:0};modal(`<h4>Esvaziar toda a lixeira do celular?</h4><div class="mut">Todos os <b>${tr.count||0}</b> item(ns) (${fmt(tr.total||0)}) serão apagados permanentemente, sem volta.</div><div class="btns" style="margin-top:14px"><button class="btn" data-a="closemodal">Cancelar</button><button class="btn danger" data-a="phconfirmemptyall">Esvaziar tudo</button></div>`)}
  else if(a==="phconfirmemptyall"){modal("");const r=await post("/api/phone/trash/empty",{serial:S.phone.serial});S.phone.msgOk=!!r.ok;S.phone.msg=r.ok?(r.dry?`Simulação: liberaria ${fmt(r.freed||0)}.`:`Lixeira do celular esvaziada · ${fmt(r.freed||0)} liberados.`):(r.error||"Erro ao esvaziar.");S.phone.trashSel.clear();phoneLoadTrash()}
  else if(a==="hdsel"){S.hd.dev=v;S.hd.follow=false;S.hd.err="";S.hd.savedMode="";S.hd.smartHist=null;S.hd.smartMsg="";S.hd.moreOpen=false;S.hd.st={state:"idle"};renderHd();hdPoll();hdLoadHealth(v,false);smartHist(true)}
  else if(a==="hddetails"){S.hd.showDetails=!S.hd.showDetails;renderHd()}
  else if(a==="hdmore"){S.hd.moreOpen=!S.hd.moreOpen;renderHd()}
  else if(a==="hdsurfmode"){S.hd.surfMode=v;renderHd()}
  else if(a==="hdchecksmart"){S.hd.moreOpen=false;hdCheckSmart()}
  else if(a==="hdclearcache"){const d=(S.hd.disks||[]).find(x=>x.dev===S.hd.dev);modal(`<h4>Apagar cache de verificações?</h4><div class="mut">Isto apaga os resultados salvos de verificação para <b>${esc(d?d.nome:S.hd.dev)}</b>. Nenhum arquivo pessoal é afetado.</div><div class="btns"><button class="btn" data-a="closemodal">Cancelar</button><button class="btn danger" data-a="confirmhdclear">Apagar cache</button></div>`)}
  else if(a==="confirmhdclear"){modal("");const r=await post("/api/hd/clear-cache",{dev:S.hd.dev||""});S.hd.savedMode="";S.hd.st={state:"idle"};if(r.ok){try{const _hr=await api("/api/hd/disks");S.hd.disks=_hr.disks}catch(e){}announce("Cache de verificações apagado.")}await hdPoll();renderHd()}
  else if(a==="hdstart"){hdStart(v)}
  else if(a==="hdcancel"){hdCancel()}
  else if(a==="hdshow"){S.hd.savedMode=v||"";renderHd();const mm=$("#main");if(mm)mm.scrollTop=0}
  else if(a==="smartquick"){smartRun("rapido")}
  
  else if(a==="smartread"){S.hd.moreOpen=false;smartRead()}
  else if(a==="smarthist"){S.hd.moreOpen=false;S.hd.smartMsg="";smartHist(false)}
  else if(a==="hdiso"){isoOpen()}
  else if(a==="isosel"){S.iso.sel=v;S.iso.ack=false;S.iso.backup=false;S.iso.typed="";isoModal()}
  else if(a==="isobackup"){S.iso.backup=!S.iso.backup;isoModal()}
  else if(a==="isoack"){S.iso.ack=!S.iso.ack;isoModal()}
  else if(a==="isogo"){isoGo()}
  else if(a==="isocancel"){await post("/api/hd/iso/cancel")}
  else if(a==="disk"){S.disk=v;S.sel.clear();S.last=null;renderHome()}
  else if(a==="grp"){S.col.has(v)?S.col.delete(v):S.col.add(v);renderHome()}
  else if(a==="grpsel"){if(!S.cleaning){const L=catsD().filter(c=>(c.risco||"seguro")===v),todos=L.every(c=>S.sel.has(c.key));L.forEach(c=>{delete S.subex[c.key];todos?S.sel.delete(c.key):S.sel.add(c.key)});renderHome()}}
  else if(a==="scandisk"){S.scope="disk:"+S.disk;S.view="scan";render();scanPoll()}
  else if(a==="toggle"){if(S.cleaning)return;S.pop=v;delete S.subex[v];S.sel.has(v)?S.sel.delete(v):S.sel.add(v);renderHome();loadDet(v)}
  else if(a==="closefocus"){S.focus=null;renderHome()}
  else if(a==="vmode"){S.vlist=v==="l";renderHome()}
  else if(a==="sizetab"){S.sizeTab=v;renderHome()}
  else if(a==="histfull"){S.histFull=!S.histFull;renderHome()}
  else if(a==="focus"){S.focus=v;firstOpen(v);renderHome();loadDet(v)}
  else if(a==="unmark"){if(!S.cleaning){S.sel.delete(v);delete S.subex[v];renderHome()}}
  else if(a==="subtoggle"){if(S.cleaning)return;const k=el.dataset.k,ids=(S.det[k]||[]).filter(x=>x.id).map(x=>x.id),ex=(S.subex[k]=S.subex[k]||new Set());
    if(!S.sel.has(k)){S.sel.add(k);ex.clear();ids.forEach(i=>{if(i!==v)ex.add(i)})}
    else if(ex.has(v))ex.delete(v);
    else{ex.add(v);if(ex.size>=ids.length){S.sel.delete(k);ex.clear()}}
    renderHome()}
  else if(a==="toggleall"){const C=catsD().filter(c=>(c.risco||"seguro")==="seguro");S.subex={};const allSafe=C.length>0&&C.every(c=>S.sel.has(c.key));S.sel.clear();if(!allSafe)C.forEach(c=>S.sel.add(c.key));renderHome()}
  else if(a==="details"){if(S.open.has(v)){S.open.delete(v);renderHome()}else{S.open.add(v);renderHome();if(!S.det[v]){const r=await api("/api/details?key="+encodeURIComponent(v));S.det[v]=r.items||[];renderHome()}}}
  else if(a==="openfolder"){post("/api/open",{key:v})}
  else if(a==="quick"){S.subex={};S.sel=new Set(catsD().filter(c=>(c.risco||"seguro")==="seguro"&&S.sizes[c.key]).map(c=>c.key));renderHome();const b=document.querySelector('[data-a="clean"]');if(b&&!b.disabled)b.click()}
  else if(a==="clean"){S.cmKeys=[...S.sel];S.cmOpen=new Set();S.prev={};S.cmSim=null;S.cmPerfilAck=false;
    const auto=S.cmKeys.map(k=>S.cats.find(c=>c.key===k)).filter(c=>c&&(c.risco==="confira"||c.root));
    auto.forEach(c=>S.cmOpen.add(c.key));cleanModal();
    auto.forEach(async c=>{let r;try{r=await api("/api/preview?key="+encodeURIComponent(c.key)+onlyQ(c.key))}catch(e){r={items:[],error:"Não foi possível listar."}}S.prev[c.key]=r;cleanModal()})}
  else if(a==="prevtoggle"){const O=S.cmOpen=S.cmOpen||new Set();S.prev=S.prev||{};
    if(O.has(v)){O.delete(v);cleanModal()}
    else{O.add(v);cleanModal();if(!S.prev[v]){let r;try{r=await api("/api/preview?key="+encodeURIComponent(v)+onlyQ(v))}catch(e){r={items:[],error:"Não foi possível listar."}}S.prev[v]=r;cleanModal()}}}
  else if(a==="histtoggle"){S.histOpen=!S.histOpen;renderHome()}
  else if(a==="histundo"){S.histUndoId=v;modal(`<h4>Restaurar os itens desta limpeza?</h4><div class="mut">Eles voltam da lixeira para o lugar original. Se já existir algo no lugar, esse item fica na lixeira.</div><div class="btns"><button class="btn" data-a="closemodal">Cancelar</button><button class="btn pri" data-a="confirmhistundo">Desfazer esta limpeza</button></div>`)}
  else if(a==="confirmhistundo"){modal(`<h4>Desfazendo...</h4><div class="mut"><span class="spin"></span> Aguarde.</div>`);let r;try{r=await post("/api/history/undo",{id:S.histUndoId})}catch(e){r={ok:false,error:String(e)}}if(r.ok){modal(`<h4 class="ok">✓ Itens restaurados: ${num(r.restaurados||0)}${S.dry?" (simulação)":""}</h4>${(r.falhas||[]).length?`<div class="err small">${r.falhas.slice(0,5).map(esc).join("<br>")}</div>`:""}<div class="btns" style="margin-top:14px"><button class="btn pri" data-a="closemodal">Fechar</button></div>`);S.cats.forEach(c=>{S.sizes[c.key]=undefined;S.det[c.key]=undefined});await loadHist();await loadTrash();await refreshDisks();await loadSizes(S.cats.map(x=>x.key));if(S.view==="home")renderHome()}else modal(`<h4 class="err">Não foi possível desfazer</h4><div class="err" style="word-break:break-word">${esc(r.error||"erro")}</div><div class="btns" style="margin-top:14px"><button class="btn" data-a="closemodal">Fechar</button></div>`)}
  else if(a==="vlist"){S.vlist=!S.vlist;renderHome()}
  else if(a==="picksafe"){if(!S.cleaning){S.subex={};S.sel=new Set(catsD().filter(c=>(c.risco||"seguro")==="seguro"&&S.sizes[c.key]>0).map(c=>c.key));renderHome()}}
  else if(a==="clearsel"){if(!S.cleaning){S.sel.clear();S.subex={};renderHome()}}
  else if(a==="bgrp"){if(!S.cleaning){const L=catsD().filter(c=>(c.risco||"seguro")===v&&S.sizes[c.key]>0),todos=L.length>0&&L.every(c=>S.sel.has(c.key));L.forEach(c=>{delete S.subex[c.key];todos?S.sel.delete(c.key):S.sel.add(c.key)});renderHome()}}
  else if(a==="simclean"){runSimClean()}
  else if(a==="cmperfilack"){S.cmPerfilAck=!S.cmPerfilAck;cleanModal()}
  else if(a==="confirmclean"){S.cmKeys=null;S.cmSim=null;S.cmPerfilAck=false;modal("");doClean()}
  else if(a==="trashreload"){loadTrash()}
  else if(a==="tempty"){emptyTrashModal()}
  else if(a==="temptysel"){if(S.trashSel.size)emptyTrashModal([...S.trashSel])}
  else if(a==="confirmempty"){runEmptyTrash()}
  else if(a==="confirmemptysel"){runEmptyTrash([...S.trashSel])}
  else if(a==="trestore"){restoreTrash(v)}
  else if(a==="trestoresel"){restoreTrashSelected()}
  else if(a==="tpick"){if(S.trashSel.has(v))S.trashSel.delete(v);else S.trashSel.add(v);renderTrash()}
  else if(a==="topen"){if(S.trashOpen.has(v))S.trashOpen.delete(v);else S.trashOpen.add(v);renderTrash()}
  else if(a==="tall"){const L=trashFiltered(),on=L.length>0&&L.every(it=>S.trashSel.has(it.id));L.forEach(it=>{if(on)S.trashSel.delete(it.id);else S.trashSel.add(it.id)});renderTrash()}
  else if(a==="tclear"){S.trashSel.clear();renderTrash()}
  else if(a==="seginfo"){S.segOpen=S.segOpen===v?"":v;renderHome()}
  else if(a==="segflatpak"){S.view="apps";S.tab="flatpak";render();if(!S.apps)loadApps();loadUse()}
  else if(a==="senhacontinue"){senhaResponde(true)}
  else if(a==="senhacancel"){senhaResponde(false)}
  else if(a==="closemodal"){if(_senhaResolve){senhaResponde(false);return}if((S.un&&S.un.state==="running")||(S.tr&&S.tr.state==="running")||(S.bk&&S.bk.state==="running")||isoBusy())return;S.un=null;S.tr=null;S.bk=null;S.iso=null;S.cmKeys=null;S.cmSim=null;modal("")}
  else if(a==="modalbottom"){const cur=document.querySelector("#modal .modal");if(cur)cur.scrollTo({top:cur.scrollHeight,behavior:"smooth"})}
  else if(a==="apptab"){S.tab=v;S.appsLimit=100;S.orfOnly=false;S.opcOnly=false;renderApps()}
  else if(a==="setmodo"){S.modo=v==="avancado"?"avancado":"simples";if(S.view==="scan")renderScan();else if(S.view==="apps")renderApps()}
  else if(a==="togglefilters"){S.filtersOpen=!S.filtersOpen;renderApps()}
  else if(a==="appexpand"){S.appOpen=S.appOpen||new Set();S.appOpen.has(v)?S.appOpen.delete(v):S.appOpen.add(v);renderApps()}
  else if(a==="toggletipos"){S.showTipos=!S.showTipos;renderScan()}
  else if(a==="topfolder"){S.rtab="tree";S.tpath=[v];renderScan()}
  else if(a==="uf"){S.uf=v;S.appsLimit=100;renderApps()}
  else if(a==="sf"){S.sf=v;S.appsLimit=100;renderApps()}
  else if(a==="appcopypath"){const r=S.rows[+v];if(r&&r.path){await copy(r.path);announce("Caminho copiado")}}
  else if(a==="appopen"){const r=S.rows[+v];if(!r)return;const res=await post("/api/app-open",{kind:r.kind,id:r.id,inst:r.inst||""});if(res&&res.ok)announce(res.dry?"Modo simulação: nada foi aberto.":`Abrindo ${r.title}…`);else alert("Não foi possível abrir o programa: "+((res&&res.error)||"erro"))}
  else if(a==="gdf"){S.gdf=v;S.appsLimit=100;renderApps()}
  else if(a==="gdfselunused"){S.appSel=S.appSel||new Map();const unused=(S.apps&&S.apps.game_runners||[]).filter(g=>!g.protected&&(!(g.used_by&&g.used_by.length)||g.incomplete));const allOn=unused.length>0&&unused.every(g=>S.appSel.has("gamerunner:"+g.id));unused.forEach(g=>{const k="gamerunner:"+g.id;if(allOn)S.appSel.delete(k);else S.appSel.set(k,{kind:"gamerunner",id:g.id,title:g.name,size:g.size,source:g.source})});renderApps()}
  else if(a==="apppick"){const r=S.rows[+v];if(!r||r.lock)return;S.appSel=S.appSel||new Map();const k=r.kind+":"+r.id;if(S.appSel.has(k))S.appSel.delete(k);else S.appSel.set(k,{kind:r.kind,id:r.id,title:r.title,size:r.size,inst:r.inst||"",source:r.source||r.badge||r.kind});renderApps()}
  else if(a==="appclear"){if(S.appSel)S.appSel.clear();renderApps()}
  else if(a==="appbulk"){S.bulkRemData=false;bulkUninstallModal()}
  else if(a==="appbulkdata"){S.bulkRemData=!S.bulkRemData;bulkUninstallModal()}
  else if(a==="confirmappbulk"){runBulkUninstall()}
  else if(a==="dupmore"){S.dupOpen=S.dupOpen||new Set();const gi=+v;if(S.dupOpen.has(gi))S.dupOpen.delete(gi);else S.dupOpen.add(gi);renderScan()}
  else if(a==="appopenfolder"){const r=S.rows[+v];if(!r)return;const res=await post("/api/manual/open-folder",{id:r.id,kind:r.kind});if(res&&!res.ok)alert("Não foi possível abrir a pasta: "+(res.error||"erro"))}
  else if(a==="openprot"){protectedModal()}
  else if(a==="unprotexcl"){const excl=(S.cfg.exclusoes||[]).filter(x=>x!==v);const r=await post("/api/config",{exclusoes:excl});if(r&&!r.error){S.cfg=r;S.cats.forEach(c=>{S.sizes[c.key]=undefined;S.det[c.key]=undefined});protectedModal();if(S.view==="home"){renderHome();loadSizes(S.cats.map(x=>x.key))}else if(S.view==="settings")renderSettings()}}
  else if(a==="unprotapp"){const i=v.indexOf(":");const kind=i>0?v.slice(0,i):"pacman",id=i>0?v.slice(i+1):v;const r=await post("/api/app-protect",{kind,id,protect:false});if(r&&r.ok){S.cfg.apps_protegidos=r.apps_protegidos||[];S.cfg.protegidos_extra=r.protegidos_extra||[];S.cats.forEach(c=>{S.sizes[c.key]=undefined;S.det[c.key]=undefined});protectedModal();if(S.view==="home"){renderHome();loadSizes(S.cats.map(x=>x.key))}else if(S.view==="settings")renderSettings();else if(S.view==="apps")loadApps(true)}}
  else if(a==="unprotpkg"){const pkgs=(S.cfg.protegidos_extra||[]).filter(x=>x!==v);const apps=(S.cfg.apps_protegidos||[]).filter(x=>x!=="pacman:"+v);const r=await post("/api/config",{protegidos_extra:pkgs,apps_protegidos:apps});if(r&&!r.error){S.cfg=r;protectedModal();if(S.view==="home")renderHome();else if(S.view==="settings")renderSettings();else if(S.view==="apps")loadApps(true)}}
  else if(a==="appprotect"){const r=S.rows[+v];if(!r)return;const res=await post("/api/app-protect",{kind:r.kind,id:r.id,protect:r.protectWhy!=="voce"});if(res&&res.ok){S.cfg.apps_protegidos=res.apps_protegidos||S.cfg.apps_protegidos;S.cfg.protegidos_extra=res.protegidos_extra||S.cfg.protegidos_extra;announce(r.protectWhy==="voce"?"Proteção removida":"Aplicativo protegido");await loadApps(true)}else alert((res&&res.error)||"Não foi possível proteger")}
  else if(a==="protectitem"){const k=el.dataset.k,item=(S.det[k]||[]).find(x=>x.id===v);const kind=k==="flatpakcache"?"flatpak":"cache";const res=await post("/api/app-protect",{kind,id:v,protect:!(item&&item.protegido)});if(res&&res.ok){if(res.exclusoes)S.cfg.exclusoes=res.exclusoes;if(res.apps_protegidos)S.cfg.apps_protegidos=res.apps_protegidos;if(res.protegidos_extra)S.cfg.protegidos_extra=res.protegidos_extra;announce(item&&item.protegido?"Proteção removida":"Item protegido");S.det[k]=undefined;S.sizes[k]=undefined;loadSizes([k]);await loadDet(k);renderHome()}else alert((res&&res.error)||"Não foi possível proteger")}
  else if(a==="fk"){S.fk=v;S.appsLimit=100;renderApps()}
  else if(a==="appsmore"){S.appsLimit=(S.appsLimit||100)+100;renderApps()}
  else if(a==="clearfilters"){S.q="";S.uf="all";S.sf="all";S.fk="all";S.appsLimit=100;S.orfOnly=false;S.opcOnly=false;renderApps()}
  else if(a==="appsrefresh"){S.apps=null;S.appsLimit=100;S.use={state:"loading",data:{}};renderApps();announce("Atualizando aplicativos e uso...");await loadApps(true);loadUse(true)}
  else if(a==="uninstall"){const r=S.rows[+v];if(!r||r.lock)return;startUninstall(r)}
  else if(a==="unextra"){const u=S.un,i=u&&u.items&&u.items[+v];if(!i||!i.opcional)return;const x=new Set(u.extras||[]);x.has(i.path)?x.delete(i.path):x.add(i.path);u.extras=[...x];unModal()}
  else if(a==="unchoice"){if(S.un&&S.un.state==="ready"){S.un.choice=v==="so"?"so":"com";unModal()}}
  else if(a==="unremdata"){if(S.un&&S.un.state==="ready"){S.un.removeData=!S.un.removeData;unModal()}}
  else if(a==="confirmuninstall"){runUninstall()}
  else if(a==="unclose"){closeManual(false)}
  else if(a==="unforceclose"){closeManual(true)}
  else if(a==="orphans"){startUninstall({title:"dependências inúteis",kind:"orfaos",id:"orfaos",size:0,sub:""})}
  else if(a==="orfview"){S.appsLimit=100;if(S.orfOnly)S.orfOnly=false;else{S.orfOnly=true;S.opcOnly=false;S.tab="deps";S.q="";S.uf="all"}renderApps()}
  else if(a==="opcionais"){startUninstall({title:"pacotes opcionais sem uso",kind:"opcionais",id:"opcionais",size:0,sub:""})}
  else if(a==="opcview"){S.appsLimit=100;if(S.opcOnly)S.opcOnly=false;else{S.opcOnly=true;S.orfOnly=false;S.tab="deps";S.q="";S.uf="all"}renderApps()}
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
  
  
  
  
  else if(a==="sidetoggle"){toggleSide()}
  else if(a==="langset"){applyLang(v);saveCfg();render();announce(v==="en"?"Language: English":v==="es"?"Idioma: Español":"Idioma: Português")}
  else if(a==="savecfg"){saveCfg()}
  else if(a==="cfgundo"){const b=S._cfgBase||{};const d=document.getElementById("dayscfg"),pe=document.getElementById("protcfg"),ex=document.getElementById("exclcfg");if(d&&b.days!=null){d.value=b.days;d.dispatchEvent(new Event("change",{bubbles:true}))}if(pe&&b.prot!=null){pe.value=b.prot;pe.dispatchEvent(new Event("input",{bubbles:true}))}if(ex&&b.excl!=null){ex.value=b.excl;ex.dispatchEvent(new Event("input",{bubbles:true}))}}
  else if(a==="sysquickclean"){sysQuickModal(v)}
  else if(a==="confirmsysquick"){runSysQuickClean(v)}
  else if(a==="cfgreset"){document.querySelectorAll("#protcfg,#exclcfg").forEach(e=>{e.value="";e.dispatchEvent(new Event("input",{bubbles:true}))});const d=document.getElementById("dayscfg");if(d){d.value="30";d.dispatchEvent(new Event("change",{bubbles:true}))}S.cfgMsg="Valores padrão preenchidos — toque em Salvar para valer.";announce(S.cfgMsg)}
  else if(a==="opendata"){let r;try{r=await post("/api/open-data",{})}catch(e){r={ok:false,error:String(e)}}if(!r.ok)alert("Não foi possível abrir a pasta: "+(r.error||"erro"))}
  else if(a==="opengithub"){post("/api/open-github",{})}
  else if(a==="togglebg"){S.cfg.segundo_plano=!S.cfg.segundo_plano;saveCfg();renderSettings()}
  else if(a==="updchecknow"){S.updStatus="Verificando...";renderSettings();await checkUpdates(true);S.updStatus=S.update&&S.update.ok?(S.update.disponivel?`Nova versão v${S.update.ultima} disponível!`:"Você já está na versão mais recente."):"Não foi possível verificar agora.";if(S.view==="settings")renderSettings()}
  else if(a==="sideupdcheck"){modal(`<h4>Verificando atualizações…</h4><div class="mut"><span class="spin"></span> Consultando o repositório no GitHub.</div>`);await checkUpdates(true);if(S.update&&S.update.ok&&S.update.disponivel){updateModal()}else if(S.update&&S.update.ok){modal(`<h4 class="ok">✓ Tudo atualizado</h4><div class="mut">Você já está na versão mais recente (<b>v${esc(VERSAO)}</b>).</div><div class="btns" style="margin-top:14px"><button class="btn pri" data-a="closemodal">Fechar</button></div>`)}else{modal(`<h4>Não foi possível verificar</h4><div class="mut">Não foi possível consultar atualizações agora. Verifique sua conexão e tente novamente.</div><div class="btns" style="margin-top:14px"><button class="btn pri" data-a="closemodal">Fechar</button></div>`)}}
  else if(a==="updmodal"){const u=S.update||{};modal(`<h4>Atualização disponível (v${esc(u.ultima||"")})</h4><div class="mut">Versão atual: <b>v${esc(VERSAO)}</b> → Nova versão: <b>v${esc(u.ultima||"")}</b></div>${u.notas?`<div class="tip mt10" style="white-space:pre-line;max-height:180px;overflow:auto">${esc(u.notas)}</div>`:""}<div class="btns"><button class="btn" data-a="closemodal">Depois</button><button class="btn" data-a="opengithub">Ver no GitHub ↗</button><button class="btn pri" data-a="updapply">Atualizar agora</button></div>`)}
  else if(a==="updapply"){modal(`<h4>Atualizando aplicativo...</h4><div class="mut"><span class="spin"></span> Baixando a nova versão do repositório oficial...</div>`);let r={};try{r=await post("/api/update/apply",{})}catch(e){r={ok:false,error:String(e)}}if(r.ok&&r.restart_required){S.updateApplied=true;syncSide();modal(`<h4 class="ok">✓ Atualização concluída${r.dry?" (simulação)":""}</h4><div class="mut">A versão <b>v${esc(r.version||"")}</b> foi instalada. <b>Reinicie o Linux Clean Space</b> para aplicar as novidades.</div><div class="btns" style="margin-top:14px"><button class="btn pri" data-a="closemodal">Entendi</button></div>`)}else if(r.ok&&r.manual){modal(`<h4>Página da release aberta</h4><div class="mut">Como o aplicativo não está rodando a partir de um AppImage gravável, abrimos a página oficial da release no navegador para você atualizar.</div><div class="btns" style="margin-top:14px"><button class="btn pri" data-a="closemodal">Fechar</button></div>`)}else{modal(`<h4 class="err">Não foi possível atualizar</h4><div class="err">${esc(r.error||"erro")}</div><div class="btns" style="margin-top:14px"><button class="btn" data-a="closemodal">Fechar</button></div>`)}}
  else if(a==="updrestart"){modal(`<h4 class="ok">Reinicie o aplicativo</h4><div class="mut">A nova versão já foi baixada e aplicada. Feche completamente o Linux Clean Space (inclusive na bandeja, se o segundo plano estiver ativo) e abra novamente para usar a atualização.</div><div class="btns" style="margin-top:14px"><button class="btn pri" data-a="closemodal">Entendi</button></div>`)}
  else if(a==="rtab"){S.rtab=v;S.sinfo="";renderScan();window.scrollTo(0,0);const mm=$("#main");if(mm)mm.scrollTop=0}
  else if(a==="tdown"){const ch=nodeChain(),n=ch[ch.length-1],c=(n.c||[]).find(x=>x.n===v);if(c&&((c.c&&c.c.length)||c.l)){S.tpath.push(v);renderScan()}}
  else if(a==="tup"){S.tpath=S.tpath.slice(0,+v);renderScan()}
  else if(a==="sopen"){post("/api/scan/open",{path:v})}
  
  
  else if(a==="spick"){selToggle(v,+el.dataset.s);renderScan()}
  else if(a==="sall"){S.sinfo="";const all=selectable(S.rtab),on=all.length>0&&all.every(x=>S.ssel.has(x.p));all.forEach(x=>{if(on)S.ssel.delete(x.p);else{S.ssel.add(x.p);S.ssz[x.p]=x.s}});renderScan()}
  else if(a==="sallany"){S.sinfo="";const all=selectableAll(S.rtab),on=all.length>0&&all.every(x=>S.ssel.has(x.p));all.forEach(x=>{if(on)S.ssel.delete(x.p);else{S.ssel.add(x.p);S.ssz[x.p]=x.s}});renderScan()}
  else if(a==="sbulk"){if(S.ssel.size){S.bk={state:"ready",paths:[...S.ssel]};bkModal()}}
  else if(a==="confirmbulk"){runBulk()}
});
let appsSearchTimer=null;
document.addEventListener("input",ev=>{
  if(ev.target.id==="q"){
    S.q=ev.target.value;
    S.appsLimit=100;
    clearTimeout(appsSearchTimer);
    appsSearchTimer=setTimeout(()=>{if(S.view==="apps")renderApps(true)},180);
  }
  else if(ev.target.id==="trashq"){S.trashQ=ev.target.value;renderTrash(true)}
  else if(ev.target.id==="phappq"){S.phone.appQ=ev.target.value;renderPhone(true)}
  else if(ev.target.id==="phwifi"){S.phone.wifiAddr=ev.target.value}
  else if(ev.target.id==="phpairaddr"){S.phone.pairAddr=ev.target.value}
  else if(ev.target.id==="phpaircode"){S.phone.pairCode=ev.target.value}
  else if(ev.target.id==="isotype"&&S.iso){S.iso.typed=ev.target.value.trim();const p=S.iso.parts.find(x=>x.dev===S.iso.sel),b=document.getElementById("isogo");if(b)b.disabled=!(p&&S.iso.ack&&S.iso.backup&&S.iso.typed===p.nome)}
  else if(ev.target.id==="emptytype"){const b=document.getElementById("holdempty");if(b)b.disabled=ev.target.value.trim().toUpperCase()!=="ESVAZIAR"}
});
document.addEventListener("change",ev=>{
  const id=ev.target.id;
  if(id==="sort"){S.sort=ev.target.value;renderApps()}
  else if(id==="trashsort"){S.trashSort=ev.target.value;renderTrash()}
  else if(id==="usodias"){S.usoDias=+ev.target.value;S.uf="old";renderApps()}
  else if(id==="dayscfg"){S.cfg.dias_sem_uso=+ev.target.value;saveCfg()}
  else if(id==="bgpctcfg"){S.cfg.alerta_disco_pct=+ev.target.value;saveCfg()}
  else if(id==="bgintcfg"){S.cfg.intervalo_analise_h=+ev.target.value;saveCfg()}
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

async function checkUpdates(force){
  try{
    const r=await api("/api/update/check"+(force?"?force=1":""));
    S.update=r;
    syncSide();
  }catch(e){}
}
(async function init(){
  try{
    const p=await api("/api/ping");S.dry=p.dry;syncDryBar();setInterval(()=>api("/api/ping").catch(()=>{}),5000);
    setTimeout(()=>checkUpdates(false),4000);
    setInterval(()=>checkUpdates(false),30*60*1000);
    try{S.cfg=Object.assign(S.cfg,await api("/api/config"))}catch(e){}
    applyTheme(S.cfg.tema);applyLang(S.cfg.idioma);S.usoDias=S.cfg.dias_sem_uso;
    S.disks=(await api("/api/disks")).disks;S.disk=(S.disks.find(d=>d.mount==="/")||S.disks[0]||{}).mount;
    const c=await api("/api/cats");S.cats=c.cats;S.folders=c.folders;render();
    loadApps();scanPoll();loadTrash();loadBgStatus();phonePollDevices(true);
    if(!S.cfg.boas_vindas_visto&&!S.dry){setTimeout(()=>{if(!document.querySelector(".modalbg"))welcomeModal()},1600)}
    setInterval(()=>{phonePollDevices(true);if(S.view==="phone"&&S.phone.serial&&S.phone.tab==="overview")phoneLoadOverviewSilent()},6000);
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
        cel_src = base / "celular.py"
        extra_cel = BIN_DEST.parent / "celular.py"
        if cel_src.exists() and cel_src.resolve() != extra_cel.resolve():
            shutil.copy2(cel_src, extra_cel)
            extra_cel.chmod(0o644)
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
    for p in (BIN_DEST, BIN_DEST.parent / "armazenamento.py", BIN_DEST.parent / "celular.py", DESKTOP_DEST, ICON_DEST,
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
