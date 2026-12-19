#!/usr/bin/env python3
"""Verify the CI-built release and its COS beta mirror, publish GitHub Release/Latest; promote COS stable separately.

ait's cos-upload.yml mirrors the Release to COS and moves channels.beta itself (cos-beta job), so this
orchestrator never downloads installers or archives: it checks GitHub digests and public COS objects."""

import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace

import cos_upload
import coverage_measurement
import ios_release
import macos_manifest
import promotion_evidence
import server_download
import website_release as website
import workspaces

ROOT = Path(__file__).resolve().parents[1]
REPOSITORY = "ait-app/ait"
WORKFLOW = ".github/workflows/release.yml"
# The runs endpoints take the workflow file name; its repository path answers 404.
WORKFLOW_FILE = WORKFLOW.rsplit("/", 1)[-1]
# ADR-334: release.yml only starts this workflow for a stable tag; it does not wait for it.
COS_WORKFLOW = "cos-upload.yml"
# The cos-upload.yml job that mirrors the Release to COS and updates channels.beta.
COS_JOB = "Mirror Release to COS and update beta channel"
# The release.yml job that dispatches cos-upload.yml.
COS_START_JOB = "Start COS upload workflow"
# Seconds to wait for the dispatched upload run to appear before asking for a manual dispatch.
COS_DISPATCH_WAIT = 300
# Small files read locally: checksums, build source and updater metadata. Installers stay remote.
METADATA = ("latest-mac.yml", "SHA256SUMS", "BUILD-INFO.json")
# Pauses between attempts of a read-only gh call that hit a transient network or 5xx failure.
GH_RETRY_DELAYS = (1, 2, 4)
# Consecutive transient poll errors tolerated in long-running wait loops before stopping.
POLL_TRANSIENT_LIMIT = 3
# GitHub 5xx JSON payloads can omit the status field; match those messages as a fallback.
TRANSIENT_GH_MESSAGES = frozenset({
    "Server Error",
    "Internal Server Error",
    "Bad Gateway",
    "Service Unavailable",
    "Gateway Timeout",
})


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


def release_command(action, version, ait, web=None, server=None):
    """Render a shell command, leaving unprovisioned workspaces for the caller to supply."""
    def argument(path, variable):
        if path and Path(path).is_absolute():
            return shlex.quote(str(path))
        return '"${' + variable + ':?}"'

    result = f"./scripts/release {action} {shlex.quote(version)} --ait-directory " + argument(ait, "AIT_DIR")
    if action == "promote":
        result += " --ait-web-directory " + argument(web, "AIT_WEB_DIR")
        result += " --ait-server-directory " + argument(server, "AIT_SERVER_DIR")
    return result


def release_plan(version, workflow="release", ait_directory=None, *, ait_web_directory=None, ait_server_directory=None):
    if workflow == "beta":  # Compatibility with the previous COS-beta plan name.
        workflow = "release"
    version = version.removeprefix("v")
    website.stable_version(version)
    ait = workspaces.directory("ait", ait_directory)
    web = server = None
    if workflow == "stable":
        web = workspaces.directory("ait-web", ait_web_directory)
        server = workspaces.directory("ait-server", ait_server_directory)
        if len({ait, web, server}) != 3:
            raise ValueError("ait、ait-web 和 ait-server 必须使用各自独立的工作区。")
    elif ait_web_directory is not None or ait_server_directory is not None:
        raise ValueError("只有 --workflow stable 的计划需要 ait-web 与 ait-server 工作区。")
    target = cos_upload.target()
    asset = f"Ait-{version}-macos-arm64.dmg"
    if target["key_prefix"]:
        raise ValueError("macOS 更新路由要求 config/cos.json 的 key_prefix 为空。")
    base = f"{cos_upload.public_base(target)}/v{version}/"
    daemons = website.daemon_assets(version)
    plan = {
        "version": version, "tag": f"v{version}", "repository": REPOSITORY, "asset": asset,
        "daemon_assets": daemons, "daemon_cos_urls": {name: base + name for name in daemons},
        "macos_assets": macos_manifest.assets(version),
        "manifest_url": f"{cos_upload.public_base(target)}/latest-macos.json",
        "ait_directory": str(ait),
        "cos_url": base + asset,
        "workflow": workflow,
        "steps": {
            "release": ["push-tag-and-wait-for-release-workflow", "verify-github-asset-digests",
                        "finalize-github-release-and-latest", "wait-for-cos-upload-run",
                        "verify-ci-cos-mirror-and-beta-manifest", "release-complete"],
            "stable": ["verify-existing-release", "verify-cos", "publish-stable-manifest",
                       "update-and-verify-downloads", "merge-and-deploy-website", "verify-production-entries"],
        }[workflow],
        "promote_command": release_command("promote", version, ait, web, server),
    }
    if workflow == "stable":
        plan.update({
            "website_directory": str(web), "server_directory": str(server),
            "website_files": list(website.files(web)),
            "website_checks": ["npm ci", "npm run check", "npm run build", "npm run verify"],
            "website_delivery": "PR, CI, merge, Pages deployment and public download verification",
            "server_download_files": list(server_download.FILES),
            "server_download_checks": [" ".join(arguments) for arguments in server_download.CHECKS],
            "server_download_check_directory": str(server / "web"),
            "server_download_delivery": "local checks and production entry verification; separate server deployment when needed",
        })
    return plan


