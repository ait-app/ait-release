import contextlib
import hashlib
import io
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import release_orchestrator as release

SHA = "a" * 40
MIRROR = "https://ait-release-1251719274.cos.ap-shanghai.myqcloud.com"


class FakeGitHub:
    def __init__(self, plan, events):
        self.events = events
        self.info = {"version": plan["version"], "releaseTag": plan["tag"], "sourceCommit": SHA,
                     "workflowRunUrl": "https://github.com/ait-app/ait/actions/runs/123"}
        self.payloads = {name: f"verified {name}".encode() for name in plan["assets"]}
        self.payloads["BUILD-INFO.json"] = json.dumps(self.info).encode()
        self.payloads["SHA256SUMS"] = "".join(f"{hashlib.sha256(body).hexdigest()}  {name}\n" for name, body in self.payloads.items()).encode()
        self.value = {"tag_name": plan["tag"], "draft": True, "prerelease": False,
                      "html_url": f"https://github.com/ait-app/ait/releases/tag/{plan['tag']}",
                      "assets": [{"id": index, "name": name, "size": len(body), "digest": "sha256:" + hashlib.sha256(body).hexdigest()}
                                 for index, (name, body) in enumerate(self.payloads.items(), 1)]}
        self.corrupt = None
        self.mirror_run = None
        self.latest = None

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
            (directory / name).write_bytes(b"corrupt" if self.corrupt and name == self.corrupt else self.payloads[name])

    def release(self, tag):
        return self.value

    def mirror_failure(self, published_at):
        return self.mirror_run

    def latest_release(self):
        return self.latest


class FakeCos:
    """Public COS objects as seen by anonymous HEAD; the CI mirror fills them in."""

    def __init__(self, plan, github):
        self.plan, self.github, self.objects = plan, github, {}
        self.checks = 0
        self.mirror_after = 2

    def head(self, url):
        self.checks += 1
        if self.checks >= self.mirror_after and self.mirror_after:
            self.mirror()
        return (200, self.objects[url]) if url in self.objects else (404, {})

    def mirror(self):
        for name in self.plan["assets"]:
            sha = hashlib.sha256(self.github.payloads[name]).hexdigest()
            self.objects[self.plan["cos_urls"][name]] = {"x-cos-meta-sha256": sha, "x-cos-meta-release-version": self.plan["version"]}
        for name, source in self.plan["latest_assets"].items():
            self.objects[self.plan["cos_latest_urls"][name]] = self.objects[self.plan["cos_urls"][source]]
        self.github.latest = latest_release(self.plan, self.github, self.plan["version"])


def latest_release(plan, github, version):
    return {"body": f"copies\n<!-- ait-latest-version: {version} -->\n",
            "assets": [{"name": name, "digest": "sha256:" + hashlib.sha256(github.payloads[source]).hexdigest()}
                       for name, source in plan["latest_assets"].items()]}


class ReleaseFlowTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.parent = Path(temporary.name).resolve()
        self.root = self.parent / "ait-realease"
        self.root.mkdir()
        self.ait = self.parent / "client source"
        (self.root / "config.toml").write_text(
            '[workspaces]\nait = "../client source"\nait-server = "../server"\nait-web = "../website"\n'
        )
        (self.root / "config").mkdir()
        (self.root / "config/cos.json").write_text(json.dumps(release.cos_upload.target()))
        for target in (release, release.cos_upload):
            root_patch = patch.object(target, "ROOT", self.root)
            root_patch.start()
            self.addCleanup(root_patch.stop)
        self.events = []
        self.plan = release.release_plan("0.2.0")
        self.github = FakeGitHub(self.plan, self.events)
        self.cos = FakeCos(self.plan, self.github)
        self.args = SimpleNamespace(version="0.2.0", source_commit=SHA, wait_seconds=30, mirror_wait_seconds=30, poll_seconds=1)
        self.tag_exists = False

    def git(self, directory, *arguments):
        if arguments == ("remote", "get-url", "origin"):
            return release.ORIGIN + ".git"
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

    def execute(self):
        with patch.object(release, "git", side_effect=self.git), \
             patch.object(release, "command", return_value=SimpleNamespace(returncode=0, stdout="", stderr="")), \
             patch.object(release, "verify_source"), \
             patch.object(release, "head", side_effect=self.cos.head), \
             patch.object(release.time, "sleep"), \
             contextlib.redirect_stdout(io.StringIO()):
            return release.execute(self.args, self.github)

    def state(self):
        return json.loads((self.root / "artifacts/releases/v0.2.0/state.json").read_text())

    def test_plan_lists_versioned_and_fixed_name_downloads(self):
        self.assertEqual(self.plan["assets"], ["Ait-0.2.0-macos-arm64.dmg", "Ait-0.2.0-daemon-linux-x64.tar.gz",
                                               "Ait-0.2.0-daemon-macos-arm64.tar.gz"])
        self.assertEqual(self.plan["cos_latest_urls"]["Ait-macos-arm64.dmg"], f"{MIRROR}/Ait-macos-arm64.dmg")
        self.assertEqual(self.plan["github_latest_urls"]["Ait-daemon-linux-x64.tar.gz"],
                         "https://github.com/ait-app/ait/releases/download/latest/Ait-daemon-linux-x64.tar.gz")
        self.assertNotIn("website_directory", self.plan)

    def test_full_flow_verifies_before_publishing_then_waits_for_the_cos_mirror(self):
        result = self.execute()
        self.assertEqual(result["phase"], "complete")
        self.assertEqual(self.events, ["push-tag", "download", "publish"])
        self.assertEqual(result["cos_latest"], self.plan["cos_latest_urls"])
        self.assertEqual(result["checksums"]["Ait-0.2.0-macos-arm64.dmg"],
                         hashlib.sha256(self.github.payloads["Ait-0.2.0-macos-arm64.dmg"]).hexdigest())
        self.assertGreaterEqual(self.cos.checks, 2)

    def test_corrupt_assets_are_never_published(self):
        for corrupt in ("Ait-0.2.0-daemon-linux-x64.tar.gz", "Ait-0.2.0-macos-arm64.dmg"):
            with self.subTest(corrupt=corrupt):
                self.github.corrupt = corrupt
                with self.assertRaisesRegex(ValueError, "SHA-256"):
                    self.execute()
                self.assertNotIn("publish", self.events)
        self.assertNotIn("Ait-macos-arm64.dmg", release.release_assets(self.plan))

    def test_failed_mirror_workflow_stops_and_resume_completes_without_republishing(self):
        self.cos.mirror_after = 0
        self.github.mirror_run = {"status": "completed", "conclusion": "failure", "html_url": "https://github.com/ait-app/ait/actions/runs/9"}
        with self.assertRaisesRegex(ValueError, "最新版下载工作流失败.*runs/9.*release-latest.yml.*-f tag=v0.2.0"):
            self.execute()
        self.assertEqual(self.state()["phase"], "github-published")
        self.github.mirror_run = None
        self.cos.mirror()
        self.assertEqual(self.execute()["phase"], "complete")
        self.assertEqual(self.events.count("push-tag"), 1)
        self.assertEqual(self.events.count("publish"), 1)

    def test_cos_still_holding_the_previous_version_times_out(self):
        self.cos.mirror_after = 0
        for name, source in self.plan["latest_assets"].items():
            self.cos.objects[self.plan["cos_latest_urls"][name]] = {"x-cos-meta-release-version": "0.1.9", "x-cos-meta-sha256": "0" * 64}
        clock = iter(range(0, 1000, 20))
        with patch.object(release.time, "monotonic", side_effect=lambda: next(clock)), \
             self.assertRaisesRegex(ValueError, "等待最新版下载更新超时"):
            self.execute()

    def test_latest_release_still_on_previous_version_times_out(self):
        original = self.cos.mirror

        def cos_only():
            original()
            self.github.latest = latest_release(self.plan, self.github, "0.1.9")
        clock = iter(range(0, 1000, 20))
        with patch.object(self.cos, "mirror", side_effect=cos_only), \
             patch.object(release.time, "monotonic", side_effect=lambda: next(clock)), \
             self.assertRaisesRegex(ValueError, "等待最新版下载更新超时"):
            self.execute()

    def test_replaced_assets_stop_resume(self):
        self.cos.mirror_after = 0
        self.github.mirror_run = {"status": "completed", "conclusion": "failure", "html_url": "x"}
        with self.assertRaises(ValueError):
            self.execute()
        self.github.value["assets"][0]["id"] = 999
        with self.assertRaisesRegex(ValueError, "附件已被替换"):
            self.execute()

    def test_legacy_state_summary_omits_recorded_file_contents(self):
        state = {"phase": "complete", "website": {"files": {"a": {"content": "<small>"}}}, "server_download": {}}
        self.assertNotIn("<small>", json.dumps(release.summary(state)))

    def test_plan_is_offline_and_does_not_create_state(self):
        with patch.object(sys, "argv", ["release", "plan", "0.2.0"]), \
             patch.object(release, "command", side_effect=AssertionError("external command")), \
             patch.object(release, "head", side_effect=AssertionError("network")), \
             contextlib.redirect_stdout(io.StringIO()):
            release.main()
        self.assertFalse((self.root / "artifacts").exists())

    def test_duplicate_checksum_wrong_build_source_and_beta_are_rejected(self):
        line = f"{'0' * 64}  example.dmg\n"
        with self.assertRaises(ValueError):
            release.checksum_for(line + line, "example.dmg")
        with self.assertRaises(ValueError):
            release.validate_build_info({**self.github.info, "sourceCommit": "b" * 40}, self.plan, SHA)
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

    def test_mirror_failure_reports_only_the_newest_finished_unsuccessful_run(self):
        github = release.GitHub()
        runs = [{"id": 1, "status": "completed", "conclusion": "failure"},
                {"id": 2, "status": "in_progress", "conclusion": None}]
        with patch.object(github, "api", return_value={"workflow_runs": runs}) as api:
            self.assertIsNone(github.mirror_failure("2026-10-18T00:00:00Z"))
        self.assertIn("created=%3E%3D2026-10-18T00%3A00%3A00Z", api.call_args[0][0])
        with patch.object(github, "api", return_value={"workflow_runs": runs[:1]}):
            self.assertEqual(github.mirror_failure("2026-10-18T00:00:00Z")["id"], 1)


if __name__ == "__main__":
    unittest.main()
