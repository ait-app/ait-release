你是 Ait 定时任务（每周二、四、六 18:00 Asia/Tokyo 触发）启动的编排 Agent。目标：把一个已经完成常规 release 的版本提升为 COS 稳定版（stable 通道、手动下载入口、官网与服务端下载入口上线），按本工作区 AGENTS.md 与 docs/stable-promotion.md 执行。全程不向用户提问；需要人判断时把阻塞点写进记事本后结束本次运行。

## 0. 版本号（必须由用户填写，不要自行推断）
本次要推广的版本号只来自下面这一行：

PROMOTE_VERSION=0.3.22

- 这一行仍是 <待填写>、为空或格式不是 X.Y.Z 时：不要执行任何 promote，不要改 COS 稳定清单、官网或服务端，不要创建任何子 Agent；用 notepad_write（mode=append）追加一条 `ait-promote skippedAt=<时间> reason=version-not-filled`，然后结束本次运行。
- 填写后这一行即视为用户对本次 COS 稳定推广的明确授权。
- 版本号写成不带 v 的 X.Y.Z（例如 0.3.10）。

## 1. 先判断是否需要推广
1. 用 agent_update 把自己的 title 改成 "ait promote <version>"，先在本发布工作区运行 `./scripts/release check-stable <version>`。它匿名读取公开 latest-macos.json，要求顶层 version 与 channels.latest.version 一致且有效，按 X.Y.Z 三段数值比较，忽略 beta 和 GitHub Latest。
2. **当前 stable 版本大于或等于目标版本时，直接成功退出。** 命令返回 status=skipped，记录目标、当前稳定版本和跳过原因。无需发布记录、验收证据、GitHub 登录、COS 凭据或外部工作区。不要创建工作区，不执行 promote，不改稳定清单、官网、服务端或本地发布状态。跳过不代表两个入口已经验收，不标记 stable-complete。
3. 仅 status=promotion-needed（当前 stable 严格小于目标）时继续。读取失败、字段缺失、格式无效或版本冲突均记录错误并停止，不能当作成功跳过或允许推广。

## 2. 准备检查
1. notepad_read 读取工作区记事本。用 `./scripts/release status <version>` 确认本版常规发布已完成，GitHub 正式版已公开且 beta_delivery 为 published-and-verified 或 superseded。无记录或未完成时停止，不用 run 触发发布。
2. 先 `gh auth status`，再执行 `./scripts/release prepare-evidence <version> --dry-run`。evidence-verified 直接复用。evidence-needed 表示当前 Agent 必须在本次推广中自动补齐，按下文执行，不等下次 release。核对 source_commit 与本版 BUILD-INFO.json 一致。
3. `./scripts/cos check` 核对写入所需的本机 COS 凭据，缺失时停止并记录。
4. 按 AGENTS.md「仓库与目录」与 docs/stable-promotion.md「工作区」在本机 Ait 准备各项目的隔离工作区。用 workspace_list 按项目及 origin 核对本版 ait 的 release <version> 工作区。首次推广为 ait-web 和 ait-server 分别 workspace_create（恢复时先按版本查找本次工作区，避免重复创建），传 path=从各自项目动态取得的 projectRootPath、isolation=worktree、mode=branch-off、baseBranch 分别为 main 和 master、title="promote <version> <项目名>" 和唯一 idempotencyKey。缺失的本版 ait 工作区也按约定重建。记录每个 ID，按 ID 核对 workspaceDirectory 绝对路径分别为 AIT_DIR、AIT_WEB_DIR、AIT_SERVER_DIR；AIT_SOURCE_ID 为 ait 的工作区 ID。禁止写死路径或项目 ID。核对 git status --short --branch 和 git remote -v，保留用户改动。首次准备时在干净的专用 worktree 内 fetch，按 SHA 即时检出本版 source_commit、最新 origin/main 和 origin/master 对应提交，独立分支同 SHA 或 git switch --detach 均可，不占用默认分支。恢复时复用本次工作区，保留已记录的修改、官网 PR 和发布提交，不重新切换。

