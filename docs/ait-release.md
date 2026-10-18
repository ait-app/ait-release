# Ait 正式版发布编排

入口为本仓库的 `./scripts/release`，各项目目录从根目录 `config.toml` 的 `[workspaces]` 读取。首次使用执行 `cp config.toml.example config.toml` 并编辑路径。顺序固定为：

```mermaid
flowchart LR
  A[ait 标签与构建] --> B[发布 GitHub Release]
  B --> C[下载并校验 DMG]
  C --> D[上传 COS 并验证公开地址]
  D --> E[更新 ait-web 并验证构建]
```

此编排对应 ait 的正式桌面版本和官网 macOS Apple Silicon 下载入口。ait-server 版本按自己的流程发布。

## 准备发布源码

1. 确定本次正式版本 `X.Y.Z`，在配置的 ait 工作区完成版本与发布内容准备，遵循该仓库的 `AGENTS.md` 和验证要求。Rust workspace、npm workspaces 和锁文件版本需一致。将准备好的源码合入远端 `main`。
2. 在配置的 ait-web 工作区处理已有改动，切换并同步 `main`。查看两仓库的相关 `AGENTS.md`，确认 GitHub、COS 凭据可用。
3. 明确要发布的 commit；编排只接受已属于 `ait` 的 `origin/main` 历史的源码。未指定 commit 时，新标签使用获取到的远端 `main`；恢复已有编排时继续使用记录中的 commit。

源码版本不匹配时，编排会在创建标签前停止。它从锁定 commit 提取版本文件，执行 ait 自己的 `verify-release-version.mjs`；本机 ait 的 checkout 保持原位。

## 预览与执行

以下 `0.2.0` 只是示例，使用时替换为本次实际版本。

离线预览目录、产物名、COS URL 和官网文件，不读取凭据、不触发发布：

```sh
./scripts/release plan 0.2.0
```

执行完整链路：

```sh
./scripts/release run 0.2.0 --source-commit <完整commit-SHA>
```

也可省略 `--source-commit`，由编排解析并锁定来源。`run` 会创建并推送新版本标签、公开发布 GitHub Release、上传 COS，以及修改本地 ait-web 文件；它是实际执行命令。

查询本地执行记录：

```sh
./scripts/release status 0.2.0
```

## 步骤与完成条件

### 1. 发布 ait

确认仓库与远端、源码版本、官网工作区和 COS 鉴权后，锁定源 commit 并保存状态。若 `v<version>` 不存在，推送该 commit 的标签以触发 `.github/workflows/release.yml`。已有标签必须指向同一个 commit。

等待该发布构建成功。使用 `BUILD-INFO.json` 中的源 commit、标签、版本和工作流地址核对来源，并检查该工作流确实属于 ait 的 release 工作流。Release 必须同时有唯一且非空的 DMG、`SHA256SUMS`、`BUILD-INFO.json`。

ait 的现有工作流默认创建 Draft Release。上述检查通过后，编排将其发布为正式版并核验公开状态。已有正式 Release 直接复核使用。GitHub 若已有更高正式版本，则停止更新旧版本。

### 2. 下载 DMG

从**指定标签**下载以下三个附件到临时目录，逐项核对成功后才保存到本次产物目录：

- `Ait-<version>-macos-arm64.dmg`。
- `SHA256SUMS`。
- `BUILD-INFO.json`。

DMG 和构建信息的 SHA-256 必须与清单一致；大小和可用的 GitHub API digest 也需一致。下载前后复核附件 ID 等信息，避免在附件替换过程中混用不同构建。

### 3. 上传 COS

复用 `scripts/cos_upload.py` 的固定目标、凭据、分块上传和防覆盖逻辑。上传时传入已验证的 DMG SHA-256；同名相同内容可复用，冲突时停止。只有 COS 对象元数据与匿名下载地址均验证成功，才进入官网更新。

### 4. 更新 ait-web

使用刚刚验证成功的 COS URL 和本次版本同步修改：

- `src/lib/site.ts` 的 `macDmgMirror.url` 与 `version`。
- `src/pages/[lang]/download.astro` 的 macOS 主下载按钮，使其使用 `product.macDmgMirror.url`。
- `content/docs/zh/platforms.md`、`content/docs/en/platforms.md` 的 DMG 版本与链接。

Linux 仍使用 GitHub Release 的下载入口。官网已指向更高版本或文件结构无法识别时停止，保留现有内容。

更新后执行 `npm ci`、`npm run check`、`npm run build`、`npm run verify`，并额外核对生成的中英文下载页中主下载按钮的 COS URL、显示版本和两份平台文档。

完成后得到**已验证的本地官网修改**。提交并推送 ait-web 的变更会触发该仓库现有 GitHub Pages 部署，按实际发布任务继续处理，部署后再核对线上下载链接。编排记录中的 `complete` 表示以上四步完成；官网上线结果单独记录。

## 恢复与记录

本次执行记录位于 `artifacts/releases/v<version>/state.json`，可读交付报告为同目录的 `report.json`；DMG 与校验文件也保存在该目录，均已被 Git 忽略。状态记录包含版本、源 commit、工作流地址、Release 地址、附件指纹、SHA-256、COS URL、官网基线 commit 和验证结果。

失败后重新执行同一版本的 `run` 命令。每次会复核已有标签、构建、附件和 COS 内容，并重新校验本地文件；已发布 Release 不重复创建，已有相同 COS 对象不覆盖。工作流失败时停止，按其失败日志修复或重跑对应工作流，成功后再恢复。默认等待构建最多三小时，可用 `--wait-seconds` 调整。

官网更新前记录完整的文件内容及前后校验值，写入中断可以恢复。文件出现编排之外的改动、暂存变更或构建来源发生变化时，保留现状并说明失败位置。若 ait-web 的远端主分支在准备期间前进，先同步本地干净的 `main`，再恢复编排。整个工作区同时只运行一个发布编排。

执行报告可通过 `status` 查看；它显示上次记录的结果。实际执行与恢复始终重新核对外部状态。

GitHub CLI 参考：[发布草稿 Release](https://cli.github.com/manual/gh_release_edit)、[按标签下载附件](https://cli.github.com/manual/gh_release_download)。
