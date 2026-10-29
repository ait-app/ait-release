# Ait 正式版发布编排

入口为本仓库的 `./scripts/release`，各项目目录从根目录 `config.toml` 的 `[workspaces]` 读取。首次使用执行 `cp config.toml.example config.toml` 并编辑路径。顺序固定为：

```mermaid
flowchart LR
  A[ait 标签与构建] --> B[准备 GitHub Draft]
  B --> C[下载并校验 DMG ZIP blockmap 与 daemon 归档]
  C --> P[保持 Draft 暂停等待继续]
  P --> G[用户继续后 finalize GitHub Release]
  G --> D[上传 COS 版本目录并验证公开地址]
  D --> M[最后发布并验证 latest-macos.json]
  M --> E[更新 ait-web 并验证构建]
  E --> F[同步 ait-server 登录页下载入口并验证构建]
```

发布范围以 [AGENTS.md 的范围规则](../AGENTS.md#开始一次-release) 为准；移动端仅在本次有明确要求时另行发布。

此编排对应 ait 的正式桌面版本、官网和服务端登录页的 macOS Apple Silicon 下载入口，以及官网独立 daemon 文档中的 Linux x86_64、macOS Apple Silicon 下载链接。两个仓库的 URL 与可见版本每次一起同步。ait-server 镜像版本与生产部署按自己的流程发布，执行记录分别说明源码验证和部署状态。

## 准备发布源码

1. 确定本次正式版本 `X.Y.Z`，在配置的 ait 工作区完成版本与发布内容准备，遵循该仓库的 `AGENTS.md` 和验证要求。Rust workspace、npm workspaces 和锁文件版本需一致。将准备好的源码合入远端 `main`。
2. 在配置的 ait-web 与 ait-server 工作区处理已有改动，分别切换并同步 `main` 和 `master`。查看三个仓库的相关 `AGENTS.md`、ait-web 的 `README.md` 与 ait-server 的 `web/README.md`，确认 GitHub、Git 远端与 COS 访问可用。服务端下载链接源码同步只读取 Git 远端，不依赖 CNB Release API 权限。
3. 明确要发布的 commit；编排只接受已属于 `ait` 的 `origin/main` 历史的源码。未指定 commit 时，新标签使用获取到的远端 `main`；恢复已有编排时继续使用记录中的 commit。

源码版本不匹配时，编排会在创建标签前停止。它从锁定 commit 提取版本文件，执行 ait 自己的 `verify-release-version.mjs`；本机 ait 的 checkout 保持原位。

## 预览与执行

以下 `0.2.0` 只是示例，使用时替换为本次实际版本。

离线预览三个工作区、产物名、COS URL、两个仓库的目标文件和验证命令，不读取凭据、不触发发布：

```sh
./scripts/release plan 0.2.0
```

准备 Draft 并在附件校验完成后暂停：

```sh
./scripts/release run 0.2.0 --source-commit <完整commit-SHA>
```

也可省略 `--source-commit`，由编排解析并锁定来源。默认 `run` 会创建并推送新版本标签、等待 Draft 构建并下载校验附件，然后记录 `github-draft-ready` 和 `awaiting_confirmation: true`。此时 GitHub Release 保持 Draft，COS、根目录清单和两个下载入口等待继续。重复执行普通 `run` 仍停在此处。

用户明确继续后执行：

```sh
./scripts/release run 0.2.0 --continue
```

继续时重新核对源码、工作流、附件指纹与本地文件，再执行 **finalize GitHub Release**（公开发布并设为 latest），随后上传 COS、覆盖根目录 macOS JSON 清单，以及修改并验证本地 ait-web 和 ait-server 下载入口。继续授权写入状态；后续失败可用同版本普通 `run` 恢复，无需重复确认。通用发布请求执行默认暂停流程；`--continue` 用于已得到继续指令的执行。

查询本地执行记录：

```sh
./scripts/release status 0.2.0
```

已有正式版曾按用户要求同版本重建、原标签保留时，可恢复该批产物的后续链路：

```sh
./scripts/release run 0.2.0 --source-commit <重建的完整commit-SHA> --resume-rebuild --continue
```

此选项要求已有状态明确记录 `rebuild: true`、`tag_commit` 与 `original_source_commit`，两项原提交均必须等于当前远端标签；还需显式指定已合入 main 的重建源码。只接受已公开的 Release，且 BUILD-INFO 对应的手动 release 工作流必须成功、源码一致，附件继续逐项校验；不移动标签，也不触发重建。未传该选项时，标签与源码不一致仍然停止。同版本已安装用户需重新下载安装，不能依靠更高版本更新提示。

## 步骤与完成条件

### 1. 准备 ait Draft

确认三个仓库与远端、源码版本、两个下载入口工作区和 COS 鉴权后，锁定源 commit 并保存状态。服务端入口结构在创建标签前检查；动态入口核对下载路由与版本请求，旧静态入口核对 URL 与版本。已有更高静态版本或无法识别的结构会停止本次编排。若 `v<version>` 不存在，推送该 commit 的标签以触发 `.github/workflows/release.yml`。已有标签必须指向同一个 commit。

等待该发布构建成功。使用 `BUILD-INFO.json` 中的源 commit、标签、版本和工作流地址核对来源，并检查该工作流确实属于 ait 的 release 工作流。Release 必须有唯一且非空的 DMG、ZIP、两份 blockmap、两个独立 daemon 归档、`latest-mac.yml`、`SHA256SUMS` 与 `BUILD-INFO.json`。独立 daemon 归档由包含 ADR-158 的 ait release 工作流生成；更早版本没有这两个附件，不能用本编排补跑。

ait 的现有工作流默认创建 Draft Release。保持草稿状态完成下一步下载校验。GitHub 若已有更高正式版本，则停止更新旧版本。

### 2. 下载并校验安装文件与独立 daemon

从**指定标签**下载以下附件到临时目录，逐项核对成功后才保存到本次产物目录：

- `Ait-<version>-macos-arm64.dmg`、`.zip` 与各自的 `.blockmap`。
- builder 原始 `latest-mac.yml`。
- `Ait-<version>-daemon-linux-x64.tar.gz`、`Ait-<version>-daemon-macos-arm64.tar.gz`。
- `SHA256SUMS`。
- `BUILD-INFO.json`。

安装文件、更新清单、两个 daemon 归档和构建信息的 SHA-256 必须与清单一致；大小和可用的 GitHub API digest 也需一致。下载前后复核附件 ID 等信息，避免在附件替换过程中混用不同构建。

### 暂停与继续：finalize GitHub Release

校验完成后，复核远端仍为 Draft，保存状态和报告后正常退出。`status` 显示 `github-draft-ready`、`github_release.draft: true`、附件摘要和继续命令；此状态表示准备完成，正式发布仍待继续。Draft 附件通过已登录的 GitHub CLI 下载校验，公开下载验证留在正式发布之后。

收到用户继续指令后使用 `--continue`，复核通过才发布 Release 并核验公开状态，然后进入 COS 步骤。附件被替换或校验失败会在 finalize 前停止。

恢复历史已公开的 Release 时保留公开状态；缺少继续授权的记录停在 `github-published` 并显示 `awaiting_confirmation: true`，等待 `--continue` 执行后续链路。报告如实记录已公开状态，既不退回 Draft，也不重新创建 Release。已记录的继续授权在失败恢复时仍然有效。

### 3. 上传 COS

复用 `scripts/cos_upload.py` 的固定目标、凭据、分块上传和防覆盖逻辑。依次将 DMG、ZIP、ZIP blockmap、DMG blockmap 与两个 daemon 归档上传到 `v<version>/`，传入 Release 的已验证 SHA-256。文件名和内容与 GitHub 一致；旧目录保留。对象设为公有读私有写，校验元数据、匿名 HEAD 与单段 Range GET。冲突即停止，后续文件和 JSON 都不发布。

### 4. 最后发布 macOS 清单

全部版本文件公开下载验证成功后，最后更新根目录 `latest-macos.json`。从校验后的 `latest-mac.yml` 读取真实版本、SHA-512、大小和 releaseDate，再次比对文件字节；把 `files[].url` 与兼容 `path` 改成 `files/v<version>/<filename>`。COS 文件实际位于 `v<version>/`，`files/` 只用于服务端路由。

保留 builder 的其他字段以及已有清单的其他通道和自定义字段；已有更高正式版本时停止。只有根目录这一固定 JSON 允许覆盖，安装文件继续禁止覆盖。设置 `Content-Type: application/json`、`Cache-Control: no-cache` 和 `public-read`，上传后核对远端摘要、公开 JSON 内容和头部。清单发布或验证失败时保留可恢复状态，两个下载入口尚不更新。

[macOS 更新清单](macos-updates.md)包含单独恢复命令和四个线上接口检查。服务端接口及客户端 feed 是否已上线分别报告；COS 清单可用不代表服务端已部署。新路径要求 `config/cos.json` 的 `key_prefix` 为空。

### 5. 更新 ait-web

使用刚刚验证成功的 COS URL 和本次版本同步修改：

- `src/lib/site.ts` 的 `macDmgMirror.url` 与 `version`。
- `src/pages/[lang]/download.astro` 的 macOS 主下载按钮，使其使用 `product.macDmgMirror.url`。
- `content/docs/zh/platforms.md`、`content/docs/en/platforms.md` 的 DMG 版本与链接。
- `content/docs/zh/daemon.md`、`content/docs/en/daemon.md` 的独立 daemon 下载表（GitHub 与 COS 链接）、`VERSION=` 与 `v<version>` 标签。两份文档的当前版本必须一致，且不高于本次版本；它与 DMG 入口的旧版本分别核对。

Linux 桌面仍使用 GitHub Release 的下载入口。官网已指向更高版本或文件结构无法识别时停止，保留现有内容。

更新后执行 `npm ci`、`npm run check`、`npm run build`、`npm run verify`，并额外核对生成的中英文下载页中主下载按钮的 COS URL、显示版本、两份平台文档，以及两份独立 daemon 文档中的四个下载链接与版本。

### 6. 同步 ait-server 登录页下载入口

新版 ait-server 的 `login-download` 按钮通过 `apiUrl('/v1/downloads/macos')` 下载，并从公开的 `/v1/downloads/macos/latest` 读取显示版本。发布时保留这一动态入口，核对版本请求、挂载加载和显示绑定；本版版本和 DMG 地址由上一步最后发布的根 COS JSON 提供，无需每版改写 Vue 文件。

旧版登录页仍含静态 DMG URL 与 `<small>` 版本时，同时更新二者；更高版本、URL 与标签不一致或入口缺失/不唯一时停止并保留文件。无法识别的动态结构同样停止。

两种入口都执行锁定依赖安装、变更文件 Prettier、类型检查、现有登录页定向测试和生产构建。额外核对生成的 `LoginView-*.js`：动态入口必须包含下载和版本两个接口，静态入口必须包含本版 COS URL 与显示版本。任何验证失败都保留执行状态，修复后用同一版本 `run` 恢复。

**完成条件：**两个仓库的下载入口与构建产物全部验证通过，编排才记录 `complete`；它表示六步完成并得到**已验证的入口状态**（动态服务端入口可能没有源码改动）。报告中的 `website` 与 `server_download` 分别记录基线 commit、文件清单和验证结果；服务端生产部署由后续流程管理。

### 提交、合入与上线

两个入口验证后，分别检查 diff，搜索各仓库原 DMG 文件名，确认相关入口已处理；有源码改动时按仓库流程提交并合入默认分支。动态服务端入口保持不变时记录已合入的源码 commit，无需创建空提交。

- **ait-web：**推送或合入 `main` 会触发 GitHub Pages 部署。确认部署成功，再验证中英文下载页的主按钮和平台文档的实际线上 URL 与版本。
- **ait-server：**记录下载入口源码提交与 PR 合入结果。本次若包含服务端上线，按该仓库 `docs/release.md` 发布独立版本的前端镜像，再按 `docs/deployment.md` 部署，最后核对线上登录页的链接和可见版本。

交付逐项记录官网部署、服务端源码合入、镜像发布、生产部署和线上入口验证的实际状态与地址。服务端仅合入源码时明确写出“源码已合入，生产镜像尚未发布/部署”；两个入口都完成线上验证后，才报告两个入口均已上线。

## 恢复与记录

本次执行记录位于 `artifacts/releases/v<version>/state.json`，可读交付报告为同目录的 `report.json`；安装文件、原始更新元数据、生成的 JSON 与校验文件也保存在该目录，均已被 Git 忽略。状态记录包含版本、源 commit、工作流地址、Release 地址、附件指纹、各附件 SHA-256（`checksums`）、DMG 与 daemon 的 COS 结果（`cos`、`macos_cos`、`daemon_cos`）和根清单结果（`macos_manifest`）、两个入口的基线 commit、验证结果和服务端模式（`manifest-api` 或 `static-cos`）。旧记录若缺少服务端入口验证，即使原状态为 `complete`，`status` 也显示 `download-links-pending`；运行同版本 `run` 补齐验证。

由旧根目录布局产生的记录不会自动迁移；仅当旧记录停在 prepared、没有上传或入口修改时，可备份该记录后从同一已存在的标签重新开始。已有公开文件或下载入口改动时先核对记录与远端内容。

失败后重新执行同一版本的 `run` 命令。尚未得到继续授权时，恢复仍停在 Draft 校验完成的位置；已用 `--continue` 授权后，恢复会继续后续链路。每次会复核已有标签、构建、附件和 COS 内容，并重新校验本地文件；已发布 Release 不重复创建，已有相同 COS 对象不覆盖。工作流失败时停止，按其失败日志修复或重跑对应工作流，成功后再恢复。默认等待构建最多三小时，可用 `--wait-seconds` 调整。

本地产物完整且重新计算的 SHA-256、大小、构建来源均匹配当前 Release 时，复用本地文件；复用前后同样核对远端附件指纹。文件缺失或校验失败时重新下载；远端附件被替换时保留原记录并停止，不能把旧缓存当作新构建。

两个入口更新前记录完整的文件内容及前后校验值，写入中断可以恢复。文件出现编排之外的改动、暂存变更或构建来源发生变化时，保留现状并说明失败位置。若对应远端默认分支在准备期间前进，先同步本地干净的 ait-web `main` 或 ait-server `master`，再恢复编排。整个工作区同时只运行一个发布编排。

执行报告可通过 `status` 查看；它显示上次记录的结果。实际执行与恢复始终重新核对外部状态。

GitHub CLI 参考：[发布草稿 Release](https://cli.github.com/manual/gh_release_edit)、[按标签下载附件](https://cli.github.com/manual/gh_release_download)。
