# FetchDock

FetchDock 是 Windows 多线程下载器，支持下载队列、断点续传和自动续链。桌面配套扩展可从 Edge 或 Chrome 推送链接、网页资源和网盘文件。纯浏览器版提供右键下载和网页资源批量下载，由浏览器管理任务和保存位置。

## 桌面版功能

- HTTP/HTTPS 多线程分块下载、断点续传、暂停与排队、限速和代理。空闲线程可接手较慢分片的未下载尾段，拆分后的区间会随断点记录保存。所有分片直接按偏移写入预分配的单个 `*.tdm.part` 文件，下载完成后只做一次重命名：没有合并阶段，大文件不需要双倍磁盘空间；2.0.4 及更早版本遗留的 `.part.N` 分片会在续传前自动迁移。
- HLS 和 DASH 下载。Windows 发行包内置 AES-128 HLS 解密依赖、FFmpeg、ffprobe 和 yt-dlp。
- 源码运行时，视频站点下载使用 `bin/` 或 `PATH` 中的 yt-dlp 和 FFmpeg。
- 网盘适配保留百度、阿里、移动、天翼、迅雷、光鸭、夸克、UC、123 的页面取链逻辑。
- 网页资源抓取与右键下载；离线时自动启动下载器，再添加任务。扩展还可查询和控制桌面下载任务。
- Edge / Chrome 扩展可在授权后接管常见的 HTTP(S) 文件下载，桌面端确认接收后才取消浏览器任务。
- 下载请求头传递、每批最多 50 项拆包、逐项结果检查和日志脱敏。
- 桌面「批量导入」可一次粘贴多行链接，预览文件名和保存位置，检查队列及历史中的重复提示后勾选入队。

网盘测试覆盖九个平台的模拟页面选中文件读取，以及百度模拟 API 的取链和推送流程。真实网盘下载取决于当前页面、账号权限和有效会话。[验证范围](docs/VERIFICATION.md)

## 下载安装

