# 自动适配机器人修复教训（只追加，不删除）

每次修复扩展模块适配、宿主插件兼容或自动适配流程的问题后，必须在此追加一条记录，写明：现象、根因、修复、回归门禁（适配器/verify/宿主改动）。后续同步前先通读本文件与 `AGENTS.md`。

**修复默认验收**：每次提交修复后，如果用户没有反驳、也没有反馈仍有问题，就默认该修复已确认有效；必须立即把该修复的根因、修复与回归门禁写入本文件及机器人规则/脚本，无需等待用户再次明确确认。若用户后续反驳仍有问题，则继续修复并更新对应记录。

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


## 4. OriginOS-Notify-Island 2.0.10（20013）：SystemUI 的 Context#getApplicationContext() 可能为 null

- 现象：开启通知上岛后悬浮通知确实被隐藏，但原子岛完全不显示内容，所有功能不可用。
- 根因：`SourceBridge.attach(Context)` 直接保存 `c.getApplicationContext()`；SystemUI 的 `NotificationListener` / 系统上下文在部分 OriginOS 版本上返回 null，随后 `Wire.register(context, ...)` 抛 NPE。插件加载阶段 attach 同样失败，之后每次通知回调都重复抛 NPE，采集桥接永远无法建立；而 `HeadsUpFilter` 已独立生效，于是出现“悬浮通知被隐藏但原子岛无内容”。
- 修复：`SourceBridge.attach` 在 `getApplicationContext()` 为 null 时回退保存原始 Context 并记录 `attached using raw context`；通知回调直接 `attach(listener)`；`suppressNativeHeadsUp` 仅在 `context != null`（桥接已挂接）时抑制原生悬浮通知，桥接失败时保留系统提醒，避免吞通知。
- 回归门禁：`origin-notify-island.py` 必须给 `SourceBridge` 打 `attached using raw context` 补丁，上游结构变化时直接报错；`origin-notify-island_verify.py` 必须确认 DEX 含 `attached using raw context` 且不含 `listener.getApplicationContext`。修复包递增 `versionCode` 发布并回读校验。


## 5. FucSuperX 4.3.2（40302）：适配包丢失热切换声明导致开关/删除重启系统界面

- 现象：在测试版或正式版关闭、开启或删除 FucSuperX 时，系统界面被自动重启。
- 根因：适配源码快照的 `module.json` 已正确声明 `hotToggle: true`，但 `fucsuperx.py` 用正式版索引里的旧元数据 `common.base_meta()` 作为基础，生成新包时把 `hotToggle`/`hotOff` 丢掉了。宿主因此把 FucSuperX 当作普通模块，在 `PluginStore.setEnabled` / `uninstall` 时调用 `killScopes` 结束 `com.android.systemui`、`com.vivo.systemuiplugin` 等作用域进程；实际模块的 `Conf` 已实现广播热关/热开，不需要重启任何进程。
- 修复：`_common.preserve_hot_toggle` 把快照声明的 `hotToggle` 与 `hotOff` 强制带入发布元数据；`fucsuperx.py`（以及同样快照声明热切换的 `originmodifier.py`）必须调用它并在快照缺少 `hotToggle=true` 时直接报错；verify 必须确认最终 `module.json` 的 `hotToggle` 为 `true`，且 DEX 含 `MODULE_EVENT`、`host_enabled`、热切换接收器标记。
- 回归门禁：适配器与 verify 同时检查热切换元数据与 DEX 热切换代码；发布后回读线上 `modules.json` 确认 `hotToggle: true`；任何支持热切换的模块都不能因为适配基础元数据来自索引而丢掉 `hotToggle`/`hotOff`。

## 6. OriginOS-Notify-Island 2.0.10（20014）：空正文覆盖导致展开卡片没有内容，常驻设置不实时生效

- 现象：20013 通知可以上岛，通知中心也能看到标题和正文，但长按展开后的卡片只剩发送者、正文区域空白；打开「原生岛常驻」后原子岛没有常驻效果。
- 根因：`SourceBridge.post` 直接用 `getCharSequence(EXTRA_BIG_TEXT, EXTRA_TEXT)`，当应用提供空的 `EXTRA_BIG_TEXT` 时会把真正的 `EXTRA_TEXT` 覆盖成空；`EXTRA_MESSAGES` 又只读取最后一项且空 `text` 会无条件覆盖 `body`，最终广播给原子岛服务的 `body` 为空，卡片自然没有正文。常驻失效是适配模板 `Prefs` 的 `registerOnSharedPreferenceChangeListener`/`edit()` 是 no-op，而宿主 `PluginStore.setSetting` 是通过 `MODULE_EVENT` 广播 `settings` JSON 通知模块；通知上岛未监听该广播，`IslandHost.settingsChanged()` 在用户切换常驻、强制常驻、长度等设置后不会触发，且 `Prefs.getBoolean("enabled")` 未结合宿主下发的 `host_enabled`。
- 修复：`origin-notify-island.py` 增加 `patch_body_extraction`：标题先取非空 `EXTRA_CONVERSATION_TITLE` 再回退 `EXTRA_TITLE`；正文先取非空 `EXTRA_BIG_TEXT` 再回退 `EXTRA_TEXT`；`EXTRA_MESSAGES` 从后向前找第一条非空 `text`，空项不再覆盖正文；保留 `Notification body fallback used` 标记。`notify-island-helpers.zip` 的 `Prefs.java` 监听宿主 `io.github.luoxiaohei_520.chatnotify.MODULE_EVENT`，按 `id` 接收 `settings` JSON 权威快照并通知已注册 listener（`enabled` 同时受 `host_enabled` 约束），`SourceBridge` / `IslandHost` 的 attach 用 `Context` 兜底后调用 `Prefs.attach(context)`，让 `IslandHost.settingsChanged()` 立即执行 `syncResident`/`resumeResident`。
- 回归门禁：`origin-notify-island.py` 对 SourceBridge/IslandHost 的补丁匹配失败必须报错；`origin-notify-island_verify.py` 必须检查 DEX 含 `Notification body fallback used`、`io.github.luoxiaohei_520.chatnotify.MODULE_EVENT`、`host_enabled`、`notify_resident`，并继续检查 `attached using raw context` 与 `continuing without final guard`；重新打包必须递增 `versionCode` 且同步发布更新后的 `notify-island-helpers.zip`。

## 7. OriginOS-Notify-Island 2.0.10（20014→20015）：展开卡片正文被音乐卡高度挤出不可见

