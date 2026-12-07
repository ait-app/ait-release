#!/usr/bin/env python3
"""Configure, check, and upload versioned Ait release assets to the fixed COS target."""

import argparse
import getpass
import hashlib
import json
import logging
import os
from pathlib import Path
import re
import shlex
import sys
import tempfile
import time
import urllib.error
import urllib.request
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
CREDENTIAL_NAMES = ("COS_SECRET_ID", "COS_SECRET_KEY", "COS_TOKEN")
VERSION = r"[0-9]+\.[0-9]+\.[0-9]+(?:-[0-9A-Za-z]+(?:[.-][0-9A-Za-z]+)*)?"
PUBLIC_RETRY_DELAYS = (1, 2, 4)


def target():
    config = json.loads((ROOT / "config/cos.json").read_text())
    bucket, region, prefix = (config[name] for name in ("bucket", "region", "key_prefix"))
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]*-[0-9]+", bucket):
        raise ValueError("config/cos.json 的 bucket 无效。")
    if not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)+", region):
        raise ValueError("config/cos.json 的 region 无效。")
    if not re.fullmatch(r"(?:[A-Za-z0-9_-]+/)*", prefix):
        raise ValueError("key_prefix 应为空或以 / 结尾的相对目录。")
    if "public_base_url" in config and not re.fullmatch(r"https://[a-z0-9]+(?:[.-][a-z0-9]+)*\.[a-z]{2,}", config["public_base_url"]):
        raise ValueError("config/cos.json 的 public_base_url 应为不带路径的 https://域名。")
    return config


def default_base(config):
    return f"https://{config['bucket']}.cos.{config['region']}.myqcloud.com"


def public_base(config=None):
    # The custom domain serves the same bucket; the default domain refuses APK/IPA downloads.
    config = config or target()
    return config.get("public_base_url") or default_base(config)


def read_credentials(env_file):
    # Select one complete source so a temporary token cannot leak into another key pair.
    if any(name in os.environ for name in CREDENTIAL_NAMES):
        values = {name: os.environ.get(name, "").strip() for name in CREDENTIAL_NAMES}
    else:
        values = {}
        if env_file.is_file():
            for number, line in enumerate(env_file.read_text().splitlines(), 1):
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                name, separator, value = line.partition("=")
                name = name.strip()
                if not separator or name not in CREDENTIAL_NAMES or name in values:
                    raise ValueError(f"凭据文件第 {number} 行无效；仅支持 COS_SECRET_ID、COS_SECRET_KEY、COS_TOKEN。")
                try:
                    parts = shlex.split(value, comments=True)
                except ValueError:
                    raise ValueError(f"凭据文件第 {number} 行引号不完整。") from None
                if len(parts) > 1:
                    raise ValueError(f"凭据文件第 {number} 行的值含空格，请加引号。")
                values[name] = parts[0] if parts else ""
    if not values.get("COS_SECRET_ID") or not values.get("COS_SECRET_KEY"):
        raise ValueError("缺少 COS 凭据。请在本机终端执行 ./scripts/cos configure，或设置完整的 COS 环境变量。")
    return values


def save_credentials(values):
    destination = ROOT / ".env.cos"
    if destination.is_symlink():
        raise ValueError(".env.cos 是符号链接，请改用本地普通文件。")
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", dir=ROOT, prefix=".env.cos.", delete=False) as stream:
            temporary = Path(stream.name)
            os.chmod(temporary, 0o600)
            for name in CREDENTIAL_NAMES:
                stream.write(f"{name}={shlex.quote(values.get(name, ''))}\n")
        os.replace(temporary, destination)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def configure():
    if not sys.stdin.isatty():
        raise ValueError("configure 需要交互终端，请由用户在本机终端运行。")
    values = {name: getpass.getpass(f"{name}{'（永久密钥直接回车）' if name == 'COS_TOKEN' else ''}: ").strip()
              for name in CREDENTIAL_NAMES}
    if not values["COS_SECRET_ID"] or not values["COS_SECRET_KEY"]:
        raise ValueError("SecretId 和 SecretKey 均需填写，未写入配置。")
    save_credentials(values)
    print("已保存 .env.cos（权限 600，已被 Git 忽略）。运行 ./scripts/cos check 检查连接。")


