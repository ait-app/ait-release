# Ait 常规 release：GitHub 正式版/Latest 与 COS Beta

入口为 `./scripts/release`，由调用方在 Ait 打开本次工作区并通过 `--ait-directory` 传入绝对路径。用户说“开始 release”或“继续 release”时，常规任务随正式标签自动触发桌面和移动端构建，完成 GitHub 正式 Release/Latest、COS Beta 核验及本版验收证据交付。COS 稳定分发使用独立的 [promote 工作流](stable-promotion.md)。

COS Beta 分发由 ait 的 `cos-upload.yml` 完成：`cos-beta` 作业（Mirror Release to COS and update beta channel）从 Draft Release 下载六个桌面文件与 APK，上传到 COS `v<version>/`，公开验证后只更新 `channels.beta`。稳定标签的 `release.yml` 在 Release 作业成功、`android-apk` 结束后由 `cos-upload` 作业启动它，随后发布运行即结束，不等待上传（[ADR-334](https://github.com/ait-app/ait/blob/main/docs/decisions/clients/adr-334-cos-upload-workflow.md)）。本编排不下载安装包或归档，不上传 COS，也不需要本机 COS 凭据；它用 GitHub 的服务端 digest 核对附件，等待同标签的上传运行结束后再从公网复核 CI 的 COS 结果。

```mermaid
flowchart LR
  A[准备版本并合入 main] --> B[标签触发 release.yml]
  B --> C[构建 / Draft / 启动 cos-upload.yml]
  C --> D[GitHub digest 与构建来源校验]
  D --> E[GitHub 正式 Release / 更新 Latest]
  E --> F[等待上传运行 / 公网复核 COS 六个文件与 channels.beta]
  B --> M[Android 内测提交 / iOS TestFlight 构建启动]
  F --> G[release-complete]
  G --> H[覆盖率实测 / 生产协议验收]
  H --> I[本地证据与 Release Notes 一致性核验]
```

Draft 是构建期间的中间状态，CI 在 Draft 阶段完成 COS Beta。校验成功后自动以 `draft=false`、`prerelease=false`、`latest=true` 完成 GitHub 发布，再复核 COS Beta。GitHub Latest 与 COS latest/stable 独立：常规命令不写 COS 稳定清单、手动下载、官网和服务端工作区。发布阶段没有 Draft ready 暂停。随后执行[验收证据交付](#验收证据交付)。

## 准备发布源码

1. 在 ait 项目新建隔离工作区完成版本准备：按[工作区约定](../AGENTS.md#仓库与目录)动态取得 ait 项目根路径，用 `workspace_create`（`path=projectRootPath`、`isolation=worktree`、`baseBranch=main`、标题 `release <version>`）。记录工作区 ID 为 `AIT_SOURCE_ID`、`workspaceDirectory` 为 `AIT_DIR`。在本次新建且干净的独立分支执行 `git -C "$AIT_DIR" fetch origin main` 和 `git -C "$AIT_DIR" merge --ff-only origin/main`，确认 HEAD 与远端相同。在此工作区完成版本改动、检查与 PR。以 GitHub Latest 的 BUILD-INFO 实际源码为比较基线；同版本重建可能保留原标签，不能只比较标签。
2. 版本号固定取上一发布版最后一位数字加一（其余位不变：`0.3.6` → `0.3.7`，`0.3.9` → `0.3.10`），不升级中间位或主版本位，不因改动大小改号，不使用 `-beta`、`-rc` 等后缀；上一版以 GitHub Latest 标签为准，并与 COS `channels.beta` 交叉核对，不一致时先处理差异。随后统一 Cargo/npm workspaces、锁文件、本地打包版本和 CHANGELOG。当前编排使用 `X.Y.Z`；GitHub 使用正式 Release，Beta 仅指 COS 更新通道，不给同批文件改名成 `-beta.N`。
3. 每版执行生产身份 Expo prebuild、锁定 CocoaPods 的安装与 `pod install --deployment`，同步并验证已提交的 iOS 元数据和本地 Pod 锁。正式标签自动触发移动端构建，无需额外发起移动端工作流。
4. 按 ait 发布指南完成版本、发布脚本、desktop main build、类型和适用检查，在该工作区分支提交并推送、开版本 PR（标题 `chore: prepare release <version>`，描述写入验证证据），CI 全绿后合入 main，以 merge commit 作为 `run --source-commit`；版本 PR 合并后才打标签。记录 PR 与合并提交的验证；必要时用树/文件指纹说明版本或文档改动的等价关系。

编排复验 Cargo/npm、原生版本和本地 Pod checksum，要求源码已属于 origin/main 历史，通过后才推送标签。常规 `plan` 和 `run` 仅传入 ait 工作区。发布后的协议验收另用 ait-server 隔离工作区核对源码，官网和服务端部署由稳定推广检查。

## 预览、运行和状态

```sh
# SOURCE_COMMIT 取版本 PR 合入 main 后的完整 SHA
./scripts/release plan 0.2.2 --ait-directory "$AIT_DIR"
./scripts/release run 0.2.2 --ait-directory "$AIT_DIR" \
  --source-workspace-id "$AIT_SOURCE_ID" --source-commit "$SOURCE_COMMIT"
./scripts/release status 0.2.2
```

版本号仅为示例。`plan` 离线预览，`run` 执行常规流程，两者都要求传入本版 ait 工作区绝对路径。脚本拒绝相对路径和字面量 `~/`。`run` 还校验隔离 worktree 根目录、origin、干净工作树和源提交祖先关系。`status` 只读本仓库记录，工作区已归档时仍可查询。`run` 和 `promote` 的 `--source-workspace-id` 仅作溯源，路径、分支和 HEAD 由脚本自己读取。更换工作区时显式传入新 ID。

旧命令中的 `--required-assets` 仍被接受但不再有作用（已无产物下载）。GitHub finalize 已合入 run，旧独立 `finalize` 命令、`--workflow github`、`--continue` 和三文件 `--installers-only` 已移除。

## 构建、校验与分发

1. 每次推送常规正式标签都会触发 ait 的 `release.yml`。`android-play` 构建 Android 并提交至 Google Play 内部测试，`ios-testflight` 启动 Xcode Cloud 构建以便 TestFlight 内测。两项允许失败，分别核对实际结果。只有启动记录时不要宣称 iOS 已完成分发。保留现有工作流条件，同版本指定源码重建时 `ios-testflight` 会跳过。Linux、macOS、Windows、Web 镜像及 Release 汇总通过；macOS 必须签名、公证，成品门禁通过。编排等待整个工作流结束，包括 `android-apk` 与只负责启动上传的 `cos-upload`；这两个作业失败不会让工作流失败。GitHub 正式版发布后，编排按运行名 `Upload v<version> to COS` 查找并等待 `cos-upload.yml` 的运行结束，把其中 `cos-beta` 作业的结论记录在 `ci_cos_beta`；上传运行失败即停止。旧标签的 `cos-beta` 仍在 release.yml 内时不需要单独的上传运行。
2. 核对 BUILD-INFO 的源码、标签、版本和成功工作流。只读取 `SHA256SUMS`、`BUILD-INFO.json`、`latest-mac.yml` 三个元数据文件，大小与 GitHub API digest 一致后保存在产物目录。
3. 要求 DMG、ZIP、两份 blockmap、两个 daemon 与三个元数据都有 GitHub 服务端 SHA-256 digest；SHA256SUMS 列出的每个附件（含 Windows、Linux 安装包和 APK）的 digest 必须与其中记录一致。核对前后比对附件 ID、大小、digest、更新时间，来源变化即停止。不下载任何安装包或归档。
4. GitHub Draft 自动公开为正式 Release 并更新 Latest；旧 Prerelease 记录取消预发布标记，已是正式 Latest 时幂等复用。通过 GitHub API 确认 draft=false、prerelease=false、Latest 指向本版，并复核附件未变；已有更新的 GitHub Latest 时停止，防止回退。发布说明同步真实的公开状态，测试/兼容性限制如实保留。
5. 从公网复核 CI 上传的 COS `v<version>/` 六个文件：匿名 HEAD 200，`Content-Length` 等于 GitHub 附件大小，`x-cos-meta-sha256` 等于 SHA256SUMS 记录，单段 Range 返回 206 与正确 Content-Range。
6. 读取公开 `latest-macos.json`：`channels.beta` 必须指向本版，且 `version`、`path`、`sha512`、`releaseDate`、`files` 与由本版 latest-mac.yml 推出的通道一致（路径为 `files/v<version>/<filename>`）。若 beta 已被更新的版本接替，记为 `superseded`，本版文件仍需通过第 5 步。
   若 SHA256SUMS 列有 Google 签名的 `Ait-<version>-android.apk`，同样经 `https://download.aitapp.cn` 复核其公开对象。无 APK 记为 `absent`，复核失败记为 `failed`，均不阻止 `release-complete`。
7. GitHub 正式 Release/Latest、COS 文件和 Beta 清单均验证成功后记录 `release-complete`，结束 `run` 的发布阶段。下文的证据交付仍由常规任务负责。该完成条件不包含 COS 稳定清单、官网部署或服务端稳定入口验证。GitHub/AUR 等既有异步自动化单独跟进，不纳入 COS 稳定推广。

GitHub 与 COS 是独立服务，失败时可能已有部分结果公开。COS 复核失败时，错误信息给出上传运行的结论、地址及重跑命令 `gh run rerun <upload-run-id> --repo ait-app/ait`；修复原因（例如 ait 仓库的 `COS_SECRET_ID`/`COS_SECRET_KEY`）后重跑该上传运行，或用 `gh workflow run cos-upload.yml --repo ait-app/ait --ref main -f tag=v<version>` 重新启动一次，再重跑同版本 run，编排会等待新的运行结束再复核。已上传且内容一致的对象会被复用；重跑不移动标签，不覆盖不同内容。任何情况下都不要为同一标签重新触发 release.yml（会重建桌面、再次提交移动端并覆盖 Release 附件）；上传运行无法修复时，由维护者按 [手工兜底](macos-updates.md#清单来源与发布顺序) 下载本版文件，用 `./scripts/cos upload --version-directory` 与 `publish-macos --channel beta` 补齐，再重跑同版本 run。

## 验收证据交付

每次常规发布由发布 Agent 在 `run` 返回后完成实测和交付。发布与证据分别报告。`release-complete` 表明 GitHub 和 COS Beta 已验证，证据就绪以 `check-evidence` 返回 `evidence-verified` 为准。此阶段不写 COS、不更新下载入口、不调用 `promote`。

1. 用 `./scripts/release status <version>` 读取 `source_commit`，核对本版 ait 工作区 HEAD 与它相同。以该 SHA 为准，同版重建时尤其不能仅凭标签。先在发布仓库取得本版 `artifacts/releases/v<version>/` 的绝对路径，实测时将输出写到该目录。
2. 按[证据采集（实测）做法](stable-promotion.md#证据采集实测做法)实测 Rust 口径 A/B 和适用的 TypeScript 定向覆盖率。对照本版客户端和服务端声明完成生产协议验收。服务端按[工作区约定](../AGENTS.md#仓库与目录)在 Ait 中创建或复用本次专用的 `release <version> ait-server` 工作区，fetch 后按 `origin/master` 对应的 SHA 检出，记录该提交。区分实际测试、静态核对和无法验证的生产能力。
3. 保存原始日志和至少 2048 字节的 `coverage-evidence.md`，写明源码完整 SHA、tree、范围、方法、结果和限制。只在本版公开 Release Notes 正文中新增或更新「覆盖率实测」与「生产协议验收」，包含所测 SHA。保留原有发布说明，重试不重复追加，不上传本机路径、原始日志或凭据。核对公开状态、Latest、附件及发布时间未变。
4. 在发布仓库运行 `./scripts/release check-evidence <version>`。该命令读取本版发布记录、公开 Release Notes 和本地证据，复用推广时的[同一校验](stable-promotion.md#证据与-preflight-校验)，不写状态或触发推广。校验验证文件与版本的对应关系，测试结果和限制仍要如实报告。
5. 证据未完成时，记录已发布的版本、源码 SHA、缺失项和恢复位置。只恢复该版本的证据步骤，保留发布结果，不重新打标签或构建。推广时若发现遗漏，当前推广 Agent 会在[目标工作区自动补齐](stable-promotion.md#自动补齐验收证据)。

## 工作区定时计划

以下时间均为东京时间（`Asia/Tokyo`）。计划名链接到 Ait 提示词原文。Ait 运行时使用计划内保存的 `prompt`，修改本地副本不会改变定时任务。变更计划后，用 `schedule_get` 回读当前工作区的计划，将 `prompt` 原样写入对应文件并逐字核对。同步时保留用户填写的 `PROMOTE_VERSION`，仓库副本不构成推广授权。

| 计划 | 时间 | 版本与范围 |
| --- | --- | --- |
| [Ait release](../prompts/ait-release.md) | 每天 01:00 | 核对 GitHub Latest 与 COS Beta 后递增末位版本号，正式标签自动触发移动端构建。GitHub 正式版/Latest 与 COS Beta 发布后，实测并交付本版验收证据。 |
| [ait promote](../prompts/ait-promote.md) | 每周二、四、六 18:00 | 仅处理用户填写的 `PROMOTE_VERSION`。未填有效版本或当前稳定版本大于等于目标时成功跳过。需要推广时复用本版证据，缺失则在目标工作区[自动补齐并复核](stable-promotion.md#自动补齐验收证据)，通过后继续推广。由当前 Agent 处理，不创建子 Agent 或顾问。 |

两条计划按[工作区约定](../AGENTS.md#仓库与目录)动态查找项目、创建或复用本次工作区并传入绝对路径。常规任务把同一 ait 工作区交给版本 PR Agent 和发布命令。推广任务按[推广工作区步骤](stable-promotion.md#工作区)准备三个目录。重试、恢复与顾问交接沿用本次参数，不在提示词保存固定路径或项目 ID。

### MiniMax Code 0.8.8 的 M4 参数

- 两条计划的主任务配置为 `provider=minimax-code`、`model=minimax/MiniMax-M4`、`thinkingOptionId=xhigh`。
- `Ait release` 提示词里的版本 PR Agent 使用 `agent_create`，传 `provider=minimax-code/minimax/MiniMax-M4` 和 `settings.thinkingOptionId=xhigh`。

升级 MiniMax Code 后，用 `provider_model_list(provider="minimax-code")` 查询 M4。主任务的模型名取 `id`，创建 PR Agent 时使用完整的 `providerModel`，推理档位取 `thinkingOptions` 中对应的 `id`。修改后回读两条计划，分别检查 `target.config` 和 `prompt`。

### 常规发布的故障处理

常规 `Ait release` 遇到外部 API/网络瞬时失败（GitHub 429/5xx、超时、非 JSON）、provider 瞬时 RPC 报错、`cos-upload.yml` 跨海上传超时或偶发 CI 抖动时，先在有界次数内自行重试/常规恢复（同版本 `run` 恢复、`gh run rerun` 重跑上传或失败作业，必要时按兜底补齐 COS 对象）；仅在确定性错误（版本核对不一致、标签/附件冲突、校验失败、4xx 权限/凭据问题）、仓库本身的代码/构建/测试/编排脚本问题，或瞬时故障耗尽重试后仍无法恢复时，才交给顾问模型 agy（antigravity）的 Gemini 4 Neon（`gemini-4-neon`，极高推理）处理并继续同一版本；不换版本、不为同一标签重建 release.yml。

## 恢复与重建

状态和元数据位于 `artifacts/releases/v<version>/`，已被 Git 忽略。`state.json` 的 `source_workspace` 记录本次校验读取的 ait 工作区（`path`、`branch`、`head` 与可选 `id`）；版本闸门仍按锁定的 source commit 取文件，不读该工作树。状态分别记录 `github_finalization`、`ci_cos_beta`、`beta_delivery` 与 `promotion`，报告提供统一的 `resume_command` 和独立 `promote_command`。报告命令会引用已记录的绝对路径，缺少路径时用必填 shell 变量占位。恢复前用 `workspace_list` 核对目录仍属于本次工作区，必要时替换为新工作区路径。旧 Draft/Prerelease/github-finalized/beta-complete 记录重跑 run 后完成 GitHub 正式版/Latest 并复核 COS Beta；旧 finalize_command 会移除，历史继续授权不触发 COS 稳定推广。

旧记录的附件指纹若含 Linux DEB，只比较新旧记录共有的附件；旧版本目录中已下载的安装包不再使用，可自行清理。

同版本从新 main 重建仍需明确要求：归档旧状态/产物，记录原标签与新源码，再手动触发 release.yml 的 tag/source_commit，保持标签不可变。构建后恢复：

```sh
./scripts/release run 0.2.2 --ait-directory "$AIT_DIR" --source-commit "$REBUILD_SHA" --resume-rebuild
```

仅接受来源匹配的手动 Release 构建；已安装同版本的用户需手动重装。

## COS 稳定分发的边界

- 仅在用户明确要求 COS latest/stable、稳定下载入口或官网/服务端入口上线时执行 `release promote <version>`，见 [COS 稳定版推广](stable-promotion.md)。通用 release/finalize 和 GitHub Latest 更新均不进入 promote。
- 常规 release 负责当前源码覆盖率与生产协议兼容验收，推广复核交付物并自动补齐遗漏。测试数量和覆盖率分别报告，历史指标不当作当前结果。GitHub Release Notes 分别说明 GitHub 发布、COS Beta、COS 稳定入口和待验收事项。
- release.yml 构建时会推送 Web client 镜像，其存在不代表 ait-server 已部署。服务端独立版本与生产部署按其自己的流程管理。
- COS Beta 的常规修复是重跑该标签的 COS 上传运行，或重新启动 `cos-upload.yml`；[本地通道命令](macos-updates.md#仅更新-beta-通道)仅作手工兜底，不改变 GitHub 状态，不能代替 GitHub finalize。
