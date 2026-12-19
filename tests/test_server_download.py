from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import release_orchestrator as release
import server_download as server

OLD_URL = "https://ait-release-1251719274.cos.ap-shanghai.myqcloud.com/Ait-0.1.4-macos-arm64.dmg"
URL = OLD_URL.replace("0.1.4", "0.2.0")
DYNAMIC_LOGIN = """<script setup lang="ts">
const downloadVersion = ref('')
async function loadDownloadVersion() {
  const release = await request<{ version?: unknown } | null>('/v1/downloads/macos/latest', {
    public: true,
  })
  if (typeof release?.version === 'string') {
    downloadVersion.value = release.version.trim().replace(/^v/i, '')
  }
}
onMounted(loadDownloadVersion)
</script>
<a class="button login-download" :href="apiUrl('/v1/downloads/macos')">
<small>{{ downloadVersion ? `v${downloadVersion} · Apple 芯片` : 'Apple 芯片' }}</small>
</a>
"""


class ServerDownloadTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve() / "server checkout"
        self.login = self.root / server.LOGIN
        self.login.parent.mkdir(parents=True)
        self.original = f'<a class="button login-download" href="{OLD_URL}">下载 macOS 应用<small>v0.1.4 · Apple 芯片</small></a>\n<p>preserve this</p>\n'
        self.login.write_text(self.original)

    def test_updates_url_and_label_together_preserving_other_content_and_mode(self):
        self.login.chmod(0o640)
        changes = server.prepare(self.root, "0.2.0", URL)
        self.assertEqual(self.login.read_text(), self.original)
        server.apply(self.root, changes)
        self.assertEqual(self.login.read_text(), self.original.replace("0.1.4", "0.2.0"))
        self.assertEqual(self.login.stat().st_mode & 0o777, 0o640)
        repeated = server.prepare(self.root, "0.2.0", URL)
        self.assertEqual(repeated[server.LOGIN]["before"], repeated[server.LOGIN]["after"])

    def test_manifest_backed_entry_remains_dynamic_for_every_release(self):
        self.login.write_text(DYNAMIC_LOGIN)
        for version in ("0.2.0", "0.2.1"):
            changes = server.prepare(self.root, version, URL.replace("0.2.0", version))
            self.assertEqual(changes[server.LOGIN]["before"], changes[server.LOGIN]["after"])
            server.apply(self.root, changes)
            self.assertEqual(self.login.read_text(), DYNAMIC_LOGIN)
            self.assertEqual(server.mode(self.root), "manifest-api")

    def test_incomplete_or_mixed_dynamic_entry_is_rejected(self):
        for source in (DYNAMIC_LOGIN.replace("/v1/downloads/macos/latest", "/v1/other"),
                       DYNAMIC_LOGIN.replace("onMounted(loadDownloadVersion)", ""),
                       DYNAMIC_LOGIN.replace("`v${downloadVersion} · Apple 芯片`", "'v0.1.4 · Apple 芯片'"),
                       DYNAMIC_LOGIN.replace(':href=', f'href="{OLD_URL}" :href=')):
            self.login.write_text(source)
            with self.assertRaises(ValueError):
                server.prepare(self.root, "0.2.0", URL)
            self.assertEqual(self.login.read_text(), source)

    def test_dynamic_bundle_requires_both_download_and_version_routes(self):
        self.login.write_text(DYNAMIC_LOGIN)
        bundle = self.root / "web/dist/assets/LoginView-fixture.js"
        bundle.parent.mkdir(parents=True)
        good = '"/v1/downloads/macos/latest"; "/v1/downloads/macos"; "Apple 芯片"'
        bundle.write_text(good)
        server.verify_build(self.root, "0.2.0", URL)
        for bad in (good.replace("/v1/downloads/macos/latest", "wrong"), good.replace('"/v1/downloads/macos"', '"wrong"')):
            bundle.write_text(bad)
            with self.assertRaisesRegex(ValueError, "构建产物"):
                server.verify_build(self.root, "0.2.0", URL)

    def test_mismatched_url_and_display_version_and_newer_versions_are_preserved(self):
        for source in (self.original.replace("v0.1.4", "v0.1.3"), self.original.replace("0.1.4", "0.3.0")):
            self.login.write_text(source)
            with self.assertRaises(ValueError):
                server.prepare(self.root, "0.2.0", URL)
            self.assertEqual(self.login.read_text(), source)

    def test_missing_or_ambiguous_download_card_stops_before_writing(self):
        for source in ("<p>no download</p>", self.original * 2):
            self.login.write_text(source)
            with self.assertRaisesRegex(ValueError, "无法唯一定位"):
                server.prepare(self.root, "0.2.0", URL)
            self.assertEqual(self.login.read_text(), source)

    def test_similar_class_and_data_href_are_not_mistaken_for_the_download_link(self):
        for source in (self.original.replace("login-download", "login-download-secondary"),
                       self.original.replace('class="', 'data-class="'),
                       self.original.replace('href="', 'data-href="'),
                       self.original.replace('href="', ':href="')):
            self.login.write_text(source)
            with self.assertRaises(ValueError):
                server.prepare(self.root, "0.2.0", URL)
            self.assertEqual(self.login.read_text(), source)

    def test_user_edits_and_tampered_patch_are_preserved(self):
        changes = server.prepare(self.root, "0.2.0", URL)
        self.login.write_text("user edit")
        with self.assertRaisesRegex(ValueError, "编排之外"):
            server.apply(self.root, changes)
        self.assertEqual(self.login.read_text(), "user edit")
        self.login.write_text(self.original)
        changes[server.LOGIN]["content"] = "tampered"
        with self.assertRaisesRegex(ValueError, "内容校验失败"):
            server.apply(self.root, changes)
        self.assertEqual(self.login.read_text(), self.original)

    def test_build_verification_requires_both_current_source_and_current_bundle(self):
        bundle = self.root / "web/dist/assets/LoginView-fixture.js"
        bundle.parent.mkdir(parents=True)
        bundle.write_text(f'"{URL}"; "v0.2.0 · Apple 芯片"')
        with self.assertRaisesRegex(ValueError, "源码未同步"):
            server.verify_build(self.root, "0.2.0", URL)
        server.apply(self.root, server.prepare(self.root, "0.2.0", URL))
        server.verify_build(self.root, "0.2.0", URL)
        for content in (f'"{OLD_URL}"; "v0.2.0 · Apple 芯片"', f'"{URL}"; "v0.1.4 · Apple 芯片"'):
            bundle.write_text(content)
            with self.assertRaisesRegex(ValueError, "构建产物"):
                server.verify_build(self.root, "0.2.0", URL)

    def test_real_git_preflight_resumes_own_patch_but_rejects_staged_changes(self):
        def git(*arguments, cwd=self.root):
            return subprocess.run(["git", *arguments], cwd=cwd, capture_output=True, text=True, check=True).stdout.strip()

        git("init", "-b", "master")
        git("config", "user.name", "Release Test")
        git("config", "user.email", "release-test@example.invalid")
        git("add", ".")
        git("commit", "-m", "server fixture")
        origin = self.root.parent / "origin.git"
        git("init", "--bare", "-b", "master", str(origin))
        git("remote", "add", "origin", str(origin))
        git("push", "origin", "master")
        primary = self.root
        self.root = primary.parent / "server worktree"
        self.login = self.root / server.LOGIN
        git("worktree", "add", "-b", "promotion-checks", str(self.root), "origin/master")
        git("commit", "--allow-empty", "-m", "new tip", cwd=primary)
        git("push", "origin", "master", cwd=primary)
        state = {}
        plan = {"version": "0.2.0", "cos_url": URL}
        with self.assertRaisesRegex(ValueError, "HEAD 与 origin/master"):
            release.prepare_server_download(self.root, state, plan)
        self.assertEqual(state, {})
        git("fetch", "origin", "refs/heads/master", cwd=self.root)
        git("switch", "--detach", "FETCH_HEAD", cwd=self.root)
        release.prepare_server_download(self.root, state, plan)
        self.assertEqual(state["server_download"]["base_commit"], git("rev-parse", "HEAD", cwd=primary))
        server.apply(self.root, state["server_download"]["files"])
        release.prepare_server_download(self.root, state, plan)
        git("add", server.LOGIN, cwd=self.root)
        with self.assertRaisesRegex(ValueError, "已暂存"):
            release.prepare_server_download(self.root, state, plan)
        self.assertIn(URL, self.login.read_text())
        self.assertEqual(git("status", "--porcelain", cwd=primary), "")
        git("commit", "--allow-empty", "-m", "new server commit", cwd=primary)
        git("push", "origin", "master", cwd=primary)
        with self.assertRaisesRegex(ValueError, "HEAD 与 origin/master"):
            release.prepare_server_download(self.root, state, plan)
        self.assertEqual(git("branch", "--show-current", cwd=self.root), "")
        self.assertIn(URL, self.login.read_text())


if __name__ == "__main__":
    unittest.main()
