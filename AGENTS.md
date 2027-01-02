# 扩展模块适配规则（所有适配机器人与维护者永久遵守）

本仓库的 `scripts/module-upstream` 会把开源上游同步为豆包「对话通知」扩展模块。处理任何 `[上游更新待适配]` Issue、修改适配器、重打适配源码快照或修改宿主插件接口前，必须逐条执行以下规则；这些规则来自已经发生过的事故，后续同步不得再犯。

## 1. 上游调用的宿主能力不能空实现

- 适配桥接把上游 `XposedModule` / libxposed API 映射到宿主 `PluginContext` 时，禁止保留返回 `false`、空方法体或“宿主没有该能力”的占位实现。
- 上游每一项真实调用都必须转发到宿主实际能力，例如 FucSuperX 4.3.2 第 3 点：`XposedModule.deoptimize(Member)` → `PluginContext.deoptimize(Executable)` → 宿主 `HookEntry` 调用 libxposed `XposedInterface.deoptimize(Executable)`。旧宿主没有该方法时在适配桥接内 `catch (Throwable)` 降级并记日志。
- 宿主新增 `PluginContext` 方法时，必须同步更新 `scripts/module-upload/publish_module.py` 的 `PLUGIN_API_SOURCES` 和适配源码快照的 `api/`；`_common.copy_plugin_api` 负责补齐并校验 `PluginContext.deoptimize`，模板结构变化时必须报错，并在 `adapters/<id>_verify.py` 中检查非桩实现标记（如 `BG_CALLER_DEOPT`、`deoptimize unavailable`）。
- 修改宿主接口后必须完整构建宿主 APK（R8 不能删掉接口方法），并确认插件编译与宿主反射/调用签名一致。

## 2. 可选最终防线 / 兜底 Hook 失败绝不能中止主桥接

- 上游新增的“最终防线”、额外过滤或可选增强 Hook 安装失败时，只能记录日志并降级，禁止抛出异常终止主流程。
- 已发生事故：OriginOS-Notify-Island 2.0.10 的 `NativeHeadsUpGuard.install` 失败会 `throw new IllegalStateException` 并中止 `SourceBridge.install`，导致整个通知上岛完全失效。
- `origin-notify-island.py` 必须把该致命分支改为记录错误后继续；`origin-notify-island_verify.py` 必须检查 DEX 中存在 `continuing without final guard` 且不存在 `aborting SystemUI bridge`。
- 跨进程桥接的 Context 获取必须有空兜底：SystemUI 的 `Context#getApplicationContext()` 可能返回 null，`SourceBridge.attach` 必须回退保存原始 Context（`attached using raw context`），通知回调直接 `attach(listener)`，禁止 `attach(listener.getApplicationContext())`。桥接未成功挂接（`context == null`）时禁止抑制原生悬浮通知，避免“悬浮通知被隐藏但原子岛无内容”。已发生事故：通知上岛 20013 前每次通知回调在 `Wire.register` 抛 NPE，采集桥接永远无法建立；`origin-notify-island.py` 必须保留该补丁，`origin-notify-island_verify.py` 必须检查 `attached using raw context` 存在且 `listener.getApplicationContext` 不存在。
- 若上游代码结构变化导致补丁匹配失败，适配器必须抛错并让同步流程创建/更新 Issue 通知人工核对，禁止静默放过或盲目发布。

## 3. 每次同步的强制检查清单

- 新增 API/能力是否有真实映射，是否存在空实现桩或固定返回 `false`。
- 新增代码是否有 `throw new IllegalStateException`、fail-closed 异常或会阻断主入口的分支。
- 主入口 attach/初始化时机是否与宿主生命周期匹配，配置读取是否覆盖新增键（注意 helper 的 `SharedPreferences` no-op 编辑器/只读键）。
- 适配器与校验脚本是否覆盖上述不变量；先构建、运行 verify、再发布测试版，不能只凭上游离线源码测试通过就认为真机可用。

修改完成后同步更新 `scripts/module-upstream/README.md` 与校验脚本，确保下一轮自动同步仍保留这些修复。

## 4. 模块更新必须重载作用域进程，重打包必须递增 versionCode

- 宿主安装/更新扩展模块后，必须让已运行的作用域进程（如 `com.android.systemui`、`com.vivo.systemuiplugin`）结束并重新加载共享目录中的新 DEX。只替换 `plugin_<id>.dex` 或更新配置不会让已加载的旧 DEX 失效：插件加载表按 `id@token` 去重，旧进程可能一直执行旧代码。宿主更新已启用模块后必须终止对应作用域进程（`PluginStore.install` 调用 `killScopes`），仅靠用户手动切换开关或等待系统重启不算生效。
- 修复已发布模块时，即使上游版本号不变，也必须递增 `versionCode` 重新打包，确保宿主判定为更新并触发重装；禁止用相同 versionCode 覆盖共享 DEX 文件。已发生事故：通知上岛 2.0.10 修复包 20011 静态校验通过，但旧进程仍运行 20010/20011 的旧 DEX，导致真机“所有功能都用不了”。
- 发布门禁必须检查：最终 zip 内 `classes.dex` 含修复特征字符串且不含已知致命文案，versionCode 严格大于线上版本，模块简介与当前上游版本一致；发布后回读线上 `modules.json` 校验 versionCode/size/md5。
- 用户反馈“更新后功能完全失效”时，先排查运行进程是否仍加载旧 DEX（宿主是否重启作用域进程、LSPosed 是否注入对应进程），不要只重复改适配补丁就再次发布。

## 5. 每次修复必须写回规则与教训，机器人必须长期记住

- 每次修复扩展模块适配问题、宿主插件兼容问题或自动适配流程自身发现的问题后，必须把「现象、根因、修复、回归门禁」追加到 `scripts/module-upstream/FIX_LESSONS.md`，并同步更新相关 `AGENTS.md` / `.github/copilot-instructions.md` / `scripts/module-upstream/README.md` 与校验脚本。
- 只修当前模块包、不把根因写回机器人的规则、适配器或 verify 脚本，视为未完成；后续自动同步必须能从 `FIX_LESSONS.md` 和校验脚本中看到对应检查项，避免同类问题反复出现。
- **修复默认验收**：每次提交修复后，如果用户没有反驳、也没有反馈仍有问题，就默认该修复已确认有效；必须立即把该修复的根因、修复与校验门禁写入 `FIX_LESSONS.md` 及上述规则/脚本，无需等待用户再次明确确认。若用户后续反驳仍有问题，则继续修复并更新对应记录。

- `XposedHelpers.findMethodExact` 的参数类型列表没有末尾回调，禁止复用会丢弃最后一项的 `parameterTypes`；必须使用保留全部参数类型的 `classTypes`，并在类/方法缺失时通过 `CompatRuntime.log` 输出「未找到类 ...」「未找到方法 ...」诊断。`verify_source_builder.py` 必须断言这两项门禁。

## 6. 支持热切换的模块不能丢失 `hotToggle` 元数据