- 现象：20014 已修复通知采集 payload，通知中心能看到「Luo / 666」，但展开原子岛卡片仍只有发送者标题和按钮，正文区域空白。
- 根因：20014 只修了 `body` 提取，没有同步旧版稳定包（2.0.7 / 1.1.14）在 `NativeIsland.card` 里做过的布局修复。2.0.10 上游直接用 `musicCardHeight()` 作为整张卡片高度，音乐卡非播放态偏矮时，标题、按钮、手柄和 32dp 顶部留白会把中间正文区域挤成一条不可见的缝，`TextView` 被裁掉；旧版稳定包曾用 `cardHeight(body)` 按正文行数拉高卡片、在 `onMeasure` 中空间不足时先隐藏手柄再压缩顶部留白，重新同步 2.0.10 时这段适配补丁丢失。同时旧版稳定的 `SourceBridge.post` 按 `time` 取最新一条 `EXTRA_MESSAGES`，并把 QQ 表情/图片常见的 `"-"` 回退到 `EXTRA_TEXT`，2.0.10 上游也没有保留。
- 修复：`origin-notify-island.py` 增加 `patch_card_layout`，恢复旧版 `cardHeight(body)`（按正文行数计算，最多 7 行 / 250dp 上限）、`onMeasure` 自适应隐藏手柄与顶部留白、滚动条关闭；`patch_body_extraction` 改为按 `time` 取最新消息，正文为空或 `"-"` 时回退到 `EXTRA_TEXT`；NativeIsland 记录 `Card height adaptive enabled`，SourceBridge 记录 `Notification newest message selected; Notification body fallback used`。
- 回归门禁：`origin-notify-island.py` 必须同时保留 `patch_body_extraction`、`patch_attach_context`、`patch_host_attach`、`patch_card_layout`，任一补丁匹配失败直接报错；`origin-notify-island_verify.py` 必须检查 DEX 含 `Card height adaptive enabled`、`Notification newest message selected`、`Notification body fallback used` 与 `Landroid/text/StaticLayout$Builder;`；修复包递增 `versionCode` 并回读线上 `modules.json` 与包内 DEX 校验。

## 8. 多模块并发发布时不能整份回写旧 modules.json

- 现象：FucSuperX 4.3.2（40303）转正后通知邮件显示成功，但正式版列表仍显示 4.3.1（246.1 KB），点下载提示「模块仓库数据异常，请稍后重试」；线上 `modules.json` 记录 4.3.1 的 size/md5，而 `modules/fucsuperx.zip` 实际已经是 4.3.2，摘要校验不一致。
- 根因：`publish()` 在任务开始时用 raw 地址读取整份 `modules.json`（Gitee raw CDN 有 60 秒缓存），上传模块文件后再把启动时的旧索引整份回写。FucSuperX 4.3.2 与通知上岛 2.0.10 的发布任务并发执行，通知上岛任务最后写入时用旧索引覆盖了 FucSuperX 4.3.2 元数据，只留下 4.3.2 的 zip，造成版本回退与下载摘要不匹配。转正、下架、移出测试版也存在同样的读改写竞态。
- 修复：新增 `atomic_index.py` 提供 `read_live_index` / `mutate_live_index` / `replace_module_entry` / `remove_module_entry`，一律通过 Gitee contents API 读取最新索引与 sha，只局部替换或移除本模块条目；写入携带当前 sha，遇到 400/409/412/422 冲突时重新读取最新索引并重试（最多 5 次），禁止整份回写启动时的旧索引。自动上传、转正移出测试版、下架全部改用该原子合并入口；发布前版本检查也改用 API 实时索引。
- 回归门禁：所有写 `modules.json` 的路径只能调用原子合并函数；并发发布测试必须验证一个模块写入时遇到 sha 冲突会重读并保留另一个模块的最新条目。正式版发布后回读线上 `modules.json` 与模块 zip，确认目标模块 version/versionCode/size/md5 与模块包一致，且其他模块版本没有因并发写回退。

## 9. 「原始开源链接」与「开源项目声明」混用

- 现象：上传表单只有「原始开源链接」，发布脚本却把它写入 `openSource`，导致模块详情页的「开源项目声明」显示的是用于自动更新的上游仓库；源码 zip 自带的 `openSource` 声明也未被识别。
- 根因：`publish_module.apply_form_metadata` 把「原始开源链接」直接覆盖到 `meta["openSource"]`，`bind_upstream.py` 也从 `openSource` 推断上游；`build_source_package` 只读取 AndroidManifest，没有读取源码包里的 `module.json`。
- 修复：新增 `scripts/module-upload/open_source.py` 与 `upstreamUrl` 保存「原始开源链接」，`auto_publish_module.py` 在上传流程屏蔽旧字段覆盖，`bind_upstream.py` 只读取 `upstreamUrl`；`openSource` 专用于「开源项目声明」并在详情页展示，`upstreamUrl` 也在详情页单独展示、不隐藏在发布元数据中；Issue 模板新增独立「开源项目声明」字段；未填写时自动从源码 zip 或 APK 的 `module.json` 读取并规范化为 `{name,url,note}`，没有就省略，不沿用旧声明。
- 回归门禁：上传解析测试必须覆盖表单声明覆盖、留空自动读取、源码/APK 无声明时不写三点；只填「原始开源链接」不得改变 `openSource`，只填「开源项目声明」不得触发上游绑定。

## 10. 恶意代码检测缺少格机脚本/敏感权限，驳回后未清理模块残留文件

- 现象：模块上传/替换时本地检测只标记风险等级、不会驳回，且没有专门的格机/破坏性脚本检测和敏感权限自动驳回；驳回后对应模块在 Gitee 仓库的 zip、source、图片等残留文件不会自动清理。
- 根因：`sync_review_index.local_security_scan` 只做展示性关键词统计，`auto_publish_module` 与 `edit_module` 仅以 VirusTotal 结果触发驳回；上传扫描只扫描最终规范包（仅 `module.json` + `classes.dex`），没有扫描原始上传包中的 `.sh/.py/.js` 等脚本；驳回分支只关闭 Issue，没有调用仓库清理逻辑。
- 修复：`sync_review_index.py` 新增 `DESTRUCTIVE_PATTERNS`、`REJECT_PERMISSION_REASONS` 并返回 `rejectReasons`；`auto_publish_module.py` 捕获原始上传包与最终包一起扫描，`edit_module.py` 同样合并扫描，命中后抛出 `ModuleRejected` 统一走驳回流程；新增 `module_files.py` 按模块编号精确删除对应通道仓库的 `modules/<id>.zip`、`source/<id>/**`、`images/<id>-*`/`images/<id>.*`、`adapters-src/<id>.zip` 并移除索引条目，自动驳回和管理员驳回、模块修改驳回全部接入清理，评论中汇报清理结果。
- 回归门禁：上传含 `rm -rf /data/system` 的 `.sh` 脚本必须返回 `rejectReasons` 并走驳回；带 `android.permission.CAMERA` 等敏感权限必须驳回，仅 `INTERNET` 不驳回；现有正式版 12 个模块不得产生 `rejectReasons`；清理测试必须验证只匹配目标模块路径且清理后仓库树和索引均无该模块残留。

