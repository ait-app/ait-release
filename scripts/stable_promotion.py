"""Promote the CI-mirrored release on COS to the stable channel and production downloads."""

from pathlib import Path

import promotion_evidence
import release_delivery
import release_orchestrator as release
import server_download
import website_release as website


def execute(args, github=None):
    plan, directory, state, ready, github = release.prepare_artifacts(args, github, promotion=True)
    if ready.get("draft") or ready.get("prerelease") or not ready.get("published_at"):
        raise ValueError("COS 稳定推广要求已公开的 GitHub 正式 Release；请先执行 release run。")
    # The stable channel reuses latest-mac.yml's sha512 without local installers; a verified beta channel
    # means CI (or the legacy run) already checked those values against the real files.
    if state.get("beta_delivery", {}).get("status") not in ("published-and-verified", "superseded"):
        raise ValueError("COS 稳定推广要求 release run 已核验本版 COS beta；请先完成 release run。")
    promotion = state.setdefault("promotion", {})
    # Measured coverage and production protocol acceptance gate every stable write; nothing is
    # published, prepared or switched before this check passes.
    promotion["evidence"] = promotion_evidence.verify(directory, plan, ready, state["source_commit"])
    web, server = (Path(plan[key]) for key in ("website_directory", "server_directory"))
    # Reuse our recorded website commit on resume; do not reinterpret it as user edits.
    if promotion.get("website_publication"):
        release_delivery.check_website_publication(web, state)
        state["website"]["directory"] = str(web)
    else:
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
    # The ait release workflow mirrored these files; promotion only rechecks them before the pointer.
    verified = release.verify_cos_objects(directory, state, plan)
    # CI's cos-beta job also rewrites latest-macos.json, without sharing our lock.
    active = github.active_cos_writers()
    if active:
        raise ValueError("ait 仍有运行中的 release.yml 或 cos-upload.yml 运行，可能同时改写 latest-macos.json；"
                         f"等待其结束后重跑 promote：{', '.join(run.get('html_url', str(run.get('id'))) for run in active)}")
    if getattr(args, "resume_delivery", False):
        state["macos_manifest"] = release.macos_manifest.verify_stable(directory, plan["version"], verified)
    else:
        state["macos_manifest"] = release.macos_manifest.publish(directory, plan["version"], release.ROOT / ".env.cos",
                                                                 channel="latest", verified=verified)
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
    sizes = {name: state["remote_assets"][name]["size"] for name in plan["macos_assets"]}
    promotion["server"] = release_delivery.verify_server(server, directory, plan, args, sizes)
    promotion["status"] = "complete"
    state["phase"] = "stable-complete"
    checkpoint()
    return release.summary(state)
