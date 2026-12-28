#!/usr/bin/env python3
"""Gerenciamento e limpeza segura de celular Android via ADB (sem root).

Atua estritamente dentro do armazenamento interno do usuário
(/storage/emulated/0) e nos aplicativos instalados pelo usuário,
respeitando confirmação explícita, lixeira restaurável com .nomedia e --dry-run.
"""

from __future__ import annotations

import hashlib
import json
import os
import posixpath
import re
import shlex
import shutil
import socket
import subprocess
import threading
import time
from collections import defaultdict

STORAGE_ROOT = "/storage/emulated/0"
TRASH_DIR = f"{STORAGE_ROOT}/.LinuxCleanSpaceTrash"
TRASH_FILES = f"{TRASH_DIR}/files"
TRASH_META = f"{TRASH_DIR}/meta.json"
TRASH_NOMEDIA = f"{TRASH_DIR}/.nomedia"

PKG_RE = re.compile(r"^[A-Za-z0-9_]+(?:\.[A-Za-z0-9_]+)+$")
ADDR_RE = re.compile(r"^[A-Za-z0-9._:\-\[\]]+:\d{1,5}$")
PAIR_CODE_RE = re.compile(r"^\d{6}$")

# Mapa rápido de nomes amigáveis para pacotes populares (complementa detecção automática)
KNOWN_APP_NAMES = {
    "com.whatsapp": "WhatsApp",
    "com.whatsapp.w4b": "WhatsApp Business",
    "org.telegram.messenger": "Telegram",
    "com.instagram.android": "Instagram",
    "com.zhiliaoapp.musically": "TikTok",
    "com.ss.android.ugc.trill": "TikTok",
    "com.google.android.youtube": "YouTube",
    "com.google.android.apps.youtube.music": "YouTube Music",
    "com.spotify.music": "Spotify",
    "com.netflix.mediaclient": "Netflix",
    "com.amazon.avod.thirdpartyclient": "Prime Video",
    "com.disney.disneyplus": "Disney+",
    "com.discord": "Discord",
    "com.twitter.android": "X (Twitter)",
    "com.facebook.katana": "Facebook",
    "com.facebook.orca": "Messenger",
    "com.nu.production": "Nubank",
    "br.com.intermedium": "Inter",
    "com.mercadolibre": "Mercado Livre",
    "com.mercadopago.wallet": "Mercado Pago",
    "com.shopee.br": "Shopee",
    "com.ubercab": "Uber",
    "com.taxis99": "99",
    "br.com.brainweb.ifood": "iFood",
    "org.mozilla.firefox": "Firefox",
    "com.android.chrome": "Chrome",
    "com.brave.browser": "Brave",
    "com.opera.browser": "Opera",
    "org.videolan.vlc": "VLC",
    "com.google.android.apps.photos": "Google Fotos",
    "com.google.android.apps.docs": "Google Drive",
    "com.google.android.gm": "Gmail",
    "com.google.android.apps.maps": "Google Maps",
    "com.waze": "Waze",
    "com.duolingo": "Duolingo",
    "com.microsoft.teams": "Microsoft Teams",
    "com.microsoft.office.outlook": "Outlook",
    "com.valvesoftware.android.steam.community": "Steam",
    "com.supercell.clashroyale": "Clash Royale",
    "com.supercell.brawlstars": "Brawl Stars",
    "com.mojang.minecraftpe": "Minecraft",
    "com.roblox.client": "Roblox",
}

_SCAN_LOCK = threading.Lock()
_SCAN = {
    "state": "idle",  # idle | running | done | cancelled | error
    "serial": "",
    "stage": "",
    "pct": 0,
    "error": "",
    "incluir_dups": True,
    "started": 0.0,
    "result": None,
}
_SCAN_CANCEL = threading.Event()


def adb_bin() -> str | None:
    return shutil.which("adb")


def adb_disponivel() -> bool:
    return bool(adb_bin())


def _run_adb(args: list[str], serial: str = "", timeout: int = 20) -> tuple[int, str, str]:
    exe = adb_bin()
    if not exe:
        return 127, "", "ADB não encontrado no sistema."
    cmd = [exe]
    if serial:
        cmd.extend(["-s", serial])
    cmd.extend(args)
    try:
        r = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
        return r.returncode, r.stdout or "", r.stderr or ""
    except subprocess.TimeoutExpired:
        return 124, "", "Tempo esgotado ao comunicar com o celular via ADB."
    except OSError as exc:
        return 1, "", str(exc)


def _shell(serial: str, script: str, timeout: int = 25) -> tuple[int, str, str]:
    return _run_adb(["shell", script], serial=serial, timeout=timeout)


def validar_caminho_celular(path: str, permitir_raiz: bool = False) -> str:
    """Normaliza e valida que o caminho pertence estritamente ao armazenamento interno do usuário."""
    if not isinstance(path, str) or not path or "\x00" in path or "\n" in path or "\r" in path:
        raise ValueError("Caminho inválido.")
    p = path.strip()
    if p == "/sdcard" or p.startswith("/sdcard/"):
        p = STORAGE_ROOT + p[len("/sdcard"):]
    norm = posixpath.normpath(p)
    if norm == STORAGE_ROOT:
        if permitir_raiz:
            return norm
        raise ValueError("Não é permitido operar diretamente sobre a raiz do armazenamento.")
    if not norm.startswith(STORAGE_ROOT + "/"):
        raise ValueError("Acesso restrito ao armazenamento interno do usuário (/storage/emulated/0).")
    if norm == TRASH_DIR or norm == TRASH_FILES or norm == TRASH_META or norm == TRASH_NOMEDIA:
        raise ValueError("Não é permitido modificar diretamente a pasta interna da lixeira.")
    return norm