def upload_plan(file, version, expected_sha256=None, version_directory=False):
    version = version.removeprefix("v")
    if not re.fullmatch(VERSION, version):
        raise ValueError("版本应为 0.2.0 或 0.2.0-beta.1，可带 v 前缀。")
    file = file.expanduser().absolute()
    if not re.fullmatch(rf"Ait-{re.escape(version)}-[A-Za-z0-9][A-Za-z0-9._-]*", file.name):
        raise ValueError("文件名必须为 Ait-<本次版本>-<平台及扩展名>，例如 Ait-0.2.0-macos-arm64.dmg。")
    if not file.is_file() or file.stat().st_size == 0:
        raise ValueError("上传文件不存在、不是普通文件或内容为空。")
    with file.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    if expected_sha256 is not None and digest != expected_sha256.lower():
        raise ValueError("文件 SHA-256 与 --sha256 不一致，已停止上传。")
    config = target()
    key = config["key_prefix"] + (f"v{version}/" if version_directory else "") + file.name
    return {
        "file": str(file), "version": version,
        "bucket": config["bucket"], "region": config["region"], "key": key,
        "url": f"{public_base(config)}/{key}",
        "size": file.stat().st_size, "sha256": digest,
    }


def require_same_object(headers, plan):
    headers = {key.lower(): value for key, value in headers.items()}
    if str(headers.get("content-length")) != str(plan["size"]) or headers.get("x-cos-meta-sha256") != plan["sha256"]:
        raise ValueError("COS 对象大小或 SHA-256 元数据不一致；保留现有对象，请核查文件或使用新版本。")


def urlopen_public(request, timeout=30, opener=None):
    """Open a read-only public URL, retrying transient network, 429 and 5xx errors."""
    open_url = opener or urllib.request.urlopen
    for delay in (*PUBLIC_RETRY_DELAYS, None):
        try:
            return open_url(request, timeout=timeout)
        except urllib.error.HTTPError as error:
            if (error.code != 429 and not 500 <= error.code < 600) or delay is None:
                raise
            error.close()
        except (urllib.error.URLError, TimeoutError):
            if delay is None:
                raise
        time.sleep(delay)


def check_public_url(plan):
    # Without a local "file" (objects the ait release workflow mirrored), the size and SHA-256
    # metadata stand in for the byte comparison; the Range response must still be one byte.
    name = plan["key"].rsplit("/", 1)[-1]
    request = urllib.request.Request(plan["url"], method="HEAD")
    try:
        with urlopen_public(request, timeout=30) as response:
            if response.status != 200:
                raise ValueError(f"COS 对象 {name} 的匿名 HEAD 未返回 200；请检查下载权限。")
            require_same_object(dict(response.headers), plan)
        request = urllib.request.Request(plan["url"], headers={"Range": "bytes=0-0"})
        with urlopen_public(request, timeout=30) as response:
            served = response.read(2)
            if plan.get("file"):
                with Path(plan["file"]).open("rb") as local:
                    expected = local.read(1)
            else:
                expected = served[:1]
            if (response.status != 206 or response.headers.get("Content-Range") != f"bytes 0-0/{plan['size']}"
                    or len(served) != 1 or served != expected):
                raise ValueError(f"COS 对象 {name} 的匿名单段 Range 下载校验失败。")
    except urllib.error.HTTPError as error:
        raise ValueError(f"COS 对象 {name} 的公开下载检查失败（HTTP {error.code}）；请检查对象与下载权限后重试。") from None
    except (urllib.error.URLError, TimeoutError):
        raise ValueError(f"COS 对象 {name} 的公开下载检查无法连接；网络恢复后可重试。") from None


def publish(client, service_error, plan, public=True):
    # public=False still verifies size and SHA-256 metadata; it only skips the anonymous download
    # check, for file types the COS default domain refuses to serve (APK/IPA DownloadForbidden).
    params = {name: plan[name.lower()] for name in ("Bucket", "Key")}
    try:
        existing = client.head_object(**params)
    except service_error as error:
        # HEAD responses may have no XML error body. Other statuses fail closed.
        if error.get_status_code() != 404:
            raise
        existing = None
    if existing is not None:
        require_same_object(existing, plan)
        status = "already-present"
    else:
        client.upload_file(
            **params, LocalFilePath=plan["file"], PartSize=16, MAXThread=4, EnableMD5=True,
            ContentType="application/octet-stream",
            ContentDisposition=f'attachment; filename="{Path(plan["file"]).name}"',
            CacheControl="public, max-age=31536000, immutable",
            ACL="public-read",
            Metadata={"x-cos-meta-sha256": plan["sha256"], "x-cos-meta-release-version": plan["version"]},
        )
        require_same_object(client.head_object(**params), plan)
        status = "uploaded"
    if public:
        check_public_url(plan)
    return {"status": status, "public_download": "verified" if public else "not-verified", **plan}