## 11. Kotlin 源码模块上传被拒绝：发布构建器只认 Java

- 现象：Issue #13「iQOO后置音乐和风扇光效解锁」上传 Kotlin 源码包 `RearLightUnlock-v1.0.6-src.zip` 后，GitHub Actions 报「模块发布失败 / 源码包目前只支持 Java 源码；Kotlin 项目请先构建成 APK 再上传」，开发者无法直接发布 Kotlin 模块。
- 根因：`publish_module.build_source_package` 只收集 `.java` 并调用 `javac`；GitHub Actions 工作流只安装 Java 17 没有 `kotlinc`；现代表达式 Kotlin Android 工程的包名/版本号写在 `build.gradle.kts`（`namespace`、`versionCode`、`versionName`）而 Manifest 没有 `package` 属性，且工程带 Compose UI 源码（依赖 AndroidX 和 R），直接全量编译会失败；Xposed 兼容层也缺少 Kotlin 模块常用的 `XposedBridge.hookMethod` 与 `XposedHelpers.callMethod/findMethodExact` 等反射 API。
- 修复：`publish_module.py` 增加 `.kt` 收集与 `kotlinc` 编译阶段，按入口 Xposed 类/`ChatNotifyPlugin` 实现类做传递依赖闭包，只编译 Hook 相关源码并生成最小 `BuildConfig`，再用 `javac` 编译 Java/兼容层并由 D8 把编译产物与 `kotlin-stdlib.jar` 合成为单个 `classes.dex`；`XposedBridge`/`XposedHelpers` 补齐 `hookMethod`、`callMethod`、`findMethodExact`、字段读写等常用反射 API 与 Kotlin `object` 单例实例化；`read_source_metadata` 支持从 `build.gradle.kts` 读取 `namespace`/`applicationId`/`versionCode`/`versionName`；`module-upload.yml` 安装 Kotlin 2.0.21 并运行构建器自检；上传表单说明改为 Java 或 Kotlin 源码。
- 回归门禁：`scripts/module-upload/verify_source_builder.py` 必须覆盖 Kotlin Xposed、Kotlin 原生 `ChatNotifyPlugin`、Java Xposed 三组构建，校验元数据、入口与 DEX 中的 `kotlin/jvm/internal/Intrinsics`；真实 Issue #13 源码包已通过本地 `parse_upload` 验证生成 `com-rearlight-unlock` 1.0.6（7）、`scope=["android"]`（随后在第 12 条修正为 `["system"]`）、入口 `com.chatnotify.compat.XposedPluginAdapter`。


## 12. 自助发布把系统框架作用域写成 Android 系统，更新日志混入隐藏注释

- 现象：Issue #13 自动发布后，模块详情页显示作用域「Android 系统（android）」，而不是来源声明的「系统框架」；同时 Issue 正文里用于触发编辑的隐藏注释 `<!-- Kotlin 构建器回归 -->` 被写进了 `updateLog`。
- 根因：`publish_module.py` 直接透传 Xposed 清单 `xposed_scope` 的 `android`；仓库和宿主以 `system` 代表系统框架进程（`ScopeLabels.kt` 对 `system` 映射「系统框架」，`HookEntry` 也以 `system` 加载插件），传入 `android` 会被宿主当成普通应用「Android 系统」且无法匹配作用域；`normalize_changelog` 只按行分条，没有过滤 HTML 注释。
- 修复：`publish_module.py` 新增 `normalize_scope_meta`，在解析 module.json/APK 后统一把 `android`/`System` 归一为 `system` 并同步归一 `scopeNames` 键、去重；`normalize_changelog` 先剔除所有 `<!-- ... -->` 注释再规范分条。已发布测试包重新打包为 `1.0.6（8）`，修正 `scope=["system"]`、清理被污染的更新日志并回读线上索引校验。
- 回归门禁：`verify_source_builder.py` 必须验证 Kotlin Xposed 构建结果为 `scope=["system"]`、`android`/`System` 与 `scopeNames` 归一，以及隐藏注释不会进入 `updateLog`；发布后回读 `modules.json` 与模块包确认 `scope` 为 `["system"]` 且日志只含正式条目。

## 13. 系统框架模块更新后仍不生效：适配器包名与宿主刷新作用域不匹配

- 现象：模块详情页作用域已显示「系统框架（system）」、索引与模块包版本也已经更新，但启用后音乐与风扇光效仍然完全不生效。
- 根因：原模块 `RearLightHook.handleLoadPackage` 首行以 `SYSTEM_PACKAGE = "android"` 判断，宿主按仓库 `scope=["system"]` 加载时 `PluginContext.packageName()` 返回 `system`，适配器原样传给原模块导致直接 `return`；同时宿主 `HookEntry` 的远程配置监听器用 libxposed 上报的自进程包名 `android` 调用 `loadPlugins`，与 `scope=["system"]` 匹配失败，模块启停/更新后不会动态加载；此外 `PluginStore.install` 更新模块时沿用旧 token，而 `killScopes` 明确跳过 `system`，系统框架进程会永远保留旧 DEX 与旧钩子。
- 修复：`publish_module.py` 的 `XposedPluginAdapter` 在调用原入口前把 `system` 转为 `android`（兼容旧进程传 `android`），仓库元数据继续保留 `system`；宿主 553 的 `HookEntry.loadPlugins` 在系统框架进程内把 `android` 归一为 `system`；`PluginStore.install` 对含 `system` 作用域的已安装模块更换 token，让旧钩子因 token 不匹配失效并触发新插件加载。模块重新打包为 `1.0.6（9）`（DEX 含 `system` → `android` 转换字节码），宿主发布 `2.24.7-dynamic.86`。
- 回归门禁：`verify_source_builder.py` 必须断言适配器含 `if ("system".equals(packageName)) packageName = "android";` 与 `param.packageName = packageName;`；发布前用 `dexdump` 检查适配器字节码确实将 `system` 转为 `android` 并调用 `handleLoadPackage`；发布后回读 `modules.json`、模块 zip 与宿主动态清单确认 `scope=["system"]`、`versionCode=9`、`size`/`md5`/`sha256` 一致。系统框架作用域依赖重启加载新 HookEntry，更新宿主与模块后需重启设备一次，后续模块更新由新 token 热重载。

## 14. iQOO 后置光效模块已加载但完全不生效：findMethodExact 丢弃末尾参数类型

