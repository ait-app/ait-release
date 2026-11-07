"""Merge/deploy the stable website and verify the existing production download service."""

import json
from pathlib import Path
import re
import time
from urllib.parse import urljoin, urlsplit

import requests

import server_download
import website_release as website

WEB_REPOSITORY = "ait-app/ait-web"
SITE = "https://ait-app.com"
SERVER = "https://aitapp.cn"


def command(*args, **kwargs):
    import release_orchestrator
    return release_orchestrator.command(*args, **kwargs)


def git(directory, *args):
    output = command(["git", *args], cwd=directory).stdout
    return output.rstrip("\n") if args[0] == "status" else output.strip()


def gh_json(*args):
    return json.loads(command(["gh", *args]).stdout)


def wait(check, args):
    deadline = time.monotonic() + args.wait_seconds
    while time.monotonic() < deadline:
        value = check()
        if value is not None:
            return value
        time.sleep(args.poll_seconds)
    raise ValueError("等待生产发布超时；重新运行同版本 promote 恢复。")


def request(url, *, method="GET", redirects=True, ranged=False):
    headers = {"Cache-Control": "no-cache"}
    if ranged:
        headers["Range"] = "bytes=0-0"
    response = requests.request(method, url, headers=headers, allow_redirects=redirects,
                                stream=ranged, timeout=(10, 30))
    return response


def website_online(plan, directory):
    languages = website.languages(directory)
    for language in languages:
        pages = {}
        for page in ("download", "docs/platforms", "docs/daemon"):
            response = request(f"{SITE}/{language}/{page}/")
            if response.status_code != 200:
                return None
            pages[page] = response.text
        try:
            website.verify_pages(language, pages, plan["version"], plan["cos_url"])
        except ValueError:
            return None
    return {"verified": True, "version": plan["version"], "languages": languages}


def publish_website(directory, artifacts, state, plan, args, checkpoint):
    promotion = state["promotion"]
    record = promotion.setdefault("website_publication", {})
    changes = state["website"]["files"]
    # A clean recorded branch/commit can be adopted after a crash between commit and checkpoint.
    for name, patch in changes.items():
        if website.digest((directory / name).read_text()) != patch["after"]:
            raise ValueError("官网文件已偏离本次已验证内容，保留当前工作区。")
    branch = record.setdefault("branch", f"release/stable-{plan['version']}")
    if git(directory, "branch", "--show-current") not in ("main", branch):
        raise ValueError("官网不在 main 或本次发布分支，保留当前工作区。")
    checkpoint()
    if not record.get("commit"):
        status = git(directory, "status", "--porcelain", "--untracked-files=normal")
        entries = status.splitlines()
        if any(line[:2] != " M" or line[3:] not in changes for line in entries):
            raise ValueError("官网存在本次下载入口之外的改动，保留工作区。")
        head = git(directory, "rev-parse", "HEAD")
        current = git(directory, "branch", "--show-current")
        if status:
            if head != state["website"]["base_commit"]:
                raise ValueError("官网基线已变化，停止提交下载入口。")
            if current == "main":
                command(["git", "switch", "-c", branch], cwd=directory)
            elif current != branch:
                raise ValueError("官网不在本次发布分支，保留现有分支。")
            command(["git", "add", "--", *[line[3:] for line in entries]], cwd=directory)
            command(["git", "commit", "-m", f"docs: promote stable downloads to {plan['version']}"], cwd=directory)
            head = git(directory, "rev-parse", "HEAD")
        elif current != "main" and current != branch:
            raise ValueError("官网不在 main 或本次发布分支。")
        if not status and current == branch and head != state["website"]["base_commit"]:
            changed = git(directory, "diff", "--name-only", state["website"]["base_commit"], head).splitlines()
            if (git(directory, "rev-parse", "HEAD^") != state["website"]["base_commit"]
                    or not set(changed) <= set(changes)):
                raise ValueError("官网发布分支包含编排之外的提交，保留现状。")
        record.update(commit=head, needs_pr=current == branch or bool(status))
        checkpoint()
    if git(directory, "status", "--porcelain", "--untracked-files=normal"):
        raise ValueError("官网存在未提交改动，停止部署。")

    if record["needs_pr"] and not record.get("merge_commit"):
        if git(directory, "rev-parse", "HEAD") != record["commit"]:
            raise ValueError("官网 HEAD 与已验证的发布提交不一致。")
        command(["git", "push", "-u", "origin", branch], cwd=directory)
        prs = gh_json("pr", "list", "--repo", WEB_REPOSITORY, "--head", branch, "--state", "all",
                      "--json", "number,state,headRefOid,mergeCommit,url")
        if not prs:
            body = artifacts / "website-promotion-pr.md"
            body.write_text(f"""## Summary

```diff
- Previous stable desktop and daemon downloads
+ Stable {plan['version']} downloads verified on COS
```

## Evidence

- **Before:** public download links reference the previous stable version.
  **After:** npm check/build/verify and generated download/daemon links passed locally.
- COS version objects and stable update manifest verified before this change.

## Merge Danger

**Door:** two-way

**Blast Radius:** downloads
""")
            command(["gh", "pr", "create", "--repo", WEB_REPOSITORY, "--base", "main", "--head", branch,
                     "--title", f"docs: promote stable downloads to {plan['version']}", "--body-file", str(body)])
            prs = gh_json("pr", "list", "--repo", WEB_REPOSITORY, "--head", branch, "--state", "all",
                          "--json", "number,state,headRefOid,mergeCommit,url")
        if len(prs) != 1 or prs[0]["headRefOid"] != record["commit"]:
            raise ValueError("官网 PR 不唯一或来源提交不一致。")
        record.update(pr=prs[0]["number"], pr_url=prs[0]["url"])
        checkpoint()

        def checks():
            pr = gh_json("pr", "view", str(record["pr"]), "--repo", WEB_REPOSITORY,
                         "--json", "headRefOid,state,mergeCommit,statusCheckRollup")
            if pr["headRefOid"] != record["commit"] or pr["state"] == "CLOSED":
                raise ValueError("官网 PR 已关闭或提交发生变化。")
            if pr["state"] == "MERGED":
                return pr
            runs = pr["statusCheckRollup"]
            if not runs or any(item.get("status") != "COMPLETED" for item in runs):
                return None
            if any(item.get("conclusion") not in ("SUCCESS", "SKIPPED", "NEUTRAL") for item in runs):
                raise ValueError("官网 PR 检查失败；修复后重跑 promote。")
            return pr
        pr = wait(checks, args)
        if pr["state"] != "MERGED":
            command(["gh", "pr", "merge", str(record["pr"]), "--repo", WEB_REPOSITORY,
                     "--squash", "--match-head-commit", record["commit"]])
            pr = gh_json("pr", "view", str(record["pr"]), "--repo", WEB_REPOSITORY, "--json", "state,mergeCommit")
        if pr["state"] != "MERGED":
            raise ValueError("官网 PR 尚未合入。")
        record["merge_commit"] = pr["mergeCommit"]["oid"]
        checkpoint()
    elif not record["needs_pr"]:
        record["merge_commit"] = record["commit"]
        checkpoint()

    if git(directory, "branch", "--show-current") == branch:
        command(["git", "switch", "main"], cwd=directory)
    git(directory, "fetch", "origin", "main")
    git(directory, "merge", "--ff-only", "origin/main")

    def deployed():
        runs = gh_json("api", f"repos/{WEB_REPOSITORY}/actions/workflows/ci.yml/runs?head_sha={record['merge_commit']}&per_page=100")["workflow_runs"]
        runs = [run for run in runs if run["head_branch"] == "main" and run["event"] in ("push", "workflow_dispatch")]
        if not runs:
            return None
        run = max(runs, key=lambda value: value["id"])
        if run["status"] != "completed":
            return None
        if run["conclusion"] != "success":
            raise ValueError(f"官网部署失败：{run['html_url']}")
        jobs = gh_json("api", f"repos/{WEB_REPOSITORY}/actions/runs/{run['id']}/jobs")["jobs"]
        if not any(job["name"] == "deploy" and job["conclusion"] == "success" for job in jobs):
            raise ValueError("官网工作流未确认 Pages deploy 成功。")
        return {"workflow_url": run["html_url"], "commit": record["merge_commit"]}
    deployment = wait(deployed, args)
    verified = wait(lambda: website_online(plan, directory), args)
    record.update(deployment, online=verified)
    checkpoint()
    return {**deployment, **verified, "pr_url": record.get("pr_url")}


