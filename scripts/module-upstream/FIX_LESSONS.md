# 自动适配机器人修复教训（只追加，不删除）

每次修复扩展模块适配、宿主插件兼容或自动适配流程的问题后，必须在此追加一条记录，写明：现象、根因、修复、回归门禁（适配器/verify/宿主改动）。后续同步前先通读本文件与 `AGENTS.md`。

## 1. FucSuperX 4.3.2：deoptimize(Member) 不能是空实现桩

- 现象：上游要求对 `VivoDynamicBlurBg` 调用方做点对点 deoptimize，但适配桥接没有把 `XposedModule.deoptimize(Member)` 真实转发到宿主。
- 根因：`PluginContext` 没有对应接口，桥接退化成返回 `false`/空实现，第 3 点修复在真机不生效。
- 修复：宿主新增 `PluginContext.deoptimize(Executable)` 并由 libxposed 实现真实调用；适配桥接经该方法转发，旧宿主缺失时 `catch (Throwable)` 降级记日志；同步更新 `publish_module.py` 的 `PLUGIN_API_SOURCES` 与适配源码快照 `api/`。
- 回归门禁：`fucsuperx_verify.py` 检查非桩实现标记，确认桥接存在真实转发调用。

## 2. OriginOS-Notify-Island 2.0.10：可选最终防线 Hook 失败不能中止主桥接

- 现象：安装适配版后整个通知上岛完全失效，所有功能不可用。
- 根因：上游 `SourceBridge.install` 中 `NativeHeadsUpGuard.install` 失败会 `throw new IllegalStateException`，直接中止 SystemUI 桥接。
- 修复：适配器把该 catch 改为记录日志后继续（`continuing without final guard`），不抛异常。
- 回归门禁：`origin-notify-island_verify.py` 必须确认 DEX 中存在 `continuing without final guard`，且不存在 `aborting SystemUI bridge`。

## 3. OriginOS-Notify-Island 2.0.10（20012）：更新模块后必须重载旧 DEX

- 现象：修复版 20011 静态校验通过，但真机更新后所有功能仍不可用。
- 根因：宿主安装已启用模块时只写新 DEX 文件，没有结束正在运行的作用域进程；旧进程继续执行已加载的旧 DEX，且插件加载表按 `id@token` 去重，配置切换也不会重载。
- 修复：宿主 `PluginStore.install` 在写入新 DEX 后对已启用模块调用 `killScopes` 结束对应作用域进程；通知上岛重新打包为 `20012`（versionCode 递增），简介同步为 2.0.10。
- 回归门禁：修复已发布模块必须递增 `versionCode`；verify 检查最终 DEX 含修复特征、简介包含当前上游版本、`updateLog` 非空；发布后回读线上 `modules.json` 校验 versionCode/size/md5。
