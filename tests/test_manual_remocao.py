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


def test_script_remove_script_e_atalhos_mantem_configuracao(tmp_path, monkeypatch):
    binario = _preparar(tmp_path, monkeypatch, b"#!/usr/bin/env python3\nprint(1)\n")
    pre = a.pre_remover_manual("descartavel.desktop")
    assert pre["ok"] and pre["script"], pre
    assert {i["papel"] for i in pre["items"]} == {"Script do programa", "Atalho do menu",
                                                  "Inicia junto com o sistema", "Configurações"}
    assert any("outros arquivos" in x.lower() for x in pre["avisos"])
    assert not [i for i in pre["items"] if i["papel"] == "Configurações"][0]["marcado"]
    a.remover_manual("descartavel.desktop")
    assert not binario.exists()
    assert not (tmp_path / ".local/share/applications/descartavel.desktop").exists()
    assert not (tmp_path / ".config/autostart/descartavel.desktop").exists()
    assert (tmp_path / ".config/descartavel").is_dir()
    assert (tmp_path / ".local/share/Trash/files/descartavel").exists()


def test_script_compartilhado_por_outro_atalho_bloqueia(tmp_path, monkeypatch):
    binario = _preparar(tmp_path, monkeypatch, b"#!/bin/sh\necho oi\n")
    (tmp_path / ".local/share/applications/outro.desktop").write_text(
        f"[Desktop Entry]\nType=Application\nName=Outro Programa\nExec={binario}\n")
    pre = a.pre_remover_manual("descartavel.desktop")
    assert not pre["ok"] and "Outro Programa" in pre["error"], pre
    assert binario.exists()


def test_script_aberto_nao_e_removido(tmp_path, monkeypatch):
    binario = _preparar(tmp_path, monkeypatch, b"#!/bin/sh\nsleep 60\n")
    monkeypatch.setattr(a, "_processos_do_programa", lambda c: [1])
    pre = a.pre_remover_manual("descartavel.desktop")
    assert not pre["ok"] and pre["aberto"], pre
    assert binario.exists()


def test_link_para_script_so_remove_o_link(tmp_path, monkeypatch):
    monkeypatch.setattr(a, "HOME", tmp_path)
    monkeypatch.setattr(a, "DATA_DIR", tmp_path / ".local/share/linux-clean-space")
    monkeypatch.setattr(a, "DRY", False)
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / ".local/share"))
    alvo = tmp_path / ".local/share/outro/real.sh"
    alvo.parent.mkdir(parents=True)
    alvo.write_text("#!/bin/sh\necho oi\n")
    alvo.chmod(0o755)
    link = tmp_path / ".local/bin/descartavel"
    link.parent.mkdir(parents=True)
    link.symlink_to(alvo)
    d = tmp_path / ".local/share/applications"
    d.mkdir(parents=True)
    (d / "descartavel.desktop").write_text(
        f"[Desktop Entry]\nType=Application\nName=Descartavel\nExec={link}\n")
    pre = a.pre_remover_manual("descartavel.desktop")
    assert pre["ok"] and pre["script"], pre
    assert str(alvo) not in {i["path"] for i in pre["items"]}
    assert any("link" in x.lower() for x in pre["avisos"])
    a.remover_manual("descartavel.desktop")
    assert not link.exists() and alvo.exists()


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


def test_manual_fora_da_home_em_disco_do_usuario(tmp_path, monkeypatch):
    home = tmp_path / "home"; disco = tmp_path / "mnt" / "hd2"
    appdir = disco / "documentos" / "meu-app"; appdir.mkdir(parents=True)
    (appdir / "pyproject.toml").write_text("[project]\nname='meu-app'\n")
    (appdir / "src").mkdir(); (appdir / "src" / "main.py").write_text("print(1)\n")
    run = appdir / "run.sh"; run.write_text("#!/bin/sh\necho oi\n"); run.chmod(0o755)
    atalhos = home / ".local/share/applications"; atalhos.mkdir(parents=True)
    (atalhos / "meu-app.desktop").write_text(
        f"[Desktop Entry]\nType=Application\nName=Meu App\nExec={run}\n")
    monkeypatch.setattr(a, "HOME", home)
    monkeypatch.setattr(a, "DATA_DIR", home / ".local/share/linux-clean-space")
    monkeypatch.setattr(a, "DRY", False)
    monkeypatch.setattr(a, "_montagem_e_tipo", lambda path: ("/mnt/hd2", "btrfs"))
    pre = a.pre_remover_manual("meu-app.desktop")
    assert pre["ok"] and pre["fora_home"] and pre["confirmacao_forte"], pre
    assert str(appdir) in {i["path"] for i in pre["items"]}
    assert any("fora da sua pasta pessoal" in x for x in pre["avisos"])
    try:
        a.remover_manual("meu-app.desktop")
        raise AssertionError("sem confirmação forte não pode remover")
    except RuntimeError as e:
        assert "fora da sua pasta pessoal" in str(e)
    assert appdir.exists()
    a.remover_manual("meu-app.desktop", confirmou_fora_home=True)
    assert not appdir.exists()
    assert not (atalhos / "meu-app.desktop").exists()


def test_fora_da_home_sistema_e_compartilhado_bloqueia(tmp_path, monkeypatch):
    assert not a._disco_do_usuario("/usr/bin/python3")
    assert not a._disco_do_usuario("/home/outro/app/run.sh")
    pasta = tmp_path / "mnt" / "hd2" / "app"; pasta.mkdir(parents=True)
    run = pasta / "run.sh"; run.write_text("#!/bin/sh\n"); run.chmod(0o777); pasta.chmod(0o777)
    monkeypatch.setattr(a, "_montagem_e_tipo", lambda path: ("/mnt/hd2", "btrfs"))
    assert not a._disco_do_usuario(str(run))
