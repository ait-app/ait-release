# COS 稳定版推广工作流

仅在用户明确要求 COS 稳定通道（latest/stable）、手动下载或官网/服务端入口上线时执行。此流程独立于常规 release，复用 ait 工作流已镜像到 COS 的同批对象，不重新打标签或构建，不下载或上传安装包。需要本机 COS 凭据（`./scripts/cos check`）以写入稳定清单。GitHub 正式 Release/Latest 已在常规流程完成；GitHub finalize 已合入 `release run`，不进入此流程。

```mermaid
flowchart LR
  A[已有 GitHub 正式 Release] --> C[验证 COS 并发布稳定清单]
  C --> D[下载入口更新与本地检查]
  D --> E[官网 PR / CI / 合入 / Pages]
  E --> F[官网与服务端线上验证]
  F --> G[stable-complete]
```

## 入口与准备

```sh
./scripts/release plan 0.2.2 --workflow stable
./scripts/release promote 0.2.2
./scripts/release status 0.2.2
```

版本号仅为示例。旧 run --continue 已移除，普通 run 即使读取旧继续授权也只完成 GitHub 正式版/Latest 和 COS Beta。

执行 promote 前，代理完成并记录以下准备（工作目录要求见下文「工作区」）：

1. 用户明确授权 COS 稳定推广，版本不会使 COS 稳定入口回退。GitHub Latest 可以领先本次选定的 COS 稳定版本。
2. 在本次推广的 Ait 工作区（ait 项目「release <version>」）中实测当前源码的定向 Rust/适用 TypeScript 覆盖率，将源码/树指纹、命令、范围、忽略项、限制和共享证据写入 Release Notes。此内容准备由执行者负责，promote 不代替测试测量；具体做法见下文「证据采集（实测）做法」。
3. 在同一 Ait 工作区验证本版生产协议要求。0.2.1 的中心需要完整声明六项 Hub feature，下载接口可用不能代替 Hub 验收；核对清单与命令见下文「生产协议验收」。
4. 官网 main 与服务端 master 已同步且工作区干净，origin 匹配配置；服务端工作目录是 Ait 的 ait-server「主仓库」工作区（主 checkout），见下文「工作区」。恢复自己记录的入口修改/发布分支时保留这些修改；其他用户改动会停止。

## 证据与 preflight 校验

promote 不代替测试测量，也不接受口头结论。执行者先完成准备项 2、3 并落盘，`./scripts/release promote` 在任何稳定写入之前（写 COS 稳定清单、准备官网与服务端入口之前）用 `scripts/promotion_evidence.py` 校验，缺一即停止并报错：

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

准备项 2、3 由执行者在本版 Ait 工作区（`config.toml` 的 `workspaces.ait`，ait 项目「release <version>」）实测，测量对象是本版源 commit（标签 `v<version>` 指向的 commit）。测量前后 `git status --porcelain --untracked-files=normal` 必须为空，不改工作区分支或提交。证据写明源 commit、tree、标签、测量工作区路径与 Ait workspace id、工具链版本、实测时间（UTC）；0.3.14 的完整实例见 `artifacts/releases/v0.3.14/coverage-evidence.md`。

磁盘紧张时用 `CARGO_PROFILE_DEV_DEBUG=0`、`CARGO_INCREMENTAL=0`（只影响调试信息与增量缓存，不改变插桩与覆盖率结果），所有 cargo 命令加 `--locked`，并在证据中披露。

### Rust 定向覆盖

口径 A 与 0.3.2/0.3.6/0.3.8/0.3.10 记录的包集合相同；口径 B 在此基础上追加 api、bot、filesystem、provider-core、provider-native、provider-opencode、provider-claude、provider-builtin（`<ART>` 是 `artifacts/releases/v<version>/`）：

```sh
# 口径 A
cargo llvm-cov --locked --package daemon --package domain --package metadata --package model --package persistence --package provider --package provider-antigravity --tests --ignore-run-fail --json --output-path <ART>/coverage-llvm-subset.json
# 口径 B
cargo llvm-cov --locked --package daemon --package api --package bot --package domain --package metadata --package model --package persistence --package filesystem --package provider --package provider-native --package provider-core --package provider-opencode --package provider-claude --package provider-builtin --tests --ignore-run-fail --json --output-path <ART>/coverage-llvm.json
```

报告不含测试模块文件（`tests.rs` / `tests/`），记录插桩文件数（0.3.14 为 A 315、B 553）。本版改动 crate 不在 A 集合时用 B；已在 B 集合内时不新增口径 C。

