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


class MacosManifestTests(unittest.TestCase):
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


if __name__ == "__main__":
    unittest.main()
