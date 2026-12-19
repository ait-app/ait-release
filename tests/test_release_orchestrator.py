import base64
import contextlib
import hashlib
import io
import json
from pathlib import Path
import shlex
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
import promotion_evidence
import release_delivery

SHA = "a" * 40
MIRROR = "https://ait-release-1251719274.cos.ap-shanghai.myqcloud.com"
OLD_URL = f"{MIRROR}/Ait-0.1.3-macos-arm64.dmg"
EVIDENCE_NOTES = (f"## 覆盖率实测（本版源码）\n\n源码 commit {SHA}。\n\n"
                  "## 生产协议验收\n\n中心声明六项 Hub feature。\n")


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
    def __init__(self, plan, events, extra=()):
        self.events = events
        self.info = {"version": plan["version"], "releaseTag": plan["tag"], "sourceCommit": SHA,
                     "workflowCommit": SHA,
                     "workflowRunUrl": "https://github.com/ait-app/ait/actions/runs/123"}
        self.payloads = {name: f"verified {name}".encode() for name in release.mirrored_assets(plan)}
        self.payloads[f"Ait-{plan['version']}-linux-amd64.deb"] = b"verified linux installer"
        for name in extra:
            self.payloads[name] = f"verified {name}".encode()
        self.payloads["BUILD-INFO.json"] = (json.dumps(self.info, indent=2) + "\n").encode()
        updater = {"version": plan["version"], "releaseDate": "2026-10-18T00:00:00.000Z", "files": [
            {"url": name, "sha512": base64.b64encode(hashlib.sha512(body).digest()).decode(), "size": len(body)}
            for name, body in self.payloads.items() if name.endswith((".zip", ".dmg"))]}
        self.payloads["latest-mac.yml"] = json.dumps(updater).encode()
        self.payloads["SHA256SUMS"] = "".join(f"{hashlib.sha256(body).hexdigest()}  {name}\n" for name, body in self.payloads.items()).encode()
        self.value = {"tag_name": plan["tag"], "draft": True, "prerelease": False, "body": EVIDENCE_NOTES,
                      "html_url": f"https://github.com/ait-app/ait/releases/tag/{plan['tag']}",
                      "assets": [{"id": index, "name": name, "size": len(body), "digest": "sha256:" + hashlib.sha256(body).hexdigest()}
                                 for index, (name, body) in enumerate(self.payloads.items(), 1)]}
        self.event = "push"
        self.latest = None
        self.downloads = []
        self.active = []
        # ADR-334: the mirror runs in cos-upload.yml, which release.yml only dispatches.
        self.upload_runs = [{"id": 456, "status": "completed", "conclusion": "success", "run_attempt": 1,
                             "display_title": f"Upload {plan['tag']} to COS", "head_branch": plan["tag"],
                             "event": "workflow_dispatch",
                             "html_url": "https://github.com/ait-app/ait/actions/runs/456"}]
        self.mirror_job = {"id": 77, "status": "completed", "conclusion": "success",
                           "url": "https://github.com/ait-app/ait/actions/runs/456/job/77", "run_attempt": 1}
        self.inline_cos = False

    def tamper(self, suffix):
        """The uploaded asset differs from what SHA256SUMS lists."""
        for asset in self.value["assets"]:
            if asset["name"].endswith(suffix):
                asset["digest"] = "sha256:" + "0" * 64

    def require_latest(self, version):
        if self.latest and website.stable_version(self.latest.removeprefix("v")) > website.stable_version(version):
            raise ValueError("GitHub 已有更新的正式版")
        return {"tag_name": self.latest} if self.latest else None

    def wait_ready(self, plan, source, directory, timeout, interval, progress, *, rebuild=False):
        run = {"id": 123, "status": "completed", "conclusion": "success", "html_url": self.info["workflowRunUrl"],
               "event": self.event, "head_sha": SHA}
        progress(run)
        return self.value, run

    def finalize(self, plan, value):
        self.require_latest(plan["version"])
        if value["draft"] or value["prerelease"] or self.latest != plan["tag"]:
            self.events.append("github-finalize")
            self.value["draft"] = False
            self.value["prerelease"] = False
            self.value["published_at"] = "2026-10-18T00:00:00Z"
            self.latest = plan["tag"]
        return self.value

    def api(self, endpoint, missing=False):
        if not endpoint.startswith("actions/runs/"):
            raise AssertionError(f"unexpected API call: {endpoint}")
        return {"id": 123, "status": "completed", "conclusion": "success", "run_attempt": 1,
                "html_url": self.info["workflowRunUrl"]}

    def job(self, run, name):
        absent = {"status": "absent", "run_id": run["id"], "run_url": run.get("html_url"),
                  "note": f"该运行没有 {name} 作业。"}
        if name != release.COS_JOB:
            return {"id": 78, "status": "completed", "conclusion": "success", "run_attempt": 1,
                    "url": f"https://github.com/ait-app/ait/actions/runs/{run['id']}/job/78",
                    "run_id": run["id"], "run_url": run.get("html_url")}
        if (run["id"] == 123 and not self.inline_cos) or self.mirror_job.get("status") == "absent":
            return absent
        return {**self.mirror_job, "run_id": run["id"], "run_url": run.get("html_url")}

    def cos_job(self, run):
        return self.job(run, release.COS_JOB)

    def cos_upload_runs(self, tag):
        return [dict(run) for run in self.upload_runs if run.get("display_title") == f"Upload {tag} to COS"]

    def wait_cos_upload(self, plan, timeout, interval, progress):
        runs = self.cos_upload_runs(plan["tag"])
        if not runs:
            raise ValueError(f"未找到 {plan['tag']} 的 Upload to COS 运行；" + release.cos_upload_hint(plan))
        run = runs[0]
        progress(run)
        if run["status"] == "completed" and run.get("conclusion") != "success":
            raise ValueError(f"ait 的 COS 上传运行失败：{run.get('html_url')}。" + release.cos_upload_hint(plan, run))
        return run

    def active_cos_writers(self):
        return list(self.active)

    def download(self, tag, names, directory):
        self.events.append("download")
        self.downloads.extend(names)
        for name in names:
            (directory / name).write_bytes(self.payloads[name])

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
        self.ait.mkdir()
        self.ait_options = ["--ait-directory", str(self.ait)]
        self.stable_options = [*self.ait_options, "--ait-web-directory", str(self.web),
                               "--ait-server-directory", str(self.server)]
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
        self.cos_checks = []
        self.plan = release.release_plan("0.2.0", ait_directory=self.ait)
        self.github = FakeGitHub(self.plan, self.events)
        self.args = SimpleNamespace(version="0.2.0", source_commit=SHA, wait_seconds=30, poll_seconds=1,
                                    continue_release=False, ait_directory=self.ait)
        self.tag_exists = False
        self.tag_commit = SHA
        self.fail_cos = False
        self.fail_cos_names = set()
        self.fail_build = False
        self.fail_server_build = False
        self.fail_beta = False
        self.beta_status = "published-and-verified"
        self.fail_manifest = False
        self.published_with = None
        self.evidence = True
        self.stable_check = {"stable_version": "0.1.9", "status": "promotion-needed"}

    def git(self, directory, *arguments):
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

    def cos(self, args, plan=None, *, public=True):
        if args.command == "check":
            self.events.append("cos-credentials")
            return {"status": "read-access-ok"}
        raise AssertionError("the orchestrator no longer uploads to COS")

    def public_check(self, item):
        name = item["key"].rsplit("/", 1)[-1]
        self.events.append("cos-check")
        self.cos_checks.append(name)
        self.assertNotIn("file", item)
        self.assertEqual(item["url"], f"https://download.aitapp.cn/v0.2.0/{name}")
        self.assertEqual(item["sha256"], hashlib.sha256(self.github.payloads[name]).hexdigest())
        self.assertEqual(item["size"], len(self.github.payloads[name]))
        if self.fail_cos or name in self.fail_cos_names:
            raise ValueError(f"injected COS public verification failure: {name}")

    def verify_beta(self, directory, version, verified):
        self.events.append("beta-check")
        self.assertEqual(list(verified), list(release.mirrored_assets(self.plan)))
        self.assertTrue((directory / "latest-mac.yml").is_file())
        if self.fail_beta:
            raise ValueError("COS beta 通道仍为 0.1.9，尚未指向 0.2.0。")
        return {"status": self.beta_status, "url": "https://download.aitapp.cn/latest-macos.json",
                "beta": version, "stable": "0.1.9"}

    def manifest(self, directory, version, env_file, *, channel="latest", verified=None):
        self.events.append("manifest:" + channel)
        self.published_with = verified
        if self.fail_manifest:
            raise ValueError("injected manifest failure")
        return {"status": "published-and-verified", "version": version, "channel": channel}

    def installer_downloads(self):
        return [name for name in self.github.downloads if name not in release.METADATA]

    def deliver_website(self, *args):
        self.events.append('website-deploy')
        return {'verified': True}

    def deliver_server(self, *args):
        self.events.append('server-online')
        return {'verified': True}

    def execute(self, source_error=None, *, promote=False):
        with patch.object(release, "git", side_effect=self.git), \
             patch.object(release, "command", side_effect=self.command), \
             patch.object(release, "verify_source", side_effect=source_error), \
             patch.object(release.workspaces, "verify_checkout") as verify_checkout, \
             patch.object(release.cos_upload, "remote_operation", side_effect=self.cos), \
             patch.object(release.cos_upload, "check_public_url", side_effect=self.public_check), \
             patch.object(release.macos_manifest, "verify_beta", side_effect=self.verify_beta), \
             patch.object(release.macos_manifest, "check_stable", return_value=self.stable_check), \
             patch.object(release.macos_manifest, "publish", side_effect=self.manifest), \
             patch.object(release_delivery, "publish_website", side_effect=self.deliver_website), \
             patch.object(release_delivery, "verify_server", side_effect=self.deliver_server), \
             contextlib.redirect_stdout(io.StringIO()):
            if promote and self.evidence:
                path = self.root / "artifacts/releases/v0.2.0" / promotion_evidence.EVIDENCE_FILE
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("# v0.2.0 覆盖率实测与生产协议验收证据\n\n" + f"源码 commit {SHA}\n" + "证据 " * 400)
            if promote:
                args = SimpleNamespace(**vars(self.args), ait_web_directory=self.web, ait_server_directory=self.server)
                result = release.promote(args, self.github)
                self.assertEqual([call.args for call in verify_checkout.call_args_list],
                                 [("ait", self.args.ait_directory), ("ait-web", self.web), ("ait-server", self.server)])
            else:
                result = release.execute(self.args, self.github)
                verify_checkout.assert_called_once_with("ait", self.args.ait_directory)
            return result

    def test_invalid_ios_source_stops_before_tag_publish_and_download(self):
        with self.assertRaisesRegex(ValueError, "iOS 版本"):
            self.execute(ValueError("iOS 版本 0.1.25 与源码预期 0.1.27 不一致"))
        self.assertEqual(self.events, [])
        self.assertEqual(self.cos_checks, [])
        self.assertTrue(self.github.value["draft"])
        self.assertFalse(self.tag_exists)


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


    def test_rebuild_requires_explicit_opt_in(self):
        self.prepare_rebuild()
        self.args.resume_rebuild = False
        with self.assertRaisesRegex(ValueError, "远端标签"):
            self.execute()
        self.assertEqual(self.cos_checks, [])


    def test_rebuild_requires_explicit_source(self):
        self.prepare_rebuild()
        self.args.source_commit = None
        with self.assertRaisesRegex(ValueError, "远端标签"):
            self.execute()
        self.assertEqual(self.cos_checks, [])


    def test_rebuild_requires_recorded_original_tag(self):
        path = self.prepare_rebuild()
        state = json.loads(path.read_text())
        state["tag_commit"] = "c" * 40
        release.write_json(path, state)
        with self.assertRaisesRegex(ValueError, "远端标签"):
            self.execute()
        self.assertEqual(self.cos_checks, [])


    def test_rebuild_requires_recorded_rebuild_decision(self):
        path = self.prepare_rebuild()
        state = json.loads(path.read_text())
        state["rebuild"] = False
        release.write_json(path, state)
        with self.assertRaisesRegex(ValueError, "远端标签"):
            self.execute()
        self.assertEqual(self.cos_checks, [])


    def test_rebuild_option_cannot_create_a_tag(self):
        self.args.resume_rebuild = True
        with self.assertRaisesRegex(ValueError, "不会创建或移动标签"):
            self.execute()
        self.assertNotIn("push-tag", self.events)
        self.assertEqual(self.cos_checks, [])


    def test_corrupt_draft_rebuild_stops_before_publication(self):
        self.prepare_rebuild()
        self.github.value.update(draft=True, published_at=None)
        self.github.tamper("daemon-linux-x64.tar.gz")
        with self.assertRaisesRegex(ValueError, "SHA-256.*daemon-linux-x64"):
            self.execute()
        self.assertTrue(self.github.value["draft"])
        self.assertNotIn("push-tag", self.events)
        self.assertNotIn("github-finalize", self.events)
        self.assertEqual(self.cos_checks, [])


    def test_rebuild_rejects_non_manual_workflow(self):
        self.prepare_rebuild()
        self.github.event = "push"
        with self.assertRaisesRegex(ValueError, "手动"):
            self.execute()
        self.assertEqual(self.cos_checks, [])


    def test_cos_failure_preserves_website_and_resume_reuses_tag_and_release(self):
        self.fail_cos = True
        with self.assertRaisesRegex(ValueError, "gh run rerun 456 --repo ait-app/ait"):
            self.execute()
        for name, content in self.original.items():
            self.assertEqual((self.web / name).read_text(), content)
        self.assertEqual((self.server / server_download.LOGIN).read_text(), self.original_login)
        self.assertNotIn("beta-check", self.events)
        self.fail_cos = False
        self.assertEqual(self.execute()["phase"], "release-complete")
        self.assertEqual(self.events.count("push-tag"), 1)
        self.assertEqual(self.events.count("github-finalize"), 1)

    def test_tampered_asset_never_reaches_publication_or_cos_checks(self):
        for suffix in ("daemon-linux-x64.tar.gz", ".dmg", "linux-amd64.deb"):
            with self.subTest(suffix=suffix):
                self.setUp()
                self.github.tamper(suffix)
                with self.assertRaisesRegex(ValueError, "SHA-256|SHA256SUMS"):
                    self.execute()
                self.assertNotIn("github-finalize", self.events)
                self.assertTrue(self.github.value["draft"])
                self.assertEqual(self.cos_checks, [])
                self.assertEqual((self.web / website.DAEMON_DOCS[0]).read_text(), self.original[website.DAEMON_DOCS[0]])

    def test_run_never_downloads_installers_or_needs_cos_credentials(self):
        self.assertEqual(self.execute()["phase"], "release-complete")
        self.assertEqual(self.execute()["phase"], "release-complete")
        self.assertEqual(self.installer_downloads(), [])
        self.assertEqual(sorted(set(self.github.downloads)), sorted(release.METADATA))
        self.assertNotIn("cos-credentials", self.events)
        directory = self.root / "artifacts/releases/v0.2.0"
        self.assertFalse(any((directory / name).exists() for name in release.mirrored_assets(self.plan)))

    def test_missing_remote_digest_stops_before_publication(self):
        for asset in self.github.value["assets"]:
            if asset["name"].endswith(".zip"):
                asset.pop("digest")
        with self.assertRaisesRegex(ValueError, "digest"):
            self.execute()
        self.assertNotIn("github-finalize", self.events)
        self.assertEqual(self.cos_checks, [])

    def test_daemon_cos_mismatch_stops_before_beta_check_and_later_archives(self):
        self.fail_cos_names = {self.plan["daemon_assets"][0]}
        with self.assertRaisesRegex(ValueError, "daemon-linux-x64"):
            self.execute()
        self.assertEqual(self.cos_checks, [*self.plan["macos_assets"], self.plan["daemon_assets"][0]])
        self.assertNotIn("beta-check", self.events)
        state = json.loads((self.root / "artifacts/releases/v0.2.0/state.json").read_text())
        self.assertNotEqual(state["phase"], "release-complete")
        for name, content in self.original.items():
            self.assertEqual((self.web / name).read_text(), content)

    def test_daemon_docs_follow_their_own_version_and_reject_newer_or_mixed(self):
        changes = website.prepare(self.web, "0.2.0", self.plan["cos_url"])
        self.assertIn("(v0.2.0)", changes[website.DAEMON_DOCS[1]]["content"])
        self.assertTrue(self.plan["cos_url"].startswith("https://download.aitapp.cn/v0.2.0/"))
        for name in (website.SITE, *website.DOCS, *website.DAEMON_DOCS):
            self.assertNotIn("myqcloud.com", changes[name]["content"], name)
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


    def test_beta_channel_failure_names_the_upload_run_and_resume_completes(self):
        self.github.mirror_job.update(conclusion="failure")
        self.fail_beta = True
        with self.assertRaisesRegex(ValueError, "COS 上传运行：failure .*runs/456"):
            self.execute()
        for name, content in self.original.items():
            self.assertEqual((self.web / name).read_text(), content)
        self.assertEqual((self.server / server_download.LOGIN).read_text(), self.original_login)
        self.fail_beta = False
        self.github.mirror_job.update(conclusion="success", run_attempt=2)
        result = self.execute()
        self.assertEqual(result["phase"], "release-complete")
        self.assertEqual(result["beta_delivery"]["ci_job"]["run_attempt"], 2)

    def test_workflow_without_cos_job_explains_how_to_rebuild(self):
        self.github.mirror_job = {"status": "absent"}
        self.fail_beta = True
        with self.assertRaisesRegex(ValueError, "publish-macos --channel beta") as caught:
            self.execute()
        self.assertNotIn("触发", str(caught.exception))

    def test_failed_cos_upload_run_stops_before_public_cos_checks(self):
        self.github.upload_runs[0].update(conclusion="failure")
        with self.assertRaisesRegex(ValueError, "COS 上传运行失败.*gh run rerun 456 --repo ait-app/ait"):
            self.execute()
        self.assertEqual(self.cos_checks, [])
        self.assertNotIn("beta-check", self.events)
        self.assertIn("github-finalize", self.events)

    def test_missing_cos_upload_run_asks_for_a_manual_dispatch(self):
        self.github.upload_runs = []
        with self.assertRaisesRegex(ValueError, "gh workflow run cos-upload.yml --repo ait-app/ait --ref main -f tag=v0.2.0"):
            self.execute()
        self.assertEqual(self.cos_checks, [])
        self.assertNotIn("beta-check", self.events)

    def test_legacy_release_run_with_inline_cos_job_needs_no_upload_run(self):
        self.github.inline_cos = True
        self.github.upload_runs = []
        result = self.execute()
        self.assertEqual(result["phase"], "release-complete")
        self.assertEqual(result["beta_delivery"]["delivered_by"], "ait release.yml cos-beta")
        self.assertEqual(result["ci_cos_beta"]["run_id"], 123)
        self.assertEqual(self.cos_checks, list(release.mirrored_assets(self.plan)))

    def test_superseded_beta_channel_still_completes(self):
        self.beta_status = "superseded"
        result = self.execute()
        self.assertEqual(result["phase"], "release-complete")
        self.assertEqual(result["beta_delivery"]["status"], "superseded")

    def test_replaced_assets_stop_resume(self):
        self.fail_cos = True
        with self.assertRaises(ValueError):
            self.execute()
        self.events.clear()
        self.cos_checks.clear()
        self.github.value["assets"][0]["id"] = 999
        with self.assertRaisesRegex(ValueError, "附件已被替换"):
            self.execute()
        self.assertEqual(self.cos_checks, [])


    def test_plan_is_offline_and_does_not_create_state(self):
        with patch.object(sys, "argv", ["release", "plan", "0.2.0", *self.ait_options]), \
             patch.object(release, "command", side_effect=AssertionError("external command")), \
             contextlib.redirect_stdout(io.StringIO()):
            release.main()
        self.assertFalse((self.root / "artifacts").exists())
        self.assertEqual(self.plan["workflow"], "release")
        self.assertNotIn("pause-before-finalize", self.plan["steps"])
        self.assertNotIn("website_checks", self.plan)
        self.assertNotIn("website_directory", self.plan)
        self.assertNotIn("server_directory", self.plan)
        self.assertNotIn("config_file", self.plan)

    def test_commands_require_only_their_own_explicit_directories(self):
        for args in (["plan"], ["run"], ["promote", *self.ait_options],
                     ["promote", *self.stable_options[:-2]]):
            with self.subTest(args=args), patch.object(sys, "argv", ["release", args[0], "0.2.0", *args[1:]]), \
                 contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                release.main()
        for options, problem in ((self.ait_options, "ait-web-directory"),
                                 (self.stable_options[:-2], "ait-server-directory"),
                                 ([*self.stable_options[:-1], "."], "绝对路径"),
                                 ([*self.stable_options[:-1], str(self.web)], "独立")):
            with self.subTest(options=options), self.assertRaisesRegex(ValueError, problem), \
                 patch.object(sys, "argv", ["release", "plan", "0.2.0", "--workflow", "stable", *options]):
                release.main()
        self.assertFalse((self.root / "artifacts").exists())

    def test_status_needs_no_checkout_or_plan_even_for_new_versions(self):
        self.execute()
        self.ait.rename(self.parent / "archived")
        for tag, phase in (("v0.2.0", "release-complete"), ("0.2.1", "not-started")):
            with patch.object(sys, "argv", ["release", "status", tag]), \
                 patch.object(release, "release_plan", side_effect=AssertionError("unexpected plan")), \
                 contextlib.redirect_stdout(io.StringIO()) as output:
                release.main()
            self.assertEqual(json.loads(output.getvalue())["phase"], phase)

    def test_legacy_status_never_suggests_a_relative_checkout(self):
        state = {"version": "0.2.0", "source_workspace": {"path": "legacy/client"},
                 "source_commit": SHA, "rebuild": True}
        result = release.summary(state)
        for key in ("resume_command", "promote_command"):
            self.assertIn('--ait-directory "${AIT_DIR:?}"', result[key])
            self.assertNotIn("legacy/client", result[key])
            self.assertTrue(result[key].endswith(f"--source-commit {SHA} --resume-rebuild"))

    def test_stable_plan_uses_explicit_paths_and_shell_quotes_its_command(self):
        self.web = self.web.rename(self.parent / "site's $(dir)")
        options = [*self.ait_options, "--ait-web-directory", str(self.web), "--ait-server-directory", str(self.server)]
        with patch.object(sys, "argv", ["release", "plan", "v0.2.0", "--workflow", "stable", *options]), \
             contextlib.redirect_stdout(io.StringIO()) as output:
            release.main()
        plan = json.loads(output.getvalue())
        self.assertEqual(plan["website_directory"], str(self.web))
        self.assertEqual(plan["server_download_check_directory"], str(self.server / "web"))
        self.assertEqual(shlex.split(plan["promote_command"]), ["./scripts/release", "promote", "0.2.0", *options])

    def test_ait_directory_is_used_and_recorded_as_source_workspace(self):
        other = self.parent / "release workspace"
        other.mkdir()
        self.args.ait_directory = other
        self.args.source_workspace_id = "wks_076252338843cd00"
        result = self.execute()
        self.assertEqual(result["phase"], "release-complete")
        self.assertEqual(result["source_workspace"], {"path": str(other), "branch": "main", "head": SHA,
                                                      "id": "wks_076252338843cd00"})

    def test_recorded_workspace_id_survives_a_resume_without_the_flag(self):
        self.args.source_workspace_id = "wks_1"
        self.execute()
        del self.args.source_workspace_id
        result = self.execute()
        self.assertEqual(result["source_workspace"]["id"], "wks_1")
        replacement = self.parent / "new worktree"
        replacement.mkdir()
        self.args.ait_directory = replacement
        result = self.execute()
        self.assertIsNone(result["source_workspace"]["id"])
        self.assertEqual(result["source_workspace"]["path"], str(replacement))

    def test_plan_uses_the_ait_directory_and_rejects_a_missing_path(self):
        other = self.parent / "release workspace"
        other.mkdir()
        self.assertEqual(release.release_plan("0.2.0", ait_directory=other)["ait_directory"], str(other))
        with self.assertRaisesRegex(ValueError, "ait-directory"):
            release.release_plan("0.2.0", ait_directory=self.parent / "missing")

    def test_cli_accepts_the_workspace_flags(self):
        other = self.parent / "release workspace"
        other.mkdir()
        with patch.object(sys, "argv", ["release", "run", "0.2.0", "--ait-directory", str(other),
                                        "--source-workspace-id", "wks_1"]), \
             patch.object(release, "execute", return_value={}) as run, \
             contextlib.redirect_stdout(io.StringIO()):
            release.main()
        self.assertEqual(run.call_args.args[0].ait_directory, str(other))
        self.assertEqual(run.call_args.args[0].source_workspace_id, "wks_1")

    def test_default_run_publishes_formal_latest_and_verifies_ci_cos_beta_without_stable_side_effects(self):
        del self.args.continue_release
        result = self.execute()
        self.assertEqual(result["phase"], "release-complete")
        self.assertFalse(result["awaiting_confirmation"])
        self.assertFalse(result["github_release"]["draft"])
        self.assertFalse(result["github_release"]["prerelease"])
        self.assertEqual(self.github.latest, "v0.2.0")
        self.assertNotIn("continue_command", result)
        self.assertIn('--ait-web-directory "${AIT_WEB_DIR:?}"', result["promote_command"])
        self.assertIn('--ait-server-directory "${AIT_SERVER_DIR:?}"', result["promote_command"])
        self.assertEqual(shlex.split(result["resume_command"]), ["./scripts/release", "run", "0.2.0", *self.ait_options])
        self.assertEqual(len(result["assets"]), 9)
        self.assertEqual(self.cos_checks, list(release.mirrored_assets(self.plan)))
        self.assertLess(self.events.index("download"), self.events.index("github-finalize"))
        self.assertLess(self.events.index("github-finalize"), self.events.index("cos-check"))
        self.assertEqual(self.events[-1], "beta-check")
        self.assertEqual(result["beta_delivery"]["status"], "published-and-verified")
        self.assertEqual(result["beta_delivery"]["delivered_by"], "ait cos-upload.yml cos-beta")
        self.assertEqual(result["ci_cos_beta"]["conclusion"], "success")
        self.assertEqual(result["ci_cos_beta"]["run_id"], 456)
        self.assertEqual(result["ci_cos_upload_start"]["status"], "completed")
        self.assertEqual(result["daemon_cos"][self.plan["daemon_assets"][0]]["status"], "verified")
        self.assertTrue(result["cos"]["url"].startswith("https://download.aitapp.cn/v0.2.0/"))
        self.assertNotIn("manifest:beta", self.events)
        self.assertNotIn("manifest:latest", self.events)
        self.assertFalse(any(event.startswith(("npm", "server:")) for event in self.events))
        for name, content in self.original.items():
            self.assertEqual((self.web / name).read_text(), content)
        self.assertEqual((self.server / server_download.LOGIN).read_text(), self.original_login)
        self.assertEqual(self.execute()["phase"], "release-complete")
        self.assertEqual(self.events.count("github-finalize"), 1)

    def test_android_apk_mirrored_by_ci_is_verified_on_the_custom_domain(self):
        apk = release.android_asset(self.plan)
        self.github = FakeGitHub(self.plan, self.events, extra=(apk,))
        result = self.execute()
        self.assertEqual(result["phase"], "release-complete")
        self.assertEqual(self.cos_checks, [*release.mirrored_assets(self.plan), apk])
        self.assertLess(self.events.index("beta-check"), len(self.events) - 1)
        self.assertEqual(result["android_cos"]["status"], "verified")
        self.assertEqual(result["android_cos"]["public_download"], "verified")
        self.assertEqual(result["android_cos"]["url"], f"https://download.aitapp.cn/v0.2.0/{apk}")
        self.assertEqual(result["android_cos"]["sha256"], hashlib.sha256(self.github.payloads[apk]).hexdigest())
        self.assertEqual(self.installer_downloads(), [])

    def test_missing_android_apk_is_recorded_without_a_check(self):
        result = self.execute()
        self.assertEqual(result["phase"], "release-complete")
        self.assertEqual(result["android_cos"]["status"], "absent")
        self.assertNotIn(release.android_asset(self.plan), self.cos_checks)

    def test_android_apk_failure_keeps_the_desktop_release_complete(self):
        apk = release.android_asset(self.plan)
        self.github = FakeGitHub(self.plan, self.events, extra=(apk,))
        self.fail_cos_names = {apk}
        result = self.execute()
        self.assertEqual(result["phase"], "release-complete")
        self.assertEqual(result["beta_delivery"]["status"], "published-and-verified")
        self.assertEqual(result["android_cos"]["status"], "failed")
        self.assertIn("injected", result["android_cos"]["error"])
        self.assertIn("gh run rerun 456 --repo ait-app/ait", result["android_cos"]["note"])

    def test_records_from_the_cos_default_domain_migrate_to_the_public_domain(self):
        self.execute()
        path = self.root / "artifacts/releases/v0.2.0/state.json"
        target = release.cos_upload.target()
        legacy = release.cos_upload.default_base(target) + "/"
        public = release.cos_upload.public_base(target) + "/"
        self.assertNotEqual(legacy, public)
        state = json.loads(path.read_text())
        old = json.loads(json.dumps(state).replace(public, legacy))
        path.write_text(json.dumps(old))
        result = self.execute()
        self.assertEqual(result["phase"], "release-complete")
        self.assertEqual(result["cos_url"], self.plan["cos_url"])
        self.assertEqual(result["cos_url_migrated_from"], legacy.rstrip("/"))
        self.assertNotIn(legacy, json.dumps({key: result[key] for key in ("cos", "macos_cos", "daemon_cos")}))

    def test_records_for_another_cos_target_still_stop(self):
        self.execute()
        path = self.root / "artifacts/releases/v0.2.0/state.json"
        target = release.cos_upload.target()
        state = json.loads(path.read_text())
        for url in (release.cos_upload.default_base(target) + "/v0.2.0/Ait-0.2.0-other.dmg",
                    "https://example.invalid/v0.2.0/Ait-0.2.0-macos-arm64.dmg"):
            path.write_text(json.dumps({**state, "cos_url": url}))
            with self.subTest(url=url), self.assertRaisesRegex(ValueError, "COS 目标不一致"):
                self.execute()

    def test_release_does_not_depend_on_website_or_server_repositories(self):
        original = self.git
        def only_ait(directory, *args):
            self.assertEqual(directory, self.ait)
            return original(directory, *args)
        with patch.object(self, "git", side_effect=only_ait):
            self.assertEqual(self.execute()["phase"], "release-complete")

    def test_legacy_continuation_authorization_never_promotes_stable(self):
        self.execute()
        path = self.root / "artifacts/releases/v0.2.0/state.json"
        state = json.loads(path.read_text())
        state.update(phase="github-draft-ready", awaiting_confirmation=True, continuation_authorized=True)
        path.write_text(json.dumps(state))
        self.events.clear()
        self.assertEqual(self.execute()["phase"], "release-complete")
        self.assertNotIn("promote", self.events)
        self.assertNotIn("manifest:latest", self.events)

    def test_continue_is_not_a_beta_shortcut(self):
        self.args.continue_release = True
        with self.assertRaisesRegex(ValueError, "promote"):
            self.execute()
        self.assertEqual(self.events, [])

    def test_promotion_is_separate_and_completes_only_after_production_checks(self):
        self.execute()
        self.events.clear()
        result = self.execute(promote=True)
        self.assertEqual(shlex.split(result["promote_command"]),
                         ["./scripts/release", "promote", "0.2.0", *self.stable_options])
        self.assertEqual(result["phase"], "stable-complete")
        self.assertFalse(result["github_release"]["prerelease"])
        self.assertEqual(result["promotion"]["status"], "complete")
        self.assertNotIn("push-tag", self.events)
        self.assertEqual(self.installer_downloads(), [])
        self.assertIn("cos-credentials", self.events)
        self.assertNotIn("github-finalize", self.events)
        self.assertNotIn("manifest:beta", self.events)
        self.assertEqual(list(self.published_with), list(release.mirrored_assets(self.plan)))
        self.assertLess(self.events.index("cos-check"), self.events.index("manifest:latest"))
        self.assertLess(self.events.index("manifest:latest"), self.events.index("npm ci"))
        self.assertLess(self.events.index("website-deploy"), self.events.index("server-online"))
        self.assertIn(self.plan["cos_url"], (self.web / website.SITE).read_text())
        self.assertIn(self.plan["cos_url"], (self.server / server_download.LOGIN).read_text())

    def test_check_stable_and_promote_skip_before_credential_state_or_workspace_access(self):
        for current in ("0.2.0", "0.3.0"):
            decision = {"stable_version": current, "version": "0.2.0", "status": "skipped"}
            for action, flags in (("check-stable", []), ("promote", self.stable_options)):
                with self.subTest(current=current, action=action), \
                     patch.object(sys, "argv", ["release", action, "v0.2.0", *flags]), \
                     patch.object(release.macos_manifest, "check_stable", return_value=decision) as check, \
                     patch.object(release, "prepare_artifacts", side_effect=AssertionError("unexpected promotion")), \
                     contextlib.redirect_stdout(io.StringIO()) as output:
                    release.main()
                check.assert_called_once_with("0.2.0")
                self.assertEqual(json.loads(output.getvalue()), decision)
        self.assertFalse((self.root / "artifacts/releases/v0.2.0").exists())

    def test_release_evidence_check_is_read_only_and_uses_the_promotion_gate(self):
        self.execute()
        directory = self.root / "artifacts/releases/v0.2.0"
        original = (directory / "state.json").read_bytes()
        self.events.clear()
        with self.assertRaisesRegex(ValueError, "coverage-evidence.md"):
            release.check_evidence("0.2.0", self.github)
        evidence = directory / promotion_evidence.EVIDENCE_FILE
        evidence.write_text(SHA + "measured results\n" * 200)
        with patch.object(sys, "argv", ["release", "check-evidence", "v0.2.0"]), \
             patch.object(release, "GitHub", return_value=self.github), contextlib.redirect_stdout(io.StringIO()) as output:
            release.main()
        result = json.loads(output.getvalue())
        self.assertEqual(result["status"], "evidence-verified")
        self.assertEqual(result["source_commit"], SHA)
        self.github.value["body"] = EVIDENCE_NOTES.replace(SHA, "b" * 40)
        with self.assertRaisesRegex(ValueError, "commit"):
            release.check_evidence("0.2.0", self.github)
        self.github.value["draft"] = True
        with self.assertRaisesRegex(ValueError, "已公开"):
            release.check_evidence("0.2.0", self.github)
        self.assertEqual((directory / "state.json").read_bytes(), original)
        self.assertEqual(self.events, [])

    def test_promotion_can_measure_missing_evidence_and_continue_the_same_release(self):
        self.execute()
        self.github.value["body"] = "Original notes"
        directory = self.root / "artifacts/releases/v0.2.0"
        state = (directory / "state.json").read_bytes()
        self.events.clear()
        with patch.object(release, "GitHub", return_value=self.github), \
             patch.object(release.workspaces, "verify_checkout") as checkout, \
             patch.object(release.coverage_measurement, "measure", return_value=self.ait / ".tmp") as measure:
            def prepare(*flags):
                with patch.object(sys, "argv", ["release", "prepare-evidence", "v0.2.0", *flags]), \
                     contextlib.redirect_stdout(io.StringIO()) as output:
                    release.main()
                return json.loads(output.getvalue())

            plan = prepare("--dry-run")
            self.assertEqual(plan["status"], "evidence-needed")
            self.assertTrue(plan["needs_measurement"])
            self.assertTrue(plan["needs_notes"])
            checkout.assert_not_called()
            measure.assert_not_called()
            result = prepare(*self.ait_options)
            self.assertEqual(result["status"], "coverage-measured")
            self.assertEqual(result["measurement_directory"], str(self.ait / ".tmp"))
            checkout.assert_called_once_with("ait", self.ait)
            # Measurements alone must not authorize promotion. The agent completes both deliverables.
            with self.assertRaisesRegex(ValueError, "coverage-evidence.md"):
                release.check_evidence("0.2.0", self.github)
            Path(result["evidence_file"]).write_text(SHA + "measured results\n" * 200)
            notes = prepare(*self.ait_options)
            self.assertFalse(notes["needs_measurement"])
            self.assertTrue(notes["needs_notes"])
            self.github.value["body"] += "\n" + EVIDENCE_NOTES
            self.assertEqual(prepare(*self.ait_options)["status"], "evidence-verified")
            measure.assert_called_once_with(self.ait, "v0.2.0", SHA)
        self.assertEqual((directory / "state.json").read_bytes(), state)
        self.assertEqual(self.events, [])
        self.evidence = False  # Use the evidence from the repair, not the test fixture.
        self.assertEqual(self.execute(promote=True)["phase"], "stable-complete")
        self.assertNotIn("push-tag", self.events)

    def test_repair_checks_source_and_does_not_substitute_notes_for_missing_measurements(self):
        self.execute()
        directory = self.root / "artifacts/releases/v0.2.0"
        result = release.prepare_evidence("0.2.0", None, self.github)
        self.assertTrue(result["needs_measurement"])
        self.assertFalse(result["needs_notes"])
        path = Path(result["evidence_file"])
        path.write_text(SHA)
        self.assertTrue(release.prepare_evidence("0.2.0", None, self.github)["needs_measurement"])
        with patch.object(release.coverage_measurement, "measure") as measure:
            path.write_text("b" * 40 + "another commit\n" * 200)
            with self.assertRaisesRegex(ValueError, "commit"):
                release.prepare_evidence("0.2.0", self.ait, self.github)
            path.unlink()
            (directory / "BUILD-INFO.json").write_text(json.dumps({**self.github.info, "sourceCommit": "b" * 40}))
            with self.assertRaisesRegex(ValueError, "BUILD-INFO"):
                release.prepare_evidence("0.2.0", self.ait, self.github)
            self.github.value["draft"] = True
            with self.assertRaisesRegex(ValueError, "已公开"):
                release.prepare_evidence("0.2.0", self.ait, self.github)
            measure.assert_not_called()

    def test_promotion_waits_for_active_cos_writers_before_the_stable_manifest(self):
        self.execute()
        self.github.active = [{"id": 456, "html_url": "https://github.com/ait-app/ait/actions/runs/456"}]
        self.events.clear()
        with self.assertRaisesRegex(ValueError, "runs/456"):
            self.execute(promote=True)
        self.assertNotIn("manifest:latest", self.events)
        self.github.active = []
        self.assertEqual(self.execute(promote=True)["phase"], "stable-complete")

    def test_promotion_stops_if_either_remote_tip_moves_before_stable_writes(self):
        self.execute()
        original = self.git
        for checkout in (self.web, self.server):
            def moved(directory, *args):
                if directory == checkout and args == ("rev-parse", "FETCH_HEAD"):
                    return "b" * 40
                return original(directory, *args)

            with self.subTest(checkout=checkout), patch.object(self, "git", side_effect=moved), \
                 self.assertRaisesRegex(ValueError, "HEAD 与 origin/"):
                self.execute(promote=True)
        self.assertNotIn("manifest:latest", self.events)
        self.assertEqual((self.web / website.SITE).read_text(), self.original[website.SITE])
        self.assertEqual((self.server / server_download.LOGIN).read_text(), self.original_login)

    def test_promotion_requires_a_verified_beta_delivery(self):
        self.fail_beta = True
        with self.assertRaises(ValueError):
            self.execute()
        self.fail_beta = False
        self.events.clear()
        with self.assertRaisesRegex(ValueError, "核验本版 COS beta"):
            self.execute(promote=True)
        self.assertNotIn("manifest:latest", self.events)

    def test_promotion_requires_an_existing_public_release(self):
        with self.assertRaisesRegex(ValueError, "已有发布记录"):
            self.execute(promote=True)
        self.assertEqual(self.events, [])
        self.execute()
        self.github.value.update(draft=True, published_at=None)
        self.events.clear()
        with self.assertRaisesRegex(ValueError, "已公开"):
            self.execute(promote=True)
        self.assertNotIn("promote", self.events)
        self.assertNotIn("manifest:latest", self.events)

    def test_failed_production_verification_is_not_complete_and_can_resume(self):
        self.execute()
        with patch.object(self, "deliver_server", side_effect=ValueError("server offline")), \
             self.assertRaisesRegex(ValueError, "server offline"):
            self.execute(promote=True)
        state = json.loads((self.root / "artifacts/releases/v0.2.0/state.json").read_text())
        self.assertNotEqual(state["phase"], "stable-complete")
        self.assertNotEqual(state["promotion"].get("status"), "complete")
        self.stable_check = {"stable_version": "0.2.0", "status": "skipped"}
        self.args.resume_delivery = True
        with patch.object(release.macos_manifest, "verify_stable", return_value={"version": "0.2.0"}) as verify:
            self.assertEqual(self.execute(promote=True)["phase"], "stable-complete")
        verify.assert_called_once()
        self.assertEqual(self.events.count("manifest:latest"), 1)
        self.assertEqual(self.events.count("cos-credentials"), 1)
        self.assertEqual(self.events.count("push-tag"), 1)
        self.assertEqual(self.installer_downloads(), [])
        with self.assertRaisesRegex(ValueError, "未完成"):
            self.execute(promote=True)
        self.stable_check["stable_version"] = "0.3.0"
        with self.assertRaisesRegex(ValueError, "当前 COS"):
            self.execute(promote=True)

    def test_promotion_requires_measured_evidence_in_the_release_notes(self):
        self.execute()
        self.github.value["body"] = "## What's Changed\n"
        self.events.clear()
        with self.assertRaisesRegex(ValueError, "覆盖率实测"):
            self.execute(promote=True)
        self.assertNotIn("manifest:latest", self.events)
        self.assertNotIn("npm ci", self.events)

    def test_promotion_requires_the_local_evidence_file(self):
        self.execute()
        self.evidence = False
        self.events.clear()
        with self.assertRaisesRegex(ValueError, "coverage-evidence.md"):
            self.execute(promote=True)
        self.assertNotIn("manifest:latest", self.events)

    def test_promotion_records_the_verified_evidence(self):
        self.execute()
        evidence = self.execute(promote=True)["promotion"]["evidence"]
        self.assertEqual(evidence["source_commit"], SHA)
        self.assertEqual(evidence["release_notes_sections"], list(promotion_evidence.SECTIONS))
        self.assertTrue(Path(evidence["evidence_file"]).is_file())

    def test_rechecking_completed_promotion_clears_completion_before_source_verification(self):
        self.execute()
        self.execute(promote=True)
        with self.assertRaisesRegex(ValueError, "source invalid"):
            self.execute(ValueError("source invalid"), promote=True)
        state = json.loads((self.root / "artifacts/releases/v0.2.0/state.json").read_text())
        self.assertEqual(state["phase"], "stable-preparing")
        self.assertEqual(state["promotion"]["status"], "running")

    def test_cli_has_distinct_workflows_and_rejects_continue(self):
        for action in ("run", "promote"):
            options = self.stable_options if action == "promote" else self.ait_options
            with patch.object(sys, "argv", ["release", action, "0.2.0", *options]), \
                 patch.object(release, "execute", return_value={}) as beta, \
                 patch.object(release, "promote", return_value={}) as stable, \
                 contextlib.redirect_stdout(io.StringIO()):
                release.main()
            self.assertEqual(beta.call_count, int(action == "run"))
            self.assertEqual(stable.call_count, int(action == "promote"))
        with patch.object(sys, "argv", ["release", "run", "0.2.0", *self.ait_options, "--required-assets"]), \
             patch.object(release, "execute", return_value={}) as legacy, contextlib.redirect_stdout(io.StringIO()):
            release.main()
        legacy.assert_called_once()
        with patch.object(sys, "argv", ["release", "run", "0.2.0", *self.ait_options, "--continue"]), \
             contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            release.main()

    def test_github_finalize_sets_formal_release_and_latest_for_draft_prerelease_or_public_release(self):
        github = release.GitHub()
        old = dict(self.github.value)
        published = {**old, "draft": False, "prerelease": False, "published_at": "2026-11-08T00:00:00Z"}
        for value in (old, {**published, "prerelease": True}, published):
            with self.subTest(value=value["draft"], prerelease=value["prerelease"]), \
                 patch.object(github, "require_latest", return_value={"tag_name": "v0.1.9"}), \
                 patch.object(github, "release", return_value=published), \
                 patch.object(github, "api", return_value={"tag_name": "v0.2.0"}), \
                 patch.object(release, "command") as command:
                github.finalize(self.plan, value)
                argv = command.call_args.args[0]
                self.assertIn("--draft=false", argv)
                self.assertIn("--prerelease=false", argv)
                self.assertIn("--latest", argv)

    def test_github_finalize_is_idempotent_for_existing_formal_latest(self):
        github = release.GitHub()
        value = {**self.github.value, "draft": False, "prerelease": False, "published_at": "2026-11-08T00:00:00Z"}
        with patch.object(github, "require_latest", return_value={"tag_name": "v0.2.0"}), \
             patch.object(github, "api", return_value={"tag_name": "v0.2.0"}), \
             patch.object(github, "release", return_value=value), patch.object(release, "command") as command:
            github.finalize(self.plan, value)
        command.assert_not_called()

    def test_github_finalize_checks_actual_latest(self):
        github = release.GitHub()
        beta = {**self.github.value, "draft": False, "prerelease": True, "published_at": "2026-11-08T00:00:00Z"}
        stable = {**beta, "prerelease": False}
        with patch.object(github, "require_latest"), patch.object(github, "release", return_value=stable), \
             patch.object(github, "api", return_value={"tag_name": "v0.1.9"}), patch.object(release, "command"), \
             self.assertRaises(ValueError):
            github.finalize(self.plan, beta)

    def test_cos_stable_promotion_does_not_edit_github_or_dispatch_workflows(self):
        self.execute()
        self.github.latest = "v0.3.0"  # COS can deliberately lag behind GitHub Latest.
        original = self.command
        commands = []
        def record(arguments, **kwargs):
            commands.append(arguments)
            return original(arguments, **kwargs)
        with patch.object(self, "command", side_effect=record):
            self.assertEqual(self.execute(promote=True)["phase"], "stable-complete")
        self.assertFalse(any(args[:3] in (["gh", "release", "edit"], ["gh", "workflow", "run"]) for args in commands))
        self.assertEqual(self.github.latest, "v0.3.0")

    def test_run_resumes_legacy_github_finalization_and_completes_cos_beta(self):
        self.execute()
        path = self.root / "artifacts/releases/v0.2.0/state.json"
        state = json.loads(path.read_text())
        state.update(phase="github-finalized", finalize_command="./scripts/release finalize 0.2.0")
        state.pop("beta_delivery")
        path.write_text(json.dumps(state))
        self.events.clear()
        result = self.execute()
        self.assertEqual(result["phase"], "release-complete")
        self.assertEqual(shlex.split(result["resume_command"]), ["./scripts/release", "run", "0.2.0", *self.ait_options])
        self.assertNotIn("finalize_command", result)
        self.assertNotIn("finalize_command", json.loads(path.read_text()))
        self.assertFalse(result["github_release"]["draft"])
        self.assertFalse(result["github_release"]["prerelease"])
        self.assertEqual(self.github.latest, "v0.2.0")
        self.assertNotIn("github-finalize", self.events)
        self.assertEqual(self.installer_downloads(), [])
        self.assertEqual(self.events[-1], "beta-check")
        self.assertNotIn("manifest:latest", self.events)

    def test_run_converts_existing_prerelease_to_formal_latest(self):
        self.execute()
        self.github.value.update(prerelease=True)
        self.github.latest = "v0.1.9"
        self.events.clear()
        result = self.execute()
        self.assertEqual(result["phase"], "release-complete")
        self.assertFalse(result["github_release"]["prerelease"])
        self.assertEqual(self.github.latest, "v0.2.0")
        self.assertEqual(self.events.count("github-finalize"), 1)
        self.assertNotIn("manifest:latest", self.events)

    def test_release_plan_includes_github_finalization_and_independent_cos_stable_plan(self):
        plan = release.release_plan("0.2.0", ait_directory=self.ait)
        self.assertIn("finalize-github-release-and-latest", plan["steps"])
        self.assertEqual(plan["steps"][-1], "release-complete")
        self.assertNotIn("finalize_command", plan)
        self.assertNotIn("website_checks", plan)
        self.assertEqual(release.release_plan("0.2.0", "beta", self.ait)["workflow"], "release")
        stable_plan = release.release_plan("0.2.0", "stable", self.ait,
                                           ait_web_directory=self.web, ait_server_directory=self.server)
        self.assertFalse(any("github" in step for step in stable_plan["steps"]))

    def test_removed_finalize_command_and_plan_are_rejected(self):
        for arguments in (["finalize", "0.2.0"], ["plan", "0.2.0", "--workflow", "github"]):
            with patch.object(sys, "argv", ["release", *arguments]), \
                 contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                release.main()

    def test_older_github_release_stops_before_latest_or_cos_changes(self):
        self.github.latest = "v0.3.0"
        with self.assertRaisesRegex(ValueError, "更新的正式版"):
            self.execute()
        self.assertNotIn("github-finalize", self.events)
        self.assertEqual(self.cos_checks, [])
        self.assertEqual(self.github.latest, "v0.3.0")

    def test_all_website_languages_and_historical_notes_are_preserved(self):
        for name in ("platforms", "daemon"):
            source = self.web / f"content/docs/en/{name}.md"
            target = self.web / f"content/docs/ja/{name}.md"
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(source.read_text())
        for language in ("zh", "en", "ja"):
            (self.web / f"content/docs/{language}/quick-start.md").write_text("Service examples target v0.1.8.\n")
        history = "[0.1.8 release notes](https://github.com/ait-app/ait/releases/tag/v0.1.8)"
        for language in ("zh", "en", "ja"):
            path = self.web / f"content/docs/{language}/daemon.md"
            path.write_text(path.read_text() + history)
        changes = website.prepare(self.web, "0.2.0", self.plan["cos_url"])
        self.assertIn("content/docs/ja/platforms.md", changes)
        for language in ("zh", "en", "ja"):
            self.assertIn("v0.2.0", changes[f"content/docs/{language}/quick-start.md"]["content"])
            self.assertIn(history, changes[f"content/docs/{language}/daemon.md"]["content"])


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
        primary = self.web
        self.web = self.parent / "website worktree"
        run("worktree", "add", "-b", "ait-promotion", str(self.web))
        state = {}
        release.prepare_website(self.web, state, self.plan)
        self.assertEqual(run("branch", "--show-current", cwd=self.web), "ait-promotion")
        self.assertEqual(run("branch", "--show-current", cwd=primary), "main")
        run("switch", "--detach", "origin/main", cwd=self.web)
        release.prepare_website(self.web, state, self.plan)
        (self.web / website.SITE).write_text(state["website"]["files"][website.SITE]["content"])
        release.prepare_website(self.web, state, self.plan)
        unrelated = self.web / "user-notes.txt"
        unrelated.write_text("keep this")
        with self.assertRaisesRegex(ValueError, "编排之外"):
            release.prepare_website(self.web, state, self.plan)
        self.assertEqual(unrelated.read_text(), "keep this")
        self.assertEqual(run("status", "--porcelain", cwd=primary), "")