- 适配源码快照的 `module.json` 声明 `hotToggle: true` 时，发布包必须保留 `hotToggle` 和 `hotOff`。禁止只使用正式版索引里的旧元数据作为基础而丢掉这两个字段；`_common.preserve_hot_toggle` 负责带入，`fucsuperx.py`、`originmodifier.py` 必须在快照未声明 `hotToggle=true` 时报错。
- 宿主只有在模块包 `module.json` 明确声明 `hotToggle: true` 时，关闭/开启/删除模块才会走广播热切换而不调用 `killScopes`。字段丢失会表现为“开关或删除模块就自动重启系统界面”。已发生事故：FucSuperX 4.3.2（40302）适配包丢失 `hotToggle`，在正式版和测试版开关/删除都会重启系统界面。
- 支持热切换模块的 verify 必须检查最终 `module.json` 的 `hotToggle` 为 `true`，并检查 DEX 包含 `MODULE_EVENT`、`host_enabled` 和热切换接收器标记（如 FucSuperX 的 `conf receiver ready`）。后续同步必须保持该检查。


## 7. 通知正文不能空覆盖，宿主设置变更必须通过 `MODULE_EVENT` 实时同步

- 通知上岛读取通知文本时，禁止用可能为空的 `EXTRA_BIG_TEXT` 覆盖 `EXTRA_TEXT`，禁止用 `EXTRA_MESSAGES` 中空的 `text` 覆盖已有正文；标题和正文都必须取非空值并逐项回退，否则会出现“通知中心有内容，但展开原子岛卡片正文空白”。已发生事故：OriginOS-Notify-Island 2.0.10（20013）`SourceBridge.post` 的 `EXTRA_MESSAGES` 空项覆盖 `body`，20014 用 `patch_body_extraction` 修复。
- 宿主设置变更不是靠 `SharedPreferences` 回调，而是 `PluginStore.setSetting` 发送 `io.github.luoxiaohei_520.chatnotify.MODULE_EVENT` 广播（`id` + `settings` JSON 权威快照）；且宿主读取设置默认有 3 秒缓存。适配模板 `Prefs` 必须是可监听、可接收该广播的 SharedPreferences：收到本模块 `id` 的 `settings` 后更新快照并通知 listener，`enabled` 同时受 `host_enabled` 约束；`SourceBridge.attach`、`IslandHost.attach` 必须在取得 Context 后调用 `Prefs.attach(context)`。否则会出现“原子岛常驻开关打开后无效/要等重启”。已发生事故：OriginOS-Notify-Island 20013 的 `Prefs` 监听/edit 全是 no-op，常驻设置变化不触发 `IslandHost.settingsChanged()`。
- `origin-notify-island.py` 必须保留 `patch_body_extraction`、`patch_attach_context`、`patch_host_attach`、`patch_card_layout` 补丁，匹配不到必须报错；`origin-notify-island_verify.py` 必须检查 DEX 含 `Card height adaptive enabled`、`Notification newest message selected`、`Notification body fallback used`、`Landroid/text/StaticLayout$Builder;` 及 `io.github.luoxiaohei_520.chatnotify.MODULE_EVENT`、`host_enabled` 和设置项 `notify_resident`；同步更新 `notify-island-helpers.zip` 后再发布测试版。
- 展开卡片高度必须随正文行数自适应（恢复旧稳定包 1.1.14/2.0.7 的 `cardHeight(body)` 与 `onMeasure` 逻辑），空间不足时优先隐藏手柄、压缩顶部留白，禁止只按偏矮的 `musicCardHeight()` 固定高度把正文挤出不可见；消息数组必须按 `time` 取最新一条，空正文或 QQ 的 `"-"` 占位必须回退到 `EXTRA_TEXT`。

## 8. 模块索引发布必须并发安全，禁止整份回写旧 modules.json

- 所有修改正式版/测试版 `modules.json` 的流程（自动上传、转正移出测试版、下架）必须通过 Gitee contents API 读取最新索引与文件 sha，只局部替换或移除本模块条目，写入使用当前 sha；遇到 400/409/412/422 写入冲突必须重新读取最新索引后重试。
- 禁止在任务开始时读取整份 `modules.json`（尤其是带 60 秒缓存的 raw 地址）并在上传模块文件后整份回写，否则并发发布不同模块时会互相覆盖元数据，表现为正式版仍显示旧版本，zip 与索引摘要不一致导致「模块仓库数据异常」。
- 已发生事故：FucSuperX 4.3.2（40303）转正后与通知上岛 2.0.10 并发发布，通知上岛任务用旧索引覆盖了 FucSuperX 元数据，正式版显示 4.3.1 且无法下载；修复入口为 `atomic_index.py` 的 `read_live_index` / `mutate_live_index` / `replace_module_entry` / `remove_module_entry`。发布后必须回读线上索引与模块 zip 核对 version/size/md5；详细记录见 `FIX_LESSONS.md` 第 8 条。

## 9. 「原始开源链接」与「开源项目声明」必须分离

- 上传表单的「原始开源链接」写入 `upstreamUrl`，用于绑定自动更新并在模块详情页的「原始开源链接」分组展示；`bind_upstream.py` 只能读取 `upstreamUrl`，禁止再用 `openSource` 推断上游绑定。
- 「开源项目声明」写入 `openSource`，用于详情页展示模块用到的开源项目；手动上传表单必须提供独立填写项，格式为每行 `名称 | 链接 | 备注`（备注可选）。
- 上传流程由 `scripts/module-upload/open_source.py` 解析声明并屏蔽旧字段覆盖；新建上传未填写声明时自动从源码 zip 或 APK 的 `module.json` 读取 `openSource`，读到就写入，没有就不写；`[模块更新]` 未填写时沿用线上已有模块信息（名称、介绍、开发者、关注链接、兼容版本、原始开源链接与开源项目声明），更新表单明确填写后才覆盖，不得用「原始开源链接」补位。

## 10. 上传/修改的安全检测与驳回清理

