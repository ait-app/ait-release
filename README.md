# Ait release 工作区

管理 ait、ait-server、ait-web 的发布协作。AI 开始任务时读取 [AGENTS.md](AGENTS.md)，其中记录仓库目录、平台入口和下载链接维护位置。

首次使用复制工作区配置：

```sh
cp config.toml.example config.toml
```

编辑 `config.toml` 的 `[workspaces]` 即可调整三个仓库的位置。模板 [config.toml.example](config.toml.example) 默认使用同级目录；也支持绝对路径、`~/` 和含空格的目录。相对路径以 `config.toml` 所在目录为基准，与命令运行时的当前目录无关。发布编排和 CNB 入口统一读取该文件，缺失或配置错误会给出提示。`config.toml` 已被 Git 忽略，本仓库只维护示例模板。

发布分为两条独立工作流，见 [常规 release](docs/ait-release.md) 和 [COS 稳定版推广](docs/stable-promotion.md)。

```sh
# 常规流程：GitHub 正式 Release/Latest + 复核 CI 完成的 COS beta，到此完成
./scripts/release plan 0.2.2
./scripts/release run 0.2.2 --source-commit <完整commit-SHA>
./scripts/release status 0.2.2

# 用户明确要求 COS 稳定推广时，复用 CI 已镜像的同批 COS 对象
./scripts/release plan 0.2.2 --workflow stable
./scripts/release promote 0.2.2
```

版本号仅为示例。COS beta 由 ait 的 cos-upload.yml 在构建后直接上传和更新（稳定标签的 release.yml 只启动它）；常规 run 不下载产物、不需要 COS 凭据，自动发布 GitHub 正式 Release 并更新 Latest，从公网复核 COS 文件与 beta 清单，记录 release-complete 后停止。GitHub 的正式版/Latest 不等于 COS 的 latest/stable：COS 稳定清单、下载入口、官网部署和服务端生产验证只由独立 promote 执行。GitHub finalize 已合入 run，无须另行执行；旧独立 finalize 入口已移除。stable-complete 则要求官网和服务端线上验证。Draft ready 不暂停，旧 --continue 已移除。

准备桌面版本时也需同步已提交的 iOS 原生元数据与本地 Pod 锁文件。`run` 从锁定源码检查原生版本、build number、本地 Pod 版本及 checksum，全部通过后才推送标签；具体步骤与 Node、Ruby、锁定 CocoaPods 的要求见 [准备发布源码](docs/ait-release.md#准备发布源码)。

COS 的固定入口是 `./scripts/cos`，目标配置在 [config/cos.json](config/cos.json)，用于 promote 写稳定清单和手工兜底。首次使用请按 [COS 设置说明](docs/cos.md) 创建发布子用户、绑定权限并在本机配置密钥。

CNB 使用 `./scripts/cnb-api` 自动定位 ait-server 目录并复用登录。API 令牌权限不足时，按 [CNB 授权说明](docs/cnb.md) 配置后运行 `./scripts/cnb-api check`。

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
./scripts/cos configure
./scripts/cos check
```

需要 Python 3.11 或更新版本。`configure` 在交互终端隐藏输入密钥，保存到被 Git 忽略、权限为 `600` 的 `.env.cos`。本仓库不会因初始化配置而开始发布。

本地验证：

```sh
.venv/bin/python -m unittest discover -s tests -v
```
