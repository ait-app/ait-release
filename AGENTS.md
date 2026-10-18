# Ait 发布工作区

本仓库管理 Ait 的跨仓库 release。开始发布、准备版本、上传国内镜像或更新下载链接时，先读本文件；COS 首次配置与命令见 [docs/cos.md](docs/cos.md)。

发布 ait 正式桌面版本或恢复发布链路时，读取 [Ait 发布编排](docs/ait-release.md)，使用 `./scripts/release plan|run|status <version>`。顺序为 ait Release → 下载并校验 DMG 与独立 daemon 归档 → 草稿转为正式版 → 等待 ait CI 更新 COS 与 GitHub `latest` Release → 验证两处最新版文件。官网与 ait-server 登录页使用固定的最新版链接，发版时不修改这两个仓库。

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

1. 明确本次组件、版本和发布范围。ait 与 ait-server 版本独立；以实际远端、标签和发布记录确定版本。
2. 对涉及的每个仓库检查 `git status --short --branch` 和 `git remote -v`，核对上表目录与远端。保留已有未提交改动，获取远端状态后确定源 commit。默认分支从远端确认；当前 ait、ait-web 为 `main`，ait-server 为 `master`。
3. 读取组件自己的发布入口，以该仓库当前流程和验证要求执行：
   - ait：`.github/workflows/release.yml`、`scripts/release-version.mjs`、`scripts/verify-release-version.mjs`；历史报告在 `docs/reports/releases/`。桌面发布与 Android、iOS 发布分别选择对应工作流。
   - ait-server：`docs/release.md`、`.cnb.yml`；部署另读 `docs/deployment.md`。CNB 标签流水线负责创建 Release 和附件，按文档要求执行。
   - ait-web：`README.md` 与 `package.json` 中的检查、构建、验证命令。
4. 先完成并验证发布产物，再将草稿转为正式版；COS 与 GitHub `latest` Release 由 ait 的 `release-latest.yml` 在转正式时更新，编排验证其结果。
5. 交付时列出各组件版本、源 commit、Release/流水线地址、COS 同步工作流地址、DMG 与两个独立 daemon 归档的 SHA-256，以及 COS 与 GitHub 最新版链接的验证结果。

## 平台访问

- GitHub：使用现有 `gh` 登录，先运行 `gh auth status`。跨仓库命令显式传 `--repo ait-app/ait` 或 `--repo ait-app/ait-web`，例如 `gh release view <tag> --repo ait-app/ait`。
- 腾讯 CNB：在配置的 ait-server 工作区使用 `cnb`，复用用户在该目录准备的登录配置。用本仓库 `./scripts/cnb-api` 自动读取工作区并加载可选的 `.env.cnb`；先执行 `./scripts/cnb-api check` 实际验证 Release 读取。登录状态用 `cnb status`，未登录由用户在该目录终端执行 `cnb login`。出现缺少 `repo-release:r` 的 403 时按 [CNB 授权说明](docs/cnb.md) 配置 API 令牌。命令显式传 `--repo ait-app/ait-server`，具体参数先看 `cnb <module> <tool> --help`。
- 腾讯云 COS：正式版由 ait CI 上传，凭据为 ait 仓库 Secrets `COS_SECRET_ID`、`COS_SECRET_KEY`。手动补传或排查使用本仓库 `./scripts/cos`；目标唯一配置是 `config/cos.json`，凭据使用 COS 环境变量或本仓库 `.env.cos`，先 `./scripts/cos check` 再上传。
- 凭据通过本机交互命令配置；日志和交付材料只记录配置状态、错误码与请求 ID。`.env.cos`、token 和签名 URL 中的认证参数留在本地。

## 下载入口

以下入口使用不带版本号的固定链接，发版时不修改；改动链接结构时一起核对：

- ait-web 的 `src/lib/site.ts`（`product.macDmgMirror`）、`src/pages/[lang]/download.astro`、中英文 `content/docs/*/platforms.md`：COS `Ait-macos-arm64.dmg`。
- ait-web 的中英文 `content/docs/*/daemon.md`：GitHub `releases/download/latest/Ait-daemon-<平台>.tar.gz`、同名 COS 对象与 `releases/download/latest/SHA256SUMS`。
- ait-server 的 `web/src/views/LoginView.vue`：COS `Ait-macos-arm64.dmg`。

带版本号的 Release 只放带版本号的文件；固定文件名由 ait 的 `scripts/release-latest/common.py` 统一约定，并由同目录的 `cos.py`（COS 对象）与 `github_latest.py`（GitHub `latest` Release）发布。

## COS 上传约定

带版本号对象沿用命名 `Ait-<version>-<platform>.<ext>`，最新版对象为 `Ait-macos-arm64.dmg`、`Ait-daemon-<平台>.tar.gz`，都位于桶根目录，URL 由 `config/cos.json` 推导。最新版对象只由 ait CI 覆盖。用明确版本的 GitHub Release 产物，并将其 SHA-256 与该 Release 的 `SHA256SUMS` 核对。`./scripts/cos upload <file> --version <version> --dry-run` 可离线预览。

同名同大小且 SHA-256 元数据一致时复用已有对象；存在不同内容或缺少校验元数据时停止，保留已有对象。每个对象按顺序上传，避免同名产物并发发布。只在实际上传与公开 URL 验证完成后报告镜像可用。