- 上传和替换模块包时必须同时执行 VirusTotal 检测与本地静态检测；本地静态检测除危险 API 外，还必须覆盖 Root 提权与宿主 root 桥接（`su -c/s`、`/system/bin/su` 等 root 路径、`su` + `-c` 参数组合、`FanBridgeService`、`com.liquidglass.chatnotify.FanBridge`、`modules_refresh/launch/manager`、宿主内部接口（`MainActivity`/`ConfigProvider`/`PluginStore`/`NativeGuard`/`RuntimeGate`/`UpdateChecker`/`HookEntry`/`ScopeStatus`/`DebugLogExport`/`ScopeGuard`/`SafeNet`/`ModuleSecurityScanner` 等 `com.liquidglass.chatnotify.*` 非公开插件 API 类）与宿主 Root 桥接函数（`probeRoot`/`runRootCapture`/`runRootCaptureCode`/`runRootCommand`/`runWithRoot`/`killScopeProcess`/`killScopes`）；仅允许官方模块 `originmodifier` 合法调用 ConfigProvider root 代理，`fan_rpm_cache` 是共享设置键不单独按桥接拦截）、格机/破坏性代码或脚本（`rm -rf` 绝对路径/变量路径、`mkfs`（含 `mkfs.ext4`）、`dd` 写入设备/分区或 `dd if=/dev/zero/random/urandom`、`chattr +i` 锁定文件、`chmod -R` 使用 `000`/`111` 等纯 `0/1` 权限递归作用于 `/data`、`/system`、根目录等关键路径、`>`/`>>`/`>|` 等重定向写入设备或系统分区（含根目录 `/`、`/dev/*`，以及 `/dev/block`、`/dev/mapper`、`/dev/sd*`、`/dev/mmcblk*`、`/system`、`/vendor`、`/boot`、`/data/system`、`/proc/sysrq-trigger`）、`fastboot -w/erase/format`、`wipe data/userdata`、`--wipe_data`、`reboot recovery/bootloader`、`format /data` 等）和敏感权限（短信、通话记录、联系人、相机、录音、定位、手机状态、无障碍、设备管理器、通知使用权、所有文件、安装/卸载应用、悬浮窗、查询所有应用、安全设置等；普通 `INTERNET` 不算敏感权限）。
- 本地静态检测命中 Root 提权与宿主 root 桥接、格机/破坏性脚本或敏感权限时，与 VirusTotal 发现风险一样走 `ModuleRejected` 自动驳回：评论写明驳回原因，标记「已驳回」，关闭为 `not_planned`，不得只作为普通失败处理。
- 驳回清理前必须先读取对应仓库实时索引：若同编号模块已存在（包括更新被驳回、维护者提交坏包、恶意冒用已有编号），必须完整保留原模块条目与全部文件，只驳回本次提交；严禁调用清理删除已有模块。只有确认索引中不存在该编号时，才可调用 `module_files.cleanup_module` 清理本次上传可能留下的孤儿文件（`modules/<id>.zip`、`source/<id>/`、`images/<id>-*`、`adapters-src/<id>.zip`），且 `remove_index=False`；清理必须严格按模块编号精确匹配，禁止误删其他模块或公共文件。
- 上传扫描必须同时扫描原始上传包和最终规范包：源码 zip 里的 `.sh/.py/.js` 等脚本也要纳入检测，不能只扫描最终只含 `module.json` + `classes.dex` 的包。
- 同一 GitHub 账号累计两次上传命中恶意代码（含 Root 提权/宿主 root 桥接）或格机/破坏性代码的模块（以 `ModuleRejected` 自动驳回的 Issue 去重计数，同一 Issue 编辑重跑不重复计数）时，必须通过 `blocklist.py` 原子更新 `.github/upload-blocklist.json` 自动永久拉黑该账号，给 Issue 加「永久拉黑」标签并关闭为 `not_planned`。被拉黑账号的后续上传 Issue 必须在解析和检测前直接拦截关闭；第一次恶意上传只记录 1/2 并警告，单纯命中敏感权限不单独计入恶意次数。

## 11. 源码包必须同时支持 Java 与 Kotlin

- 源码发布流程必须支持 `.java`、`.kt` 以及 Java/Kotlin 混编；不得再以「只支持 Java 源码」拒绝 Kotlin 项目。构建机必须安装 Kotlin 编译器（`module-upload.yml` 中的 Kotlin 2.0.21），`publish_module.py` 的 `build_source_package` 负责 kotlinc 编译、javac 编译与 D8 合成单一 `classes.dex`。
- Kotlin 模块必须打包 `kotlin-stdlib` 进最终 DEX（宿主 R8 混淆后不能依赖父 ClassLoader 的 Kotlin 运行时）；Xposed 入口支持 `class` 无参构造与 Kotlin `object` 的 `INSTANCE` 单例，兼容 `assets/xposed_init`、`IXposedHookLoadPackage` 的 Kotlin 冒号写法以及 Gradle Kotlin DSL 的 `namespace`/`versionCode`/`versionName`。
- 完整 Android 工程里与 Hook 无关的 UI 源码（例如 Compose `MainActivity`）不进入源码构建闭包；只编译入口类及其传递依赖，并自动生成最小 `BuildConfig`。Xposed 兼容层必须提供 `XposedBridge.hookMethod`、`XposedHelpers.findMethodExact`、`callMethod`、字段读写等常用反射 API，不能留空实现。
- 回归门禁：`scripts/module-upload/verify_source_builder.py` 在 `module-upload.yml` 每次运行前必须通过，覆盖 Kotlin Xposed、Kotlin 原生 `ChatNotifyPlugin` 与 Java Xposed 三种构建；改动构建器后必须本地用 `build_source_package` 验证真实 Kotlin 源码包并检查 DEX 含入口类与 `kotlin/jvm/internal/Intrinsics`。

## 12. 系统框架作用域必须归一为 `system`，更新日志不能收录隐藏注释

- Xposed/LSPosed 清单里的范围包名 `android` 在宿主模块仓库中对应 `system`（系统框架），发布脚本必须在入库前把 `android`（大小写不敏感）归一为 `system`，禁止把 `android` 原样写入 `module.json` 和 `modules.json`；否则宿主会将它显示成「Android 系统（android）」且插件不会注入系统框架进程。
- `scope` 与 `scopeNames` 键只允许 `system`（`android`/`System` 归一）或标准 Android 包名；上传端 `validate_meta` 必须直接拒绝含空白、斜杠、shell 元字符等非法作用域。
- `scopeNames` 中指向 `android` 的键必须同步归一为 `system`，其余包名保持原样并去重。
- GitHub Issue 中用于触发编辑的 `<!-- ... -->` 隐藏注释、HTML 注释不得进入 `updateLog`；`normalize_changelog` 必须先剔除全部 HTML 注释再分条规范为「1. …」。
- 回归门禁：`scripts/module-upload/verify_source_builder.py` 必须覆盖 `android`/`System` → `system` 与 `scopeNames` 键归一，以及隐藏注释剔除；真实 Issue #13 源码包重新解析后必须得到 `scope: ["system"]`。

## 13. 系统框架模块加载必须双向修正包名，宿主刷新与更新必须按 `system` 匹配

- 仓库元数据以 `system` 表示系统框架，但原 Xposed 模块入口通常按标准包名 `android` 判断（如 `RearLightHook` 的 `SYSTEM_PACKAGE = "android"`）；`XposedPluginAdapter` 调用原模块前必须把 `context.packageName()` 的 `system` 转换为 `android`，再设置 `param.packageName`，否则原模块会直接 `return` 不安装任何 Hook。禁止把仓库 `scope` 改回 `android` 来绕过。
- 宿主 `HookEntry.loadPlugins` 必须把 libxposed 在系统框架进程上报的 `android` 归一为 `system`（仅当 `isSystemServerProcess()`），保证远程配置监听器、模块启停和安装更新触发的动态加载能匹配仓库 `scope=["system"]`；首次加载和重试都沿用归一后的作用域。
- 宿主更新 `system` 作用域模块时不能沿用旧 token（`killScopes` 不会结束系统框架进程），必须生成新 token 使旧 Hook 的 `hookDisabled()` 生效，再由配置刷新加载新 DEX；其它作用域维持旧 token + 重启作用域的既有逻辑。
- 回归门禁：`verify_source_builder.py` 必须校验适配器包含 `system` → `android` 转换与 `param.packageName` 赋值；发布后用 `dexdump`/字符串检查确认新 DEX 含转换逻辑，并回读模块索引 `scope=["system"]`、递增 `versionCode`、`size`/`md5` 一致；宿主修复后需重新发版，系统框架需重启一次以加载新版 HookEntry。

## 14. 系统框架目标类必须通过系统服务 ClassLoader 解析，加载失败必须让宿主重试

