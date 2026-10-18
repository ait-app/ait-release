import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from workspace_config import load_workspaces


class WorkspaceConfigTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.config = self.root / "config.toml"

    def test_example_resolves_all_repositories_relative_to_its_location(self):
        example = Path(__file__).resolve().parents[1] / "config.toml.example"
        self.config.write_text(example.read_text())
        expected = {name: self.root.parent / name for name in ("ait", "ait-server", "ait-web")}
        self.assertEqual(load_workspaces(self.root), expected)

    def test_absolute_home_and_relative_paths_with_spaces(self):
        self.config.write_text(
            f'[workspaces]\nait = "{self.root}/absolute client"\n'
            'ait-server = "~/server checkout"\nait-web = "nested/../website checkout"\n'
        )
        paths = load_workspaces(self.root)
        self.assertEqual(paths["ait"], self.root / "absolute client")
        self.assertEqual(paths["ait-server"], Path.home() / "server checkout")
        self.assertEqual(paths["ait-web"], self.root / "website checkout")

    def test_resolution_does_not_depend_on_callers_current_directory(self):
        self.config.write_text('[workspaces]\nait = "client"\nait-server = "server"\nait-web = "web"\n')
        with patch.object(os, "getcwd", return_value="/"):
            paths = load_workspaces(self.root)
        self.assertEqual(paths["ait"], self.root / "client")

    def test_missing_config_explains_copy_command(self):
        with self.assertRaisesRegex(ValueError, "cp config.toml.example config.toml"):
            load_workspaces(self.root)

    def test_missing_empty_and_non_string_paths_are_rejected(self):
        for value in (None, '""', "42", "false", "[]"):
            content = '[workspaces]\nait-server = "server"\nait-web = "web"\n'
            if value is not None:
                content += f'ait = {value}\n'
            self.config.write_text(content)
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "workspaces.ait 必须"):
                load_workspaces(self.root)

    def test_invalid_toml_and_misspelled_projects_are_reported(self):
        for text, expected in (("[workspaces", "格式错误"), ("", r"需要 \[workspaces\]"),
                               ('[workspaces]\nait_server = "server"\n', "未知的工作区名称：ait_server")):
            self.config.write_text(text)
            with self.subTest(text=text), self.assertRaisesRegex(ValueError, expected):
                load_workspaces(self.root)


if __name__ == "__main__":
    unittest.main()
