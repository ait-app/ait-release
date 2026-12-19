#!/usr/bin/env python3
"""Run CNB CLI in ait-server, optionally using a locally configured API token."""

import argparse
import getpass
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile

import workspaces

ROOT = Path(__file__).resolve().parents[1]


def save_token(token):
    if not token or "\n" in token or "\r" in token:
        raise ValueError("令牌为空或含换行，未写入配置。")
    destination = ROOT / ".env.cnb"
    if destination.is_symlink():
        raise ValueError(".env.cnb 是符号链接，请改用本地普通文件。")
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", dir=ROOT, prefix=".env.cnb.", delete=False) as stream:
            temporary = Path(stream.name)
            os.chmod(temporary, 0o600)
            stream.write(f"CNB_TOKEN={shlex.quote(token)}\n")
        os.replace(temporary, destination)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def cli_environment():
    environment = os.environ.copy()
    path = ROOT / ".env.cnb"
    if not environment.get("CNB_TOKEN") and path.is_file():
        lines = [line.strip() for line in path.read_text().splitlines() if line.strip() and not line.lstrip().startswith("#")]
        if len(lines) != 1:
            raise ValueError(".env.cnb 应只包含一项 CNB_TOKEN，请重新执行 configure。")
        name, separator, value = lines[0].partition("=")
        try:
            values = shlex.split(value, comments=True)
        except ValueError:
            values = []
        if name.strip() != "CNB_TOKEN" or not separator or len(values) != 1 or not values[0]:
            raise ValueError(".env.cnb 格式无效，请重新执行 configure。")
        environment["CNB_TOKEN"] = values[0]
    environment["CNB_API_ENDPOINT"] = "https://api.cnb.cool"
    return environment


def main(arguments=None):
    arguments = sys.argv[1:] if arguments is None else arguments
    if not arguments or arguments in (["--help"], ["-h"]):
        print("用法：./scripts/cnb-api configure")
        print("      ./scripts/cnb-api --ait-server-directory <工作区绝对路径> check | <cnb 命令及参数>")
        print("configure：隐藏输入令牌并保存；check：实际读取 ait-server Release 验证权限。")
        return
    if arguments == ["configure"]:
        if not sys.stdin.isatty():
            raise ValueError("configure 需要交互终端，请由用户在本机终端运行。")
        save_token(getpass.getpass("CNB_TOKEN: ").strip())
        print('已保存 .env.cnb（权限 600，已被 Git 忽略）。运行 ./scripts/cnb-api --ait-server-directory "$AIT_SERVER_DIR" check 验证 Release 访问。')
        return
    parser = argparse.ArgumentParser(prog="cnb-api", add_help=False, allow_abbrev=False)
    parser.add_argument("--ait-server-directory", required=True)
    options, arguments = parser.parse_known_args(arguments)
    if not arguments:
        parser.error("请指定 check 或 cnb 命令。")
    server = workspaces.directory("ait-server", options.ait_server_directory)
    workspaces.verify_checkout("ait-server", server)
    executable = shutil.which("cnb")
    if executable is None:
        raise ValueError("未找到 cnb CLI，请先安装 @cnbcool/cnb-cli。")
    if arguments == ["check"]:
        arguments = ["releases", "list-releases", "--repo", "ait-app/ait-server", "--page", "1", "--page-size", "1"]
    environment = cli_environment()
    os.chdir(server)
    os.execvpe(executable, [executable, *arguments], environment)


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, subprocess.CalledProcessError) as error:
        print(f"错误：{error}", file=sys.stderr)
        sys.exit(1)
    except (KeyboardInterrupt, EOFError):
        print("已取消。", file=sys.stderr)
        sys.exit(130)