- `system_server` 的 `onPackageReady` 在 `LoadedApkCreateCLHooker` 阶段就会触发，传入的 `PackageLoadedParam` 默认 ClassLoader 不是系统服务 ClassLoader，看不到 `/system/framework/vivo-services.jar` 中的 `com.vivo.services.vivolight.*` 等类；且宿主一旦把 `id@token` 写入 `loadedPlugins`，后续 `onSystemServerStarting` 的正确 `selfLoader` 重试就会被跳过。
- 兼容层 `XposedPluginAdapter` 捕获模块异常后必须写日志并抛回宿主，禁止吞掉异常让宿主误判加载成功；系统框架模块在候选 loader 无法加载目标类时必须抛错等待宿主用正确 `selfLoader` 重试，不得以错误 loader 继续安装 Hook。
- `XposedHelpers.findClass` 必须逐级尝试传入 loader 及父级、`Thread.currentThread().getContextClassLoader()` 及父级，最后再 `Class.forName(className)`，作为附加兜底。
- 回归门禁：`verify_source_builder.py` 必须断言兼容层含线程上下文 loader 回退与适配器异常重抛（`throw new RuntimeException(error);`）；系统框架模块发布前用目标固件 dex 跑离线类/方法校验，真机日志不得再出现「未找到类」；宿主后续在 `onPackageReady` 优先使用 `onSystemServerStarting` 保存的 `selfLoader`。

## 15. 快照适配同步新上游必须同步页面/设置元数据，失败通知不能重复刷屏

- 快照适配器（FucSuperX、OriginModifier 等）遇到新上游版本时，必须更新 `adapters-src/<id>.zip` 的 `snapshot.json`（`tag`/`sourceTag` 必须与上游一致）、适配源码与 `module.json`；不能只改源码版本而让新功能的设置页/选项缺失。
- 适配器发布元数据不能只继承旧索引的 `settings`/`pages`：FucSuperX 的 `fucsuperx.py` 必须调用 `apply_snapshot_meta` 合并快照中的 `name/summary/description/author/scope/scopeNames/systems/minHost/authorLinks/openSource/settings/pages`；保留 `hotToggle`/`hotOff` 与 `preserve_hot_toggle`；简介固定为 `OriginOS 7 液态玻璃与界面定制模块`，快照简介或入口被改动时必须报错。
- verify 必须检查新上游新增的关键类、设置项、页面与选项（例如 FucSuperX 4.4.1 的 `LauncherRecents`、`RecentsConfig`、`IosLayout`、`SbWifiGeometry`、`recents_*`、`sb_capsule_ios_*`、`sb_capsule_wifi_style`、`sb_capsule_gap`、`recents` 页面和 `sb_capsule_style=5`），并继续检查热切换标记。
- `notify_issue` 向已存在 Issue 追加评论前必须比对已有评论正文，相同失败正文只保留一条；重试仍可继续执行，但不得每次定时扫描重复刷屏。
- 回归门禁：每次更新快照后本地用 `fucsuperx.py` 构建并运行 `fucsuperx_verify.py`；发布后回读测试版 `modules.json` 与模块 zip，确认版本、size/md5、settings/pages、`hotToggle` 与简介一致。

## 16. 扩展模块上传/编辑/降级/转正/下架必须按不可变 GitHub 数字 ID 鉴权

- 管理员只认 GitHub 不可变数字 ID `364814996`（登录名 `LuoXiaohei-520` 仅用于展示/@）；编辑、降级、下架必须同时校验 Issue 作者 ID 与触发操作的 `ACTOR_ID` 均为管理员 ID，缺少 ID 一律拒绝，不得再只比对登录名。上传 Issue 的 `ISSUE_AUTHOR_ID` 必须等于 `ACTOR_ID`，或 `ACTOR_ID` 为管理员（管理员可代为编辑发布）；`uploaderId` 始终取自 Issue 作者 ID，不信任模块包/用户输入。
- 模块更新授权认 `uploaderId`、管理员在「维护者 GitHub 账号」里显式绑定的 `maintainers[].id`（最多 20 个，仅管理员可通过模块修改表单用数字 ID 或「用户名 | 数字ID」绑定）以及 `developers[].id`（由线上模块已有 `upstreamUrl` 的 GitHub 仓库所有者解析得到，只信任不可变数字 ID；上传者表单/模块包不得自填 `developers`）。查重豁免仍只认 `uploaderId` 与显式 `maintainers[].id`，开发者关注链接与开源项目依赖声明不授权。已有模块上传、转正、降级、编辑都必须保留线上索引中的 `uploader/uploaderId/maintainers/developers`，不得被模块包里的值覆盖；管理员修改 `upstreamUrl` 时同步重算 `developers`。正式版转正仅允许原上传者（`uploaderId`）、原始开源模块开发者（`developers[].id`）或站点管理员发起：Issue 作者与 `ACTOR_ID` 都必须属于允许集合，缺少数字 ID 一律拒绝；缺少 `developers` 的旧条目可从已验签索引条目的 `upstreamUrl` 解析 GitHub 不可变数字 ID，禁止用可改登录名兜底；转正前必须用正式版与测试版已验签索引合并的身份覆盖/清空模块包里的 `uploader/uploaderId/maintainers/developers`，不得信任模块包自称身份；显式维护者没有转正权限；降级仍仅管理员；转正仍保留合并后的线上身份字段。
- 上传附件只允许 `https://github.com/user-attachments/`、GitHub 仓库 `assets/releases/raw/archive`、`user-images/private-user-images/objects.githubusercontent.com` 及固定 Gitee 模块仓库 raw 前缀；下载绝不携带 `Authorization`，禁用自动重定向，逐跳校验重定向目标（仅放行 raw/release-assets/github-releases 等可信主机）；`github.com:443@evil.com` 等 userinfo 伪装、`..`/编码穿越、fragment 与反斜杠全部拒绝。原始开源链接只允许 `https://` 的 GitHub/Gitee 仓库，`link_source.py` 的下载与 `_zip_repo` 同样不带 token、不放行任意重定向域名并跳过符号链接。
- 黑名单 `.github/upload-blocklist.json` 必须优先按 `id:<数字ID>` 记录和查询，同时兼容旧登录名键，防止改名绕过；Issue 模板中 `模块上传` 与 `模块修改` 必须保留「维护者 GitHub 账号」字段，`sync_edit_templates.py` 负责把线上模块的维护者同步进 `module-edit-*.yml`；所有模块相关 workflow 必须传递 `ISSUE_AUTHOR_ID` 与 `ACTOR_ID`，`admin-verify.yml` 按 Issue 作者数字 ID 判定。回归门禁：`verify_source_builder.py` 必须断言附件 URL 白名单、数字 ID 鉴权与 workflow 传递身份编号。


## 17. 云端上传更新管理与严格版本门禁

