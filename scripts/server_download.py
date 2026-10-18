"""Verify manifest-backed downloads, or update older static login download links."""

import re

import release_files
from website_release import stable_version

WORKSPACE = "ait-server"
BRANCH = "master"
LOGIN = "web/src/views/LoginView.vue"
FILES = (LOGIN,)
DYNAMIC_HREF = ':href="apiUrl(\'/v1/downloads/macos\')"'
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
    if DYNAMIC_HREF in card[0]:
        markers = ("const downloadVersion = ref('')", "'/v1/downloads/macos/latest'",
                   "public: true", "typeof release?.version === 'string'",
                   "downloadVersion.value = release.version.trim().replace(/^v/i, '')",
                   "onMounted(loadDownloadVersion)")
        label = "downloadVersion ? `v${downloadVersion} · Apple 芯片` : 'Apple 芯片'"
        if (card[0].count(DYNAMIC_HREF) != 1 or re.search(r'(?<!\S)href=', card[0])
                or label not in card[0] or not all(marker in original for marker in markers)):
            raise ValueError("ait-server 动态下载入口、版本请求或显示结构发生变化。")
        return {LOGIN: {"before": release_files.digest(original), "after": release_files.digest(original), "content": original}}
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


def mode(directory):
    return "manifest-api" if DYNAMIC_HREF in (directory / LOGIN).read_text() else "static-cos"


def verify_build(directory, version, url):
    changes = prepare(directory, version, url)
    if changes[LOGIN]["before"] != changes[LOGIN]["after"]:
        raise ValueError("ait-server 登录页源码未同步本次下载链接与版本。")
    bundles = list((directory / "web/dist/assets").glob("LoginView-*.js"))
    if len(bundles) != 1:
        raise ValueError("无法唯一定位 ait-server 构建后的登录页。")
    content = bundles[0].read_text()
    if mode(directory) == "manifest-api":
        routes = ("/v1/downloads/macos/latest", "/v1/downloads/macos")
        if "Apple 芯片" not in content or not all(re.search(r"(['\"`])" + re.escape(route) + r"\1", content) for route in routes):
            raise ValueError("ait-server 登录页构建产物未包含动态下载及版本接口。")
    elif url not in content or f"v{version} ·" not in content:
        raise ValueError("ait-server 登录页构建产物未包含本次下载链接与显示版本。")
