# Ait 正式版发布编排

入口为本仓库的 `./scripts/release`，ait 目录从根目录 `config.toml` 的 `[workspaces]` 读取。首次使用执行 `cp config.toml.example config.toml` 并编辑路径。顺序固定为：

```mermaid
flowchart LR
  A[ait 标签与构建] --> B[下载并校验 Release 附件]
  B --> C[草稿转为正式版]
  C --> D[ait CI 同步 COS]
  D --> E[验证 COS 与 GitHub 最新版链接]
```

官网、平台文档、独立 daemon 文档和 ait-server 登录页都使用不带版本号的固定链接，发版后不需要修改：

| 文件 | GitHub | COS |
| --- | --- | --- |
| macOS DMG | `https://github.com/ait-app/ait/releases/latest/download/Ait-macos-arm64.dmg` | `https://ait-release-1251719274.cos.ap-shanghai.myqcloud.com/Ait-macos-arm64.dmg` |
| Linux 独立 daemon | `…/releases/latest/download/Ait-daemon-linux-x64.tar.gz` | `…/Ait-daemon-linux-x64.tar.gz` |
| macOS 独立 daemon | `…/releases/latest/download/Ait-daemon-macos-arm64.tar.gz` | `…/Ait-daemon-macos-arm64.tar.gz` |

ait 的 release 工作流为正式版生成这三个副本并写入 `SHA256SUMS`；Release 转为正式版时，ait 的 `release-mirror.yml` 把带版本号文件上传到 COS（只写一次），再覆盖上表的 COS 最新版对象。细节见 ait 仓库的 `docs/operations/releasing.md`。本编排不再上传 COS，也不修改 ait-web 或 ait-server。

## 准备发布源码

1. 确定本次正式版本 `X.Y.Z`，在配置的 ait 工作区完成版本与发布内容准备，遵循该仓库的 `AGENTS.md` 和验证要求。Rust workspace、npm workspaces 和锁文件版本需一致。将准备好的源码合入远端 `main`。
2. 确认 `gh auth status` 正常。ait 仓库需已配置 Secrets `COS_SECRET_ID`、`COS_SECRET_KEY`，权限见 [COS 设置说明](cos.md)。
3. 明确要发布的 commit；编排只接受已属于 `ait` 的 `origin/main` 历史的源码。未指定 commit 时，新标签使用获取到的远端 `main`；恢复已有编排时继续使用记录中的 commit。

源码版本不匹配时，编排会在创建标签前停止。它从锁定 commit 提取版本文件，执行 ait 自己的 `verify-release-version.mjs`；本机 ait 的 checkout 保持原位。

## 预览与执行

以下 `0.2.0` 只是示例，使用时替换为本次实际版本。

离线预览产物名、最新版链接和步骤，不读取凭据、不访问网络：

```sh
./scripts/release plan 0.2.0
```

执行完整链路：

```sh
./scripts/release run 0.2.0 --source-commit <完整commit-SHA>
```

也可省略 `--source-commit`，由编排解析并锁定来源。`run` 会创建并推送新版本标签，并公开发布 GitHub Release；它是实际执行命令。

查询本地执行记录：

```sh
./scripts/release status 0.2.0
```

## 步骤与完成条件

### 1. 发布 ait

确认 ait 远端、源码版本和 GitHub 登录后，锁定源 commit 并保存状态。GitHub 已有更高正式版本时停止。若 `v<version>` 不存在，推送该 commit 的标签以触发 `.github/workflows/release.yml`；已有标签必须指向同一个 commit。

等待该发布构建成功，用 `BUILD-INFO.json` 中的源 commit、标签、版本和工作流地址核对来源。Release 必须同时有唯一且非空的以下附件：

- `Ait-<version>-macos-arm64.dmg`、`Ait-<version>-daemon-linux-x64.tar.gz`、`Ait-<version>-daemon-macos-arm64.tar.gz`。
- 最新版副本 `Ait-macos-arm64.dmg`、`Ait-daemon-linux-x64.tar.gz`、`Ait-daemon-macos-arm64.tar.gz`。
- `SHA256SUMS`、`BUILD-INFO.json`。

更早的 ait 版本没有最新版副本，不能用本编排补跑。

### 2. 下载并校验

从**指定标签**下载上述附件到临时目录。每个文件的 SHA-256 必须与 `SHA256SUMS` 一致，最新版副本必须与对应的带版本号文件相同，大小和可用的 GitHub API digest 也需一致。下载前后复核附件 ID 等信息，避免在附件替换过程中混用不同构建。

### 3. 发布 GitHub Release

ait 的工作流创建 Draft Release。校验通过后，编排执行 `gh release edit --draft=false --latest` 并核验公开状态；已有正式 Release 直接复核使用。从这一刻起，GitHub 的 `releases/latest/download/…` 指向本次版本。

### 4. 等待 COS 同步

发布会触发 ait 的 Mirror Release to COS 工作流。编排以匿名 HEAD 轮询 COS，直到三个带版本号对象的 SHA-256 元数据正确，且三个最新版对象的 `x-cos-meta-release-version` 为本次版本、SHA-256 与本次文件一致。同步工作流失败时立即停止并给出运行地址；默认最多等待一小时，可用 `--mirror-wait-seconds` 调整。

最后检查 GitHub 的三个 `releases/latest/download/…` 链接都重定向到本次标签。

**完成条件：**以上检查全部通过，编排记录 `complete`。报告列出 Release 地址、各文件 SHA-256、COS 带版本号与最新版地址、GitHub 最新版地址。

## 恢复与记录

本次执行记录位于 `artifacts/releases/v<version>/state.json`，可读交付报告为同目录的 `report.json`，均已被 Git 忽略。

失败后重新执行同一版本的 `run` 命令。每次会复核已有标签、构建和附件；已发布的 Release 不重复创建。构建工作流失败时，按失败日志修复或重跑后恢复。COS 同步失败时，修复原因（例如 Secrets 或 COS 权限）后手动重跑：

```sh
gh workflow run release-mirror.yml --repo ait-app/ait -f tag=v<version>
```

完成后用同一 `run` 命令恢复，编排会继续验证。默认等待构建最多三小时，可用 `--wait-seconds` 调整。整个工作区同时只运行一个发布编排。

GitHub CLI 参考：[发布草稿 Release](https://cli.github.com/manual/gh_release_edit)、[按标签下载附件](https://cli.github.com/manual/gh_release_download)、[手动运行工作流](https://cli.github.com/manual/gh_workflow_run)。
