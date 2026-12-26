import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import armazenamento as a  # noqa: E402


def _capturar(monkeypatch):
    chamadas = []
    monkeypatch.setattr(a.subprocess, "Popen",
                        lambda cmd, **kw: chamadas.append((cmd, kw)))
    monkeypatch.setattr(a, "DRY", False)
    return chamadas


def test_manual_com_atalho_abre_pelo_atalho(tmp_path, monkeypatch):
    atalho = tmp_path / "descartavel.desktop"
    atalho.write_text("[Desktop Entry]\nType=Application\nName=X\nExec=/bin/true\n")
    monkeypatch.setattr(a, "parse_manual", lambda: [
        {"id": "descartavel.desktop", "name": "X", "bin": "true",
         "path": "/bin/true", "shortcut": str(atalho), "size": 0, "icon": ""}])
    monkeypatch.setattr(a, "tem", lambda c: c == "gio")
    chamadas = _capturar(monkeypatch)
    r = a.abrir_app("manual", "descartavel.desktop")
    assert r["ok"], r
    assert chamadas[0][0] == ["gio", "launch", str(atalho)]
    assert chamadas[0][1].get("start_new_session") is True


def test_manual_appimage_solto_executa_arquivo(tmp_path, monkeypatch):
    arq = tmp_path / "Solto.AppImage"
    arq.write_bytes(b"#!/bin/sh\n")
    arq.chmod(0o755)
    monkeypatch.setattr(a, "parse_manual", lambda: [
        {"id": "arquivo:" + str(arq), "name": "Solto", "bin": arq.name,
         "path": str(arq), "shortcut": "", "size": 0, "icon": ""}])
    chamadas = _capturar(monkeypatch)
    r = a.abrir_app("manual", "arquivo:" + str(arq))
    assert r["ok"], r
    assert chamadas[0][0] == [str(arq)]


def test_manual_sem_permissao_de_execucao_nao_abre(tmp_path, monkeypatch):
    arq = tmp_path / "Solto.AppImage"
    arq.write_bytes(b"x")
    arq.chmod(0o644)
    monkeypatch.setattr(a, "parse_manual", lambda: [
        {"id": "arquivo:" + str(arq), "name": "Solto", "bin": arq.name,
         "path": str(arq), "shortcut": "", "size": 0, "icon": ""}])
    chamadas = _capturar(monkeypatch)
    r = a.abrir_app("manual", "arquivo:" + str(arq))
    assert not r["ok"] and not chamadas


def test_pacman_abre_pelo_desktop_e_dependencia_nao(monkeypatch):
    monkeypatch.setattr(a, "coletar_apps", lambda: {"pacman": [
        {"name": "firefox", "app": True, "ids": ["firefox.desktop"]},
        {"name": "libx", "app": False, "ids": []}], "flatpak": []})
    monkeypatch.setattr(a, "tem", lambda c: c == "gtk-launch")
    chamadas = _capturar(monkeypatch)
    assert a.abrir_app("pacman", "firefox")["ok"]
    assert chamadas[0][0] == ["gtk-launch", "firefox"]
    r = a.abrir_app("pacman", "libx")
    assert not r["ok"] and len(chamadas) == 1


def test_flatpak_run_com_instalacao_e_runtime_nao(monkeypatch):
    monkeypatch.setattr(a, "coletar_apps", lambda: {"pacman": [], "flatpak": [
        {"id": "org.exemplo.App", "kind": "app", "inst": "user"},
        {"id": "org.freedesktop.Platform", "kind": "runtime", "inst": "system"}]})
    monkeypatch.setattr(a, "tem", lambda c: c == "flatpak")
    chamadas = _capturar(monkeypatch)
    assert a.abrir_app("flatpak", "org.exemplo.App", "user")["ok"]
    assert chamadas[0][0] == ["flatpak", "run", "--user", "org.exemplo.App"]
    r = a.abrir_app("flatpak", "org.freedesktop.Platform", "system")
    assert not r["ok"] and len(chamadas) == 1


def test_id_inventado_e_injecao_nao_abrem(monkeypatch):
    monkeypatch.setattr(a, "parse_manual", lambda: [])
    monkeypatch.setattr(a, "coletar_apps", lambda: {"pacman": [], "flatpak": []})
    chamadas = _capturar(monkeypatch)
    for kind, ident in [("manual", "x.desktop; rm -rf ~"),
                        ("pacman", "firefox;id"),
                        ("flatpak", "org.exemplo.App;id"),
                        ("outro", "firefox")]:
        assert not a.abrir_app(kind, ident)["ok"]
    assert not chamadas


def test_dry_run_nao_abre(tmp_path, monkeypatch):
    atalho = tmp_path / "x.desktop"
    atalho.write_text("[Desktop Entry]\n")
    monkeypatch.setattr(a, "parse_manual", lambda: [
        {"id": "x.desktop", "name": "X", "bin": "x", "path": "",
         "shortcut": str(atalho), "size": 0, "icon": ""}])
    monkeypatch.setattr(a, "tem", lambda c: True)
    chamadas = _capturar(monkeypatch)
    monkeypatch.setattr(a, "DRY", True)
    r = a.abrir_app("manual", "x.desktop")
    assert r["ok"] and r["dry"] and not chamadas


def test_botao_abrir_no_frontend():
    html = a.HTML if hasattr(a, "HTML") else Path(a.__file__).read_text(encoding="utf-8")
    assert 'data-a="appopen"' in html
    assert '"/api/app-open"' in html
    assert "canOpen" in html
    # selinhos de origem continuam como estavam (sem pontinhos/legenda)
    assert "origemPills" in html and "opill" in html