def _nome_legivel_pacote(pkg: str) -> str:
    if pkg in KNOWN_APP_NAMES:
        return KNOWN_APP_NAMES[pkg]
    partes = [p for p in pkg.split(".") if p]
    ignorar = {"com", "org", "net", "io", "br", "app", "android", "mobile", "client", "apps", "prod", "production"}
    significativas = [p for p in partes if p.lower() not in ignorar]
    base = significativas[-1] if significativas else (partes[-1] if partes else pkg)
    palavras = re.split(r"[_\-]+", base)
    # Quebra camelCase se houver
    bonito = []
    for w in palavras:
        w = re.sub(r"([a-z])([A-Z])", r"\1 \2", w)
        if w:
            bonito.append(w[0].upper() + w[1:])
    return " ".join(bonito) or pkg


def _mdns_servicos() -> list[dict]:
    """Lista serviços ADB Wi-Fi anunciados na rede local via mDNS (Android 11+)."""
    rc, out, _ = _run_adb(["mdns", "services"], timeout=6)
    if rc != 0 or not out.strip():
        return []
    servicos = []
    for ln in out.splitlines():
        ln = ln.strip()
        if not ln or ln.lower().startswith("list of discovered"):
            continue
        # Formato: <nome>\t<tipo>\t<ip:porta>
        parts = re.split(r"\s+", ln)
        if len(parts) < 3:
            continue
        nome, stype, addr = parts[0], parts[1], parts[-1]
        if not ADDR_RE.match(addr):
            continue
        kind = "pair" if "pairing" in stype else "connect"
        servicos.append({"name": nome, "type": kind, "addr": addr})
    return servicos


def listar_dispositivos() -> dict:
    if not adb_disponivel():
        return {"adb_ok": False, "devices": [], "mdns": [], "error": ""}
    rc, out, err = _run_adb(["devices", "-l"], timeout=10)
    if rc != 0:
        return {"adb_ok": True, "devices": [], "mdns": [], "error": (err or out).strip() or "Erro ao executar adb devices."}
    devices = []
    for ln in out.splitlines():
        ln = ln.strip()
        if not ln or ln.startswith("List of devices") or ln.startswith("* "):
            continue
        parts = ln.split()
        if len(parts) < 2:
            continue
        serial, state = parts[0], parts[1]
        meta = {}
        for tok in parts[2:]:
            if ":" in tok:
                k, v = tok.split(":", 1)
                meta[k] = v
        conn = "wifi" if (":" in serial or "_adb-tls-" in serial) else "usb"
        model = meta.get("model", "").replace("_", " ").strip()
        devices.append({
            "serial": serial,
            "state": state,
            "model": model or serial,
            "connection": conn,
            "ready": state == "device",
            "unauthorized": state == "unauthorized",
            "offline": state == "offline",
        })
    mdns = _mdns_servicos() if not any(d["ready"] for d in devices) else []
    return {"adb_ok": True, "devices": devices, "mdns": mdns, "local_prefix": _prefixo_rede_local(), "error": ""}


def _prefixo_rede_local() -> str:
    """Retorna os 3 primeiros octetos do IPv4 local (ex.: '192.168.1'), sem enviar pacotes."""
    s = None
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.settimeout(0.2)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        partes = ip.split(".")
        if len(partes) == 4 and partes[0] != "127":
            return ".".join(partes[:3])
    except OSError:
        pass
    finally:
        if s is not None:
            try:
                s.close()
            except OSError:
                pass
    return ""


def _ok_octeto(s: str) -> bool:
    return bool(s) and s.isdigit() and (len(s) == 1 or not s.startswith("0")) and 0 <= int(s) <= 255


def _ok_porta(s: str) -> bool:
    return bool(s) and s.isdigit() and not s.startswith("0") and 1 <= int(s) <= 65535


