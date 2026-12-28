"""Tests for cluster-customer-folders (SOP-141): home and project folders on the storage server, run by ./cluster
apply and the quick sync. Folders go in a temporary directory; as the test runner (not root), the owner it
sets is checked through a stand-in chown."""

import importlib.machinery
import importlib.util
import io
import json
import os
import stat
import tempfile
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.realpath(__file__))))
PATH = os.path.join(REPO, "ansible/roles/customer_storage/files/cluster-customer-folders")
loader = importlib.machinery.SourceFileLoader("cluster_customer_folders", PATH)
spec = importlib.util.spec_from_loader(loader.name, loader)
cf = importlib.util.module_from_spec(spec)
loader.exec_module(cf)


class Folders(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = os.path.join(tmp.name, "cluster")
        os.makedirs(os.path.join(self.base, "home"))
        os.makedirs(os.path.join(self.base, "projects"))
        self.skel = os.path.join(tmp.name, "skel")
        os.makedirs(self.skel)
        for name in cf.DOTFILES:
            with open(os.path.join(self.skel, name), "w") as f:
                f.write(f"# {name} from skel\n")
        # Owners as root would set them, kept on the side; the real files stay the test runner's.
        self.owners = {}
        real_chown = os.chown
        os.chown = lambda path, uid, gid: self.owners.__setitem__(os.path.realpath(path), (uid, gid))
        self.addCleanup(lambda: setattr(os, "chown", real_chown))
        real_state = cf.folder_state

        def state(path):
            s = real_state(path)
            if s and s.get("dir"):
                s["owner"] = self.owners.get(os.path.realpath(path), s["owner"])
            return s
        cf.folder_state = state
        self.addCleanup(lambda: setattr(cf, "folder_state", real_state))
        self.addCleanup(lambda: setattr(cf.plan, "__defaults__", cf.plan.__defaults__))
        cf.plan.__defaults__ = (os.path.lexists, state)
        self.want = {"base": self.base, "customers": [{"code": "c4821", "gid": 20001}],
                     "users": [{"name": "kx47", "uid": 10101, "gid": 20001}]}

    def sync(self, check=False):
        out = []
        code = cf.main(["--check"] if check else [], io.StringIO(json.dumps(self.want)), self.skel, out.append)
        return code, out

    def home(self, *parts):
        return os.path.join(self.base, "home", "kx47", *parts)

    def test_a_new_user_and_customer_get_their_folders(self):
        code, out = self.sync()
        self.assertEqual(code, 0, out)
        self.assertEqual(len(out), 6, out)      # home, three dotfiles, the link, the project folder
        self.assertEqual(stat.S_IMODE(os.stat(self.home()).st_mode), 0o700)
        self.assertEqual(self.owners[os.path.realpath(self.home())], (10101, 20001))
        for name in cf.DOTFILES:
            with open(self.home(name)) as f:
                self.assertEqual(f.read(), f"# {name} from skel\n")
            self.assertEqual(stat.S_IMODE(os.stat(self.home(name)).st_mode), 0o644)
            self.assertEqual(self.owners[os.path.realpath(self.home(name))], (10101, 20001))
        self.assertEqual(os.readlink(self.home("AGENTS.md")), "/cluster/docs/AGENTS.md")
        project = os.path.join(self.base, "projects", "c4821")
        self.assertEqual(stat.S_IMODE(os.stat(project).st_mode), 0o2770, "setgid kept after chown")
        self.assertEqual(self.owners[os.path.realpath(project)], (0, 20001))
        self.assertEqual(self.sync(), (0, []), "and then it's settled")

    def test_their_own_files_are_never_replaced(self):
        self.sync()
        with open(self.home(".bashrc"), "w") as f:
            f.write("my own\n")
        os.unlink(self.home("AGENTS.md"))
        with open(self.home("AGENTS.md"), "w") as f:
            f.write("my agent's notes\n")
        self.assertEqual(self.sync(), (0, []))
        with open(self.home(".bashrc")) as f:
            self.assertEqual(f.read(), "my own\n")
        with open(self.home("AGENTS.md")) as f:
            self.assertEqual(f.read(), "my agent's notes\n")

    def test_a_deleted_dotfile_comes_back_only_if_missing(self):
        self.sync()
        os.unlink(self.home(".bash_logout"))
        code, out = self.sync()
        self.assertEqual(out, [f"{self.home('.bash_logout')}: from /etc/skel"])

    def test_wrong_mode_or_owner_is_put_right(self):
        self.sync()
        os.chmod(self.home(), 0o755)
        self.owners[os.path.realpath(self.home())] = (0, 0)
        code, out = self.sync()
        self.assertEqual(len(out), 1)
        self.assertIn("owner 0:0 -> 10101:20001, mode 755 -> 700", out[0])
        self.assertEqual(stat.S_IMODE(os.stat(self.home()).st_mode), 0o700)

    def test_a_file_where_the_folder_should_be_fails_the_run(self):
        with open(self.home(), "w") as f:
            f.write("oops\n")
        code, out = self.sync()
        self.assertEqual(code, 1)
        self.assertIn("there's a file there, not a folder", out[-1])

    def test_check_reports_and_makes_nothing(self):
        code, out = self.sync(check=True)
        self.assertEqual((code, len(out)), (0, 6))
        self.assertFalse(os.path.exists(self.home()))

    def test_nothing_is_ever_deleted(self):
        self.sync()
        self.want["users"] = []
        self.want["customers"] = []
        self.assertEqual(self.sync(), (0, []))
        self.assertTrue(os.path.isdir(self.home()))


if __name__ == "__main__":
    unittest.main()
