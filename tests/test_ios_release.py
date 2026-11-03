import hashlib
import json
from pathlib import Path
import plistlib
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import release_orchestrator as release

INFO = "apps/mobile/ios/Ait/Info.plist"
LOCK = "apps/mobile/ios/Podfile.lock"
SPEC = {"name": "ExpoTwoWayAudio", "version": "0.1.27", "checksum": "f" * 40}


class IosSourceValidationTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.repo = self.root / "client source"
        self.output = self.root / "snapshot"
        self.repo.mkdir()
        files = {
            "Cargo.toml": '[workspace.package]\nversion = "0.1.27"\n',
            "package.json": json.dumps({"version": "0.1.27", "workspaces": [
                "apps/mobile", "packages/expo-two-way-audio"]}),
            "package-lock.json": "{}\n",
            "scripts/release-version.mjs": "export const version = '0.1.27';\n",
            "scripts/verify-release-version.mjs": "import {version} from './release-version.mjs';\n"
                "if (process.argv[2] !== `v${version}`) process.exit(1);\n",
            "apps/mobile/package.json": '{"version":"0.1.27"}\n',
            "apps/mobile/native-release-version.js": "exports.getNativeReleaseVersion = version => "
                "({appVersion: version, iosBuildNumber: '1027999'});\n",
            "packages/expo-two-way-audio/package.json": '{"version":"0.1.27"}\n',
            "packages/expo-two-way-audio/ios/ExpoTwoWayAudio.podspec": "# fixture podspec\n",
            "apps/mobile/ios/Podfile": "platform :ios, '16.0'\n\n",
            "apps/mobile/ios/Gemfile": 'gem "cocoapods", "= 1.16.2"\n',
            "apps/mobile/ios/Gemfile.lock": "GEM\n  specs:\n    cocoapods (1.16.2)\n",
        }
        for name, content in files.items():
            target = self.repo / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content)
        self.set_info()
        podfile = (self.repo / "apps/mobile/ios/Podfile").read_bytes()
        self.lock = {"PODS": [{"ExpoTwoWayAudio (0.1.27)": ["ExpoModulesCore"]}],
                     "SPEC CHECKSUMS": {SPEC["name"]: SPEC["checksum"]},
                     "EXTERNAL SOURCES": {SPEC["name"]: {":path": "../../../packages/expo-two-way-audio/ios"}},
                     "PODFILE CHECKSUM": hashlib.sha1(podfile).hexdigest(), "COCOAPODS": "1.16.2"}
        self.set_lock()
        self.git("init", "-b", "main")
        self.git("config", "user.name", "Release Test")
        self.git("config", "user.email", "release-test@example.invalid")

    def git(self, *args):
        return subprocess.check_output(["git", "-C", str(self.repo), *args], text=True).strip()

    def commit(self):
        self.git("add", ".")
        self.git("commit", "-m", "source fixture")
        return self.git("rev-parse", "HEAD")

    def set_info(self, version="0.1.27", build="1027999"):
        (self.repo / INFO).parent.mkdir(parents=True, exist_ok=True)
        (self.repo / INFO).write_bytes(plistlib.dumps({
            "CFBundleShortVersionString": version, "CFBundleVersion": build}))

    def set_lock(self):
        (self.repo / LOCK).write_text(yaml.safe_dump(self.lock))

    def verify(self, commit):
        release.verify_source(self.repo, commit, "v0.1.27", self.output)

    def test_stale_plist_in_locked_commit_is_rejected_even_if_checkout_is_fixed(self):
        self.set_info(version="0.1.25")
        commit = self.commit()
        self.set_info()
        with self.assertRaisesRegex(ValueError, "iOS.*0.1.25.*0.1.27"):
            self.verify(commit)

    def test_stale_source_build_number_is_rejected(self):
        self.set_info(build="1025999")
        commit = self.commit()
        with self.assertRaisesRegex(ValueError, "CFBundleVersion.*1025999.*1027999"):
            self.verify(commit)

    def test_stale_local_pod_version_is_rejected(self):
        self.lock["PODS"] = [{"ExpoTwoWayAudio (0.1.25)": ["ExpoModulesCore"]}]
        self.set_lock()
        commit = self.commit()
        with self.assertRaisesRegex(ValueError, "ExpoTwoWayAudio.*0.1.25.*0.1.27"):
            self.verify(commit)

    def test_podfile_checksum_uses_exact_committed_bytes(self):
        self.lock["PODFILE CHECKSUM"] = "0" * 40
        self.set_lock()
        commit = self.commit()
        with self.assertRaisesRegex(ValueError, "PODFILE CHECKSUM"):
            self.verify(commit)

    def test_stale_local_podspec_checksum_is_rejected(self):
        self.lock["SPEC CHECKSUMS"][SPEC["name"]] = "0" * 40
        self.set_lock()
        commit = self.commit()
        with patch.object(release.ios_release, "podspec_metadata", return_value=SPEC), \
             self.assertRaisesRegex(ValueError, "ExpoTwoWayAudio.*checksum"):
            self.verify(commit)

    def test_valid_commit_is_checked_independently_of_checkout(self):
        commit = self.commit()
        self.set_info(version="0.1.25")
        with patch.object(release.ios_release, "podspec_metadata", return_value=SPEC) as metadata:
            self.verify(commit)
        self.assertEqual((self.output / "apps/mobile/ios/Podfile").read_bytes(),
                         (self.repo / "apps/mobile/ios/Podfile").read_bytes())
        self.assertEqual(plistlib.loads((self.output / INFO).read_bytes())["CFBundleShortVersionString"], "0.1.27")
        self.assertEqual(plistlib.loads((self.repo / INFO).read_bytes())["CFBundleShortVersionString"], "0.1.25")
        self.assertEqual(metadata.call_args.args, (self.output, "1.16.2"))

    def test_missing_native_source_file_is_rejected(self):
        (self.repo / INFO).unlink()
        commit = self.commit()
        with self.assertRaisesRegex(ValueError, "Info.plist"):
            self.verify(commit)

    def test_mismatched_cocoapods_pin_is_rejected(self):
        self.lock["COCOAPODS"] = "1.17.0"
        self.set_lock()
        commit = self.commit()
        with self.assertRaisesRegex(ValueError, "CocoaPods"):
            self.verify(commit)


if __name__ == "__main__":
    unittest.main()
