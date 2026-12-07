# 国内镜像源清单（实测）

- **实测日期**：2026-12-07
- **实测环境**：Windows，`curl` 与 `Invoke-WebRequest`
- **用途**：[ADR-0004](adr/0004-mirror-failover.md) 映射表的数据来源

状态说明：**200** = 可直接使用；**401** = v2 API 未带 token 的正常应答，服务在线；
**403/404/502** = 不可用；**DNS** = 域名已不存在。

## 一、可用于「任意文件 URL」的镜像（映射表候选）

只有这一类能直接替换用户给的具体下载地址。`mirror_source.MIRROR_MAP` 收录前三行。

| 原站 | 镜像入口 | 实测 | 变换方式 |
| --- | --- | --- | --- |
| `huggingface.co` | `https://hf-mirror.com` | 200，真实文件下载成功 | 替换主机名 |
| `github.com` | `https://gh-proxy.com` | 200，完整拉取 10.9 MB / 3.49 s | 前缀：`https://gh-proxy.com/<原URL>` |
| `raw.githubusercontent.com` | `https://gh-proxy.com` | 同上 | 前缀 |
| `objects.githubusercontent.com` | `https://gh-proxy.com` | 同上 | 前缀 |
| `github.com`（备选） | `https://ghfast.top` | 200，7.4 MB / 15.0 s，偏慢 | 前缀 |
| `registry.npmjs.org` | `https://registry.npmmirror.com` | 200 | 替换主机名 |

### 已失效的 GitHub 反代（禁止写入配置）

| 域名 | 实测 |
| --- | --- |
| `hub.fastgit.org` | DNS 不存在 |
| `mirror.ghproxy.com` | DNS 不存在 |
| `gitclone.com` | 502 |
| `kkgithub.com` | 404 |
| `bgithub.xyz` | 403 |
| `ghproxy.net` | 15 s 仅 156 KB，不实用 |

## 二、Docker Hub 镜像

| 入口 | 实测 |
| --- | --- |
| `https://dockerproxy.net` | 200 |
| `https://docker.1ms.run` | 401（在线，可用） |
| `https://docker.m.daocloud.io` | 401（在线，可用） |
| `https://hub.rat.dev` | 401（在线，可用） |
| `https://dockerpull.org` | 404（不可用） |
| `https://docker.1panel.live` | 403（不可用） |
| `https://mirror.ccs.tencentyun.com` | 连接超时 |

## 三、综合镜像站（包管理器生态，不用于文件 URL 替换）

| 镜像站 | 探测通过 | 覆盖生态 |
| --- | --- | --- |
| `https://mirrors.huaweicloud.com/` | 43/50 | 最全：APT/YUM/Alpine/Arch、CTAN、CRAN、Gradle、Composer、PyPI、npm、Homebrew、Android SDK、MacPorts、openEuler/Anolis/Deepin/Raspbian/Termux、GNU、kernel.org、Blender、LibreOffice、Wireshark、Apache、Maven、PyTorch wheels、Anaconda、Docker-CE、K8s、Flutter、Dart pub、rust-static、MSYS2、Cygwin、FreeBSD、OpenWrt、Julia、HuggingFace |
| `https://mirrors.aliyun.com/` | 28/50 | APT/YUM/Alpine、CRAN、Gradle、RubyGems、PyPI、Homebrew、openEuler/Anolis/Deepin/Raspbian/Termux、GNU、VLC、Blender、LibreOffice、Wireshark、Apache、Maven、Docker-CE、K8s、MSYS2、Cygwin、OpenWrt、HuggingFace |
| `https://mirrors.cloud.tencent.com/` | 28/50 | APT/YUM/Alpine/Arch/Fedora、CTAN、CRAN、Gradle、Node.js、RubyGems、Composer、PyPI、npm、Homebrew、MacPorts、openEuler、Raspbian、Termux、GNU、LibreOffice、Maven、Docker-CE、K8s、MSYS2、Cygwin、OpenWrt |

### 高校镜像站（本次实测几乎全部不可用）