def interpretar_endereco_wifi(raw: str, local_prefix: str | None = None) -> list[str]:
    """Interpreta endereços IP:porta mesmo digitados sem pontos ou com espaços/vírgulas."""
    txt = (raw or "").strip()
    if not txt:
        return []
    pref = _prefixo_rede_local() if local_prefix is None else (local_prefix or "").strip()
    if ADDR_RE.match(txt) and "." in txt:
        return [txt]
    # Formato abreviado: '50:38421' ou '50 38421' usando sub-rede local
    m_short = re.fullmatch(r"(\d{1,3})[:\s,]+(\d{2,5})", txt)
    if m_short and pref and _ok_octeto(m_short.group(1)) and _ok_porta(m_short.group(2)):
        return [f"{pref}.{int(m_short.group(1))}:{int(m_short.group(2))}"]
    # Separado por espaços, vírgulas ou pontos sem dois-pontos: '192 168 1 50 38421' ou '192,168,1,50:38421'
    tokens = [t for t in re.split(r"[\s,;:/.-]+", txt) if t]
    if len(tokens) == 5 and all(_ok_octeto(t) for t in tokens[:4]) and _ok_porta(tokens[4]):
        return [f"{'.'.join(str(int(t)) for t in tokens[:4])}:{int(tokens[4])}"]
    # Somente dígitos corridos: ex. '19216815038421'
    digits = re.sub(r"\D", "", txt)
    if not (7 <= len(digits) <= 17):
        return []
    # Caso especial: usuário digitou '192168150:38421' (porta explícita após ':')
    explicit_port = None
    if ":" in txt:
        left, right = txt.rsplit(":", 1)
        left_d = re.sub(r"\D", "", left)
        right_d = re.sub(r"\D", "", right)
        if _ok_porta(right_d) and 4 <= len(left_d) <= 12:
            digits = left_d + right_d
            explicit_port = len(right_d)
    n = len(digits)
    cands: list[tuple[int, str]] = []
    port_lens = [explicit_port] if explicit_port else [5, 4, 3, 2]
    for plen in port_lens:
        if not plen or plen >= n - 3:
            continue
        p_str = digits[n - plen :]
        if not _ok_porta(p_str):
            continue
        ip_d = digits[: n - plen]
        m = len(ip_d)
        if not (4 <= m <= 12):
            continue
        p_val = int(p_str)
        for i in range(1, min(4, m - 2)):
            o1 = ip_d[:i]
            if not _ok_octeto(o1):
                continue
            for j in range(i + 1, min(i + 4, m - 1)):
                o2 = ip_d[i:j]
                if not _ok_octeto(o2):
                    continue
                for k in range(j + 1, min(j + 4, m)):
                    o3 = ip_d[j:k]
                    o4 = ip_d[k:]
                    if not (_ok_octeto(o3) and _ok_octeto(o4)):
                        continue
                    v1, v2, v3, v4 = int(o1), int(o2), int(o3), int(o4)
                    score = 0
                    if pref and f"{v1}.{v2}.{v3}" == pref:
                        score += 120
                    if (v1 == 192 and v2 == 168) or v1 == 10 or (v1 == 172 and 16 <= v2 <= 31):
                        score += 45
                    if 30000 <= p_val <= 49999 or p_val == 5555:
                        score += 40
                    elif 1024 <= p_val <= 65535:
                        score += 15
                    if v4 in (0, 255):
                        score -= 35
                    if v1 == 0 or v1 >= 224:
                        score -= 60
                    cands.append((score, f"{v1}.{v2}.{v3}.{v4}:{p_val}"))
    cands.sort(key=lambda x: (-x[0], x[1]))
    seen: list[str] = []
    for sc, addr in cands:
        if sc < 0 and seen:
            break
        if addr not in seen:
            seen.append(addr)
        if len(seen) >= 3:
            break
    return seen


def conectar_wifi(addr: str) -> dict:
    if not adb_disponivel():
        return {"ok": False, "error": "ADB não está instalado neste computador."}
    raw = (addr or "").strip()
    norm = interpretar_endereco_wifi(raw)
    addr = norm[0] if norm else raw
    if not ADDR_RE.match(addr):
        return {"ok": False, "error": "Informe o endereço no formato IP:porta (ex.: 192.168.1.50:38421)."}
    rc, out, err = _run_adb(["connect", addr], timeout=12)
    msg = (out + " " + err).strip()
    ok = rc == 0 and ("connected to" in msg.lower() or "already connected" in msg.lower())
    return {"ok": ok, "addr": addr, "message": msg, "error": "" if ok else (msg or "Não foi possível conectar.")}


def parear_wifi(addr: str, code: str) -> dict:
    if not adb_disponivel():
        return {"ok": False, "error": "ADB não está instalado neste computador."}
    raw = (addr or "").strip()
    norm = interpretar_endereco_wifi(raw)
    addr = norm[0] if norm else raw
    code = (code or "").strip()
    if not ADDR_RE.match(addr):
        return {"ok": False, "error": "Informe o IP:porta de pareamento (ex.: 192.168.1.50:37123)."}
    if not PAIR_CODE_RE.match(code):
        return {"ok": False, "error": "O código de pareamento precisa ter exatamente 6 dígitos."}
    rc, out, err = _run_adb(["pair", addr, code], timeout=15)
    msg = (out + " " + err).strip()
    ok = rc == 0 and "successfully paired" in msg.lower()
    return {"ok": ok, "addr": addr, "message": msg, "error": "" if ok else (msg or "Falha no pareamento Wi-Fi.")}


def desconectar_wifi(serial: str) -> dict:
    if not adb_disponivel():
        return {"ok": False, "error": "ADB não está instalado."}
    serial = (serial or "").strip()
    if not serial:
        return {"ok": False, "error": "Nenhum aparelho informado."}
    rc, out, err = _run_adb(["disconnect", serial], timeout=10)
    msg = (out + " " + err).strip()
    return {"ok": rc == 0, "message": msg, "error": "" if rc == 0 else msg}


def _parse_battery(txt: str) -> dict:
    level, status_code, temp_c = None, None, None
    for ln in txt.splitlines():
        ln = ln.strip()
        if ln.startswith("level:"):
            try:
                level = int(ln.split(":", 1)[1].strip())
            except ValueError:
                pass
        elif ln.startswith("status:"):
            try:
                status_code = int(ln.split(":", 1)[1].strip())
            except ValueError:
                pass
        elif ln.startswith("temperature:"):
            try:
                temp_c = round(int(ln.split(":", 1)[1].strip()) / 10.0, 1)
            except ValueError:
                pass
    status_map = {
        2: "Carregando",
        3: "Descarregando",
        4: "Não carregando",
        5: "Completa",
    }
    return {
        "level": level,
        "status": status_map.get(status_code, "Desconhecido"),
        "temp_c": temp_c,
    }


