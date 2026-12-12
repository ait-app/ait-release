# Ait 发布工作区

本仓库管理 Ait 的跨仓库 release。开始发布、准备版本、上传国内镜像或更新下载链接时，先读本文件；COS 首次配置与命令见 [docs/cos.md](docs/cos.md)。

开始、继续或 finalize release 时，读取 [Ait 发布编排](docs/ait-release.md)，执行 `./scripts/release plan|run|status <version>`。COS 六个版本文件、APK 与 `channels.beta` 由 ait 的 `cos-upload.yml`（`cos-beta` 作业）在构建后直接分发；稳定标签的 `release.yml` 只在最后用 `cos-upload` 作业启动它，不等待其结束。常规 `run` 自动完成源码校验 → 等待 release.yml 结束 → 用 GitHub digest 核对附件 → GitHub 正式 Release 并设为 Latest（`draft=false`、`prerelease=false`）→ 等待同标签的 COS 上传运行结束 → 从公网复核 CI 的 COS 文件与 `channels.beta`，完成后停止。`run` 不下载安装包或归档、不上传 COS、不需要本机 COS 凭据，只读取 `SHA256SUMS`、`BUILD-INFO.json`、`latest-mac.yml`。Draft ready 不暂停；COS 的顶层稳定版本、手动下载、`channels.latest` 与服务端 stable 别名保持原值。GitHub 正式版/Latest 与 COS 稳定通道是两个独立发布范围。COS 复核失败时按报错重跑该上传运行，或用 `gh workflow run cos-upload.yml --repo ait-app/ait --ref main -f tag=<version>` 重新启动，再重跑同版本 `run`；不要为同一标签重新触发 `release.yml`。

GitHub finalize 已合入 `run`，不再提供独立 finalize 命令。旧 Draft、Prerelease 或 github-finalized 记录均用同版本 `run` 恢复，自动完成正式 Release/Latest；不会进入 COS 稳定推广。

