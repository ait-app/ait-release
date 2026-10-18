"""Validate and atomically apply recorded download-link patches."""

import hashlib
import os
import tempfile
from pathlib import Path


def digest(content):
    return hashlib.sha256(content.encode()).hexdigest()


def validate_current(directory, changes, files):
    if set(changes) != set(files):
        raise ValueError("下载入口更新记录不完整，请核对编排状态。")
    for name, change in changes.items():
        if digest(change["content"]) != change["after"]:
            raise ValueError("下载入口更新记录的内容校验失败。")
        if digest((directory / name).read_text()) not in (change["before"], change["after"]):
            raise ValueError(f"{name} 存在编排之外的改动，已保留当前文件。")


def apply(directory, changes, files):
    validate_current(directory, changes, files)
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
