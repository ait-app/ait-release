import hashlib
import io
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import release_delivery as delivery
import website_release as website


class Response:
    def __init__(self, text="", *, value=None, status=200, headers=None, body=b"x"):
        self.text = text
        self.value = value
        self.status_code = status
        self.headers = headers or {}
        self.raw = io.BytesIO(body)

    def json(self):
        return self.value

    def close(self):
        self.raw.close()


class DeliveryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.args = SimpleNamespace(wait_seconds=1, poll_seconds=0)
        self.plan = {"version": "0.2.0", "tag": "v0.2.0", "cos_url": "https://mirror/v0.2.0/Ait-0.2.0-macos-arm64.dmg",
                     "macos_assets": [f"Ait-0.2.0-macos-arm64{suffix}" for suffix in (".dmg", ".zip", ".zip.blockmap", ".dmg.blockmap")]}
        self.manifest = {"version": "0.2.0", "macos": {"cos_url": self.plan["cos_url"], "github_url": "https://github/stable.dmg"},
                         "channels": {"latest": {"version": "0.2.0", "files": []}}}
        (self.root / "latest-macos.json").write_text(json.dumps(self.manifest))
        # Installers are not kept locally; the GitHub asset sizes stand in for them.
        self.sizes = {name: 3 for name in self.plan["macos_assets"]}
        self.requests = []

    def request(self, url, **kwargs):
        self.requests.append((url, kwargs))
        path = urlsplit(url).path
        if path.endswith(("latest-mac.yml", "stable-mac.yml")):
            return Response(value=self.manifest["channels"]["latest"])
        if path.endswith("/downloads/macos/latest"):
            return Response(value={"version": "0.2.0"})
        if path.endswith("/downloads/macos"):
            return Response(status=307, headers={"Location": self.plan["cos_url"]})
        if "/files/" in path:
            return Response(status=206, headers={"Content-Range": "bytes 0-0/3"})
        if path == "/login":
            return Response('<script src="/assets/index.js"></script>')
        if path == "/assets/index.js":
            return Response('import("./LoginView-release.js")')
        if path == "/assets/LoginView-release.js":
            return Response('"/v1/downloads/macos/latest";"/v1/downloads/macos"')
        raise AssertionError(url)

    def test_production_server_checks_feeds_redirect_download_bytes_and_lazy_login_chunk(self):
        with patch.object(delivery, "request", side_effect=self.request), \
             patch.object(delivery.server_download, "mode", return_value="manifest-api"), \
             patch.object(delivery, "git", return_value="a" * 40):
            result = delivery.verify_server(self.root, self.root, self.plan, self.args, self.sizes)
        self.assertTrue(result["verified"])
        self.assertEqual(len([r for r in self.requests if r[1].get("ranged")]), 4)
        self.assertTrue(any(url.endswith("LoginView-release.js") for url, _ in self.requests))

    def test_stale_feed_and_incomplete_login_bundle_do_not_verify(self):
        normal = self.request
        for broken in ("feed", "bundle", "range"):
            def request(url, **kwargs):
                if broken == "feed" and url.endswith("latest-mac.yml"):
                    return Response(value={"version": "0.1.9"})
                if broken == "bundle" and url.endswith("LoginView-release.js"):
                    return Response('"/v1/downloads/macos"')
                if broken == "range" and kwargs.get("ranged"):
                    return Response(status=200, body=b"xyz")
                return normal(url, **kwargs)
            with self.subTest(broken=broken), patch.object(delivery, "request", side_effect=request), \
                 patch.object(delivery.server_download, "mode", return_value="manifest-api"), \
                 patch.object(delivery, "wait", side_effect=lambda check, args: check()):
                self.assertIsNone(delivery.verify_server(self.root, self.root, self.plan, self.args, self.sizes))

    def test_wait_timeout_does_not_report_success(self):
        with patch.object(delivery.time, "monotonic", side_effect=[0, 0, 2]), \
             patch.object(delivery.time, "sleep"), self.assertRaisesRegex(ValueError, "超时"):
            delivery.wait(lambda: None, self.args)

    def test_website_waits_for_pr_ci_merge_pages_and_live_verification_and_resumes(self):
        site = self.root / website.SITE
        site.parent.mkdir(parents=True)
        site.write_text("new download config")
        state = {"website": {"base_commit": "a" * 40, "files": {
            website.SITE: {"after": website.digest(site.read_text())}}}, "promotion": {}}
        repo = {"branch": "ait-web-promotion", "head": "a" * 40, "dirty": " M " + website.SITE,
                "pr": False, "merged": False, "deploy": False}
        calls = []
        def command(argv, **kwargs):
            calls.append(argv)
            value = ""
            if argv[0] == "git":
                cmd = argv[1:]
                if cmd[:2] == ["status", "--porcelain"]: value = repo["dirty"]
                elif cmd == ["branch", "--show-current"]: value = repo["branch"]
                elif cmd == ["rev-parse", "HEAD"]: value = repo["head"]
                elif cmd[0] in ("switch", "merge", "checkout"): self.fail("unexpected change of checkout")
                elif cmd[0] == "commit": repo.update(head="b" * 40, dirty="")
            elif argv[:3] == ["gh", "pr", "create"]:
                repo["pr"] = True
                self.assertTrue(Path(argv[argv.index("--body-file") + 1]).is_file())
            elif argv[:3] == ["gh", "pr", "list"]:
                value = json.dumps([{"number": 1, "state": "OPEN", "headRefOid": "b" * 40, "url": "https://pr/1"}] if repo["pr"] else [])
            elif argv[:3] == ["gh", "pr", "view"]:
                value = json.dumps({"state": "MERGED" if repo["merged"] else "OPEN", "headRefOid": "b" * 40,
                                    "mergeCommit": {"oid": "c" * 40},
                                    "statusCheckRollup": [{"status": "COMPLETED", "conclusion": "SUCCESS"}]})
            elif argv[:3] == ["gh", "pr", "merge"]:
                repo["merged"] = True
            elif argv[:2] == ["gh", "api"]:
                if argv[2].endswith("/jobs"):
                    value = json.dumps({"jobs": [{"name": "deploy", "conclusion": "success" if repo["deploy"] else "failure"}]})
                else:
                    value = json.dumps({"workflow_runs": [{"id": 2, "head_branch": "main", "event": "push",
                        "status": "completed", "conclusion": "success", "html_url": "https://pages/run"}]})
            return SimpleNamespace(stdout=value + "\n")
        with patch.object(delivery, "command", side_effect=command), \
             patch.object(delivery, "website_online", return_value={"verified": True}) as online:
            with self.assertRaisesRegex(ValueError, "Pages"):
                delivery.publish_website(self.root, self.root, state, self.plan, self.args, lambda: None)
            online.assert_not_called()
            self.assertEqual(state["promotion"]["website_publication"]["merge_commit"], "c" * 40)
            repo["deploy"] = True
            result = delivery.publish_website(self.root, self.root, state, self.plan, self.args, lambda: None)
        self.assertTrue(result["verified"])
        self.assertEqual(sum(cmd[:3] == ["gh", "pr", "create"] for cmd in calls), 1)
        self.assertEqual(sum(cmd[:2] == ["git", "commit"] for cmd in calls), 1)
        self.assertIn(["git", "push", "-u", "origin", "ait-web-promotion"], calls)
        self.assertIn(["git", "merge-base", "--is-ancestor", "c" * 40, "origin/main"], calls)
        self.assertEqual(state["promotion"]["website_publication"]["commit"], "b" * 40)

    def test_detached_website_creates_a_pr_branch_only_for_changes(self):
        for dirty in ("", " M " + website.SITE):
            state = {"website": {"base_commit": "a" * 40, "files": {
                website.SITE: {"after": website.digest("ready")}}}, "promotion": {}}
            site = self.root / website.SITE
            site.parent.mkdir(parents=True, exist_ok=True)
            site.write_text("ready")
            repo = {"head": "a" * 40, "dirty": dirty}
            calls = []

            def command(argv, **kwargs):
                calls.append(argv)
                if argv[0] == "gh" or argv[1] == "push":
                    raise ValueError("ready to publish")
                value = ""
                if argv[1] == "status":
                    value = repo["dirty"]
                if argv[1] == "rev-parse":
                    value = repo["head"]
                if argv[1] == "commit":
                    repo.update(head="b" * 40, dirty="")
                return SimpleNamespace(stdout=value)

            with self.subTest(dirty=dirty), patch.object(delivery, "command", side_effect=command), \
                 self.assertRaisesRegex(ValueError, "ready to publish"):
                delivery.publish_website(self.root, self.root, state, self.plan, self.args, lambda: None)
            self.assertEqual(["git", "switch", "-c", "release/stable-0.2.0"] in calls, bool(dirty))
            self.assertEqual(state["promotion"]["website_publication"]["needs_pr"], bool(dirty))

    def test_website_refuses_user_changes_before_git_or_gh_writes(self):
        site = self.root / website.SITE
        site.parent.mkdir(parents=True)
        site.write_text("user edit")
        state = {"website": {"files": {website.SITE: {"after": website.digest("release content")}}}, "promotion": {}}
        with patch.object(delivery, "command") as command, self.assertRaisesRegex(ValueError, "偏离"):
            delivery.publish_website(self.root, self.root, state, self.plan, self.args, lambda: None)
        command.assert_not_called()


if __name__ == "__main__":
    unittest.main()
