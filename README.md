# Ait release 工作区

管理 ait、ait-server、ait-web 的发布协作。AI 开始任务时读取 [AGENTS.md](AGENTS.md)，其中记录仓库目录、平台入口和下载链接维护位置。

首次使用复制工作区配置：

```sh
cp config.toml.example config.toml
```

编辑 `config.toml` 的 `[workspaces]` 即可调整三个仓库的位置。模板 [config.toml.example](config.toml.example) 默认使用同级目录；也支持绝对路径、`~/` 和含空格的目录。相对路径以 `config.toml` 所在目录为基准，与命令运行时的当前目录无关。发布编排和 CNB 入口统一读取该文件，缺失或配置错误会给出提示。`config.toml` 已被 Git 忽略，本仓库只维护示例模板。

ait 正式版的完整链路见 [发布编排](docs/ait-release.md)：准备 GitHub Draft → 下载并校验安装文件与独立 daemon 归档 → 暂停等待继续 → finalize GitHub Release → 上传 COS 版本目录并验证下载 → 最后发布 macOS JSON 清单 → 更新并验证 ait-web（含独立 daemon 文档）→ 更新并验证 ait-server 登录页下载入口。

```sh
./scripts/release plan 0.2.0
./scripts/release run 0.2.0 --source-commit <完整commit-SHA> --required-assets
./scripts/release status 0.2.0
# 用户明确继续后：
./scripts/release run 0.2.0 --continue
```

版本号仅为示例。`plan` 离线预览；`run` 默认停在已校验的 Draft，`--continue` 执行正式发布及后续步骤。继续授权会保存，后续失败可用同版本 `run` 恢复。最终生成官网入口修改并验证服务端动态入口；旧静态服务端入口也会同步修改。随后分别提交并合入默认分支；官网部署、服务端镜像发布和生产部署的实际完成状态分别记录。

准备桌面版本时也需同步已提交的 iOS 原生元数据与本地 Pod 锁文件。`run` 从锁定源码检查原生版本、build number、本地 Pod 版本及 checksum，全部通过后才推送标签；具体步骤与 Node、Ruby、锁定 CocoaPods 的要求见 [准备发布源码](docs/ait-release.md#准备发布源码)。

COS 的固定入口是 `./scripts/cos`，目标配置在 [config/cos.json](config/cos.json)。首次使用请按 [COS 设置说明](docs/cos.md) 创建发布子用户、绑定权限并在本机配置密钥。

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
