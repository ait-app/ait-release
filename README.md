# Ait release 工作区

管理 ait、ait-server、ait-web 的发布协作。AI 开始任务时读取 [AGENTS.md](AGENTS.md)，其中记录仓库目录、平台入口和下载链接维护位置。

首次使用复制工作区配置：

```sh
cp config.toml.example config.toml
```

编辑 `config.toml` 的 `[workspaces]` 即可调整三个仓库的位置。模板 [config.toml.example](config.toml.example) 默认使用同级目录；也支持绝对路径、`~/` 和含空格的目录。相对路径以 `config.toml` 所在目录为基准，与命令运行时的当前目录无关。发布编排和 CNB 入口统一读取该文件，缺失或配置错误会给出提示。`config.toml` 已被 Git 忽略，本仓库只维护示例模板。

ait 正式版的完整链路见 [发布编排](docs/ait-release.md)：发布 ait → 下载并校验 DMG 与独立 daemon 归档 → 草稿转为正式版 → 等待 ait CI 更新 COS 与 GitHub `latest` Release 并验证。官网与 ait-server 登录页使用固定的最新版链接，发版时不再修改。

```sh
./scripts/release plan 0.2.0
./scripts/release run 0.2.0 --source-commit <完整commit-SHA>
./scripts/release status 0.2.0
```

版本号仅为示例。`plan` 离线预览；`run` 执行发布并支持恢复，在 COS 与 GitHub 最新版链接都指向本次版本后记录完成。

COS 上传由 ait 的 `release-latest.yml` 完成，需要 ait 仓库的 `COS_SECRET_ID`、`COS_SECRET_KEY` Secrets，见 [COS 设置说明](docs/cos.md)。本仓库的 `./scripts/cos` 只用于手动补传或排查，目标配置在 [config/cos.json](config/cos.json)。

CNB 使用 `./scripts/cnb-api` 自动定位 ait-server 目录并复用登录。API 令牌权限不足时，按 [CNB 授权说明](docs/cnb.md) 配置后运行 `./scripts/cnb-api check`。

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
./scripts/cos configure
./scripts/cos check
```

需要 Python 3.11 或更新版本。`configure` 在交互终端隐藏输入密钥，保存到被 Git 忽略、权限为 `600` 的 `.env.cos`。本仓库不会因初始化配置而开始发布。

本地验证：

```sh
.venv/bin/python -m unittest discover -s tests -v
```
