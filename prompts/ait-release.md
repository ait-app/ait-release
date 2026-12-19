开始一次新的 release：常规流程（桌面发布、随标签自动触发的 Android 和 iOS 构建、GitHub 正式 Release/Latest、COS Beta、推广证据交付），按本工作区 AGENTS.md 与 docs/ait-release.md 执行，全程不向用户提问。

先用 `gh auth status` 核对登录。版本号规则（固定，无例外）：
1. 取上一版：`gh release view --repo ait-app/ait --json tagName` 的 GitHub Latest。再用 `curl -fsSL https://download.aitapp.cn/latest-macos.json` 的 `channels.beta` 交叉核对；网络/API 瞬时错误先按下方“瞬时故障重试”处理；确认两者真实不一致，或 v<新版本> 标签/发布记录已存在时，属确定性状态冲突，按下方“移交顾问 Agent”处理。
2. 本次版本 = 上一版最后一位数字加一，其余位不变：0.3.6 → 0.3.7，0.3.9 → 0.3.10。永远不升级中间位或主版本位，不因改动大小改号，不加 -beta、-rc 等后缀。
3. 先 agent_update 把 title 改成 “ait release <version>”。

版本更新 PR（在 ait 项目里新开隔离工作区，保留主 checkout）：
1. 按 AGENTS.md「仓库与目录」用 workspace_list 核对本机 ait 项目及 origin，从返回的 projectRootPath 动态取项目根。workspace_create 传 path=该根目录、isolation=worktree、mode=branch-off、baseBranch=main、title="release <version>" 和唯一 idempotencyKey。按 ID 核对结果，记录本次 workspaceId 为 AIT_SOURCE_ID，workspaceDirectory 绝对路径为 AIT_DIR。在该目录检查 git status --short --branch、git remote -v，核对项目与工作区，禁止写死路径或项目 ID。只将本次工作区的绝对路径传给脚本。
2. 在该 workspace 用 agent_create 创建版本 PR Agent（传 workspaceId）：provider minimax-code/minimax/MiniMax-M4，settings {"modeId":"default","thinkingOptionId":"xhigh","features":{"permissionMode":"bypassPermissions"}}，title “准备 release <version>”。
3. initialPrompt 要求它按 ait 仓库 AGENTS.md 与本发布仓库 docs/ait-release.md 的“准备发布源码”执行：同步 Cargo/npm 版本与锁文件、PKGBUILD、CHANGELOG、iOS 原生元数据（生产身份 Expo prebuild + pod install --deployment 与本地 Pod 锁文件），跑适用检查；在该 workspace 分支提交并推送、开 PR（标题 “chore: prepare release <version>”，描述带验证证据），等 CI 全绿后 squash 合并到 main，报告 PR URL、CI 运行与 merge commit SHA。新建工作区先 fetch 并确认独立分支基于最新 origin/main。版本范围外的问题如实回报，不要换版本。
4. 等它结束并拿到 merge commit SHA。偶发 CI 抖动先按下方规则重跑一次失败作业；确定性编译/测试/校验失败、合并冲突、重跑后仍失败或没有 merge commit 时，再移交顾问 Agent。

正式发布：
1. 在本次干净的 ait 工作区 fetch origin main，核对合入 SHA 属于 origin/main 后用 git switch --detach 检出该 SHA，保留原分支。在本仓库（ait-release）先 `./scripts/release plan <version> --ait-directory "$AIT_DIR"` 预览，再 `./scripts/release run <version> --ait-directory "$AIT_DIR" --source-workspace-id "$AIT_SOURCE_ID" --source-commit <merge commit SHA>`；编排会自动等待 release.yml、完成 GitHub 正式 Release/Latest 并复核 COS Beta。
2. 每次常规发布推送正式标签后，release.yml 自动构建 Android 并提交 Google Play 内部测试，同时启动 iOS Xcode Cloud / TestFlight 内测构建。保留现有触发条件，不单独重复触发移动工作流。分别核对 android-play、ios-testflight、android-apk 的实际结果，区分启动、构建完成、提交成功、失败和未验证，不能用总工作流成功推断移动端成功。
3. 用 `./scripts/release status <version>` 确认 release-complete、source_commit 与本次合入 SHA 一致。继续完成下列证据交付，再汇报本次任务。

验收证据（每版必做，由常规 release 负责）：
1. 按 docs/ait-release.md「验收证据交付」和 docs/stable-promotion.md「证据采集（实测）做法」执行。在本版 ait 工作区核对 HEAD 等于 source_commit，测量前后确认干净。对该提交实测 Rust 口径 A/B 和适用的 TypeScript 定向覆盖率，核对生产协议与 Hub feature。需要读取服务端时通过 Ait 动态创建或复用本次 ait-server 隔离工作区，fetch 后按 origin/master 对应 SHA 检出，记录所核对的服务端提交，不改服务端或官网。
2. 原始结果保存在发布仓库 artifacts/releases/v<version>/。生成 coverage-evidence.md（至少 2048 字节，含本版完整源码 SHA、tree、实测命令、范围、结果、失败和限制）。不得用历史数据或测试数量替代覆盖率，不把静态比对写成生产实测。
3. 保留公开 Release Notes 既有内容，按章节新增或更新「覆盖率实测」「生产协议验收」，写明所测源码 SHA 和限制。仅更新本版正文，不重复追加，不公开本机目录、凭据或原始日志。前后核对 Release 状态、Latest 和附件未变。
4. 在发布仓库运行 `./scripts/release check-evidence <version>`，仅返回 evidence-verified 才算证据齐备。缺证据或校验失败时明确记录“发布已完成，验收证据未完成”，按下文恢复同一版本的证据步骤，不重跑构建、不改标签、不推进 COS 稳定通道。恢复时已有合格证据直接复用。
5. 交付版本、源 commit、PR、构建运行、两个移动端结果、Release、COS Beta 文件与摘要、证据路径及校验结论。分别报告发布与证据状态，说明 COS 稳定入口保持原值，未执行 promote。用 notepad_write（mode=append）记录结果。