class CosUploadRunTests(unittest.TestCase):
    """ADR-334: release.yml starts cos-upload.yml and does not wait for it."""

    def test_runs_are_matched_by_run_name_and_newest_first(self):
        github = release.GitHub()
        runs = [{"id": 1, "display_title": "Upload v0.1.9 to COS", "head_branch": "main"},
                {"id": 2, "display_title": "Upload v0.2.0 to COS", "head_branch": "v0.2.0"},
                {"id": 3, "display_title": "Upload v0.2.0 to COS", "head_branch": "main"},
                {"id": 4, "head_branch": "v0.2.0"}]
        with patch.object(github, "api", return_value={"workflow_runs": runs}) as api:
            self.assertEqual([run["id"] for run in github.cos_upload_runs("v0.2.0")], [4, 3, 2])
        self.assertIn(f"actions/workflows/{release.COS_WORKFLOW}/runs?event=workflow_dispatch", api.call_args.args[0])

    def test_wait_returns_the_finished_run_and_reports_progress(self):
        github = release.GitHub()
        queued = {"id": 456, "status": "in_progress", "conclusion": None, "run_attempt": 1,
                  "display_title": "Upload v0.2.0 to COS"}
        done = {**queued, "status": "completed", "conclusion": "success"}
        seen = []
        with patch.object(github, "api", side_effect=[{"workflow_runs": [queued]}, {"workflow_runs": [done]}]), \
             patch.object(release.time, "sleep"):
            run = github.wait_cos_upload({"tag": "v0.2.0"}, 30, 1, seen.append)
        self.assertEqual(run, done)
        self.assertEqual([item["status"] for item in seen], ["in_progress", "completed"])

    def test_failed_run_names_the_rerun_command(self):
        github = release.GitHub()
        failed = {"id": 456, "status": "completed", "conclusion": "failure",
                  "display_title": "Upload v0.2.0 to COS",
                  "html_url": "https://github.com/ait-app/ait/actions/runs/456"}
        with patch.object(github, "api", return_value={"workflow_runs": [failed]}), \
             patch.object(release.time, "sleep"), \
             self.assertRaisesRegex(ValueError, "gh run rerun 456 --repo ait-app/ait"):
            github.wait_cos_upload({"tag": "v0.2.0"}, 30, 1, lambda run: None)

    def test_absent_run_stops_after_the_dispatch_window(self):
        github = release.GitHub()
        with patch.object(github, "api", return_value={"workflow_runs": []}), \
             patch.object(release, "COS_DISPATCH_WAIT", 0), patch.object(release.time, "sleep"), \
             self.assertRaisesRegex(ValueError, "gh workflow run cos-upload.yml --repo ait-app/ait --ref main -f tag=v0.2.0"):
            github.wait_cos_upload({"tag": "v0.2.0"}, 30, 1, lambda run: None)


