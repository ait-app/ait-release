"""Validate explicit directories supplied by the caller that opened the Ait worktrees."""

from pathlib import Path
import subprocess


ORIGINS = {
    "ait": "git@github.com:ait-app/ait",
    "ait-web": "git@github.com:ait-app/ait-web",
    "ait-server": "https://cnb.cool/ait-app/ait-server",
}


def directory(project, value):
    option = f"--{project}-directory"
    if not value or not Path(value).is_absolute():
        raise ValueError(f"{option} 必须传入 Ait 返回的 {project} 工作区绝对路径。")
    path = Path(value).resolve()
    if not path.is_dir():
        raise ValueError(f"{option} 指向的目录不存在：{path}")
    return path


def verify_checkout(project, path):
    """Reject primary checkouts, subdirectories and worktrees from a different project."""
    def git(*args):
        result = subprocess.run(["git", "-C", str(path), *args], capture_output=True, text=True)
        if result.returncode:
            raise ValueError(f"无法核对 {project} 工作区 {path}：{result.stderr.strip()}")
        return result.stdout.rstrip("\n")

    root, git_dir, common_dir = git("rev-parse", "--show-toplevel", "--absolute-git-dir",
                                    "--path-format=absolute", "--git-common-dir").splitlines()
    if Path(root).resolve() != path or Path(git_dir).resolve() == Path(common_dir).resolve():
        raise ValueError(f"--{project}-directory 必须指向 Ait 隔离 worktree 的根目录：{path}")
    if git("remote", "get-url", "origin").rstrip("/").removesuffix(".git") != ORIGINS[project]:
        raise ValueError(f"{project} 工作区 {path} 的 origin 与约定不符。")
