# Ait release 工作区

管理 ait、ait-server、ait-web 的发布协作。AI 开始任务时读取 [AGENTS.md](AGENTS.md)，其中记录仓库目录、平台入口和下载链接维护位置。

## 从 Ait 传入工作区

按 [工作区约定](AGENTS.md#仓库与目录) 在当前主机用 `workspace_list` 定位项目，`workspace_create` 为本次任务创建隔离 worktree。把 Ait 返回的 `workspaceDirectory` 绝对路径分别赋给下表中的 shell 变量。路径可以包含空格，每次调用都要显式传入。旧本机目录配置已停用。

| 操作 | 需要的 Ait 工作区 |
| --- | --- |
| [常规发布](docs/ait-release.md) | `plan`、`run` 传 ait 的 `AIT_DIR`，协议验收另在 ait-server 隔离工作区核对源码 |
| [稳定推广](docs/stable-promotion.md) | 本版 `AIT_DIR`（缺证据时在这里补测），另开 ait-web 的 `AIT_WEB_DIR` 和 ait-server 的 `AIT_SERVER_DIR` |
| [CNB 检查与命令转发](docs/cnb.md) | ait-server 的 `AIT_SERVER_DIR` |
| `release status`、`check-evidence`、`prepare-evidence --dry-run`、`check-stable`、凭据配置、COS 工具 | 无 |

```sh
# AIT_SOURCE_ID 代表本版 ait 工作区 ID，SOURCE_COMMIT 是版本 PR 合入后的完整 SHA
./scripts/release plan 0.2.2 --ait-directory "$AIT_DIR"
./scripts/release run 0.2.2 --ait-directory "$AIT_DIR" \
  --source-workspace-id "$AIT_SOURCE_ID" --source-commit "$SOURCE_COMMIT"
./scripts/release status 0.2.2
# 常规 release 完成实测、生成本地证据并更新 Release Notes 正文后核验
./scripts/release check-evidence 0.2.2

# 仅在用户明确要求 COS 稳定推广时执行。skipped 即成功退出
./scripts/release check-stable 0.2.2
# 仅 promotion-needed 才继续。准备本版工作区后运行，已有证据会直接复用
./scripts/release prepare-evidence 0.2.2 --ait-directory "$AIT_DIR"
# 若缺证据，推广 Agent 先完成定向测量、协议验收与报告同步，再严格核验
./scripts/release check-evidence 0.2.2
./scripts/release plan 0.2.2 --workflow stable --ait-directory "$AIT_DIR" \
  --ait-web-directory "$AIT_WEB_DIR" --ait-server-directory "$AIT_SERVER_DIR"
./scripts/release promote 0.2.2 --ait-directory "$AIT_DIR" \
  --ait-web-directory "$AIT_WEB_DIR" --ait-server-directory "$AIT_SERVER_DIR"
```

[推广任务](prompts/ait-promote.md)在发现证据缺失时会[自动补齐并继续](docs/stable-promotion.md#自动补齐验收证据)。单独运行 `prepare-evidence` 可生成 Rust 覆盖率，最终验收还需要 Agent 汇总实测、补齐公开说明并通过 `check-evidence`。

官网和服务端在各自的工作区检出最新远端默认分支对应的提交。独立分支和 detached HEAD 均可，主 checkout 可以继续占用 `main` 或 `master`。

版本号仅为示例。COS beta 由 ait 的 cos-upload.yml 在构建后直接上传和更新（稳定标签的 release.yml 只启动它）；常规 run 不下载产物、不需要 COS 凭据，自动发布 GitHub 正式 Release 并更新 Latest，从公网复核 COS 文件与 beta 清单，记录 `release-complete`。常规任务接着完成[覆盖率实测和生产协议验收](docs/ait-release.md#验收证据交付)，用 `check-evidence` 核对本地文件与公开说明。GitHub 的正式版/Latest 不等于 COS 的 latest/stable：COS 稳定清单、下载入口、官网部署和服务端生产验证只由独立 promote 执行。GitHub finalize 已合入 run，无须另行执行；旧独立 finalize 入口已移除。stable-complete 则要求官网和服务端线上验证。Draft ready 不暂停，旧 --continue 已移除。

每次常规 release 的正式标签自动触发 Android 构建及 Google Play 内测提交，并启动 iOS Xcode Cloud / TestFlight 内测构建。发布前同步已提交的 iOS 原生元数据与本地 Pod 锁文件。`run` 从锁定源码检查原生版本、build number、本地 Pod 版本及 checksum，全部通过后才推送标签；具体步骤与 Node、Ruby、锁定 CocoaPods 的要求见 [准备发布源码](docs/ait-release.md#准备发布源码)。

COS 的固定入口是 `./scripts/cos`，目标配置在 [config/cos.json](config/cos.json)，用于 promote 写稳定清单和手工兜底。首次使用请按 [COS 设置说明](docs/cos.md) 创建发布子用户、绑定权限并在本机配置密钥。

CNB 用 `./scripts/cnb-api --ait-server-directory "$AIT_SERVER_DIR" check` 复用登录并验证权限。令牌权限不足时按 [CNB 授权说明](docs/cnb.md) 配置。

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