- 本版改动文件：`git diff --name-only v<上一版>..v<version> -- crates` 去掉测试文件后逐文件列出 regions/functions/lines 与合计，按 crate 给出「改动 / 未改动」对比，并确认该 crate 的非测试源文件是否全部出现在报告中（0.3.14 的 provider-claude 为 21/21）。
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
- 本版是否新增协议要求：`git diff --name-only v<上一版>..v<version> -- packages/protocol/src packages/client/src` 为空即只有版本号变更。
- 服务端 master（同步后的 Ait ait-server 工作区）：`src/hub/wire.rs` 的 `FEATURES`、`src/hub/mod.rs` 的 `advertised()`、`tests/api/hub_features.rs` 的同一清单断言；可选能力（`redirect`、`deflate`）与旧客户端兼容测试（如 `src/hub/account/deflate_tests.rs`）。
- 服务端 master 上会影响本次推广的新规则要写明（0.3.14 记录了 `887b5c6` 的 VIP 规则：非 VIP Host 须运行最新 aitd，否则 409；promote 不部署服务端，生产是否已含该版本未核实）。
- 生产 `hub_features` 与账号接口需鉴权、无法匿名核实（CNB 令牌缺 `repo-release:r`）时如实记录；下载接口可用不替代 Hub 验收。服务端 hub 单测未运行时写明原因，不把静态核对写成实测。

### Release Notes（只改正文）

```sh
gh release view v<version> --repo ait-app/ait --json body --jq .body > current.md
gh release edit v<version> --repo ait-app/ait --notes-file final.md
```

只改正文：改动前后复核 `isDraft`、`isPrerelease`、`publishedAt`、Latest 标签与附件数量未变。

## 工作区

- 推广在 Ait 的 ait 项目工作区「release <version>」中执行，`config.toml` 的 `workspaces.ait` 指向它的目录。示例：0.3.10 对应 Ait 工作区「release 0.3.10」（`wks_076252338843cd00`，`/Users/necokeine/.ait-server-desktop/worktrees/2vfcj658/worktree-8eb4ca7b`，分支 `chore/prepare-release-0.3.10`）。覆盖率实测与生产协议验收证据也在这个工作区生成，测量对象是本版发布源 commit（标签 `v<version>`）。
- ait-server 的工作目录用 Ait 管理的 ait-server 工作区，`config.toml` 的 `workspaces.ait-server` 指向它。优先用 Ait 的 ait-server「主仓库」工作区（主 checkout）；主 checkout 被其他分支占用（例如别人正在该目录提交 WIP）时，用 `workspace_create`（`isolation=worktree`、`mode=checkout-branch`、`branch=master`、`path=<ait-server 主 checkout>`）新建一个检出 `master` 的 Ait 工作区并把 `config.toml` 指向它，**不要切换或覆盖别人正在使用的 checkout**。不要使用 `artifacts/workspaces/ait-server-*` 这类 artifacts 路径：它们会被清理，也不是 Ait 管理的发布工作区。0.3.14 的实例：`workspace_create`（`isolation=worktree`、`mode=checkout-branch`、`branch=master`、`path=/Users/necokeine/Documents/ait-server`、`title=promote <version> ait-server master`、`idempotencyKey=promote-<version>-ait-server-master`）得到 `wks_e2d6b49117a8c4b3`，再把 `config.toml` 的 `workspaces.ait-server` 指向它；主 checkout 保持原分支不动。
- **promote 的硬性要求**：该目录必须处于 `master` 分支且 `HEAD == origin/master`。`scripts/release_orchestrator.py` 的 `prepare_download_workspace` 先比对 `git branch --show-current` 与 `origin/master`，不满足会在写 COS 稳定清单之前停止（`请先将 ait-server 切换到已同步的 master 分支`）。git 不允许两个 worktree 同时检出 `master`，因此不要改用未检出 `master` 的 Ait worktree，也不要在 `master` 已被检出时重复新建；目录落后时用 `git fetch origin` 加 `git merge --ff-only origin/master` 同步。
- 自检：`git remote get-url origin` 必须是 `https://cnb.cool/ait-app/ait-server`、`web/src/views/LoginView.vue` 存在、工作区干净。promote 的服务端步骤会在该目录的 `web/` 下执行 `npm ci`、prettier 检查、typecheck、登录页测试与构建，并要求构建后存在唯一的 `web/dist/assets/LoginView-*.js`。
- 官网工作目录沿用 `config.toml` 的 `workspaces.ait-web`（`main`，origin 为 `git@github.com:ait-app/ait-web.git`）。