- 现象：LSPosed 日志显示 system_server 已执行 onSystemServerStarting，多个进程配置就绪插件数=7，扩展模块也已开始加载，但后置音乐/散热风扇光效完全不生效，且日志里没有任何模块异常。
- 根因：`publish_module.py` 的 `XposedHelpers.findMethodExact` 误复用了给 `findAndHookMethod`/`findAndHookConstructor` 准备的 `parameterTypes(values)`，该方法会把最后一项当作 `XC_MethodHook` 回调排除。无参调用因此生成 `new Class<?>[-1]` 抛 `NegativeArraySizeException`，有参调用丢失最后一个参数类型导致匹配失败；`RearLightHook` 又用 `runCatching`/`catch (_: Throwable) {}` 吞掉全部异常，表面上就像“模块加载了但完全不生效”。
- 修复：新增 `classTypes(values)` 完整保留全部参数类型供 `findMethodExact` 使用；`parameterTypes(values)` 仅保留给末尾带回调的 `findAndHookMethod`/`findAndHookConstructor`。`findMethodExact` 在类或方法缺失时先经 `CompatRuntime.log` 输出「未找到类 ...」「未找到方法 ...」再抛错，避免再次静默。扩展模块 `com-rearlight-unlock` 重打包为 `1.0.7（11）` 并回读线上 `modules.json`、模块 zip 与 DEX 特征。
- 回归门禁：`verify_source_builder.py` 必须断言 `findMethodExact` 使用 `classTypes(parameterTypes)`，且 `classTypes` 使用 `new Class<?>[values.length]`；构建器改动后必须用 JVM 小测试覆盖 0/1/2/4 参数方法查找及缺失方法诊断日志；真机日志出现「未找到类/未找到方法」时按具体类名与签名核对 ROM 差异，不能静默跳过。

## 15. iQOO 后置光效模块 system_server 已加载但所有目标类未找到：提前用错误 ClassLoader 加载并被标记为已加载

- 现象：LSPosed 日志显示 `com-rearlight-unlock` 已在 `system_server` 加载，但连续输出「未找到类 `com.vivo.services.vivolight.SettingCommonHandler` / `AbsSettingManagerUtil` / `DualLightHalWrapper` / `MusicLightPlayer` / `lightcreator.LightEffectCreator` / `VivoLightManagerService` / `VivoLightManagerService$3` / `dbsetting.SettingDBMonitorUtil`」，所有 Hook 均未安装；目标类实际存在于 `/system/framework/vivo-services.jar`，且 `systemserverclasspath.pb` 已包含该 jar。
- 根因：`SystemServer.run()` 先 `createSystemContext()`，Vector/LSPosed 的 `LoadedApkCreateCLHooker` 在 `android` 包 `createOrUpdateClassLoaderLocked` 阶段就派发 `onPackageReady`；此时 `PackageReadyParam` 的默认 ClassLoader 是 `LoadedApk.mDefaultClassLoader`，不是 `HandleSystemServerProcessHooker.systemServerCL`，看不到 `systemserverclasspath.pb` 中的 `vivo-services.jar`；主线程上下文 ClassLoader 也可能已被 `android` 包 `LoadedApk` 覆盖。宿主 `HookEntry.onPackageReady` 无条件用该默认 loader 调用 `loadPlugins` 并提前把 `id@token` 写入 `loadedPlugins`；适配器 `XposedPluginAdapter` 又吞掉 `handleLoadPackage` 抛出的异常，导致宿主误判加载成功。之后 `onSystemServerStarting` 通过 `SystemServerStartingParam.getClassLoader()` 拿到正确的 `systemServerCL` 并设置 `selfLoader`，但重试时因 `loadedPlugins` 已占位而跳过，模块永远不再重试。
- 修复：模块 `RearLightHook` 在候选 loader（传入 loader 链、线程上下文链、模块自身链、系统类加载器）都加载不到 `SettingCommonHandler` 时不再降级继续，而是抛出明确异常；兼容层 `XposedPluginAdapter` 捕获后写日志并把异常抛回宿主，让宿主 `loadPlugins` 捕获、移除 `loadedPlugins` 并进入失败冷却；随后 `onSystemServerStarting` 启动的 `scheduleSystemReload` 用正确的 `selfLoader` 重试即可成功。同时 `XposedHelpers.findClass` 增加父级与线程上下文 loader 回退。`com-rearlight-unlock` 重打包为 `1.0.9（13）` 并回读模块索引/zip/DEX 校验。
- 回归门禁：`verify_source_builder.py` 必须断言 `XposedHelpers.findClass` 包含候选 loader 与线程上下文回退，且 `XposedPluginAdapter` 会把加载失败异常抛回宿主（`throw new RuntimeException(error);`）；系统框架模块在 loader 无法加载目标类时必须抛错让宿主重试，禁止吞错并标记已加载；发布前用目标固件 dex（`vivo-services.jar` 等）跑离线类/方法校验，真机日志不得再出现「未找到类」；后续宿主侧 `onPackageReady` 对 `system` 作用域应优先使用 `onSystemServerStarting` 保存的 `selfLoader` 或跳过提前加载。

## 16. FucSuperX v4.4.1 构建机器人失败：适配源码快照停在 4.3.2，新设置页与状态栏选项未同步

- 现象：Issue #14 邮件与评论显示「上游检测到 v4.4.1（当前正式版 4.3.2），适配器执行失败（退出码 1），未自动发布」；每 6 小时定时任务都重复评论同一条失败通知。
- 根因：`adapters-src/fucsuperx.zip` 的 `snapshot.json` 仍为 `v4.3.2`，`_snapshot.fetch_snapshot` 在版本不匹配时直接抛错；同时上层适配器只从旧正式版索引继承 `settings`/`pages`，即使更新源码快照，4.4.1 新增的多任务页、iOS 状态栏样式及新设置项也不会进入发布包 `module.json`；另外 `notify_issue` 每次失败都追加相同评论，未去重。
- 修复：基于上游 v4.4.1 重建 FucSuperX 适配源码快照（新增 `LauncherRecents`、`RecentsConfig`、`IosLayout/IosClock/IosIcons`、`SbWifiGeometry` 等，接入 `Entry` 与 `Conf` 热关闭，保留无 DexKit 的纯 Java 适配；更新 `module.json` 为 152 项设置与 `recents` 页面、iOS 选项），上传 `adapters-src/fucsuperx.zip` 并回读校验；`fucsuperx.py` 新增 `apply_snapshot_meta`，把快照的 `settings/pages/description` 等描述字段合并进发布元数据并校验固定简介与入口；`fucsuperx_verify.py` 增加新类/新设置/新页面/`hotToggle` 检查；`sync_upstream.py` 的 `notify_issue` 对相同失败正文去重并写入硬规则第 9 条。
- 回归门禁：FucSuperX 新上游版本必须同步更新快照 `snapshot.json` 的 `tag/sourceTag`、源码与 `module.json`；适配器必须合并快照描述字段并保留固定简介 `OriginOS 7 液态玻璃与界面定制模块` 与 `hotToggle`；verify 必须检查 `LauncherRecents/RecentsConfig/IosLayout/SbWifiGeometry` DEX 标记、`recents_*`/`sb_capsule_ios_*`/`sb_capsule_wifi_style`/`sb_capsule_gap` 设置项、`recents` 页面与 `sb_capsule_style` 的 iOS 选项；同一失败 Issue 不得重复追加相同评论。

