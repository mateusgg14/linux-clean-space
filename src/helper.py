#!/usr/bin/env python3
"""Helper privilegiado do Linux Clean Space (/usr/lib/linux-clean-space/helper).

Executado exclusivamente via Polkit (pkexec). Revalida todos os argumentos por
conta própria antes de acessar qualquer dispositivo de bloco:

  helper hd  <dev>  <mode>  <nc> <cancel>
  helper iso <part> <label> <cancel>
"""
import json
import mmap
import os
import re
import subprocess
import sys
import threading
import time

RE_DISK = r"sd[a-z]+|vd[a-z]+|nvme[0-9]+n[0-9]+|mmcblk[0-9]+"
RE_PART = r"sd[a-z]+[0-9]+|vd[a-z]+[0-9]+|nvme[0-9]+n[0-9]+p[0-9]+|mmcblk[0-9]+p[0-9]+"
MONTAGENS_PROTEGIDAS = (
    "/", "/home", "/boot", "/boot/efi", "/efi",
    "/usr", "/var", "/etc", "/opt", "/srv", "/root", "/nix",
)
PREFIXOS_MONTAGEM_PROTEGIDA = (
    "/boot/", "/usr/", "/var/", "/etc/", "/opt/", "/srv/", "/root/", "/nix/",
)
FSTYPES_PROTEGIDOS = frozenset({"crypto_LUKS", "LVM2_member", "linux_raid_member", "swap"})
PARTTYPE_ESP = "c12a7328-f81f-11d2-ba4b-00a0c93ec93b"


def _fim(msg, code):
    print("E " + msg, flush=True)
    sys.exit(code)


def _dec_mnt(s):
    return re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), s)


def _mnt_prot(m):
    return m in MONTAGENS_PROTEGIDAS or any(m.startswith(p) for p in PREFIXOS_MONTAGEM_PROTEGIDA)


def _cancel_valido(cancel):
    """Aceita apenas caminho absoluto normalizado sem '..'."""
    if not cancel or not os.path.isabs(cancel) or "\x00" in cancel:
        return False
    partes = cancel.split("/")
    return ".." not in partes


def _cancelado(cancel):
    """Retorna True somente se o arquivo-sinal existir e não for symlink."""
    try:
        return os.path.lexists(cancel) and not os.path.islink(cancel)
    except OSError:
        return False


