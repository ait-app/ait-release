# COS 稳定版推广工作流

仅在用户明确要求 COS 稳定通道（latest/stable）、手动下载或官网/服务端入口上线时执行。此流程独立于常规 release，复用 ait 工作流已镜像到 COS 的同批对象，不重新打标签或构建，不下载或上传安装包。需要本机 COS 凭据（`./scripts/cos check`）以写入稳定清单。GitHub 正式 Release/Latest 已在常规流程完成；GitHub finalize 已合入 `release run`，不进入此流程。

```mermaid
flowchart LR
  A{当前稳定版本低于目标版本？} -->|否| S[skipped / 成功退出]
  A -->|是| B{本版证据齐备？}
  B -->|否| H[在目标工作区补测缺项并同步证据]
  H --> I[严格复核本版证据]
  B -->|是| I
  I -->|通过| C[验证 COS 并发布稳定清单]
  C --> D[下载入口更新与本地检查]
  D --> E[官网 PR / CI / 合入 / Pages]
  E --> F[官网与服务端线上验证]
  F --> G[stable-complete]
```

## 入口与准备

确定目标版本后，先在发布仓库运行 `./scripts/release check-stable <version>`。此步骤匿名读取公开 `latest-macos.json`，无需发布记录、GitHub 登录、COS 凭据或外部工作区。顶层 `version` 与 `channels.latest.version` 必须有效且一致，按三段数字比较，忽略 `channels.beta` 与 GitHub Latest。

- 稳定版本大于或等于目标时返回 `status=skipped`，正常退出（退出码 0）。记录当前版本和目标版本。不要创建工作区、重复写入或把跳过记为 `stable-complete`。
- 稳定版本较低时返回 `status=promotion-needed`，才检查发布记录和证据并准备推广。读取失败、缺字段或版本不一致时停止并记录异常。
- `promote` 在正式执行前重新判断，若返回 `skipped` 也按上述规则结束。定时任务每次重试遵循同一规则。

仅当确实需要推广时执行以下步骤。

```sh
gh auth status
./scripts/release status 0.2.2
./scripts/release prepare-evidence 0.2.2 --dry-run
```

