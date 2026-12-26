import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import armazenamento as a  # noqa: E402


def _atalho(home, nome, exe, extra=""):
    pasta = home / ".local/share/applications"
    pasta.mkdir(parents=True, exist_ok=True)
    (pasta / f"{nome}.desktop").write_text(
        f"[Desktop Entry]\nType=Application\nName={nome}\nExec={exe}\n{extra}", encoding="utf-8")


def test_lista_apenas_instalados_manualmente(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", "/usr/bin")
    monkeypatch.setattr(a, "HOME", tmp_path)
    binario = tmp_path / ".local/bin/we-kde-helper"
    binario.parent.mkdir(parents=True)
    binario.write_bytes(b"x" * 8192)
    binario.chmod(0o755)
    _atalho(tmp_path, "walloff", "we-kde-helper %U")
    _atalho(tmp_path, "walloff-2", str(binario))
    _atalho(tmp_path, "oculto", str(binario), "NoDisplay=true\n")
    _atalho(tmp_path, "jogo", "steam steam://rungameid/1")
    _atalho(tmp_path, "webapp", "/opt/x/chrome --app-id=abc")
    _atalho(tmp_path, "flat", "/usr/bin/flatpak run org.x.Y")
    _atalho(tmp_path, "modulo", "python3 -m algo")

    itens = {i["name"]: i for i in a.parse_manual()}

    assert set(itens) == {"walloff", "walloff-2", "modulo"}
    tamanhos = sorted([itens["walloff"]["size"], itens["walloff-2"]["size"]])
    assert tamanhos[0] == 0 and tamanhos[1] > 0  # mesmo programa conta uma vez
    assert itens["modulo"]["size"] == 0  # tamanho desconhecido
