import base64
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
import server_download
import website_release as website

SHA = "a" * 40
MIRROR = "https://ait-release-1251719274.cos.ap-shanghai.myqcloud.com"
OLD_URL = f"{MIRROR}/Ait-0.1.3-macos-arm64.dmg"


def daemon_doc(version, label):
    rows = "".join(
        f"| {target} | [GitHub]({website.RELEASE_DOWNLOAD}/v{version}/Ait-{version}-daemon-{target}.tar.gz)"
        f" | [COS]({MIRROR}/Ait-{version}-daemon-{target}.tar.gz) |\n"
        for target in website.DAEMON_TARGETS)
    return (f"## {label} (v{version})\n\n{rows}\n```sh\nVERSION={version}\n"
            "curl -fLO \"https://github.com/ait-app/ait/releases/download/v${VERSION}/SHA256SUMS\"\n```\n")


def website_fixture(directory):
    files = {
        website.SITE: "export const product = { macDmgMirror: { url: '" + OLD_URL + "', version: '0.1.3', } };\n",
        website.PAGE: '<article class="download-card"><Icon name="apple"/><a class="button button-primary" href={product.latestRelease}>Mac</a></article>\n'
                      '<article class="download-card"><Icon name="terminal"/><a class="button button-dark" href={product.latestRelease}>Linux</a></article>\n',
        website.DOCS[0]: f"[国内加速下载（DMG，v0.1.3）]({OLD_URL})\n",
        website.DOCS[1]: f"[China download mirror (DMG, v0.1.3)]({OLD_URL})\n",
        website.DAEMON_DOCS[0]: daemon_doc("0.1.8", "下载"),
        website.DAEMON_DOCS[1]: daemon_doc("0.1.8", "Download"),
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
                     "workflowCommit": SHA,
                     "workflowRunUrl": "https://github.com/ait-app/ait/actions/runs/123"}
        self.payloads = {name: f"verified {name}".encode() for name in release.mirrored_assets(plan)}
        self.payloads[f"Ait-{plan['version']}-linux-amd64.deb"] = b"verified linux installer"
        self.payloads["BUILD-INFO.json"] = (json.dumps(self.info, indent=2) + "\n").encode()
        updater = {"version": plan["version"], "releaseDate": "2026-10-18T00:00:00.000Z", "files": [
            {"url": name, "sha512": base64.b64encode(hashlib.sha512(body).digest()).decode(), "size": len(body)}
            for name, body in self.payloads.items() if name.endswith((".zip", ".dmg"))]}
        self.payloads["latest-mac.yml"] = json.dumps(updater).encode()
        self.payloads["SHA256SUMS"] = "".join(f"{hashlib.sha256(body).hexdigest()}  {name}\n" for name, body in self.payloads.items()).encode()
        self.value = {"tag_name": plan["tag"], "draft": True, "prerelease": False,
                      "html_url": f"https://github.com/ait-app/ait/releases/tag/{plan['tag']}",
                      "assets": [{"id": index, "name": name, "size": len(body), "digest": "sha256:" + hashlib.sha256(body).hexdigest()}
                                 for index, (name, body) in enumerate(self.payloads.items(), 1)]}
        self.corrupt = None
        self.event = "push"

    def require_latest(self, version):
        pass

    def wait_ready(self, plan, source, directory, timeout, interval, progress, installers_only=False):
        run = {"id": 123, "status": "completed", "conclusion": "success", "html_url": self.info["workflowRunUrl"],
               "event": self.event, "head_sha": SHA}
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
            (directory / name).write_bytes(b"corrupt" if self.corrupt and name.endswith(self.corrupt) else self.payloads[name])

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
        self.server = self.parent / "server"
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
        login = self.server / server_download.LOGIN
        login.parent.mkdir(parents=True)
        self.original_login = '<a class="button login-download" href="' + OLD_URL.replace("0.1.3", "0.1.4") + '"><small>v0.1.4 · Apple 芯片</small></a>\n'
        login.write_text(self.original_login)
        self.events = []
        self.uploads = []
        self.plan = release.release_plan("0.2.0")
        self.github = FakeGitHub(self.plan, self.events)
        self.args = SimpleNamespace(version="0.2.0", source_commit=SHA, wait_seconds=30, poll_seconds=1,
                                    continue_release=True)
        self.tag_exists = False
        self.tag_commit = SHA
        self.fail_cos = False
        self.fail_build = False
        self.fail_server_build = False
        self.fail_manifest = False

    def git(self, directory, *arguments):
        if arguments == ("remote", "get-url", "origin"):
            name = {self.ait: "ait", self.web: "ait-web", self.server: "ait-server"}[directory]
            return release.REPOS[name] + ".git"
        if arguments == ("branch", "--show-current"):
            return "master" if directory == self.server else "main"
        if arguments[0] == "status":
            return ""
        if arguments[0] == "ls-remote":
            return f"{self.tag_commit}\trefs/tags/v0.2.0" if self.tag_exists else ""
        if arguments[0] == "push":
            self.tag_exists = True
            self.events.append("push-tag")
        if arguments[0] == "rev-parse":
            return SHA
        return ""

    def command(self, arguments, **kwargs):
        if arguments[0] in ("npm", "npx"):
            is_server = kwargs.get("cwd") == self.server / "web"
            self.events.append(("server: " if is_server else "") + " ".join(arguments))
            if arguments == ["npm", "run", "build"]:
                if is_server:
                    if self.fail_server_build:
                        raise ValueError("injected server build failure")
                    target = self.server / "web/dist/assets/LoginView-fixture.js"
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_text(f'"{self.plan["cos_url"]}"; "v0.2.0 · Apple 芯片"')
                    return SimpleNamespace(returncode=0, stdout="", stderr="")
                if self.fail_build:
                    raise ValueError("injected website build failure")
                links = "".join(f'<a href="{link}">v0.2.0</a>' for link in website.daemon_links("0.2.0", self.plan["cos_url"]))
                for language in ("zh", "en"):
                    for path in (f"dist/{language}/download/index.html", f"dist/{language}/docs/platforms/index.html"):
                        target = self.web / path
                        target.parent.mkdir(parents=True, exist_ok=True)
                        target.write_text(f'<a class="button button-primary" href="{self.plan["cos_url"]}">v0.2.0</a>')
                    target = self.web / f"dist/{language}/docs/daemon/index.html"
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_text(links)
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
        self.uploads.append(Path(plan["file"]).name)
        if self.fail_cos:
            raise ValueError("injected COS public verification failure")
        return {"status": "uploaded", **plan}

    def manifest(self, directory, version, env_file):
        self.events.append("manifest")
        if self.fail_manifest:
            raise ValueError("injected manifest failure")
        return {"status": "published-and-verified", "version": version}

    def execute(self, source_error=None):
        with patch.object(release, "git", side_effect=self.git), \
             patch.object(release, "command", side_effect=self.command), \
             patch.object(release, "verify_source", side_effect=source_error), \
             patch.object(release, "prepare_website", side_effect=self.prepare), \
             patch.object(release.cos_upload, "remote_operation", side_effect=self.cos), \
             patch.object(release.macos_manifest, "publish", side_effect=self.manifest), \
             contextlib.redirect_stdout(io.StringIO()):
            return release.execute(self.args, self.github)

    def test_invalid_ios_source_stops_before_tag_publish_and_download(self):
        with self.assertRaisesRegex(ValueError, "iOS 版本"):
            self.execute(ValueError("iOS 版本 0.1.25 与源码预期 0.1.27 不一致"))
        self.assertEqual(self.events, [])
        self.assertEqual(self.uploads, [])
        self.assertTrue(self.github.value["draft"])
        self.assertFalse(self.tag_exists)

    def test_default_run_pauses_with_verified_draft_and_unchanged_downloads(self):
        del self.args.continue_release
        result = self.execute()
        self.assertEqual(result["phase"], "github-draft-ready")
        self.assertTrue(result["awaiting_confirmation"])
        self.assertTrue(result["github_release"]["draft"])
        self.assertIsNone(result["github_release"]["published_at"])
        self.assertEqual(result["continue_command"], "./scripts/release run 0.2.0 --continue")
        self.assertEqual(set(result["checksums"]), set(release.mirrored_assets(self.plan)))
        self.assertEqual(self.events, ["push-tag", "download"])
        self.assertEqual(self.uploads, [])
        for name, content in self.original.items():
            self.assertEqual((self.web / name).read_text(), content)
        self.assertEqual((self.server / server_download.LOGIN).read_text(), self.original_login)
        directory = self.root / "artifacts/releases/v0.2.0"
        self.assertEqual(json.loads((directory / "report.json").read_text()), result)
        self.assertEqual(release.summary(json.loads((directory / "state.json").read_text())), result)
        self.assertEqual(self.execute()["phase"], "github-draft-ready")
        self.assertTrue(self.github.value["draft"])
        self.assertEqual(self.events, ["push-tag", "download"])

    def test_continue_finalizes_verified_draft_then_runs_remaining_steps(self):
        self.args.continue_release = False
        self.execute()
        self.args.continue_release = True
        result = self.execute()
        self.assertEqual(result["phase"], "complete")
        self.assertFalse(result["github_release"]["draft"])
        self.assertFalse(result["awaiting_confirmation"])
        self.assertNotIn("continue_command", result)
        self.assertEqual(self.events.count("push-tag"), 1)
        self.assertEqual(self.events.count("download"), 1)
        self.assertEqual(self.events.count("publish"), 1)
        self.assertLess(self.events.index("download"), self.events.index("publish"))
        self.assertLess(self.events.index("publish"), self.events.index("cos"))

    def test_replaced_draft_assets_block_continuation_before_publication(self):
        self.args.continue_release = False
        self.execute()
        self.github.value["assets"][0]["id"] = 999
        self.args.continue_release = True
        with self.assertRaisesRegex(ValueError, "附件已被替换"):
            self.execute()
        self.assertTrue(self.github.value["draft"])
        self.assertNotIn("publish", self.events)
        self.assertEqual(self.uploads, [])

    def test_published_release_is_reported_truthfully_when_waiting_to_continue(self):
        self.args.continue_release = False
        self.github.value.update(draft=False, published_at="2026-10-18T00:00:00Z")
        result = self.execute()
        self.assertEqual(result["phase"], "github-published")
        self.assertFalse(result["github_release"]["draft"])
        self.assertTrue(result["awaiting_confirmation"])
        self.assertEqual(self.uploads, [])
        self.args.continue_release = True
        self.assertEqual(self.execute()["phase"], "complete")
        self.assertNotIn("publish", self.events)

    def test_full_flow_verifies_then_publishes_then_mirrors_then_updates(self):
        self.assertEqual(self.plan["ait_directory"], str(self.ait))
        self.assertEqual(self.plan["website_directory"], str(self.web))
        self.assertEqual(self.plan["server_directory"], str(self.server))
        self.assertIn("update-and-verify-ait-server-download", self.plan["steps"])
        result = self.execute()
        self.assertEqual(result["phase"], "complete")
        self.assertLess(self.events.index("download"), self.events.index("publish"))
        self.assertLess(self.events.index("publish"), self.events.index("cos"))
        self.assertLess(self.events.index("cos"), self.events.index("npm ci"))
        self.assertIn('href={product.macDmgMirror.url}', (self.web / website.PAGE).read_text())
        self.assertIn('class="button button-dark" href={product.latestRelease}', (self.web / website.PAGE).read_text())
        for name in (website.SITE, *website.DOCS):
            self.assertIn(self.plan["cos_url"], (self.web / name).read_text())
        self.assertEqual(self.uploads, list(release.mirrored_assets(self.plan)))
        self.assertLess(max(i for i, event in enumerate(self.events) if event == "cos"), self.events.index("manifest"))
        self.assertLess(self.events.index("manifest"), self.events.index("npm ci"))
        self.assertEqual(result["daemon_cos"], {name: {"status": "uploaded", "url": url, "key": "v0.2.0/" + name,
                                                       "sha256": result["checksums"][name], "size": len(self.github.payloads[name])}
                                                for name, url in self.plan["daemon_cos_urls"].items()})
        for name in website.DAEMON_DOCS:
            text = (self.web / name).read_text()
            self.assertIn("VERSION=0.2.0\n", text)
            self.assertNotIn("0.1.8", text)
            for link in website.daemon_links("0.2.0", self.plan["cos_url"]):
                self.assertIn(link, text)
        self.assertTrue(result["website"]["validated"])
        self.assertTrue(result["server_download"]["validated"])
        self.assertEqual(result["server_download"]["production_deployment"], "not-managed-by-orchestrator")
        self.assertLess(self.events.index("npm run verify"), self.events.index("server: npm ci"))
        self.assertIn(self.plan["cos_url"], (self.server / server_download.LOGIN).read_text())
        self.assertIn("v0.2.0 ·", (self.server / server_download.LOGIN).read_text())

    def prepare_rebuild(self):
        self.tag_exists = True
        self.tag_commit = "b" * 40
        self.args.resume_rebuild = True
        self.github.event = "workflow_dispatch"
        self.github.value.update(draft=False, published_at="2026-10-18T00:00:00Z")
        directory = self.root / "artifacts/releases" / self.plan["tag"]
        directory.mkdir(parents=True)
        state = {"tag": self.plan["tag"], "version": self.plan["version"], "cos_url": self.plan["cos_url"],
                 "phase": "github-published", "source_commit": SHA, "rebuild": True,
                 "tag_commit": self.tag_commit, "original_source_commit": self.tag_commit}
        release.write_json(directory / "state.json", state)
        return directory / "state.json"

    def test_published_rebuild_resumes_without_retagging_or_republishing(self):
        self.prepare_rebuild()
        self.assertEqual(self.execute()["phase"], "complete")
        self.assertNotIn("push-tag", self.events)
        self.assertNotIn("publish", self.events)
        self.assertEqual(len(self.uploads), 6)

    def test_rebuild_continuation_command_keeps_source_and_rebuild_option(self):
        self.prepare_rebuild()
        self.args.continue_release = False
        result = self.execute()
        self.assertEqual(result["continue_command"],
                         f"./scripts/release run 0.2.0 --continue --source-commit {SHA} --resume-rebuild")
        self.assertEqual(self.uploads, [])

    def test_rebuild_requires_explicit_opt_in(self):
        self.prepare_rebuild()
        self.args.resume_rebuild = False
        with self.assertRaisesRegex(ValueError, "远端标签"):
            self.execute()
        self.assertEqual(self.uploads, [])

    def test_rebuild_requires_explicit_source(self):
        self.prepare_rebuild()
        self.args.source_commit = None
        with self.assertRaisesRegex(ValueError, "远端标签"):
            self.execute()
        self.assertEqual(self.uploads, [])

    def test_rebuild_requires_recorded_original_tag(self):
        path = self.prepare_rebuild()
        state = json.loads(path.read_text())
        state["tag_commit"] = "c" * 40
        release.write_json(path, state)
        with self.assertRaisesRegex(ValueError, "远端标签"):
            self.execute()
        self.assertEqual(self.uploads, [])

    def test_rebuild_requires_recorded_rebuild_decision(self):
        path = self.prepare_rebuild()
        state = json.loads(path.read_text())
        state["rebuild"] = False
        release.write_json(path, state)
        with self.assertRaisesRegex(ValueError, "远端标签"):
            self.execute()
        self.assertEqual(self.uploads, [])

    def test_rebuild_option_cannot_create_a_tag(self):
        self.args.resume_rebuild = True
        with self.assertRaisesRegex(ValueError, "不会创建或移动标签"):
            self.execute()
        self.assertNotIn("push-tag", self.events)
        self.assertEqual(self.uploads, [])

    def test_draft_rebuild_pauses_without_retagging_or_publishing(self):
        self.prepare_rebuild()
        self.github.value.update(draft=True, published_at=None)
        self.args.continue_release = False
        result = self.execute()
        self.assertEqual(result["phase"], "github-draft-ready")
        self.assertTrue(result["awaiting_confirmation"])
        self.assertTrue(result["github_release"]["draft"])
        self.assertEqual(result["continue_command"],
                         f"./scripts/release run 0.2.0 --continue --source-commit {SHA} --resume-rebuild")
        self.assertEqual(self.events, ["download"])
        self.assertEqual(self.uploads, [])
        for name, content in self.original.items():
            self.assertEqual((self.web / name).read_text(), content)
        self.assertEqual((self.server / server_download.LOGIN).read_text(), self.original_login)

    def test_installers_only_downloads_three_files_and_preserves_draft(self):
        self.prepare_rebuild()
        self.github.value.update(draft=True, published_at=None)
        self.args.continue_release = False
        self.args.installers_only = True
        result = self.execute()
        self.assertEqual(result["phase"], "github-draft-ready")
        self.assertTrue(result["github_release"]["draft"])
        directory = self.root / "artifacts/releases" / self.plan["tag"]
        downloaded = {p.name for p in directory.iterdir() if p.name not in {"state.json", "report.json"}}
        self.assertEqual(downloaded, set(release.installer_assets(self.plan)))
        self.assertEqual(set(result["checksums"]), set(release.installer_assets(self.plan)) - {"SHA256SUMS"})
        self.assertEqual(self.events, ["download"])
        self.assertEqual(self.uploads, [])

    def test_installers_only_rejects_inconsistent_remote_build_source(self):
        self.args.continue_release = False
        self.args.installers_only = True
        for asset in self.github.value["assets"]:
            if asset["name"] == "BUILD-INFO.json":
                asset["digest"] = "sha256:" + "b" * 64
        with self.assertRaisesRegex(ValueError, "BUILD-INFO"):
            self.execute()
        self.assertNotIn("download", self.events)
        self.assertNotIn("publish", self.events)
        state = json.loads((self.root / "artifacts/releases/v0.2.0/state.json").read_text())
        self.assertEqual(state["local_download_scope"], "dmg-linux-deb-checksums")

    def test_installers_only_scope_persists_and_limits_continuation_to_github(self):
        self.args.continue_release = False
        self.args.installers_only = True
        self.execute()
        self.args.installers_only = False
        result = self.execute()
        self.assertEqual(self.events.count("download"), 1)
        self.assertIsNone(result["continue_command"])
        self.assertIn("下载范围", result["continuation_note"])
        self.args.continue_release = True
        result = self.execute()
        self.assertEqual(result["phase"], "github-published")
        self.assertTrue(result["pending_cos_artifact_source"])
        self.assertFalse(result["github_release"]["draft"])
        self.assertEqual(self.events.count("download"), 1)
        self.assertEqual(self.events.count("publish"), 1)
        self.assertEqual(self.uploads, [])

    def test_installers_only_continuation_never_uploads_incomplete_mirror(self):
        self.args.installers_only = True
        result = self.execute()
        self.assertEqual(result["phase"], "github-published")
        self.assertEqual(self.events, ["push-tag", "download", "publish"])
        self.assertEqual(self.uploads, [])
        for name, content in self.original.items():
            self.assertEqual((self.web / name).read_text(), content)
        self.assertEqual((self.server / server_download.LOGIN).read_text(), self.original_login)

    def test_required_assets_draft_prepares_cos_and_linux_without_windows(self):
        self.args.required_assets = True
        self.args.continue_release = False
        result = self.execute()
        self.assertEqual(result["phase"], "github-draft-ready")
        self.assertEqual(result["local_download_scope"], "desktop-cos-required")
        directory = self.root / "artifacts/releases" / self.plan["tag"]
        files = {p.name for p in directory.iterdir()} - {"state.json", "report.json"}
        self.assertEqual(files, set(release.required_assets(self.plan)))
        self.assertEqual(len(files), 10)
        self.assertFalse(any("windows" in name for name in files))
        self.assertEqual(self.uploads, [])

    def test_authorized_required_scope_downloads_only_missing_files(self):
        self.args.installers_only = True
        self.args.continue_release = False
        self.execute()
        self.args.required_assets = True
        with patch.object(self.github, "download", wraps=self.github.download) as download:
            result = self.execute()
        self.assertEqual(result["phase"], "github-draft-ready")
        self.assertEqual(set(download.call_args.args[1]),
                         set(release.required_assets(self.plan)) - set(release.installer_assets(self.plan)))
        self.assertEqual(len(download.call_args.args[1]), 7)
        self.args.continue_release = True
        self.assertEqual(self.execute()["phase"], "complete")
        self.assertEqual(len(self.uploads), 6)

    def test_required_scope_expansion_rejects_changed_previous_installer(self):
        self.args.installers_only = True
        self.args.continue_release = False
        self.execute()
        self.args.required_assets = True
        next(a for a in self.github.value["assets"] if a["name"] == self.plan["asset"])["id"] = 999
        with self.assertRaisesRegex(ValueError, "附件已被替换"):
            self.execute()
        self.assertNotIn("publish", self.events)
        self.assertEqual(self.uploads, [])

    def test_draft_rebuild_continues_after_explicit_confirmation(self):
        self.prepare_rebuild()
        self.github.value.update(draft=True, published_at=None)
        self.args.continue_release = False
        self.execute()
        self.args.continue_release = True
        self.assertEqual(self.execute()["phase"], "complete")
        self.assertNotIn("push-tag", self.events)
        self.assertEqual(self.events.count("publish"), 1)
        self.assertLess(self.events.index("publish"), self.events.index("cos"))
        self.assertEqual(len(self.uploads), 6)

    def test_corrupt_draft_rebuild_stops_before_publication(self):
        self.prepare_rebuild()
        self.github.value.update(draft=True, published_at=None)
        self.github.corrupt = "daemon-linux-x64.tar.gz"
        with self.assertRaisesRegex(ValueError, "SHA-256.*daemon-linux-x64"):
            self.execute()
        self.assertTrue(self.github.value["draft"])
        self.assertNotIn("push-tag", self.events)
        self.assertNotIn("publish", self.events)
        self.assertEqual(self.uploads, [])

    def test_rebuild_rejects_non_manual_workflow(self):
        self.prepare_rebuild()
        self.github.event = "push"
        with self.assertRaisesRegex(ValueError, "手动"):
            self.execute()
        self.assertEqual(self.uploads, [])

    def test_cos_failure_preserves_website_and_resume_reuses_tag_and_release(self):
        self.fail_cos = True
        with self.assertRaises(ValueError):
            self.execute()
        for name, content in self.original.items():
            self.assertEqual((self.web / name).read_text(), content)
        self.assertEqual((self.server / server_download.LOGIN).read_text(), self.original_login)
        self.fail_cos = False
        self.args.continue_release = False
        self.assertEqual(self.execute()["phase"], "complete")
        self.assertEqual(self.events.count("push-tag"), 1)
        self.assertEqual(self.events.count("publish"), 1)

    def test_corrupt_daemon_archive_never_reaches_cos_or_website(self):
        self.github.corrupt = "daemon-linux-x64.tar.gz"
        with self.assertRaisesRegex(ValueError, "SHA-256.*daemon-linux-x64"):
            self.execute()
        self.assertNotIn("publish", self.events)
        self.assertTrue(self.github.value["draft"])
        self.assertNotIn("cos", self.events)
        self.assertEqual((self.web / website.DAEMON_DOCS[0]).read_text(), self.original[website.DAEMON_DOCS[0]])

    def test_resume_rechecks_valid_cached_bytes_without_downloading_again(self):
        self.fail_cos = True
        with self.assertRaises(ValueError):
            self.execute()
        self.fail_cos = False
        self.assertEqual(self.execute()["phase"], "complete")
        self.assertEqual(self.events.count("download"), 1)

    def test_corrupt_cached_zip_is_downloaded_again_before_cos_upload(self):
        self.fail_cos = True
        with self.assertRaises(ValueError):
            self.execute()
        name = f"Ait-{self.plan['version']}-macos-arm64.zip"
        path = self.root / "artifacts/releases" / self.plan["tag"] / name
        path.write_bytes(b"corrupt cached archive")
        self.fail_cos = False
        self.assertEqual(self.execute()["phase"], "complete")
        self.assertEqual(self.events.count("download"), 2)
        self.assertEqual(path.read_bytes(), self.github.payloads[name])

    def test_missing_remote_digest_forces_a_fresh_download_on_resume(self):
        for asset in self.github.value["assets"]:
            asset.pop("digest")
        self.fail_cos = True
        with self.assertRaises(ValueError):
            self.execute()
        self.fail_cos = False
        self.assertEqual(self.execute()["phase"], "complete")
        self.assertEqual(self.events.count("download"), 2)

    def test_daemon_cos_conflict_stops_before_website_and_later_archives(self):
        def cos(args, plan=None):
            if args.command == "check":
                return {"status": "read-access-ok"}
            self.uploads.append(Path(plan["file"]).name)
            if "daemon-linux-x64" in plan["file"]:
                raise ValueError("COS 对象大小或 SHA-256 元数据不一致")
            return {"status": "uploaded", **plan}
        with patch.object(self, "cos", side_effect=cos), self.assertRaisesRegex(ValueError, "SHA-256"):
            self.execute()
        self.assertEqual(self.uploads, [*self.plan["macos_assets"], self.plan["daemon_assets"][0]])
        self.assertNotIn("manifest", self.events)
        for name, content in self.original.items():
            self.assertEqual((self.web / name).read_text(), content)

    def test_daemon_docs_follow_their_own_version_and_reject_newer_or_mixed(self):
        changes = website.prepare(self.web, "0.2.0", self.plan["cos_url"])
        self.assertIn("(v0.2.0)", changes[website.DAEMON_DOCS[1]]["content"])
        (self.web / website.DAEMON_DOCS[0]).write_text(daemon_doc("0.3.0", "下载"))
        (self.web / website.DAEMON_DOCS[1]).write_text(daemon_doc("0.3.0", "Download"))
        with self.assertRaisesRegex(ValueError, "daemon 文档已指向更新的版本"):
            website.prepare(self.web, "0.2.0", self.plan["cos_url"])
        (self.web / website.DAEMON_DOCS[1]).write_text(daemon_doc("0.1.9", "Download"))
        with self.assertRaisesRegex(ValueError, "版本不唯一"):
            website.prepare(self.web, "0.2.0", self.plan["cos_url"])
        (self.web / website.DAEMON_DOCS[1]).write_text("no download table\n")
        (self.web / website.DAEMON_DOCS[0]).write_text(daemon_doc("0.1.8", "下载").replace(MIRROR, "https://example.invalid"))
        with self.assertRaisesRegex(ValueError, "GitHub/COS 下载链接"):
            website.prepare(self.web, "0.2.0", self.plan["cos_url"])

    def test_plan_lists_daemon_archives_beside_the_dmg_mirror(self):
        self.assertEqual(self.plan["daemon_assets"], ["Ait-0.2.0-daemon-linux-x64.tar.gz", "Ait-0.2.0-daemon-macos-arm64.tar.gz"])
        self.assertEqual(self.plan["daemon_cos_urls"]["Ait-0.2.0-daemon-macos-arm64.tar.gz"],
                         f"{MIRROR}/v0.2.0/Ait-0.2.0-daemon-macos-arm64.tar.gz")
        self.assertIn(website.DAEMON_DOCS[0], self.plan["website_files"])

    def test_manifest_failure_preserves_both_download_entries(self):
        self.fail_manifest = True
        with self.assertRaisesRegex(ValueError, "manifest failure"):
            self.execute()
        for name, content in self.original.items():
            self.assertEqual((self.web / name).read_text(), content)
        self.assertEqual((self.server / server_download.LOGIN).read_text(), self.original_login)
        self.fail_manifest = False
        self.assertEqual(self.execute()["phase"], "complete")

    def test_corrupt_dmg_never_reaches_cos_or_website(self):
        self.github.corrupt = ".dmg"
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            self.execute()
        self.assertNotIn("cos", self.events)
        self.assertEqual((self.web / website.SITE).read_text(), self.original[website.SITE])
        self.assertEqual((self.server / server_download.LOGIN).read_text(), self.original_login)

    def test_server_validation_failure_prevents_complete_and_can_resume(self):
        self.fail_server_build = True
        with self.assertRaisesRegex(ValueError, "server build failure"):
            self.execute()
        state = json.loads((self.root / "artifacts/releases/v0.2.0/state.json").read_text())
        self.assertEqual(state["phase"], "server-download-updated")
        self.assertTrue(state["website"]["validated"])
        self.assertFalse(state["server_download"]["validated"])
        self.fail_server_build = False
        result = self.execute()
        self.assertEqual(result["phase"], "complete")
        self.assertTrue(result["server_download"]["validated"])
        self.assertEqual(self.events.count("push-tag"), 1)
        self.assertEqual(self.events.count("publish"), 1)

    def test_newer_server_download_stops_before_tag_or_release(self):
        login = self.server / server_download.LOGIN
        login.write_text(self.original_login.replace("0.1.4", "0.3.0"))
        with self.assertRaisesRegex(ValueError, "ait-server.*更新的版本"):
            self.execute()
        self.assertNotIn("push-tag", self.events)
        self.assertNotIn("publish", self.events)
        self.assertIn("0.3.0", login.read_text())

    def test_legacy_complete_requires_server_validation_and_can_be_resumed(self):
        self.execute()
        path = self.root / "artifacts/releases/v0.2.0/state.json"
        state = json.loads(path.read_text())
        del state["server_download"]
        path.write_text(json.dumps(state))
        result = release.summary(state)
        self.assertEqual(result["phase"], "download-links-pending")
        self.assertFalse(result["server_download"]["validated"])
        result = self.execute()
        self.assertEqual(result["phase"], "complete")
        self.assertTrue(result["server_download"]["validated"])
        self.assertEqual(self.events.count("push-tag"), 1)

    def test_summary_does_not_disclose_recorded_file_contents(self):
        self.execute()
        state = json.loads((self.root / "artifacts/releases/v0.2.0/state.json").read_text())
        result = release.summary(state)
        self.assertEqual(result["server_download"]["files"], list(server_download.FILES))
        self.assertNotIn("<small>", json.dumps(result))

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
        self.assertLess(self.plan["steps"].index("pause-before-finalize"),
                        self.plan["steps"].index("finalize-github-release"))

    def test_cli_requires_explicit_continue_flag(self):
        for flags, expected in (([], False), (["--continue"], True)):
            with self.subTest(flags=flags), \
                 patch.object(sys, "argv", ["release", "run", "0.2.0", *flags]), \
                 patch.object(release, "execute", return_value={}) as execute, \
                 contextlib.redirect_stdout(io.StringIO()):
                release.main()
            self.assertEqual(execute.call_args.args[0].continue_release, expected)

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

    def test_installers_only_waits_without_downloading_build_info(self):
        github = release.GitHub()
        run = {"id": 123, "head_branch": "main", "event": "workflow_dispatch", "head_sha": SHA,
               "path": release.WORKFLOW, "status": "completed", "conclusion": "success",
               "html_url": self.github.info["workflowRunUrl"]}
        with patch.object(github, "release", return_value=self.github.value), \
             patch.object(github, "api", return_value={"workflow_runs": [run]}), \
             patch.object(github, "download") as download:
            actual, _ = github.wait_ready(self.plan, SHA, self.root, 30, 1, lambda run: None, installers_only=True)
        download.assert_not_called()
        self.assertTrue(actual["draft"])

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
