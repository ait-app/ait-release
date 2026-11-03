#!/usr/bin/env python3
"""Prepare Ait's Draft Release; finalize, mirror and update downloads after continuation."""

import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace

import cos_upload
import ios_release
import macos_manifest
import server_download
import website_release as website
from workspace_config import load_workspaces

ROOT = Path(__file__).resolve().parents[1]
REPOSITORY = "ait-app/ait"
WORKFLOW = ".github/workflows/release.yml"
REPOS = {"ait": "git@github.com:ait-app/ait", "ait-web": "git@github.com:ait-app/ait-web",
         "ait-server": "https://cnb.cool/ait-app/ait-server"}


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


def release_plan(version):
    version = version.removeprefix("v")
    website.stable_version(version)
    workspaces = load_workspaces(ROOT)
    target = cos_upload.target()
    asset = f"Ait-{version}-macos-arm64.dmg"
    if target["key_prefix"]:
        raise ValueError("macOS 更新路由要求 config/cos.json 的 key_prefix 为空。")
    base = f"https://{target['bucket']}.cos.{target['region']}.myqcloud.com/v{version}/"
    daemons = website.daemon_assets(version)
    return {
        "version": version, "tag": f"v{version}", "repository": REPOSITORY, "asset": asset,
        "daemon_assets": daemons, "daemon_cos_urls": {name: base + name for name in daemons},
        "macos_assets": macos_manifest.assets(version),
        "manifest_url": f"https://{target['bucket']}.cos.{target['region']}.myqcloud.com/latest-macos.json",
        "config_file": str(ROOT / "config.toml"),
        "ait_directory": str(workspaces["ait"]), "website_directory": str(workspaces["ait-web"]),
        "server_directory": str(workspaces["ait-server"]),
        "cos_url": base + asset,
        "steps": ["prepare-github-draft", "download-and-verify-assets", "pause-before-finalize", "finalize-github-release",
                  "upload-and-verify-cos", "publish-and-verify-macos-manifest",
                  "update-and-verify-ait-web", "update-and-verify-ait-server-download"],
        "continue_command": f"./scripts/release run {version} --continue",
        "website_files": list(website.FILES),
        "website_checks": ["npm ci", "npm run check", "npm run build", "npm run verify"],
        "website_delivery": "validated local changes",
        "server_download_files": list(server_download.FILES),
        "server_download_checks": [" ".join(arguments) for arguments in server_download.CHECKS],
        "server_download_check_directory": str(workspaces["ait-server"] / "web"),
        "server_download_delivery": "validated manifest-backed entry or static changes; production deployment tracked separately",
    }


def mirrored_assets(plan):
    return (*plan["macos_assets"], *plan["daemon_assets"])


def release_assets(plan):
    return (*mirrored_assets(plan), "latest-mac.yml", "SHA256SUMS", "BUILD-INFO.json")


def installer_assets(plan):
    return (plan["asset"], f"Ait-{plan['version']}-linux-amd64.deb", "SHA256SUMS")


def required_assets(plan):
    return (*release_assets(plan), f"Ait-{plan['version']}-linux-amd64.deb")


def verify_remote_build_info(release, plan, source, run):
    info = {"version": plan["version"], "releaseTag": plan["tag"], "sourceCommit": source,
            "workflowCommit": run["head_sha"], "workflowRunUrl": run["html_url"]}
    expected = hashlib.sha256((json.dumps(info, indent=2) + "\n").encode()).hexdigest()
    fingerprint = asset_fingerprint(release, ["BUILD-INFO.json"])["BUILD-INFO.json"]
    if fingerprint.get("digest") != "sha256:" + expected:
        raise ValueError("远端 BUILD-INFO 摘要与本次源码和工作流不一致。")
    return expected


def verify_installers(directory, plan, fingerprint, source_commit):
    sums = (directory / "SHA256SUMS").read_text()
    checksums = {}
    for name, expected in fingerprint.items():
        path = directory / name
        with path.open("rb") as stream:
            actual = hashlib.file_digest(stream, "sha256").hexdigest()
        if path.stat().st_size != expected["size"] or expected.get("digest") != "sha256:" + actual:
            raise ValueError(f"GitHub 安装包摘要或大小校验失败：{name}")
        if name != "SHA256SUMS":
            if actual != checksum_for(sums, name):
                raise ValueError(f"SHA256SUMS 安装包校验失败：{name}")
            checksums[name] = actual
    return checksums