def plan_from_args(args, workflow):
    return release_plan(args.version, workflow, args.ait_directory,
                        ait_web_directory=getattr(args, "ait_web_directory", None),
                        ait_server_directory=getattr(args, "ait_server_directory", None))


def mirrored_assets(plan):
    return (*plan["macos_assets"], *plan["daemon_assets"])


def release_assets(plan):
    return (*mirrored_assets(plan), *METADATA)


def android_asset(plan):
    return f"Ait-{plan['version']}-android.apk"


def asset_fingerprint(release, names):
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


def validate_build_info(info, plan, source_commit):
    if (info.get("version"), info.get("releaseTag"), info.get("sourceCommit")) != (plan["version"], plan["tag"], source_commit):
        raise ValueError("BUILD-INFO.json 与本次版本、标签或锁定的源 commit 不一致。")
    match = re.fullmatch(r"https://github\.com/ait-app/ait/actions/runs/([0-9]+)", info.get("workflowRunUrl", ""))
    if not match:
        raise ValueError("BUILD-INFO.json 的工作流地址不属于 ait 的 GitHub Actions。")
    return int(match[1])


class TransientGitHubError(ValueError):
    """A read-only GitHub CLI call failed repeatedly with a transient network, 429 or 5xx error."""


def retry_gh(arguments, transient, failure):
    """Repeat a read-only gh call while its outcome is unknown, a bounded number of times."""
    for delay in (*GH_RETRY_DELAYS, None):
        result = command(arguments, check=False)
        if not transient(result):
            return result
        if delay is not None:
            time.sleep(delay)
    detail = (result.stderr or "").strip()
    reason = failure(result) if callable(failure) else failure
    raise TransientGitHubError(
        f"{reason}已尝试 {len(GH_RETRY_DELAYS) + 1} 次（重试 {len(GH_RETRY_DELAYS)} 次），"
        f"请检查网络和 gh 登录。\n{detail}".rstrip()
    )


def api_http_status(result, value=None):
    """Return the HTTP status code from a gh api JSON payload or stderr, when present."""
    if isinstance(value, dict) and value.get("status") is not None:
        try:
            return int(value["status"])
        except (TypeError, ValueError):
            pass
    match = re.search(r"\bHTTP (\d{3})\b", result.stderr or "")
    return int(match[1]) if match else None


def transient_api_result(result):
    """Return True when a read-only gh api call hit non-JSON output or a transient 429/5xx error."""
    try:
        value = json.loads(result.stdout)
    except json.JSONDecodeError:
        return True
    if result.returncode == 0:
        return False
    status = api_http_status(result, value)
    if status is not None:
        return status == 429 or 500 <= status < 600
    return isinstance(value, dict) and value.get("message") in TRANSIENT_GH_MESSAGES


def api_failure(result):
    try:
        value = json.loads(result.stdout)
    except json.JSONDecodeError:
        return "GitHub API 未返回 JSON，"
    status = api_http_status(result, value)
    code = status if status is not None else result.returncode
    message = value.get("message", "") if isinstance(value, dict) else ""
    summary = f"{code} {message}".strip()
    return f"GitHub API 请求失败：{summary}，"