## 17. 扩展模块上传链路身份可冒用与附件下载令牌可被窃取

- 现象/根因：`publish_module.extract_attachment_urls` 只做子串匹配，攻击者可用 `https://attacker/?github.com/user-attachments/` 或外跳重定向让 `download_attachment` 携带 workflow 的 `Authorization: Bearer` 令牌；`duplicate_detector` 只按登录名认原上传者和开源链接开发者，跨平台同名/往作者关注链接填自己账号即可冒领更新权限或查重豁免；多个模块 workflow 未传 `ISSUE_AUTHOR_ID/ACTOR_ID`，管理员检查在 `ACTOR` 为空时跳过，`admin-verify.yml` 也只比登录名；`link_source.py` 把 GitHub token 发给 gitee.com 且用 `netloc.split(':')` 判主机可被 `github.com:443@evil.com` 绕过，`_zip_repo` 未跳过符号链接；黑名单只按登录名记录，改名可绕过。
- 修复：附件 URL 改为严格 `https://` 前缀白名单，`download_safe_url` 不发送任何 Authorization、禁用自动重定向并逐跳校验可信主机；新增不可变 GitHub 数字 ID 身份模型（`uploaderId/maintainers[].id`，管理员 `364814996`），上传/编辑/降级/转正/下架 workflow 全部传递 `ISSUE_AUTHOR_ID/ACTOR_ID`，管理员双重 ID 校验、上传者 ID 只取 Issue 作者；查重豁免只认上传者 ID 与管理员显式绑定的维护者 ID，保留线上模块身份字段；转正更新正式版已有模块额外校验正式版条目维护者；`link_source.py` 下载无 token、严格主机与路径校验、跳过符号链接；黑名单优先按 `id:<数字ID>` 记录/查询；Issue 模板与 `sync_edit_templates.py` 增加维护者字段并更新权限说明。
- 回归门禁：`verify_source_builder.py` 断言附件 URL 放行/拒绝、数字 ID 鉴权与 workflow 身份变量；本地对抗测试覆盖重定向到外域拒绝且不携带 Authorization、同名不同 ID 拒绝、旧模块无 ID 仅管理员可管理、维护者 ID 放行、登录名/开源链接不再授权、黑名单改名仍累计；推送后回读 raw 并确认 `sync-edit-templates` 工作流生成的 `module-edit-*.yml` 含「维护者 GitHub 账号」。


## 18. 云端上传更新缺少严格门禁，且驳回清理可能误删已有模块

- 现象/根因：新增「上传更新模块/上传更新方案」后，如果沿用普通 `[模块上传]`/`[方案上传]` 链路，无法限定目标编号、无法保证版本必须高于旧版本，管理员还能降级覆盖；更严重的是原驳回清理直接按上传包 `id` 删除线上模块，攻击者或维护者上传同编号坏包/低版本包时，会把原模块的索引与 zip/source 文件一起删掉。
- 修复：新增 `[模块更新]`/`[方案更新]` 标题与 `module-update.yml`/`temproot-update.yml` 表单，云端强制上传包编号与标题目标一致、目标必须存在、版本代码严格大于正式版和测试版/当前最新版本（管理员同样不能同版本或降级），并保留原有安全检测；身份按正式版与测试版合并后的 `uploaderId` 与 `maintainers[].id` 校验并回写索引，避免旧通道缺少 `uploaderId` 导致误拒或身份丢失；驳回清理改为先读实时索引，已有同编号模块一律保留原条目与文件，仅清理不存在的孤儿文件且不删除索引。
- 回归门禁：`verify_source_builder.py` 必须检查更新模板/workflow/`ISSUE_TITLE`、更新标题解析、严格版本拒绝提示与已有模块保留逻辑；本地对抗测试覆盖编号不一致、目标不存在、低版本/同版本（含管理员）、无权限、跨通道身份合并、驳回不删除已有模块；发布后回读线上模板、脚本 SHA-256 与索引校验。

## 19. 更新权限只认原上传者/维护者，原始开源模块与漏洞方案开发者无法更新

- 现象/根因：模块更新和临时 Root 方案更新只校验 `uploaderId` 与显式 `maintainers[].id`，已绑定 `upstreamUrl` 的原始开源模块作者（如上游 GitHub 仓库所有者）以及临时 Root 方案 `openSource` 中原始漏洞仓库开发者无法提交更新，甚至会被「无权更新」驳回；开源仓库所有者登录名若直接按文本比较还可能受改名/重名影响。
- 修复：模块与方案索引新增不可变 `developers[].id/login` 身份，分别从线上已有条目的 `upstreamUrl`、`openSource` GitHub 仓库所有者解析并持久化；模块更新、方案更新都按上传者/维护者/原始开发者/管理员的数字 ID 集合鉴权；正式版转正只允许站点管理员本人（Issue 作者与操作者均为管理员数字 ID）发起，模块上传者、维护者、原始开发者不能绕过管理员直接转正，开发者提交更新仍保留原上传者与维护者身份，不允许表单或模块包自填 `developers`，查重豁免仍只认原上传者与显式维护者；App「云端上传更新管理」同步读取 `developers` 与上游/开源链接中的 GitHub 用户名用于展示筛选（仅展示，不作为鉴权边界）。
- 回归门禁：`verify_source_builder.py` 与本地对抗测试覆盖开发者 ID 放行、普通陌生账号拒绝、管理员放行、严格版本门禁对开发者同样生效、跨通道合并 `developers`、表单自填 `developers` 被清除；方案侧覆盖 `openSource` 解析开发者、旧方案无 `developers` 时回退解析、更新保留原上传者与开发者；发布后回读线上 `modules.json` / `schemes.json` 确认旧条目已补齐 `developers`。

## 20. LiquidTab 3.0.8 热切换是半成品：关闭后卡死、重开不恢复、单应用开关不生效