def asset_fingerprint(release, names):
    if release.get("prerelease"):
        raise ValueError("官网正式版编排不接收 GitHub 预发布版本。")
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
    for name in fingerprint:
        if name == "SHA256SUMS":
            continue
        with (directory / name).open("rb") as stream:
            actual = hashlib.file_digest(stream, "sha256").hexdigest()
        if actual != checksum_for(sums, name):
            raise ValueError(f"GitHub 附件 SHA-256 校验失败：{name}")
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
    return {name: checksum_for(sums, name) for name in mirrored_assets(plan)}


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
            if website.stable_version(tag) > website.stable_version(version):
                raise ValueError("GitHub 已有更新的正式版，停止将官网指向旧版本。")

    def download(self, tag, names, directory):
        arguments = ["gh", "release", "download", tag, "--repo", REPOSITORY, "--dir", str(directory)]
        for name in names:
            arguments.extend(["--pattern", name])
        command(arguments)

    def wait_ready(self, plan, source_commit, directory, timeout, interval, progress, installers_only=False):
        deadline = time.monotonic() + timeout
        names = release_assets(plan)
        last = None
        while time.monotonic() < deadline:
            release = self.release(plan["tag"])
            complete = release is not None and all(
                sum(asset["name"] == name and asset.get("size", 0) > 0 for asset in release.get("assets", [])) == 1
                for name in names
            )
            if complete and not installers_only:
                asset_fingerprint(release, names)
                with tempfile.TemporaryDirectory(dir=directory) as temporary:
                    self.download(plan["tag"], ["BUILD-INFO.json"], Path(temporary))
                    info = json.loads((Path(temporary) / "BUILD-INFO.json").read_text())
                run_id = validate_build_info(info, plan, source_commit)
                run = self.api(f"actions/runs/{run_id}")
            else:
                runs = self.api(f"actions/workflows/release.yml/runs?head_sha={source_commit}&per_page=100")["workflow_runs"]
                candidates = [run for run in runs if
                              (run.get("head_branch") == plan["tag"] and run.get("event") == "push")
                              or (installers_only and run.get("event") == "workflow_dispatch")]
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
                    if installers_only:
                        verify_remote_build_info(release, plan, source_commit, run)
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
    if changed:
        if previous is None or head != previous["base_commit"]:
            raise ValueError(f"{updater.WORKSPACE} 存在已有改动，请先处理后再开始编排。")
        updater.validate_current(directory, previous["files"])
        status = subprocess.run(["git", "status", "--porcelain", "-z", "--untracked-files=normal"],
                                cwd=directory, capture_output=True, check=True).stdout
        entries = [entry.decode() for entry in status.split(b"\0") if entry]
        if any(entry[:2] != " M" or entry[3:] not in updater.FILES for entry in entries):
            raise ValueError(f"{updater.WORKSPACE} 含已暂存或编排之外的改动，已停止后续写入。")
        return
    if git(directory, "branch", "--show-current") != updater.BRANCH:
        raise ValueError(f"请先将 {updater.WORKSPACE} 切换到已同步的 {updater.BRANCH} 分支。")
    git(directory, "fetch", "origin", updater.BRANCH)
    if head != git(directory, "rev-parse", f"origin/{updater.BRANCH}"):
        raise ValueError(f"请先同步 {updater.WORKSPACE} 的 {updater.BRANCH} 分支，再恢复编排。")
    state[key] = {"base_commit": head, "files": updater.prepare(directory, plan["version"], plan["cos_url"])}


def prepare_website(directory, state, plan):
    prepare_download_workspace(directory, state, plan, "website", website)


def prepare_server_download(directory, state, plan):
    prepare_download_workspace(directory, state, plan, "server_download", server_download)
    state["server_download"]["mode"] = server_download.mode(directory)