def _parse_df(txt: str) -> dict:
    for ln in reversed(txt.splitlines()):
        parts = ln.split()
        if len(parts) >= 5 and parts[1].isdigit() and parts[2].isdigit() and parts[3].isdigit():
            total = int(parts[1]) * 1024
            used = int(parts[2]) * 1024
            free = int(parts[3]) * 1024
            pct = round((used / total) * 100) if total else 0
            return {"total": total, "used": used, "free": free, "pct": pct}
    return {"total": 0, "used": 0, "free": 0, "pct": 0}


def _parse_locked(txt: str) -> bool:
    low = txt.lower()
    if "mshowinglockscreen=true" in low or "mdreaminglockscreen=true" in low or "iskeyguardlocked=true" in low:
        return True
    if "mwakefulness=asleep" in low or "mwakefulness=dozing" in low:
        return True
    if "display power: state=off" in low:
        return True
    return False


def visao_geral(serial: str) -> dict:
    if not serial:
        return {"ok": False, "error": "Nenhum celular selecionado."}
    # Uma chamada composta rápida para reduzir latência no Wi-Fi
    script = (
        'echo "===PROP===";'
        'getprop ro.product.manufacturer;'
        'getprop ro.product.model;'
        'getprop ro.build.version.release;'
        'echo "===BATT===";'
        'dumpsys battery 2>/dev/null;'
        'echo "===LOCK===";'
        'dumpsys window 2>/dev/null | grep -iE "mShowingLockscreen=|mDreamingLockscreen=|isKeyguardLocked=" | head -n 6;'
        'dumpsys power 2>/dev/null | grep -iE "mWakefulness=|Display Power: state=" | head -n 4;'
        'echo "===DF===";'
        f'df -k {shlex.quote(STORAGE_ROOT)} 2>/dev/null;'
        'echo "===THUMBS===";'
        f'find {shlex.quote(STORAGE_ROOT + "/DCIM/.thumbnails")} {shlex.quote(STORAGE_ROOT + "/Pictures/.thumbnails")} -type f -exec stat -c "%s" {{}} + 2>/dev/null;'
        'echo "===FOLDERS===";'
        f'du -sk {shlex.quote(STORAGE_ROOT)}/* 2>/dev/null | sort -rn | head -n 15'
    )
    rc, out, err = _shell(serial, script, timeout=25)
    if rc != 0 and not out.strip():
        return {"ok": False, "error": (err or "Não foi possível ler informações do celular.").strip()}

    sections = {}
    cur = None
    for ln in out.splitlines():
        if ln.startswith("===") and ln.endswith("==="):
            cur = ln.strip("=")
            sections[cur] = []
        elif cur is not None:
            sections[cur].append(ln)

    props = sections.get("PROP", [])
    fab = props[0].strip() if len(props) > 0 else ""
    if fab and fab.islower():
        fab = fab[0].upper() + fab[1:]
    mod = props[1].strip() if len(props) > 1 else serial
    android_ver = props[2].strip() if len(props) > 2 else ""
    display_model = mod if (not fab or mod.lower().startswith(fab.lower())) else f"{fab} {mod}".strip()

    battery = _parse_battery("\n".join(sections.get("BATT", [])))
    locked = _parse_locked("\n".join(sections.get("LOCK", [])))
    storage = _parse_df("\n".join(sections.get("DF", [])))

    thumbs_bytes = 0
    for ln in sections.get("THUMBS", []):
        s = ln.strip()
        if s.isdigit():
            thumbs_bytes += int(s)

    folders = []
    for ln in sections.get("FOLDERS", []):
        p = ln.split("\t", 1)
        if len(p) == 2 and p[0].strip().isdigit():
            sz = int(p[0].strip()) * 1024
            fpath = p[1].strip()
            name = posixpath.basename(fpath)
            if name.startswith("."):
                continue
            folders.append({"name": name, "path": fpath, "size": sz})

    trash_info = listar_lixeira(serial)
    conn = "wifi" if (":" in serial or "_adb-tls-" in serial) else "usb"
    return {
        "ok": True,
        "serial": serial,
        "model": display_model,
        "android": android_ver,
        "connection": conn,
        "locked": locked,
        "battery": battery,
        "storage": storage,
        "thumbs_bytes": thumbs_bytes,
        "folders": folders,
        "trash_count": trash_info.get("count", 0),
        "trash_total": trash_info.get("total", 0),
    }


def limpar_miniaturas(serial: str, dry: bool = False) -> dict:
    if not serial:
        return {"ok": False, "error": "Nenhum celular selecionado."}
    dirs = [f"{STORAGE_ROOT}/DCIM/.thumbnails", f"{STORAGE_ROOT}/Pictures/.thumbnails"]
    rc, out, err = _shell(
        serial,
        "find " + " ".join(shlex.quote(d) for d in dirs) + " -type f -exec stat -c '%s' {} + 2>/dev/null",
        timeout=15,
    )
    total = 0
    for ln in out.splitlines():
        s = ln.strip()
        if s.isdigit():
            total += int(s)
    if dry:
        return {"ok": True, "dry": True, "freed": total}
    rm_cmds = " ; ".join(
        f'if [ -d {shlex.quote(d)} ]; then rm -rf {shlex.quote(d)}/* 2>/dev/null; fi'
        for d in dirs
    )
    rc2, _, err2 = _shell(serial, rm_cmds, timeout=20)
    if rc2 != 0 and err2.strip():
        return {"ok": False, "error": err2.strip(), "freed": 0}
    return {"ok": True, "dry": False, "freed": total}