- 现象：关闭扩展模块总开关后，进入仍在后台运行的作用域第三方应用（高德、B站等）会卡死，需要重启该应用才能恢复；重新打开总开关后不能立即恢复液态底栏和顶栏；「应用」列表里关闭单个应用开关后仍需重启应用才能停用。
- 根因：停用时窗口 visibility/preDraw 监听返回 `false`，取消整窗绘制遍历；部分适配器缺少 `onHostDeactivated`/原生底栏顶栏模糊边距还原与原生视图快照；多处运行时门控仍读启动缓存而非实时配置；配置变化没有推送到已安装适配器、没有重建已卸载的顶栏/底栏；单应用开关没有贯通到各钩子的停用与原生界面还原。
- 修复：停用监听改为返回 `true` 并跳过本模块绘制；`GlassHostLayout` 原地复制关闭配置、通知 `appNavigationState.onHostDeactivated` 并隐藏宿主；`GlassInstaller` 保留原生视图快照并支持停用后恢复、重新挂载与重建；为高德、B站、菜鸟、抖音、京东、美团、拼多多、淘宝、微博、Reddit、微信、贴吧、QQ音乐、网易云等适配器补齐停用清理/原生界面还原；运行时门控统一读实时 enabled，配置变化推送给适配器并在 `onPostResume` 刷新，单应用开关走 `host_enabled && app_<key>_enabled`。LiquidTab 升级为 3.0.9（309）发布测试版并回读线上校验。
- 回归门禁：涉及热切换的模块必须静态检查停用监听无 `return false`、eager/live 开关读取、适配器有 `onHostDeactivated`/恢复与重建路径；发布前覆盖“总开关关闭后后台应用切回不卡死、重开立即恢复底栏顶栏、单应用开关关闭立即生效”三项并说明是否真机验证；`verify_source_builder.py` 必须断言 AGENTS/copilot 指令/FIX_LESSONS/README 保留本规则；禁止用杀进程/重启作用域应用冒充热切换，禁止只改元数据或仅凭离线编译通过就发布。

## 21. iQOO 游戏肩键解锁 1.11 残血：源码构建器把编译期桩类打进模块 DEX

- 现象：`com-gamecube-shoulderunlock` 1.11（12）安装后模块能启用，但五操作的 `FilterTouchInjector` 物理触摸拦截、同流合成与零延迟透传全部失效，只剩旧独立注入兜底，等于残血版本；源码包 `GameShoulderUnlock-src.zip` 中 `stub_src/vivo/util/FtInputFilterUtil.java` 明确标注 `Compile-only stub for vivo framework class vivo.util.FtInputFilterUtil`，真实实现存在于目标设备框架，但线上 1.11 的 DEX 同时定义了 `Lvivo/util/FtInputFilterUtil;` 与 `Lvivo/util/FtInputFilterUtil$InputFilterListener;`（共 55 个类，正常应为 53 个）。
- 根因：`publish_module.py` 的 `build_source_package` 只按后缀收集源码，把 `stub_src` 里的编译期桩也当普通源码编译并打进 `classes.dex`；模块加载时同名的桩类遮蔽真实 `vivo.util.FtInputFilterUtil`，其 `setInputFilter` 恒返回 `false`、`InputFilterListener.dispatchInputEvent` 为空实现，导致 `FilterTouchInjector` 过滤器不可用。
- 修复：`build_source_package` 新增 `is_compile_only_source` 分离桩类源码（目录白名单或 `Compile-only stub`/`仅用于编译` 标记），桩类单独编译成 `compile-only-stub.jar`，仅作为 javac/kotlinc classpath 与 D8 `--lib`，不进入主 `classes.jar` 和 DEX；构建后用 `dex_defined_class_descriptors` 对比 DEX `class_defs`，发现桩类泄漏直接抛出 `PublishError`。`com-gamecube-shoulderunlock` 用修复后的构建器重新打包为 1.12（13），线上索引、模块包、source、版本列表同步更新并回读校验：DEX 53 个类，不含 `Lvivo/util/FtInputFilterUtil;` 定义，主代码保留对真实框架类的引用。
- 回归门禁：`verify_source_builder.py` 的 `check_compile_only_stub_excluded` 必须构建含 `stub_src/vivo/util/FtInputFilterUtil.java` 的源码包，断言主入口类与适配器存在、桩类及内部类不在 DEX `class_defs`、主代码仍引用外部真实类；AGENTS.md、copilot-instructions.md、本文必须保留本规则。之后凡上传源码包，必须先核对 DEX 类定义与桩类排除结果，禁止只凭构建成功或压缩包上传成功就发布。


## 22. 云端与宿主安全加固：Token、权限、隔离、SSRF 与供应链

- 现象/根因：云端仍有 Gitee Token 放在 URL 查询参数、异常未脱敏导致可泄露到公开 Issue 评论；`publish()` 只在查重阶段做更新鉴权、重复检测索引未验签、管理员 `/通过` 后重新拉取实时 Issue 造成 TOCTOU；上游自动同步直接解压未限额压缩包且子进程继承签名密钥/Token、发布前未跑恶意代码检测，开发者/上传者可发起正式版转正绕过管理员审核；issue-triggered workflow 持有 contents: write 且 Kotlin 工具下载无校验；公告图片下载未固定 IP，存在 DNS 重绑定 SSRF 风险。宿主 707 白名单通知 Hook 任意应用可写（708 已加宿主包名与通知 ID 校验）；扩展模块 `PluginContext.hostClassLoader()` 及父加载器回退可绕过原始字符串扫描访问宿主内部类；`SuperXAllUnlock` 使用硬编码 AES key/IV，临时 DEX 直接写到 `/data/local/tmp`。
- 修复：所有 Gitee API 改用 `Authorization: Bearer` 请求头，禁止 URL 查询参数携带 token；异常/Issue 评论/日志统一走 `security_utils.redact_secrets` / `safe_exception_text`；`promote_module.py` 的转正入口与转正函数均强制管理员双重数字 ID，宿主测试版详情页只对管理员显示转正入口；`publish()` 对已有模块增加二次更新鉴权；查重、下架回读、降级历史、修改表单模板同步的索引全部验签；`load_issue_context` 与 `github_owner_decision` 优先使用 `GITHUB_EVENT_PATH` 事件快照，不再回查实时 Issue body；构建/适配器/git 子进程使用最小环境变量集合；workflow 拆分低权限发布 job 与独立 `sync-templates` job（后者才需要 contents: write），Kotlin 编译器固定 SHA256，requests 固定版本；上游 ZIP 安全解压限额，适配器子进程去敏感环境，发布前执行本地安全扫描与 VirusTotal（配置密钥时）；公告图片 DNS 全量公网地址校验 + 固定 IP 的 HTTPS 连接（保留 SNI 校验，逐跳重定向校验）；宿主 `PluginApiLoader` 拒绝宿主内部包名、`SystemServerTargetLoader` 移除宿主加载器回退、`hostClassLoader()` 返回仅公开插件 API 的只读类加载视图；`superx_cli.enc` 改为用 APK 签名证书派生 AES key/IV，临时 DEX 放在 700 权限随机目录并在 finally/trap 清理。
- 回归门禁：`verify_source_builder.py` 的 `check_security_hardening` 必须检查无 URL access_token、Authorization 头、脱敏调用、事件快照、转正管理员限制、索引验签、SSRF IP 校验、安全解压、适配器环境隔离、workflow 最小权限与工具 SHA256；宿主发布前校验 `PluginApiLoader`/`HostApiClassLoader`/`SystemServerTargetLoader` 隔离、签名证书派生密钥与安全临时目录，确认旧模块功能不回退。


