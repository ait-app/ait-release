import contextlib
import io
import os
from pathlib import Path
import stat
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import cnb_access as cnb


class CnbAccessTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.server = self.root / "custom server"
        self.server.mkdir()
        self.options = ["--ait-server-directory", str(self.server)]
        root_patch = patch.object(cnb, "ROOT", self.root)
        root_patch.start()
        self.addCleanup(root_patch.stop)

    def test_token_is_private_and_never_evaluated_as_shell(self):
        marker = self.root / "should-not-exist"
        token = f"$(touch {marker})"
        cnb.save_token(token)
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(cnb.cli_environment()["CNB_TOKEN"], token)
        self.assertFalse(marker.exists())
        self.assertEqual(stat.S_IMODE((self.root / ".env.cnb").stat().st_mode), 0o600)

    def test_environment_token_wins_and_missing_file_preserves_oauth_fallback(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertNotIn("CNB_TOKEN", cnb.cli_environment())
        cnb.save_token("file-token")
        with patch.dict(os.environ, {"CNB_TOKEN": "environment-token"}, clear=True):
            self.assertEqual(cnb.cli_environment()["CNB_TOKEN"], "environment-token")

    def test_check_uses_server_directory_and_keeps_token_out_of_arguments(self):
        cnb.save_token("fake-token")
        with patch.dict(os.environ, {}, clear=True), \
             patch.object(cnb.workspaces, "verify_checkout") as verify, \
             patch.object(cnb.shutil, "which", return_value="/usr/local/bin/cnb"), \
             patch.object(cnb.os, "chdir") as change_directory, \
             patch.object(cnb.os, "execvpe") as execute:
            cnb.main(["check", *self.options])
        verify.assert_called_once_with("ait-server", self.server)
        change_directory.assert_called_once_with(self.server)
        executable, arguments, environment = execute.call_args.args
        self.assertEqual(executable, "/usr/local/bin/cnb")
        self.assertIn("list-releases", arguments)
        self.assertIn("ait-app/ait-server", arguments)
        self.assertNotIn("fake-token", str(arguments))
        self.assertEqual(environment["CNB_TOKEN"], "fake-token")
        self.assertEqual(environment["CNB_API_ENDPOINT"], "https://api.cnb.cool")

    def test_wrong_repository_never_receives_credentials(self):
        with patch.object(cnb.workspaces, "verify_checkout", side_effect=ValueError("origin")), \
             patch.object(cnb, "cli_environment") as environment, self.assertRaises(ValueError):
            cnb.main([*self.options, "check"])
        environment.assert_not_called()

    def test_native_command_and_flags_are_preserved(self):
        arguments = ["releases", "list-releases", "--repo", "ait-app/ait-server", "--help"]
        with patch.object(cnb.workspaces, "verify_checkout"), patch.object(cnb.shutil, "which", return_value="/bin/cnb"), \
             patch.object(cnb.os, "chdir"), patch.object(cnb.os, "execvpe") as execute:
            cnb.main([*self.options, *arguments])
        self.assertEqual(execute.call_args.args[1], ["/bin/cnb", *arguments])

    def test_check_requires_an_absolute_server_path_and_configure_needs_no_workspace(self):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            cnb.main(["check"])
        with self.assertRaisesRegex(ValueError, "绝对路径"):
            cnb.main(["--ait-server-directory", ".", "check"])
        with patch.object(cnb.sys.stdin, "isatty", return_value=False), self.assertRaisesRegex(ValueError, "交互终端"):
            cnb.main(["configure"])

    def test_invalid_configuration_never_becomes_an_environment_variable(self):
        for text in ("OTHER=value\n", "CNB_TOKEN=\n", "CNB_TOKEN=one\nCNB_TOKEN=two\n"):
            (self.root / ".env.cnb").write_text(text)
            with self.subTest(text=text), patch.dict(os.environ, {}, clear=True), self.assertRaises(ValueError):
                cnb.cli_environment()


if __name__ == "__main__":
    unittest.main()
