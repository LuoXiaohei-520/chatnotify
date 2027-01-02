# 扩展模块上游自动更新

`upstreams.json` 绑定带原始开源仓库的扩展模块（正式版和测试版都会检测）。`module-upstream-sync.yml` 每 30 分钟执行一次 `sync_upstream.py`：

1. 读取上游最新 Release；没有 Release 时读取最新 Tag。
2. 读取上游默认分支最新 commit，与 `.github/upstream-state.json` 中记录的 `headSha` 比对，检测不发 Release 的源码更新。
3. 上游版本与当前版本一致且默认分支没有新提交：只记录状态。
4. 上游出现新版本或默认分支有新提交：下载对应源码包并执行 `adapters/<模块id>.py`。
5. 适配器必须在 `OUTPUT_ZIP` 生成可发布的模块包；随后依次执行：
   - `publish_module.load_package` 与 `validate_meta`
   - 模块 id 与绑定模块一致，versionCode 必须大于当前版本
   - 存在并通过 `adapters/<模块id>_verify.py` 逐项自检
6. 全部通过才自动发布到**测试版仓库** `chatnotify-modules-beta`（不直接覆盖正式版）；测试确认后由站点管理员在模块详情页转正。
7. 缺少适配器、快照未覆盖新版本、自检失败、构建或校验失败时，只创建/更新 `[上游更新待适配]` 或 `[上游分支更新]` Issue，并 @ 上传开发者，不发布模块包。
8. 同一个上游版本失败并已通知后，状态里的 `notifiedTag` 记录该版本；后续定时扫描不再重复尝试同一版本，只有上游发布新版本或管理员用 `workflow_dispatch` 的 `force_id` 强制检查时才重试，避免每 30 分钟重复失败刷屏。

上传自动绑定：

- 上传表单的「原始开源链接」写入 `upstreamUrl`，用于绑定自动更新并在模块详情页「原始开源链接」分组展示；`bind_upstream.py` 读取 `upstreamUrl` 中的 GitHub 仓库并写入 `upstreams.json`（登记 `repo`、`adapter`、`uploader`），禁止再用 `openSource` 推断上游。上传、模块修改、测试版转正都必须调用 `bind_upstream.bind_upstream` 补登记；已登记且一致时不重复写入，避免漏掉 LiquidTab 这类从测试版转正的模块。
- 「开源项目声明」写入 `openSource`，只用于模块详情页展示；上传流程由 `open_source.py` 解析，优先取表单填写，留空自动从源码/APK 的 `module.json` 读取，没有就不写，不能用「原始开源链接」替代。
- 上传发布成功评论会明确告知上传开发者：已开启该上游的新版本与默认分支提交检测，后续适配成功先发测试版，失败会在 Issue 中 @ 上传开发者。

适配器约定：

- 入参：`UPSTREAM_DIR` 为已解压的上游源码目录，`OUTPUT_ZIP` 为必须生成的模块包路径，`UPSTREAM_TAG` 为上游版本或 `branch-<短SHA>`，`UPSTREAM_REPO` 为上游仓库，`UPSTREAM_ASSETS_JSON` 为 Release 资产列表，`STABLE_META_JSON` 为当前模块元数据 JSON 路径。
- `origin-notify-island.py`、`iqoo-fan-rpm.py` 直接从上游源码转换编译。
- `fucsuperx.py`、`originmodifier.py`、`origin-atomiclyric.py` 使用适配源码快照 `adapters-src/<id>.zip`（存放在测试版仓库）；快照版本与上游不一致时明确报错并通过 Issue 通知上传开发者。更新快照时必须同步 `snapshot.json` 的 `tag/sourceTag`、源码与 `module.json`；快照内 `module.json` 是页面/设置/简介的权威来源。同一 Issue 的相同失败通知只评论一次，避免定时任务重复刷屏。
- 校验脚本 `adapters/<模块id>_verify.py` 接收同一环境变量，检查入口类、关键类/字符串、设置项与模块包结构，退出码 0 才允许发布。