## 23. 云端发布链路二次审计确认的路径、上限、导入与图片清理问题

- 现象/根因：`publish_module.py` 的 `build_source_package` 用过滤 `..` 的方式拼接 zip 条目，绝对路径 `/tmp/x.java` 仍会保留根路径并写出临时目录，`package/namespace` 拼接 `generated` 目录也未校验；`module.json` 允许 2MB 且 `validate_meta` 不拒绝未知字段，发布后整份写入索引可把测试版索引撑过客户端 2MB 上限，云端 20MB/20MB/2MB 限制也宽于客户端 16MB/12MB/256KB；`auto_publish_module.py` 缺少 `import json`，`blocklist.py` 缺少 `import security_utils`；`mirror_announcement_image` 对任何 `gitee.com`/`.giteeusercontent.com` 图片直接返回原 URL，外部图片可被修改或删除；`unlist_module.py` 与 `promote_module.py` 按 `preview` 字段解析任意 `images/...` 路径删除；宿主 `SafeNet.validateUrl()` 不检查端口。
- 修复：新增 `normalize_source_name` / `source_target` / `validate_java_package`，拒绝绝对路径、盘符、`..`、越界目标与非法包名；云端限制对齐客户端（模块包 16MB、DEX 12MB、module.json 256KB），`validate_meta` 按公开字段白名单剔除未知字段并限制元数据 256KB，`public_meta` 只输出白名单字段，`encode_index` 与 `atomic_index.mutate_live_index` 双重限制整份索引 2MB、单条 256KB；补齐两个 import；公告图片只放行官方仓库 `announcement-images` 的 40 位固定提交 URL，其他图片先下载校验再上传镜像，`validate_images` 拒绝非固定链接；下架/转正只按 `module_image_paths(module_id)` 清理；宿主 `SafeNet.validateUrl()` 拒绝非标准端口。
- 回归门禁：`verify_source_builder.py` 的 `check_cloud_hardening_round` 必须断言非法源码路径/包名拒绝、超限元数据/索引拒绝、未知字段剔除、缺失 import、公告图片白名单与 `validate_images` 拒绝非固定链接、`preview` 删图逻辑已移除；发布后回读线上索引与公告数据确认现有条目和图片仍通过新校验；宿主改动必须重新构建并验证。

## 24. 模块转正超时与纯按钮工具模块占位 dex 被误拒

- 现象：Issue #48（com-rearlight-unlock）、#49（liquidtab）转正失败并提示 `网络请求失败：('Connection aborted.', TimeoutError('The write operation timed out'))`；Issue #50（com-vivo-superx-unlock）转正失败并提示 `classes.dex 不是有效的 dex 文件`。
- 根因：`publish_module.gitee_request` 只有 60 秒超时且没有网络重试，`put_file` 写入 Gitee contents API 超时后直接抛错，转正中断；`com-vivo-superx-unlock` 是宿主内置纯按钮工具，`classes.dex` 为加密占位数据，宿主 `isUtilityToolModule` 不加载其 DEX，但转正脚本统一调用 `load_package` 校验 `dex\n` 魔数，导致合法工具模块被误判；查重脚本也会对所有已有模块调用 `load_package`，若不跳过该工具模块，后续所有新模块上传都会失败。
- 修复：`publish_module.py` 增加 `UTILITY_TOOL_MODULE_IDS` / `is_utility_tool_module()`，`load_package` / `parse_module_files` 支持 `allow_non_dex=True`；`promote_module.py`、`edit_module.py`、`downgrade_module.py` 仅对工具模块放行，`duplicate_detector.py` 跳过工具模块的代码查重；Gitee API 增加重试与长超时：`gitee_request` GET 重试 3 次，小文件 `put_file` 写入超时 300 秒、最多 4 次，每次用 `git_blob_sha` 核对是否已写入；实测 4MB 的 LiquidTab 包经 contents API 写入超过 300 秒仍未完成，实测小文件 `modules.json` 的 contents API 写入也会排队数分钟，因此大文件与模块索引写入走 `put_file_via_git`（无 blob 浅克隆、`read-tree`、写文件或删文件、提交、推送，失败重试 5 次；删除走 `delete_file_via_git`），4MB 测试写入约 5.6 秒完成；GitHub Actions 到 Gitee 偶发 `Connection reset by peer`，故小文件直接走 contents API，大文件 Git 失败时 512KB 以内回退 API，避免一次网络重置导致整次转正失败；`atomic_index.mutate_live_index`、`version_history.record_version`、`unlist_module.delete_file` 均补 `requests.RequestException` 与 429/5xx 重试。
- 回归门禁：`verify_source_builder.py` 的 `check_cloud_hardening_round` 必须断言普通模块非 dex 仍被拒绝、工具模块 `allow_non_dex=True` 可解析、转正/修改/降级/查重使用 `is_utility_tool_module`、`GIT_PUSH_THRESHOLD` / `put_file_via_git` 等大文件 Git 推送标记存在；发布后通过编辑 Issue 重新触发转正，并回读正式版索引、模块包摘要与测试版清理结果。

## 25. 正式版转正仅限管理员导致原上传者/原始开发者无法转正

- 现象/根因：安全加固把正式版转正收紧为只允许站点管理员，原上传者与原始开源模块开发者即使拥有测试版模块也无法发起转正；旧实现若重新放开，还存在 `promote()` 在测试版条目缺少身份字段时沿用模块包自称 `uploaderId/developers` 的信任漏洞，以及未合并正式版与测试版身份导致跨通道授权不一致的问题。
- 修复：`promote_module.py` 转正前先验签读取测试版条目与正式版实时索引，使用 `publish_module.merge_identity_entries(..., resolve_developers=True)` 只从已验签索引合并 `uploaderId` 与 `developers[].id`（缺少 `developers` 时从索引里的 `upstreamUrl` 解析不可变数字 ID，绝不按登录名兜底）；Issue 作者与 `ACTOR_ID` 都必须是原上传者、原始开源开发者或站点管理员，管理员代触发时 Issue 作者也必须在允许集合内；模块包里的 `uploader/uploaderId/maintainers/developers` 无论索引是否有身份都一律清空并覆盖为可信合并身份；显式维护者没有转正权限，降级仍仅管理员，已有正式版模块继续走 `publish()` 二次更新鉴权；云端放开后 App 测试版详情页的转正入口在本地端同步前仍只对管理员显示。
- 回归门禁：`verify_source_builder.py` 的 `check_upload_identity_security` 必须覆盖原上传者/开发者/管理员放行、显式维护者与陌生账号拒绝、Issue 作者与操作者双方校验、模块包伪造身份清空、正式版+测试版身份合并、`upstreamUrl` 开发者回退解析；`promote_module.py` 不得再出现 `require_admin_promote` 或仅限站点管理员文案，`AGENTS.md` 与 `.github/copilot-instructions.md` 不得保留旧的仅限管理员转正规则。

