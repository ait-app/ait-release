# Ait 发布工作区

本仓库管理 Ait 的跨仓库 release。开始发布、准备版本、上传国内镜像或更新下载链接时，先读本文件；COS 首次配置与命令见 [docs/cos.md](docs/cos.md)。

开始、继续或 finalize release 时，读取 [Ait 发布编排](docs/ait-release.md)，按下文[仓库与目录](#仓库与目录)准备工作区，执行 `./scripts/release plan|run <version> --ait-directory "$AIT_DIR"`，用 `./scripts/release status <version>` 查状态。COS 六个版本文件、APK 与 `channels.beta` 由 ait 的 `cos-upload.yml`（`cos-beta` 作业）在构建后直接分发；稳定标签的 `release.yml` 只在最后用 `cos-upload` 作业启动它，不等待其结束。常规 `run` 自动完成源码校验 → 等待 release.yml 结束 → 用 GitHub digest 核对附件 → GitHub 正式 Release 并设为 Latest（`draft=false`、`prerelease=false`）→ 等待同标签的 COS 上传运行结束 → 从公网复核 CI 的 COS 文件与 `channels.beta`，记录 `release-complete`。随后由常规发布任务在本版源码上完成[验收证据交付](docs/ait-release.md#验收证据交付)，执行 `./scripts/release check-evidence <version>`，单独报告校验结果。`run` 不下载安装包或归档、不上传 COS、不需要本机 COS 凭据，只读取 `SHA256SUMS`、`BUILD-INFO.json`、`latest-mac.yml`。Draft ready 不暂停；COS 的顶层稳定版本、手动下载、`channels.latest` 与服务端 stable 别名保持原值。GitHub 正式版/Latest 与 COS 稳定通道是两个独立发布范围。COS 复核失败时按报错重跑该上传运行，或用 `gh workflow run cos-upload.yml --repo ait-app/ait --ref main -f tag=<version>` 重新启动，再重跑同版本 `run`；不要为同一标签重新触发 `release.yml`。

GitHub finalize 已合入 `run`，不再提供独立 finalize 命令。旧 Draft、Prerelease 或 github-finalized 记录均用同版本 `run` 恢复，自动完成正式 Release/Latest；不会进入 COS 稳定推广。

仅在用户明确要求 **COS 稳定通道/下载入口上线** 时，读取 [COS 稳定版推广](docs/stable-promotion.md)，先运行 `./scripts/release check-stable <version>`。若当前 COS 稳定版本大于或等于目标，记录 `skipped` 并成功退出，不创建工作区或执行推广。仅当稳定版本较低时，用 `./scripts/release prepare-evidence <version> --dry-run` 检查本版证据。常规 release 负责首交。若缺失，由当前推广 Agent 在本次任务内[自动补齐](docs/stable-promotion.md#自动补齐验收证据)。缺本地报告时在目标 ait 工作区检出本版 `source_commit`，用 `prepare-evidence <version> --ait-directory "$AIT_DIR"` 实测 Rust，完成适用的 TypeScript 定向覆盖率和生产协议验收，将报告和原始产物同步回发布仓库。仅缺公开说明时复用已核验的本地报告。只可按实测结果补齐本版 Release Notes 正文，保留发布状态、Latest 与附件。

`check-evidence` 确认本地报告、公开说明两节和所测源码一致后，按下表传入三个工作区的绝对路径，执行 `./scripts/release promote`。它在稳定写入前再次[核验证据](docs/stable-promotion.md#证据与-preflight-校验)，复核 CI 已镜像的同批 COS 对象（不下载、不上传安装包），负责 COS 稳定清单与手动下载入口、官网 PR/Pages 部署和服务端生产入口验证。旧 `--continue` 已移除，历史继续授权不构成 COS 稳定推广授权。官网和服务端分别记录线上验证结果，仅验证成功后报告上线。交付前可按 [promote 后独立复核](docs/stable-promotion.md#promote-后独立复核可选审计) 再确认一次线上入口。

## 仓库与目录

外部项目由调用方在运行脚本的主机上通过 Ait 开隔离工作区。脚本每次只接收本次工作区的绝对路径，无本机路径配置、相邻目录推断或历史路径回退。仅本发布仓库的工具、凭据和产物从脚本所在仓库定位。

| 项目 | 路径参数 | origin | 工作区用途 |
| --- | --- | --- | --- |
| ait-realease | 当前发布工作区 | `git@github.com:ait-app/ait-realease.git` | 编排与本地状态 |
| ait | `--ait-directory "$AIT_DIR"` | `git@github.com:ait-app/ait.git` | `release <version>`，版本 PR、发布与本版证据 |
| ait-web | `--ait-web-directory "$AIT_WEB_DIR"` | `git@github.com:ait-app/ait-web.git` | `promote <version> ait-web`，官网 PR 与部署 |
| ait-server | `--ait-server-directory "$AIT_SERVER_DIR"` | `https://cnb.cool/ait-app/ait-server` | `promote <version> ait-server` 或独立 CNB 任务 |

1. 用 `workspace_list` 按项目和上表远端定位 `projectRootPath`。对每个涉及的外部项目执行 `workspace_create`，传动态取得的 `path=projectRootPath`、`isolation=worktree`、`mode=branch-off`、`baseBranch=<远端默认分支>`、本次标题和唯一 `idempotencyKey`。重试先核对已有工作区并复用同一键。不要写死项目 ID、目录、工作区 ID 或用当前发布仓库作为来源。
2. 记录返回的工作区 ID，按 ID 从 Ait 读取 `workspaceDirectory`，把它作为表中变量的值并加引号传参。`projectRootPath` 只用于定位项目。核对工作区所属项目、origin、Git 根目录和状态，改动前读取目标仓库及子目录的 `AGENTS.md`。脚本能校验路径、Git worktree 和远端，工作区的 Ait 身份由调用方核对。
3. 新建工作区后即时获取远端提交。ait 版本准备基于最新 `origin/main`，合入后以锁定源码 SHA 发布和实测。官网和服务端按[推广工作区步骤](docs/stable-promotion.md#工作区)检出与 `origin/main`、`origin/master` 相同的 commit，可使用独立分支或 detached HEAD。不要占用或切换主 checkout 的分支。
4. 常规 `plan`、`run` 只传 ait。常规发布的协议验收另用 Ait 的 ait-server 隔离工作区读取服务端源码。稳定 `plan --workflow stable`、`promote` 传三个工作区。CNB 仅传 ait-server。`status`、`check-stable`、`check-evidence`、`prepare-evidence --dry-run`、凭据配置和 COS 工具不需要项目路径。恢复同一任务时用 Ait 核对本次工作区和提交，重新显式传参，保留已记录的提交和改动。工作区已归档时，在 Ait 重建对应工作区并核对来源。

## 代码修改约定

ait、ait-server、ait-web 三个仓库的任何代码修改，都必须在 Ait 中为对应仓库新建的工作区里完成：按上表用 `workspace_create` 创建本次任务的工作区，再在该工作区内编辑、提交并开 PR。本仓库 ait-realease 例外：发布协调脚本、配置与文档可直接在本 checkout 修改。

禁止隐式地绕开工作区改代码：不要直接改各仓库的主 checkout，不要把仓库克隆或复制到临时文件夹（`mktemp`、`/tmp`、随手新建的目录）后再改，也不要在临时目录里生成补丁再套回仓库。

需要读取外部项目文件或执行 Git 命令时也使用对应的 Ait 工作区。查询 GitHub 发布状态或本地编排状态无需检出源码。确实需要中间产物时，只允许放在不进入任何仓库的临时位置，并在交付时说明路径与清理方式。

## 开始一次 release

每次常规 release 都包含桌面发布、移动端自动构建、GitHub 正式 Release/Latest、COS Beta 和本版验收证据。推送正式标签后，ait 的 `release.yml` 自动构建 Android 并提交 Google Play 内部测试，同时启动 iOS 的 Xcode Cloud / TestFlight 内测构建。沿用现有触发条件，不另行重复触发。分别核对并报告两端实际结果，启动构建不代表已经分发。COS 稳定推广另含官网和服务端下载入口。

1. 明确本次组件、版本和发布范围。ait 与 ait-server 版本独立。ait 发布版本固定取上一发布版最后一位数字加一（其余位不变：`0.3.6` → `0.3.7`，`0.3.9` → `0.3.10`），不因改动大小升级中间位或主版本位，不使用 `-beta`、`-rc` 等后缀；上一版以 GitHub Latest 标签为准，并用 COS `channels.beta` 交叉核对。版本准备在 ait 项目新建的隔离工作区完成，不改本地 ait 主 checkout（Ait 中标注“主工作区 - 不要跑任务”的目录）：按上表创建 `release <version>` 工作区，按 [发布编排的源码准备](docs/ait-release.md#准备发布源码) 同步已提交的 iOS 原生元数据和本地 Pod 锁文件，开版本 PR 合入 main 并以 merge commit 作为源 commit，校验通过后再打标签。
2. 常规 release 在 ait 实测本版源码，在 ait-server 核对协议。稳定推广需要三个项目的工作区。对涉及的每个仓库检查 `git status --short --branch` 和 `git remote -v`，核对上表目录与远端。保留已有未提交改动，获取远端状态后确定源 commit；ait 的版本改动只在隔离工作区进行，本地主 checkout 的未提交改动不进入发布。默认分支从远端确认；当前 ait、ait-web 为 `main`，ait-server 为 `master`。
3. 读取组件自己的发布入口，以该仓库当前流程和验证要求执行：
   - ait：`.github/workflows/release.yml`、`scripts/release-version.mjs`、`scripts/verify-release-version.mjs`；历史报告在 `docs/reports/releases/`。分别核对桌面和移动端作业，记录 Android 内测提交和 iOS 构建启动状态。
   - ait-server：`docs/release.md`、`.cnb.yml`；部署另读 `docs/deployment.md`。CNB 标签流水线负责创建 Release 和附件，按文档要求执行。
   - ait-web：`README.md` 与 `package.json` 中的检查、构建、验证命令。
4. ait 工作流在 Draft 阶段完成 COS 上传与 beta 清单；编排先以 GitHub digest 验证产物和来源，再公开 GitHub 正式 Release 并更新 Latest，最后复核 COS 文件与 beta 清单。稳定推广时复核同批 COS 对象后更新稳定清单、两个下载入口并完成线上验证；有源码改动时分别提交并合入默认分支。
5. 常规 release 交付版本、源码、移动端作业结果、GitHub 正式版/Latest、COS Beta 地址和摘要、本地证据文件和 Release Notes 核验结果，标明 COS 稳定清单及下载入口保持原值；稳定推广交付时列出各组件版本、源 commit、Release/流水线地址、COS 稳定清单 URL 与 sha256 及大小、DMG 与两个独立 daemon 归档的 COS URL 与 SHA-256，以及两个下载入口的验证结果与限制/未验证项，并把结果追加到工作区记事本。ait-server 入口必须列出源码提交或 PR 合入状态、包含更新的镜像发布状态、生产部署与线上验证状态；官网部署单独报告。仅在对应线上验证成功后标记该入口已上线。

两条[工作区定时计划](docs/ait-release.md#工作区定时计划)使用 MiniMax Code 的 M4。维护计划时，同时核对主任务配置和 `Ait release` 提示词中创建版本 PR Agent 的参数。

以下顾问规则仅适用于常规 `Ait release`。对外部 API/网络瞬时失败（GitHub 429/5xx、超时、非 JSON）、provider 瞬时 RPC 错误、`cos-upload.yml` 跨海上传超时和明显的单次偶发 CI 抖动，先按编排脚本与定时任务约定的有界重试/常规恢复处理（例如重跑同版本 `run`、重跑失败的 `cos-upload.yml` 或失败 CI 作业）；仅在出现**确定性错误**（版本/状态冲突、digest/签名/校验失败、4xx 鉴权或策略错误）、**仓库本身的代码/构建/测试/编排缺陷**，或瞬时故障耗尽重试上限仍未恢复时，才交给顾问模型 agy（antigravity）的 Gemini 4 Neon（`gemini-4-neon`，极高推理）处理并继续同一版本，不换版本、不为同一标签重建 `release.yml`；仍无法解决时记录状态与阻塞点后停止。

## 平台访问

- GitHub：使用现有 `gh` 登录，先运行 `gh auth status`。跨仓库命令显式传 `--repo ait-app/ait` 或 `--repo ait-app/ait-web`，例如 `gh release view <tag> --repo ait-app/ait`。
- 腾讯 CNB：在本次 ait-server 隔离工作区使用 `cnb`。本仓库的 CNB 入口会加载可选的 `.env.cnb`。先执行 `./scripts/cnb-api --ait-server-directory "$AIT_SERVER_DIR" check` 实际验证 Release 读取。登录状态用 `cnb status`，未登录由用户在该目录终端执行 `cnb login`。出现缺少 `repo-release:r` 的 403 时按 [CNB 授权说明](docs/cnb.md) 配置 API 令牌。命令显式传 `--repo ait-app/ait-server`，具体参数先看 `cnb <module> <tool> --help`。
- 腾讯云 COS：常规 beta 上传由 ait 仓库 Actions 的 `COS_SECRET_ID`/`COS_SECRET_KEY` 完成。本仓库 `./scripts/cos` 用于稳定清单（promote）和手工兜底；目标唯一配置是 `config/cos.json`。凭据使用 COS 环境变量或本仓库 `.env.cos`。先 `./scripts/cos check`，再写入。
- 凭据通过本机交互命令配置；日志和交付材料只记录配置状态、错误码与请求 ID。`.env.cos`、token 和签名 URL 中的认证参数留在本地。

## 下载入口

更新国内 macOS DMG 入口时，核对以下位置的版本、文件名与 URL；下列文件路径相对于传入的各项目工作区：

- ait-web 的 `src/lib/site.ts`：`product.macDmgMirror.url` 与 `version`。
- ait-web 的 `src/pages/[lang]/download.astro`：macOS 主下载按钮使用 `product.macDmgMirror.url`。
- ait-web 的所有现有语言 `content/docs/<lang>/platforms.md`（目前 zh、en、ja），以及引用当前版本的 `quick-start.md` 与内容来源记录。
- ait-server 的 `web/src/views/LoginView.vue`：动态入口使用 `/v1/downloads/macos` 和 `/v1/downloads/macos/latest`，版本随根 COS JSON 更新；每次验证源码、登录页测试及 bundle 中的两个接口。旧静态入口仍同步 DMG URL 与可见版本。

独立 daemon 归档 `Ait-<version>-daemon-linux-x64.tar.gz`、`Ait-<version>-daemon-macos-arm64.tar.gz` 与 DMG 由 ait 工作流同批上传 COS。稳定推广时同步 ait-web 的所有 `content/docs/<lang>/daemon.md`：表格中的 GitHub 与 COS 链接、`VERSION=` 和当前 `v<version>` 标签一起更新，保留历史迁移说明链接；该文档的版本独立于 DMG 入口记录。

在以上仓库搜索本次旧文件名，确认相关入口都已处理。服务端内的 `web/` 是 ait-server 前端，官网项目使用本次 ait-web 工作区。

## COS 上传约定

ait 的 `cos-upload.yml`（`cos-beta` 作业，脚本 `scripts/cos-release.mjs`）将 DMG、ZIP、两份 blockmap 与独立 daemon 上传到 `v<version>/`，文件名与 GitHub Release 一致；保留旧版本目录。所有文件公开下载验证成功后，最后更新桶根目录 `latest-macos.json` 中的 beta 通道；顶层稳定版本、手动 DMG 地址和 latest 通道保持原值。promote 才更新稳定入口。清单由真实 `latest-mac.yml` 生成，保留摘要、大小和日期，将更新资源路径改为 `files/v<version>/<filename>`；详见 [macOS 更新清单](docs/macos-updates.md)。

CI 对版本目录文件同名同大小且 SHA-256 元数据一致时复用已有对象；存在不同内容或缺少校验元数据时停止，保留已有对象。本仓库 `run` 不重复上传，而是逐个复核公开对象的大小、`x-cos-meta-sha256`（与 GitHub digest 及 `SHA256SUMS` 一致）与单段 Range，并核对 `channels.beta` 与本版 `latest-mac.yml` 一致；只在这些复核通过后报告镜像可用。手工兜底时 `./scripts/cos upload <file> --version <version> --version-directory --dry-run` 可离线预览。

稳定版 GitHub Release 附带 `Ait-<version>-android.apk` 时，CI 在更新 beta 清单后把它上传到同一 `v<version>/`；`run` 经 `config/cos.json` 的 `public_base_url`（`https://download.aitapp.cn`）做匿名 HEAD 与单段 Range 复核。COS 默认域名拒绝公开下载 APK/IPA（`DownloadForbidden`），不改名规避。缺少 APK 或 APK 复核失败只记录在 `android_cos`，不影响 GitHub 正式版与 COS beta 完成。所有公开链接（版本目录、清单、官网与服务端入口）使用 `public_base_url`。