## 适配硬规则（永久生效）

处理任何上游同步、`[上游更新待适配]` Issue、适配器或适配源码快照前必须先核对：

1. **上游调用的宿主能力不能是空实现/固定返回 `false` 的桩**。例如 FucSuperX 4.3.2 第 3 点要求对 `VivoDynamicBlurBg` 调用方做点对点 deoptimize，适配桥接的 `XposedModule.deoptimize(Member)` 必须真实转发到 `PluginContext.deoptimize(Executable)`，再由宿主 `HookEntry` 调用 libxposed `XposedInterface.deoptimize(Executable)`；旧宿主缺失方法时捕获 `Throwable` 降级。宿主 `PluginContext` 新增接口时，必须同步更新 `scripts/module-upload/publish_module.py` 的 `PLUGIN_API_SOURCES` 和适配源码快照的 `api/`；`_common.copy_plugin_api` 负责补齐并校验 `PluginContext.deoptimize`，模板结构变化时必须报错，并在 `adapters/<id>_verify.py` 检查非桩实现标记。
2. **上游新增的可选/最终防线 Hook 失败绝不能中止主桥接**。例如 OriginOS-Notify-Island 2.0.10 的 `NativeHeadsUpGuard` 安装失败会 `throw new IllegalStateException`，导致 `SourceBridge.install` 失败、整个通知上岛完全失效；`origin-notify-island.py` 必须把它改为记录错误后继续，`origin-notify-island_verify.py` 必须确认降级标记存在且致命文案不存在。上游源码结构变化导致补丁匹配不到时，适配器必须直接报错交给 Issue 人工确认，禁止静默跳过。
3. **同步前检查清单**：逐项检查新增 API/能力映射、空实现桩、`throw new IllegalStateException` / fail-closed 分支、主入口 attach 时机、`SharedPreferences` no-op 对新增键的影响；验证脚本覆盖这些不变量后才发布测试版。不要假设上游离线测试通过就一定能在真实 SystemUI 环境中安装成功。
4. **模块更新后必须重载作用域进程，重打包必须递增 versionCode**。只替换共享 DEX 文件不会让已运行进程里的旧 DEX 失效（宿主按 `id@token` 去重加载，通知上岛 2.0.10 的 20011 修复包因旧进程仍跑旧代码而真机完全失效）。宿主更新已启用模块后必须终止对应作用域进程加载新 DEX；修复包即使上游版本号不变也必须递增 `versionCode`，并在校验脚本中确认最终 DEX 含修复特征且 versionCode 大于线上版本；发布后回读线上 `modules.json` 校验。用户反馈“更新后全失效”时先查旧 DEX/作用域注入，不要只重复改补丁。
5. **每次修复必须写回规则与教训**。每次修复适配问题、插件兼容问题或自动适配流程问题，必须将现象、根因、修复和回归门禁追加到 `scripts/module-upstream/FIX_LESSONS.md`，并同步更新 `AGENTS.md`、`.github/copilot-instructions.md`、本 README 与对应校验脚本；只修当前包、不写回规则视为未完成。**修复默认验收**：提交修复后若用户未反驳、未反馈仍有问题，即默认修复已确认有效，立即写入规则与教训，无需等待用户再次明确确认；用户后续反驳则继续修复并更新记录。
6. **跨进程 Context 必须允许 `getApplicationContext()` 为 null 并回退原 Context**。SystemUI 的 `NotificationListener` / 系统上下文在部分 OriginOS 版本上 `getApplicationContext()` 为 null；禁止把可空结果直接作为桥接 Context，否则 `registerReceiver` 会抛 NPE，表现为“悬浮通知被隐藏但原子岛无内容”。桥接尚未挂接时禁止抑制原生悬浮通知。`origin-notify-island.py` 必须保留 `attached using raw context` 空 Context 兜底，`origin-notify-island_verify.py` 必须检查该标记存在且不存在 `listener.getApplicationContext`。
7. **支持热切换的模块必须保留 `hotToggle`/`hotOff` 元数据**。适配源码快照的 `module.json` 声明 `hotToggle: true` 时，`_common.preserve_hot_toggle` 必须把 `hotToggle` 与 `hotOff` 写进发布包；禁止只沿用正式版索引里的旧元数据导致字段丢失，否则宿主 `PluginStore.setEnabled`/`uninstall` 会退化为 `killScopes` 重启系统界面。FucSuperX、OriginModifier 适配器必须在快照缺少 `hotToggle=true` 时报错，verify 必须确认发布包 `hotToggle=true` 且 DEX 含 `MODULE_EVENT`、`host_enabled` 热切换接收器标记。
8. **通知正文不能空覆盖，宿主设置变更必须经 `MODULE_EVENT` 实时同步，展开卡片高度必须随正文自适应**。通知上岛必须跳过空 `EXTRA_BIG_TEXT` / 空 `EXTRA_MESSAGES` 项并按 `EXTRA_TEXT` 回退，否则文字样式可达而展开卡片正文空白；`Prefs` 必须按本模块 `id` 接收宿主 `io.github.luoxiaohei_520.chatnotify.MODULE_EVENT` 的 `settings` JSON 快照并通知 listener，`enabled` 同时受 `host_enabled` 控制，`SourceBridge` / `IslandHost` attach 后调用 `Prefs.attach(context)`，否则原子岛常驻等设置变化不会实时生效。展开卡片必须恢复旧稳定包的 `cardHeight(body)` 与 `onMeasure` 逻辑（按正文行数拉高，空间不足先隐藏手柄、压缩顶部留白），不能只按偏矮的 `musicCardHeight()` 固定高度把正文挤出不可见；消息数组按 `time` 取最新一条，空正文或 `"-"` 回退 `EXTRA_TEXT`。`origin-notify-island.py` 必须保留 `patch_body_extraction`、`patch_attach_context`、`patch_host_attach`、`patch_card_layout` 并在匹配失败时报错；verify 必须检查 DEX 含 `Card height adaptive enabled`、`Notification newest message selected`、`Notification body fallback used`、`Landroid/text/StaticLayout$Builder;`、`io.github.luoxiaohei_520.chatnotify.MODULE_EVENT`、`host_enabled` 与设置项 `notify_resident`，并同步发布 `notify-island-helpers.zip`。
9. **模块索引写入必须并发安全**。任何自动上传、转正、移出测试版或下架流程，都必须通过 Gitee contents API 读取最新 `modules.json` 与文件 sha，只局部合并/移除本模块条目并在写入冲突（400/409/412/422）时重读重试；禁止使用任务开始时读取的旧索引整份回写。已发生事故：FucSuperX 4.3.2 与通知上岛 2.0.10 并发发布，旧索引覆盖导致正式版回退到 4.3.1 且 zip 与索引 md5 不一致无法下载。发布后必须回读线上索引与模块包确认 version/size/md5 一致。

