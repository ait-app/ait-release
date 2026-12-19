# COS 配置与上传

## 固定上传入口

在本仓库根目录执行 `./scripts/cos`。它优先使用本仓库 `.venv`，从任何当前目录调用都能找到固定配置与凭据。

目标由 [config/cos.json](../config/cos.json) 管理，固定目标为：

- 存储桶：`ait-release-1251719274`。
- 地域：`ap-shanghai`（上海）。
- 对象前缀：空；正式编排额外使用 `v<version>/` 目录。
- 公开域名：`public_base_url` 为 `https://download.aitapp.cn`，绑定到同一存储桶。上传校验、版本目录链接、`latest-macos.json` 的公开检查与 `macos.cos_url` 都使用它。COS 默认域名 `ait-release-1251719274.cos.ap-shanghai.myqcloud.com` 仍可读取同一对象，但拒绝公开下载 APK/IPA（`DownloadForbidden`），新链接不再使用。
- 示例 URL：`https://download.aitapp.cn/v<version>/Ait-<version>-macos-arm64.dmg`。

`upload --version-directory` 上传带版本号的安装文件及伴随文件。`publish-macos` 是唯一可覆盖根目录 `latest-macos.json` 的入口：先复核版本目录文件，再从本次 builder 清单生成真实元数据并公开验证。完整顺序、服务端路由与首次上线配置见 [macOS 更新清单](macos-updates.md)。GitHub 的 `latest-mac.yml` 与 `SHA256SUMS` 保留在 Release，供生成和校验使用。

常规 release 的 COS Beta 上传和 `channels.beta` 更新由 ait 的 `cos-upload.yml`（`cos-beta` 作业，使用 ait 仓库 Secrets `COS_SECRET_ID`/`COS_SECRET_KEY`）完成；本机凭据用于 promote 写稳定清单和手工兜底。手工只更新 COS Beta 时，使用 `publish-macos <产物目录> --version <版本> --channel beta`；它仅修改 `channels.beta`，保留稳定版版本、DMG 入口和 `channels.latest`。省略 `--channel` 仍按稳定版发布。

## 第一次准备腾讯云凭据

以下步骤由有权限管理该桶的腾讯云账号在浏览器完成。

