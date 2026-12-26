import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import armazenamento as a  # noqa: E402


def _preparar(tmp_path, monkeypatch, origem):
    monkeypatch.setattr(a, "HOME", tmp_path)
    monkeypatch.setattr(a, "DATA_DIR", tmp_path / ".local/share/linux-clean-space")
    monkeypatch.setattr(a, "DRY", False)
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / ".local/share"))
    binario = tmp_path / ".local/bin/descartavel"
    binario.parent.mkdir(parents=True)
    shutil.copy(origem, binario)
    binario.chmod(0o755)
    d = tmp_path / ".local/share/applications"
    d.mkdir(parents=True)
    (d / "descartavel.desktop").write_text(
        f"[Desktop Entry]\nType=Application\nName=Descartavel\nExec={binario}\n")
    return binario


def test_fechar_e_continuar_com_processo_descartavel(tmp_path, monkeypatch):
    binario = _preparar(tmp_path, monkeypatch, shutil.which("sleep"))
    proc = subprocess.Popen([str(binario), "60"])
    try:
        pre = a.pre_remover_manual("descartavel.desktop")
        assert not pre["ok"] and pre["aberto"], pre
        assert proc.pid in {x["pid"] for x in pre["processos"]}
        res = a.fechar_manual("descartavel.desktop", espera=3)
        assert res["ok"], res
        assert proc.wait(timeout=5) is not None
        assert a.pre_remover_manual("descartavel.desktop")["ok"]
    finally:
        if proc.poll() is None:
            proc.kill()


def test_travado_so_forca_com_confirmacao(tmp_path, monkeypatch):
    binario = _preparar(tmp_path, monkeypatch, sys.executable)
    proc = subprocess.Popen([str(binario), "-c",
                             "import signal,time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(60)"])
    try:
        time.sleep(0.5)
        res = a.fechar_manual("descartavel.desktop", espera=0.5)
        assert not res["ok"] and res["travado"], res
        assert proc.poll() is None
        res = a.fechar_manual("descartavel.desktop", forcar=True, espera=3)
        assert res["ok"], res
        assert proc.wait(timeout=5) is not None
    finally:
        if proc.poll() is None:
            proc.kill()
