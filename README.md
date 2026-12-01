# FetchDock

已发布的 Windows 安装包与便携版见 [GitHub Releases](https://github.com/shanhaiguanwu/FetchDock/releases)。安装包已包含 Python、tkinter 与视频工具，默认安装到 `D:\Program Files\FetchDock`。安装时可从已检测到的 Edge / Chrome 中选择浏览器，自动注册启动器并打开扩展管理页。桌面安装和自动更新见[安装说明](release/INSTALL.md)。

本机多线程下载器与网盘浏览器助手。扩展已整合 LinkSwift 的网盘适配：在网页勾选文件后点击推送，即可启动桌面下载器、获取直链并添加任务，**无需篡改猴或脚本猫**。

当前桌面版为 **2.0.7**。桌面版可搭配 Edge / Chrome 扩展使用，本地桥接仅监听 `127.0.0.1`。纯浏览器版使用浏览器的下载功能管理文件。

## 功能

- HTTP/HTTPS 多线程分块下载、断点续传、暂停与排队、限速和代理。空闲线程可接手较慢分片的未下载尾段，拆分后的区间会随断点记录保存。所有分片直接按偏移写入预分配的单个 `*.tdm.part` 文件，下载完成后只做一次重命名：没有合并阶段，大文件不需要双倍磁盘空间；2.0.4 及更早版本遗留的 `.part.N` 分片会在续传前自动迁移。
- HLS/DASH 下载；加密 HLS 可选安装 pycryptodome；转封装可选安装 ffmpeg。
- 视频站点下载可选使用 PATH 或本项目 bin/ 中的 yt-dlp 和 ffmpeg。
- 网盘适配保留百度、阿里、移动、天翼、迅雷、光鸭、夸克、UC、123 的页面取链逻辑。
- 网页资源抓取与右键下载；离线时自动启动下载器，再添加任务。扩展还可查询和控制桌面下载任务。
- Edge / Chrome 扩展可在授权后接管常见的 HTTP(S) 文件下载，桌面端确认接收后才取消浏览器任务。
- 下载请求头传递、每批最多 50 项拆包、逐项结果检查和日志脱敏。

九个平台的选中文件读取已通过 Vue/React DOM 固件验证，百度的完整取链与推送链路已通过模拟 API 验证。真实账号、平台当前接口及风控行为尚未逐一实测；这不等于九个平台均已通过在线验收。

## 下载安装

- **普通安装版**：运行安装 EXE。升级时沿用既有安装目录，可选择已检测到的 Edge 或 Chrome。
- **便携版**：完整解压便携 ZIP，直接运行 `FetchDock.exe`。设置和未完成任务保存在 `%APPDATA%\tdm_downloader`。
- **桌面配套扩展**：首次使用时，在扩展管理页加载桌面包中的整个 `browser_ext` 文件夹。使用 `browser-extension.zip` 时，选择解压后含 `manifest.json` 的文件夹。
- **纯浏览器版**：将 `browser-only.zip` 解压，打开 `edge://extensions/` 或 `chrome://extensions/`，开启开发人员模式并选择「加载解压缩的扩展」，选中含 `manifest.json` 的文件夹。右键菜单可下载链接、图片和有直接地址的媒体。点击工具栏中的扩展图标，勾选网页资源后点击「下载选中资源」。文件由浏览器下载并保存到浏览器设置的下载位置。

在项目目录运行 `powershell -File release/build-browser-only.ps1`，可单独生成纯浏览器版 ZIP 到 `.publish/artifacts`。

[Windows x64 2.0.7 下载与校验](https://github.com/shanhaiguanwu/FetchDock/releases/tag/FetchDock-v2.0.7) · [纯浏览器版 2.0.5 下载与校验](https://github.com/shanhaiguanwu/FetchDock/releases/tag/FetchDock-browser-v2.0.5) · [安装及扩展接入](release/INSTALL.md) · [Windows 打包](release/BUILD.md)

FetchDock 2.0.7 起从独立仓库检查更新。2.0.6 及更早的桌面版仍查询[旧发行页](https://github.com/shanhaiguanwu/Codex_workspace/releases)，可手动下载 2.0.7 安装包覆盖安装来切换更新来源。

[2.0.7 更新记录](release/RELEASE-2.0.7.md) · [2.0.6 更新记录](release/RELEASE-2.0.6.md) · [2.0.5 更新记录](release/RELEASE-2.0.5.md) · [2.0.4 更新记录](release/RELEASE-2.0.4.md) · [2.0.2 更新记录](release/RELEASE-2.0.2.md) · [2.0.2 验证记录](release/VERIFICATION-2.0.2.md)

## 首次部署

1. 安装带 tkinter 的 **Python 3.10 或更高版本**。基础 HTTP 下载与网盘 API 适配只使用 Python 标准库。
2. 双击本目录的 **run.bat** 启动桌面程序。命令行也可运行：

   ```powershell
   python gui.py
   # 可选：支持加密 HLS
   python -m pip install -r requirements.txt
   ```

3. Edge 地址栏输入 `edge://extensions/`（Chrome 使用 `chrome://extensions/`），开启开发人员模式，加载解压缩扩展，选择本项目 **browser_ext/** 文件夹。
4. 在本项目目录注册一次本机通信宿主：

   ```powershell
   python native_host.py --install
   ```

   启动器注册在当前用户级，无需管理员权限。同一扩展 ID 的 Edge/Chrome 可共用；移动项目目录或更换 Python 后重新注册。
5. 在扩展选项打开“自动接管浏览器下载”并授权即可启用。刷新网盘页面；若之前安装了独立 LinkSwift 用户脚本，停用旧脚本并使用扩展内置版本。

从仓库获取源码：

```powershell
git clone https://github.com/shanhaiguanwu/FetchDock.git
cd FetchDock
python gui.py
```

仓库可以匿名克隆。桌面配套扩展的代码和依赖已经提交，可直接加载 `browser_ext`。

## 日常使用

1. 在支持的网盘网页中勾选文件，点击“下载助手 → 推送到多线程下载器”，或在页面空白处右键，选择“多线程下载器 → 推送选中的网盘文件”。
2. 扩展先确认或启动 FetchDock，再获取直链并提交任务。
3. 在桌面窗口查看进度；并行数已满时自动排队。

普通网页可以右键链接/图片/媒体下载，或点击扩展图标抓取资源。不支持的平台、分享页面授权和风控仍受站点接口影响。

网盘 API 请求由现有本机启动器处理，携带相应浏览器会话和必要 UA/Referer；目标限制在当前网盘域名组内。UI 依赖均随扩展本地打包，页面状态读取与后台能力通过受限消息接口连接。

## 开发与测试

```powershell
npm ci                     # 仅开发测试需要，固定 jsdom 开发依赖
npm test                   # 浏览器逻辑、集成 DOM 与选择项固件
python -m unittest -v test_transfer test_cloud_request test_media test_updater test_refresh
python smoke_test.py       # 完整本地下载/队列/续链/代理冒烟
python segment_test.py
python tools/build_cloud.py --check
```

全格式识别、批量推送和实际下载验证见 [FORMAT_VERIFICATION.md](FORMAT_VERIFICATION.md)。安装 ffmpeg、ffprobe、yt-dlp 与测试依赖后运行 `node format_test.cjs`；如 `python` 不在 PATH，可通过 `FETCHDOCK_TEST_PYTHON` 指定解释器路径。测试使用隔离设置与本机服务，结果保存在 `.hallmark/formats-*/results.json`。

如需真实 GUI 启动联调：

```powershell
$env:TDM_TEST_NATIVE_LAUNCH = '1'
python -m unittest -v test_transfer
Remove-Item Env:TDM_TEST_NATIVE_LAUNCH
```

用例在临时设置与下载目录中启动 GUI、投递本地文件并校验内容，不访问真实网盘账号；已有用户下载器时会跳过独立启动用例。

修改上游适配源后重新生成：

```powershell
python tools/build_cloud.py
```

原始适配源保存在 LinkSwift/LinkSwift.user.js；生成文件为 browser_ext/cloud/linkswift.js。主流程保留 TDM 下载入口，原脚本的其他下载器入口和脚本管理器菜单不作为 FetchDock 的使用流程。

## 目录

```text
FetchDock/
├── gui.py / tdm_downloader.py / downloader.py
├── hls_downloader.py / dash_downloader.py / video_downloader.py
├── browser_bridge.py / native_host.py
├── cloud_request.py / cloud_policy.json
├── browser_ext/             # 可直接加载的完整扩展、依赖、测试和许可
├── LinkSwift/               # 取链适配源与来源说明，日常无需导入用户脚本
├── tools/build_cloud.py     # 可重现的扩展网盘代码生成
├── test_*.py                # 本地联调与协议测试
├── assets/ / run.bat / requirements.txt
└── LICENSE / ATTRIBUTION.md / VERIFICATION.md
```

远端 upstream/LinkSwift/ 保留此次迁移前的完整上游导入快照，以便追溯。该快照不参与 FetchDock 运行。

## 凭据、更新与限制

- 日志对签名 URL 查询参数、Cookie、Authorization 等脱敏；实际请求仍使用必要原值。
### 连接 aria2 网页客户端

保持桌面程序的「浏览器增强」开启。关闭 FetchDock 后，在 `%APPDATA%\tdm_downloader\settings.json` 中设置 `rpc_origin` 和 `rpc_secret`，再重启。前者填客户端页面的来源，例如 `https://ariang.js.org` 或本机托管页面的 `http://localhost:8080`，包含协议和端口，省略页面路径。后者填写只在本机使用的 RPC 令牌。然后在客户端选择 HTTP JSON-RPC，填写 `127.0.0.1`、桌面程序显示的端口和同一个令牌。

网页来源仅能访问 `/jsonrpc`。原生客户端与扩展仍可按原方式连接。

## 可选依赖


默认发行包**不含任何第三方运行时依赖**（见 [ADR-0001](docs/adr/0001-zero-dependency.md)）。
以下能力需要手动安装，未安装时程序照常运行，只是对应功能不可用：

| 依赖 | 启用方式 | 未安装时的行为 |
| --- | --- | --- |
| `curl_cffi` | 设置里勾选「TLS 指纹伪装」 | 使用系统默认 TLS 指纹；被 Cloudflare 等反爬拦截时给出安装提示，不回退成损坏文件 |
| `pycryptodome` | 下载需要 AES-128 解密的 HLS 媒体时自动提示 | 提示缺少依赖，不产出无法播放的文件 |

源码版安装方式：

```
pip install curl_cffi
```

`curl_cffi` 用于模拟浏览器 TLS 指纹，绕过按指纹识别客户端的站点。它**不在发行包内**，
也不随安装程序分发。

## 文件与日志位置

- 未完成任务保存在 `%APPDATA%/tdm_downloader/tasks.json`；断点元数据也可能保存原始 URL。它们未加密，请勿原样分享或提交仓库。
- 不上传 .native-host、node_modules、缓存、下载文件和本机账号设置；.native-host 在每台机器上注册时生成。
- API 会话令牌只在页面内存中缓存；扩展仅持久化非敏感外观设置。浏览器原有 Cookie 仍由浏览器保存。
- 安装包版通过原目录升级并自动重载支持该功能的扩展。若旧扩展尚不支持自动重载，升级后手动重载一次。源码版更新后需重新加载扩展并刷新网页。
- HF 自动续链：添加 `https://huggingface.co/用户/仓库/resolve/版本/文件路径` 或对应 `blob` 文件页地址即可；也支持 datasets/spaces 文件地址。程序保留原版本和路径，签名地址过期后自动重新取链并沿用原任务、分片，重启后仍可恢复，无需配置续链命令。
- 普通下载入口自动续链：给出的下载链接若通过 HTTP 跳转到临时地址，程序会保存最初入口。临时地址过期后重新访问最初链接，校验服务器返回的新地址，并从已有分片继续；入口也保存在任务和断点元数据中。新地址必须实际响应正确的 Range 区间，仅声明 `Accept-Ranges` 不会被当作可续传。
- 已配置的续链命令优先使用；未返回有效地址时再尝试原始入口。只有临时直链、缺少原始入口记录的旧任务无法反推出来源，可在“更换下载地址”中补充最初的入口，验证通过后继续下载并保存该入口。
- 只有临时 CDN 地址且没有 HF 来源记录时，不按文件名猜测仓库。未知来源或续链失败会保留已有分片，按桌面提示换址，或暂停后使用“更换下载地址”；点击继续后在后台校验大小、可比较的强 ETag 和 Range 能力，失败时保留原地址与分片。再次从扩展推送仍会新增任务，不会自动更新旧任务。
- HF 私有／受限文件仍需有效权限与请求头；自动续链不会重新登录。未提供可比较内容指纹的站点仅能做大小、Range 等校验，手动换址须确认确为同一文件；不同内容不能混用旧分片。
- 本项目为本机工具，不是远程多用户下载服务器。

## 来源与许可

FetchDock 的网盘功能基于 [LinkSwift](https://github.com/hmjz100/LinkSwift)，作者 **hmjz100、油小猴**及贡献者。原始导入与历史保留在仓库中。依赖版本、作者和完整来源见 [ATTRIBUTION.md](ATTRIBUTION.md) 与 [browser_ext/THIRD_PARTY.md](browser_ext/THIRD_PARTY.md)。

包含 LinkSwift 衍生代码的组合项目按 **AGPL-3.0-or-later** 分发；许可证见 [LICENSE](LICENSE)。第三方 MIT 依赖保留各自版权与许可证。测试范围和已知限制见 [VERIFICATION.md](VERIFICATION.md)。
