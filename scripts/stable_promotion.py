"""Promote existing release artifacts to COS stable and production downloads."""

from pathlib import Path

import release_delivery
import release_orchestrator as release
import server_download
import website_release as website


def execute(args, github=None):
    plan, directory, state, ready, github = release.prepare_artifacts(args, github, promotion=True)
    if ready.get("draft") or ready.get("prerelease") or not ready.get("published_at"):
        raise ValueError("COS 稳定推广要求已公开的 GitHub 正式 Release；请先执行 release finalize。")
    web, server = (Path(plan[key]) for key in ("website_directory", "server_directory"))
    for name, path in (("ait-web", web), ("ait-server", server)):
        if release.git(path, "remote", "get-url", "origin").removesuffix(".git").rstrip("/") != release.REPOS[name]:
            raise ValueError(f"{name} 的工作目录或 origin 与约定不符。")
    promotion = state.setdefault("promotion", {})
    # Reuse our recorded website commit on resume; do not reinterpret it as user edits.
    if not promotion.get("website_publication"):
        release.prepare_website(web, state, plan)
    release.prepare_server_download(server, state, plan)
    release.save_state(directory, state)

    current = github.release(plan["tag"])
    if current is None or release.asset_fingerprint(current, state["remote_assets"]) != state["remote_assets"]:
        raise ValueError("稳定推广期间附件发生变化，停止更新入口。")
    if current.get("draft") or current.get("prerelease") or not current.get("published_at"):
        raise ValueError("GitHub 正式 Release 状态发生变化，停止 COS 稳定推广。")
    state["phase"] = "stable-artifacts-verified"
    release.save_state(directory, state)
    release.mirror_assets(directory, state, plan)
    state["macos_manifest"] = release.macos_manifest.publish(directory, plan["version"], release.ROOT / ".env.cos", channel="latest")
    state["phase"] = "stable-manifest-verified"
    release.save_state(directory, state)

    if not promotion.get("website_publication"):
        website.apply(web, state["website"]["files"])
        state["website"]["validated"] = False
        state["phase"] = "stable-website-updated"
        release.save_state(directory, state)
        for command in (["npm", "ci"], ["npm", "run", "check"], ["npm", "run", "build"], ["npm", "run", "verify"]):
            release.command(command, cwd=web, capture=False)
        website.verify_build(web, plan["version"], plan["cos_url"])
        state["website"]["validated"] = True
    server_download.apply(server, state["server_download"]["files"])
    state["server_download"]["validated"] = False
    state["phase"] = "stable-server-download-updated"
    release.save_state(directory, state)
    for command in server_download.CHECKS:
        release.command(command, cwd=server / "web", capture=False)
    server_download.verify_build(server, plan["version"], plan["cos_url"])
    state["server_download"]["validated"] = True
    release.save_state(directory, state)

    def checkpoint():
        release.save_state(directory, state)

    promotion["website"] = release_delivery.publish_website(web, directory, state, plan, args, checkpoint)
    state["phase"] = "stable-website-deployed"
    checkpoint()
    promotion["server"] = release_delivery.verify_server(server, directory, plan, args)
    promotion["status"] = "complete"
    state["phase"] = "stable-complete"
    checkpoint()
    return release.summary(state)