- App「上传模块」「上传方案」按钮文案为「上传更新模块」「上传更新方案」；点击弹窗必须同时提供「更新」「前往上传」「取消」三个操作：「更新」进入「云端上传更新管理」页（`CloudUploadUpdatePage`），按当前账号筛选其上传、被绑定维护者或作为原始开源模块开发者可更新的目标列表，选择后打开对应 GitHub 云端更新表单（`module-update.yml` / `temproot-update.yml`，标题预填 `[模块更新] <编号>` / `[方案更新] <标识>`）；「前往上传」保留新模块/新方案上传入口。
- App 端用户名筛选仅用于展示，不持有 GitHub token，也不作为权限边界；云端必须按 GitHub 不可变数字 ID 校验操作者是否为管理员、原上传者（`uploaderId`）、显式维护者（`maintainers[].id`）或原始开源模块开发者（`developers[].id`），并跨正式版与测试版合并身份后统一鉴权，禁止因某一通道缺少 `uploaderId` 误拒原上传者或丢失维护者/开发者身份。
- `[模块更新]` 必须校验上传包 `id` 与标题目标一致、目标模块存在、`versionCode` 严格高于正式版和测试版当前版本（管理员同样不得降级或同版本覆盖），并执行原有 VirusTotal 与本地安全检测；`[方案更新]` 必须校验方案标识一致、目标存在、`versionCode` 严格高于当前版本且禁止自动 `old+1`，并执行原有方案校验与安全检测。任何驳回都不得删除或改动原目标模块/方案。
- `module-update.yml` 必须提供模块名称、介绍、开发者、关注链接、系统版本、机型、作用域版本、原始开源链接、开源项目声明和更新日志选填项；`[模块更新]` 自动对比同编号的测试版/正式版已有模块，未在表单填写的信息沿用线上原值（先测试版后正式版补齐），表单填写项优先覆盖，模块包内新值不得覆盖这些展示信息；管理员替换模块包同样先继承线上信息再应用修改表单。
- `temproot-update.yml` 必须提供方案名称、开发者、开发者关注链接、适用设备、支持的管理器、风险提示、方案简介、方案说明、开源项目声明和更新日志选填项；`[方案更新]` 从方案包提取信息时，未在表单填写的展示信息必须优先沿用线上已有方案，方案包自动识别值只能给原本没有该信息的方案兜底，表单填写项优先覆盖；更新脚本改动后必须同步更新 `temproot-upload.yml` 的脚本提交 SHA 与 SHA256，并重新校验签名、审核和发布流程。回归门禁：`verify_source_builder.py` 必须断言两个更新模板包含上述字段及元信息继承逻辑。
- 回归门禁：`verify_source_builder.py` 必须断言更新标题解析、两个更新模板与 workflow 的 `[模块更新]`/`[方案更新]` 支持、`ISSUE_TITLE` 传递、严格版本提示及驳回保留已有模块逻辑；发布后用真实更新表单验证高版本可发布、同版本/低版本/无权限/编号不一致均被驳回且线上旧版本保持完整。

## 18. 热切换必须完整原地生效，不能交半成品

- 声明 `hotToggle: true` 的扩展模块，总开关、模块内单应用开关以及各设置开关都必须原地热停用、热恢复；禁止靠杀进程或重启作用域第三方应用冒充“立即生效”，也不得只做完其中一类开关就发布。
- 总开关关闭时，后台运行的作用域第三方应用切回前台不得卡死：窗口 visibility/preDraw 监听器在模块停用时必须返回 `true` 跳过本模块绘制，禁止返回 `false` 取消整窗绘制遍历。
- 热恢复必须读取实时配置（广播/轮询/`onPostResume` 刷新并推送给适配器），运行时钩子不得读启动缓存后一直等重启；关闭时还原原生底栏/顶栏/模糊/insets/padding/背景/elevation/alpha，保留原生视图快照，重新打开时重建或挂回液态视图。
- 单应用开关关闭必须立刻还原该应用原生界面并停用对应钩子，不得要求重启应用才生效；每个适配器都要核对停用清理、原生视图快照与重新启用路径。
- 回归门禁：涉及热切换的模块必须静态检查停用监听器无 `return false`、门控为实时读取、适配器有 `onHostDeactivated`/恢复路径与重建入口；离线编译通过不算验证，发布前必须覆盖“总开关关闭后进后台应用不卡死、重开立即恢复、单应用开关立即生效”三项，未真机验证要在交付说明中明确标注。
- 已发生事故：LiquidTab 3.0.8 关闭总开关后进入后台高德/B站等应用卡死，重开总开关不恢复液态底栏和顶栏，应用列表单开关关闭后仍需重启应用；3.0.9 才补齐原地停用/热恢复。

## 21. 所有模块/方案索引写入必须重新签名，禁止保留旧签名

- `modules.json` 与 `schemes.json` 使用 Ed25519 离线签名（`scripts/module-upload/release_signing.py`，密钥只通过环境变量 `MODULE_SIGNING_KEY` 提供）。任何读取索引的发布/修改/降级/转正/下架/上游同步流程都必须先 `verify_index`，任何写入都必须对新增或修改的模块/方案条目调用 `sign_module_entry` / `sign_scheme_entry`，再调用 `sign_index` 重新签整份索引，禁止只改内容保留旧签名。
- 已发生事故：2026-12-28 自动发布测试版模块 `com-gamecube-shoulderunlock` 时，云端发布脚本未签名模块条目且未重签 `modules.json`，宿主校验失败并提示「模块仓库签名校验失败，已拒绝使用该索引」，导致新模块无法显示。
- 必须签名的云端路径：`publish_module.py` 的 `publish`、`atomic_index.py` 的 `mutate_live_index` / `replace_module_entry` / `publish_admin_downgrade`、`edit_module.py`、`downgrade_module.py`、`promote_module.py`、`scripts/module-upstream/sync_upstream.py`、`temproot_admin.py`，以及临时 Root Gitee 仓库 `tools/auto_publish_scheme.py`（workflow 固定 SHA 必须指向已包含签名逻辑的版本）。
- 所有会写索引或读取签名索引的 workflow（module-upload/edit/promote/unlist/downgrade/upstream-sync、temproot-upload/admin）必须传递 `MODULE_SIGNING_KEY: ${{ secrets.MODULE_SIGNING_KEY }}`；缺少密钥时必须报错拒绝发布，不能写回未签名索引。
- 回归门禁：`verify_source_builder.py` 必须断言上述脚本包含签名调用、上述 workflow 传递 `MODULE_SIGNING_KEY`；发布后回读线上 `modules.json` / `schemes.json` 验证索引与条目签名通过。

## 22. 源码构建器禁止把编译期桩类打进模块 DEX

- 上传源码 zip 里可能存在只用于编译的桩类，例如 `stub_src/vivo/util/FtInputFilterUtil.java`（注释标明 `Compile-only stub`，真实实现位于目标设备框架）。这些桩类必须只参与编译，绝不能进入最终 `classes.dex`；否则会覆盖目标系统的真实 `vivo.util.FtInputFilterUtil`，使 `setInputFilter` 恒返回 `false`、`InputFilterListener.dispatchInputEvent` 为空实现，模块看似能装但功能残血（已发生事故：`com-gamecube-shoulderunlock` 1.11 的五操作过滤器被桩类盖掉，只剩旧注入兜底，物理触摸透传与同流合成失效；1.12 重新构建去除桩类后恢复完整五操作）。
- `publish_module.py` 的 `build_source_package` 必须把 `stub_src`/`stubs`/`stub`/`compileonly`/`compile_only`/`compile-only`/`provided` 目录或含 `Compile-only stub`/`仅用于编译` 标记的源码分离出来，只编译到独立 `compile-only-stub.jar` 作为 javac/kotlinc 编译期 classpath 和 D8 `--lib`，不得加入主 `classes.jar` 或 DEX 输入；构建结束必须用 DEX `class_defs` 校验桩类（含内部类）没有定义进模块 DEX，否则直接报错拒绝发布。
- 回归门禁：`scripts/module-upload/verify_source_builder.py` 的 `check_compile_only_stub_excluded` 必须用带 `stub_src/vivo/util/FtInputFilterUtil.java` 的 Java Xposed 源码包构建，断言主入口类与适配器存在、桩类及其内部类不在 DEX `class_defs` 中、主代码仍保留对外部真实框架类的引用；发布源码包后回读线上 DEX 与索引校验版本、size/md5 与桩类排除结果。任何源码构建器或上传流程改动都必须跑该回归，不能只看编译通过就发布。