class GitHub:
    def api(self, endpoint, missing=False):
        result = retry_gh(["gh", "api", f"repos/{REPOSITORY}/{endpoint}"],
                          transient_api_result, api_failure)
        value = json.loads(result.stdout)
        if result.returncode:
            status = api_http_status(result, value)
            if missing and status == 404:
                return None
            code = status if status is not None else result.returncode
            message = value.get("message", "") if isinstance(value, dict) else ""
            raise ValueError(f"GitHub API 请求失败：{code} {message}".rstrip())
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
            if website.stable_version(tag) > website.stable_version(version):
                raise ValueError("GitHub 已有更新的正式版，停止将 Latest 回退到旧版本。")
        return latest

    def job(self, run, name):
        """A job of the run's latest attempt by name; absent when this run does not have it."""
        jobs = self.api(f"actions/runs/{run['id']}/jobs?filter=latest&per_page=100").get("jobs", [])
        matching = [job for job in jobs if job.get("name") == name]
        if not matching:
            return {"status": "absent", "run_id": run["id"], "run_url": run.get("html_url"),
                    "note": f"该运行没有 {name} 作业。"}
        job = matching[0]
        return {"id": job["id"], "status": job["status"], "conclusion": job.get("conclusion"),
                "url": job.get("html_url"), "run_attempt": run.get("run_attempt"),
                "run_id": run["id"], "run_url": run.get("html_url")}

    def cos_job(self, run):
        """The cos-beta job of the run's latest attempt; it may fail without failing the run."""
        return self.job(run, COS_JOB)

    def cos_upload_runs(self, tag):
        """cos-upload.yml runs that mirror this tag, newest first; its run name carries the tag input."""
        title = f"Upload {tag} to COS"
        runs = self.api(f"actions/workflows/{COS_WORKFLOW}/runs?event=workflow_dispatch&per_page=100").get("workflow_runs", [])
        matching = []
        for run in runs:
            named = run.get("display_title") or run.get("name") or ""
            # A named run belongs to exactly one tag; only fall back to the ref when the name is missing.
            if named.startswith("Upload ") and named.endswith(" to COS"):
                if named == title:
                    matching.append(run)
            elif run.get("head_branch") == tag:
                matching.append(run)
        return sorted(matching, key=lambda item: item["id"], reverse=True)

    def wait_cos_upload(self, plan, timeout, interval, progress):
        """The cos-upload.yml run for this tag, finished; release.yml dispatches it without waiting."""
        started = time.monotonic()
        deadline = started + timeout
        last = None
        transient_errors = 0
        while time.monotonic() < deadline:
            try:
                runs = self.cos_upload_runs(plan["tag"])
            except TransientGitHubError as error:
                transient_errors += 1
                if transient_errors > POLL_TRANSIENT_LIMIT:
                    raise
                print(f"轮询 COS 上传状态遇到瞬时错误（{transient_errors}/{POLL_TRANSIENT_LIMIT}），下轮重试：{error}",
                      flush=True)
                time.sleep(interval)
                continue
            transient_errors = 0
            run = runs[0] if runs else None
            if run is None:
                if time.monotonic() - started >= COS_DISPATCH_WAIT:
                    raise ValueError(f"未找到 {plan['tag']} 的 Upload to COS 运行；release.yml 的 {COS_START_JOB} 作业可能没有启动它。"
                                     + cos_upload_hint(plan))
            else:
                observation = (run["id"], run["status"], run.get("conclusion"), run.get("run_attempt"))
                if observation != last:
                    progress(run)
                    last = observation
                if run["status"] == "completed":
                    if run.get("conclusion") != "success":
                        raise ValueError(f"ait 的 COS 上传运行失败：{run.get('html_url')}。" + cos_upload_hint(plan, run))
                    return run
            time.sleep(interval)
        raise ValueError("等待 ait 的 COS 上传运行超时；重新执行同一 run 命令继续检查。")

    def active_cos_writers(self):
        """Runs that may still write latest-macos.json: release.yml and cos-upload.yml."""
        runs = []
        for workflow in (WORKFLOW_FILE, COS_WORKFLOW):
            for status in ("queued", "in_progress", "waiting", "pending", "requested"):
                runs += self.api(f"actions/workflows/{workflow}/runs?status={status}&per_page=100").get("workflow_runs", [])
        return runs

    def download(self, tag, names, directory):
        arguments = ["gh", "release", "download", tag, "--repo", REPOSITORY, "--dir", str(directory),
                     "--clobber"]  # A retry overwrites partial files; callers pass temporary directories.
        for name in names:
            arguments.extend(["--pattern", name])
        retry_gh(arguments, lambda result: result.returncode != 0, "GitHub Release 附件下载失败，")

    def wait_ready(self, plan, source_commit, directory, timeout, interval, progress, *, rebuild=False):
        deadline = time.monotonic() + timeout
        names = release_assets(plan)
        last = None
        transient_errors = 0
        while time.monotonic() < deadline:
            try:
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
                    candidates = [run for run in runs if
                                  (not rebuild and run.get("head_branch") == plan["tag"] and run.get("event") == "push")
                                  or (rebuild and run.get("event") == "workflow_dispatch")]
                    run = max(candidates, key=lambda item: item["id"]) if candidates else None
            except TransientGitHubError as error:
                transient_errors += 1
                if transient_errors > POLL_TRANSIENT_LIMIT:
                    raise
                print(f"轮询构建状态遇到瞬时错误（{transient_errors}/{POLL_TRANSIENT_LIMIT}），下轮重试：{error}",
                      flush=True)
                time.sleep(interval)
                continue
            transient_errors = 0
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

    def finalize(self, plan, release):
        latest = self.require_latest(plan["version"])
        if (release.get("draft") or release.get("prerelease")
                or latest is None or latest.get("tag_name") != plan["tag"]):
            command(["gh", "release", "edit", plan["tag"], "--repo", REPOSITORY,
                     "--draft=false", "--prerelease=false", "--latest"])
        published = self.release(plan["tag"])
        latest = self.api("releases/latest")
        if (published is None or published.get("draft") or published.get("prerelease")
                or not published.get("published_at") or latest.get("tag_name") != plan["tag"]):
            raise ValueError("GitHub 正式 Release 或 Latest 尚未完成，请重跑 run。")
        return published


def source_workspace_record(directory, workspace_id=None):
    """Where the verified source was read from. Provenance only: the gate stays commit-addressed.

    Ait workspace ids (wks_...) cannot be derived from the worktree path, so the id is a declared
    value; path, branch and HEAD are read from the checkout itself.
    """
    path = Path(directory)
    return {"path": str(path), "branch": git(path, "branch", "--show-current") or None,
            "head": git(path, "rev-parse", "HEAD"), "id": workspace_id}


def verify_source(directory, commit, tag, output):
    # Execute Ait's own version verifier against files from the exact source commit.
    # The user's checked-out branch is left in place, even when it is behind main.
    package = json.loads(git(directory, "show", f"{commit}:package.json"))
    paths = ["Cargo.toml", "package.json", "package-lock.json", "scripts/release-version.mjs", "scripts/verify-release-version.mjs",
             *ios_release.FILES]
    for workspace in package["workspaces"]:
        path = Path(workspace)
        if path.is_absolute() or ".." in path.parts or not path.parts:
            raise ValueError("ait workspace 路径不符合发布校验约定。")
        paths.append(f"{workspace}/package.json")
    output.mkdir(exist_ok=True)
    for name in paths:
        destination = output / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        # Preserve exact blob contents: native lockfiles include file checksums.
        destination.write_text(command(["git", "-C", str(directory), "show", f"{commit}:{name}"]).stdout)
    command(["node", "scripts/verify-release-version.mjs", tag], cwd=output, capture=False)
    ios_release.verify(output)