def listar_apps(serial: str) -> dict:
    if not serial:
        return {"ok": False, "error": "Nenhum celular selecionado."}
    script = (
        'echo "===USER===";'
        'pm list packages -3 -f 2>/dev/null;'
        'echo "===SYS===";'
        'pm list packages -s -f 2>/dev/null'
    )
    rc, out, err = _shell(serial, script, timeout=25)
    if rc != 0 and not out.strip():
        return {"ok": False, "error": (err or "Não foi possível listar aplicativos do celular.").strip()}

    user_raw, sys_raw = [], []
    cur = None
    for ln in out.splitlines():
        ln = ln.strip()
        if ln == "===USER===":
            cur = "user"
            continue
        if ln == "===SYS===":
            cur = "sys"
            continue
        if not ln.startswith("package:") or "=" not in ln:
            continue
        body = ln[len("package:"):]
        apk_path, pkg = body.rsplit("=", 1)
        if not PKG_RE.match(pkg):
            continue
        if cur == "user":
            user_raw.append((pkg, apk_path))
        elif cur == "sys":
            sys_raw.append((pkg, apk_path))

    # Coleta tamanhos dos APKs de apps do usuário em uma única chamada rápida
    apk_sizes = {}
    if user_raw:
        dirs_unique = []
        seen = set()
        for pkg, apk in user_raw:
            parent = posixpath.dirname(apk)
            if parent.startswith("/data/app/") and parent not in seen:
                seen.add(parent)
                dirs_unique.append((pkg, parent))
            elif apk not in seen:
                seen.add(apk)
                dirs_unique.append((pkg, apk))
        # Em lotes de 60 para não estourar limite de linha de comando
        for i in range(0, len(dirs_unique), 60):
            batch = dirs_unique[i:i + 60]
            cmd = "du -sk " + " ".join(shlex.quote(p) for _, p in batch) + " 2>/dev/null"
            _, sout, _ = _shell(serial, cmd, timeout=20)
            by_path = {}
            for sln in sout.splitlines():
                sp = sln.split("\t", 1)
                if len(sp) == 2 and sp[0].strip().isdigit():
                    by_path[sp[1].strip()] = int(sp[0].strip()) * 1024
            for pkg, target in batch:
                if target in by_path:
                    apk_sizes[pkg] = by_path[target]

    user_apps = [
        {
            "package": pkg,
            "name": _nome_legivel_pacote(pkg),
            "size": apk_sizes.get(pkg, 0),
            "system": False,
        }
        for pkg, _ in user_raw
    ]
    user_apps.sort(key=lambda x: (-x["size"], x["name"].lower()))

    sys_apps = [
        {
            "package": pkg,
            "name": _nome_legivel_pacote(pkg),
            "size": 0,
            "system": True,
        }
        for pkg, _ in sys_raw
    ]
    sys_apps.sort(key=lambda x: x["name"].lower())

    return {
        "ok": True,
        "user": user_apps,
        "system": sys_apps,
        "user_count": len(user_apps),
        "user_total": sum(a["size"] for a in user_apps),
        "system_count": len(sys_apps),
    }


def desinstalar_app(serial: str, package: str, dry: bool = False) -> dict:
    if not serial:
        return {"ok": False, "error": "Nenhum celular selecionado."}
    package = (package or "").strip()
    if not PKG_RE.match(package):
        return {"ok": False, "error": "Identificador de pacote inválido."}
    # Garante que é um app instalado pelo usuário (nunca sistema!)
    rc, out, err = _shell(serial, "pm list packages -3 2>/dev/null", timeout=15)
    if rc != 0:
        return {"ok": False, "error": (err or "Não foi possível verificar o aplicativo no celular.").strip()}
    user_pkgs = {ln.strip()[len("package:"):] for ln in out.splitlines() if ln.strip().startswith("package:")}
    if package not in user_pkgs:
        return {"ok": False, "error": "Pacotes do sistema são protegidos e não podem ser desinstalados."}
    if dry:
        return {"ok": True, "dry": True, "package": package}
    rc2, out2, err2 = _run_adb(["uninstall", package], serial=serial, timeout=30)
    msg = (out2 + " " + err2).strip()
    ok = rc2 == 0 and "success" in msg.lower()
    return {"ok": ok, "dry": False, "package": package, "error": "" if ok else (msg or "Falha ao desinstalar aplicativo.")}


# ----------------------------------------------------------------------
# Lixeira do celular (/storage/emulated/0/.LinuxCleanSpaceTrash)
# ----------------------------------------------------------------------
def _garantir_lixeira(serial: str) -> None:
    cmd = (
        f"mkdir -p {shlex.quote(TRASH_FILES)} && "
        f"touch {shlex.quote(TRASH_NOMEDIA)}"
    )
    _shell(serial, cmd, timeout=10)