def summary(state):
    value = {key: item for key, item in state.items() if key not in ("website", "server_download")}
    if state.get("awaiting_confirmation"):
        value["continue_command"] = f"./scripts/release run {state['version']} --continue"
        if state.get("rebuild"):
            value["continue_command"] += f" --source-commit {state['source_commit']} --resume-rebuild"
        if state.get("local_download_scope") == "dmg-linux-deb-checksums":
            value["continue_command"] = None
            value["continuation_note"] = "本轮只允许 DMG、Linux 安装包和 checksum；后续 COS 产物来源及下载范围尚待明确。"
    for key in ("website", "server_download"):
        step = state.get(key, {})
        value[key] = {"base_commit": step.get("base_commit"), "files": list(step.get("files", {})),
                      "validated": step.get("validated", False),
                      "delivery": "validated local changes" if step.get("validated") else "pending"}
    value["server_download"]["production_deployment"] = "not-managed-by-orchestrator"
    value["server_download"]["mode"] = state.get("server_download", {}).get("mode", "static-cos")
    if value["server_download"].get("validated") and value["server_download"]["mode"] == "manifest-api":
        value["server_download"]["delivery"] = "validated manifest-backed entry; version supplied by COS JSON"
    if value.get("phase") == "complete" and not all(value[key]["validated"] for key in ("website", "server_download")):
        value["phase"] = "download-links-pending"
    return value