def prepare_download_workspace(directory, state, plan, key, updater):
    previous = state.get(key)
    changed = git(directory, "status", "--porcelain", "--untracked-files=normal")
    head = git(directory, "rev-parse", "HEAD")
    # Ait gives each worktree its own branch. Only the fetched commit matters.
    git(directory, "fetch", "origin", f"refs/heads/{updater.BRANCH}")
    tip = git(directory, "rev-parse", "FETCH_HEAD")
    if head != tip:
        raise ValueError(f"{updater.WORKSPACE} 工作区 HEAD 与 origin/{updater.BRANCH} 不一致，"
                         f"请在本次隔离工作区检出提交 {tip} 后重试。")
    if changed:
        if (previous is None or head != previous["base_commit"]
                or previous.get("directory", str(directory)) != str(directory)):
            raise ValueError(f"{updater.WORKSPACE} 存在已有改动，请先处理后再开始编排。")
        updater.validate_current(directory, previous["files"])
        status = subprocess.run(["git", "status", "--porcelain", "-z", "--untracked-files=normal"],
                                cwd=directory, capture_output=True, check=True).stdout
        entries = [entry.decode() for entry in status.split(b"\0") if entry]
        allowed = updater.files(directory) if hasattr(updater, "files") else updater.FILES
        if any(entry[:2] != " M" or entry[3:] not in allowed for entry in entries):
            raise ValueError(f"{updater.WORKSPACE} 含已暂存或编排之外的改动，已停止后续写入。")
        previous["directory"] = str(directory)
        return
    state[key] = {"directory": str(directory), "base_commit": head,
                  "files": updater.prepare(directory, plan["version"], plan["cos_url"])}


def prepare_website(directory, state, plan):
    prepare_download_workspace(directory, state, plan, "website", website)


def prepare_server_download(directory, state, plan):
    prepare_download_workspace(directory, state, plan, "server_download", server_download)
    state["server_download"]["mode"] = server_download.mode(directory)


def summary(state):
    value = {key: item for key, item in state.items() if key not in ("website", "server_download")}
    value.pop("continue_command", None)
    value.pop("finalize_command", None)
    value["awaiting_confirmation"] = False
    if state.get("awaiting_confirmation"):
        value["legacy_state_note"] = "旧记录停在 Draft；run 自动完成 GitHub 正式版/Latest 和 COS beta。"
    ait = (state.get("source_workspace") or {}).get("path")
    value["resume_command"] = release_command("run", state["version"], ait)
    value["promote_command"] = release_command("promote", state["version"], ait,
                                               state.get("website", {}).get("directory"),
                                               state.get("server_download", {}).get("directory"))
    if state.get("rebuild"):
        options = f" --source-commit {state['source_commit']} --resume-rebuild"
        value["resume_command"] += options
        value["promote_command"] += options
    for key in ("website", "server_download"):
        step = state.get(key, {})
        value[key] = {"directory": step.get("directory"), "base_commit": step.get("base_commit"),
                      "files": list(step.get("files", {})),
                      "validated": step.get("validated", False),
                      "workflow": "stable",
                      "delivery": "validated local changes" if step.get("validated") else "stable promotion only"}
    value["server_download"]["production_deployment"] = "separate server release when needed"
    value["server_download"]["mode"] = state.get("server_download", {}).get("mode", "static-cos")
    if value["server_download"].get("validated") and value["server_download"]["mode"] == "manifest-api":
        value["server_download"]["delivery"] = "validated manifest-backed entry; version supplied by COS JSON"
    return value


def migrate_legacy_cos_urls(state, plan):
    """Records made before public_base_url name the same bucket keys on the COS default domain."""
    target = cos_upload.target()
    legacy, public = cos_upload.default_base(target) + "/", cos_upload.public_base(target) + "/"
    recorded = state.get("cos_url", "")
    if legacy == public or recorded == plan["cos_url"] or recorded.removeprefix(legacy) != plan["cos_url"].removeprefix(public) \
            or not recorded.startswith(legacy):
        return

    def rewrite(value):
        if isinstance(value, str):
            return public + value.removeprefix(legacy) if value.startswith(legacy) else value
        if isinstance(value, dict):
            return {key: rewrite(item) for key, item in value.items()}
        if isinstance(value, list):
            return [rewrite(item) for item in value]
        return value

    for key in ("cos_url", "cos", "macos_cos", "daemon_cos", "android_cos"):
        if key in state:
            state[key] = rewrite(state[key])
    state["cos_url_migrated_from"] = legacy.rstrip("/")


