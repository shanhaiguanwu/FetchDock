# LinkSwift 适配源与来源

FetchDock 已将网盘适配整合进 browser_ext/，日常使用无需篡改猴或脚本猫，也无需导入本目录用户脚本。部署见 [主 README](../README.md) 与 [扩展说明](../browser_ext/安装说明.md)。

本目录保存由 LinkSwift 1.1.4 修改的取链源 LinkSwift.user.js（维护版 1.1.4.2），作为构建输入与旧版兼容参考；独立用户脚本不再是推荐安装方式。请不要与内置扩展同时启用，避免重复 UI 和任务。

## 引用

- 原项目：[hmjz100/LinkSwift](https://github.com/hmjz100/LinkSwift)。
- 原作者：hmjz100、油小猴及贡献者，原始源码声明保留。
- 原导入基准：c62d10a3071b089c6ffef4e9fa56f05bbb03079c。
- 来源、改动与许可见 [ATTRIBUTION.md](../ATTRIBUTION.md)；原始导入快照在远端 upstream/LinkSwift/。
- 许可证：AGPL-3.0-or-later，完整文本见 LICENSE。

## 开发

在项目根目录运行：

```powershell
python tools/build_cloud.py
python tools/build_cloud.py --check
npm ci
npm test
```

生成器将九个平台适配、固定版本本地依赖和受限 GM 兼容层打包至 browser_ext/cloud/linkswift.js。仅呈现 TDM 推送入口；特权 API 经隔离脚本和扩展后台转发至本机主机。页面不依赖全局 GM_*，不需要安装脚本管理器。

请求头、批量拆包、自动启动和脱敏的公共实现与测试保留在主项目。临时链接仍可能过期；重复推送不会自动给旧任务换址。