## 26. 安全扫描全量 DEX、元数据与源码解压预算

- 根因：`sync_review_index.dex_strings` 与宿主 `ModuleSecurityScanner.dexStrings` 只扫描前 30 万条字符串，可被大量合法填充绕过；畸形 DEX 长字符串会拖死扫描；`collect_scan_text` 对超 4MB 条目静默跳过；云端 `validate_meta` 未校验 `settings/hotToggle/hotOff`，`host_enabled` 可被覆盖；宿主加载已停用 `hotToggle` 模块并因 `hotOff` 非空继续放行 Hook；实时活动查询失败时凭清单权限自动写白名单；WidgetLimit 导出广播信任 extras；源码 zip 直接 `archive.read` 无解压预算。
- 修复：云端与宿主 DEX 解析改为全量扫描并设置字符串数/单字符串/展开字符上限，异常和超限一律失败关闭；扫描函数捕获 `SecurityScanError` 转为驳回；`duplicate_detector` 复用解析器；`validate_meta` 增加 settings 项校验、保留键禁止、`hotToggle` 布尔与 `hotOff` 白名单校验，并增加 `enforce_hot_toggle_policy`；宿主强制 `host_enabled` 权威且过滤保留键，`loadPlugins` 仅加载启用模块、`hookDisabled` 未启用即跳过，保留现有热切换；实时活动仅放行已入白名单应用；WidgetLimit `MODULE_EVENT` 接收器使用宿主签名权限且忽略 extras 重读 `CompatRuntime.settings()`，独立开关使用模块签名权限；云端新增 `ZipReadBudget` 覆盖源码包所有读取路径。
- 回归门禁：`verify_source_builder.py` 的 `check_security_fixes_round` 必须覆盖 30 万条后恶意字符串命中、畸形 DEX 失败关闭、超大扫描条目拒绝、非法元数据拒绝、普通用户新增 hotToggle 拒绝、源码 zip 单项/累计超限拒绝；改动扫描、元数据、解压或宿主对应逻辑后必须完整跑校验并发布新测试版回读。

## GameBlur 1.7 原始 APK 更新被驳回且元数据丢失风险

- 现象：Issue #64 上传 `GameBlur_1.7.zip`（实为 `local.gamecube.sidebar.tint` 的旧版 Xposed APK）时，被查重以「上传的模块包编号 `local-gamecube-sidebar-tint` 与要更新的模块 `gameblur` 不一致」驳回；该包 versionCode=17 与线上 1.6 相同，且没有 `assets/module.json`，即使编号通过也会丢 `settings`、`hotToggle/hotOff` 并再次被版本校验拦住。
- 根因：`apk_to_package` 在 APK 没有 `assets/module.json` 时只能用 Android 包名推导模块编号；`apply_existing_update_metadata` 只在候选编号已等于标题目标时才继承展示元数据，既不继承完整设置元数据，也不处理版本名已升但 versionCode 未升；旧模块 `module.json` 的 `hotOff` 仍含已废弃保留键 `host_enabled`，会被新安全校验拒绝。
- 修复：新增 `_idDerived`、`_apkWithoutModuleJson`、`_sourceWithoutModuleJson` 内部标记；`apply_existing_update_metadata` 对推导编号按标题绑定目标（显式编号不一致仍拒绝），从线上模块包继承完整元数据并合并 `scope`，过滤 `hotOff` 的 `host_enabled`，版本名变化但 versionCode 未递增时自动设为线上最大 versionCode+1（同名版本仍拒绝）。GameBlur 1.7 适配源码同步修复 `isAlternateDock`（先按资源名识别 `edv_edge_dock`）并更新 `module.json`（version=1.7、versionCode=18、hotOff 删除 host_enabled）发布测试版。
- 回归门禁：`verify_source_builder.py` 的 `check_derived_apk_update_metadata` 校验编号绑定、设置/热切换继承、scope 合并、versionCode 自动递增、显式编号不一致拒绝与同名版本不抬号；发布前跑完整 verify，发布后回读线上 `modules.json` 与 `gameblur.zip` 确认 version=1.7/versionCode=18/hotToggle=true/settings 3 项/hotOff 3 项。

## 27. 上游监控漏登记 LiquidTab、扫描间隔过长且失败后重复尝试

- 现象：LiquidTab 液态底栏上游已发布 v3.0.3（2027-01-02 17:09），但 `module-upstream-sync` 没有任何待适配通知或自动动作。
- 根因：`scripts/module-upstream/upstreams.json` 只登记了 5 个模块，`liquidtab` 不在监听清单里；该模块是从测试版转正/修改进入正式版的，之前只在 `auto_publish_module.py` 上传成功时调用 `bind_upstream`，转正和修改信息没有补登记。同时工作流每 6 小时才扫一次，v3.0.3 发布时刚好错过上一轮扫描。
- 修复：把 `liquidtab`（`big-dictator/LiquidTab`）补进 `upstreams.json`；`edit_module.py` 与 `promote_module.py` 在模块信息修改、转正成功后都调用 `bind_upstream.bind_upstream` 补登记，`bind_upstream.py` 对已登记且仓库/适配器/上传者一致的情况不重复写文件；`sync_upstream.py` 在 `notifiedTag == tag` 时跳过同一失败版本的重复尝试，只有新版本或 `force_id` 才重试；`module-upstream-sync.yml` 从每 6 小时缩短为每 30 分钟（`7,37 * * * *`），避免错过新 Release。LiquidTab 本身仍是手工桥接适配，当前没有 `adapters/liquidtab.py`，机器人会先创建 `[上游更新待适配] liquidtab v3.0.3` Issue，不会自动发布未适配包。
- 回归门禁：`verify_source_builder.py` 的 `check_upstream_monitor_rules` 必须断言 30 分钟 cron、`liquidtab` 绑定、`notifiedTag` 去重、转正/修改补绑定调用及 AGENTS/copilot/README/FIX_LESSONS 规则同步；新模块上传、修改、转正后必须检查 `upstreams.json` 是否已登记。

