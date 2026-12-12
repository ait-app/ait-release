"""Evidence preflight for COS stable promotion.

Promotion never measures anything itself: the executor measures this version's source coverage and
verifies its production protocol requirements first, records both in the published Release Notes and
in this version's artifacts directory. This module only checks that the record exists and that it
names the measured source commit, so a stable channel is never switched without it.
"""

from pathlib import Path

# Release Notes must carry both sections; see docs/stable-promotion.md 「准备项 2、3」.
SECTIONS = ("覆盖率实测", "生产协议验收")
EVIDENCE_FILE = "coverage-evidence.md"
MINIMUM_BYTES = 2048
SOURCE_PREFIX = 12


def verify(directory, plan, published_release, source_commit):
    """Stop before any stable write unless this version's measurements are recorded.

    published_release is the public GitHub release of plan['tag'], directory this version's
    artifacts folder. Returns what was verified so the promotion state keeps the trail.
    """
    body = published_release.get("body") or ""
    prefix = source_commit[:SOURCE_PREFIX]
    missing = [section for section in SECTIONS if section not in body]
    if missing:
        raise ValueError(
            "COS 稳定推广要求本版 Release Notes 记录实测证据，缺少章节：" + "、".join(missing)
            + f"；请补齐 {plan['tag']} 的 Release Notes（只改正文，不动 draft/prerelease/Latest 与附件）后重跑 promote。")
    if prefix not in body:
        raise ValueError(f"Release Notes 的实测证据未写明所测源码 commit（需包含 {prefix} 或完整 SHA）。")
    path = Path(directory) / EVIDENCE_FILE
    if not path.is_file() or path.stat().st_size < MINIMUM_BYTES:
        raise ValueError(f"缺少本地实测证据 {path}（至少 {MINIMUM_BYTES} 字节）；"
                         "请按 docs/stable-promotion.md 完成覆盖率实测与生产协议验收后重跑 promote。")
    if prefix not in path.read_text(encoding="utf-8", errors="replace"):
        raise ValueError(f"{path} 未写明所测源码 commit（需包含 {prefix} 或完整 SHA）。")
    return {"release_notes_sections": list(SECTIONS), "evidence_file": str(path),
            "evidence_bytes": path.stat().st_size, "source_commit": source_commit}