10. **兼容层反射查找参数必须完整**。`XposedHelpers.findMethodExact` 的参数类型没有末尾回调，禁止复用会丢弃最后一项的 `parameterTypes`；必须使用 `classTypes` 保留全部参数类型，缺失类/方法时输出「未找到类/未找到方法」诊断再抛错。`verify_source_builder.py` 必须断言 `findMethodExact` 使用 `classTypes(parameterTypes)` 且 `classTypes` 使用 `new Class<?>[values.length]`，避免无参查找数组越界或被静默吞异常导致“模块已加载但 0 挂钩”。
11. **系统框架目标类不能用包默认 ClassLoader 查找，加载失败必须让宿主重试**。`system_server` 的 `onPackageReady` 传入的默认包 loader 看不到 `vivo-services.jar` 中的 `com.vivo.services.vivolight.*`，且宿主提前写入 `loadedPlugins` 后会跳过 `onSystemServerStarting` 提供的正确 `selfLoader` 重试；兼容层 `XposedPluginAdapter` 必须把模块入口异常抛回宿主，`XposedHelpers.findClass` 必须回退父子 loader 链与线程上下文 ClassLoader，系统框架模块解析不到可用 loader 时必须抛错等待重试。`verify_source_builder.py` 必须断言异常重抛与 loader 回退逻辑，发布前用固件 dex 跑目标类/方法离线校验；真机日志出现「未找到类」时优先核对 ClassLoader、宿主重试日志与目标 jar 路径，不能只改类名匹配。

