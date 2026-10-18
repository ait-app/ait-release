#!/usr/bin/env python3
"""Release Ait, publish its GitHub Release, and confirm the CI mirror refreshed COS latest."""

import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request

import cos_upload
from workspace_config import load_workspaces

ROOT = Path(__file__).resolve().parents[1]
REPOSITORY = "ait-app/ait"
WORKFLOW = ".github/workflows/release.yml"
MIRROR_WORKFLOW = "release-mirror.yml"
ORIGIN = "git@github.com:ait-app/ait"
LATEST_DOWNLOAD = f"https://github.com/{REPOSITORY}/releases/latest/download/"
DAEMON_TARGETS = ("linux-x64", "macos-arm64")


def command(arguments, cwd=None, check=True, capture=True):
    result = subprocess.run(arguments, cwd=cwd, text=True, capture_output=capture)
    if check and result.returncode:
        detail = (result.stderr or "").strip()
        raise ValueError(f"命令失败：{' '.join(map(str, arguments))}\n{detail}")
    return result


def git(directory, *arguments):
    return command(["git", "-C", str(directory), *arguments]).stdout.strip()


def write_json(path, value):
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as stream:
            temporary = Path(stream.name)
            json.dump(value, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def stable_version(version):
    if not re.fullmatch(r"(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)", version):
        raise ValueError("正式版编排的版本格式为 X.Y.Z，可带 v 前缀。")
    return tuple(map(int, version.split(".")))


def latest_assets(version):
    """Fixed-name copies published by ait's release workflow, mapped to their versioned source."""
    return {"Ait-macos-arm64.dmg": f"Ait-{version}-macos-arm64.dmg",
            **{f"Ait-daemon-{target}.tar.gz": f"Ait-{version}-daemon-{target}.tar.gz" for target in DAEMON_TARGETS}}


def release_plan(version):
    version = version.removeprefix("v")
    stable_version(version)
    workspaces = load_workspaces(ROOT)
    target = cos_upload.target()
    base = f"https://{target['bucket']}.cos.{target['region']}.myqcloud.com/{target['key_prefix']}"
    latest = latest_assets(version)
    return {
        "version": version, "tag": f"v{version}", "repository": REPOSITORY,
        "assets": list(latest.values()), "latest_assets": latest,
        "config_file": str(ROOT / "config.toml"), "ait_directory": str(workspaces["ait"]),
        "cos_urls": {name: base + name for name in latest.values()},
        "cos_latest_urls": {name: base + name for name in latest},
        "github_latest_urls": {name: LATEST_DOWNLOAD + name for name in latest},
        "steps": ["release-ait", "verify-release-assets", "publish-github-release", "verify-cos-mirror"],
        "mirror_workflow": f"https://github.com/{REPOSITORY}/actions/workflows/{MIRROR_WORKFLOW}",
    }


def release_assets(plan):
    return (*plan["assets"], *plan["latest_assets"], "SHA256SUMS", "BUILD-INFO.json")


def asset_fingerprint(release, names):
    if release.get("prerelease"):
        raise ValueError("正式版编排不接收 GitHub 预发布版本。")
    result = {}
    for name in names:
        assets = [asset for asset in release.get("assets", []) if asset["name"] == name]
        if len(assets) != 1 or assets[0].get("size", 0) <= 0:
            raise ValueError(f"GitHub Release 缺少唯一且非空的附件：{name}")
        asset = assets[0]
        result[name] = {key: asset.get(key) for key in ("id", "size", "digest", "updated_at")}
    return result


def checksum_for(text, filename):
    matches = []
    for line in text.splitlines():
        match = re.fullmatch(r"([0-9a-fA-F]{64}) [ *](.+)", line)
        if match and match[2] == filename:
            matches.append(match[1].lower())
    if len(matches) != 1:
        raise ValueError(f"SHA256SUMS 必须包含且仅包含一项 {filename}。")
    return matches[0]


def verify_download(directory, plan, fingerprint, source_commit):
    sums = (directory / "SHA256SUMS").read_text()
    digests = {}
    for name in (*plan["assets"], *plan["latest_assets"], "BUILD-INFO.json"):
        with (directory / name).open("rb") as stream:
            digests[name] = hashlib.file_digest(stream, "sha256").hexdigest()
        if digests[name] != checksum_for(sums, name):
            raise ValueError(f"GitHub 附件 SHA-256 校验失败：{name}")
    for name, source in plan["latest_assets"].items():
        if digests[name] != digests[source]:
            raise ValueError(f"最新版副本与带版本号文件不一致：{name}")
    for name, expected in fingerprint.items():
        if (directory / name).stat().st_size != expected["size"]:
            raise ValueError(f"GitHub 附件大小变化：{name}")
        if expected.get("digest"):
            with (directory / name).open("rb") as stream:
                actual = "sha256:" + hashlib.file_digest(stream, "sha256").hexdigest()
            if actual != expected["digest"]:
                raise ValueError(f"GitHub API digest 校验失败：{name}")
    info = json.loads((directory / "BUILD-INFO.json").read_text())
    validate_build_info(info, plan, source_commit)
    return {name: digests[name] for name in plan["assets"]}


def validate_build_info(info, plan, source_commit):
    if (info.get("version"), info.get("releaseTag"), info.get("sourceCommit")) != (plan["version"], plan["tag"], source_commit):
        raise ValueError("BUILD-INFO.json 与本次版本、标签或锁定的源 commit 不一致。")
    match = re.fullmatch(r"https://github\.com/ait-app/ait/actions/runs/([0-9]+)", info.get("workflowRunUrl", ""))
    if not match:
        raise ValueError("BUILD-INFO.json 的工作流地址不属于 ait 的 GitHub Actions。")
    return int(match[1])


class GitHub:
    def api(self, endpoint, missing=False):
        result = command(["gh", "api", f"repos/{REPOSITORY}/{endpoint}"], check=False)
        try:
            value = json.loads(result.stdout)
        except json.JSONDecodeError:
            raise ValueError("GitHub API 未返回 JSON，请检查网络和 gh 登录。") from None
        if result.returncode:
            if missing and value.get("status") in (404, "404"):
                return None
            raise ValueError(f"GitHub API 请求失败：{value.get('status', result.returncode)} {value.get('message', '')}")
        return value

    def release(self, tag):
        release = self.api(f"releases/tags/{tag}", missing=True)
        # The tag endpoint may only expose published releases. Authenticated lists
        # also include drafts, which Ait's workflow creates before publication.
        if release is None:
            page = 1
            while True:
                releases = self.api(f"releases?per_page=100&page={page}")
                matching = [item for item in releases if item.get("tag_name") == tag]
                if len(matching) > 1:
                    raise ValueError("同一标签存在多个 GitHub Release，请先核对。")
                if matching:
                    release = matching[0]
                    break
                if len(releases) < 100:
                    break
                page += 1
        if release is not None and release.get("tag_name") != tag:
            raise ValueError("GitHub Release 标签与本次请求不一致。")
        return release

    def require_latest(self, version):
        latest = self.api("releases/latest", missing=True)
        if latest is not None:
            tag = latest["tag_name"].removeprefix("v")
            if stable_version(tag) > stable_version(version):
                raise ValueError("GitHub 已有更新的正式版，停止发布旧版本。")

    def download(self, tag, names, directory):
        arguments = ["gh", "release", "download", tag, "--repo", REPOSITORY, "--dir", str(directory)]
        for name in names:
            arguments.extend(["--pattern", name])
        command(arguments)

    def wait_ready(self, plan, source_commit, directory, timeout, interval, progress):
        deadline = time.monotonic() + timeout
        names = release_assets(plan)
        last = None
        while time.monotonic() < deadline:
            release = self.release(plan["tag"])
            complete = release is not None and all(
                sum(asset["name"] == name and asset.get("size", 0) > 0 for asset in release.get("assets", [])) == 1
                for name in names
            )
            if complete:
                asset_fingerprint(release, names)
                with tempfile.TemporaryDirectory(dir=directory) as temporary:
                    self.download(plan["tag"], ["BUILD-INFO.json"], Path(temporary))
                    info = json.loads((Path(temporary) / "BUILD-INFO.json").read_text())
                run_id = validate_build_info(info, plan, source_commit)
                run = self.api(f"actions/runs/{run_id}")
            else:
                runs = self.api(f"actions/workflows/release.yml/runs?head_sha={source_commit}&per_page=100")["workflow_runs"]
                candidates = [run for run in runs if run.get("head_branch") == plan["tag"] and run.get("event") == "push"]
                run = max(candidates, key=lambda item: item["id"]) if candidates else None
            if run is not None:
                if run.get("head_sha") != source_commit or run.get("path", "").split("@")[0] != WORKFLOW:
                    raise ValueError("Release 工作流的源 commit 或工作流文件不匹配。")
                observation = (run["id"], run["status"], run.get("conclusion"), run.get("run_attempt"))
                if observation != last:
                    progress(run)
                    last = observation
                if run["status"] == "completed":
                    if run.get("conclusion") != "success":
                        raise ValueError(f"ait 发布构建失败：{run.get('html_url')}。修复或重跑对应工作流后可恢复本编排。")
                    if not complete:
                        raise ValueError("工作流已成功，但 Release 附件尚不完整；核对 GitHub 状态后重试。")
                    return release, run
            time.sleep(interval)
        raise ValueError("等待 ait 发布构建超时；重新执行同一 run 命令继续检查已有标签和工作流。")

    def publish(self, plan, release):
        self.require_latest(plan["version"])
        if release.get("draft"):
            command(["gh", "release", "edit", plan["tag"], "--repo", REPOSITORY, "--draft=false", "--latest"])
        published = self.release(plan["tag"])
        if published is None or published.get("draft") or not published.get("published_at"):
            raise ValueError("GitHub Release 尚未公开发布。")
        return published

    def mirror_failure(self, published_at):
        """Return the newest mirror run since publication if it finished without success."""
        created = urllib.parse.quote(f">={published_at}")
        runs = self.api(f"actions/workflows/{MIRROR_WORKFLOW}/runs?created={created}&per_page=20")["workflow_runs"]
        latest = max(runs, key=lambda run: run["id"], default=None)
        if latest is not None and latest["status"] == "completed" and latest.get("conclusion") != "success":
            return latest
        return None


def verify_source(directory, commit, tag, output):
    # Execute Ait's own version verifier against files from the exact source commit.
    # The user's checked-out branch is left in place, even when it is behind main.
    package = json.loads(git(directory, "show", f"{commit}:package.json"))
    paths = ["Cargo.toml", "package.json", "package-lock.json", "scripts/release-version.mjs", "scripts/verify-release-version.mjs"]
    for workspace in package["workspaces"]:
        path = Path(workspace)
        if path.is_absolute() or ".." in path.parts or not path.parts:
            raise ValueError("ait workspace 路径不符合发布校验约定。")
        paths.append(f"{workspace}/package.json")
    output.mkdir(exist_ok=True)
    for name in paths:
        destination = output / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(git(directory, "show", f"{commit}:{name}") + "\n")
    command(["node", "scripts/verify-release-version.mjs", tag], cwd=output, capture=False)


def head(url, follow=True):
    """Anonymous HEAD; returns (status, headers). Redirects are reported, not followed, when follow is False."""
    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args, **kwargs):
            return None
    opener = urllib.request.build_opener(*(() if follow else (NoRedirect,)))
    try:
        with opener.open(urllib.request.Request(url, method="HEAD"), timeout=30) as response:
            return response.status, {key.lower(): value for key, value in response.headers.items()}
    except urllib.error.HTTPError as error:
        return error.code, {key.lower(): value for key, value in error.headers.items()}
    except urllib.error.URLError:
        return None, {}