def prepare_artifacts(args, github=None, *, promotion=False):
    plan = plan_from_args(args, "stable" if promotion else "release")
    ait = Path(plan["ait_directory"])
    workspaces.verify_checkout("ait", ait)
    if promotion:
        workspaces.verify_checkout("ait-web", Path(plan["website_directory"]))
        workspaces.verify_checkout("ait-server", Path(plan["server_directory"]))
    directory = ROOT / "artifacts/releases" / plan["tag"]
    directory.mkdir(parents=True, exist_ok=True)
    state_path = directory / "state.json"
    if promotion and not state_path.exists():
        raise ValueError("要求已有发布记录；请先运行 release run 准备本次发布。")
    state = json.loads(state_path.read_text()) if state_path.exists() else {"tag": plan["tag"], "version": plan["version"], "phase": "pending", "cos_url": plan["cos_url"]}
    migrate_legacy_cos_urls(state, plan)
    if (state["tag"], state["version"], state["cos_url"]) != (plan["tag"], plan["version"], plan["cos_url"]):
        raise ValueError("已有编排记录与本次版本或 COS 目标不一致。")
    state.pop("finalize_command", None)
    state["phase"] = "stable-preparing" if promotion else "release-preparing"
    if promotion:
        state.setdefault("promotion", {})["status"] = "running"
    save_state(directory, state)
    if git(ait, "status", "--porcelain", "--untracked-files=normal"):
        raise ValueError("ait 存在未提交改动，请先准备并合入本次发布源码。")
    command(["gh", "auth", "status"])
    if promotion and not getattr(args, "resume_delivery", False):
        cos_upload.remote_operation(SimpleNamespace(command="check", env_file=ROOT / ".env.cos"))
    github = github or GitHub()
    if not promotion:
        github.require_latest(plan["version"])
    git(ait, "fetch", "origin", "main")
    refs = git(ait, "ls-remote", "--tags", "origin", f"refs/tags/{plan['tag']}", f"refs/tags/{plan['tag']}^{{}}")
    tags = {line.split()[1]: line.split()[0] for line in refs.splitlines()}
    remote_commit = tags.get(f"refs/tags/{plan['tag']}^{{}}") or tags.get(f"refs/tags/{plan['tag']}")
    source = state.get("source_commit") or args.source_commit or remote_commit or git(ait, "rev-parse", "origin/main")
    if not re.fullmatch(r"[0-9a-f]{40}", source) or (args.source_commit and source != args.source_commit):
        raise ValueError("源 commit 应为完整 SHA，且需与已有编排记录一致。")
    rebuilt = remote_commit is not None and remote_commit != source
    if getattr(args, "resume_rebuild", False) and not rebuilt:
        raise ValueError("重建恢复要求已存在的原标签与重建源码不同；不会创建或移动标签。")
    if rebuilt and not (
        getattr(args, "resume_rebuild", False) and args.source_commit
        and state.get("rebuild") is True
        and state.get("tag_commit") == state.get("original_source_commit") == remote_commit
    ):
        raise ValueError("远端标签指向其他 commit，保留已有标签并停止。")
    git(ait, "merge-base", "--is-ancestor", source, "origin/main")
    verify_source(ait, source, plan["tag"], directory / "version-check")
    # A replacement worktree must not inherit the original workspace's id.
    previous = state.get("source_workspace") or {}
    previous_id = previous.get("id") if previous.get("path") == str(ait) else None
    state["source_workspace"] = source_workspace_record(
        ait, getattr(args, "source_workspace_id", None) or previous_id)
    state["source_commit"] = source
    write_json(state_path, state)

    if remote_commit is None:
        if promotion:
            raise ValueError("此操作不会创建标签或重新构建；请先运行 release run。")
        print(f"推送 {plan['tag']}，触发 ait 发布构建：{source}", flush=True)
        git(ait, "push", "origin", f"{source}:refs/tags/{plan['tag']}")

    def progress(run):
        state["workflow"] = {"id": run["id"], "url": run["html_url"], "status": run["status"], "conclusion": run.get("conclusion")}
        write_json(state_path, state)
        print(f"ait 构建：{run['status']} {run.get('conclusion') or ''} {run['html_url']}", flush=True)

    release, run = github.wait_ready(plan, source, directory, args.wait_seconds, args.poll_seconds, progress,
                                     rebuild=rebuilt)
    if rebuilt and run.get("event") != "workflow_dispatch":
        raise ValueError("重建恢复只接受来源校验通过的手动 Release 构建。")
    names = release_assets(plan)
    fingerprint = asset_fingerprint(release, names)
    previous = state.get("assets")
    # Older records also fingerprinted a Linux DEB; compare the assets both records name.
    if previous is not None and any(previous[name] != fingerprint[name] for name in set(previous) & set(fingerprint)):
        raise ValueError("同版本的 GitHub 附件已被替换，停止沿用旧编排结果。")
    for key in ("local_download_scope", "pending_cos_artifact_source", "previous_installer_assets"):
        state.pop(key, None)
    state.update(phase="github-draft" if release.get("draft") else "github-published",
                 release_url=release["html_url"], assets=fingerprint,
                 github_release={"draft": release.get("draft"), "published_at": release.get("published_at")})
    write_json(state_path, state)

    print("用 GitHub digest 核对全部附件与 SHA256SUMS；只读取校验和、构建来源与更新元数据。", flush=True)
    digests = verify_remote_assets(github, plan, directory, fingerprint, source)
    ready = github.release(plan["tag"])
    if ready is None or asset_fingerprint(ready, names) != fingerprint:
        raise ValueError("核对期间 GitHub 附件发生变化，请核对 Release。")
    sums = (directory / "SHA256SUMS").read_text()
    remote_names = [line.split("  ", 1)[1] for line in sums.splitlines() if re.fullmatch(r"[0-9a-fA-F]{64}  .+", line)]
    remote_names.append("SHA256SUMS")
    remote = asset_fingerprint(ready, remote_names)
    for name, item in remote.items():
        expected = (hashlib.sha256((directory / name).read_bytes()).hexdigest() if name == "SHA256SUMS"
                    else checksum_for(sums, name))
        if item.get("digest") != "sha256:" + expected:
            raise ValueError(f"远端附件摘要与 SHA256SUMS 不一致：{name}")
    if state.get("remote_assets") is not None and state["remote_assets"] != remote:
        raise ValueError("同版本的 GitHub 附件已被替换，停止沿用旧编排结果。")
    state.update(phase="assets-verified", sha256=digests[plan["asset"]], checksums=digests, remote_assets=remote)
    # ADR-334: this job only dispatches cos-upload.yml; its result is read from that run.
    state["ci_cos_upload_start"] = github.job(run, COS_START_JOB)
    state["awaiting_confirmation"] = False
    state["github_release"] = {"draft": ready.get("draft"), "prerelease": ready.get("prerelease", False),
                               "published_at": ready.get("published_at")}
    write_json(state_path, state)
    return plan, directory, state, ready, github


