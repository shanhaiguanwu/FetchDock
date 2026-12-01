# FetchDock 来源与改动说明

- 网盘适配来源：hmjz100/LinkSwift，作者 hmjz100、油小猴及贡献者。
- 上游仓库：https://github.com/hmjz100/LinkSwift
- 本仓库原始导入路径：Codex_workspace/LinkSwift，导入日期 2026-10-29。
- 导入基准：c62d10a3071b089c6ffef4e9fa56f05bbb03079c。
- 原始 Git subtree 历史保存在 [Codex_workspace](https://github.com/shanhaiguanwu/Codex_workspace)。独立仓库保留 FetchDock 的提交记录，导入快照位于 `upstream/LinkSwift/`。
- 本地适配源位于 [upstream/LinkSwift-adapter/](https://github.com/shanhaiguanwu/FetchDock/tree/main/upstream/LinkSwift-adapter/)，日常使用扩展内置版本。
- FetchDock 改动：本地依赖打包、页面/扩展能力拆分、受域名组限制的本机 API 请求、请求头与会话处理、TDM 任务提交、自动启动、批量拆包、脱敏及集成测试。
- 去除网盘功能对 Tampermonkey、ScriptCat 的运行时依赖，保留原有平台适配、原作者声明和许可。

组合项目许可证为 AGPL-3.0-or-later。上游原始声明、许可证、第三方 MIT 依赖的版权与许可均随源码保留；项目许可证见 [LICENSE](https://github.com/shanhaiguanwu/FetchDock/blob/main/LICENSE)，扩展许可见[第三方说明](https://github.com/shanhaiguanwu/FetchDock/blob/main/browser_ext/THIRD_PARTY.md)。
