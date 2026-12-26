import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import armazenamento as a  # noqa: E402


def _preparar(tmp_path, monkeypatch, conteudo=b"\x7fELF" + b"0" * 9000):
    monkeypatch.setattr(a, "HOME", tmp_path)
    monkeypatch.setattr(a, "DATA_DIR", tmp_path / ".local/share/linux-clean-space")
    monkeypatch.setattr(a, "DRY", False)
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / ".local/share"))
    binario = tmp_path / ".local/bin/descartavel"
    binario.parent.mkdir(parents=True)
    binario.write_bytes(conteudo)
    binario.chmod(0o755)
    for pasta in (".local/share/applications", ".config/autostart"):
        d = tmp_path / pasta
        d.mkdir(parents=True)
        (d / "descartavel.desktop").write_text(
            f"[Desktop Entry]\nType=Application\nName=Descartavel\nExec={binario}\n")
    (tmp_path / ".config/descartavel").mkdir()
    return binario


def test_remove_programa_atalhos_e_mantem_configuracao(tmp_path, monkeypatch):
    binario = _preparar(tmp_path, monkeypatch)
    pre = a.pre_remover_manual("descartavel.desktop")
    assert pre["ok"], pre
    assert {i["papel"] for i in pre["items"]} == {"Programa", "Atalho do menu",
                                                  "Inicia junto com o sistema", "Configurações"}
    a.remover_manual("descartavel.desktop")
    assert not binario.exists()
    assert not (tmp_path / ".config/autostart/descartavel.desktop").exists()
    assert (tmp_path / ".config/descartavel").is_dir()


def test_script_nao_e_removido(tmp_path, monkeypatch):
    binario = _preparar(tmp_path, monkeypatch, b"#!/bin/sh\n")
    assert not a.pre_remover_manual("descartavel.desktop")["ok"]
    assert binario.exists()


def test_programa_aberto_nao_e_removido(tmp_path, monkeypatch):
    binario = _preparar(tmp_path, monkeypatch)
    monkeypatch.setattr(a, "_processos_do_programa", lambda c: [1])
    assert not a.pre_remover_manual("descartavel.desktop")["ok"]
    assert binario.exists()


def test_appimage_sem_atalho_aparece_e_sai(tmp_path, monkeypatch):
    _preparar(tmp_path, monkeypatch)
    solto = tmp_path / "Downloads/Solto.AppImage"
    solto.parent.mkdir()
    solto.write_bytes(b"\x7fELF" + b"0" * 9000)
    ident = "arquivo:" + str(solto)
    assert ident in {m["id"] for m in a.parse_manual()}
    a.remover_manual(ident)
    assert not solto.exists()