def cos_latest_ready(plan, digests):
    for name, source in plan["latest_assets"].items():
        status, headers = head(plan["cos_latest_urls"][name])
        if status != 200 or headers.get("x-cos-meta-release-version") != plan["version"] \
                or headers.get("x-cos-meta-sha256") != digests[source]:
            return False
    for name in plan["assets"]:
        status, headers = head(plan["cos_urls"][name])
        if status != 200 or headers.get("x-cos-meta-sha256") != digests[name]:
            return False
    return True


def verify_github_latest(plan):
    for name, url in plan["github_latest_urls"].items():
        status, headers = head(url, follow=False)
        expected = f"https://github.com/{REPOSITORY}/releases/download/{plan['tag']}/{name}"
        if status not in (301, 302, 303, 307, 308) or headers.get("location") != expected:
            raise ValueError(f"GitHub 最新版链接未指向 {plan['tag']}：{url}")


def wait_mirror(github, plan, digests, published_at, timeout, interval):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if cos_latest_ready(plan, digests):
            return
        failed = github.mirror_failure(published_at)
        if failed is not None:
            raise ValueError(f"COS 同步工作流失败：{failed.get('html_url')}。修复后执行 "
                             f"gh workflow run {MIRROR_WORKFLOW} --repo {REPOSITORY} -f tag={plan['tag']}，再恢复本编排。")
        time.sleep(interval)
    raise ValueError(f"等待 COS 同步超时；查看 {plan['mirror_workflow']}，完成后用同一 run 命令恢复。")


