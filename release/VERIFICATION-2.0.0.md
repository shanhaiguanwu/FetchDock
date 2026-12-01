# FetchDock 2.0.0 历史验证记录

日期：2026-10-30。环境：Windows、Python 3.13、Node.js；所有网络下载验证使用本机测试服务和虚构凭据。

本页记录 2.0.0 当时的测试结果。当前发行版验收见[项目验证说明](../docs/VERIFICATION.md)。

## 结果

| 检查 | 结果 | 覆盖范围 |
| --- | --- | --- |
| npm test | 34/34，无跳过 | 请求头与空 Referer、HTTP 文件类型、50 项/字节拆包、部分失败、超时不重发、启动/页面授权、脱敏、内置扩展 DOM 集成、夸克 HttpOnly API 会话 |
| python -m unittest -v test_transfer test_cloud_request（TDM_TEST_NATIVE_LAUNCH=1） | 11/11，无跳过 | 桥接限制、真实 GUI 冷启动与进程复用、带 Cookie 下载、原生消息、网盘请求策略、会话、HTTP 错误体、二进制分帧和敏感响应头隐藏 |
| python smoke_test.py | 17/17 | HTTP 多线程、断点续传、队列、代理正反向与直连、临时链接续链、Range 降级、HLS/DASH、GUI 和桥接 |
| python segment_test.py | 4/4 | 实际下载分片计数与恢复逻辑 |
| python tools/build_cloud.py --check | 通过 | 内置产物与适配源及固定版本本地依赖一致 |

## 网盘集成如何验证

DOM 测试加载实际 cloud-runtime.js、cloud-content.js 与打包后的 LinkSwift 代码，页面没有脚本管理器或全局 GM API。通过 Vue 文件选中状态触发实际菜单、百度取链逻辑和一次 TDM 推送，校验文件名、专用 UA、文件类型与任务 URL。仅以替身提供浏览器 API 和网盘响应；jsdom 不能生成真实用户点击，因此用例明确替代真实点击边界。

另一个固件用例分别构造九个平台的 Vue/React 页面状态，实际调用九个适配器读取选中项。后台测试覆盖来源/子框架限制、非敏感设置持久化、夸克 HttpOnly 凭据只附加到夸克文件、原生请求转发与 Set-Cookie 不泄露给页面。

Python 冷启动用例在隔离设置/下载目录中，拉起真实 tkinter GUI、等待本机接口、提交携带虚构 Cookie 的任务、校验文件内容，再关闭用例自己的进程；不使用用户任务或真实网盘会话。网盘 HTTP 服务另有本地实际请求测试，验证 UA/Cookie/请求体、403 响应、超过 1 MiB 的分帧数据与错误脱敏。

## 尚未验证及限制

- 本轮覆盖模拟页面和本机 HTTP 请求。真实账号在线取链与浏览器中的扩展升级属于独立验收场景。
- 九个平台保留上游适配，当前页面改版、OAuth 授权、账号权限、验证码与风控仍可能影响可用性。
- 已有用户需要在 Edge 扩展管理页重新加载，停用旧 LinkSwift 用户脚本并刷新页面；不再需要导入新版用户脚本。
- 任务恢复文件保留原始 URL/请求头，未加密；日志脱敏并不加密本机恢复数据。
- 本次没有实现长期自动更新；临时链接换址也不由重复推送自动完成。

部署步骤见[主说明](../README.md)，来源及许可证见[归属说明](../docs/ATTRIBUTION.md)。
