# Ait 常规 release：GitHub 正式版/Latest 与 COS Beta

入口为 `./scripts/release`，工作区读取根 `config.toml`。用户说“开始 release”或“继续 release”时，常规流程自动完成 GitHub 正式 Release/Latest 和 COS Beta，随后停止。COS 稳定分发使用独立的 [promote 工作流](stable-promotion.md)。

```mermaid
flowchart LR
  A[准备版本并合入 main] --> B[标签与正式构建]
  B --> C[产物与构建来源校验]
  C --> D[GitHub 正式 Release / 更新 Latest]
  D --> E[COS 六个文件公开验证]
  E --> F[只更新 channels.beta]
  F --> G[release-complete / 停止]
```

Draft 是构建期间的中间状态。校验成功后自动以 `draft=false`、`prerelease=false`、`latest=true` 完成 GitHub 发布，再分发 COS Beta。GitHub Latest 与 COS latest/stable 独立：常规命令保留 COS 稳定清单、手动下载、官网和服务端工作区。正常流程到此为止，没有 Draft ready 暂停。

## 准备发布源码

1. 检查 ait 目录、origin、未提交改动与远端 main。保留用户改动，必要时使用独立 worktree。以 GitHub Latest 的 BUILD-INFO 实际源码为比较基线；同版本重建可能保留原标签，不能只比较标签。
2. 确定版本，统一 Cargo/npm workspaces、锁文件、本地打包版本和 CHANGELOG。当前编排使用 `X.Y.Z`；GitHub 使用正式 Release，Beta 仅指 COS 更新通道，不给同批文件改名成 `-beta.N`。
3. 即使只发桌面，也执行生产身份 Expo prebuild、锁定 CocoaPods 的安装与 `pod install --deployment`，同步并验证已提交的 iOS 元数据和本地 Pod 锁。移动端构建/商店提交仍以本次明确授权为准。
4. 按 ait 发布指南完成版本、发布脚本、desktop main build、类型和适用检查，将版本 PR 合入 main，再锁定源 commit。记录 PR 与合并提交的验证；必要时用树/文件指纹说明版本或文档改动的等价关系。

编排复验 Cargo/npm、原生版本和本地 Pod checksum，要求源码已属于 origin/main 历史，通过后才推送标签。常规流程只检查 ait 工作区；官网与服务端状态由稳定推广检查。

## 预览、运行和状态

```sh
./scripts/release plan 0.2.2
./scripts/release run 0.2.2 --source-commit <完整commit-SHA> --required-assets
./scripts/release status 0.2.2
```

版本号仅为示例。`plan` 离线预览；`run` 默认完整必需下载范围，与 `--required-assets` 相同；`status` 读取上次记录。旧 `--continue` 和三文件 `--installers-only` 已移除。

## 构建、校验与分发

1. 标签触发 ait 的 release.yml。Linux、macOS、Windows、Web 镜像及 Release 汇总通过；macOS 必须签名、公证，成品门禁通过。
2. 核对 BUILD-INFO 的源码、标签、版本和成功工作流。下载前后比对附件 ID、大小、digest、更新时间，来源变化即停止。
3. 本地备齐 10 个文件：DMG、ZIP、两份 blockmap、Linux/macOS 两个 daemon、一个 Linux DEB，以及 SHA256SUMS、BUILD-INFO、latest-mac.yml。逐项核对本地字节、大小与远端摘要；其余 checksum 列出的官方附件核对远端摘要。Windows 和多余 Linux 格式不下载，Linux DEB 不上传 COS。
4. GitHub Draft 自动公开为正式 Release 并更新 Latest；旧 Prerelease 记录取消预发布标记，已是正式 Latest 时幂等复用。通过 GitHub API 确认 draft=false、prerelease=false、Latest 指向本版，并复核附件未变；已有更新的 GitHub Latest 时停止，防止回退。
5. 顺序上传 DMG、ZIP、两份 blockmap、两个 daemon 至 COS v<version>/。同名同大小且 SHA-256 元数据一致时复用；冲突保留原对象并停止。每个文件检查匿名 HEAD、单段 Range、大小及摘要元数据。
6. 从真实 latest-mac.yml 校验 ZIP/DMG SHA-512、大小与日期，最后只更新根清单 channels.beta；保留顶层稳定版本、macos 手动下载、channels.latest 和其他字段。
7. GitHub 正式 Release/Latest、COS 文件和 Beta 清单均验证成功后记录 `release-complete`，常规流程结束。该完成条件不包含 COS 稳定清单、官网部署或服务端稳定入口验证。GitHub/AUR 等既有异步自动化单独跟进，不纳入 COS 稳定推广。

GitHub 与 COS 是独立服务，失败时可能已有部分结果公开。重跑同版本命令复核并复用已完成步骤，不移动标签，不覆盖不同内容。

## 恢复与重建

状态和产物位于 `artifacts/releases/v<version>/`，已被 Git 忽略。状态分别记录 `github_finalization`、`beta_delivery` 与 `promotion`，报告提供 `resume_command`、`finalize_command` 和独立 `promote_command`。旧 Draft/Prerelease/beta-complete 记录重跑 run 后完成 GitHub 正式版/Latest 和 COS Beta；历史继续授权不触发 COS 稳定推广。

历史三文件或九文件缓存升级为完整必需范围时，仅复用与当前远端指纹完全匹配的条目，再补齐缺失文件。

同版本从新 main 重建仍需明确要求：归档旧状态/产物，记录原标签与新源码，再手动触发 release.yml 的 tag/source_commit，保持标签不可变。构建后恢复：

```sh
./scripts/release run 0.2.2 --source-commit <重建源码完整SHA> --resume-rebuild --required-assets
```

仅接受来源匹配的手动 Release 构建；已安装同版本的用户需手动重装。

## 只 finalize GitHub

用户说“finalize release”“取消 Prerelease”或“更新 GitHub Latest”时，使用专用入口：

```sh
./scripts/release plan 0.2.2 --workflow github
./scripts/release finalize 0.2.2
```

它要求已有版本记录和标签，复核源码、构建与附件后，只将 GitHub 设为正式 Release 并更新 Latest，记录 `github-finalized`。不调用 COS（包括鉴权预检、上传和清单发布），也不操作官网或服务端。已分发的 COS Beta 结果保留，未完成的 COS 步骤不会被标为完成。GitHub 发布说明应同步真实的公开状态，测试/兼容性限制如实保留。

同版本重建的 finalize 也须传 `--source-commit <重建源码完整SHA> --resume-rebuild`。单独 finalize 不是 COS 稳定发布授权，GitHub Release/Latest 更新也不表示 COS 稳定下载已经更新。

## COS 稳定分发的边界

- 仅在用户明确要求 COS latest/stable、稳定下载入口或官网/服务端入口上线时执行 `release promote <version>`，见 [COS 稳定版推广](stable-promotion.md)。通用 release/finalize 和 GitHub Latest 更新均不进入 promote。
- COS 稳定推广前补齐当前源码覆盖率与生产协议兼容验收；测试数量和覆盖率分别报告，历史指标不当作当前结果。GitHub Release Notes 分别说明 GitHub 发布、COS Beta、COS 稳定入口和待验收事项。
- release.yml 构建时会推送 Web client 镜像，其存在不代表 ait-server 已部署。服务端独立版本与生产部署按其自己的流程管理。
- [COS 通道修复命令](macos-updates.md#仅更新-beta-通道)不改变 GitHub 状态，不能代替 GitHub finalize。
