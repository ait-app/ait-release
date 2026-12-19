"""Identify missing measurements separately from the strict stable promotion gate."""

from pathlib import Path

# Release Notes must carry both sections; see docs/stable-promotion.md 「准备项 2、3」.
SECTIONS = ("覆盖率实测", "生产协议验收")
EVIDENCE_FILE = "coverage-evidence.md"
MINIMUM_BYTES = 2048
SOURCE_PREFIX = 12


def inspect(directory, published_release, source_commit):
    """A missing report requires measurement even if the public notes look complete."""
    body = published_release.get("body") or ""
    prefix = source_commit[:SOURCE_PREFIX]
    missing = [section for section in SECTIONS if section not in body]
    problems = []
    if missing:
        problems.append("Release Notes 缺少章节：" + "、".join(missing))
    elif prefix not in body:
        problems.append(f"Release Notes 未写明所测源码 commit（需包含 {prefix} 或完整 SHA）")
    needs_notes = bool(problems)
    path = Path(directory) / EVIDENCE_FILE
    size = path.stat().st_size if path.is_file() else 0
    if size < MINIMUM_BYTES:
        problems.append(f"缺少本地实测证据 {path}（至少 {MINIMUM_BYTES} 字节）")
    elif prefix not in path.read_text(encoding="utf-8", errors="replace"):
        raise ValueError(f"{path} 与所测源码 commit 不符（需包含 {prefix} 或完整 SHA），请核对来源。")
    result = {"evidence_file": str(path), "evidence_bytes": size, "source_commit": source_commit}
    if problems:
        return {**result, "status": "evidence-needed", "problems": problems,
                "needs_measurement": size < MINIMUM_BYTES, "needs_notes": needs_notes}
    return {**result, "status": "evidence-verified", "release_notes_sections": list(SECTIONS)}


def verify(directory, plan, published_release, source_commit):
    """Require both deliverables before any stable write, including after a repair."""
    result = inspect(directory, published_release, source_commit)
    if result.pop("status") != "evidence-verified":
        raise ValueError("。".join(result["problems"]) + "。请按 docs/stable-promotion.md 自动补齐证据，"
                         f"再运行 ./scripts/release check-evidence {plan['tag']}。")
    return result