class GitHubRetryTests(unittest.TestCase):
    def call(self, results, action):
        with patch.object(release, "command", side_effect=results) as command, \
             patch.object(release.time, "sleep") as sleep:
            try:
                return action(release.GitHub()), None, command, sleep
            except ValueError as error:
                return None, str(error), command, sleep

    @staticmethod
    def result(stdout="", returncode=0, stderr=""):
        return subprocess.CompletedProcess([], returncode, stdout, stderr)

    def test_api_retries_empty_or_non_json_output_then_succeeds(self):
        for stdout, code in (("", 1), ("<html>502</html>", 1), ("", 0)):
            value, error, command, sleep = self.call(
                [self.result(stdout, code), self.result('{"id": 1}')], lambda github: github.api("releases/latest"))
            self.assertEqual((value, error, command.call_count), ({"id": 1}, None, 2))
            sleep.assert_called_once_with(1)

    def test_api_stops_after_bounded_attempts_with_readable_error(self):
        _, error, command, sleep = self.call(
            [self.result(returncode=1, stderr="connection reset")] * 4, lambda github: github.api("releases/latest"))
        self.assertRegex(error, "未返回 JSON.*已尝试 4 次（重试 3 次）.*网络和 gh 登录")
        self.assertIn("connection reset", error)
        self.assertEqual(command.call_count, 4)
        self.assertEqual([item.args[0] for item in sleep.call_args_list], [1, 2, 4])

    def test_api_real_error_fails_immediately(self):
        _, error, command, sleep = self.call(
            [self.result('{"status": "403", "message": "Forbidden"}', 1, "gh: Forbidden (HTTP 403)")],
            lambda github: github.api("releases/latest", missing=True))
        self.assertEqual(error, "GitHub API 请求失败：403 Forbidden")
        self.assertEqual(command.call_count, 1)
        sleep.assert_not_called()

    def test_api_retries_transient_5xx_json_errors_then_succeeds(self):
        cases = (
            self.result('{"status": "500", "message": "Server Error"}', 1, "gh: Server Error (HTTP 500)"),
            self.result('{"message": "Server Error"}', 1, "gh: Server Error (HTTP 502)"),
            self.result('{"message": "Server Error"}', 1),
            self.result('{"status": "503", "message": "Service Unavailable"}', 1),
            self.result('{"status": "429", "message": "API rate limit exceeded"}', 1, "gh: API rate limit exceeded (HTTP 429)"),
        )
        for failure in cases:
            with self.subTest(stdout=failure.stdout, stderr=failure.stderr):
                value, error, command, sleep = self.call(
                    [failure, self.result('{"id": 1}')], lambda github: github.api("releases/latest"))
                self.assertEqual((value, error, command.call_count), ({"id": 1}, None, 2))
                sleep.assert_called_once_with(1)

    def test_api_stops_after_bounded_attempts_on_persistent_5xx_json(self):
        _, error, command, sleep = self.call(
            [self.result('{"message": "Server Error"}', 1, "gh: Server Error (HTTP 500)")] * 4,
            lambda github: github.api("releases/latest"))
        self.assertRegex(error, "GitHub API 请求失败：500 Server Error，已尝试 4 次（重试 3 次）")
        self.assertIn("HTTP 500", error)
        self.assertEqual(command.call_count, 4)
        self.assertEqual([item.args[0] for item in sleep.call_args_list], [1, 2, 4])

    def test_wait_cos_upload_tolerates_transient_poll_errors_and_resets_counter(self):
        github = release.GitHub()
        queued = {"id": 456, "status": "in_progress", "conclusion": None, "run_attempt": 1,
                  "display_title": "Upload v0.2.0 to COS"}
        done = {**queued, "status": "completed", "conclusion": "success"}
        transient = release.TransientGitHubError("GitHub API 请求失败：502 Server Error")
        side_effects = [
            transient, transient,
            {"workflow_runs": [queued]},
            transient, transient,
            {"workflow_runs": [done]},
        ]
        with patch.object(github, "api", side_effect=side_effects), \
             patch.object(release.time, "sleep"), \
             contextlib.redirect_stdout(io.StringIO()):
            run = github.wait_cos_upload({"tag": "v0.2.0"}, 30, 1, lambda item: None)
        self.assertEqual(run, done)

    def test_wait_cos_upload_stops_after_consecutive_transient_limit_or_deterministic_error(self):
        github = release.GitHub()
        transient = release.TransientGitHubError("GitHub API 请求失败：503 Service Unavailable")
        with patch.object(github, "api", side_effect=[transient] * (release.POLL_TRANSIENT_LIMIT + 1)) as api, \
             patch.object(release.time, "sleep"), \
             contextlib.redirect_stdout(io.StringIO()), \
             self.assertRaises(release.TransientGitHubError):
            github.wait_cos_upload({"tag": "v0.2.0"}, 30, 1, lambda item: None)
        self.assertEqual(api.call_count, release.POLL_TRANSIENT_LIMIT + 1)

        with patch.object(github, "api", side_effect=ValueError("GitHub API 请求失败：403 Forbidden")) as api, \
             patch.object(release.time, "sleep") as sleep, \
             self.assertRaisesRegex(ValueError, "403 Forbidden"):
            github.wait_cos_upload({"tag": "v0.2.0"}, 30, 1, lambda item: None)
        self.assertEqual(api.call_count, 1)
        sleep.assert_not_called()

    def test_wait_ready_tolerates_transient_poll_errors_and_fails_immediately_on_4xx(self):
        github = release.GitHub()
        plan = {"tag": "v0.2.0", "version": "0.2.0",
                "macos_assets": ["Ait-0.2.0-macos-arm64.dmg"], "daemon_assets": []}
        transient = release.TransientGitHubError("GitHub API 请求失败：500 Server Error")
        failed = {"id": 2, "head_branch": "v0.2.0", "event": "push", "head_sha": SHA,
                  "path": release.WORKFLOW, "status": "completed", "conclusion": "failure",
                  "html_url": "https://github.com/ait-app/ait/actions/runs/2"}
        with patch.object(github, "release", side_effect=[transient, transient, None]), \
             patch.object(github, "api", return_value={"workflow_runs": [failed]}), \
             patch.object(release.time, "sleep"), \
             contextlib.redirect_stdout(io.StringIO()), \
             self.assertRaisesRegex(ValueError, "发布构建失败"):
            github.wait_ready(plan, SHA, Path("."), 30, 1, lambda run: None)

        with patch.object(github, "release", side_effect=ValueError("GitHub API 请求失败：401 Bad credentials")), \
             patch.object(release.time, "sleep") as sleep, \
             self.assertRaisesRegex(ValueError, "401 Bad credentials"):
            github.wait_ready(plan, SHA, Path("."), 30, 1, lambda run: None)
        sleep.assert_not_called()

    def test_api_missing_404_returns_none_even_after_a_retry(self):
        not_found = self.result('{"status": "404", "message": "Not Found"}', 1)
        value, error, command, _ = self.call(
            [self.result(returncode=1), not_found], lambda github: github.api("releases/latest", missing=True))
        self.assertEqual((value, error, command.call_count), (None, None, 2))
        _, error, command, sleep = self.call([not_found], lambda github: github.api("releases/latest"))
        self.assertIn("404 Not Found", error)
        sleep.assert_not_called()

    def test_download_retries_and_overwrites_partial_files(self):
        _, error, command, sleep = self.call(
            [self.result(returncode=1), self.result()],
            lambda github: github.download("v0.2.0", ["SHA256SUMS"], Path("staging")))
        self.assertIsNone(error)
        self.assertEqual(command.call_count, 2)
        self.assertIn("--clobber", command.call_args.args[0])
        sleep.assert_called_once_with(1)

    def test_download_stops_after_bounded_attempts_with_readable_error(self):
        _, error, command, _ = self.call(
            [self.result(returncode=1, stderr="timeout")] * 4,
            lambda github: github.download("v0.2.0", ["SHA256SUMS"], Path("staging")))
        self.assertRegex(error, "下载失败.*已尝试 4 次（重试 3 次）.*网络和 gh 登录")
        self.assertIn("timeout", error)
        self.assertEqual(command.call_count, 4)


if __name__ == "__main__":
    unittest.main()
