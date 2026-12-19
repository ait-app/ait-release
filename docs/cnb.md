# CNB 登录与 API 权限

按[工作区约定](../AGENTS.md#仓库与目录)在 Ait 为 ait-server 新建本次隔离工作区（`baseBranch=master`），或复用本次任务已有的 ait-server 工作区。将 Ait 返回的 `workspaceDirectory` 绝对路径作为 `AIT_SERVER_DIR`，每次检查或转发命令时显式传入。`./scripts/cnb-api` 在加载令牌前核对 worktree 根目录和远端 `https://cnb.cool/ait-app/ait-server`，并在该工作区运行 CNB。`configure` 只保存本机凭据，无需项目路径。

## 检查实际访问

```sh
./scripts/cnb-api --ait-server-directory "$AIT_SERVER_DIR" check
```

该命令只读取一条 Release 记录。`cnb status` 检查登录状态，Release API 请求还会校验令牌权限。若返回 `403`、`errcode: 10023` 和 `Missing required scopes: repo-release:r`，说明登录有效，但当前令牌缺少 Release 读取权限。

当前安装的 `cnb login --help` 没有 scope 参数，单纯重复登录不能保证增加 API 权限。官方支持使用环境变量 `CNB_TOKEN` 提供另一个访问令牌；本工作区通过被 Git 忽略的 `.env.cnb` 向 CLI 注入该变量。

## 配置具有 Release 权限的令牌

1. 在 CNB「个人设置 → 访问令牌 → 添加访问令牌」创建 `ait-release-api`，使用范围选择指定仓库 `ait-app/ait-server`，设置合适的到期时间。
2. 授权范围选择 `repo-release`。本工作区先以只读权限 `repo-release:r` 验证访问；若需要由本机创建标签或修改 Release，再授予读写权限 `repo-release:rw`。服务端默认发布流程仍由标签流水线创建 Release。
3. 创建后，在本机交互终端执行：

   ```sh
   # 在本发布工作区根目录执行
   ./scripts/cnb-api configure
   ./scripts/cnb-api --ait-server-directory "$AIT_SERVER_DIR" check
   ```

`configure` 隐藏输入并原子保存令牌到 `.env.cnb`，权限为 `600`。再次运行可更换令牌。令牌只通过子进程环境传入 CLI，不进入命令行参数或输出。

`./scripts/cnb-api` 会优先沿用进程中已有的 `CNB_TOKEN`，其次读取 `.env.cnb`；两者都没有时沿用 CNB CLI 原有的 OAuth 登录。CLI 自身若运行于 CodeBuddy/WorkBuddy 环境，可能优先使用该环境提供的凭据。遇到权限不符时同时核对实际凭据来源。

配置后可以转发原生命令，例如：

```sh
./scripts/cnb-api --ait-server-directory "$AIT_SERVER_DIR" releases list-releases --repo ait-app/ait-server
./scripts/cnb-api --ait-server-directory "$AIT_SERVER_DIR" releases get-release-by-tag --repo ait-app/ait-server --tag v0.2.0
```

示例版本只说明参数格式。其他 API 的权限以 `cnb <模块> <命令> --help` 和实际任务为准；在本机终端之外创建、推送或部署版本时，继续遵循目标仓库的发布流程。

官方说明：[访问令牌](https://docs.cnb.cool/zh/guide/access-token.html)、[CLI 鉴权](https://docs.cnb.cool/zh/develops/cnb-cli.html)、[OAuth 可授权范围](https://docs.cnb.cool/zh/oauth/developer.html)。