| 站点 | 实测 |
| --- | --- |
| 清华 TUNA `pypi.tuna.tsinghua.edu.cn` | 403 限流页 |
| 中科大 `pypi.mirrors.ustc.edu.cn` | 403 限流页 |
| 北外 `mirrors.bfsu.edu.cn` | 403 限流页 |
| 南大 `mirrors.nju.edu.cn` | 200 可用（唯一通过） |

高校站对 IP 与 UA 限流严格，自动化下载会随机失败。**不得写入默认配置。**

## 四、npmmirror 二进制镜像（99 个上游）

`https://registry.npmmirror.com/-/binary/` 代理了 99 个国外 CDN 目录，覆盖下载器
最常卡住的场景：

- 浏览器与驱动：`electron`、`electron-nightly`、`chrome-for-testing`、`chromedriver`、
  `edgedriver`、`geckodriver`、`operadriver`、`chromium-browser-snapshots`、`firefox`
- 自动化测试：`playwright`、`cypress`、`selenium`、`saucectl`
- 运行时与工具链：`node`（含 nightly/rc/unofficial-builds）、`bun`、`deno`、`python`、
  `python-build-standalone`、`npm`、`node-sass`、`swc`、`prisma`、`pkg-fetch`、
  `electron-builder-binaries`
- 原生模块预编译：`canvas`、`sharp`、`sqlite3`、`grpc-tools`、`onnxruntime`、
  `protobuf`、`node-gyp` 相关
- 其他：`ffmpeg-builds`、`git-for-windows`、`minikube`、`tensorflow`、`sentry-cli`、
  `nwjs`、`atom`

## 五、语言包管理器（各客户端协议专用）

| 生态 | 推荐入口 | 实测 |
| --- | --- | --- |
| PyPI | `https://mirrors.aliyun.com/pypi/simple/` | 200 / 3.1 s |
| PyPI | `https://repo.huaweicloud.com/repository/pypi/simple/` | 200 / 0.5 s |
| PyPI | `https://mirrors.cloud.tencent.com/pypi/simple/` | 200 / 3.2 s |
| npm | `https://registry.npmmirror.com` | 200 |
| npm | `https://mirrors.huaweicloud.com/repository/npm/` | 200 |
| Go | `https://goproxy.cn` | 200 |
| Rust | `https://rsproxy.cn` | 200 / 0.5 s |
| Maven | `https://maven.aliyun.com/repository/public` | 200 |
| Maven | `https://mirrors.cloud.tencent.com/nexus/repository/maven-public/` | 200 |
| NuGet | `https://mirrors.huaweicloud.com/repository/nuget/v3/index.json` | 200 / 0.16 s |
| Composer | `https://mirrors.aliyun.com/composer/` | 200 |
| RubyGems | `https://mirrors.aliyun.com/rubygems/` | 200 |
| Gradle | `https://mirrors.aliyun.com/gradle/` | 200 |
| Node.js | `https://mirrors.aliyun.com/nodejs-release/` | 200 |

## 六、AI 模型

| 平台 | 入口 | 实测 |
| --- | --- | --- |
| HuggingFace | `https://hf-mirror.com` | 200，真实文件下载成功 |
| ModelScope | `https://www.modelscope.cn` | 200，API 正常 |

## 七、没有镜像的站点

以下类型**无法**通过镜像加速，映射表不应覆盖：

- 网盘直链（百度、阿里、夸克、UC、123、天翼、移动等）——链接带时效签名，
  镜像无法代理；
- 商业软件官方安装包（JetBrains、Adobe、VS Code 官方渠道）；
- GitHub 代码库**没有**全量镜像，`git clone` 大仓库仍不稳定，只有下载反代；
- 任何带 `Authorization` / 签名参数 / Cookie 鉴权的私有资源。

## 维护提示

新增映射前必须实测，并确认：

1. 入口返回 200 且能下载**真实文件**（不是错误页）；
2. 变换后路径、查询串、片段均保留；
3. 候选集总数不超过 `mirror_source.MAX_CANDIDATES`（4）；
4. 已失效或限流的入口从映射表移除，并更新本文件。