| 下载项 | 用途 | 安装方式 |
| --- | --- | --- |
| [Windows x64 2.0.16](https://github.com/shanhaiguanwu/FetchDock/releases/tag/FetchDock-v2.0.16) | 桌面多线程下载器 | 运行 `windows-x64-setup.exe`，或完整解压 `windows-x64-portable.zip` 后运行 `FetchDock.exe`。 |
| [桌面配套扩展 2.0.16](https://github.com/shanhaiguanwu/FetchDock/releases/download/FetchDock-v2.0.16/FetchDock-2.0.16-browser-extension.zip) | 右键推送、网盘取链和自动接管 | 搭配桌面版运行。加载安装目录中的 `browser_ext`，或加载扩展 ZIP 解压后含 `manifest.json` 的文件夹，再按[扩展说明](browser_ext/安装说明.md)连接桌面程序。 |
| [纯浏览器版 2.0.11](https://github.com/shanhaiguanwu/FetchDock/releases/tag/FetchDock-browser-v2.0.11) | 右键下载 HTTP(S) 链接、图片和有直接地址的媒体，批量下载勾选的网页资源 | 解压 `browser-only.zip`。在 `edge://extensions/` 或 `chrome://extensions/` 开启开发人员模式，选择「加载解压缩的扩展」，选中包含 `manifest.json` 的文件夹。 |

使用纯浏览器版批量下载时，点击工具栏上的扩展图标，勾选资源后点击「下载选中资源」。可以在浏览器的下载列表查看进度。

Windows 安装、覆盖升级及 SHA-256 校验见[安装说明](release/INSTALL.md)。纯浏览器版的 SHA-256 列在其发布说明中。自行构建见[打包说明](release/BUILD.md)。

FetchDock 2.0.7 起从独立仓库检查更新。2.0.6 及更早的桌面版仍查询[旧发行页](https://github.com/shanhaiguanwu/Codex_workspace/releases)，可手动下载最新安装包覆盖安装来切换更新来源。

[2.0.16 更新记录](release/RELEASE-2.0.16.md) · [2.0.15 更新记录](release/RELEASE-2.0.15.md) · [2.0.14 更新记录](release/RELEASE-2.0.14.md) · [2.0.13 更新记录](release/RELEASE-2.0.13.md) · [2.0.12 更新记录](release/RELEASE-2.0.12.md) · [2.0.11 更新记录](release/RELEASE-2.0.11.md) · [2.0.10 更新记录](release/RELEASE-2.0.10.md) · [2.0.9 更新记录](https://github.com/shanhaiguanwu/FetchDock/releases/tag/FetchDock-v2.0.9) · [2.0.8 更新记录](release/RELEASE-2.0.8.md) · [2.0.7 更新记录](release/RELEASE-2.0.7.md) · [2.0.6 更新记录](release/RELEASE-2.0.6.md) · [2.0.5 更新记录](release/RELEASE-2.0.5.md) · [2.0.4 更新记录](release/RELEASE-2.0.4.md) · [2.0.2 更新记录](release/RELEASE-2.0.2.md) · [2.0.2 验证记录](release/VERIFICATION-2.0.2.md)

## 从源码运行

1. 安装带 tkinter 的 Python。本文的源码运行与构建命令使用已验证的 Windows x64 Python 3.13。
2. 克隆仓库并运行桌面程序。

   ```powershell
   git clone https://github.com/shanhaiguanwu/FetchDock.git
   cd FetchDock
   python gui.py
   ```

3. Edge 地址栏输入 `edge://extensions/`（Chrome 使用 `chrome://extensions/`），开启开发人员模式，加载解压缩扩展，选择本项目 **browser_ext/** 文件夹。
4. 在本项目目录注册一次本机通信宿主：

   ```powershell
   python native_host.py --install
   ```

   启动器注册在当前 Windows 用户。移动项目目录或更换 Python 后重新注册。
5. 在扩展选项打开“自动接管浏览器下载”并授权即可启用。刷新网盘页面；若之前安装了独立 LinkSwift 用户脚本，停用旧脚本并使用扩展内置版本。

桌面配套扩展的构建产物已提交，可直接加载 `browser_ext`。

## 日常使用

1. 在支持的网盘网页中勾选文件，点击“下载助手 → 推送到多线程下载器”，或在页面空白处右键，选择“FetchDock → 推送选中的网盘文件”。
2. 扩展先确认或启动 FetchDock，再获取直链并提交任务。
3. 在桌面窗口查看进度；并行数已满时自动排队。

普通网页可以右键链接/图片/媒体下载，或点击扩展图标抓取资源。不支持的平台、分享页面授权和风控仍受站点接口影响。

网盘 API 请求由现有本机启动器处理，携带相应浏览器会话和必要 UA/Referer；目标限制在当前网盘域名组内。UI 依赖均随扩展本地打包，页面状态读取与后台能力通过受限消息接口连接。

## 开发与测试

```powershell
npm ci                     # 仅开发测试需要，固定 jsdom 开发依赖
npm test                   # 浏览器逻辑、集成 DOM 与选择项固件
python -m unittest discover -v
python -m tests.smoke_test # 完整本地下载/队列/续链/代理冒烟
python -m tests.segment_test
python tools/build_cloud.py --check
```

Python 回归包含模块架构护栏（目录边界、兼容导出与大文件行数预算）。全格式识别、批量推送和实际下载验证见[格式验证记录](docs/FORMAT_VERIFICATION.md)。安装 ffmpeg、ffprobe、yt-dlp 与测试依赖后运行 `node tests/format_test.cjs`。使用 `FETCHDOCK_TEST_PYTHON` 可指定解释器路径。测试使用隔离设置和本机服务，结果保存在 `.hallmark/formats-*/results.json`。

如需真实 GUI 启动联调：

```powershell
$env:TDM_TEST_NATIVE_LAUNCH = '1'
python -m unittest -v tests.test_transfer
Remove-Item Env:TDM_TEST_NATIVE_LAUNCH
```

用例在临时设置与下载目录中启动 GUI、投递本地文件并校验内容，不访问真实网盘账号；已有用户下载器时会跳过独立启动用例。

修改上游适配源后重新生成：

```powershell
python tools/build_cloud.py
```

取链适配源位于 `upstream/LinkSwift-adapter/LinkSwift.user.js`，生成文件位于 `browser_ext/cloud/linkswift.js`。扩展菜单使用 FetchDock 的任务提交入口。

## 目录

```text
FetchDock/
├── fetchdock/               # 桌面源码、图标与网盘请求策略
│   ├── download/            # 下载核心：探测、检查点、分段调度、执行与生命周期
│   └── ui/                  # 界面模块：侧栏、队列、任务、桥接、镜像、主题与对话框
├── browser_ext/             # 可直接加载的扩展和扩展测试
├── tests/                   # 桌面回归、冒烟和格式联调
├── docs/                    # 验证、架构和来源说明
├── release/                 # Windows 打包与发布
├── tools/                   # 网盘适配构建和开发工具
├── upstream/                # LinkSwift 适配源与上游快照
└── run.bat、gui.py、tdm_downloader.py、native_host.py  # 启动入口
```

`upstream/LinkSwift/` 保留原始导入快照，扩展构建使用 `upstream/LinkSwift-adapter/`。

模块分层、兼容门面与架构护栏见[模块架构](docs/ARCHITECTURE.md)。

## 连接 aria2 网页客户端

保持桌面程序的「浏览器增强」开启。关闭 FetchDock 后，在 `%APPDATA%\tdm_downloader\settings.json` 中设置 `rpc_origin` 和 `rpc_secret`，再重启。前者填客户端页面的来源，例如 `https://ariang.js.org` 或本机托管页面的 `http://localhost:8080`，包含协议和端口，省略页面路径。后者填写只在本机使用的 RPC 令牌。然后在客户端选择 HTTP JSON-RPC，填写 `127.0.0.1`、桌面程序显示的端口和同一个令牌。

网页来源仅能访问 `/jsonrpc`。原生客户端与扩展仍可按原方式连接。

## 运行环境与可选依赖

普通 HTTP(S) 下载和桌面界面使用 Python 标准库与 tkinter。Windows 安装包和便携包内置 Python、tkinter、`pycryptodome` 和媒体工具。对应版本和许可证见[发行组件清单](release/THIRD_PARTY.md)。

| 运行方式 | 额外能力 | 准备方式 |
| --- | --- | --- |
| 源码运行 | AES-128 加密 HLS | 执行 `python -m pip install -r requirements.txt`。 |
| 源码运行 | 媒体转封装和视频站点下载 | 将 FFmpeg、ffprobe 和 yt-dlp 放入项目 `bin/` 或加入 `PATH`。 |
| Windows 发行包 | 可选的 TLS 后端 | 默认使用标准库 TLS。勾选「TLS 指纹伪装」时，FetchDock 离线安装随包提供的组件并启用。取消勾选后，新请求恢复标准库 TLS。 |
| 源码运行 | 可选的 TLS 后端 | 为运行 FetchDock 的解释器安装 `curl_cffi`，再在界面开启「TLS 指纹伪装」。 |

## 本机文件与凭据

- 设置和未完成任务分别保存在 `%APPDATA%\tdm_downloader\settings.json` 和 `tasks.json`。未完成任务及断点记录可含原始 URL 和请求头，分享前应移除凭据。
- 日志对签名 URL 查询参数、Cookie 和 Authorization 脱敏。下载请求使用站点需要的原始值。
- `.native-host/`、`.publish/` 和 `.hallmark/` 分别存放本机注册、发布构建和验证产物。项目的 `.gitignore` 已忽略这些本地目录。
- API 会话令牌只在页面内存中缓存；扩展仅持久化非敏感外观设置。浏览器原有 Cookie 仍由浏览器保存。
- 安装包版通过原目录升级并自动重载支持该功能的扩展。若旧扩展尚不支持自动重载，升级后手动重载一次。源码版更新后需重新加载扩展并刷新网页。

## 断点续传与换址

- HF 自动续链：添加 `https://huggingface.co/用户/仓库/resolve/版本/文件路径` 或对应 `blob` 文件页地址即可；也支持 datasets/spaces 文件地址。程序保留原版本和路径，签名地址过期后自动重新取链并沿用原任务、分片，重启后仍可恢复，无需配置续链命令。
- 普通下载入口自动续链：给出的下载链接若通过 HTTP 跳转到临时地址，程序会保存最初入口。临时地址过期后重新访问最初链接，校验服务器返回的新地址，并从已有分片继续；入口也保存在任务和断点元数据中。新地址必须实际响应正确的 Range 区间，仅声明 `Accept-Ranges` 不会被当作可续传。
- 已配置的续链命令优先使用；未返回有效地址时再尝试原始入口。只有临时直链、缺少原始入口记录的旧任务无法反推出来源，可在“更换下载地址”中补充最初的入口，验证通过后继续下载并保存该入口。
- 只有临时 CDN 地址且没有 HF 来源记录时，可在桌面提示中手动换址，或暂停任务后打开「更换下载地址」。点击继续后会校验大小、可比较的强 ETag 和 Range 能力，失败时保留原地址与分片。
- 普通 HTTP/HTTPS 任务也可选「从浏览器重新取链」。在配套扩展中只推送同一个文件，再回到桌面点「校验并继续」。FetchDock 会先核对已有分片，成功后在原任务中继续下载。无法复用同一地址的强 ETag 时，会重新读取已保存的字节进行对比，因此大文件的校验可能需要一些时间。
- HF 私有／受限文件仍需有效权限与请求头；自动续链不会重新登录。未提供可比较内容指纹的站点仅能做大小、Range 等校验，手动换址须确认确为同一文件；不同内容不能混用旧分片。
- 本项目为本机工具，不是远程多用户下载服务器。

## 来源与许可

FetchDock 的网盘功能基于 [LinkSwift](https://github.com/hmjz100/LinkSwift)，作者 **hmjz100、油小猴**及贡献者。原始导入与历史保留在仓库中。依赖版本、作者和完整来源见[来源说明](docs/ATTRIBUTION.md)与[扩展第三方许可](browser_ext/THIRD_PARTY.md)。

包含 LinkSwift 衍生代码的组合项目按 **AGPL-3.0-or-later** 分发，许可证见 [LICENSE](LICENSE)。第三方 MIT 依赖保留各自版权与许可证。测试范围见[验证说明](docs/VERIFICATION.md)。