1. 打开 [CAM 用户列表](https://console.cloud.tencent.com/cam)，进入「用户 → 用户列表 → 新建用户 → 自定义创建」。建立名为 `ait-release-uploader` 的子用户，启用编程访问；此工具只需要 API 访问。
2. 进入「策略 → 新建自定义策略 → 按策略语法创建」，选择空白模板，把本仓库 [config/cos-upload-policy.json](../config/cos-upload-policy.json) 的完整内容粘贴进去，命名为 `ait-release-cos-upload`。创建后关联到刚建的子用户。策略仅授予本桶配置/分块读取、`Ait-*` 和 `v*/Ait-*` 的上传/续传及公有读 ACL 设置，以及根目录 `latest-macos.json` 的读写。使用旧策略时需更新同一份策略后重试；工具不会修改 CAM 权限。
3. 打开该子用户详情的「API 密钥」页签，点击「新建密钥」，保存生成的 `SecretId` 与 `SecretKey`。SecretKey 只在创建时展示，建议同时存入你的密码管理器。
4. 回到本机终端，执行下节的 `configure` 命令并粘贴密钥。永久密钥的 `COS_TOKEN` 直接回车。输入不会回显，也不进入 shell 命令历史。

官方操作说明：[创建子账号并授权](https://cloud.tencent.com/document/product/598/54458)、[子账号 API 密钥管理](https://cloud.tencent.com/document/product/598/37140)、[通过策略语法创建自定义策略](https://cloud.tencent.com/document/product/598/80789)。策略依据 [COS API 授权策略指引](https://cloud.tencent.com/document/practice/436/31923)、[高级上传授权说明](https://cloud.tencent.com/document/product/436/112224) 和 [COS 支持 CAM 的业务接口](https://cloud.tencent.com/document/product/598/69901)。

## 本机设置

```sh
# 在本发布工作区根目录执行
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
./scripts/cos configure
./scripts/cos check
```

`configure` 原子写入 `.env.cos`，文件权限为 `600`；再次运行可更换密钥。依赖版本固定在 `requirements.txt`。

`check` 是只读操作，核验鉴权、桶版本控制状态与分块列表读取。返回 `read-access-ok` 表示这些检查通过，写入权限要在首次真实上传时验证。

自动化环境可直接注入 `COS_SECRET_ID`、`COS_SECRET_KEY`、可选的 `COS_TOKEN`。只要任一 COS 环境变量存在，就使用完整的环境变量组，避免与本地文件中的临时 token 混用。使用本地配置前，应清除过期的同名环境变量。

也可以复制 [.env.cos.example](../.env.cos.example) 手动填写并设置 `chmod 600 .env.cos`。文件格式为三项 `KEY=value`，支持引号与注释，内容不作为 shell 执行。临时凭据需同时填写三项。另一个本地文件可用 `--env-file /绝对路径/凭据文件` 指定，其优先级仍低于环境变量。

## 上传发布产物

下面的 `0.2.0` 仅演示命令格式，执行时替换为本次实际版本。先从指定的 GitHub Release 获取文件及 `SHA256SUMS`：

```sh
gh release download v0.2.0 --repo ait-app/ait \
  --pattern Ait-0.2.0-macos-arm64.dmg --pattern SHA256SUMS \
  --dir artifacts/v0.2.0
```

离线预览，不读取密钥、不联网：

```sh
./scripts/cos upload artifacts/v0.2.0/Ait-0.2.0-macos-arm64.dmg \
  --version 0.2.0 --version-directory --dry-run
```

核对预览中的 SHA-256 与下载的 `SHA256SUMS` 中该文件的值，再上传；也可加 `--sha256 <SHA256SUMS中的值>` 让工具在上传前强制比对：

```sh
./scripts/cos upload artifacts/v0.2.0/Ait-0.2.0-macos-arm64.dmg \
  --version 0.2.0 --version-directory
```

独立 daemon 归档使用同一入口，文件名为 `Ait-<version>-daemon-linux-x64.tar.gz` 与 `Ait-<version>-daemon-macos-arm64.tar.gz`，同样先从该 Release 下载并核对 `SHA256SUMS`。正式发布时由 ait 的 cos-upload.yml 自动依次上传 DMG、ZIP、两份 blockmap 与两个归档，全部验证后最后发布 beta 清单；[发布编排](ait-release.md) 只从公网复核，无需手动执行。

成功时输出 `uploaded` 或 `already-present`、完整 URL、大小和 SHA-256。将这些信息记入本次发布报告，并按 [AGENTS.md](../AGENTS.md) 更新对应下载链接。

## 校验、重试与权限

- 使用腾讯云官方 Python SDK，HTTPS、请求重试和 16 MiB 分块并发上传；每块启用 MD5 传输校验。上传后核对对象大小、SHA-256 元数据，并检查匿名 HEAD，以及单段 Range GET 返回的状态、Content-Range 和首字节。这些检查不等同于重新下载整包计算 SHA-256。
- 同名文件已有相同大小及 SHA-256 元数据时跳过上传并检查公开地址。冲突或旧对象缺少元数据时停止，保留已有文件。
- 版本目录文件的简单上传和分块完成请求均带 `x-cos-forbid-overwrite: true`。COS 对启用版本控制的桶不保证此头生效，因此本入口在发现启用/暂停版本控制时停止。工具只读取配置；已有桶设置需要由维护者核查。
- 网络失败后用原命令重试。SDK 会尝试复用可续传分块；已经完成的对象会通过重复上传检查。每次只运行一个针对同名对象的上传任务。
- 新对象设置 `public-read`，仅向匿名用户开放读取；已有相同对象复用其现有权限并检查公开下载。上传后匿名检查出现 403，表示对象可能已上传，但当前链接无法作为公开下载使用。由桶维护者检查针对下载对象的读取策略，确认公开地址可用后再更新官网。
- `403`：核对密钥所属账号与策略绑定、地域、对象路径；`SignatureDoesNotMatch`：核对整组密钥和本机时间；临时凭据过期：刷新整组三项再重试。日志只输出状态码、错误码和请求 ID。

此配置只涉及 COS。GitHub 使用 `gh auth status` 检查现有登录；CNB 在 [Ait 创建的 ait-server 工作区](cnb.md)使用 `cnb status`，复用用户在该目录准备的登录配置，需要时在该目录的本机终端执行 `cnb login`。

官方接口说明：[Python 上传对象](https://cloud.tencent.com/document/product/436/65820)、[查询对象元数据](https://cloud.tencent.com/document/product/436/65828)、[分块完成与防覆盖头](https://cloud.tencent.com/document/product/436/7742)。
