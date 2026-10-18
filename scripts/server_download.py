"""Update and verify the versioned macOS download in ait-server's login page."""

import re

import release_files
from website_release import stable_version

WORKSPACE = "ait-server"
BRANCH = "master"
LOGIN = "web/src/views/LoginView.vue"
FILES = (LOGIN,)
CHECKS = (["npm", "ci"],
          ["npx", "--no-install", "prettier", "--check", "src/views/LoginView.vue"],
          ["npm", "run", "typecheck"],
          ["npm", "test", "--", "src/views/LoginView.test.ts"],
          ["npm", "run", "build"])


def prepare(directory, version, url):
    stable_version(version)
    original = (directory / LOGIN).read_text()
    cards = list(re.finditer(r'<a\b(?=[^>]*(?<!\S)class="(?:[^"]*\s)?login-download(?:\s[^"]*)?")[^>]*>[\s\S]*?</a>', original))
    if len(cards) != 1:
        raise ValueError("无法唯一定位 ait-server 登录页的下载入口。")
    card = cards[0]
    links = list(re.finditer(r'(?<!\S)href="(https://[^"\s]+/Ait-([0-9]+\.[0-9]+\.[0-9]+)-macos-arm64\.dmg)"', card[0]))
    labels = list(re.finditer(r'(<small>\s*v)([0-9]+\.[0-9]+\.[0-9]+)(?=\s*·)', card[0]))
    if len(links) != 1 or len(labels) != 1 or links[0][2] != labels[0][2]:
        raise ValueError("ait-server 登录页的 DMG 链接与显示版本不一致或结构发生变化。")
    if stable_version(links[0][2]) > stable_version(version):
        raise ValueError("ait-server 登录页已指向更新的版本，停止覆盖下载入口。")
    updated = card[0].replace(links[0][0], f'href="{url}"', 1)
    updated = re.sub(r'(<small>\s*v)([0-9]+\.[0-9]+\.[0-9]+)(?=\s*·)',
                     lambda match: f"{match[1]}{version}", updated, count=1)
    content = original[:card.start()] + updated + original[card.end():]
    return {LOGIN: {"before": release_files.digest(original), "after": release_files.digest(content), "content": content}}


def validate_current(directory, changes):
    release_files.validate_current(directory, changes, FILES)


def apply(directory, changes):
    release_files.apply(directory, changes, FILES)


def verify_build(directory, version, url):
    changes = prepare(directory, version, url)
    if changes[LOGIN]["before"] != changes[LOGIN]["after"]:
        raise ValueError("ait-server 登录页源码未同步本次下载链接与版本。")
    bundles = list((directory / "web/dist/assets").glob("LoginView-*.js"))
    if len(bundles) != 1:
        raise ValueError("无法唯一定位 ait-server 构建后的登录页。")
    content = bundles[0].read_text()
    if url not in content or f"v{version} ·" not in content:
        raise ValueError("ait-server 登录页构建产物未包含本次下载链接与显示版本。")
