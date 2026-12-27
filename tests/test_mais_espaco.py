"""Mais espaço sem apagar o importante: kernels/snapshots/containers."""
import os, sys, tempfile, unittest
from pathlib import Path
from unittest import mock
REPO = Path(__file__).resolve().parents[1]
if "armazenamento" not in sys.modules:
    os.environ["HOME"] = tempfile.mkdtemp(prefix="lcs-mais-")
sys.path.insert(0, str(REPO / "src"))
import armazenamento as backend

class MaisEspacoTests(unittest.TestCase):
    def test_dois_kernels_nada_remove(self):
        k={"linux-cachyos":"7.4","linux-cachyos-lts":"6.18"}
        self.assertEqual(backend._kernels_extras(k,"linux-cachyos"),[])
    def test_tres_kernels_mantem_uso_e_lts(self):
        k={"linux":"7.0","linux-lts":"6.12","linux-zen":"7.0z"}
        self.assertEqual(backend._kernels_extras(k,"linux-zen"),["linux"])
    def test_kernel_protegido_fica(self):
        k={"linux":"7.0","linux-lts":"6.12","linux-zen":"7.0z"}
        self.assertEqual(backend._kernels_extras(k,"linux-zen",protegidos={"linux"}),[])
    def test_snapshots_mantem_dois_recentes_e_zero(self):
        self.assertEqual(backend._snapshots_removiveis([0,1,2,3,4]),[1,2])
        self.assertEqual(backend._snapshots_removiveis([0,1,2]),[])
    def test_categorias_confira_fora_rapida(self):
        for cat in (backend.KernelsAntigosCat(),backend.SnapshotsCat(),backend.ContainersCat("docker")):
            self.assertEqual(cat.risco,"confira",cat.key)
    def test_snapshots_dry_nao_pede_root(self):
        with mock.patch.object(backend,"DRY",True), mock.patch.object(backend,"como_root") as root:
            self.assertEqual(backend.SnapshotsCat().limpar(),0); root.assert_not_called()
    def test_containers_so_imagens_sem_volumes(self):
        with mock.patch.object(backend,"DRY",False), mock.patch.object(backend.subprocess,"run") as run:
            run.return_value.returncode=0
            backend.ContainersCat("podman").limpar()
            cmd=run.call_args[0][0]
            self.assertEqual(cmd,["podman","image","prune","-f"])
            self.assertNotIn("volume",cmd)
if __name__=="__main__":
    unittest.main()
