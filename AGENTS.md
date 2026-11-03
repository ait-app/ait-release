# Ait 发布工作区

本仓库管理 Ait 的跨仓库 release。开始发布、准备版本、上传国内镜像或更新下载链接时，先读本文件；COS 首次配置与命令见 [docs/cos.md](docs/cos.md)。

发布 ait 正式桌面版本、同步 COS 镜像或下载入口，或恢复上述链路时，读取 [Ait 发布编排](docs/ait-release.md)，使用 `./scripts/release plan|run|status <version>`；准备 Draft 时使用 `--required-assets`，按文档下载本次桌面/COS 必需产物、一种 Linux 安装包及校验元数据，不下载 Windows 或多余 Linux 格式。默认 `run` 在 GitHub Release 为 Draft 且附件校验完成后暂停；用户明确继续后，执行 `run <version> --continue`，复用已校验产物，依次 finalize GitHub Release → 上传并验证 COS 版本目录 → 最后发布并验证 `latest-macos.json` → 更新并验证 ait-web → 更新并验证 ait-server 登录页下载入口。每次桌面 release 都核对这两个仓库的入口；官网与服务端生产部署状态分别报告。

## 仓库与目录

各项目工作区以本仓库根目录的 `config.toml` 为准。首次使用复制 [config.toml.example](config.toml.example) 为 `config.toml`，修改 `[workspaces]` 下的路径；支持绝对路径和 `~/`，相对路径以配置文件所在目录为基准。开始跨仓库操作前先读取该配置。

| 项目 | 工作目录 | 远端 | 用途 |
| --- | --- | --- | --- |
| ait-realease | `.` | `git@github.com:ait-app/ait-realease.git` | 发布协调、COS 工具与配置 |
| ait | `workspaces.ait` | `git@github.com:ait-app/ait.git` | 客户端、daemon、版本及 GitHub Release |
| ait-server | `workspaces.ait-server` | `https://cnb.cool/ait-app/ait-server` | 服务端、CNB Release、镜像及部署清单 |
| ait-web | `workspaces.ait-web` | `git@github.com:ait-app/ait-web.git` | `ait-app.com` 官网、文档、下载链接 |

解析配置后，进入对应目录或用 `git -C <目录>` 执行仓库操作。改动前读取目标仓库及目标子目录的 `AGENTS.md`。本发布工具的配置、凭据和产物目录均相对本仓库根目录定位；`config.toml` 为本机配置，已被 Git 忽略。

## 开始一次 release

默认发布范围为 ait 桌面、COS、ait-web 和 ait-server 下载入口。只有用户对本次发布明确要求 iOS 或 Android 时，才执行对应移动端构建与提交；通用 release 请求和历史移动端发布安排不构成授权。