def cmd_hd(args):
    if len(args) != 4:
        _fim("argumentos invalidos", 2)
    dev, mode, nc_raw, cancel = args
    if mode not in ("basic", "deep"):
        _fim("modo invalido", 2)
    try:
        nc = int(nc_raw)
    except ValueError:
        _fim("numero de celulas invalido", 2)
    if nc < 1 or nc > 10000:
        _fim("numero de celulas fora do intervalo", 2)
    if not _cancel_valido(cancel):
        _fim("arquivo de cancelamento invalido", 2)
    name = os.path.basename(dev)
    if (not re.fullmatch(RE_DISK, name)
            or os.path.realpath(dev) != "/dev/" + name
            or not os.path.exists("/sys/block/" + name)):
        _fim("dispositivo invalido", 2)

    def smart(extra):
        try:
            r = subprocess.run(
                ["smartctl", "-a", "-j"] + extra + [dev],
                capture_output=True, text=True, timeout=90,
            )
            return json.loads(r.stdout)
        except Exception:
            return None

    d = smart([])
    if not d or "smart_status" not in d:
        d2 = smart(["-d", "sat"])
        if d2 and "smart_status" in d2:
            d = d2
    print("S " + json.dumps(d or {}, separators=(",", ":")), flush=True)

    ch = 1 << 20
    direct = True
    try:
        fd = os.open(dev, os.O_RDONLY | getattr(os, "O_DIRECT", 0))
    except OSError:
        direct = False
        try:
            fd = os.open(dev, os.O_RDONLY)
        except OSError as e:
            _fim("nao foi possivel abrir o disco: %s" % e, 3)

    try:
        size = os.lseek(fd, 0, os.SEEK_END)
        size -= size % 4096
        if size < 4096:
            _fim("tamanho do disco invalido", 4)
        cell = max(ch, (size // nc) // 4096 * 4096)
        nc = (size + cell - 1) // cell
        print("I " + json.dumps({"size": size, "cells": nc, "cell": cell, "direct": direct}), flush=True)
        buf = mmap.mmap(-1, ch)
        mv = memoryview(buf)
        try:
            for i in range(nc):
                start = i * cell
                end = min(size, start + cell)
                stop = end if mode == "deep" else min(end, start + 2 * ch)
                st, got, tt, off = 1, 0, 0.0, start
                while off < stop:
                    ln = min(ch, stop - off)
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
                    if _cancelado(cancel):
                        print("X", flush=True)
                        return 0
                print("R %d %d %d %.3f" % (i, st, got, tt), flush=True)
        finally:
            mv.release()
            buf.close()
    finally:
        os.close(fd)
    print("D", flush=True)
    return 0


def cmd_iso(args):
    if len(args) != 3:
        _fim("argumentos invalidos", 2)
    part, label, cancel = args
    if not _cancel_valido(cancel):
        _fim("arquivo de cancelamento invalido", 2)
    name = os.path.basename(part)
    if (not re.fullmatch(RE_PART, name)
            or os.path.realpath(part) != "/dev/" + name
            or not os.path.exists("/sys/class/block/" + name)):
        _fim("particao invalida", 2)
    if not re.fullmatch(r"[A-Za-z0-9 ._-]{0,16}", label):
        label = ""
    try:
        holders = os.listdir("/sys/class/block/%s/holders" % name)
    except OSError:
        _fim("nao foi possivel verificar holders da particao", 3)
    if holders:
        _fim("a particao esta em uso por outro dispositivo (LVM/RAID/criptografia)", 3)

    # Recusa partições desmontadas críticas (ESP, LUKS, LVM, RAID, swap)
    env = dict(os.environ, LC_ALL="C", LANG="C")
    try:
        r_blk = subprocess.run(
            ["blkid", "-o", "value", "-s", "TYPE", part],
            capture_output=True, text=True, env=env, timeout=15,
        )
        fstype = r_blk.stdout.strip()
        if fstype in FSTYPES_PROTEGIDOS:
            _fim("a particao contem estrutura protegida (%s)" % fstype, 3)
        r_pt = subprocess.run(
            ["blkid", "-o", "value", "-s", "PART_ENTRY_TYPE", part],
            capture_output=True, text=True, env=env, timeout=15,
        )
        if r_pt.stdout.strip().lower() == PARTTYPE_ESP:
            _fim("a particao e a particao de inicializacao EFI (ESP)", 3)
    except (OSError, subprocess.TimeoutExpired):
        pass

    try:
        with open("/proc/swaps", encoding="utf-8") as sf:
            swap_devs = {os.path.realpath(ln.split()[0]) for ln in sf.read().splitlines()[1:] if ln.strip()}
        if os.path.realpath(part) in swap_devs:
            _fim("a particao e uma area de troca (swap) ativa", 3)
    except OSError:
        pass

    rdev = os.stat(part).st_rdev
    mm = "%d:%d" % (os.major(rdev), os.minor(rdev))
    mps = []
    with open("/proc/self/mountinfo", encoding="utf-8") as mf:
        for ln in mf:
            f = ln.split()
            if len(f) > 4 and f[2] == mm:
                mps.append(_dec_mnt(f[4]))
    for m in mps:
        if _mnt_prot(m):
            _fim("a particao esta montada em " + m + " (em uso pelo sistema); operacao bloqueada", 3)
    for m in sorted(mps, key=len, reverse=True):
        print("T Desmontando " + m, flush=True)
        r = subprocess.run(["umount", m], capture_output=True, text=True, env=env)
        if r.returncode != 0:
            _fim(
                "nao foi possivel desmontar " + m + ": "
                + (r.stderr.strip()[-120:] or "em uso")
                + ". Feche os programas que usam a particao.",
                4,
            )
    with open("/proc/self/mountinfo", encoding="utf-8") as mf:
        for ln in mf:
            f = ln.split()
            if len(f) > 4 and f[2] == mm:
                _fim("a particao continua montada", 4)

    print("T Procurando blocos defeituosos e formatando", flush=True)
    cmd = ["mkfs.ext4", "-F", "-c"] + (["-L", label] if label else []) + [part]
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, env=env)
    parou = [False]

    def vigia():
        while p.poll() is None:
            if _cancelado(cancel):
                parou[0] = True
                p.terminate()
                return
            time.sleep(0.5)

    threading.Thread(target=vigia, daemon=True).start()
    rx = re.compile(r"(\d+(?:\.\d+)?)% done, (\d+(?::\d+)*) elapsed\. \((\d+)/(\d+)/(\d+) errors\)")
    acc = ""
    while True:
        b = os.read(p.stdout.fileno(), 4096)
        if not b:
            break
        acc = (acc + b.decode("utf-8", "replace").replace("\b", ""))[-400:]
        ms = list(rx.finditer(acc))
        if ms:
            g = ms[-1].groups()
            print("P %s %s %s" % (g[0], g[1], int(g[2]) + int(g[3]) + int(g[4])), flush=True)
    rc = p.wait()
    if parou[0]:
        print("X", flush=True)
        return 0
    if rc != 0:
        _fim("mkfs.ext4 falhou (codigo %d). Ultima saida: %s" % (rc, re.sub(r"\s+", " ", acc)[-160:]), 5)
    try:
        r = subprocess.run(["dumpe2fs", "-b", part], capture_output=True, text=True, env=env, timeout=120)
        if r.returncode != 0:
            raise RuntimeError("dumpe2fs falhou")
        print("B %d" % len([x for x in r.stdout.split() if x.isdigit()]), flush=True)
    except Exception:
        print("N", flush=True)
    print("D", flush=True)
    return 0


def main():
    if len(sys.argv) < 2:
        _fim("uso: helper <hd|iso> ...", 2)
    action = sys.argv[1]
    if action == "hd":
        return cmd_hd(sys.argv[2:])
    if action == "iso":
        return cmd_iso(sys.argv[2:])
    _fim("acao invalida", 2)


if __name__ == "__main__":
    sys.exit(main())