def summary(state):
    # Records from the former orchestrator embedded full download-link patches; omit them.
    return {key: value for key, value in state.items() if key not in ("website", "server_download")}


def execute(args, github=None):
    plan = release_plan(args.version)
    directory = ROOT / "artifacts/releases" / plan["tag"]
    directory.mkdir(parents=True, exist_ok=True)
    state_path = directory / "state.json"
    state = json.loads(state_path.read_text()) if state_path.exists() else {"tag": plan["tag"], "version": plan["version"], "phase": "pending"}
    if (state["tag"], state["version"]) != (plan["tag"], plan["version"]):
        raise ValueError("已有编排记录与本次版本不一致。")
    ait = Path(plan["ait_directory"])
    if git(ait, "remote", "get-url", "origin").removesuffix(".git").rstrip("/") != ORIGIN:
        raise ValueError("ait 的工作目录或 origin 与约定不符。")
    if git(ait, "status", "--porcelain", "--untracked-files=normal"):
        raise ValueError("ait 存在未提交改动，请先准备并合入本次发布源码。")
    command(["gh", "auth", "status"])
    github = github or GitHub()
    github.require_latest(plan["version"])
    git(ait, "fetch", "origin", "main")
    refs = git(ait, "ls-remote", "--tags", "origin", f"refs/tags/{plan['tag']}", f"refs/tags/{plan['tag']}^{{}}")
    tags = {line.split()[1]: line.split()[0] for line in refs.splitlines()}
    remote_commit = tags.get(f"refs/tags/{plan['tag']}^{{}}") or tags.get(f"refs/tags/{plan['tag']}")
    source = state.get("source_commit") or args.source_commit or remote_commit or git(ait, "rev-parse", "origin/main")
    if not re.fullmatch(r"[0-9a-f]{40}", source) or (args.source_commit and source != args.source_commit):
        raise ValueError("源 commit 应为完整 SHA，且需与已有编排记录一致。")
    if remote_commit is not None and remote_commit != source:
        raise ValueError("远端标签指向其他 commit，保留已有标签并停止。")
    git(ait, "merge-base", "--is-ancestor", source, "origin/main")
    verify_source(ait, source, plan["tag"], directory / "version-check")
    state["source_commit"] = source
    if state["phase"] == "pending":
        state["phase"] = "prepared"
    write_json(state_path, state)

    if remote_commit is None:
        print(f"推送 {plan['tag']}，触发 ait 发布构建：{source}", flush=True)
        git(ait, "push", "origin", f"{source}:refs/tags/{plan['tag']}")

    def progress(run):
        state["workflow"] = {"id": run["id"], "url": run["html_url"], "status": run["status"], "conclusion": run.get("conclusion")}
        write_json(state_path, state)
        print(f"ait 构建：{run['status']} {run.get('conclusion') or ''} {run['html_url']}", flush=True)

    release, run = github.wait_ready(plan, source, directory, args.wait_seconds, args.poll_seconds, progress)
    names = release_assets(plan)
    fingerprint = asset_fingerprint(release, names)
    if state.get("assets") is not None and state["assets"] != fingerprint:
        raise ValueError("同版本的 GitHub 附件已被替换，停止沿用旧编排结果。")

    # Verify the draft's files before publication; publishing is what moves every latest link.
    print("下载并校验 DMG、独立 daemon 归档、最新版副本、SHA256SUMS 和 BUILD-INFO.json。", flush=True)
    with tempfile.TemporaryDirectory(dir=directory) as temporary:
        staging = Path(temporary)
        github.download(plan["tag"], names, staging)
        digests = verify_download(staging, plan, fingerprint, source)
        if asset_fingerprint(github.release(plan["tag"]), names) != fingerprint:
            raise ValueError("下载期间 GitHub 附件发生变化，已停止发布。")
    state.update(phase="assets-verified", assets=fingerprint, checksums=digests)
    write_json(state_path, state)

    published = github.publish(plan, release)
    if asset_fingerprint(published, names) != fingerprint:
        raise ValueError("发布期间 GitHub 附件发生变化，请核对 Release。")
    state.update(phase="github-published", release_url=published["html_url"], published_at=published["published_at"])
    write_json(state_path, state)

    print("等待 ait CI 将本次版本同步到 COS 并更新最新版对象。", flush=True)
    wait_mirror(github, plan, digests, published["published_at"], args.mirror_wait_seconds, args.poll_seconds)
    verify_github_latest(plan)
    state.update(phase="complete", cos=plan["cos_urls"], cos_latest=plan["cos_latest_urls"],
                 github_latest=plan["github_latest_urls"])
    write_json(state_path, state)
    write_json(directory / "report.json", summary(state))
    return summary(state)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    for name in ("plan", "run", "status"):
        child = commands.add_parser(name)
        child.add_argument("version", help="明确的正式版本号，例如 0.2.0")
        if name == "run":
            child.add_argument("--source-commit", help="可选的完整 SHA，需已合入 ait 的 origin/main")
            child.add_argument("--wait-seconds", type=int, default=10800)
            child.add_argument("--mirror-wait-seconds", type=int, default=3600)
            child.add_argument("--poll-seconds", type=int, default=15, choices=range(1, 61), metavar="1..60")
    args = parser.parse_args()
    plan = release_plan(args.version)
    if args.action == "plan":
        result = {"status": "plan-only", **plan}
    elif args.action == "status":
        path = ROOT / "artifacts/releases" / plan["tag"] / "state.json"
        result = summary(json.loads(path.read_text())) if path.exists() else {"phase": "not-started", **plan}
    else:
        if args.wait_seconds < 1 or args.mirror_wait_seconds < 1:
            parser.error("--wait-seconds 与 --mirror-wait-seconds 必须大于 0")
        locks = ROOT / "artifacts/releases"
        locks.mkdir(parents=True, exist_ok=True)
        with (locks / ".lock").open("w") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise ValueError("此工作区已有发布编排运行，请等待该进程完成。") from None
            result = execute(args)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, subprocess.CalledProcessError) as error:
        print(f"编排停止：{error}", file=sys.stderr)
        sys.exit(1)
    except (KeyboardInterrupt, EOFError):
        print("已停止；可以用同一版本的 run 命令恢复。", file=sys.stderr)
        sys.exit(130)
