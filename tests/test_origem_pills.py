"""Selinhos de origem + caminho encurtado na lista de aplicativos."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import armazenamento as a  # noqa: E402


def test_abrir_pasta_manual_desconhecido():
    assert not a.abrir_pasta_manual("nao-existe.desktop")["ok"]


def test_abrir_pasta_manual_dry(tmp_path, monkeypatch):
    monkeypatch.setattr(a, "HOME", tmp_path)
    monkeypatch.setattr(a, "DRY", True)
    binario = tmp_path / "Programa.AppImage"
    binario.write_bytes(b"x")
    d = tmp_path / ".local/share/applications"
    d.mkdir(parents=True)
    (d / "programa.desktop").write_text(
        f"[Desktop Entry]\nType=Application\nName=Programa\nExec={binario}\n")
    res = a.abrir_pasta_manual("programa.desktop")
    assert res["ok"] and res["pasta"] == str(tmp_path), res


def test_frontend_tem_selinhos_e_caminho():
    for trecho in (".opill.op-manual", "op-appimage", "op-pacman", "op-flatpak",
                   "caminhoChip", "appcopypath", "appopenfolder",
                   "Copiar caminho", "Abrir pasta do programa"):
        assert trecho in a.HTML, trecho