def _ler_meta_lixeira(serial: str) -> list[dict]:
    rc, out, _ = _shell(serial, f"cat {shlex.quote(TRASH_META)} 2>/dev/null", timeout=10)
    if rc != 0 or not out.strip():
        return []
    try:
        data = json.loads(out)
        if isinstance(data, list):
            return [x for x in data if isinstance(x, dict) and x.get("id")]
    except ValueError:
        pass
    return []


def _salvar_meta_lixeira(serial: str, items: list[dict]) -> bool:
    _garantir_lixeira(serial)
    raw = json.dumps(items, ensure_ascii=False)
    cmd = f"printf '%s' {shlex.quote(raw)} > {shlex.quote(TRASH_META)}"
    rc, _, _ = _shell(serial, cmd, timeout=10)
    return rc == 0


def _media_scan(serial: str, path: str) -> None:
    uri = "file://" + path
    _shell(
        serial,
        f"am broadcast -a android.intent.action.MEDIA_SCANNER_SCAN_FILE -d {shlex.quote(uri)} >/dev/null 2>&1",
        timeout=8,
    )


def listar_lixeira(serial: str) -> dict:
    if not serial:
        return {"ok": False, "items": [], "count": 0, "total": 0}
    items = _ler_meta_lixeira(serial)
    items.sort(key=lambda x: -int(x.get("when", 0)))
    return {
        "ok": True,
        "items": items,
        "count": len(items),
        "total": sum(int(x.get("size", 0)) for x in items),
    }


def mover_para_lixeira(serial: str, paths: list[str], dry: bool = False) -> dict:
    if not serial:
        return {"ok": False, "error": "Nenhum celular selecionado."}
    if not isinstance(paths, list) or not paths:
        return {"ok": False, "error": "Nenhum arquivo selecionado."}
    validos = []
    for p in paths:
        try:
            validos.append(validar_caminho_celular(p))
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
    # Consulta tamanhos atuais
    sizes = {}
    cmd_sz = "stat -c '%s\t%n' " + " ".join(shlex.quote(p) for p in validos) + " 2>/dev/null"
    _, out_sz, _ = _shell(serial, cmd_sz, timeout=15)
    for ln in out_sz.splitlines():
        sp = ln.split("\t", 1)
        if len(sp) == 2 and sp[0].strip().isdigit():
            sizes[sp[1].strip()] = int(sp[0].strip())

    total = sum(sizes.get(p, 0) for p in validos)
    if dry:
        return {"ok": True, "dry": True, "moved": len(validos), "size": total, "errors": []}

    _garantir_lixeira(serial)
    meta = _ler_meta_lixeira(serial)
    now = int(time.time())
    moved = 0
    errors = []
    for p in validos:
        tid = hashlib.sha256(f"{p}:{now}:{moved}".encode("utf-8", "ignore")).hexdigest()[:16]
        base = posixpath.basename(p)
        dest = f"{TRASH_FILES}/{tid}_{base}"
        rc, _, err = _shell(serial, f"mv {shlex.quote(p)} {shlex.quote(dest)}", timeout=15)
        if rc != 0:
            errors.append(f"{base}: {(err or 'erro ao mover').strip()}")
            continue
        meta.append({
            "id": tid,
            "name": base,
            "orig": p,
            "trash_path": dest,
            "size": sizes.get(p, 0),
            "when": now,
        })
        moved += 1
        _media_scan(serial, p)
    _salvar_meta_lixeira(serial, meta)
    return {"ok": True, "dry": False, "moved": moved, "size": total, "errors": errors}


def restaurar_lixeira(serial: str, ids: list[str], dry: bool = False) -> dict:
    if not serial:
        return {"ok": False, "error": "Nenhum celular selecionado."}
    alvo = {str(x) for x in (ids or []) if x}
    if not alvo:
        return {"ok": False, "error": "Nenhum item selecionado para restaurar."}
    meta = _ler_meta_lixeira(serial)
    selecionados = [m for m in meta if m.get("id") in alvo]
    if not selecionados:
        return {"ok": False, "error": "Itens não encontrados na lixeira."}
    if dry:
        return {"ok": True, "dry": True, "restored": len(selecionados), "errors": []}

    restored = 0
    errors = []
    restantes = []
    for item in meta:
        if item.get("id") not in alvo:
            restantes.append(item)
            continue
        try:
            orig = validar_caminho_celular(item.get("orig", ""))
        except ValueError as exc:
            errors.append(str(exc))
            restantes.append(item)
            continue
        tpath = item.get("trash_path", "")
        if not tpath.startswith(TRASH_FILES + "/"):
            errors.append("Caminho interno da lixeira inválido.")
            restantes.append(item)
            continue
        parent = posixpath.dirname(orig)
        cmd = (
            f"mkdir -p {shlex.quote(parent)} && "
            f"if [ -e {shlex.quote(orig)} ]; then "
            f"mv {shlex.quote(tpath)} {shlex.quote(orig + '.restaurado')}; "
            f"else mv {shlex.quote(tpath)} {shlex.quote(orig)}; fi"
        )
        rc, _, err = _shell(serial, cmd, timeout=15)
        if rc != 0:
            errors.append(f"{item.get('name', orig)}: {(err or 'erro ao restaurar').strip()}")
            restantes.append(item)
            continue
        restored += 1
        _media_scan(serial, orig)
    _salvar_meta_lixeira(serial, restantes)
    return {"ok": True, "dry": False, "restored": restored, "errors": errors}


