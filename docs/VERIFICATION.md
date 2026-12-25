# FetchDock 验证说明

## 已发布版本

| 发行版 | 验证结果 | 覆盖范围 |
| --- | --- | --- |
| [Windows x64 2.0.15](https://github.com/shanhaiguanwu/FetchDock/releases/tag/FetchDock-v2.0.15) | 312 项 Python 回归通过（含 3 项模块架构护栏），默认跳过 1 项需手动启用的源码 GUI 启动测试。79 项扩展测试通过。 | 分片、恢复、桥接、请求校验、网盘模拟、模块架构与扩展逻辑。 |
| Windows x64 2.0.7 安装包 | 隔离安装后运行桌面程序，验证原生消息、HTTP 文件字节、普通 HLS、AES-128 HLS、DASH 及附带媒体工具。 | 本机服务提供的测试文件与有效媒体。 |
| Windows x64 2.0.7 自动更新 | 完整匿名下载 110,030,728 字节的安装包，SHA-256 与发布清单一致。在没有 GitHub 凭据的隔离桌面环境点击「检查更新」，显示「2.0.7 · 已是最新版本」。 | 独立仓库的公开下载地址和实际桌面检查更新。 |
| [纯浏览器版 2.0.5](https://github.com/shanhaiguanwu/FetchDock/releases/tag/FetchDock-browser-v2.0.5) | 在隔离的 Edge 158 配置中，通过原生右键菜单下载 1 个文件，再批量下载 2 个勾选的网页资源。三个文件的内容与样本一致。 | Edge 中的普通 HTTP 文件下载与批量选择。 |

## 网盘与媒体测试的边界

- 网盘适配测试加载正式扩展代码，通过模拟页面验证九个平台的选中文件读取，并通过模拟百度 API 验证取链和推送。真实网盘下载要求当前页面结构和账号权限受对应适配支持，取链时必须有有效会话。
- 普通 HTTP 文件按字节或 SHA-256 校验。格式测试使用指定扩展名的样本，验证网络下载和保存。
- HLS、DASH 和 yt-dlp 测试使用有效媒体或本机样本。结果适用于测试覆盖的清单、流和页面。

## 复跑测试

在仓库根目录运行以下命令。源码环境和可选媒体依赖见[主说明](../README.md#运行环境与可选依赖)，打包回归见[构建说明](../release/BUILD.md#测试打包结果)。

```powershell
python -m unittest discover -v
npm ci
npm test
python tools/build_cloud.py --check
```

## 历史记录

- [2.0.0 集成验证](../release/VERIFICATION-2.0.0.md)
- [2.0.1 发行验证](../release/VERIFICATION-2.0.1.md)
- [2.0.2 发行验证](../release/VERIFICATION-2.0.2.md)
- [83 种格式下载验证](FORMAT_VERIFICATION.md)
- [2.0.5 实现与验证记录](IMPLEMENTATION.md)