仅在用户明确要求 **COS 稳定通道/下载入口上线** 时，读取 [COS 稳定版推广](docs/stable-promotion.md)，执行独立入口 `./scripts/release promote <version>`。它复核 CI 已镜像的同批 COS 对象（不下载、不上传安装包），负责 COS 稳定清单与手动下载入口、官网 PR/Pages 部署和服务端生产入口验证，不更改 GitHub Release/Latest。旧 `--continue` 已移除，历史继续授权不构成 COS 稳定推广授权。官网和服务端分别记录线上验证结果，仅验证成功后报告上线。promote 在任何稳定写入之前用 `scripts/promotion_evidence.py` 校验本版证据：已公开 Release Notes 含「覆盖率实测」与「生产协议验收」两节并写明所测源码 commit，且 `artifacts/releases/v<version>/coverage-evidence.md` 存在；缺一即停止，见 [证据与 preflight 校验](docs/stable-promotion.md#证据与-preflight-校验)。证据的实测做法（Rust 口径 A/B、TypeScript 定向、生产协议验收、只改 Release Notes 正文）见 [证据采集（实测）做法](docs/stable-promotion.md#证据采集实测做法)；交付前可按 [promote 后独立复核](docs/stable-promotion.md#promote-后独立复核可选审计) 再确认一次线上入口。

## 仓库与目录

各项目工作区以本仓库根目录的 `config.toml` 为准。首次使用复制 [config.toml.example](config.toml.example) 为 `config.toml`，修改 `[workspaces]` 下的路径；支持绝对路径和 `~/`，相对路径以配置文件所在目录为基准。开始跨仓库操作前先读取该配置。

| 项目 | 工作目录 | 远端 | 用途 |
| --- | --- | --- | --- |
| ait-realease | `.` | `git@github.com:ait-app/ait-realease.git` | 发布协调、COS 工具与配置 |
| ait | `workspaces.ait` | `git@github.com:ait-app/ait.git` | 客户端、daemon、版本及 GitHub Release |
| ait-server | `workspaces.ait-server` | `https://cnb.cool/ait-app/ait-server` | 服务端、CNB Release、镜像及部署清单 |
| ait-web | `workspaces.ait-web` | `git@github.com:ait-app/ait-web.git` | `ait-app.com` 官网、文档、下载链接 |

解析配置后，进入对应目录或用 `git -C <目录>` 执行仓库操作。改动前读取目标仓库及目标子目录的 `AGENTS.md`。本发布工具的配置、凭据和产物目录均相对本仓库根目录定位；`config.toml` 为本机配置，已被 Git 忽略。

`workspaces.ait-server` 指向一个 Ait 管理的 ait-server 工作区，该目录必须处于已同步的 `master` 分支（`HEAD == origin/master`），否则 promote 会在写 COS 稳定清单之前停止。优先用 Ait 的 ait-server「主仓库」工作区（主 checkout）；主 checkout 被其他分支占用时，用 `workspace_create`（`isolation=worktree`、`mode=checkout-branch`、`branch=master`、`path=<ait-server 主 checkout>`）新建一个检出 `master` 的 Ait 工作区并把 `config.toml` 指向它，**不要切换或覆盖别人正在使用的 checkout**。git 不允许两个 worktree 同时检出 `master`，只有在 `master` 未被任何工作区检出时才能新建；不要改用未检出 `master` 的 Ait worktree。不要使用 `artifacts/workspaces/ait-server-*` 这类 artifacts 路径：它们会被清理，也不是 Ait 管理的发布工作区。发布与推广的执行、覆盖率实测和生产协议验收证据都在本次版本对应的 Ait 工作区（ait 项目「release <version>」）中完成，`workspaces.ait` 指向它。

## 代码修改约定

ait、ait-server、ait-web 三个仓库的任何代码修改，都必须在 Ait 中为对应仓库新建的工作区里完成：用 `workspace_create`（`isolation=worktree`、`baseBranch=<该仓库默认分支>`、标题写明本次改动）创建工作区，再在该工作区内编辑、提交并开 PR。本仓库 ait-realease 例外：发布协调脚本、配置与文档可直接在本 checkout 修改。

禁止隐式地绕开工作区改代码：不要直接改各仓库的主 checkout，不要把仓库克隆或复制到临时文件夹（`mktemp`、`/tmp`、随手新建的目录）后再改，也不要在临时目录里生成补丁再套回仓库。

只读操作不需要工作区：读取文件、搜索代码、`git status`/`git remote -v`、查看远端与发布状态可以直接在配置的目录执行。确实需要中间产物时，只允许放在不进入任何仓库的临时位置，并在交付时说明路径与清理方式。

## 开始一次 release

常规发布范围为 ait 桌面、GitHub 正式 Release/Latest 和 COS beta。COS 稳定版推广另包含 ait-web 和 ait-server 下载入口。只有用户对本次发布明确要求 iOS 或 Android 时，才执行对应移动端构建与提交；通用 release 请求和历史移动端发布安排不构成授权。

1. 明确本次组件、版本和发布范围。ait 与 ait-server 版本独立。ait 发布版本固定取上一发布版最后一位数字加一（其余位不变：`0.3.6` → `0.3.7`，`0.3.9` → `0.3.10`），不因改动大小升级中间位或主版本位，不使用 `-beta`、`-rc` 等后缀；上一版以 GitHub Latest 标签为准，并用 COS `channels.beta` 交叉核对。版本准备在 ait 项目新建的隔离工作区完成，不改本地 ait 主 checkout（Ait 中标注“主工作区 - 不要跑任务”的目录）：用 `workspace_create`（`isolation=worktree`、`baseBranch=main`、标题 `release <version>`）新建工作区，按 [发布编排的源码准备](docs/ait-release.md#准备发布源码) 同步已提交的 iOS 原生元数据和本地 Pod 锁文件，开版本 PR 合入 main 并以 merge commit 作为源 commit，校验通过后再打标签；移动端构建与提交仍以本次明确授权为准。
2. 常规 release 检查 ait，稳定推广再检查 ait-web 与 ait-server。对涉及的每个仓库检查 `git status --short --branch` 和 `git remote -v`，核对上表目录与远端。保留已有未提交改动，获取远端状态后确定源 commit；ait 的版本改动只在隔离工作区进行，本地主 checkout 的未提交改动不进入发布。默认分支从远端确认；当前 ait、ait-web 为 `main`，ait-server 为 `master`。
3. 读取组件自己的发布入口，以该仓库当前流程和验证要求执行：
   - ait：`.github/workflows/release.yml`、`scripts/release-version.mjs`、`scripts/verify-release-version.mjs`；历史报告在 `docs/reports/releases/`。桌面发布与 Android、iOS 发布分别选择对应工作流。
   - ait-server：`docs/release.md`、`.cnb.yml`；部署另读 `docs/deployment.md`。CNB 标签流水线负责创建 Release 和附件，按文档要求执行。
   - ait-web：`README.md` 与 `package.json` 中的检查、构建、验证命令。
4. ait 工作流在 Draft 阶段完成 COS 上传与 beta 清单；编排先以 GitHub digest 验证产物和来源，再公开 GitHub 正式 Release 并更新 Latest，最后复核 COS 文件与 beta 清单。稳定推广时复核同批 COS 对象后更新稳定清单、两个下载入口并完成线上验证；有源码改动时分别提交并合入默认分支。
5. 常规 release 交付版本、源码、GitHub 正式版/Latest、COS Beta 地址和摘要，标明 COS 稳定清单及下载入口保持原值；稳定推广交付时列出各组件版本、源 commit、Release/流水线地址、COS 稳定清单 URL 与 sha256 及大小、DMG 与两个独立 daemon 归档的 COS URL 与 SHA-256，以及两个下载入口的验证结果与限制/未验证项，并把结果追加到工作区记事本。ait-server 入口必须列出源码提交或 PR 合入状态、包含更新的镜像发布状态、生产部署与线上验证状态；官网部署单独报告。仅在对应线上验证成功后标记该入口已上线。

自动化发布（定时任务）由 M4 驱动。对外部 API/网络瞬时失败（GitHub 429/5xx、超时、非 JSON）、provider 瞬时 RPC 错误、`cos-upload.yml` 跨海上传超时和明显的单次偶发 CI 抖动，先按编排脚本与定时任务约定的有界重试/常规恢复处理（例如重跑同版本 `run`、重跑失败的 `cos-upload.yml` 或失败 CI 作业）；仅在出现**确定性错误**（版本/状态冲突、digest/签名/校验失败、4xx 鉴权或策略错误）、**仓库本身的代码/构建/测试/编排缺陷**，或瞬时故障耗尽重试上限仍未恢复时，才交给顾问模型 agy（antigravity）的 Gemini 4 Neon（`gemini-4-neon`，极高推理）处理并继续同一版本，不换版本、不为同一标签重建 `release.yml`；仍无法解决时记录状态与阻塞点后停止。

## 平台访问

- GitHub：使用现有 `gh` 登录，先运行 `gh auth status`。跨仓库命令显式传 `--repo ait-app/ait` 或 `--repo ait-app/ait-web`，例如 `gh release view <tag> --repo ait-app/ait`。
- 腾讯 CNB：在配置的 ait-server 工作区使用 `cnb`，复用用户在该目录准备的登录配置。用本仓库 `./scripts/cnb-api` 自动读取工作区并加载可选的 `.env.cnb`；先执行 `./scripts/cnb-api check` 实际验证 Release 读取。登录状态用 `cnb status`，未登录由用户在该目录终端执行 `cnb login`。出现缺少 `repo-release:r` 的 403 时按 [CNB 授权说明](docs/cnb.md) 配置 API 令牌。命令显式传 `--repo ait-app/ait-server`，具体参数先看 `cnb <module> <tool> --help`。
- 腾讯云 COS：常规 beta 上传由 ait 仓库 Actions 的 `COS_SECRET_ID`/`COS_SECRET_KEY` 完成。本仓库 `./scripts/cos` 用于稳定清单（promote）和手工兜底；目标唯一配置是 `config/cos.json`。凭据使用 COS 环境变量或本仓库 `.env.cos`。先 `./scripts/cos check`，再写入。
- 凭据通过本机交互命令配置；日志和交付材料只记录配置状态、错误码与请求 ID。`.env.cos`、token 和签名 URL 中的认证参数留在本地。

## 下载入口

更新国内 macOS DMG 入口时，核对以下位置的版本、文件名与 URL；文件路径相对配置中对应的项目工作区：

- ait-web 的 `src/lib/site.ts`：`product.macDmgMirror.url` 与 `version`。
- ait-web 的 `src/pages/[lang]/download.astro`：macOS 主下载按钮使用 `product.macDmgMirror.url`。
- ait-web 的所有现有语言 `content/docs/<lang>/platforms.md`（目前 zh、en、ja），以及引用当前版本的 `quick-start.md` 与内容来源记录。
- ait-server 的 `web/src/views/LoginView.vue`：动态入口使用 `/v1/downloads/macos` 和 `/v1/downloads/macos/latest`，版本随根 COS JSON 更新；每次验证源码、登录页测试及 bundle 中的两个接口。旧静态入口仍同步 DMG URL 与可见版本。

独立 daemon 归档 `Ait-<version>-daemon-linux-x64.tar.gz`、`Ait-<version>-daemon-macos-arm64.tar.gz` 与 DMG 由 ait 工作流同批上传 COS。稳定推广时同步 ait-web 的所有 `content/docs/<lang>/daemon.md`：表格中的 GitHub 与 COS 链接、`VERSION=` 和当前 `v<version>` 标签一起更新，保留历史迁移说明链接；该文档的版本独立于 DMG 入口记录。

在以上仓库搜索本次旧文件名，确认相关入口都已处理。服务端内的 `web/` 是 ait-server 前端，官网项目使用配置中的 ait-web 工作区。

## COS 上传约定

ait 的 `cos-upload.yml`（`cos-beta` 作业，脚本 `scripts/cos-release.mjs`）将 DMG、ZIP、两份 blockmap 与独立 daemon 上传到 `v<version>/`，文件名与 GitHub Release 一致；保留旧版本目录。所有文件公开下载验证成功后，最后更新桶根目录 `latest-macos.json` 中的 beta 通道；顶层稳定版本、手动 DMG 地址和 latest 通道保持原值。promote 才更新稳定入口。清单由真实 `latest-mac.yml` 生成，保留摘要、大小和日期，将更新资源路径改为 `files/v<version>/<filename>`；详见 [macOS 更新清单](docs/macos-updates.md)。

CI 对版本目录文件同名同大小且 SHA-256 元数据一致时复用已有对象；存在不同内容或缺少校验元数据时停止，保留已有对象。本仓库 `run` 不重复上传，而是逐个复核公开对象的大小、`x-cos-meta-sha256`（与 GitHub digest 及 `SHA256SUMS` 一致）与单段 Range，并核对 `channels.beta` 与本版 `latest-mac.yml` 一致；只在这些复核通过后报告镜像可用。手工兜底时 `./scripts/cos upload <file> --version <version> --version-directory --dry-run` 可离线预览。

稳定版 GitHub Release 附带 `Ait-<version>-android.apk` 时，CI 在更新 beta 清单后把它上传到同一 `v<version>/`；`run` 经 `config/cos.json` 的 `public_base_url`（`https://download.aitapp.cn`）做匿名 HEAD 与单段 Range 复核。COS 默认域名拒绝公开下载 APK/IPA（`DownloadForbidden`），不改名规避。缺少 APK 或 APK 复核失败只记录在 `android_cos`，不影响 GitHub 正式版与 COS beta 完成。所有公开链接（版本目录、清单、官网与服务端入口）使用 `public_base_url`。