按下文「工作区」准备本版三个工作区。返回 `evidence-verified` 时直接复用。返回 `evidence-needed` 时由当前推广 Agent [自动补齐验收证据](#自动补齐验收证据)，同一次运行中复核通过后继续。

```sh
./scripts/release check-evidence 0.2.2
./scripts/release plan 0.2.2 --workflow stable --ait-directory "$AIT_DIR" \
  --ait-web-directory "$AIT_WEB_DIR" --ait-server-directory "$AIT_SERVER_DIR"
./scripts/release promote 0.2.2 --ait-directory "$AIT_DIR" --source-workspace-id "$AIT_SOURCE_ID" \
  --ait-web-directory "$AIT_WEB_DIR" --ait-server-directory "$AIT_SERVER_DIR"
./scripts/release status 0.2.2
```

版本号仅为示例。旧 run --continue 已移除，普通 run 即使读取旧继续授权也只完成 GitHub 正式版/Latest 和 COS Beta。

执行 promote 前，代理完成并记录以下准备（工作目录要求见下文「工作区」）：

1. 用户明确授权 COS 稳定推广，版本不会使 COS 稳定入口回退。GitHub Latest 可以领先本次选定的 COS 稳定版本。
2. 核对本版源码指纹和[常规 release 交付](ait-release.md#验收证据交付)的覆盖率实测，缺失时按下节补齐。
3. 核对同一源码提交的生产协议验收结论和限制。0.2.1 的中心需要完整声明六项 Hub feature，下载接口可用不能代替 Hub 验收；核对清单与命令见下文「生产协议验收」。
4. 官网与服务端使用各自的 Ait 隔离工作区，首次准备时工作区干净，HEAD 分别与最新的 `origin/main`、`origin/master` 相同。恢复自己记录的入口修改/发布分支时保留这些修改；其他用户改动会停止。

## 自动补齐验收证据

常规 release 负责首交。推广 Agent 先用 `prepare-evidence <version> --dry-run` 只读判断缺项。它要求本版已正式发布、Beta 已核验且发布记录有效。需要补证时还核对 `BUILD-INFO.json` 中的版本、标签与 `source_commit`。网络或鉴权失败、源码冲突、未完成发布均需先排除原因，不能视为缺证据。

1. **缺少本地报告或报告过短**（`needs_measurement=true`）。即使公开说明已有数字也要在目标 ait 仓库补测。核实本版 worktree 的 HEAD 与 `source_commit` 一致，版本 PR 分支可能还停留在合入前的提交。同版重建时也以发布记录为准。工作区被占用、有用户改动或已归档时，在 Ait 另开本版隔离工作区，不覆盖原工作区。在发布仓库执行：
   ```sh
   ./scripts/release prepare-evidence "$VERSION" --ait-directory "$AIT_DIR"
   ```
   脚本核验工作区和提交后自动执行下文 Rust 口径 A/B。返回 `coverage-measured` 和绝对路径 `measurement_directory`。两份 JSON、原始日志和 `coverage-rust.md` 位于目标 ait 工作区 Git 忽略的 `.tmp/` 下，每次独立存放。该状态只表示 Rust 插桩报告已生成。`--ignore-run-fail` 可能留下失败用例，必须检查日志和重测结果。
2. **在目标仓库完成报告**。将本次 `measurement_directory` 作为下文 `<ART>`。按[实测做法](#证据采集实测做法)分析 Rust 明细、实测适用的 TypeScript 覆盖率，用本次 `AIT_SERVER_DIR` 核对协议。记录工作区 ID、客户端和服务端提交、结果和限制。在该目录生成完整 `coverage-evidence.md`。再次检查工作区干净且 HEAD 未变。用开始时从发布仓库取得的绝对路径，将本次原始产物同步回 `artifacts/releases/v<version>/`，最后将报告写入该目录的临时文件并原子替换正式报告。保留原有发布状态与无关文件。不得将历史数字、测试数、公开说明或仅有 Rust 汇总的文件充作完整实测。
3. **只缺公开说明**（`needs_measurement=false`、`needs_notes=true`）时跳过以上两步，复用已核对的本地报告。补测后也要对照公开说明。确需新增或更新时，先复查 `check-stable`，已达标即成功退出。重新读取正文并按[只改正文](#release-notes只改正文)更新两节和源码 SHA，避免重复，保留其他内容，不公开本机路径、原始日志或凭据。发现来源矛盾先核实，不能静默覆盖。
4. **复核并继续**。在发布仓库运行 `./scripts/release check-evidence "$VERSION"`。仅 `evidence-verified` 允许继续同版本推广。实测、同步或复核失败时保留日志，按「完成与恢复」处理。若证据在推广前又丢失，从稳定版本检查开始恢复。

## 证据与 preflight 校验

`check-evidence` 与 `./scripts/release promote` 复用 `scripts/promotion_evidence.py` 的严格校验。自动补齐由推广 Agent 在调用推广命令前完成，以下三项全部通过才能写 COS 稳定清单或修改官网与服务端入口。

1. 已公开的 `v<version>` Release Notes 正文同时包含「覆盖率实测」与「生产协议验收」两节（只改正文，不动 draft/prerelease/Latest 与附件）。
2. Release Notes 的证据写明所测源码 commit（完整 SHA 或前 12 位），与本次 `source_commit` 一致。
3. 本版本产物目录存在 `artifacts/releases/v<version>/coverage-evidence.md`（至少 2048 字节），且同样写明所测源码 commit。

校验通过后 `state.json` 的 `promotion.evidence` 记录 `release_notes_sections`、`evidence_file`、`evidence_bytes` 与 `source_commit`，供报告与恢复复核；重跑同版本 promote 会再次校验同一份证据。

证据文件的最小内容（0.3.10、0.3.14 实测口径）：

- 源码指纹：源 commit、tree、标签；测量工作区路径与 Ait workspace id；工具链版本；实测时间（UTC）。
- Rust 定向覆盖：`cargo llvm-cov --locked --package … --tests --ignore-run-fail --json --output-path …` 的完整命令、各 crate 的 regions/functions/lines、本版改动文件的逐文件与合计数字、失败用例如实记录与单线程重跑结果、与历史记录的可比性说明。
- TypeScript 定向覆盖：测试文件清单、`--coverage.include` 范围、显式关闭阈值的原因、合计与逐文件数字。
- 生产协议验收：客户端要求的 Hub feature 清单与本版是否新增要求、服务端 master 声明的 feature 与对应测试、无法匿名核实的部分（如生产 `hub_features` 需鉴权）如实记录。
- 限制与未覆盖范围：非全仓覆盖、未运行的测试或浏览器验证、未做生产镜像 digest 验证等。

原始产物（`coverage-llvm*.json`、`coverage-rust-*.log`、`coverage-ts-mobile.log`、`coverage-ts-desktop.log`、`retest-rust.log`、`coverage-analysis-*.txt`、`coverage-mobile/`、`coverage-desktop/` 等）放在同一 `artifacts/releases/v<version>/` 目录，`coverage-evidence.md` 汇总并指向它们；服务端 hub 单测实际运行了才有 `server-hub-tests.log`，未运行就在证据的「限制」里写明原因。

## 证据采集（实测）做法

常规 release 交付和推广自动补测使用同一口径。执行任务的 Agent 在本版 Ait 工作区（`--ait-directory`，ait 项目「release <version>」）实测，测量对象是发布记录的 `source_commit`（同版重建时可能与标签不同）。测量前后 `git status --porcelain --untracked-files=normal` 必须为空，不改工作区分支或提交。证据写明源 commit、tree、标签、测量工作区路径与 Ait workspace id、工具链版本、实测时间（UTC）；0.3.14 的完整实例见 `artifacts/releases/v0.3.14/coverage-evidence.md`。

磁盘紧张时用 `CARGO_PROFILE_DEV_DEBUG=0`、`CARGO_INCREMENTAL=0`（只影响调试信息与增量缓存，不改变插桩与覆盖率结果），所有 cargo 命令加 `--locked`，并在证据中披露。

### Rust 定向覆盖

口径 A 与 0.3.2/0.3.6/0.3.8/0.3.10 记录的包集合相同；口径 B 在此基础上追加 api、bot、filesystem、provider-core、provider-native、provider-opencode、provider-claude、provider-builtin（`<ART>` 是本次实测输出目录的绝对路径，推广补测使用 `measurement_directory`）：

```sh
# 口径 A
cargo llvm-cov --locked --package daemon --package domain --package metadata --package model --package persistence --package provider --package provider-antigravity --tests --ignore-run-fail --json --output-path <ART>/coverage-llvm-subset.json
# 口径 B
cargo llvm-cov --locked --package daemon --package api --package bot --package domain --package metadata --package model --package persistence --package filesystem --package provider --package provider-native --package provider-core --package provider-opencode --package provider-claude --package provider-builtin --tests --ignore-run-fail --json --output-path <ART>/coverage-llvm.json
```

报告不含测试模块文件（`tests.rs` / `tests/`），记录插桩文件数（0.3.14 为 A 315、B 553）。本版改动 crate 不在 A 集合时用 B；已在 B 集合内时不新增口径 C。

- 本版改动文件：`git diff --name-only v<上一版>..<source_commit> -- crates` 去掉测试文件后逐文件列出 regions/functions/lines 与合计，按 crate 给出「改动 / 未改动」对比，并确认该 crate 的非测试源文件是否全部出现在报告中（0.3.14 的 provider-claude 为 21/21）。
- 失败用例如实记录并单线程重跑：`cargo llvm-cov --locked --no-report <包与目标> -- <测试过滤> --test-threads=1`，日志 `retest-rust.log`。区分本机环境原因（符号链接、macOS 沙箱、并行租约锁）与本版回归；与历史版本一致的失败写明一致，本版改动 crate 的失败不能当作无关。
- 可比性：与历史表格对比先看覆盖区域数、总区域数与插桩文件数。未改动 crate 的总区域数不同说明报告文件范围变了，其百分比不可与历史直接比较，必须写进证据。
- 自写汇总脚本时，`bins/daemon/` 下的源码要单独映射为 `daemon`（不在 `crates/` 下）；按文件名匹配测试时注意含点的文件名（如 `index.electron`）。

### TypeScript 定向覆盖

```sh
npm ci && npm run build:ui-deps   # 必须先构建 @ait/protocol 等本地包，否则报 Failed to resolve import "@ait/protocol/…"
# apps/mobile
npx vitest run --project unit <直接导入本版改动源文件的单测> --coverage --coverage.reporter=text --coverage.reporter=json-summary --coverage.reportsDirectory=<ART>/coverage-mobile --coverage.thresholds.lines=0 --coverage.thresholds.statements=0 --coverage.include=<本版改动源文件>
# apps/desktop
node scripts/build-quota-locales.cjs && npx vitest run <测试文件> --coverage --coverage.reporter=text --coverage.reporter=json-summary --coverage.reportsDirectory=<ART>/coverage-desktop --coverage.include=<本版改动源文件>
```

- 关闭阈值是为了不让仓库全量 95/95 阈值误判定向口径，百分比本身不受影响；写明原因。
- 没有任何测试导入的文件（如桌面端 `src/main.ts`）覆盖为 0%，单独列出并给出剔除后的合计。
- coverage provider 与 vitest 版本不一致（vitest 打印 mixed versions 警告）如实记录（0.3.14：provider 4.1.7、桌面 vitest 4.1.6）。
- 未运行的 browser 项目、playwright e2e、Electron 运行时写进「未覆盖范围」。

### 生产协议验收

- 客户端强制要求：`packages/client/src/hub/frame.ts` 的 `HUB_FEATURES` / `HUB_CENTER_FEATURES`，`packages/client/src/account-session.ts` 的 `requireHubFeatures`（HTTP `hub_features` 缺任一项即报错）。
- 本版是否新增协议要求：`git diff --name-only v<上一版>..<source_commit> -- packages/protocol/src packages/client/src` 为空即只有版本号变更。
- 服务端 master（同步后的 Ait ait-server 工作区）：`src/hub/wire.rs` 的 `FEATURES`、`src/hub/mod.rs` 的 `advertised()`、`tests/api/hub_features.rs` 的同一清单断言；可选能力（`redirect`、`deflate`）与旧客户端兼容测试（如 `src/hub/account/deflate_tests.rs`）。
- 服务端 master 上会影响本次推广的新规则要写明（0.3.14 记录了 `887b5c6` 的 VIP 规则：非 VIP Host 须运行最新 aitd，否则 409；promote 不部署服务端，生产是否已含该版本未核实）。
- 生产 `hub_features` 与账号接口需鉴权、无法匿名核实（CNB 令牌缺 `repo-release:r`）时如实记录；下载接口可用不替代 Hub 验收。服务端 hub 单测未运行时写明原因，不把静态核对写成实测。

### Release Notes（只改正文）

```sh
# ART 为本版产物目录的绝对路径，VERSION 为正式版本号
gh release view "v$VERSION" --repo ait-app/ait --json body --jq .body > "$ART/current.md"
# 保留原始说明，更新两节脱敏后的实测结果，输出到 "$ART/final.md"
gh release edit "v$VERSION" --repo ait-app/ait --notes-file "$ART/final.md"
./scripts/release check-evidence "$VERSION"
```

只改正文：改动前后复核 `isDraft`、`isPrerelease`、`publishedAt`、Latest 标签与附件数量未变。

## 工作区

按[工作区约定](../AGENTS.md#仓库与目录)从当前主机的 Ait 读取项目和工作区。每个目录都取自本次工作区的 `workspaceDirectory`。在本发布仓库调用脚本，不需要编辑目录配置。

| 项目 | Ait 工作区 | 首次准备时的提交 | 参数值 |
| --- | --- | --- | --- |
| ait | 复用 `release <version>`，归档后按同一版本重建 | `release status` 的 `source_commit` | `"$AIT_DIR"` |
| ait-web | 新建 `promote <version> ait-web`，`baseBranch=main` | 最新 `origin/main` | `"$AIT_WEB_DIR"` |
| ait-server | 新建 `promote <version> ait-server`，`baseBranch=master` | 最新 `origin/master` | `"$AIT_SERVER_DIR"` |

对两个推广项目分别用 `workspace_create`（`path=该项目的 projectRootPath`、`isolation=worktree`、`mode=branch-off`）开工作区。先核对工作区 ID、origin 和干净状态。下面的命令只用于首次准备本次专用工作区。已有本次提交、PR 或未提交改动时，先按文末「完成与恢复」核对进度，不要重新检出。

```sh
# SOURCE_COMMIT 取本版发布记录，测量前核对源码
git -C "$AIT_DIR" fetch origin main &&
  git -C "$AIT_DIR" merge-base --is-ancestor "$SOURCE_COMMIT" origin/main &&
  git -C "$AIT_DIR" switch --detach "$SOURCE_COMMIT"

# 获取当下远端提交，Ait 独立分支已在同一 SHA 时可直接保留
git -C "$AIT_WEB_DIR" fetch origin refs/heads/main &&
  git -C "$AIT_WEB_DIR" switch --detach FETCH_HEAD
git -C "$AIT_SERVER_DIR" fetch origin refs/heads/master &&
  git -C "$AIT_SERVER_DIR" switch --detach FETCH_HEAD
```

`promote` 在稳定写入前重新获取远端并比对提交 SHA，独立分支和 detached HEAD 均可。远端已前进时停止，重新核对基线和证据。官网有修改时直接在 Ait 独立分支提交，若当前为 detached HEAD 则按需创建 PR 分支。合入后校验合入提交属于远端 main 的历史，保留本地工作区，不切回主分支。

服务端核对 `web/src/views/LoginView.vue`。在该工作区的 `web/` 执行 `npm ci`、prettier 检查、typecheck、登录页测试与构建，并要求构建后存在唯一的 `web/dist/assets/LoginView-*.js`。如旧静态入口产生源码改动，在同一 Ait 工作区的独立分支提交并按服务端流程开 PR。

## 自动执行

- **证据 preflight**：写 COS 稳定清单或准备官网/服务端入口之前，按「自动补齐验收证据」处理缺项，并严格校验公开说明与本地报告。
- 重新核对源码、原生元数据、标签、工作流，以及全部附件的 GitHub digest 与 SHA256SUMS（只读取三个元数据文件）。无发布记录、标签缺失、GitHub 仍为 Draft/Prerelease 时停止，先完成 run。
- 除补齐证据所需的正文更新外，保持 GitHub 正式版、Latest 与附件不变。GitHub 已有更新版本不会阻止单独选择较早的 COS 稳定版。
- 要求 release run 已核验本版 COS beta（`beta_delivery` 为 `published-and-verified` 或 `superseded`），因为稳定清单沿用 latest-mac.yml 的 sha512，由 CI 曾对实际文件核对。
- 从公网复核 COS 六个版本对象的大小、SHA-256 元数据与单段 Range；对象缺失或不一致时停止，按报错重跑该标签的 COS 上传运行或重新启动 `cos-upload.yml`。写清单前若 ait 仍有运行中的 release.yml 或 cos-upload.yml（其 `cos-beta` 也会改写 `latest-macos.json`，与本机锁不互斥），停止并等待其结束后重跑 promote。随后由本版 latest-mac.yml 与复核过的大小生成并发布稳定清单，更新顶层手动下载和 channels.latest，保留现有 beta/其他字段。
- 更新官网全部现有文档语言的 DMG、daemon、quick-start 和内容来源，保留历史迁移链接；执行 npm ci/check/build/verify 与生成链接检查。
- 验证服务端动态入口、版本请求、登录页测试和 bundle。动态入口通常无源码变化；旧静态入口同步 URL/版本，但不能把本地构建当作生产部署。
- 有官网改动时使用本次工作区分支创建 PR，等待检查通过后按已验证 head 合入，等待对应提交的 Pages deploy 成功，再核对正式域名。保存提交/PR/部署进度供恢复。
- 验证生产 latest/stable feed、手动下载版本/跳转、DMG/ZIP/blockmap 的单段 Range（Content-Range 与 GitHub 附件大小一致）和实际登录页 bundle。清单缓存最长 60 秒；未刷新时重试，失败/超时不报告上线。
- GitHub/AUR 自动化由 ait 的既有 GitHub 流程管理，此工作流不触发 GitHub 发布或 AUR 构建。

## promote 后独立复核（可选审计）

promote 内部已完成线上验证；交付前可再独立复核一次，结果只用于报告，不改任何状态：

```sh
# COS 稳定清单与三个归档的校验元数据
curl -fsSL https://download.aitapp.cn/latest-macos.json | shasum -a 256
for f in Ait-<version>-macos-arm64.dmg Ait-<version>-daemon-linux-x64.tar.gz Ait-<version>-daemon-macos-arm64.tar.gz; do
  curl -sI "https://download.aitapp.cn/v<version>/$f" | tr -d '\r' | awk -F': ' 'tolower($1)=="x-cos-meta-sha256"{print $2}'
done
# 官网三种语言的下载页
for l in en ja zh; do curl -fsSL "https://ait-app.com/$l/download" | grep -o 'download\.aitapp\.cn/v<version>/[A-Za-z0-9._-]*' | sort -u; done
# 服务端动态入口
curl -fsSL https://aitapp.cn/api/v1/downloads/macos/latest
curl -s -o /dev/null -w '%{http_code} %{redirect_url}\n' -I https://aitapp.cn/api/v1/downloads/macos
# 核对 GitHub 发布状态和附件
gh release view v<version> --repo ait-app/ait --json isDraft,isPrerelease,publishedAt
gh api repos/ait-app/ait/releases/latest --jq .tag_name
```

`x-cos-meta-sha256` 必须与 GitHub digest 及 `SHA256SUMS` 一致；`/api/v1/downloads/macos/latest` 的版本与 HEAD 重定向目标都必须是本次版本；官网域名是 `ait-app.com`，服务端是 `aitapp.cn`（API 前缀 `/api/v1`）。

## 完成与恢复

stable-complete 要求官网 Pages 部署和官网/服务端线上验证均成功，本地检查通过不足以完成。报告分别保存 promotion.website 与 promotion.server；GitHub 异步自动化结果独立报告。

服务端镜像发布和生产部署保留独立流程：已有动态入口可用时无需新镜像；若生产服务缺能力或静态入口需要新镜像，按 ait-server 的 release/deployment 文档发布部署，再按下文恢复入口验证。

途中失败可能已切换 COS 稳定清单或合入官网 PR。先运行 `check-stable`。当前版本较低时按原参数恢复同版本 `promote`。已达到或超过目标时定时计划直接成功跳过。

仅限手动恢复同版本未完成的部署。当前稳定版本必须等于目标，且该版本的 `promotion.status` 为 `running`。使用 `--resume-delivery` 复核已公开的稳定清单与本版更新信息及下载地址，继续剩余部署与验证，不重写 COS。高于目标、清单不匹配或无中断记录时不能使用此选项。

```sh
./scripts/release promote 0.2.2 --resume-delivery --ait-directory "$AIT_DIR" \
  --ait-web-directory "$AIT_WEB_DIR" --ait-server-directory "$AIT_SERVER_DIR"
```

从 Ait 重新核对本次三个工作区，保留已记录的下载入口改动和官网发布提交。恢复已合入的官网 PR 时可在干净工作区检出已记录的合入 commit。常规 `run` 只负责 GitHub 正式版/Latest 和 COS Beta。

同版本重建沿用明确来源校验：

```sh
./scripts/release promote 0.2.2 --source-commit "$REBUILD_SHA" --resume-rebuild \
  --ait-directory "$AIT_DIR" --ait-web-directory "$AIT_WEB_DIR" --ait-server-directory "$AIT_SERVER_DIR"
```

交付记录：版本、源 commit、COS 稳定清单 URL 与 sha256 及大小、DMG 与两个独立 daemon 归档的 COS URL 与 SHA-256、官网 PR 与 Pages 部署、服务端源码提交/镜像发布/生产部署状态、两个入口各自的线上验证结果、证据复用或补测情况、正文更新和发布状态复核，以及限制与未验证项（未运行的测试、需鉴权无法核实的部分、未做生产镜像 digest 验证）。HTTP/bundle 验证不等同于浏览器渲染或生产镜像 digest 验证。用 `notepad_write`（`mode=append`）把结果追加到工作区记事本并记录 revision。

遇到缺证据时由当前推广 Agent 自动补齐。实测、核验或其他步骤无法恢复时，把脱敏诊断、已完成阶段、失败步骤和恢复位置写进记事本。不得编造数字、换版本或为同一标签重跑 `release.yml`。重试从稳定版本检查开始。
