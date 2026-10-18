import contextlib
import hashlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import release_orchestrator as release
import website_release as website

SHA = "a" * 40
OLD_URL = "https://ait-release-1251719274.cos.ap-shanghai.myqcloud.com/Ait-0.1.3-macos-arm64.dmg"


def website_fixture(directory):
    files = {
        website.SITE: "export const product = { macDmgMirror: { url: '" + OLD_URL + "', version: '0.1.3', } };\n",
        website.PAGE: '<article class="download-card"><Icon name="apple"/><a class="button button-primary" href={product.latestRelease}>Mac</a></article>\n'
                      '<article class="download-card"><Icon name="terminal"/><a class="button button-dark" href={product.latestRelease}>Linux</a></article>\n',
        website.DOCS[0]: f"[国内加速下载（DMG，v0.1.3）]({OLD_URL})\n",
        website.DOCS[1]: f"[China download mirror (DMG, v0.1.3)]({OLD_URL})\n",
    }
    for name, content in files.items():
        path = directory / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
    return files


class FakeGitHub:
    def __init__(self, plan, events):
        self.events = events
        self.info = {"version": plan["version"], "releaseTag": plan["tag"], "sourceCommit": SHA,
                     "workflowRunUrl": "https://github.com/ait-app/ait/actions/runs/123"}
        self.payloads = {plan["asset"]: b"verified DMG fixture", "BUILD-INFO.json": json.dumps(self.info).encode()}
        self.payloads["SHA256SUMS"] = "".join(f"{hashlib.sha256(body).hexdigest()}  {name}\n" for name, body in self.payloads.items()).encode()
        self.value = {"tag_name": plan["tag"], "draft": True, "prerelease": False,
                      "html_url": f"https://github.com/ait-app/ait/releases/tag/{plan['tag']}",
                      "assets": [{"id": index, "name": name, "size": len(body), "digest": "sha256:" + hashlib.sha256(body).hexdigest()}
                                 for index, (name, body) in enumerate(self.payloads.items(), 1)]}
        self.corrupt = False

    def require_latest(self, version):
        pass

    def wait_ready(self, plan, source, directory, timeout, interval, progress):
        run = {"id": 123, "status": "completed", "conclusion": "success", "html_url": self.info["workflowRunUrl"]}
        progress(run)
        return self.value, run

    def publish(self, plan, value):
        if value["draft"]:
            self.events.append("publish")
            self.value["draft"] = False
            self.value["published_at"] = "2026-10-18T00:00:00Z"
        return self.value

    def download(self, tag, names, directory):
        self.events.append("download")
        for name in names:
            (directory / name).write_bytes(b"corrupt" if self.corrupt and name.endswith(".dmg") else self.payloads[name])

    def release(self, tag):
        return self.value


class ReleaseFlowTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.parent = Path(temporary.name).resolve()
        self.root = self.parent / "ait-realease"
        self.root.mkdir()
        self.ait = self.parent / "client source"
        self.web = self.parent / "website checkout"
        (self.root / "config.toml").write_text(
            '[workspaces]\nait = "../client source"\nait-server = "../server"\nait-web = "../website checkout"\n'
        )
        (self.root / "config").mkdir()
        (self.root / "config/cos.json").write_text(json.dumps(release.cos_upload.target()))
        for target in (release, release.cos_upload):
            root_patch = patch.object(target, "ROOT", self.root)
            root_patch.start()
            self.addCleanup(root_patch.stop)
        self.original = website_fixture(self.web)
        self.events = []
        self.plan = release.release_plan("0.2.0")
        self.github = FakeGitHub(self.plan, self.events)
        self.args = SimpleNamespace(version="0.2.0", source_commit=SHA, wait_seconds=30, poll_seconds=1)
        self.tag_exists = False
        self.fail_cos = False
        self.fail_build = False

    def git(self, directory, *arguments):
        if arguments == ("remote", "get-url", "origin"):
            return release.REPOS["ait" if directory == self.ait else "ait-web"] + ".git"
        if arguments[0] == "status":
            return ""
        if arguments[0] == "ls-remote":
            return f"{SHA}\trefs/tags/v0.2.0" if self.tag_exists else ""
        if arguments[0] == "push":
            self.tag_exists = True
            self.events.append("push-tag")
        if arguments[0] == "rev-parse":
            return SHA
        return ""

    def command(self, arguments, **kwargs):
        if arguments[0] == "npm":
            self.events.append(" ".join(arguments))
            if arguments == ["npm", "run", "build"]:
                if self.fail_build:
                    raise ValueError("injected website build failure")
                for language in ("zh", "en"):
                    for path in (f"dist/{language}/download/index.html", f"dist/{language}/docs/platforms/index.html"):
                        target = self.web / path
                        target.parent.mkdir(parents=True, exist_ok=True)
                        target.write_text(f'<a class="button button-primary" href="{self.plan["cos_url"]}">v0.2.0</a>')
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    def prepare(self, directory, state, plan):
        if state.get("website"):
            website.validate_current(directory, state["website"]["files"])
        else:
            state["website"] = {"base_commit": SHA, "files": website.prepare(directory, plan["version"], plan["cos_url"])}

    def cos(self, args, plan=None):
        if args.command == "check":
            return {"status": "read-access-ok"}
        self.events.append("cos")
        if self.fail_cos:
            raise ValueError("injected COS public verification failure")
        return {"status": "uploaded", **plan}

    def execute(self):
        with patch.object(release, "git", side_effect=self.git), \
             patch.object(release, "command", side_effect=self.command), \
             patch.object(release, "verify_source"), \
             patch.object(release, "prepare_website", side_effect=self.prepare), \
             patch.object(release.cos_upload, "remote_operation", side_effect=self.cos), \
             contextlib.redirect_stdout(io.StringIO()):
            return release.execute(self.args, self.github)

    def test_full_flow_publishes_then_downloads_then_mirrors_then_updates(self):
        self.assertEqual(self.plan["ait_directory"], str(self.ait))
        self.assertEqual(self.plan["website_directory"], str(self.web))
        result = self.execute()
        self.assertEqual(result["phase"], "complete")
        self.assertLess(self.events.index("publish"), self.events.index("download"))
        self.assertLess(self.events.index("download"), self.events.index("cos"))
        self.assertLess(self.events.index("cos"), self.events.index("npm ci"))
        self.assertIn('href={product.macDmgMirror.url}', (self.web / website.PAGE).read_text())
        self.assertIn('class="button button-dark" href={product.latestRelease}', (self.web / website.PAGE).read_text())
        for name in (website.SITE, *website.DOCS):
            self.assertIn(self.plan["cos_url"], (self.web / name).read_text())
        self.assertTrue(result["website"]["validated"])

    def test_cos_failure_preserves_website_and_resume_reuses_tag_and_release(self):
        self.fail_cos = True
        with self.assertRaises(ValueError):
            self.execute()
        for name, content in self.original.items():
            self.assertEqual((self.web / name).read_text(), content)
        self.fail_cos = False
        self.assertEqual(self.execute()["phase"], "complete")
        self.assertEqual(self.events.count("push-tag"), 1)
        self.assertEqual(self.events.count("publish"), 1)

    def test_corrupt_dmg_never_reaches_cos_or_website(self):
        self.github.corrupt = True
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            self.execute()
        self.assertNotIn("cos", self.events)
        self.assertEqual((self.web / website.SITE).read_text(), self.original[website.SITE])

    def test_replaced_assets_stop_resume(self):
        self.fail_cos = True
        with self.assertRaises(ValueError):
            self.execute()
        self.events.clear()
        self.github.value["assets"][0]["id"] = 999
        with self.assertRaisesRegex(ValueError, "附件已被替换"):
            self.execute()
        self.assertNotIn("cos", self.events)

    def test_website_build_failure_is_resumable_without_losing_changes(self):
        self.fail_build = True
        with self.assertRaisesRegex(ValueError, "build failure"):
            self.execute()
        self.assertIn(self.plan["cos_url"], (self.web / website.SITE).read_text())
        self.fail_build = False
        self.assertEqual(self.execute()["phase"], "complete")
        self.assertEqual(self.events.count("push-tag"), 1)

    def test_plan_is_offline_and_does_not_create_state(self):
        with patch.object(sys, "argv", ["release", "plan", "0.2.0"]), \
             patch.object(release, "command", side_effect=AssertionError("external command")), \
             contextlib.redirect_stdout(io.StringIO()):
            release.main()
        self.assertFalse((self.root / "artifacts").exists())

    def test_unexpected_local_edit_survives_a_partial_website_update(self):
        changes = website.prepare(self.web, "0.2.0", self.plan["cos_url"])
        (self.web / website.SITE).write_text(changes[website.SITE]["content"])
        (self.web / website.DOCS[0]).write_text("user edit")
        with self.assertRaises(ValueError):
            website.apply(self.web, changes)
        self.assertEqual((self.web / website.DOCS[0]).read_text(), "user edit")
        self.assertEqual((self.web / website.DOCS[1]).read_text(), self.original[website.DOCS[1]])

    def test_duplicate_checksum_and_wrong_build_source_are_rejected(self):
        line = f"{'0' * 64}  example.dmg\n"
        with self.assertRaises(ValueError):
            release.checksum_for(line + line, "example.dmg")
        with self.assertRaises(ValueError):
            release.validate_build_info({**self.github.info, "sourceCommit": "b" * 40}, self.plan, SHA)

    def test_newer_website_version_and_beta_cannot_be_overwritten(self):
        with self.assertRaises(ValueError):
            website.prepare(self.web, "0.1.2", self.plan["cos_url"])
        with self.assertRaises(ValueError):
            release.release_plan("0.2.0-beta.1")

    def test_completed_failed_workflow_stops_without_waiting_for_assets(self):
        github = release.GitHub()
        run = {"id": 2, "head_branch": "v0.2.0", "event": "push", "head_sha": SHA,
               "path": release.WORKFLOW, "status": "completed", "conclusion": "failure", "html_url": "https://github.com/ait-app/ait/actions/runs/2"}
        with patch.object(github, "release", return_value=None), \
             patch.object(github, "api", return_value={"workflow_runs": [run]}), \
             patch.object(release.time, "sleep") as sleep, self.assertRaisesRegex(ValueError, "发布构建失败"):
            github.wait_ready(self.plan, SHA, self.root, 30, 1, lambda run: None)
        sleep.assert_not_called()

    def test_draft_release_can_be_found_in_authenticated_release_list(self):
        github = release.GitHub()
        with patch.object(github, "api", side_effect=[None, [self.github.value]]):
            self.assertTrue(github.release("v0.2.0")["draft"])

    def test_real_git_website_preflight_accepts_partial_own_patch_and_preserves_other_edits(self):
        def run(*arguments, cwd=self.web):
            return subprocess.run(["git", *arguments], cwd=cwd, capture_output=True, text=True, check=True).stdout.strip()

        run("init", "-b", "main")
        run("config", "user.name", "Release Test")
        run("config", "user.email", "release-test@example.invalid")
        run("add", ".")
        run("commit", "-m", "website fixture")
        origin = self.parent / "origin.git"
        run("init", "--bare", "-b", "main", str(origin), cwd=self.parent)
        run("remote", "add", "origin", str(origin))
        run("push", "origin", "main")
        state = {}
        release.prepare_website(self.web, state, self.plan)
        (self.web / website.SITE).write_text(state["website"]["files"][website.SITE]["content"])
        release.prepare_website(self.web, state, self.plan)
        unrelated = self.web / "user-notes.txt"
        unrelated.write_text("keep this")
        with self.assertRaisesRegex(ValueError, "编排之外"):
            release.prepare_website(self.web, state, self.plan)
        self.assertEqual(unrelated.read_text(), "keep this")


if __name__ == "__main__":
    unittest.main()