def save_state(directory, state):
    write_json(directory / "state.json", state)
    write_json(directory / "report.json", summary(state))


def verify_remote_assets(github, plan, directory, fingerprint, source_commit):
    """Check assets by GitHub's server-side digests; only the small metadata files are fetched."""
    for name, item in fingerprint.items():
        if not re.fullmatch(r"sha256:[0-9a-f]{64}", item.get("digest") or ""):
            raise ValueError(f"GitHub 附件缺少 SHA-256 digest，无法免下载核验：{name}")
    with tempfile.TemporaryDirectory(dir=directory) as temporary:
        staging = Path(temporary)
        github.download(plan["tag"], list(METADATA), staging)
        for name in METADATA:
            path = staging / name
            with path.open("rb") as stream:
                actual = "sha256:" + hashlib.file_digest(stream, "sha256").hexdigest()
            if path.stat().st_size != fingerprint[name]["size"] or actual != fingerprint[name]["digest"]:
                raise ValueError(f"GitHub 元数据文件与 API digest 或大小不一致：{name}")
        for name in METADATA:
            os.replace(staging / name, directory / name)
    sums = (directory / "SHA256SUMS").read_text()
    for name, item in fingerprint.items():
        if name != "SHA256SUMS" and item["digest"] != "sha256:" + checksum_for(sums, name):
            raise ValueError(f"GitHub 附件 SHA-256 校验失败：{name}")
    validate_build_info(json.loads((directory / "BUILD-INFO.json").read_text()), plan, source_commit)
    return {name: checksum_for(sums, name) for name in mirrored_assets(plan)}


def cos_object(plan, state, name, sha256=None):
    return {"key": f"v{plan['version']}/{name}", "url": plan["cos_url"].rsplit("/", 1)[0] + "/" + name,
            "size": state["remote_assets"][name]["size"],
            "sha256": sha256 or state["remote_assets"][name]["digest"].removeprefix("sha256:")}


def cos_upload_hint(plan, run=None):
    """How to redo the COS mirror for an existing Release without rebuilding the tag."""
    manual = f"gh workflow run cos-upload.yml --repo {REPOSITORY} --ref main -f tag={plan['tag']}"
    # Never suggest dispatching release.yml for the same tag again: that rebuilds and resubmits mobile builds.
    if run is not None and run.get("id"):
        redo = (f"修复原因（例如 ait 仓库的 COS_SECRET_ID/COS_SECRET_KEY）后重跑该上传运行："
                f"gh run rerun {run['id']} --repo {REPOSITORY}，或重新启动一次：{manual}；")
    else:
        redo = f"确认后用 {manual} 启动上传；"
    return (redo + "已上传且内容一致的对象会被复用，不会重建桌面或再次提交移动端；然后重跑同版本 run。"
            "仍失败时由维护者按 docs/macos-updates.md 的手工兜底下载本版文件，"
            "用 ./scripts/cos upload --version-directory 与 publish-macos --channel beta 补齐。")


def cos_job_hint(state):
    job = state.get("ci_cos_beta") or {}
    if not job.get("run_id"):
        return cos_upload_hint({"tag": state["tag"]})
    return (f"COS 上传运行：{job.get('conclusion') or job.get('status')} {job.get('run_url') or job.get('url')}。"
            + cos_upload_hint({"tag": state["tag"]}, {"id": job["run_id"]}))


