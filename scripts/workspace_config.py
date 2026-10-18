"""Resolve managed repository workspaces from the local config.toml."""

from pathlib import Path
import tomllib

PROJECTS = ("ait", "ait-server", "ait-web")


def load_workspaces(root):
    config = Path(root).resolve() / "config.toml"
    try:
        with config.open("rb") as stream:
            data = tomllib.load(stream)
    except FileNotFoundError:
        raise ValueError("缺少 config.toml；请在发布工作区执行 cp config.toml.example config.toml 并设置各项目工作区。") from None
    except tomllib.TOMLDecodeError as error:
        raise ValueError(f"config.toml 格式错误：{error}") from None
    workspaces = data.get("workspaces")
    if not isinstance(workspaces, dict):
        raise ValueError("config.toml 需要 [workspaces]，包含 ait、ait-server、ait-web。")
    unknown = workspaces.keys() - set(PROJECTS)
    if unknown:
        raise ValueError(f"config.toml 存在未知的工作区名称：{', '.join(sorted(unknown))}")
    resolved = {}
    for project in PROJECTS:
        value = workspaces.get(project)
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"config.toml 的 workspaces.{project} 必须是非空路径字符串。")
        path = Path(value).expanduser()
        resolved[project] = (path if path.is_absolute() else config.parent / path).resolve()
    return resolved