## 23. 云端与宿主安全加固规则（每次改发布流程必查）

- 所有 Gitee API 请求必须用 `Authorization: Bearer <token>` 请求头，禁止把 `access_token` 放在 URL 查询参数；所有异常、Issue 评论、日志、驳回说明必须先经 `security_utils.redact_secrets` / `safe_exception_text` 脱敏，禁止把原始异常直接贴到公开 Issue。
- 已有模块更新在 `publish()` 内还要做一次不可变数字 ID 授权（管理员/原上传者/显式维护者/原始开发者），不能只依赖查重入口；重复检测、下架回读、降级历史、修改表单模板同步读取的模块/方案索引必须 `release_signing.verify_index` 验签；正式版转正按正式版与测试版已验签索引合并后的 `uploaderId`、`developers[].id` 或站点管理员数字 ID 鉴权，Issue 作者与操作者都必须在允许集合内，模块包自称身份一律清除不得信任，上传者/开发者可按规则转正，显式维护者没有转正权限，降级仍仅管理员；云端转正已放开，App 测试版详情页的「转到正式版」入口在本地端同步前仍只对管理员显示。
- 管理员审批采用 `GITHUB_EVENT_PATH` 事件快照（Issue body/title/user/labels 与 comment），禁止在审批后重新拉取实时 Issue body 造成 TOCTOU；workflow 传入 `GITHUB_EVENT_ACTION`。
- 构建（javac/kotlinc/aapt2）、上游适配器、git 子进程只能继承最小工具链环境变量，绝不透传 `GITEE_TOKEN`、`GITHUB_TOKEN`、`MODULE_SIGNING_KEY`、`VIRUSTOTAL_API_KEY`；issue 触发 workflow 顶层权限用 `contents: read` + `issues: write`，只有独立的 `sync-templates` job 才申请 `contents: write`；下载的 Kotlin 编译器必须校验固定 SHA256，pip 依赖固定版本。
- 上游同步必须先 `safe_extract_archive`（限制条目数/单文件与总解压体积、拒绝绝对路径/`..`/符号链接）再运行适配器；发布测试版前必须执行 `local_security_scan` 和（有密钥时）VirusTotal 扫描，扫描不通过不得发布；上游发布使用 `ACTOR_ID=OWNER_ID` 通过 `publish()` 二次鉴权。
- 公告图片下载必须逐跳校验白名单主机并将域名解析出的全部 IP 限制为公网地址，使用固定 IP + `server_hostname` 的 HTTPS 连接，禁止 DNS 重绑定访问内网/回环/链路本地/保留地址。
- 宿主扩展模块隔离：`PluginApiLoader` 与 `hostClassLoader()` 必须拒绝 `com.liquidglass.chatnotify.*` 内部类，只放行 `com.liquidglass.chatnotify.plugin.*` 公开 API；`SystemServerTargetLoader` 不得回退宿主模块加载器；模块 DEX 扫描与运行时类加载隔离同时生效，不能只靠原始字符串匹配。
- `SuperXAllUnlock` 的 CLI 载荷 AES key/IV 必须由 APK 签名证书派生，禁止在源码硬编码；临时 DEX 必须写入 `0700` 随机目录、文件 `0600`，退出/异常都必须清理。
- 回归门禁：`verify_source_builder.py` 的 `check_security_hardening` 必须覆盖上述云端规则；宿主安全改动必须跑 `assembleRelease`，确认旧模块隔离与核心功能不回退。


## 24. 云端发布链路安全加固：源码路径、元数据/索引上限、公告图片与清理范围

- 源码构建写入临时目录前必须校验每个源码条目路径：`publish_module.py` 的 `normalize_source_name` / `source_target` 拒绝绝对路径、Windows 盘符、反斜杠伪装、`..` 与空路径，所有 `sources`/`stub-sources` 和生成的 `BuildConfig.java` 都必须落在临时目录内；`package`/`namespace` 必须通过 Java 包名正则校验，禁止用包名拼接 `generated` 目录写出临时目录。含非法路径的源码 zip 直接拒绝，不能静默跳过。
- 云端模块包大小上限必须与客户端一致：模块包 16MB、`classes.dex` 12MB、`module.json` 256KB；`parse_module_files`、`load_package`、`apk_to_package`、`build_canonical_package`、`duplicate_detector.py`、编辑/转正/降级脚本和提示文案必须同步，禁止云端放行而客户端装不上。`module.json` 元数据只保留白名单字段（`id/name/summary/description/author/authorLinks/version/versionCode/entry/scope/scopeNames/systems/devices/scopeVersions/minHost/settings/pages/preview/openSource/upstreamUrl/applyHint/hotToggle/hotOff/permissions/uploader/uploaderId/maintainers/developers/updateLog`），未知字段一律剔除；`size/md5/sha256/packageSignature/downloadUrl` 等发布输出字段不得信任输入；元数据序列化后不得超过 256KB。
- 模块索引写入必须有大小门禁：`publish_module.py` 的 `encode_index` 限制整份 `modules.json` 不超过 2MB，`ensure_index_entry_size` 限制单条索引条目不超过 256KB；`atomic_index.py` 的 `mutate_live_index` 在签名和写入前再次检查单条与整份索引大小，覆盖发布、编辑、转正、降级、下架等所有写入路径，超限直接拒绝，避免坏索引导致客户端拉取扩展模块列表失败。
- `auto_publish_module.py` 必须显式 `import json`（黑名单拒绝分支依赖 `json.dumps`）；`blocklist.py` 必须显式 `import security_utils`（恶意记录异常分支依赖 `safe_exception_text`），禁止依赖隐式导入导致异常路径 `NameError`。
- 公告图片必须固定到官方仓库 `announcement-images/<sha256前32位>.<ext>` 的不可变提交 URL；`announcement_admin.py` 只把匹配 `/LuoXiaohei520/chatnotify-modules-beta/raw/<40位小写提交号>/announcement-images/<32位小写十六进制>.(jpg|png|gif|webp)` 的链接视为已镜像，其他 Gitee/GitHub 图片一律下载后上传官方仓库再返回固定提交链接；`validate_images` 只接受这类官方固定提交链接，禁止继续信任可被外部仓库修改或删除的图片地址。
- 下架与转正清理图片只能按 `images/{module_id}-*` / `images/{module_id}.*` 的归属规则删除（`module_image_paths`），禁止根据模块条目里的 `preview` 字段解析任意 `/raw/master/images/...` 路径删除其他模块图片。
- 宿主 `SafeNet.validateUrl()` 除协议、域名和用户信息外必须拒绝非标准端口：`https` 只允许默认 443，`http` 仅允许默认 80，显式写出的其他端口一律抛出 `IOException`，重定向逐跳复用同一校验。
- 回归门禁：`verify_source_builder.py` 的 `check_cloud_hardening_round` 必须断言非法源码路径/包名拒绝、`module.json` 未知字段剔除与 256KB 上限、索引单条/整份上限、两个缺失 import、公告图片固定提交白名单与 `validate_images` 拒绝非固定链接、下架/转正不再读取 `preview` 删图；修改上述文件后必须跑完整校验并在发布后回读线上索引/公告数据确认兼容。

## 25. 模块转正必须支持纯按钮工具模块，并容忍 Gitee 写接口超时