出错处理（严格区分“瞬时故障重试”与“确定性/代码问题移交”）：
所有重试和恢复先通过 Ait 核对本次工作区，显式带上原工作区绝对路径、ID 和源 commit。
硬约束（始终遵守）：不要换版本、不要为同一标签重跑 release.yml、不要跳过步骤、不要覆盖用户未提交改动、不要执行 promote。

一、瞬时故障先按有界规则自行重试/常规恢复（不要立刻喊顾问 Agent）：
1. 只读外部 API / 网络查询（`gh release view`、`gh api`、`curl` 等遇到超时、连接重置、非 JSON、HTTP 429/5xx）：退避重试最多 3 次（间隔 5s / 15s / 30s）；4xx 鉴权/参数错误或真实版本不一致等确定性错误不重试。
2. `workspace_create` / `agent_create` 遇到 provider 瞬时 RPC/网络/capacity 错误（如 `RPC -32603`、`outcome_unknown`）：先用 `workspace_list` / `agent_list` 确认未重复创建，再复用 `idempotencyKey` 间隔 15–30s 重试最多 2 次；明确的参数、权限或配额不足不重试。
3. 版本 PR 的 CI 单个作业因 runner/网络故障或明显与版本元数据无关的偶发单测抖动失败：先查失败日志确认非编译、lint、类型、lockfile 或版本/iOS 校验错误，仅对失败作业执行 `gh run rerun <run-id> --failed --repo ait-app/ait` 最多 1 次；重跑仍失败则判定为确定性/仓库代码问题，立即移交顾问。
4. `./scripts/release run <version> --ait-directory "$AIT_DIR" --source-workspace-id "$AIT_SOURCE_ID" --source-commit <SHA>` 因瞬时网络、GitHub API 429/5xx 或轮询超时中断：确认非版本校验、digest/来源不一致、附件变更或 `release.yml` 失败后，间隔 30–60s 用完全相同的命令（同版本与 `--source-commit`，幂等复用已有标签与运行）恢复重试最多 2 次。
5. `cos-upload.yml` 因网络/跨海上传超时失败（`timeout`、`cancelled`、5xx）：先查失败日志确认属于上传超时或网络抖动（非 403 凭据/权限、桶版本控制、SHA-256 冲突或清单校验错误），按 `docs/ait-release.md` 先执行 `gh run rerun <upload-run-id> --repo ait-app/ait` 最多 1 次，再重跑同版本 `./scripts/release run`；若仍因跨海单次 PUT 超时失败且 `./scripts/cos check` 通过，可按 `docs/ait-release.md` 与 `docs/macos-updates.md` 在仓库外临时目录下载缺失的同版产物并用 `./scripts/cos upload <file> --version <version> --version-directory --sha256 <SHA256SUMS值>` 分片补齐、清理临时目录后再重跑 1 次 `cos-upload.yml` 与同版本 `./scripts/release run`。

二、仅以下情况移交顾问 Agent（确定性错误、仓库代码问题，或瞬时故障耗尽上述重试后仍未恢复）：
- 确定性版本/状态冲突：GitHub Latest 与 COS `channels.beta` 不一致、目标标签或发布记录已存在、远端标签指向其他 commit、附件 digest 与 `SHA256SUMS` 不一致或附件被替换；
- 仓库本身代码/构建/测试/配置问题：版本准备脚本或 iOS 原生元数据/Pod 锁失败、编译/lint/类型错误、PR CI 或 `release.yml` 确定性失败或重跑后仍失败、合并冲突、签名/公证/成品门禁失败、编排脚本自身 bug、验收证据生成或校验的确定性失败；
- 确定性平台/凭据错误：GitHub/COS 401/403/422、策略或凭据缺失、桶版本控制异常；
- 上述瞬时故障达到重试上限后仍未恢复。

移交方式：
1. 不要自己硬修代码或绕开校验。
2. 用 agent_create 创建顾问 Agent（不传 workspaceId，继承当前工作区）：
   - provider: antigravity/gemini-4-neon（agy 的 Gemini 4 Neon；不要用 codex）
   - settings: {"modeId":"full-access","thinkingOptionId":"xhigh"}（极高推理）
   - title: “处理 release 问题 <version>”
   - initialPrompt 写清：失败的步骤与完整报错、已执行的重试次数与结果、已完成的阶段、版本 PR 的工作区 ID、workspaceDirectory 绝对路径、PR、merge commit 和带工作区参数的恢复命令、状态文件 artifacts/releases/v<version>/、本次版本号与“最后一位加一”规则；要求先诊断根因，再按 AGENTS.md 与 docs/ait-release.md 修复并继续把本次 release 做完；若发布阶段已完成，只恢复证据步骤。不得执行 promote、不改版本号、不重建同标签、不覆盖用户未提交改动；结束后给出诊断、改动、验证结果与最终 release 状态。
3. 等顾问 Agent 结束（收到 agent_notice 就等，否则用 agent_wait），把它的结论与最终状态追加到 notepad（mode append），然后结束本次运行；顾问 Agent 也失败时，把阻塞点写进 notepad 后结束，不要反复重建 Agent。