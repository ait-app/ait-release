# macOS COS 目录与更新清单

ait 的 `cos-upload.yml`（`cos-beta` 作业）上传并验证 COS 文件后只发布根 JSON 的 beta 通道；常规 `release run` 公开 GitHub 正式 Release、更新 GitHub Latest 并从公网复核这些结果；独立 `release promote` 才更新 COS 稳定清单、手动下载和生产入口。GitHub finalize 已包含在常规 run 中，不需要另行执行。文件名和字节与明确标签的 GitHub Release 一致，保留旧版本目录供已安装客户端获取旧 blockmap。

```text
latest-macos.json
v<version>/
├── Ait-<version>-macos-arm64.dmg
├── Ait-<version>-macos-arm64.zip
├── Ait-<version>-macos-arm64.zip.blockmap
├── Ait-<version>-macos-arm64.dmg.blockmap
├── Ait-<version>-daemon-linux-x64.tar.gz
└── Ait-<version>-daemon-macos-arm64.tar.gz
```

DMG 供手动下载安装，ZIP 供 macOS 自动更新。当前 ait 工作流生成两份 blockmap，CI 同时上传、编排同时复核它们。上传对象设置 `public-read`；版本文件保留不可覆盖校验。凭据及 CAM 策略见 [COS 配置](cos.md)。

## 清单来源与发布顺序

1. CI 从本次 Draft Release 下载上述文件与 `SHA256SUMS`、`latest-mac.yml`，逐项核对 SHA-256。本仓库编排不下载安装包，用 GitHub API digest 与 `SHA256SUMS` 核对，并只读取 `SHA256SUMS`、`BUILD-INFO.json`、`latest-mac.yml`。
2. CI 上传版本目录的文件；每个对象核对大小与 SHA-256 元数据、匿名 HEAD，以及单段 Range GET 的首字节和 Content-Range。编排随后独立复核匿名 HEAD、大小、SHA-256 元数据与单段 Range。
3. 读取真实 builder 清单，验证版本、ZIP 存在、每个更新文件的 SHA-512 与大小、顶层兼容摘要和 releaseDate。示例清单中的摘要与大小不能用作发布数据。
4. 生成根 JSON：常规 run 仅更新 `channels.beta`，保留顶层稳定版本、macos 和 latest；promote 才更新顶层 `version`、两个 DMG URL 和 `channels.latest`。通道保留 builder 字段，将资源 URL 与兼容 path 改为 `files/v<version>/<filename>`，保留其他通道/自定义字段并阻止目标通道版本回退。
5. 所有文件都可下载后，最后覆盖根目录 `latest-macos.json`，设置 `Content-Type: application/json`、`Cache-Control: no-cache`、`public-read`。核对公开 JSON 字节、大小、摘要和响应头；CI 只写 beta 通道；稳定推广由本仓库 promote 写 latest 通道并继续更新官网与服务端下载入口。常规 run 读取公开 JSON，确认 beta 通道与本版 latest-mac.yml 一致，在 GitHub 正式版/Latest 和 COS Beta 均验证通过后完成。

`files/` 是 AIT Server 的路由前缀，COS 对象路径中没有这一层。安装文件不可覆盖，只有固定根 JSON 是可变指针；CI 用 `release-cos-manifest` 并发组串行写清单，本工作区 promote 另持本机全局锁。上传后失败可重试，旧版本目录保持可用。

常规恢复是重跑 ait 的 COS 上传运行（`gh run rerun <upload-run-id> --repo ait-app/ait`），或对已有 Release 重新启动 `gh workflow run cos-upload.yml --repo ait-app/ait --ref main -f tag=vX.Y.Z`。以下本地命令仅作手工兜底，需要先自行下载本版原始校验文件与全部 macOS 安装文件到目录（`release run` 不再下载它们；版本仅为示例）：

```sh
./scripts/cos publish-macos artifacts/releases/v0.2.0 --version 0.2.0
```

该命令重新校验本地字节、所有公开安装文件，再读取现有根清单并保留其他通道，最后发布。生成的真实 JSON 保存在本次产物目录供复核。

### 仅更新 beta 通道

常规 release 由 CI 完成此步骤。需要手工将已验证的 `X.Y.Z` 构建提供给 beta 用户时，先按上文上传并验证全部版本文件，再执行：

```sh
./scripts/cos publish-macos artifacts/releases/v0.2.1 --version 0.2.1 --channel beta
```

该命令只更新根清单中的 `channels.beta`，保留顶层 `version`、`macos`、`channels.latest` 和其他字段；因此稳定版自动更新、手动 DMG 下载与官网入口保持原版本。发布前必须已有稳定版入口，beta 通道也不允许回退到比现有 beta 更旧的版本。默认 `--channel latest` 的行为不变，仍会同步更新稳定版入口。

此操作不改变 GitHub Release 的 Draft/公开状态，也不修改官网或部署服务端。发布后验证 `/api/v1/updates/macos/beta-mac.yml` 返回目标版本，并比对 `latest-mac.yml`、`stable-mac.yml`、手动下载版本/跳转保持不变。地域分流仍可能指向固定标签的 GitHub URL；GitHub 仍为 Draft 时，该来源未向匿名用户公开，需在交付报告中区分实际验证过的 COS 路径与 GitHub 路径。

## 服务端与客户端接入

服务端需先发布并部署下载/更新接口，启用 `DOWNLOADS_ENABLED=true`，准备实际 GeoIP Country 数据库及可信代理链。服务器的清单缓存最长 60 秒。完整上线流程依照 ait-server 的 `docs/downloads.md` 与 `docs/deployment.md`；涉及未合入的实现时先保留用户工作区，并明确报告接口尚未上线。

客户端 macOS generic feed 应使用 `https://aitapp.cn/api/v1/updates/macos/` 和 `useMultipleRangeRequest: false`，并保留 GitHub 发布。旧客户端内嵌的 GitHub provider 不会因发布 COS JSON 自动改变；需要新的客户端构建配置。切换 feed 前先验证服务端接口，分别记录当前安装包 feed 与服务端上线状态。

发布后检查（清单更新后允许服务端最多 60 秒刷新）：

```sh
curl -fsS https://download.aitapp.cn/latest-macos.json | python3 -m json.tool
curl -fsS https://aitapp.cn/api/v1/downloads/macos/latest
curl -I https://aitapp.cn/api/v1/downloads/macos
curl -fsS https://aitapp.cn/api/v1/updates/macos/latest-mac.yml
```

还应检查 `files/v<version>/<ZIP或blockmap文件名>` 的 GET/HEAD 返回 307 到本版 COS 或固定 GitHub URL，跟随后可得到单段 Range 206。下载接口和清单接口的实际返回结果写入交付报告；404/503 时不能报告自动更新已上线。

对象权限和请求头依据：[COS ACL](https://cloud.tencent.com/document/product/436/30752)、[自定义 Headers](https://cloud.tencent.com/document/product/436/13361)、[PUT Object](https://cloud.tencent.com/document/product/436/7749)。
