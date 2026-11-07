"""Promote existing beta artifacts and complete stable production delivery."""

from pathlib import Path

import release_delivery
import release_orchestrator as release
import server_download
import website_release as website


def execute(args, github=None):
    plan, directory, state, ready, github = release.prepare_artifacts(args, github, promotion=True)
    if ready.get("draft"):
        raise ValueError("稳定推广要求已公开的 beta；请先执行 release run。")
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

    published = github.promote(plan, ready)
    if release.asset_fingerprint(published, state["remote_assets"]) != state["remote_assets"]:
        raise ValueError("稳定推广期间附件发生变化，停止更新入口。")
    state.update(phase="stable-github-published", release_url=published["html_url"],
                 github_release={"draft": False, "prerelease": False, "published_at": published.get("published_at")})
    release.save_state(directory, state)
    release.mirror_assets(directory, state, plan)
    github.require_latest(plan["version"])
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
    if not promotion.get("aur_dispatch"):
        # A prerelease -> stable transition is not the initial published event.
        release.command(["gh", "workflow", "run", "publish-aur.yml", "--repo", release.REPOSITORY,
                         "--ref", plan["tag"], "-f", f"tag={plan['tag']}"])
        promotion["aur_dispatch"] = {"status": "requested", "tag": plan["tag"],
                                     "workflow": "publish-aur.yml"}
        checkpoint()
    promotion["status"] = "complete"
    state["phase"] = "stable-complete"
    checkpoint()
    return release.summary(state)
