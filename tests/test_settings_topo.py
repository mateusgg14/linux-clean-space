import sys, unittest
from pathlib import Path
from unittest import mock
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import armazenamento as a
class SettingsTopoTest(unittest.TestCase):
    def test_sistema_info_real(self):
        with mock.patch.object(a,"_distro_info",return_value={"id":"cachyos","nome":"CachyOS","formato":"arch"}), \
             mock.patch.dict(a.os.environ,{"APPIMAGE":"/tmp/x.AppImage","XDG_CURRENT_DESKTOP":"KDE","XDG_SESSION_TYPE":"wayland"}):
            si=a.sistema_info()
        self.assertEqual(si["distro"],"CachyOS"); self.assertEqual(si["formato"],"AppImage")
        self.assertEqual(si["ambiente"],"KDE"); self.assertIn("logo",si); self.assertTrue(si["kernel"]); self.assertEqual(si["versao"],a.VERSAO)
    def test_frontend_compacto_e_recolhivel(self):
        html=a.HTML if hasattr(a,"HTML") else Path(a.__file__).read_text()
        for frag in ["sysbar","langslim","setsearch","settingsFold","/api/sistema","sysbar-row"]:
            self.assertIn(frag,html)
        self.assertIn('if(nome==="Segundo plano, análises e atualizações")return',html)
        for frag in ["setrail","SET_SYMBOLS","setsec","/api/sistema/logo","syslogo","funcionando","Aplicativo","Discos"]:
            self.assertIn(frag,html)
        self.assertNotIn("sysring",html); self.assertIn("systrack",html); self.assertIn("com defeito",html)
if __name__=="__main__": unittest.main()
