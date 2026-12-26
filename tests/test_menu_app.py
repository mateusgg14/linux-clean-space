"""Sem botao ... nos apps (pedido do Mateus): so Abrir e Desinstalar."""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import armazenamento as a  # noqa: E402

def test_sem_menu_tres_pontos():
    for marker in ("appmenu", "appMenu", "app-menu", "moreBtn", "⋯",
                   "positionAppMenu", "closeAppMenu"):
        assert marker not in a.HTML, marker

def test_abrir_e_desinstalar_continuam():
    assert 'data-a="appopen"' in a.HTML or 'data-a=\\"appopen\\"' in a.HTML
    assert "uninstall" in a.HTML
