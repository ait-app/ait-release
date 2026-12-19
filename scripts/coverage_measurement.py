"""Measure the published source in the target Ait worktree without changing its checkout."""

from datetime import datetime, timezone
import json
from pathlib import Path
import shlex
import subprocess
import tempfile


# The comparable package sets in docs/stable-promotion.md. No workspace-wide tests.
SUBSET = ("daemon", "domain", "metadata", "model", "persistence", "provider", "provider-antigravity")
EXTENDED = SUBSET + ("api", "bot", "filesystem", "provider-native", "provider-core",
                     "provider-opencode", "provider-claude", "provider-builtin")
SCOPES = (("A", SUBSET, "coverage-llvm-subset.json"), ("B", EXTENDED, "coverage-llvm.json"))


def summarize(path):
    """Report LLVM counts directly. Test failures still require review of the logs."""
    units = json.loads(path.read_text())["data"]
    if len(units) != 1 or not units[0]["files"]:
        raise ValueError(f"LLVM 未返回单份有效的覆盖率报告：{path}")
    lines = [f"插桩文件数 {len(units[0]['files'])}"]
    for metric in ("regions", "functions", "lines"):
        totals = units[0]["totals"][metric]
        covered, count = totals["covered"], totals["count"]
        if count <= 0 or not 0 <= covered <= count:
            raise ValueError(f"LLVM {metric} 计数无效：{path}")
        lines.append(f"- {metric} {covered}/{count} ({covered / count:.2%})")
    return lines


def measure(ait, tag, source):
    def git(*args):
        return subprocess.check_output(["git", *args], cwd=ait, text=True).strip()

    def check_source():
        if git("rev-parse", "HEAD") != source or git("status", "--porcelain", "--untracked-files=normal"):
            raise ValueError(f"覆盖率实测要求干净的 ait 工作区且 HEAD 等于 {source}。")

    check_source()
    scratch = ait / ".tmp"
    if scratch.is_symlink() or subprocess.run(["git", "check-ignore", "-q", ".tmp/"], cwd=ait).returncode:
        raise ValueError("ait 的 .tmp 目录必须在当前工作区内并由 Git 忽略。")
    scratch.mkdir(exist_ok=True)
    # Isolate each attempt. A failed test run must never pick up a previous JSON report.
    output = Path(tempfile.mkdtemp(dir=scratch, prefix=f"ait-release-{tag}-{source[:12]}-"))
    lines = [f"# {tag} Rust 覆盖率实测", "", f"源码 commit {source}", f"tree {git('rev-parse', 'HEAD^{tree}')}",
             f"工作区 {ait}", f"开始时间 {datetime.now(timezone.utc).isoformat()}",
             "以下为插桩结果。核对测试日志和失败用例后再汇总验收证据。"]
    for scope, packages, filename in SCOPES:
        report = output / filename
        log = output / f"coverage-rust-{scope}.log"
        args = ["cargo", "llvm-cov", "--locked"]
        for package in packages:
            args.extend(["--package", package])
        args.extend(["--tests", "--ignore-run-fail", "--json", "--output-path", str(report)])
        with log.open("w") as stream:
            run = subprocess.run(args, cwd=ait, stdout=stream, stderr=subprocess.STDOUT)
        if run.returncode or not report.is_file():
            raise ValueError(f"Rust 口径 {scope} 未完成，检查 {log}。")
        check_source()
        try:
            results = summarize(report)
        except (KeyError, TypeError, ValueError) as error:
            raise ValueError(f"无法核实 {report}：{error}") from error
        lines.extend(["", f"## 口径 {scope}", "", shlex.join(args), f"日志 {log.name}", "", *results])
    lines.extend(["", f"结束时间 {datetime.now(timezone.utc).isoformat()}", ""])
    (output / "coverage-rust.md").write_text("\n".join(lines), encoding="utf-8")
    return output