def verify_server(directory, artifacts, plan, args):
    expected = json.loads((artifacts / "latest-macos.json").read_text())
    api = SERVER + "/api/v1"

    def check():
        for name in ("latest-mac.yml", "stable-mac.yml"):
            response = request(api + "/updates/macos/" + name)
            if response.status_code != 200 or response.json() != expected["channels"]["latest"]:
                return None
        response = request(api + "/downloads/macos/latest")
        if response.status_code != 200 or response.json() != {"version": plan["version"]}:
            return None
        response = request(api + "/downloads/macos", method="HEAD", redirects=False)
        if response.status_code != 307 or response.headers.get("Location") not in expected["macos"].values():
            return None
        for name in plan["macos_assets"]:
            response = request(api + f"/updates/macos/files/{plan['tag']}/{name}", ranged=True)
            try:
                if response.status_code != 206 or response.headers.get("Content-Range") != f"bytes 0-0/{(artifacts / name).stat().st_size}":
                    return None
                with (artifacts / name).open("rb") as stream:
                    if response.raw.read(2) != stream.read(1):
                        return None
            finally:
                response.close()
        response = request(SERVER + "/login")
        if response.status_code != 200:
            return None
        scripts = re.findall(r'<script[^>]+src="([^"]+)"', response.text)
        bundles = ""
        for script in scripts:
            url = urljoin(SERVER, script)
            if urlsplit(url).netloc != urlsplit(SERVER).netloc:
                raise ValueError("服务端登录页脚本不是同源地址。")
            response = request(url)
            if response.status_code != 200:
                return None
            bundles += response.text
            for chunk in re.findall(r'import\("(\./LoginView-[^\"]+\.js)"\)', response.text):
                chunk_response = request(urljoin(url, chunk))
                if chunk_response.status_code != 200:
                    return None
                bundles += chunk_response.text
        if server_download.mode(directory) == "manifest-api":
            if not all(route in bundles for route in ("/v1/downloads/macos/latest", "/v1/downloads/macos")):
                return None
        elif plan["cos_url"] not in bundles or f"v{plan['version']}" not in bundles:
            return None
        return {"verified": True, "version": plan["version"], "mode": server_download.mode(directory),
                "source_commit": git(directory, "rev-parse", "HEAD"),
                "new_image_or_deployment": "none performed; existing production endpoints verified",
                "scope": "HTTP feeds, redirects, one-byte downloads, deployed login bundle; observed request location"}
    return wait(check, args)
