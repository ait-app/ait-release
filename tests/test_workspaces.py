from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import workspaces


class WorkspaceTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()

    def test_only_existing_absolute_directories_are_allowed(self):
        file = self.root / "file"
        file.touch()
        for invalid in (None, "", ".", "../repo", "~/repo", self.root / "missing", file):
            with self.subTest(invalid=invalid), self.assertRaisesRegex(ValueError, "--ait-web-directory"):
                workspaces.directory("ait-web", invalid)
        link = self.root / "link to workspace"
        link.symlink_to(self.root, target_is_directory=True)
        self.assertEqual(workspaces.directory("ait-web", str(link)), self.root)

    def test_only_linked_worktree_root_with_matching_origin_is_accepted(self):
        def git(*args):
            subprocess.run(["git", *args], cwd=self.root, capture_output=True, check=True)

        git("init", "-b", "main")
        git("-c", "user.name=Test", "-c", "user.email=test@example.org", "commit", "--allow-empty", "-m", "init")
        git("remote", "add", "origin", workspaces.ORIGINS["ait"] + ".git")
        linked = self.root / "Ait workspace"
        git("worktree", "add", "--detach", str(linked))
        workspaces.verify_checkout("ait", linked)
        with self.assertRaisesRegex(ValueError, "origin"):
            workspaces.verify_checkout("ait-server", linked)
        subdir = linked / "subdir"
        subdir.mkdir()
        for invalid in (self.root, subdir):
            with self.subTest(invalid=invalid), self.assertRaisesRegex(ValueError, "worktree"):
                workspaces.verify_checkout("ait", invalid)


if __name__ == "__main__":
    unittest.main()