- 纯按钮工具模块 `com-vivo-superx-unlock` 的 `classes.dex` 是加密占位数据，宿主 `isUtilityToolModule` 不加载其 DEX；转正、修改信息、降级和查重读取该模块时必须使用 `publish_module.is_utility_tool_module()` 放行非 dex 占位内容（`load_package(..., allow_non_dex=True)` 或直接跳过代码查重），其他模块仍严格校验 `dex\n` 魔数。禁止在转正时对所有模块放宽 dex 校验。
- Gitee contents API 写入可能超时：`gitee_request` 的 GET 请求和 `put_file` / `atomic_index.mutate_live_index` / `version_history.record_version` / 下架删文件都必须对网络异常与 429/5xx 做重试；小文件写入超时使用 `GITEE_WRITE_TIMEOUT=300`、最多 `MAX_GITEE_ATTEMPTS=4` 次，每次用 `git_blob_sha` 对比线上文件 blob sha；`GIT_PUSH_THRESHOLD=64KB`：达到阈值的文件（`classes.dex`、模块 zip、`modules.json`）及模块索引写入走 `put_file_via_git()`：无 blob 浅克隆（`--filter=blob:none --no-checkout --depth 1`）+ `read-tree HEAD` + 提交 + `git push`，失败最多重试 5 次，`API_FALLBACK_MAX_BYTES=512KB` 以内的小文件失败后回退 contents API；小文件直接走 contents API；删除文件优先 `delete_file_via_git()` 并回退 API。禁止继续用 contents API 硬等大文件超时。转正失败评论必须包含具体哪个文件写入失败或重试耗尽原因，不能只报裸 `TimeoutError`。
- 回归门禁：`verify_source_builder.py` 的 `check_cloud_hardening_round` 必须断言纯按钮工具模块默认仍被拒绝非 dex、`allow_non_dex=True` 可解析、`promote_module.py` 与 `duplicate_detector.py` 使用 `is_utility_tool_module`、`publish_module.py` 含 `MAX_GITEE_ATTEMPTS` / `GITEE_WRITE_TIMEOUT` / `GIT_PUSH_THRESHOLD` / `put_file_via_git` / `git_blob_sha` / `is_retryable_gitee_status`，以及 `atomic_index.py` / `version_history.py` / `unlist_module.py` 的 `requests.RequestException` 重试。已发生事故：#48/#49 转正因 Gitee API 写超时失败，#50 因 `com-vivo-superx-unlock` 占位 dex 被误判非有效 dex 而失败。

## 26. 源码构建器必须兼容标准 Xposed API（防止上传后才编译失败）

- 兼容层必须提供 `XC_MethodReplacement.returnConstant(...)`、`DO_NOTHING`、`XCallback` 优先级构造、`XC_MethodHook.getResultOrThrowable()`、`XposedBridge.invokeOriginalMethod` / `unhookMethod` / `getXposedVersion` 及 `XposedHelpers` 常用字段、构造与附加字段 API，不能只覆盖个别样例。
- 已发生事故：2027-01-01 上传「解除桌面原子组件上限限制」源码包（Issue #54）时，`WidgetLimitHook.kt` 调用 `XC_MethodReplacement.returnConstant(true)` 被源码构建器报 unresolved reference，导致自动发布失败；补齐标准 API 后构建通过。
- 回归门禁：`verify_source_builder.py` 的 `check_xposed_replacement_api` 必须用调用 `returnConstant(true)` / `returnConstant(int, Object)` / `DO_NOTHING` 的 Kotlin Xposed 源码包实际构建并断言 DEX 含 `XC_MethodReplacement`；改动兼容层后必须重跑完整 verify，并用真实失败源码包本地 `build_source_package` 复验。

## 27. 管理员不受每日上传/更新次数限制

- 扩展模块上传与更新共用的每日次数限制（`auto_publish_module.py` 的 `_enforce_daily_limit`）只限制普通账号；Issue 作者或操作者为管理员（`OWNER_ID`）时直接放行，不读取也不拦截今日上传次数。
- 表单说明必须同步写明「管理员不受每日次数限制」；临时 Root 方案上传链路目前无每日次数限制，若以后新增必须同样给管理员豁免。
- 已发生事故：2027-01-01 管理员账号更新 `fucsuperx`（Issue #55）时被「今天已成功提交 2 次」拦截；`verify_source_builder.py` 的 `check_upload_identity_security` 必须分别验证管理员放行与普通账号超限仍被拦截。

## 28. 本地安全扫描的 DEX 只解析字符串常量，短词规则必须要求真实相邻

- 上传/修改检测与宿主 `ModuleSecurityScanner` 都必须只解析 DEX 字符串常量（string_ids/string_data），禁止把 `.dex` 原始字节按 Latin-1 当文本扫描；否则 `su`、`-c` 等短词会被随机字节码命中，任意正常模块都可能被误判为「Root 提权参数组合（su + -c）」。已发生事故：2027-01-01 用户下载自有模块「解除桌面原子组件上限限制」1.2.3 时被宿主误报拦截。
- `Root 提权参数组合（su + -c）` 必须是同一条正则内相邻出现的参数组合（允许引号、逗号、空白、括号、换行分隔，最多 12 个分隔字符，支持 `su` 在前或 `-c` 在前），禁止拆成两个独立正则对全文分别 `all()`；`su` 不得大小写不敏感匹配随机字节（Linux 命令区分大小写）。
- 宿主 `ModuleSecurityScanner.kt` 与云端 `sync_review_index.py` 必须同步修改；`verify_source_builder.py` 的 `check_upload_security_scan` 必须覆盖真实 `arrayOf("su", "-c")` 仍拦截、远距离二进制噪声不误报、DEX 字符串提取后真实 `su`/`-c` 仍拦截；发布后回读宿主与云端源码确认。回归门禁：`scripts/module-upload/verify_source_builder.py` 必须验证上述三类用例；改动扫描规则后先在真实模块包（如 `com-liquidglass-widgetlimit.zip`）上本地扫描确认零误报。

## 29. 源码构建机器人必须保留模块自己的设置与热切换元数据

- 上传源码 zip 时，`build_source_package` 必须读取 `assets/module.json`（或任意 `module.json`，取层级最浅者）并合并到生成元数据：`id/name/summary/description/author/authorLinks/systems/devices/scopeVersions/scopeNames/minHost/settings/pages/hotToggle/hotOff/preview/openSource/upstreamUrl/applyHint`，版本号与入口仍以源码构建结果为准，禁止只输出 id/name/version/scope 就丢掉模块设置与热切换声明。
- 带模块内设置或需要开关模块不重启作用域进程的模块，必须在源码 `assets/module.json` 声明 `settings`、`hotToggle: true` 和 `hotOff`；经典 Xposed 模块通过构建器兼容层 `CompatRuntime.settings()` 读取宿主实时设置（含 `host_enabled` 与模块开关），并监听宿主 `io.github.luoxiaohei_520.chatnotify.MODULE_EVENT` 广播原地还原/恢复。已发生事故：`com-liquidglass-widgetlimit` 1.2.3 的「后台美化」设置与热切换未进入模块包与索引，宿主显示不了后台美化开关，开启/关闭模块都会强停系统桌面进程。
- 回归门禁：`verify_source_builder.py` 的 `check_source_module_metadata` 必须用带 `assets/module.json` 的源码包断言生成元数据保留 `settings`、`hotToggle`、`hotOff` 与模块 id，并检查 `CompatRuntime.settings()` 存在；发布后回读线上 `modules.json` 与模块包内 `module.json`，确认 `settings`、`hotToggle`、`hotOff`、版本号与代码一致。