12. **快照适配必须同步页面/设置元数据并避免失败通知刷屏**。FucSuperX 等使用 `adapters-src/<id>.zip` 的适配器遇到新上游时，必须更新快照的 `snapshot.json`（tag/sourceTag）、源码和 `module.json`；`fucsuperx.py` 的 `apply_snapshot_meta` 必须把快照中的 `settings/pages/description` 等描述字段合并进发布元数据（不得只继承旧索引导致 4.4.1 多任务页、iOS 状态栏选项丢失），固定简介为 `OriginOS 7 液态玻璃与界面定制模块`，并继续调用 `preserve_hot_toggle`。verify 必须检查新增关键类/设置项/页面/选项（`LauncherRecents`、`RecentsConfig`、`IosLayout`、`SbWifiGeometry`、`recents_*`、`sb_capsule_ios_*`、`sb_capsule_wifi_style`、`sb_capsule_gap`、`recents` 页面、`sb_capsule_style=5`）。`sync_upstream.py` 的 `notify_issue` 必须先检查已有评论，相同失败正文不得重复追加。

13. **热切换必须完整原地生效，不能交半成品**。声明 `hotToggle: true` 的模块，总开关、模块内单应用开关和各设置开关都必须原地热停用、热恢复，禁止杀进程/重启作用域第三方应用冒充立即生效。停用后后台应用切回前台不得卡死：visibility/preDraw 监听器必须 `return true` 跳过本模块绘制，不能 `return false` 取消整窗遍历。运行时钩子与适配器必须读实时配置（广播/轮询/`onPostResume` 刷新并推送），不能依赖启动缓存；关闭时还原原生底栏/顶栏/模糊/insets/padding/背景/elevation/alpha 并保留原生快照，重开时重建或挂回液态视图；单应用开关关闭要立刻还原并停用对应钩子。发布前必须静态检查这些模式并覆盖总开关关闭不卡死、重开立即恢复、单应用开关立即生效三项；离线编译通过不算验证，未真机验证需明确标注。已发生事故：LiquidTab 3.0.8 关闭总开关后进入后台应用卡死、重开不恢复、单应用开关仍需重启，3.0.9 才补齐。

14. **无 module.json 的 APK 更新/源码更新必须绑定目标模块并补全元数据**：`publish_module.py` 的 `apk_to_package`/`build_source_package` 必须标记 `_idDerived`、`_apkWithoutModuleJson`/`_sourceWithoutModuleJson`；`apply_existing_update_metadata` 必须把推导编号绑定到标题目标，从线上模块包继承 `settings/scopeNames/preview/hotToggle/pages/minHost/permissions/applyHint`、合并 `scope`，过滤旧 `hotOff` 中的 `host_enabled`；版本名变化但 `versionCode` 不高于线上最大值时自动设为线上最大值+1。显式编号不一致和同名版本仍必须拒绝。`verify_source_builder.py` 的 `check_derived_apk_update_metadata` 必须覆盖该回归（GameBlur 1.7 原始 APK 事故）。`hotOff` 的 `host_enabled` 是已废弃写法，必须按当前安全规则移除。