def execute(args, github=None):
    plan = release_plan(args.version)
    directory = ROOT / "artifacts/releases" / plan["tag"]
    directory.mkdir(parents=True, exist_ok=True)
    state_path = directory / "state.json"
    state = json.loads(state_path.read_text()) if state_path.exists() else {"tag": plan["tag"], "version": plan["version"], "phase": "pending", "cos_url": plan["cos_url"]}
    complete_required = (getattr(args, "required_assets", False)
                         or state.get("local_download_scope") == "desktop-cos-required")
    installers_only = not complete_required and (getattr(args, "installers_only", False)
                       or state.get("local_download_scope") == "dmg-linux-deb-checksums")
    if installers_only:
        state["local_download_scope"] = "dmg-linux-deb-checksums"
    if (state["tag"], state["version"], state["cos_url"]) != (plan["tag"], plan["version"], plan["cos_url"]):
        raise ValueError("已有编排记录与本次版本或 COS 目标不一致。")
    ait, web, server = (Path(plan[key]) for key in ("ait_directory", "website_directory", "server_directory"))
    for name, repo in (("ait", ait), ("ait-web", web), ("ait-server", server)):
        if git(repo, "remote", "get-url", "origin").removesuffix(".git").rstrip("/") != REPOS[name]:
            raise ValueError(f"{name} 的工作目录或 origin 与约定不符。")
    if git(ait, "status", "--porcelain", "--untracked-files=normal"):
        raise ValueError("ait 存在未提交改动，请先准备并合入本次发布源码。")
    command(["gh", "auth", "status"])
    cos_upload.remote_operation(SimpleNamespace(command="check", env_file=ROOT / ".env.cos"))
    github = github or GitHub()
    github.require_latest(plan["version"])
    prepare_website(web, state, plan)
    prepare_server_download(server, state, plan)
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

    release, run = github.wait_ready(plan, source, directory, args.wait_seconds, args.poll_seconds, progress,
                                     installers_only=installers_only)
    if rebuilt and run.get("event") != "workflow_dispatch":
        raise ValueError("重建恢复只接受来源校验通过的手动 Release 构建。")
    names = required_assets(plan) if complete_required else installer_assets(plan) if installers_only else release_assets(plan)
    if installers_only:
        verify_remote_build_info(release, plan, source, run)
    fingerprint = asset_fingerprint(release, names)
    if state.get("assets") is not None and state["assets"] != fingerprint:
        previous = state["assets"]
        if (complete_required and state.get("local_download_scope") == "dmg-linux-deb-checksums"
                and set(previous) <= set(fingerprint)
                and all(fingerprint[name] == expected for name, expected in previous.items())):
            state["previous_installer_assets"] = previous
        else:
            raise ValueError("同版本的 GitHub 附件已被替换，停止沿用旧编排结果。")
    if complete_required:
        state["local_download_scope"] = "desktop-cos-required"
        state.pop("pending_cos_artifact_source", None)
    state.update(phase="github-draft" if release.get("draft") else "github-published",
                 release_url=release["html_url"], assets=fingerprint,
                 github_release={"draft": release.get("draft"), "published_at": release.get("published_at")})
    write_json(state_path, state)

    print("仅下载并核对 DMG、Linux DEB 和 SHA256SUMS。" if installers_only else
          "核对本次安装文件、独立 daemon 归档、SHA256SUMS 和 BUILD-INFO.json。", flush=True)
    verifier = verify_installers if installers_only else verify_download
    try:
        if not all(re.fullmatch(r"sha256:[0-9a-f]{64}", item.get("digest") or "") for item in fingerprint.values()):
            raise ValueError("附件缺少远端 SHA-256 digest，本次重新下载。")
        digests = verifier(directory, plan, fingerprint, source)
    except (OSError, ValueError):
        with tempfile.TemporaryDirectory(dir=directory) as temporary:
            staging = Path(temporary)
            missing = []
            for name in names:
                cached = directory / name
                expected = fingerprint[name]
                valid = cached.is_file() and cached.stat().st_size == expected["size"]
                if valid:
                    with cached.open("rb") as stream:
                        valid = expected.get("digest") == "sha256:" + hashlib.file_digest(stream, "sha256").hexdigest()
                if valid:
                    shutil.copy2(cached, staging / name)
                else:
                    missing.append(name)
            if missing:
                github.download(plan["tag"], missing, staging)
            digests = verifier(staging, plan, fingerprint, source)
            if asset_fingerprint(github.release(plan["tag"]), names) != fingerprint:
                raise ValueError("下载期间 GitHub 附件发生变化，已停止上传。")
            for name in names:
                os.replace(staging / name, directory / name)
    else:
        if asset_fingerprint(github.release(plan["tag"]), names) != fingerprint:
            raise ValueError("复核缓存期间 GitHub 附件发生变化，已停止上传。")
        print("本地文件与当前 Release 的摘要、大小及来源一致，复用已校验产物。", flush=True)
    state.update(phase="download-verified", sha256=digests[plan["asset"]], checksums=digests)
    write_json(state_path, state)

    # Recheck the actual Draft state and assets before the pause or publication.
    ready = github.release(plan["tag"])
    if ready is None or asset_fingerprint(ready, names) != fingerprint:
        raise ValueError("继续发布前 GitHub 附件发生变化，请核对 Release。")
    state["github_release"] = {"draft": ready.get("draft"), "published_at": ready.get("published_at")}
    if not (getattr(args, "continue_release", False) or state.get("continuation_authorized") is True):
        state.update(phase="github-draft-ready" if ready.get("draft") else "github-published",
                     awaiting_confirmation=True)
        write_json(state_path, state)
        report = summary(state)
        write_json(directory / "report.json", report)
        print("附件校验完成，等待继续；GitHub Release "
              + ("保持 Draft。" if ready.get("draft") else "此前已公开。"), flush=True)
        if report.get("continue_command"):
            print(f"继续命令：{report['continue_command']}", flush=True)
        else:
            print(report["continuation_note"], flush=True)
        return report

    # Persist continuation so a failure later in this run can be retried normally.
    state.update(continuation_authorized=True, awaiting_confirmation=False)
    write_json(state_path, state)
    print("Finalize GitHub Release：发布并核验正式版。", flush=True)
    published = github.publish(plan, ready)
    if asset_fingerprint(published, names) != fingerprint:
        raise ValueError("发布期间 GitHub 附件发生变化，请核对 Release。")
    state.update(phase="github-published", release_url=published["html_url"],
                 github_release={"draft": published.get("draft"), "published_at": published.get("published_at")})
    write_json(state_path, state)

    if installers_only:
        state.update(pending_cos_artifact_source=True,
                     delivery_status="github-published-cos-pending")
        write_json(state_path, state)
        report = summary(state)
        write_json(directory / "report.json", report)
        print("GitHub Release 已公开；保留三文件下载范围，COS 所需其他产物的来源尚待明确。", flush=True)
        return report

    # Upload one object at a time so a same-name conflict stops before later assets.
    print("上传 COS 并校验公开下载地址。", flush=True)
    base = plan["cos_url"].rsplit("/", 1)[0] + "/"
    urls = {name: base + name for name in mirrored_assets(plan)}
    mirrors = {}
    for name in mirrored_assets(plan):
        upload = cos_upload.upload_plan(directory / name, plan["version"], digests[name], version_directory=True)
        if upload["url"] != urls[name]:
            raise ValueError("COS 目标在运行期间发生变化。")
        mirrored = cos_upload.remote_operation(SimpleNamespace(command="upload", env_file=ROOT / ".env.cos"), upload)
        mirrors[name] = {key: mirrored[key] for key in ("status", "url", "key", "sha256", "size")}
    state.update(phase="cos-verified", cos=mirrors[plan["asset"]],
                 macos_cos={name: mirrors[name] for name in plan["macos_assets"]},
                 daemon_cos={name: mirrors[name] for name in plan["daemon_assets"]})
    write_json(state_path, state)

    print("全部安装文件公开验证通过，最后更新根目录 latest-macos.json。", flush=True)
    github.require_latest(plan["version"])
    state["macos_manifest"] = macos_manifest.publish(directory, plan["version"], ROOT / ".env.cos")
    state["phase"] = "manifest-verified"
    write_json(state_path, state)

    github.require_latest(plan["version"])
    prepare_website(web, state, plan)
    prepare_server_download(server, state, plan)
    state["website"]["validated"] = False
    state["server_download"]["validated"] = False
    write_json(state_path, state)  # Persist the complete patch before its first file is written.
    website.apply(web, state["website"]["files"])
    state["phase"] = "website-updated"
    write_json(state_path, state)
    for arguments in (["npm", "ci"], ["npm", "run", "check"], ["npm", "run", "build"], ["npm", "run", "verify"]):
        command(arguments, cwd=web, capture=False)
    website.verify_build(web, plan["version"], plan["cos_url"])
    state["website"]["validated"] = True
    state["phase"] = "website-validated"
    write_json(state_path, state)

    print("核对 ait-server 登录页下载与版本入口，并验证构建。", flush=True)
    server_download.apply(server, state["server_download"]["files"])
    state["phase"] = "server-download-updated"
    write_json(state_path, state)
    for arguments in server_download.CHECKS:
        command(arguments, cwd=server / "web", capture=False)
    server_download.verify_build(server, plan["version"], plan["cos_url"])
    state["server_download"]["validated"] = True
    state["phase"] = "complete"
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
            child.add_argument("--continue", dest="continue_release", action="store_true",
                               help="继续执行 finalize GitHub Release、COS 和下载入口更新；默认在 Draft 校验完成后暂停")
            child.add_argument("--resume-rebuild", action="store_true",
                               help="恢复已有同版本重建；必须显式指定源 SHA，状态需记录原标签 commit，默认保持 Draft 暂停")
            child.add_argument("--installers-only", action="store_true",
                               help="简化验证：仅下载 DMG、Linux DEB 和 SHA256SUMS；继续时只公开 GitHub，不扩大下载")
            child.add_argument("--required-assets", action="store_true",
                               help="下载桌面/COS 必需产物及 Linux DEB，复用已校验缓存；不下载 Windows 或其他 Linux 格式")
            child.add_argument("--wait-seconds", type=int, default=10800)
            child.add_argument("--poll-seconds", type=int, default=15, choices=range(1, 61), metavar="1..60")
    args = parser.parse_args()
    plan = release_plan(args.version)
    if args.action == "plan":
        result = {"status": "plan-only", **plan}
    elif args.action == "status":
        path = ROOT / "artifacts/releases" / plan["tag"] / "state.json"
        result = summary(json.loads(path.read_text())) if path.exists() else {"phase": "not-started", **plan}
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
