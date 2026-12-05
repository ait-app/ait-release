# COS 稳定版推广工作流

仅在用户明确要求 COS 稳定通道（latest/stable）、手动下载或官网/服务端入口上线时执行。此流程独立于常规 release，复用 ait 工作流已镜像到 COS 的同批对象，不重新打标签或构建，不下载或上传安装包。需要本机 COS 凭据（`./scripts/cos check`）以写入稳定清单。GitHub 正式 Release/Latest 已在常规流程完成；GitHub finalize 已合入 `release run`，不进入此流程。

```mermaid
flowchart LR
  A[已有 GitHub 正式 Release] --> C[验证 COS 并发布稳定清单]
  C --> D[下载入口更新与本地检查]
  D --> E[官网 PR / CI / 合入 / Pages]
  E --> F[官网与服务端线上验证]
  F --> G[stable-complete]
```

## 入口与准备

```sh
./scripts/release plan 0.2.2 --workflow stable
./scripts/release promote 0.2.2
./scripts/release status 0.2.2
```

版本号仅为示例。旧 run --continue 已移除，普通 run 即使读取旧继续授权也只完成 GitHub 正式版/Latest 和 COS Beta。

执行 promote 前，代理完成并记录以下准备：

1. 用户明确授权 COS 稳定推广，版本不会使 COS 稳定入口回退。GitHub Latest 可以领先本次选定的 COS 稳定版本。
2. 实测当前源码的定向 Rust/适用 TypeScript 覆盖率，将源码/树指纹、命令、范围、忽略项、限制和共享证据写入 Release Notes。此内容准备由执行者负责，promote 不代替测试测量。
3. 验证本版生产协议要求。0.2.1 的中心需要完整声明六项 Hub feature，下载接口可用不能代替 Hub 验收。
4. 官网 main 与服务端 master 已同步且工作区干净，origin 匹配配置。恢复自己记录的入口修改/发布分支时保留这些修改；其他用户改动会停止。

## 自动执行

- 重新核对源码、原生元数据、标签、工作流，以及全部附件的 GitHub digest 与 SHA256SUMS（只读取三个元数据文件）。无发布记录、标签缺失、GitHub 仍为 Draft/Prerelease 时停止，先完成 run。
- 只读核对 GitHub 公开正式版与附件，不修改 Release/Latest；GitHub 已有更新版本不会阻止单独选择较早的 COS 稳定版。
- 要求 release run 已核验本版 COS beta（`beta_delivery` 为 `published-and-verified` 或 `superseded`），因为稳定清单沿用 latest-mac.yml 的 sha512，由 CI 曾对实际文件核对。
- 从公网复核 COS 六个版本对象的大小、SHA-256 元数据与单段 Range；对象缺失或不一致时停止，按报错重跑该标签的 COS 上传运行或重新启动 `cos-upload.yml`。写清单前若 ait 仍有运行中的 release.yml 或 cos-upload.yml（其 `cos-beta` 也会改写 `latest-macos.json`，与本机锁不互斥），停止并等待其结束后重跑 promote。随后由本版 latest-mac.yml 与复核过的大小生成并发布稳定清单，更新顶层手动下载和 channels.latest，保留现有 beta/其他字段。
- 更新官网全部现有文档语言的 DMG、daemon、quick-start 和内容来源，保留历史迁移链接；执行 npm ci/check/build/verify 与生成链接检查。
- 验证服务端动态入口、版本请求、登录页测试和 bundle。动态入口通常无源码变化；旧静态入口同步 URL/版本，但不能把本地构建当作生产部署。
- 创建官网发布分支和 PR，等待检查通过后按已验证 head 合入，等待对应提交的 Pages deploy 成功，再核对正式域名。保存提交/PR/部署进度供恢复。
- 验证生产 latest/stable feed、手动下载版本/跳转、DMG/ZIP/blockmap 的单段 Range（Content-Range 与 GitHub 附件大小一致）和实际登录页 bundle。清单缓存最长 60 秒；未刷新时重试，失败/超时不报告上线。
- GitHub/AUR 自动化由 ait 的既有 GitHub 流程管理，此工作流不触发 GitHub 发布或 AUR 构建。

## 完成与恢复

stable-complete 要求官网 Pages 部署和官网/服务端线上验证均成功，本地检查通过不足以完成。报告分别保存 promotion.website 与 promotion.server；GitHub 异步自动化结果独立报告。

服务端镜像发布和生产部署保留独立流程：已有动态入口可用时无需新镜像；若生产服务缺能力或静态入口需要新镜像，按 ait-server 的 release/deployment 文档发布部署，再重跑 promote 验证。

途中失败可能已切换 COS 稳定清单或合入官网 PR。重跑同版本 promote 复核并恢复；不用 run 恢复稳定部署，因为 run 完成的是 GitHub 正式版/Latest 和 COS Beta。

同版本重建沿用明确来源校验：

```sh
./scripts/release promote 0.2.2 --source-commit <重建源码完整SHA> --resume-rebuild
```

交付记录实际源码、GitHub/COS 地址和摘要、官网 PR/Pages、服务端源码与部署状态及线上验证范围。HTTP/bundle 验证不等同于浏览器渲染或生产镜像 digest 验证。