## 自动执行

- **证据 preflight**：写 COS 稳定清单或准备官网/服务端入口之前，先按「证据与 preflight 校验」校验本版 Release Notes 与本地证据文件，缺失即停止。
- 重新核对源码、原生元数据、标签、工作流，以及全部附件的 GitHub digest 与 SHA256SUMS（只读取三个元数据文件）。无发布记录、标签缺失、GitHub 仍为 Draft/Prerelease 时停止，先完成 run。
- 只读核对 GitHub 公开正式版与附件，不修改 Release/Latest；GitHub 已有更新版本不会阻止单独选择较早的 COS 稳定版。
- 要求 release run 已核验本版 COS beta（`beta_delivery` 为 `published-and-verified` 或 `superseded`），因为稳定清单沿用 latest-mac.yml 的 sha512，由 CI 曾对实际文件核对。
- 从公网复核 COS 六个版本对象的大小、SHA-256 元数据与单段 Range；对象缺失或不一致时停止，按报错重跑该标签的 COS 上传运行或重新启动 `cos-upload.yml`。写清单前若 ait 仍有运行中的 release.yml 或 cos-upload.yml（其 `cos-beta` 也会改写 `latest-macos.json`，与本机锁不互斥），停止并等待其结束后重跑 promote。随后由本版 latest-mac.yml 与复核过的大小生成并发布稳定清单，更新顶层手动下载和 channels.latest，保留现有 beta/其他字段。
- 更新官网全部现有文档语言的 DMG、daemon、quick-start 和内容来源，保留历史迁移链接；执行 npm ci/check/build/verify 与生成链接检查。
- 验证服务端动态入口、版本请求、登录页测试和 bundle。动态入口通常无源码变化；旧静态入口同步 URL/版本，但不能把本地构建当作生产部署。
- 创建官网发布分支和 PR，等待检查通过后按已验证 head 合入，等待对应提交的 Pages deploy 成功，再核对正式域名。保存提交/PR/部署进度供恢复。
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
# GitHub 未被改动
gh release view v<version> --repo ait-app/ait --json isDraft,isPrerelease,publishedAt
gh api repos/ait-app/ait/releases/latest --jq .tag_name
```

`x-cos-meta-sha256` 必须与 GitHub digest 及 `SHA256SUMS` 一致；`/api/v1/downloads/macos/latest` 的版本与 HEAD 重定向目标都必须是本次版本；官网域名是 `ait-app.com`，服务端是 `aitapp.cn`（API 前缀 `/api/v1`）。

## 完成与恢复

stable-complete 要求官网 Pages 部署和官网/服务端线上验证均成功，本地检查通过不足以完成。报告分别保存 promotion.website 与 promotion.server；GitHub 异步自动化结果独立报告。

服务端镜像发布和生产部署保留独立流程：已有动态入口可用时无需新镜像；若生产服务缺能力或静态入口需要新镜像，按 ait-server 的 release/deployment 文档发布部署，再重跑 promote 验证。

途中失败可能已切换 COS 稳定清单或合入官网 PR。重跑同版本 promote 复核并恢复；不用 run 恢复稳定部署，因为 run 完成的是 GitHub 正式版/Latest 和 COS Beta。

同版本重建沿用明确来源校验：

```sh
./scripts/release promote 0.2.2 --source-commit <重建源码完整SHA> --resume-rebuild
```

交付记录：版本、源 commit、COS 稳定清单 URL 与 sha256 及大小、DMG 与两个独立 daemon 归档的 COS URL 与 SHA-256、官网 PR 与 Pages 部署、服务端源码提交/镜像发布/生产部署状态、两个入口各自的线上验证结果、GitHub 未被改动的复核，以及限制与未验证项（未运行的测试、需鉴权无法核实的部分、未做生产镜像 digest 验证）。HTTP/bundle 验证不等同于浏览器渲染或生产镜像 digest 验证。用 `notepad_write`（`mode=append`）把结果追加到工作区记事本并记录 revision。

缺证据或无法自动恢复时停止：把诊断、已完成的阶段、失败步骤与完整报错、建议的下一步写进记事本后结束本次运行；不编造数字、不换版本、不为同一标签重跑 `release.yml`。恢复方式是补齐后重跑同版本 promote。
