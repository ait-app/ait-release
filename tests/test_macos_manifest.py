import base64
import copy
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import cos_upload as cos
import macos_manifest as manifest


class ManifestFixture(unittest.TestCase):
    """A real builder updater and SHA256SUMS for four local macOS files."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        (self.directory / "config").mkdir()
        (self.directory / "config/cos.json").write_text(json.dumps(cos.target()))
        self.info = {"version": "0.1.8", "releaseDate": "2026-10-18T01:02:03.456Z", "files": [], "rolloutHours": 24}
        for name in manifest.assets("0.1.8"):
            data = ("artifact " + name).encode()
            (self.directory / name).write_bytes(data)
            if name.endswith((".zip", ".dmg")):
                self.info["files"].append({"url": name, "size": len(data), "sha512": base64.b64encode(hashlib.sha512(data).digest()).decode()})
        self.info["path"] = self.info["files"][1]["url"]
        self.info["sha512"] = self.info["files"][1]["sha512"]
        self.save()
        self.verified = manifest.plans(self.directory, "0.1.8")

    def save(self):
        (self.directory / "latest-mac.yml").write_text(json.dumps(self.info))
        names = [*manifest.assets("0.1.8"), "latest-mac.yml"]
        (self.directory / "SHA256SUMS").write_text("".join(f"{hashlib.sha256((self.directory/name).read_bytes()).hexdigest()}  {name}\n" for name in names))


class MacosManifestTests(ManifestFixture):
    def test_real_builder_fields_paths_and_existing_channels_are_preserved(self):
        old = {"version": "0.1.7", "macos": {"extra": "retain"}, "channels": {"beta": {"version": "0.1.9-beta.1"}, "latest": {"releaseNotes": "retained notes", "rolloutHours": 2}}, "custom": True}
        before = copy.deepcopy(old)
        value = json.loads(manifest.build(self.directory, "0.1.8", self.verified, old))
        self.assertEqual(old, before)
        self.assertEqual(value["version"], "0.1.8")
        self.assertTrue(value["macos"]["cos_url"].endswith("/v0.1.8/Ait-0.1.8-macos-arm64.dmg"))
        channel = value["channels"]["latest"]
        self.assertEqual(channel["releaseDate"], self.info["releaseDate"])
        self.assertEqual(channel["releaseNotes"], "retained notes")
        self.assertEqual(channel["rolloutHours"], 24)
        self.assertEqual(channel["path"], "files/v0.1.8/Ait-0.1.8-macos-arm64.zip")
        self.assertEqual(channel["sha512"], self.info["sha512"])
        for actual, original in zip(channel["files"], self.info["files"]):
            self.assertEqual(actual, {**original, "url": "files/v0.1.8/" + original["url"]})
        self.assertEqual(value["channels"]["beta"], old["channels"]["beta"])

    def test_yaml_timestamp_remains_the_builder_string(self):
        (self.directory / "latest-mac.yml").write_text("version: 0.1.8\nreleaseDate: 2026-10-18T01:02:03.456Z\n")
        self.assertEqual(manifest.read_updater(self.directory / "latest-mac.yml")["releaseDate"], self.info["releaseDate"])

    def test_beta_preserves_everything_outside_its_channel_even_with_a_newer_stable(self):
        old = {"version": "0.2.0", "macos": {"cos_url": "https://example/stable.dmg", "github_url": "https://example/github.dmg"},
               "channels": {"latest": {"version": "0.2.0", "releaseNotes": "stable notes"},
                            "beta": {"version": "0.1.8-beta.2", "rolloutHours": 3}, "custom": {"retain": True}},
               "custom": {"nested": [1, 2]}}
        before = copy.deepcopy(old)
        value = json.loads(manifest.build(self.directory, "0.1.8", self.verified, old, channel="beta"))
        self.assertEqual(old, before)
        expected = copy.deepcopy(old)
        expected["channels"]["beta"] = {**old["channels"]["beta"], **self.info,
            "files": [{**item, "url": "files/v0.1.8/" + item["url"]} for item in self.info["files"]],
            "path": "files/v0.1.8/" + self.info["path"]}
        self.assertEqual(value, expected)

    def test_beta_requires_existing_stable_and_rejects_channel_rollback(self):
        old = {"version": "0.1.7", "macos": {"cos_url": "cos", "github_url": "github"},
               "channels": {"latest": {"version": "0.1.7"}}}
        for previous in (None, {}, {"version": "0.1.7"}, {**old, "channels": {"beta": []}}):
            with self.subTest(previous=previous), self.assertRaises(ValueError):
                manifest.build(self.directory, "0.1.8", self.verified, previous, channel="beta")
        for version in ("0.1.9-beta.1", "0.1.9", "invalid"):
            previous = copy.deepcopy(old)
            previous["channels"]["beta"] = {"version": version}
            with self.subTest(version=version), self.assertRaises(ValueError):
                manifest.build(self.directory, "0.1.8", self.verified, previous, channel="beta")
        with self.assertRaises(ValueError):
            manifest.build(self.directory, "0.1.8", self.verified, old, channel="unknown")

    def test_bad_digest_size_path_missing_zip_and_date_are_rejected(self):
        original = copy.deepcopy(self.info)
        for kind in ("digest", "size", "path", "zip", "date", "version", "duplicate"):
            self.info = copy.deepcopy(original)
            if kind == "digest": self.info["files"][0]["sha512"] = "A" * 88
            if kind == "size": self.info["files"][0]["size"] += 1
            if kind == "path": self.info["files"][0]["url"] = "../unexpected.zip"
            if kind == "zip": self.info["files"] = self.info["files"][:1]
            if kind == "date": self.info["releaseDate"] = "placeholder"
            if kind == "version": self.info["version"] = "0.1.7"
            if kind == "duplicate": self.info["files"].append(self.info["files"][0])
            self.save()
            with self.subTest(kind=kind), self.assertRaises(ValueError):
                manifest.build(self.directory, "0.1.8", self.verified)

    def test_newer_manifest_and_corrupt_release_bytes_stop(self):
        with self.assertRaises(ValueError):
            manifest.build(self.directory, "0.1.8", self.verified, {"version": "0.1.9"})
        name = manifest.assets("0.1.8")[1]
        (self.directory / name).write_bytes(b"corrupt")
        with self.assertRaisesRegex(ValueError, "校验和"):
            manifest.plans(self.directory, "0.1.8")

    def test_public_asset_failure_prevents_any_manifest_write(self):
        with patch.object(cos, "check_public_url", side_effect=ValueError("private asset")), \
             patch.object(cos, "immutable_client") as factory, self.assertRaisesRegex(ValueError, "private asset"):
            manifest.publish(self.directory, "0.1.8", self.directory / ".env.cos")
        factory.assert_not_called()

    def test_pointer_is_written_last_with_public_read_and_nocache(self):
        events = []
        client = Mock()
        client.put_object.side_effect = lambda **kw: events.append("put-manifest")
        def head(**kw):
            body = client.put_object.call_args.kwargs["Body"]
            return {"Content-Length": str(len(body)), "x-cos-meta-sha256": hashlib.sha256(body).hexdigest()}
        client.head_object.side_effect = head
        with patch.object(cos, "ROOT", self.directory), \
             patch.object(cos, "check_public_url", side_effect=lambda p: events.append(p["key"])), \
             patch.object(cos, "read_credentials", return_value={}), \
             patch.object(cos, "immutable_client", return_value=client), \
             patch.object(manifest, "read_current", return_value=None), \
             patch.object(manifest, "check_public", side_effect=lambda *a: events.append("verify-manifest")):
            result = manifest.publish(self.directory, "0.1.8", self.directory / ".env.cos")
        self.assertEqual(events[-2:], ["put-manifest", "verify-manifest"])
        self.assertEqual(len(events), 6)
        args = client.put_object.call_args.kwargs
        self.assertEqual(args["Key"], "latest-macos.json")
        self.assertEqual(args["ACL"], "public-read")
        self.assertEqual(args["ContentType"], "application/json")
        self.assertEqual(args["CacheControl"], "no-cache")
        self.assertEqual(result["status"], "published-and-verified")

    def test_beta_publication_keeps_stable_pointer_and_stable_metadata(self):
        old = {"version": "0.1.7", "macos": {"cos_url": "cos", "github_url": "github"},
               "channels": {"latest": {"version": "0.1.7", "custom": True}}}
        client = Mock()
        def head(**kw):
            body = client.put_object.call_args.kwargs["Body"]
            return {"Content-Length": str(len(body)), "x-cos-meta-sha256": hashlib.sha256(body).hexdigest()}
        client.head_object.side_effect = head
        with patch.object(cos, "ROOT", self.directory), \
             patch.object(cos, "check_public_url"), \
             patch.object(cos, "read_credentials", return_value={}), \
             patch.object(cos, "immutable_client", return_value=client), \
             patch.object(manifest, "read_current", return_value=old), \
             patch.object(manifest, "check_public"):
            result = manifest.publish(self.directory, "0.1.8", self.directory / ".env.cos", channel="beta")
        args = client.put_object.call_args.kwargs
        actual = json.loads(args["Body"])
        self.assertEqual(actual["version"], old["version"])
        self.assertEqual(actual["macos"], old["macos"])
        self.assertEqual(actual["channels"]["latest"], old["channels"]["latest"])
        self.assertEqual(actual["channels"]["beta"]["version"], "0.1.8")
        self.assertEqual(args["Metadata"]["x-cos-meta-release-version"], "0.1.7")
        self.assertEqual(args["Metadata"]["x-cos-meta-update-channel"], "beta")
        self.assertEqual(result["channel"], "beta")
        self.assertEqual(result["stable_version"], "0.1.7")


class RemoteManifestTests(ManifestFixture):
    """Objects mirrored by the ait release workflow: only latest-mac.yml and SHA256SUMS are local."""

    def setUp(self):
        super().setUp()
        self.remote = {name: {"status": "verified", **{key: plan[key] for key in ("key", "url", "size", "sha256")}}
                       for name, plan in self.verified.items()}
        for name in manifest.assets("0.1.8"):
            (self.directory / name).unlink()

    def public(self, value):
        body = json.dumps(value).encode()
        response = Mock(status=200)
        response.read.return_value = body
        response.__enter__ = Mock(return_value=response)
        response.__exit__ = Mock(return_value=False)
        return patch.object(manifest, "urlopen", return_value=response)

    def beta_manifest(self, beta):
        return {"version": "0.1.7", "macos": {"cos_url": "cos", "github_url": "github"},
                "channels": {"latest": {"version": "0.1.7"}, "beta": beta}}

    def test_stable_decision_compares_numeric_components_and_ignores_beta(self):
        for target, expected in (("0.3.9", "skipped"), ("0.3.10", "skipped"),
                                 ("0.3.11", "promotion-needed"), ("0.4.0", "promotion-needed")):
            pointer = {"version": "0.3.10", "channels": {"latest": {"version": "0.3.10"},
                                                       "beta": {"version": "1.0.0"}}}
            with self.subTest(target=target), self.public(pointer):
                result = manifest.check_stable(target)
            self.assertEqual(result["status"], expected)
            self.assertEqual(result["stable_version"], "0.3.10")

    def test_unknown_or_inconsistent_stable_versions_never_count_as_success(self):
        for pointer in (None, {}, {"version": "0.1.8"}, {"channels": []},
                        {"version": "0.1.8", "channels": {"latest": {"version": "0.1.9"}}},
                        {"version": "bad", "channels": {"latest": {"version": "bad"}}}):
            with self.subTest(pointer=pointer), self.public(pointer), self.assertRaises(ValueError):
                manifest.check_stable("0.1.8")

    def test_recover_delivery_only_from_matching_public_manifest(self):
        pointer = json.loads(manifest.build(self.directory, "0.1.8", self.remote, hash_files=False))
        with self.public(pointer):
            result = manifest.verify_stable(self.directory, "0.1.8", self.remote)
        body = (self.directory / manifest.KEY).read_bytes()
        self.assertEqual(result["sha256"], hashlib.sha256(body).hexdigest())
        pointer["macos"]["cos_url"] = "https://example.invalid/old"
        with self.public(pointer), self.assertRaisesRegex(ValueError, "不一致"):
            manifest.verify_stable(self.directory, "0.1.8", self.remote)
        self.assertEqual((self.directory / manifest.KEY).read_bytes(), body)

    def test_beta_channel_matching_the_updater_is_verified_without_installers(self):
        expected = manifest.channel_info(self.directory, "0.1.8", self.remote, hash_files=False)
        with self.public(self.beta_manifest({**expected, "carried": "over"})):
            result = manifest.verify_beta(self.directory, "0.1.8", self.remote)
        self.assertEqual(result["status"], "published-and-verified")
        self.assertEqual((result["beta"], result["stable"]), ("0.1.8", "0.1.7"))
        self.assertEqual(expected["files"][0]["url"], "files/v0.1.8/" + self.info["files"][0]["url"])

    def test_verify_beta_retries_transient_http_errors_and_fails_fast_on_404(self):
        expected = manifest.channel_info(self.directory, "0.1.8", self.remote, hash_files=False)
        body = json.dumps(self.beta_manifest(expected)).encode()
        response = Mock(status=200)
        response.read.return_value = body
        response.__enter__ = Mock(return_value=response)
        response.__exit__ = Mock(return_value=False)
        transient_502 = manifest.HTTPError("https://download.aitapp.cn/latest-macos.json", 502, "Bad Gateway", {}, None)
        with patch.object(manifest, "urlopen", side_effect=[manifest.URLError("timeout"), transient_502, response]) as opening, \
             patch.object(cos.time, "sleep") as sleep:
            result = manifest.verify_beta(self.directory, "0.1.8", self.remote)
        self.assertEqual(result["status"], "published-and-verified")
        self.assertEqual(opening.call_count, 3)
        self.assertEqual([call.args[0] for call in sleep.call_args_list], [1, 2])

        not_found = manifest.HTTPError("https://download.aitapp.cn/latest-macos.json", 404, "Not Found", {}, None)
        with patch.object(manifest, "urlopen", side_effect=not_found) as opening, \
             patch.object(cos.time, "sleep") as sleep, \
             self.assertRaisesRegex(ValueError, "HTTP 404"):
            manifest.verify_beta(self.directory, "0.1.8", self.remote)
        not_found.close()
        self.assertEqual(opening.call_count, 1)
        sleep.assert_not_called()

    def test_stale_or_mismatched_beta_channel_fails_and_newer_is_superseded(self):
        expected = manifest.channel_info(self.directory, "0.1.8", self.remote, hash_files=False)
        for beta, pattern in (({"version": "0.1.7"}, "尚未指向"), ({}, "尚未指向"),
                              ({**expected, "sha512": "other"}, "sha512"),
                              ({**expected, "files": expected["files"][:1]}, "files")):
            with self.subTest(beta=beta), self.public(self.beta_manifest(beta)), self.assertRaisesRegex(ValueError, pattern):
                manifest.verify_beta(self.directory, "0.1.8", self.remote)
        with self.public(self.beta_manifest({"version": "0.1.9"})):
            self.assertEqual(manifest.verify_beta(self.directory, "0.1.8", self.remote)["status"], "superseded")

    def test_remote_plans_require_checksums_and_an_intact_updater(self):
        self.assertEqual(manifest.remote_plans(self.directory, "0.1.8", self.remote)[manifest.assets("0.1.8")[0]]["url"],
                         self.remote[manifest.assets("0.1.8")[0]]["url"])
        wrong = copy.deepcopy(self.remote)
        wrong[manifest.assets("0.1.8")[1]]["sha256"] = "0" * 64
        with self.assertRaisesRegex(ValueError, "COS 核验记录"):
            manifest.remote_plans(self.directory, "0.1.8", wrong)
        (self.directory / "latest-mac.yml").write_text("{}")
        with self.assertRaisesRegex(ValueError, "校验和"):
            manifest.remote_plans(self.directory, "0.1.8", self.remote)

    def test_stable_publication_from_remote_objects_rechecks_them_first(self):
        events = []
        client = Mock()
        client.put_object.side_effect = lambda **kw: events.append("put-manifest")
        def head(**kw):
            body = client.put_object.call_args.kwargs["Body"]
            return {"Content-Length": str(len(body)), "x-cos-meta-sha256": hashlib.sha256(body).hexdigest()}
        client.head_object.side_effect = head
        with patch.object(cos, "ROOT", self.directory), \
             patch.object(cos, "check_public_url", side_effect=lambda p: events.append(p["key"])), \
             patch.object(cos, "read_credentials", return_value={}), \
             patch.object(cos, "immutable_client", return_value=client), \
             patch.object(manifest, "read_current", return_value=self.beta_manifest({"version": "0.1.8"})), \
             patch.object(manifest, "check_public"):
            result = manifest.publish(self.directory, "0.1.8", self.directory / ".env.cos", verified=self.remote)
        self.assertEqual(events, [*(f"v0.1.8/{name}" for name in manifest.assets("0.1.8")), "put-manifest"])
        body = json.loads(client.put_object.call_args.kwargs["Body"])
        self.assertEqual(body["version"], "0.1.8")
        self.assertEqual(body["channels"]["latest"]["sha512"], self.info["sha512"])
        self.assertTrue(body["macos"]["cos_url"].endswith("/v0.1.8/Ait-0.1.8-macos-arm64.dmg"))
        self.assertEqual(result["channel"], "latest")


if __name__ == "__main__":
    unittest.main()
