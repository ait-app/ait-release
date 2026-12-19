"""Publish the mutable macOS pointer only after all immutable assets are readable."""

import base64
import copy
from datetime import datetime
import fcntl
import hashlib
import json
from pathlib import Path
import re
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

import yaml

import cos_upload as cos

KEY = "latest-macos.json"
LIMIT = 16 * 1024


def assets(version):
    return [f"Ait-{version}-macos-arm64{suffix}" for suffix in (".dmg", ".zip", ".zip.blockmap", ".dmg.blockmap")]


def stable(version):
    if not isinstance(version, str) or not re.fullmatch(r"(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)", version):
        raise ValueError("macOS 正式清单需要 X.Y.Z 版本。")
    return tuple(map(int, version.split(".")))


def read_updater(path):
    class Loader(yaml.SafeLoader):
        pass
    # Keep the builder's releaseDate string byte-for-byte rather than a datetime.
    Loader.yaml_implicit_resolvers = {
        key: [(tag, pattern) for tag, pattern in values if tag != "tag:yaml.org,2002:timestamp"]
        for key, values in Loader.yaml_implicit_resolvers.items()
    }
    try:
        value = yaml.load(path.read_text(), Loader=Loader)
    except yaml.YAMLError:
        raise ValueError("latest-mac.yml 不是有效的 builder 清单。") from None
    if not isinstance(value, dict):
        raise ValueError("latest-mac.yml 必须是对象。")
    return value


def checksums(directory, names):
    sums = {}
    for line in (directory / "SHA256SUMS").read_text().splitlines():
        match = re.fullmatch(r"([0-9a-fA-F]{64}) [ *](.+)", line)
        if not match or match[2] in sums:
            raise ValueError("SHA256SUMS 包含无效或重复记录。")
        sums[match[2]] = match[1].lower()
    for name in names:
        if name not in sums:
            raise ValueError(f"SHA256SUMS 缺少 {name}。")
    return sums


def verify_local(directory, name, sums):
    with (directory / name).open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != sums[name]:
            raise ValueError(f"{name} 与 Release 校验和不一致。")


def plans(directory, version):
    stable(version)
    sums = checksums(directory, [*assets(version), "latest-mac.yml"])
    result = {}
    for name in [*assets(version), "latest-mac.yml"]:
        verify_local(directory, name, sums)
        if name != "latest-mac.yml":
            result[name] = cos.upload_plan(directory / name, version, sums[name], version_directory=True)
    return result


def remote_plans(directory, version, verified):
    """Objects already checked on COS against GitHub digests; only latest-mac.yml is local."""
    stable(version)
    sums = checksums(directory, [*assets(version), "latest-mac.yml"])
    verify_local(directory, "latest-mac.yml", sums)
    result = {}
    for name in assets(version):
        item = verified.get(name)
        if not item or item.get("sha256") != sums[name] or not item.get("url") or type(item.get("size")) is not int:
            raise ValueError(f"{name} 缺少与 SHA256SUMS 一致的 COS 核验记录。")
        result[name] = {key: item[key] for key in ("key", "url", "size", "sha256")}
    return result


def beta_version(version):
    match = re.fullmatch(r"(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)(?:-beta\.([1-9]\d*))?", str(version))
    if not match:
        raise ValueError("原 COS beta 通道版本无效。")
    return (*map(int, match.group(1, 2, 3)), 0 if match[4] else 1, int(match[4] or 0))