## 30. 安全扫描、元数据与源码解压回归门禁（2027-01-01 审计修复）

- DEX 扫描必须全量扫描 DEX 字符串，禁止截断为前 30 万条：云端 `sync_review_index.py` 的 `dex_strings` 与宿主 `ModuleSecurityScanner.kt` 的 `dexStrings` 同步限制字符串数量（100 万）、单字符串 64KB、展开字符总预算（8MB）；任何畸形 DEX、缺失 NUL、越界或超限都必须抛 `SecurityScanError` / `ModuleSecurityException` 失败关闭，禁止回退原始字节或静默跳过。`collect_scan_text` 对超过 4MB 的可扫描条目或超过 8MB 总量必须失败关闭，自动发布与修改流程捕获后转成驳回；`duplicate_detector._dex_strings` 复用同一解析器不得截断 20 万条；宿主 `collectText` 同样限制展开文本 8MB 并失败关闭。
- 模块元数据必须校验 `settings` 元素与 `hotToggle`/`hotOff`：`settings` 每项必须是对象、key 合法且不重复，禁止宿主保留键 `host_enabled`；`hotToggle` 必须是布尔值；`hotOff` 必须是对象，只能覆盖已声明的 settings key，禁止 `host_enabled`，值只能是有限数值、布尔或短字符串。仅管理员或原本已获准热切换的模块可新增/开启 `hotToggle`（`enforce_hot_toggle_policy`）；宿主 `PluginStore` 与 `HookEntry` 必须让 `host_enabled` 始终由宿主权威写入，不能被模块设置或 `hotOff` 覆盖，`hotOff` 只能覆盖已声明设置；禁用模块不再加载入口（`loadPlugins` 只加载 enabled 模块），`hookDisabled` 只要未启用就跳过全部 Hook，不能因 `hotOff` 非空放行；同时保留现存热切换模块的正常热切换能力。
- 实时活动查询失败必须失败关闭：`queryAppCanBePromoted` 返回 null 时只放行白名单内应用，只放行已经在 `liveupdate_whitelist_pkgs` 白名单里的应用，禁止凭应用清单声明 `POST_PROMOTED_NOTIFICATIONS` 权限自动写入系统白名单或补挂标记。
- 扩展模块导出广播：宿主 `MODULE_EVENT` 只能发给受签名权限保护的接收器，接收方必须忽略 extras 里的 `enabled/settings`，重新通过 `CompatRuntime.settings()` 读取宿主权威设置；独立模式 `ACTION_SET_BEAUTIFY` 只能由同签名权限控制，宿主模式下忽略本地开关广播。
- 云端源码 zip 读取统一走 `ZipReadBudget`：单文件 8MB、累计解压 64MB、条目数 5000 上限，覆盖 `build_source_package` 全部 `.java/.kt`、`read_resource_values`、`read_gradle_module_metadata`、`read_source_metadata` 的 manifest / scope.list / xposed_init / module.json 读取，超限或异常直接拒绝；禁止直接 `archive.read` 后只靠声明 `file_size` 判断。
- 回归门禁：`verify_source_builder.py` 的 `check_security_fixes_round` 必须覆盖第 30 万条之后 DEX 字符串仍被扫描、畸形/超长 DEX 失败关闭、超大扫描条目失败关闭、非法 `settings/hotOff/hotToggle` 拒绝、普通账号新增热切换被拒、源码 zip 单项/累计超限拒绝，并断言本规则同步写入 `AGENTS.md`、`.github/copilot-instructions.md`、`README.md`。发布后回读线上 `modules.json` 与模块包确认旧模块兼容。

## 31. 无 module.json 的 APK 更新/源码更新必须绑定标题目标并继承原模块元数据

- 已发生事故：Issue #64 上传 `GameBlur_1.7.zip`（实际是旧版 Xposed APK，没有 `assets/module.json`），云端按包名推导编号 `local-gamecube-sidebar-tint`，与标题目标 `gameblur` 不一致被查重驳回；同时包内 versionCode=17 与线上 1.6 相同，即使编号匹配也会因版本未递增失败，且会丢失原模块的 `settings` 与 `hotToggle/hotOff`。
- 修复规则：`apk_to_package` 与 `build_source_package` 必须为推导编号打 `_idDerived` 标记、为无 `module.json` 的更新打 `_apkWithoutModuleJson`/`_sourceWithoutModuleJson` 标记；`apply_existing_update_metadata` 在 `[模块更新]` 标题存在线上模块且候选编号是推导值时，必须绑定标题目标编号；显式 `module.json` 编号不一致仍必须拒绝。无 `module.json` 的更新必须从线上模块包 `module.json` 继承 `settings/scopeNames/preview/hotToggle/pages/minHost/permissions/applyHint`，合并 `scope`，并按当前安全规则清理 `hotOff`（只保留已声明 setting key，禁止旧包 `host_enabled` 保留键）；版本名已变化但版本号不高于线上最大 versionCode 时必须自动接续为 `线上最大 versionCode + 1`，同名版本重复上传仍必须拒绝。
- 回归门禁：`verify_source_builder.py` 的 `check_derived_apk_update_metadata` 必须断言 `_idDerived`/`_apkWithoutModuleJson`/`_sourceWithoutModuleJson`/`inherit_derived_update_metadata`/`advance_derived_update_version_code` 存在，并验证 `gameblur` 1.7 原始 APK 场景能绑定 `gameblur`、versionCode 从 17 自动变 18、继承 3 个设置与 3 个 hotOff（去掉 host_enabled）、合并 3 个作用域，而显式编号不一致与同名版本不会被改编号或抬版本。云端改后必须跑完整 verify 并推送 GitHub；发布 GameBlur 1.7 后回读线上索引确认 version=1.7/versionCode=18、hotToggle=true、3 个 settings 与 hotOff 完整。

## 32. 上游监控不能漏登记，30 分钟扫描且失败不重复刷屏

- 已发生事故：LiquidTab 液态底栏上游发布 v3.0.3 后适配机器人没有动作；根因是 `upstreams.json` 缺少 `liquidtab`，转正/修改流程未补调用 `bind_upstream`，而工作流每 6 小时才扫描一次。
- 规则：上传、模块修改、测试版转正后只要 `upstreamUrl` 指向 GitHub 仓库，就必须调用 `bind_upstream.bind_upstream` 补登记到 `upstreams.json`；已登记且一致时 `bind_upstream.py` 不重复写入。`module-upstream-sync.yml` 每 30 分钟执行一次（`7,37 * * * *`）；`sync_upstream.py` 对 `notifiedTag == tag` 的同一失败版本跳过重复尝试，只有新版本或管理员 `force_id` 才重试。`liquidtab` 必须保持在监听清单中；没有适配器时机器人只创建 `[上游更新待适配]` Issue，禁止把未适配包直接发布。
- 回归门禁：`verify_source_builder.py` 的 `check_upstream_monitor_rules` 必须断言 30 分钟 cron、`liquidtab` 绑定（`big-dictator/LiquidTab`）、`notifiedTag` 条件、修改/转正补绑定调用，以及 AGENTS.md、copilot-instructions.md、README 与 FIX_LESSONS.md 保留本规则。

