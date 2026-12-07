import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import cos_upload as cos
from qcloud_cos.cos_exception import CosServiceError
from requests import Response


class CosUploadTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.config = cos.target()
        (self.root / "config").mkdir()
        (self.root / "config/cos.json").write_text(json.dumps(self.config))
        self.root_patch = patch.object(cos, "ROOT", self.root)
        self.root_patch.start()
        self.addCleanup(self.root_patch.stop)
        self.file = self.root / "Ait-0.2.0-macos-arm64.dmg"
        self.file.write_bytes(b"test release artifact")
        self.plan = cos.upload_plan(self.file, "v0.2.0")
        self.headers = {"Content-Length": str(self.plan["size"]), "x-cos-meta-sha256": self.plan["sha256"]}

    def test_preview_from_other_directory_without_credentials(self):
        entry = Path(cos.__file__).resolve().parent / "cos"
        result = subprocess.run(
            [str(entry), "upload", str(self.file), "--version", "v0.2.0", "--dry-run"],
            cwd=self.root, capture_output=True, text=True, check=True,
        )
        plan = json.loads(result.stdout)
        self.assertEqual(plan["status"], "dry-run")
        self.assertEqual(plan["sha256"], hashlib.sha256(self.file.read_bytes()).hexdigest())
        self.assertEqual(plan["url"], f"{cos.public_base(self.config)}/{self.file.name}")

    def test_public_base_uses_the_custom_domain_or_falls_back_to_the_default(self):
        self.assertEqual(cos.public_base({**self.config, "public_base_url": "https://download.aitapp.cn"}),
                         "https://download.aitapp.cn")
        default = {key: value for key, value in self.config.items() if key != "public_base_url"}
        self.assertEqual(cos.public_base(default), f"https://{default['bucket']}.cos.{default['region']}.myqcloud.com")
        for bad in ("http://download.aitapp.cn", "https://download.aitapp.cn/", "https://download.aitapp.cn/v1"):
            (self.root / "config/cos.json").write_text(json.dumps({**default, "public_base_url": bad}))
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "public_base_url"):
                cos.target()

    def test_preview_never_reads_credentials_or_connects(self):
        with patch.object(sys, "argv", ["cos", "upload", str(self.file), "--version", "0.2.0", "--dry-run"]), \
             patch.object(cos, "remote_operation", side_effect=AssertionError("network attempted")), \
             patch.object(cos, "read_credentials", side_effect=AssertionError("credentials accessed")), \
             contextlib.redirect_stdout(io.StringIO()):
            cos.main()

    def test_mismatched_version_and_checksum_stop_before_network(self):
        for version, checksum in (("0.2.1", None), ("0.2.0", "0" * 64), ("../0.2.0", None)):
            with self.subTest(version=version, checksum=checksum), self.assertRaises(ValueError):
                cos.upload_plan(self.file, version, checksum)

    def test_version_directory_keeps_the_filename_and_bucket(self):
        plan = cos.upload_plan(self.file, "0.2.0", version_directory=True)
        self.assertEqual(plan["key"], "v0.2.0/" + self.file.name)
        self.assertTrue(plan["url"].endswith("/v0.2.0/" + self.file.name))
        self.assertEqual(plan["sha256"], self.plan["sha256"])

    def test_actual_sdk_allows_only_root_manifest_replacement(self):
        requests = []
        def respond(request, **kwargs):
            requests.append(request)
            response = Response()
            response.status_code = 200
            response.headers["ETag"] = '"fake-etag"'
            response._content = b""
            return response
        client = cos.immutable_client(self.config, {"COS_SECRET_ID": "fake-id", "COS_SECRET_KEY": "fake-key"}, mutable_manifest=True)
        with patch("requests.sessions.Session.send", side_effect=respond):
            for key in ("latest-macos.json", "v0.2.0/latest-macos.json", "v0.2.0/" + self.file.name):
                client.put_object(Bucket=self.config["bucket"], Key=key, Body=b"fixture", EnableMD5=True)
        self.assertNotIn("x-cos-forbid-overwrite", requests[0].headers)
        for request in requests[1:]:
            self.assertIn(request.headers["x-cos-forbid-overwrite"], ("true", b"true"))
            authorization = request.headers["Authorization"]
            self.assertIn("x-cos-forbid-overwrite", authorization.decode() if isinstance(authorization, bytes) else authorization)

    def test_configure_saves_private_file_without_executing_values(self):
        marker = self.root / "should-not-exist"
        values = {"COS_SECRET_ID": "fake-id", "COS_SECRET_KEY": f"$(touch {marker})", "COS_TOKEN": ""}
        cos.save_credentials(values)
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(cos.read_credentials(self.root / ".env.cos"), values)
        self.assertEqual(stat.S_IMODE((self.root / ".env.cos").stat().st_mode), 0o600)
        self.assertFalse(marker.exists())

    def test_partial_environment_never_mixes_with_file_credentials(self):
        cos.save_credentials({"COS_SECRET_ID": "file-id", "COS_SECRET_KEY": "file-key", "COS_TOKEN": "old-token"})
        with patch.dict(os.environ, {"COS_SECRET_ID": "new-id"}, clear=True), self.assertRaises(ValueError):
            cos.read_credentials(self.root / ".env.cos")
        with patch.dict(os.environ, {"COS_SECRET_ID": "new-id", "COS_SECRET_KEY": "new-key"}, clear=True):
            self.assertEqual(cos.read_credentials(self.root / ".env.cos")["COS_TOKEN"], "")

    def test_existing_matching_object_skips_upload(self):
        client = Mock()
        client.head_object.return_value = self.headers
        with patch.object(cos, "check_public_url") as public_check:
            result = cos.publish(client, CosServiceError, self.plan)
        self.assertEqual(result["status"], "already-present")
        client.upload_file.assert_not_called()
        public_check.assert_called_once_with(self.plan)

    def test_conflicting_or_unverifiable_existing_object_is_preserved(self):
        for headers in ({"Content-Length": str(self.plan["size"])}, {**self.headers, "x-cos-meta-sha256": "other"}):
            client = Mock()
            client.head_object.return_value = headers
            with self.subTest(headers=headers), self.assertRaises(ValueError):
                cos.publish(client, CosServiceError, self.plan)
            client.upload_file.assert_not_called()

    def test_head_auth_failure_never_becomes_upload(self):
        client = Mock()
        client.head_object.side_effect = CosServiceError("HEAD", "denied", 403)
        with self.assertRaises(CosServiceError):
            cos.publish(client, CosServiceError, self.plan)
        client.upload_file.assert_not_called()

    def test_new_upload_checks_remote_and_public_metadata(self):
        client = Mock()
        client.head_object.side_effect = [CosServiceError("HEAD", "not found", 404), self.headers]
        with patch.object(cos, "check_public_url") as public_check:
            result = cos.publish(client, CosServiceError, self.plan)
        self.assertEqual(result["status"], "uploaded")
        self.assertTrue(client.upload_file.call_args.kwargs["EnableMD5"])
        public_check.assert_called_once_with(self.plan)

    def test_storage_only_upload_skips_the_public_download_check(self):
        client = Mock()
        client.head_object.side_effect = [CosServiceError("HEAD", "not found", 404), self.headers]
        with patch.object(cos, "check_public_url") as public_check:
            result = cos.publish(client, CosServiceError, self.plan, public=False)
        self.assertEqual(result["status"], "uploaded")
        self.assertEqual(result["public_download"], "not-verified")
        public_check.assert_not_called()

    def test_storage_only_upload_still_rejects_wrong_metadata(self):
        client = Mock()
        client.head_object.side_effect = [CosServiceError("HEAD", "not found", 404), {**self.headers, "x-cos-meta-sha256": "other"}]
        with self.assertRaises(ValueError):
            cos.publish(client, CosServiceError, self.plan, public=False)

    def test_incorrect_uploaded_object_never_reports_success(self):
        client = Mock()
        client.head_object.side_effect = [CosServiceError("HEAD", "not found", 404), {**self.headers, "Content-Length": "1"}]
        with patch.object(cos, "check_public_url") as public_check, self.assertRaises(ValueError):
            cos.publish(client, CosServiceError, self.plan)
        public_check.assert_not_called()

    def test_private_download_is_a_failed_verification(self):
        error = cos.urllib.error.HTTPError(self.plan["url"], 403, "Forbidden", {}, None)
        with patch.object(cos.urllib.request, "urlopen", side_effect=error) as opening, \
             patch.object(cos.time, "sleep") as sleep, \
             self.assertRaisesRegex(ValueError, "403"):
            cos.check_public_url(self.plan)
        error.close()
        self.assertEqual(opening.call_count, 1)
        sleep.assert_not_called()

    def test_public_download_retries_transient_errors_then_succeeds(self):
        head = Mock()
        head.status, head.headers = 200, self.headers
        partial = Mock()
        partial.status, partial.headers = 206, {"Content-Range": f"bytes 0-0/{self.plan['size']}"}
        partial.read.return_value = self.file.read_bytes()[:1]
        for response in (head, partial):
            response.__enter__ = Mock(return_value=response)
            response.__exit__ = Mock(return_value=False)
        transient_503 = cos.urllib.error.HTTPError(self.plan["url"], 503, "Service Unavailable", {}, None)
        with patch.object(cos.urllib.request, "urlopen",
                          side_effect=[cos.urllib.error.URLError("reset"), head, transient_503, partial]) as opening, \
             patch.object(cos.time, "sleep") as sleep:
            cos.check_public_url(self.plan)
        self.assertEqual(opening.call_count, 4)
        self.assertEqual([call.args[0] for call in sleep.call_args_list], [1, 1])

    def test_public_download_checks_single_range_and_actual_byte(self):
        head = Mock()
        head.status, head.headers = 200, self.headers
        partial = Mock()
        partial.status, partial.headers = 206, {"Content-Range": f"bytes 0-0/{self.plan['size']}"}
        partial.read.return_value = self.file.read_bytes()[:1]
        for response in (head, partial):
            response.__enter__ = Mock(return_value=response)
            response.__exit__ = Mock(return_value=False)
        with patch.object(cos.urllib.request, "urlopen", side_effect=[head, partial]) as opening:
            cos.check_public_url(self.plan)
        self.assertEqual(opening.call_args.args[0].get_header("Range"), "bytes=0-0")
        partial.read.return_value = b"wrong"
        with patch.object(cos.urllib.request, "urlopen", side_effect=[head, partial]), self.assertRaisesRegex(ValueError, "Range"):
            cos.check_public_url(self.plan)

    def test_remote_object_without_local_file_checks_metadata_and_one_byte_range(self):
        remote = {key: self.plan[key] for key in ("key", "url", "size", "sha256")}
        head = Mock()
        head.status, head.headers = 200, self.headers
        partial = Mock()
        partial.status, partial.headers = 206, {"Content-Range": f"bytes 0-0/{self.plan['size']}"}
        for response in (head, partial):
            response.__enter__ = Mock(return_value=response)
            response.__exit__ = Mock(return_value=False)
        for served, ok in ((b"x", True), (b"xy", False), (b"", False)):
            partial.read.return_value = served
            with self.subTest(served=served), patch.object(cos.urllib.request, "urlopen", side_effect=[head, partial]):
                if ok:
                    cos.check_public_url(remote)
                else:
                    with self.assertRaisesRegex(ValueError, "Range"):
                        cos.check_public_url(remote)
        head.headers = {**self.headers, "x-cos-meta-sha256": "0" * 64}
        with patch.object(cos.urllib.request, "urlopen", side_effect=[head]), self.assertRaisesRegex(ValueError, "SHA-256"):
            cos.check_public_url(remote)

    def test_versioned_bucket_blocks_writes(self):
        args = SimpleNamespace(command="upload", env_file=self.root / ".env.cos")
        client = Mock()
        for status in ("Enabled", "Suspended"):
            client.get_bucket_versioning.return_value = {"Status": status}
            with self.subTest(status=status), patch.object(cos, "read_credentials", return_value={}), \
                 patch.object(cos, "immutable_client", return_value=client), self.assertRaises(ValueError):
                cos.remote_operation(args, self.plan)
        client.upload_file.assert_not_called()

    def test_actual_sdk_signs_no_overwrite_for_simple_and_multipart_upload(self):
        requests = []

        def respond(request, **kwargs):
            requests.append(request)
            query = parse_qs(urlsplit(request.url).query, keep_blank_values=True)
            response = Response()
            response.status_code = 200
            response.headers["ETag"] = '"fake-etag"'
            if request.method == "GET":
                response._content = b"<ListMultipartUploadsResult><Bucket>test</Bucket></ListMultipartUploadsResult>"
            elif request.method == "POST" and "uploads" in query:
                response._content = b"<InitiateMultipartUploadResult><UploadId>fake-upload</UploadId></InitiateMultipartUploadResult>"
            elif request.method == "POST" and "uploadId" in query:
                response._content = b'<CompleteMultipartUploadResult><ETag>"fake-etag"</ETag></CompleteMultipartUploadResult>'
            else:
                response._content = b""
            return response

        client = cos.immutable_client(self.config, {"COS_SECRET_ID": "fake-id", "COS_SECRET_KEY": "fake-key"})
        with patch("requests.sessions.Session.send", side_effect=respond):
            client.upload_file(Bucket=self.config["bucket"], Key=self.file.name, LocalFilePath=str(self.file), EnableMD5=True)
            self.file.write_bytes(b"a" * (1024 * 1024 + 1))
            client.upload_file(Bucket=self.config["bucket"], Key=self.file.name, LocalFilePath=str(self.file), PartSize=1, EnableMD5=True)
        commits = [request for request in requests
                   if (request.method == "PUT" and "uploadId=" not in request.url)
                   or (request.method == "POST" and "uploadId=" in request.url)]
        self.assertEqual(len(commits), 2)
        for request in commits:
            headers = {key: value.decode() if isinstance(value, bytes) else value
                       for key, value in request.headers.items()}
            self.assertEqual(headers["x-cos-forbid-overwrite"], "true")
            self.assertIn("x-cos-forbid-overwrite", headers["Authorization"])
        part_requests = [request for request in requests if request.method == "PUT" and "partNumber=" in request.url]
        self.assertEqual(len(part_requests), 2)
        self.assertTrue(all("Content-MD5" in request.headers for request in part_requests))


if __name__ == "__main__":
    unittest.main()