def channel_info(directory, version, verified, *, hash_files=True):
    """The builder's updater metadata with paths rewritten to the files/v<version>/ route.

    hash_files=False is for objects the ait release workflow mirrored: their SHA-256 and size were
    checked on COS against the GitHub digests, and latest-mac.yml is anchored by SHA256SUMS."""
    info = read_updater(directory / "latest-mac.yml")
    if info.get("version") != version or not isinstance(info.get("files"), list) or not info["files"]:
        raise ValueError("builder 版本或 files 不匹配。")
    try:
        date = info["releaseDate"]
        parsed = datetime.fromisoformat(date.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            raise ValueError()
    except (KeyError, TypeError, AttributeError, ValueError):
        raise ValueError("builder 缺少有效的 releaseDate。") from None
    seen = set()
    for item in info["files"]:
        name = item.get("url") if isinstance(item, dict) else None
        if name not in verified or name in seen or not name.endswith((".zip", ".dmg")):
            raise ValueError("builder 文件未上传、重复或路径无效。")
        seen.add(name)
        if type(item.get("size")) is not int or item["size"] != verified[name]["size"]:
            raise ValueError(f"builder size 不匹配：{name}")
        if hash_files:
            with (directory / name).open("rb") as stream:
                digest = base64.b64encode(hashlib.file_digest(stream, "sha512").digest()).decode()
            if digest != item.get("sha512"):
                raise ValueError(f"builder sha512 不匹配：{name}")
        elif not isinstance(item.get("sha512"), str) or not item["sha512"]:
            raise ValueError(f"builder 缺少 sha512：{name}")
        item["url"] = f"files/v{version}/{name}"
    if f"Ait-{version}-macos-arm64.zip" not in seen:
        raise ValueError("macOS 自动更新缺少 ZIP。")
    primary = info.get("path", f"Ait-{version}-macos-arm64.zip")
    if primary not in seen:
        raise ValueError("builder path 不在 files 中。")
    primary_info = next(item for item in info["files"] if item["url"].endswith("/" + primary))
    if info.get("sha512", primary_info["sha512"]) != primary_info["sha512"]:
        raise ValueError("builder 顶层 sha512 不匹配。")
    info.update(path=f"files/v{version}/{primary}", sha512=primary_info["sha512"])
    return info


def build(directory, version, verified, previous=None, *, channel="latest", hash_files=True):
    if channel not in ("latest", "beta"):
        raise ValueError("macOS 更新通道必须为 latest 或 beta。")
    stable(version)
    previous = copy.deepcopy(previous) if previous is not None else {}
    if not isinstance(previous, dict):
        raise ValueError("现有 COS 清单不是 JSON 对象。")
    if channel == "beta":
        stable(previous.get("version"))
        macos = previous.get("macos")
        if not isinstance(macos, dict) or not all(macos.get(key) for key in ("cos_url", "github_url")):
            raise ValueError("发布 beta 前必须已有稳定版下载入口。")
    elif previous and stable(previous.get("version")) > stable(version):
        raise ValueError("COS 清单已指向更高版本，保留现有清单。")
    info = channel_info(directory, version, verified, hash_files=hash_files)
    channels = previous.setdefault("channels", {})
    if (not isinstance(channels, dict) or not isinstance(channels.get("latest", {}), dict)
            or not isinstance(channels.get(channel, {}), dict)):
        raise ValueError("原 COS channels 结构无效。")
    current = channels.get(channel, {})
    version_key = beta_version if channel == "beta" else stable
    if "version" in current and version_key(current["version"]) > version_key(version):
        raise ValueError(f"COS {channel} 通道已指向更高版本，保留现有清单。")
    channels[channel] = {**current, **info}
    if channel == "latest":
        dmg = f"Ait-{version}-macos-arm64.dmg"
        if not isinstance(previous.get("macos", {}), dict):
            raise ValueError("原 COS macos 结构无效。")
        previous.update(version=version, macos={
            **previous.get("macos", {}), "cos_url": verified[dmg]["url"],
            "github_url": f"https://github.com/ait-app/ait/releases/download/v{version}/{dmg}",
        })
    body = (json.dumps(previous, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode()
    if len(body) > LIMIT:
        raise ValueError("生成的 COS 清单超过服务端 16 KiB 限制。")
    return body


def read_current(client, service_error, bucket):
    try:
        response = client.get_object(Bucket=bucket, Key=KEY)
    except service_error as error:
        if error.get_status_code() == 404:
            return None
        raise
    stream = response["Body"].get_raw_stream()
    try:
        body = stream.read(LIMIT + 1)
    finally:
        stream.close()
    if len(body) > LIMIT:
        raise ValueError("现有 COS 清单超过 16 KiB。")
    value = json.loads(body)
    if not isinstance(value, dict):
        raise ValueError("现有 COS 清单不是 JSON 对象。")
    return value


def check_public(url, body):
    with cos.urlopen_public(Request(url, headers={"Cache-Control": "no-cache"}), timeout=30, opener=urlopen) as response:
        if response.status != 200 or response.read(LIMIT + 1) != body:
            raise ValueError("COS 清单公开内容验证失败。")
        if response.headers.get("Content-Type", "").split(";", 1)[0] != "application/json":
            raise ValueError("COS 清单 Content-Type 不是 application/json。")
        if "no-cache" not in {value.strip().lower() for value in response.headers.get("Cache-Control", "").split(",")}:
            raise ValueError("COS 清单缺少 Cache-Control: no-cache。")


# Fields the ait release workflow derives from latest-mac.yml; other channel fields may carry over.
CHANNEL_FIELDS = ("version", "path", "sha512", "releaseDate", "files")


def read_public():
    """Read the public COS pointer without credentials or a project checkout."""
    url = f"{cos.public_base()}/{KEY}"
    try:
        with cos.urlopen_public(Request(url, headers={"Cache-Control": "no-cache"}), timeout=30, opener=urlopen) as response:
            status, body = response.status, response.read(LIMIT + 1)
    except HTTPError as error:
        raise ValueError(f"读取公开 COS 清单失败（HTTP {error.code}）。") from None
    except (URLError, TimeoutError):
        raise ValueError("读取公开 COS 清单无法连接；网络恢复后可重试。") from None
    if status != 200 or len(body) > LIMIT:
        raise ValueError("公开 COS 清单不可读或超过 16 KiB。")
    try:
        manifest = json.loads(body)
    except ValueError:
        raise ValueError("公开 COS 清单不是有效 JSON。") from None
    return url, body, manifest


def check_stable(version):
    target = stable(version)
    url, _, manifest = read_public()
    channels = manifest.get("channels") if isinstance(manifest, dict) else None
    latest = channels.get("latest") if isinstance(channels, dict) else None
    if not isinstance(latest, dict) or not latest.get("version") or manifest.get("version") != latest["version"]:
        raise ValueError("COS 稳定清单的 version 与 channels.latest.version 缺失或不一致，停止推广。")
    current = latest["version"]
    return {"version": version, "stable_version": current, "url": url,
            "status": "skipped" if stable(current) >= target else "promotion-needed"}


def verify_stable(directory, version, verified):
    """Recover the exact public pointer for interrupted delivery without writing COS again."""
    url, body, current = read_public()
    expected = build(directory, version, verified, current, hash_files=False)
    if current != json.loads(expected):
        raise ValueError("当前 COS 稳定清单与本版更新或下载入口不一致，停止恢复。")
    (directory / KEY).write_bytes(body)
    return {"status": "published-and-verified", "url": url, "sha256": hashlib.sha256(body).hexdigest(),
            "size": len(body), "version": version, "channel": "latest", "stable_version": version}


def verify_beta(directory, version, verified):
    """Read-only check that the public pointer's beta channel names this release's updater files."""
    url, body, manifest = read_public()
    beta = manifest.get("channels", {}).get("beta") if isinstance(manifest, dict) and isinstance(manifest.get("channels"), dict) else None
    held = beta.get("version") if isinstance(beta, dict) else None
    if held is None or beta_version(held) < beta_version(version):
        raise ValueError(f"COS beta 通道仍为 {held or '空'}，尚未指向 {version}。")
    result = {"url": url, "sha256": hashlib.sha256(body).hexdigest(), "size": len(body),
              "beta": held, "stable": manifest.get("version")}
    if held != version:
        # A later release already moved the channel on; this release's files were still verified.
        return {"status": "superseded", **result}
    expected = channel_info(directory, version, verified, hash_files=False)
    for field in CHANNEL_FIELDS:
        if beta.get(field) != expected.get(field):
            raise ValueError(f"COS beta 通道的 {field} 与本版 latest-mac.yml 不一致。")
    return {"status": "published-and-verified", **result}


def publish(directory, version, env_file, *, channel="latest", verified=None):
    """Publish the pointer. verified holds remotely checked objects when no installers are local."""
    if channel not in ("latest", "beta"):
        raise ValueError("macOS 更新通道必须为 latest 或 beta。")
    config = cos.target()
    if config["key_prefix"]:
        raise ValueError("服务端固定 files/v<version>/ 路由要求 COS key_prefix 为空。")
    hash_files = verified is None
    verified = plans(directory, version) if hash_files else remote_plans(directory, version, verified)
    # Recheck every object immediately before touching the mutable pointer.
    for plan in verified.values():
        cos.check_public_url(plan)
    values = cos.read_credentials(env_file)
    client = cos.immutable_client(config, values, mutable_manifest=True)
    from qcloud_cos.cos_exception import CosClientError, CosServiceError
    from requests.exceptions import RequestException
    lock_path = cos.ROOT / "artifacts/latest-macos.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with lock_path.open("w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            previous = read_current(client, CosServiceError, config["bucket"])
            body = build(directory, version, verified, previous, channel=channel, hash_files=hash_files)
            (directory / KEY).write_bytes(body)
            digest = hashlib.sha256(body).hexdigest()
            stable_version = json.loads(body)["version"]
            client.put_object(Bucket=config["bucket"], Key=KEY, Body=body, EnableMD5=True,
                              ACL="public-read", ContentType="application/json", CacheControl="no-cache",
                              Metadata={"x-cos-meta-sha256": digest, "x-cos-meta-release-version": stable_version,
                                        "x-cos-meta-update-channel": channel, "x-cos-meta-channel-version": version})
            url = f"{cos.public_base(config)}/{KEY}"
            cos.require_same_object(client.head_object(Bucket=config["bucket"], Key=KEY), {"size": len(body), "sha256": digest})
            check_public(url, body)
    except CosServiceError as error:
        raise ValueError(f"COS 清单请求失败：HTTP {error.get_status_code()}，{error.get_error_code()}，request_id={error.get_request_id()}。") from None
    except (CosClientError, RequestException):
        raise ValueError("COS 清单请求失败，请检查网络与凭据后重试。") from None
    return {"status": "published-and-verified", "url": url, "sha256": digest, "size": len(body),
            "version": version, "channel": channel, "stable_version": stable_version}