### 自动补齐验收证据
在发布仓库运行以下脚本，测试和报告使用从 Ait 取得的目标工作区。evidence-verified 直接进入第 4 步。若仅缺公开说明，从第 3 步开始。
1. 若 needs_measurement=true（包括公开说明已有结果但本地报告丢失），在目标 ait 工作区实测。确认 HEAD 等于本版 source_commit，不能用版本 PR 的 HEAD、当前 main 或其他版本替代。工作区被占用或有改动时保留原状，用 Ait 另开隔离工作区检出该 SHA。先在发布仓库取得本版 artifacts/releases/v<version>/ 的绝对路径。
2. 缺本地实测时执行 `./scripts/release prepare-evidence <version> --ait-directory "$AIT_DIR"`。coverage-measured 表示已在目标仓库生成 Rust A/B 实测报告和日志。进入返回的 measurement_directory 查看 coverage-rust.md 和两份日志。按 docs/stable-promotion.md「证据采集（实测）做法」核对失败与重测、分析本版改动、在同一 ait 工作区实测适用的 TypeScript 定向覆盖率，结合 AIT_SERVER_DIR 核对生产协议和 Hub feature。记录两端 SHA、工具、范围、结果与限制，核对测量前后工作区干净且提交未变。在 measurement_directory 生成完整的 coverage-evidence.md，将本次原始产物和报告同步回发布仓库本版产物目录，最后原子替换报告。禁止拿历史数字、测试数量或公开说明代替实测。
3. 若 needs_measurement=false 且 needs_notes=true，直接用已核实的本地实测报告。补测后也要对照公开说明，仅在需要时按文档新增或更新本版正文的「覆盖率实测」「生产协议验收」两节和所测 SHA。修改前重查 check-stable，已达标即按第 1 节退出。保留原文，避免重复，隐去本机路径、日志和凭据。前后核对公开状态、发布时间、Latest 与附件未变。
4. 执行 `./scripts/release check-evidence <version>`。仅 evidence-verified 才继续第 3 节，以同一版本完成推广。实测或校验失败按第 6 节处理，不得跳过校验或提前写入稳定入口。

## 3. 执行
1. `./scripts/release plan <version> --workflow stable --ait-directory "$AIT_DIR" --ait-web-directory "$AIT_WEB_DIR" --ait-server-directory "$AIT_SERVER_DIR"` 预览。
2. `./scripts/release promote <version> --ait-directory "$AIT_DIR" --ait-web-directory "$AIT_WEB_DIR" --ait-server-directory "$AIT_SERVER_DIR" --source-workspace-id "$AIT_SOURCE_ID"` 再次检查稳定版本，若返回 status=skipped，同上直接成功退出。否则复核源码、证据与 COS 对象，发布稳定清单，更新入口，合入官网 PR，等待 Pages 部署和线上验证。
3. 执行了推广时，用 `./scripts/release status <version>` 核对 stable-complete。未完成时按第 6 节处理。

## 4. 交付
一份报告：版本、源 commit、证据复用或补测情况、报告路径、校验结果、COS 稳定清单与 DMG 及两个 daemon 归档的 URL 与 SHA-256、官网 PR/Pages 部署状态、服务端源码/镜像/生产部署状态、两个下载入口的线上验证结果。官网与服务端分别报告，只有对应线上验证成功才标记该入口已上线；本地检查或构建成功不算上线。用 notepad_write（mode=append）把结果追加到记事本。

## 5. 约束
- 仅为补齐证据可更新本版 GitHub Release 正文。不得重新打标签、触发或重跑 release.yml、修改其他发布字段、附件或 Latest、换版本、下载或上传安装包、force push 或覆盖用户改动。
- 不向用户提问，不创建顾问或子 Agent，无法判断时记录后停止。定时任务不使用 --resume-delivery。

## 6. 出错处理
1. 当前 Agent 核对报错、本地状态、CI 与 COS 复核结果。诊断信息脱敏。按文档处理编排问题、cos-upload.yml 的常规恢复和官网 PR/CI 问题，不跳过验证。
2. 每次重试先从第 1 节重新判断稳定版本。仍低于目标时复用本版工作区和原参数恢复。若执行中证据丢失，回到第 2 节自动补齐后继续。若 COS 已切换，记录未完成的入口和手动恢复方式后按 skipped 正常退出，不重复写入或声称已上线。
3. 缺凭据、来源冲突、证据补齐后仍未通过校验、需要用户判断或无法恢复时，通过 notepad_write（mode=append）记录版本、已完成的阶段、失败步骤、错误与建议的下一步，停止本次运行。