def await_cos_mirror(plan, directory, state, github, args):
    """Wait for the COS mirror before checking public objects; return what delivered it.

    ADR-334 moved the mirror into cos-upload.yml, which release.yml starts without waiting for it.
    Older runs still carry the cos-beta job inside release.yml and need no separate run.
    """
    inline = github.cos_job(github.api(f"actions/runs/{state['workflow']['id']}"))
    if inline.get("status") != "absent":
        if inline.get("conclusion") != "success":
            raise ValueError(f"release.yml 的 cos-beta 作业未成功：{inline.get('url')}。" + cos_upload_hint(plan))
        state["ci_cos_beta"] = inline
        save_state(directory, state)
        return "ait release.yml cos-beta"

    def progress(run):
        state["ci_cos_upload_run"] = {"id": run["id"], "url": run.get("html_url"), "status": run["status"],
                                      "conclusion": run.get("conclusion"), "run_attempt": run.get("run_attempt")}
        save_state(directory, state)
        print(f"ait COS 上传运行：{run['status']} {run.get('conclusion') or ''} {run.get('html_url')}", flush=True)

    run = github.wait_cos_upload(plan, args.wait_seconds, args.poll_seconds, progress)
    state["ci_cos_beta"] = github.cos_job(run)
    save_state(directory, state)
    return "ait cos-upload.yml cos-beta"


def verify_cos_objects(directory, state, plan):
    """Check the CI mirror from outside: anonymous HEAD/Range, size and SHA-256 equal the GitHub assets."""
    verified = {}
    for name in mirrored_assets(plan):
        item = cos_object(plan, state, name, state["checksums"][name])
        try:
            cos_upload.check_public_url(item)
        except ValueError as error:
            raise ValueError(f"{error}\n{cos_job_hint(state)}") from None
        verified[name] = {"status": "verified", **item}
    state.update(cos=verified[plan["asset"]],
                 macos_cos={name: verified[name] for name in plan["macos_assets"]},
                 daemon_cos={name: verified[name] for name in plan["daemon_assets"]})
    save_state(directory, state)
    return verified


def verify_android(directory, state, plan):
    """The CI mirrors the optional Google-signed APK last; its absence never undoes the desktop release."""
    name = android_asset(plan)
    if name not in state.get("remote_assets", {}):
        state["android_cos"] = {"status": "absent",
                                "note": "GitHub Release 没有 Android APK；仅稳定版在 Play 处理完成后附加。"}
    else:
        item = cos_object(plan, state, name)
        try:
            cos_upload.check_public_url(item)
            state["android_cos"] = {"status": "verified", **item, "public_download": "verified"}
        except ValueError as error:
            state["android_cos"] = {"status": "failed", "error": str(error),
                                    "note": "APK 镜像失败不影响 GitHub 正式版与 COS beta。" + cos_job_hint(state)}
            print(f"Android APK 未在 COS 上通过核验：{error}", flush=True)
    save_state(directory, state)


def finalize_github(plan, directory, state, github):
    # This step only edits GitHub; COS beta/stable are independent distribution channels.
    current = github.release(plan["tag"])
    if current is None or asset_fingerprint(current, state["remote_assets"]) != state["remote_assets"]:
        raise ValueError("finalize 前 GitHub 附件发生变化，停止发布。")
    published = github.finalize(plan, current)
    if asset_fingerprint(published, state["remote_assets"]) != state["remote_assets"]:
        raise ValueError("发布期间 GitHub 附件发生变化，请核对 Release。")
    state.update(phase="github-finalized", release_url=published["html_url"],
                 github_release={"draft": published.get("draft"), "prerelease": published.get("prerelease", False),
                                 "published_at": published.get("published_at")})
    state["github_finalization"] = {"status": "published-and-verified", "latest": plan["tag"],
                                     "scope": "GitHub Release and Latest only", "cos_writes": False}
    state.pop("continuation_authorized", None)
    save_state(directory, state)
    return summary(state)


def execute(args, github=None):
    if getattr(args, "continue_release", False):
        raise ValueError("--continue 已移除；run 自动完成正式 Release/Latest 与 COS beta，promote 单独推广 COS 稳定版。")
    plan, directory, state, _, github = prepare_artifacts(args, github)
    print("公开 GitHub 正式 Release 并更新 Latest；随后等待 ait 的 COS 上传运行并复核 COS beta 分发。", flush=True)
    finalize_github(plan, directory, state, github)
    delivered_by = await_cos_mirror(plan, directory, state, github, args)
    verified = verify_cos_objects(directory, state, plan)
    state["phase"] = "beta-cos-verified"
    save_state(directory, state)
    try:
        manifest = macos_manifest.verify_beta(directory, plan["version"], verified)
    except ValueError as error:
        raise ValueError(f"{error}\n{cos_job_hint(state)}") from None
    state["beta_delivery"] = {"status": manifest.pop("status"), "manifest": manifest,
                              "delivered_by": delivered_by, "ci_job": state.get("ci_cos_beta"),
                              "github_public": True, "stable_entries": "not written by run"}
    verify_android(directory, state, plan)
    state["phase"] = "release-complete"
    save_state(directory, state)
    return summary(state)


def evidence_inputs(version, github):
    website.stable_version(version)
    tag = f"v{version}"
    directory = ROOT / "artifacts/releases" / tag
    state = json.loads((directory / "state.json").read_text())
    source = state.get("source_commit")
    if (state.get("tag") != tag or state.get("version") != version
            or not re.fullmatch(r"[0-9a-f]{40}", source or "")
            or state.get("beta_delivery", {}).get("status") not in ("published-and-verified", "superseded")):
        raise ValueError("请先完成本版常规发布并核对 source_commit 与 COS Beta 记录。")
    published = (github or GitHub()).release(tag)
    if (not published or published.get("tag_name") != tag or published.get("draft")
            or published.get("prerelease") or not published.get("published_at")):
        raise ValueError("验收证据要求已公开的本版 GitHub 正式 Release。")
    return directory, state, published, source


