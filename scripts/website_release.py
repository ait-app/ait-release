"""Prepare and apply the versioned macOS download update in ait-web."""

import hashlib
from pathlib import Path
import re
import tempfile
import os

SITE = "src/lib/site.ts"
PAGE = "src/pages/[lang]/download.astro"
DOCS = ("content/docs/zh/platforms.md", "content/docs/en/platforms.md")
FILES = (SITE, PAGE, *DOCS)


def digest(content):
    return hashlib.sha256(content.encode()).hexdigest()


def stable_version(version):
    if not re.fullmatch(r"(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)", version):
        raise ValueError("官网正式版编排的版本格式为 X.Y.Z，可带 v 前缀。")
    return tuple(map(int, version.split(".")))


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
    return {name: {"before": digest((directory / name).read_text()), "after": digest(text), "content": text}
            for name, text in content.items()}


def validate_current(directory, changes):
    if set(changes) != set(FILES):
        raise ValueError("官网更新记录不完整，请核对编排状态。")
    for name, change in changes.items():
        if digest(change["content"]) != change["after"]:
            raise ValueError("官网更新记录的内容校验失败。")
        current = digest((directory / name).read_text())
        if current not in (change["before"], change["after"]):
            raise ValueError(f"{name} 存在编排之外的改动，已保留当前文件。")


def apply(directory, changes):
    # Validate the complete set before writing. A partial write can be resumed.
    validate_current(directory, changes)
    for name, change in changes.items():
        path = directory / name
        if digest(path.read_text()) == change["after"]:
            continue
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as stream:
                temporary = Path(stream.name)
                os.chmod(temporary, path.stat().st_mode & 0o777)
                stream.write(change["content"])
            os.replace(temporary, path)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)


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