def immutable_client(config, values, mutable_manifest=False):
    try:
        from qcloud_cos import CosConfig, CosS3Client
    except ImportError:
        raise ValueError("请先执行 python3 -m venv .venv 和 .venv/bin/python -m pip install -r requirements.txt。") from None

    class ImmutableClient(CosS3Client):
        def send_request(self, method, url, **kwargs):
            params = kwargs.get("params", {})
            # SDK 1.9.44 upload_file drops extra headers at multipart completion.
            # Add this header at the transport hook, before requests signs the request.
            manifest_put = mutable_manifest and method == "PUT" and urlsplit(url).path == "/latest-macos.json"
            if not manifest_put and ((method == "PUT" and "uploadId" not in params) or (method == "POST" and "uploadId" in params)):
                kwargs.setdefault("headers", {})["x-cos-forbid-overwrite"] = "true"
            return super().send_request(method, url, **kwargs)

    logger = logging.getLogger("qcloud_cos")
    logger.setLevel(logging.CRITICAL)
    logger.addHandler(logging.NullHandler())
    logger.propagate = False
    return ImmutableClient(CosConfig(
        Region=config["region"], SecretId=values["COS_SECRET_ID"], SecretKey=values["COS_SECRET_KEY"],
        Token=values.get("COS_TOKEN") or None, Scheme="https", Timeout=60,
    ), retry=3)


def remote_operation(args, plan=None, *, public=True):
    config = target()
    values = read_credentials(args.env_file)
    client = immutable_client(config, values)
    from qcloud_cos.cos_exception import CosClientError, CosServiceError
    from requests.exceptions import RequestException
    try:
        versioning = client.get_bucket_versioning(Bucket=config["bucket"]).get("Status", "Disabled")
        if versioning not in ("Disabled", ""):
            raise ValueError("目标桶启用或暂停了版本控制，防覆盖头不能提供本入口要求的保证；请先核查桶设置。")
        if args.command == "check":
            client.list_multipart_uploads(Bucket=config["bucket"], MaxUploads=1)
            return {"status": "read-access-ok", "bucket": config["bucket"], "region": config["region"],
                    "note": "已验证鉴权、桶配置与分块列表读取；上传权限需在实际上传时验证。"}
        return publish(client, CosServiceError, plan, public=public)
    except CosServiceError as error:
        raise ValueError(f"COS 请求失败：HTTP {error.get_status_code()}，{error.get_error_code()}，request_id={error.get_request_id()}。") from None
    except (CosClientError, RequestException):
        raise ValueError("COS 客户端请求失败，请检查网络与凭据有效期后重试。") from None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("configure", help="在终端隐藏输入凭据并写入 .env.cos")
    check = commands.add_parser("check", help="只读检查 COS 鉴权与桶配置")
    upload = commands.add_parser("upload", help="上传带版本号的 Ait 安装包")
    manifest = commands.add_parser("publish-macos", help="复核版本目录文件后，最后发布根目录 macOS 清单")
    manifest.add_argument("directory", type=Path)
    manifest.add_argument("--version", required=True)
    manifest.add_argument("--channel", choices=("latest", "beta"), default="latest",
                          help="更新通道；beta 仅修改 channels.beta，保留稳定版入口与 latest")
    for command in (check, upload, manifest):
        command.add_argument("--env-file", type=Path, default=ROOT / ".env.cos")
    upload.add_argument("file", type=Path)
    upload.add_argument("--version", required=True)
    upload.add_argument("--sha256", help="GitHub Release SHA256SUMS 中的预期值")
    upload.add_argument("--dry-run", action="store_true", help="离线输出目标和 SHA-256，不读取凭据、不联网")
    upload.add_argument("--version-directory", action="store_true", help="上传到 v<version>/，保留旧版目录")
    args = parser.parse_args()
    if args.command == "configure":
        configure()
        return
    if args.command == "publish-macos":
        import macos_manifest
        print(json.dumps(macos_manifest.publish(args.directory, args.version.removeprefix("v"), args.env_file,
                                               channel=args.channel), ensure_ascii=False, indent=2))
        return
    plan = upload_plan(args.file, args.version, args.sha256, args.version_directory) if args.command == "upload" else None
    result = {"status": "dry-run", **plan} if plan is not None and args.dry_run else remote_operation(args, plan)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError) as error:
        print(f"错误：{error}", file=sys.stderr)
        sys.exit(1)
    except (KeyboardInterrupt, EOFError):
        print("已取消。", file=sys.stderr)
        sys.exit(130)