1. 明确本次组件、版本和发布范围。ait 与 ait-server 版本独立；以实际远端、标签和发布记录确定版本。每次准备 ait 版本（包括仅桌面发布）均按 [发布编排的源码准备](docs/ait-release.md#准备发布源码) 同步已提交的 iOS 原生元数据和本地 Pod 锁文件，校验通过后再打标签；移动端构建与提交仍以本次明确授权为准。
2. 对涉及的每个仓库检查 `git status --short --branch` 和 `git remote -v`，核对上表目录与远端。保留已有未提交改动，获取远端状态后确定源 commit。默认分支从远端确认；当前 ait、ait-web 为 `main`，ait-server 为 `master`。
3. 读取组件自己的发布入口，以该仓库当前流程和验证要求执行：
   - ait：`.github/workflows/release.yml`、`scripts/release-version.mjs`、`scripts/verify-release-version.mjs`；历史报告在 `docs/reports/releases/`。桌面发布与 Android、iOS 发布分别选择对应工作流。
   - ait-server：`docs/release.md`、`.cnb.yml`；部署另读 `docs/deployment.md`。CNB 标签流水线负责创建 Release 和附件，按文档要求执行。
   - ait-web：`README.md` 与 `package.json` 中的检查、构建、验证命令。
4. 先完成并验证发布产物，再上传 COS；公开下载检查成功后，使用上传命令输出的 URL 同步 ait-web 与 ait-server 登录页的 URL 和显示版本。跨仓库改动分别检查 diff、验证、提交并合入各自默认分支。
5. 交付时列出各组件版本、源 commit、Release/流水线地址、DMG 与两个独立 daemon 归档的 COS URL 与 SHA-256，以及两个下载入口的验证结果。ait-server 入口必须列出源码提交或 PR 合入状态、包含更新的镜像发布状态、生产部署与线上验证状态；官网部署单独报告。仅在对应线上验证成功后标记该入口已上线。

## 平台访问

- GitHub：使用现有 `gh` 登录，先运行 `gh auth status`。跨仓库命令显式传 `--repo ait-app/ait` 或 `--repo ait-app/ait-web`，例如 `gh release view <tag> --repo ait-app/ait`。
- 腾讯 CNB：在配置的 ait-server 工作区使用 `cnb`，复用用户在该目录准备的登录配置。用本仓库 `./scripts/cnb-api` 自动读取工作区并加载可选的 `.env.cnb`；先执行 `./scripts/cnb-api check` 实际验证 Release 读取。登录状态用 `cnb status`，未登录由用户在该目录终端执行 `cnb login`。出现缺少 `repo-release:r` 的 403 时按 [CNB 授权说明](docs/cnb.md) 配置 API 令牌。命令显式传 `--repo ait-app/ait-server`，具体参数先看 `cnb <module> <tool> --help`。
- 腾讯云 COS：统一使用本仓库 `./scripts/cos`；目标唯一配置是 `config/cos.json`。凭据使用 COS 环境变量或本仓库 `.env.cos`。先 `./scripts/cos check`，再执行上传。
- 凭据通过本机交互命令配置；日志和交付材料只记录配置状态、错误码与请求 ID。`.env.cos`、token 和签名 URL 中的认证参数留在本地。

## 下载入口

更新国内 macOS DMG 入口时，核对以下位置的版本、文件名与 URL；文件路径相对配置中对应的项目工作区：

- ait-web 的 `src/lib/site.ts`：`product.macDmgMirror.url` 与 `version`。
- ait-web 的 `src/pages/[lang]/download.astro`：macOS 主下载按钮使用 `product.macDmgMirror.url`。
- ait-web 的 `content/docs/zh/platforms.md` 与 `content/docs/en/platforms.md`。
- ait-server 的 `web/src/views/LoginView.vue`：动态入口使用 `/v1/downloads/macos` 和 `/v1/downloads/macos/latest`，版本随根 COS JSON 更新；每次验证源码、登录页测试及 bundle 中的两个接口。旧静态入口仍同步 DMG URL 与可见版本。

独立 daemon 归档 `Ait-<version>-daemon-linux-x64.tar.gz`、`Ait-<version>-daemon-macos-arm64.tar.gz` 与 DMG 同批上传 COS。其下载入口为 ait-web 的 `content/docs/zh/daemon.md` 与 `content/docs/en/daemon.md`：表格中的 GitHub 与 COS 链接、`VERSION=` 和 `v<version>` 标签一起同步；该文档的版本独立于 DMG 入口记录。

在以上仓库搜索本次旧文件名，确认相关入口都已处理。服务端内的 `web/` 是 ait-server 前端，官网项目使用配置中的 ait-web 工作区。

## COS 上传约定

正式编排将 DMG、ZIP、生成的 blockmap 与独立 daemon 上传到 `v<version>/`，文件名与 GitHub Release 一致；保留旧版本目录。所有文件公开下载验证成功后，最后更新桶根目录 `latest-macos.json`。清单由真实 `latest-mac.yml` 生成，保留摘要、大小和日期，将更新资源路径改为 `files/v<version>/<filename>`；详见 [macOS 更新清单](docs/macos-updates.md)。用明确版本的 GitHub Release 产物，并将其 SHA-256 与该 Release 的 `SHA256SUMS` 核对。`./scripts/cos upload <file> --version <version> --version-directory --dry-run` 可离线预览。

版本目录文件同名同大小且 SHA-256 元数据一致时复用已有对象；存在不同内容或缺少校验元数据时停止，保留已有对象。每个对象按顺序上传，避免同名产物并发发布。只在实际上传与公开 URL 验证完成后报告镜像可用。
