"""Prepare and apply the versioned macOS and standalone daemon downloads in ait-web."""

import re
from urllib.parse import urlsplit

import release_files
from release_files import digest

WORKSPACE = "ait-web"
BRANCH = "main"
SITE = "src/lib/site.ts"
PAGE = "src/pages/[lang]/download.astro"
DOCS = ("content/docs/zh/platforms.md", "content/docs/en/platforms.md")
DAEMON_DOCS = ("content/docs/zh/daemon.md", "content/docs/en/daemon.md")
FILES = (SITE, PAGE, *DOCS, *DAEMON_DOCS)
DAEMON_TARGETS = ("linux-x64", "macos-arm64")
RELEASE_DOWNLOAD = "https://github.com/ait-app/ait/releases/download"
VERSION = r"[0-9]+\.[0-9]+\.[0-9]+"


def stable_version(version):
    if not re.fullmatch(r"(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)", version):
        raise ValueError("官网正式版编排的版本格式为 X.Y.Z，可带 v 前缀。")
    return tuple(map(int, version.split(".")))


def daemon_assets(version):
    return [f"Ait-{version}-daemon-{target}.tar.gz" for target in DAEMON_TARGETS]


def daemon_links(version, url):
    # Daemon archives share the DMG's COS bucket and prefix.
    mirror = url.rsplit("/", 1)[0]
    return [link for name in daemon_assets(version)
            for link in (f"{RELEASE_DOWNLOAD}/v{version}/{name}", f"{mirror}/{name}")]


def prepare_daemon_docs(content, version, url):
    markers = rf"VERSION=({VERSION})\b|Ait-({VERSION})-daemon-|/download/v({VERSION})/"
    found = {next(filter(None, match.groups())) for name in DAEMON_DOCS
             for match in re.finditer(markers, content[name])}
    if len(found) != 1:
        raise ValueError("ait-web 的独立 daemon 文档版本不唯一或结构发生变化，请先核对。")
    old = found.pop()
    if stable_version(old) > stable_version(version):
        raise ValueError("官网 daemon 文档已指向更新的版本，停止覆盖下载入口。")
    for name in DAEMON_DOCS:
        text = re.sub(rf"\bVERSION={re.escape(old)}\b", f"VERSION={version}", content[name])
        text = text.replace(f"Ait-{old}-daemon-", f"Ait-{version}-daemon-")
        text = re.sub(rf"(?<![0-9A-Za-z.])v{re.escape(old)}(?![0-9A-Za-z.])", f"v{version}", text)
        mirror = url.rsplit("/", 1)[0]
        host = urlsplit(url).netloc
        for asset in daemon_assets(version):
            text = re.sub(rf"https://{re.escape(host)}/(?:[A-Za-z0-9._-]+/)*{re.escape(asset)}", f"{mirror}/{asset}", text)
        text = re.sub(rf"https://{re.escape(host)}/(?:v\$\{{VERSION\}}/)?\$\{{ASSET\}}", f"https://{host}/v${{VERSION}}/${{ASSET}}", text)
        if f"VERSION={version}" not in text or not all(link in text for link in daemon_links(version, url)):
            raise ValueError(f"{name} 缺少 VERSION 或 GitHub/COS 下载链接，请先核对。")
        content[name] = text


def prepare(directory, version, url):
    content = {name: (directory / name).read_text() for name in FILES}
    pattern = r"(macDmgMirror:\s*\{\s*url:\s*')([^']+)('\s*,\s*version:\s*')([^']+)(')"
    matches = list(re.finditer(pattern, content[SITE]))
    if len(matches) != 1:
        raise ValueError("ait-web 的 macDmgMirror 结构发生变化，请先核对下载配置。")
    match = matches[0]
    old_url, old_version = match[2], match[4]
    if stable_version(old_version) > stable_version(version):
        raise ValueError("官网已指向更新的版本，停止覆盖下载入口。")
    content[SITE] = re.sub(pattern, lambda m: f"{m[1]}{url}{m[3]}{version}{m[5]}", content[SITE])

    cards = list(re.finditer(r'<article class="download-card">[\s\S]*?</article>', content[PAGE]))
    mac_cards = [card for card in cards if 'name="apple"' in card[0]]
    if len(mac_cards) != 1:
        raise ValueError("无法唯一定位 ait-web 的 macOS 下载卡片。")
    card = mac_cards[0]
    old_button = 'class="button button-primary" href={product.latestRelease}'
    new_button = 'class="button button-primary" href={product.macDmgMirror.url}'
    if card[0].count(old_button) == 1:
        updated_card = card[0].replace(old_button, new_button)
    elif card[0].count(new_button) == 1:
        updated_card = card[0]
    else:
        raise ValueError("macOS 主下载按钮结构发生变化，请先核对下载页。")
    content[PAGE] = content[PAGE][:card.start()] + updated_card + content[PAGE][card.end():]

    for name in DOCS:
        # Match the single version-labelled mirror link, preserving translated prose.
        link = rf"(\[[^\]\n]*DMG[^\]\n]*?)v{re.escape(old_version)}([^\]\n]*\]\(){re.escape(old_url)}(\))"
        content[name], count = re.subn(link, lambda m: f"{m[1]}v{version}{m[2]}{url}{m[3]}", content[name])
        if count != 1:
            raise ValueError(f"{name} 的版本与下载配置不一致，请先核对。")
    prepare_daemon_docs(content, version, url)
    return {name: {"before": digest((directory / name).read_text()), "after": digest(text), "content": text}
            for name, text in content.items()}


def validate_current(directory, changes):
    release_files.validate_current(directory, changes, FILES)


def apply(directory, changes):
    release_files.apply(directory, changes, FILES)


def verify_build(directory, version, url):
    for language in ("zh", "en"):
        page = (directory / "dist" / language / "download/index.html").read_text()
        # Check the rendered macOS primary button, not just a secondary mirror link.
        links = re.findall(r'<a\b[^>]*\bclass="[^"]*button-primary[^"]*"[^>]*>', page)
        if not any(f'href="{url}"' in link for link in links) or f"v{version}" not in page:
            raise ValueError(f"{language} 下载页未生成本次 COS 主下载链接及版本。")
        platforms = (directory / "dist" / language / "docs/platforms/index.html").read_text()
        if url not in platforms or f"v{version}" not in platforms:
            raise ValueError(f"{language} 平台文档未生成本次 COS 链接及版本。")
        daemon = (directory / "dist" / language / "docs/daemon/index.html").read_text()
        if not all(f'href="{link}"' in daemon for link in daemon_links(version, url)) or f"v{version}" not in daemon:
            raise ValueError(f"{language} 独立 daemon 文档未生成本次 GitHub/COS 下载链接及版本。")