def check_evidence(version, github=None):
    """Use the same evidence gate at release handoff and before stable promotion."""
    directory, state, published, source = evidence_inputs(version, github)
    evidence = promotion_evidence.verify(directory, state, published, source)
    return {"status": "evidence-verified", "version": version, **evidence}


def prepare_evidence(version, ait_directory, github=None):
    """Only run coverage for missing local evidence. The agent finishes the report and notes."""
    directory, state, published, source = evidence_inputs(version, github)
    result = {"version": version, **promotion_evidence.inspect(directory, published, source)}
    if result["status"] == "evidence-verified":
        return result
    validate_build_info(json.loads((directory / "BUILD-INFO.json").read_text()), state, source)
    if result["needs_measurement"] and ait_directory is not None:
        ait = workspaces.directory("ait", ait_directory)
        workspaces.verify_checkout("ait", ait)
        output = coverage_measurement.measure(ait, state["tag"], source)
        result.update(status="coverage-measured", measurement_directory=str(output))
    return result


def promote(args, github=None):
    import stable_promotion
    version = args.version.removeprefix("v")
    decision = macos_manifest.check_stable(version)
    if getattr(args, "resume_delivery", False):
        # A failed promotion may already have switched COS before Pages or the server was verified.
        if decision["stable_version"] != version:
            raise ValueError("--resume-delivery 仅可恢复当前 COS 稳定版本的下载入口。")
        path = ROOT / "artifacts/releases" / f"v{version}" / "state.json"
        if not path.is_file() or json.loads(path.read_text()).get("promotion", {}).get("status") != "running":
            raise ValueError("--resume-delivery 要求本版已有未完成的推广记录。")
    elif decision["status"] == "skipped":
        return decision
    return stable_promotion.execute(args, github)


def main():
    parser = argparse.ArgumentParser(prog="release", description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    for name in ("plan", "run", "promote", "status", "check-stable", "check-evidence", "prepare-evidence"):
        child = commands.add_parser(name, allow_abbrev=False)
        child.add_argument("version", help="明确的正式版本号，例如 0.2.0")
        if name == "prepare-evidence":
            mode = child.add_mutually_exclusive_group(required=True)
            mode.add_argument("--dry-run", action="store_true", help="只读列出缺失项，不运行测试")
            mode.add_argument("--ait-directory", help="本版 ait 工作区绝对路径，缺本地证据时在此实测 Rust 覆盖率")
        if name in ("plan", "run", "promote"):
            child.add_argument("--ait-directory", required=True, help="Ait 返回的 ait 发布工作区绝对路径")
        if name in ("plan", "promote"):
            for project in ("ait-web", "ait-server"):
                child.add_argument(f"--{project}-directory", required=name == "promote",
                                   help=f"稳定推广必填，Ait 返回的 {project} 工作区绝对路径")
        if name in ("run", "promote"):
            child.add_argument("--source-workspace-id",
                                help="可选：记录本次发布源码工作区的 Ait workspace id（wks_…），仅作溯源")
        if name == "plan":
            child.add_argument("--workflow", choices=("release", "beta", "stable"), default="release")
        if name == "promote":
            child.add_argument("--resume-delivery", action="store_true",
                               help="仅手动恢复已切换 COS 的同版本未完成入口部署与验证")
        if name in ("run", "promote"):
            child.add_argument("--source-commit", help="可选的完整 SHA，需已合入 ait 的 origin/main")
            child.add_argument("--resume-rebuild", action="store_true",
                               help="恢复已有同版本重建；显式指定源 SHA，保留原标签")
            # Accepted for old resume commands; nothing is downloaded any more.
            child.add_argument("--required-assets", action="store_true", help=argparse.SUPPRESS)
            child.add_argument("--wait-seconds", type=int, default=10800)
            child.add_argument("--poll-seconds", type=int, default=15, choices=range(1, 61), metavar="1..60")
    args = parser.parse_args()
    if args.action == "plan":
        result = {"status": "plan-only", **plan_from_args(args, args.workflow)}
    elif args.action == "check-stable":
        result = macos_manifest.check_stable(args.version.removeprefix("v"))
    elif args.action == "check-evidence":
        result = check_evidence(args.version.removeprefix("v"))
    elif args.action == "prepare-evidence":
        result = prepare_evidence(args.version.removeprefix("v"), args.ait_directory)
    elif args.action == "status":
        version = args.version.removeprefix("v")
        website.stable_version(version)
        path = ROOT / "artifacts/releases" / f"v{version}" / "state.json"
        result = summary(json.loads(path.read_text())) if path.exists() else {
            "phase": "not-started", "version": version, "tag": f"v{version}"}
    else:
        if args.wait_seconds < 1:
            parser.error("--wait-seconds 必须大于 0")
        locks = ROOT / "artifacts/releases"
        locks.mkdir(parents=True, exist_ok=True)
        with (locks / ".lock").open("w") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise ValueError("此工作区已有发布编排运行，请等待该进程完成。") from None
            result = {"run": execute, "promote": promote}[args.action](args)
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