def esvaziar_lixeira(serial: str, ids: list[str] | None = None, dry: bool = False) -> dict:
    if not serial:
        return {"ok": False, "error": "Nenhum celular selecionado."}
    meta = _ler_meta_lixeira(serial)
    if ids is not None:
        alvo = {str(x) for x in ids if x}
        selecionados = [m for m in meta if m.get("id") in alvo]
        restantes = [m for m in meta if m.get("id") not in alvo]
    else:
        selecionados = list(meta)
        restantes = []
    freed = sum(int(x.get("size", 0)) for x in selecionados)
    if dry:
        return {"ok": True, "dry": True, "removed": len(selecionados), "freed": freed, "errors": []}

    errors = []
    if ids is None:
        cmd = (
            f"rm -rf {shlex.quote(TRASH_FILES)} && "
            f"mkdir -p {shlex.quote(TRASH_FILES)} && "
            f"touch {shlex.quote(TRASH_DIR + '/.nomedia')}"
        )
        rc, _, err = _shell(serial, cmd, timeout=30)
        if rc != 0:
            msg = (err or "falha ao esvaziar a lixeira no celular").strip()
            return {"ok": False, "error": msg, "dry": False, "removed": 0, "freed": 0, "errors": [msg]}
        _salvar_meta_lixeira(serial, [])
        return {"ok": True, "dry": False, "removed": len(selecionados), "freed": freed, "errors": []}

    alvos = [item.get("trash_path", "") for item in selecionados if item.get("trash_path", "").startswith(TRASH_FILES + "/")]
    if alvos:
        # Remove em lotes para ser rápido no Wi-Fi
        for i in range(0, len(alvos), 30):
            lote = " ".join(shlex.quote(p) for p in alvos[i:i + 30])
            rc, _, err = _shell(serial, f"rm -rf {lote}", timeout=25)
            if rc != 0:
                errors.append((err or "erro ao remover itens").strip())
    if errors and len(errors) >= max(1, (len(alvos) + 29) // 30):
        return {"ok": False, "error": "; ".join(errors), "dry": False, "removed": 0, "freed": 0, "errors": errors}
    _salvar_meta_lixeira(serial, restantes)
    return {"ok": True, "dry": False, "removed": len(selecionados), "freed": freed, "errors": errors}


# ----------------------------------------------------------------------
# Verificação profunda do celular (em background, cancelável)
# ----------------------------------------------------------------------
def _classificar_lixo(path: str, size: int) -> str | None:
    low = path.lower()
    if "/.thumbnails/" in low:
        return "Miniatura de galeria (recriável)"
    if low.endswith(".apk") and ("/download/" in low or "/downloads/" in low):
        return "Instalador .apk em Downloads"
    if "/.statuses/" in low:
        return "Cache de Status (WhatsApp)"
    if low.endswith((".tmp", ".temp", ".log", ".bak", ".part")):
        return "Arquivo temporário ou log"
    return None


def _scan_worker(serial: str, incluir_dups: bool) -> None:
    def upd(**kw):
        with _SCAN_LOCK:
            _SCAN.update(kw)

    try:
        upd(state="running", stage="Analisando pastas principais...", pct=15, error="")
        if _SCAN_CANCEL.is_set():
            upd(state="cancelled", stage="Cancelado")
            return

        # 1. Pastas principais
        rc_d, out_d, err_d = _shell(
            serial,
            f"du -sk {shlex.quote(STORAGE_ROOT)}/* 2>/dev/null | sort -rn | head -n 20",
            timeout=35,
        )
        if _SCAN_CANCEL.is_set():
            upd(state="cancelled", stage="Cancelado")
            return
        if rc_d != 0 and not out_d.strip():
            raise RuntimeError((err_d or "Celular desconectado durante a verificação.").strip())

        pastas = []
        for ln in out_d.splitlines():
            p = ln.split("\t", 1)
            if len(p) == 2 and p[0].strip().isdigit():
                fp = p[1].strip()
                nm = posixpath.basename(fp)
                if nm.startswith("."):
                    continue
                pastas.append({"name": nm, "path": fp, "size": int(p[0].strip()) * 1024})

        # 2. Listar arquivos do armazenamento interno (excluindo a pasta da lixeira do app)
        upd(stage="Listando arquivos grandes e lixo provável...", pct=45)
        find_cmd = (
            f"find {shlex.quote(STORAGE_ROOT)} "
            f"-path {shlex.quote(TRASH_DIR)} -prune -o "
            "-type f -exec stat -c '%s\t%Y\t%n' {} + 2>/dev/null"
        )
        rc_f, out_f, err_f = _shell(serial, find_cmd, timeout=90)
        if _SCAN_CANCEL.is_set():
            upd(state="cancelled", stage="Cancelado")
            return
        if rc_f != 0 and not out_f.strip():
            # Fallback para toybox/busybox sem stat -c com múltiplos args
            find_fb = (
                f"find {shlex.quote(STORAGE_ROOT)} "
                f"-path {shlex.quote(TRASH_DIR)} -prune -o "
                "-type f -printf '%s\t%T@\t%p\\n' 2>/dev/null"
            )
            rc_f, out_f, err_f = _shell(serial, find_fb, timeout=90)

        arquivos = []
        lixo = []
        por_tamanho: dict[int, list[dict]] = defaultdict(list)
        total_bytes = 0
        for ln in out_f.splitlines():
            parts = ln.split("\t", 2)
            if len(parts) != 3:
                continue
            try:
                sz = int(parts[0].strip())
                mt = int(float(parts[1].strip()))
            except ValueError:
                continue
            fp = parts[2].strip()
            if not fp.startswith(STORAGE_ROOT + "/"):
                continue
            total_bytes += sz
            item = {
                "path": fp,
                "name": posixpath.basename(fp),
                "dir": posixpath.dirname(fp).replace(STORAGE_ROOT, "Armazenamento", 1),
                "size": sz,
                "mtime": mt,
            }
            arquivos.append(item)
            motivo = _classificar_lixo(fp, sz)
            if motivo:
                lixo.append(dict(item, motivo=motivo))
            if incluir_dups and sz >= 512 * 1024:  # >= 512 KiB
                por_tamanho[sz].append(item)

        grandes = sorted([a for a in arquivos if a["size"] >= 10 * 1024 * 1024], key=lambda x: -x["size"])[:80]
        if not grandes:
            grandes = sorted(arquivos, key=lambda x: -x["size"])[:40]
        lixo.sort(key=lambda x: -x["size"])

        # 3. Duplicados via hash direto no celular (somente tamanhos repetidos)
        dups_grupos = []
        desperdicio = 0
        if incluir_dups:
            upd(stage="Calculando assinaturas de duplicados no celular...", pct=75)
            candidatos = [a for grp in por_tamanho.values() if len(grp) > 1 for a in grp]
            # Limita a 250 candidatos maiores para manter a análise ágil no Wi-Fi
            candidatos.sort(key=lambda x: -x["size"])
            candidatos = candidatos[:250]
            by_hash: dict[tuple[int, str], list[dict]] = defaultdict(list)
            by_path_item = {c["path"]: c for c in candidatos}
            for i in range(0, len(candidatos), 40):
                if _SCAN_CANCEL.is_set():
                    upd(state="cancelled", stage="Cancelado")
                    return
                batch = candidatos[i:i + 40]
                cmd_h = "md5sum " + " ".join(shlex.quote(c["path"]) for c in batch) + " 2>/dev/null"
                _, out_h, _ = _shell(serial, cmd_h, timeout=45)
                for hln in out_h.splitlines():
                    hln = hln.strip()
                    if len(hln) < 34:
                        continue
                    hval = hln[:32]
                    fpath = hln[32:].strip()
                    if fpath.startswith("*"):
                        fpath = fpath[1:]
                    it = by_path_item.get(fpath)
                    if it:
                        by_hash[(it["size"], hval)].append(it)
            gid = 0
            for (sz, _), grp in sorted(by_hash.items(), key=lambda kv: -(kv[0][0] * (len(kv[1]) - 1))):
                if len(grp) < 2:
                    continue
                grp_sorted = sorted(grp, key=lambda x: x["mtime"])
                desperdicio += sz * (len(grp_sorted) - 1)
                dups_grupos.append({
                    "id": gid,
                    "size": sz,
                    "count": len(grp_sorted),
                    "files": grp_sorted,
                })
                gid += 1

        if _SCAN_CANCEL.is_set():
            upd(state="cancelled", stage="Cancelado")
            return

        res = {
            "serial": serial,
            "when": int(time.time()),
            "duration": round(time.monotonic() - _SCAN["started"], 1),
            "files_count": len(arquivos),
            "total_bytes": total_bytes,
            "incluir_dups": incluir_dups,
            "pastas": pastas,
            "grandes": grandes,
            "lixo": lixo[:150],
            "lixo_total": sum(x["size"] for x in lixo),
            "duplicados": {
                "grupos": dups_grupos[:50],
                "desperdicio": desperdicio,
                "total_grupos": len(dups_grupos),
            },
        }
        upd(state="done", stage="Concluído", pct=100, result=res)
    except Exception as exc:  # noqa: BLE001
        upd(state="error", stage="Erro", error=str(exc))


def scan_iniciar(serial: str, incluir_dups: bool = True) -> dict:
    if not serial:
        return {"ok": False, "error": "Nenhum celular selecionado."}
    with _SCAN_LOCK:
        if _SCAN["state"] == "running":
            return {"ok": False, "error": "Já existe uma verificação em andamento."}
        _SCAN_CANCEL.clear()
        _SCAN.update({
            "state": "running",
            "serial": serial,
            "stage": "Iniciando verificação...",
            "pct": 5,
            "error": "",
            "incluir_dups": bool(incluir_dups),
            "started": time.monotonic(),
            "result": None,
        })
    t = threading.Thread(target=_scan_worker, args=(serial, bool(incluir_dups)), daemon=True)
    t.start()
    return {"ok": True}


def scan_cancelar() -> dict:
    _SCAN_CANCEL.set()
    with _SCAN_LOCK:
        if _SCAN["state"] == "running":
            _SCAN["stage"] = "Cancelando..."
    return {"ok": True}


def scan_status() -> dict:
    with _SCAN_LOCK:
        return {
            "state": _SCAN["state"],
            "serial": _SCAN["serial"],
            "stage": _SCAN["stage"],
            "pct": _SCAN["pct"],
            "error": _SCAN["error"],
            "incluir_dups": _SCAN["incluir_dups"],
            "has_result": _SCAN["result"] is not None,
        }


def scan_resultado() -> dict | None:
    with _SCAN_LOCK:
        return _SCAN["result"]
