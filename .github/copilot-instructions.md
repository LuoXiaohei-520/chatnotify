# 适配机器人指令（永久生效）

处理本仓库任何扩展模块上游适配、`[上游更新待适配]` Issue、`scripts/module-upstream/adapters/*` 或宿主插件接口变更前，必须先完整阅读根目录 `AGENTS.md` 与 `scripts/module-upstream/FIX_LESSONS.md`，并严格执行其中规则。以下底线：

1. 适配桥接不能保留空实现/固定返回 `false` 的桩（例如 FucSuperX 的 `deoptimize(Member)` 必须转发到 `PluginContext.deoptimize(Executable)` 与宿主 libxposed 的 `deoptimize`，并同步 `publish_module.py` 的 `PLUGIN_API_SOURCES` 与快照 `api/`（`_common.copy_plugin_api` 也会校验并补齐））。
2. 上游可选最终防线 Hook 安装失败绝不能抛异常中止主桥接（例如通知上岛 2.0.10 的 `NativeHeadsUpGuard` 必须降级为日志继续，verify 必须检查 `continuing without final guard` 存在且 `aborting SystemUI bridge` 不存在）。
3. 模块更新后必须重载作用域进程，重打包必须递增 `versionCode`（即使上游版本号不变）。只替换共享 DEX 文件不会让运行中进程里的旧代码失效；宿主更新已启用模块后必须终止对应作用域进程。校验脚本需确认最终 DEX 含修复特征、versionCode 大于线上版本；发布后回读 `modules.json` 校验。用户反馈“更新后全失效”时先查旧 DEX/作用域注入，不要只重复改补丁。
4. 支持热切换的模块必须保留发布包 `module.json` 的 `hotToggle: true` 与 `hotOff`（来自适配快照）。禁止只沿用正式版索引旧元数据导致字段丢失，否则宿主关闭/开启/删除模块会调用 `killScopes` 自动重启系统界面。FucSuperX、OriginModifier 适配器必须调用 `_common.preserve_hot_toggle` 并在快照缺少 `hotToggle=true` 时报错；verify 必须检查 `hotToggle=true` 及 DEX 热切换接收器标记（`MODULE_EVENT`、`host_enabled`、FucSuperX 的 `conf receiver ready`）。
5. 跨进程桥接必须处理 `Context#getApplicationContext()` 为 null 的情况（回退原 Context，禁止 `attach(listener.getApplicationContext())`）；桥接未挂接时不得抑制原生悬浮通知。通知上岛适配器必须保留 `attached using raw context` 补丁，verify 必须检查该标记存在且 `listener.getApplicationContext` 不存在。
6. 通知正文不能被空的 `EXTRA_BIG_TEXT` / `EXTRA_MESSAGES` 空项覆盖（必须回退到 `EXTRA_TEXT` 并跳过空消息项），否则“通知中心有正文、展开原子岛卡片正文空白”；`Prefs` 必须按模块 `id` 监听宿主 `MODULE_EVENT` 的 `settings` JSON 快照并通知 listener、`enabled` 受 `host_enabled` 约束、attach 后调用 `Prefs.attach(context)`，否则原子岛常驻等设置不实时生效。通知上岛适配器必须保留 `patch_body_extraction`、`patch_attach_context`、`patch_host_attach`、`patch_card_layout`；verify 必须检查 `Card height adaptive enabled`、`Notification newest message selected`、`Notification body fallback used`、`Landroid/text/StaticLayout$Builder;`、`io.github.luoxiaohei_520.chatnotify.MODULE_EVENT`、`host_enabled` 与 `notify_resident`，并发布更新后的 `notify-island-helpers.zip`。展开卡片必须沿用旧稳定包的 `cardHeight(body)` 与 `onMeasure` 自适应逻辑，不能只按 `musicCardHeight()` 固定高度把正文挤出不可见；消息数组按 `time` 取最新一条，空正文或 `"-"` 回退 `EXTRA_TEXT`。

每次同步还要检查新增 API 映射、空实现桩、`throw new IllegalStateException` / fail-closed 路径、attach 时机和新增偏好键；补丁匹配不到上游源码时必须报错交人工确认，禁止静默跳过。

每次修复适配问题后，必须把现象、根因、修复和回归门禁追加到 `scripts/module-upstream/FIX_LESSONS.md` 并同步更新规则/校验脚本，不能只修当前模块包。

**修复默认验收**：每次提交修复后，如果用户没有反驳、也没有反馈仍有问题，就默认该修复已确认有效；必须立即把它写入机器人规则与 `FIX_LESSONS.md`，无需等待用户再次明确确认。若用户后续反驳仍有问题，则继续修复并更新对应记录。

7. 所有修改模块仓库 `modules.json` 的流程必须用 Gitee contents API 读取最新索引与 sha，只局部合并或移除本模块条目，写入冲突时重读重试；禁止用任务启动时的旧索引整份回写（raw 地址存在 60 秒 CDN 缓存）。不同模块并发发布时整份覆盖会导致正式版元数据回退、zip 与索引 size/md5 不一致而下载失败。自动上传、转正、下架统一调用 `atomic_index.py` 的 `read_live_index` / `mutate_live_index` / `replace_module_entry` / `remove_module_entry`，发布后回读索引与模块包校验 version/size/md5。

8. 「原始开源链接」写入 `upstreamUrl`，既用于自动更新绑定，也在模块详情页展示；`bind_upstream.py` 只能读取该字段；「开源项目声明」写入 `openSource` 在详情页单独展示。上传流程由 `open_source.py` 与 `auto_publish_module.py` 解析，表单必须保留独立的「开源项目声明」填写项；未填写时自动从源码/APK 的 `module.json` 读取 `openSource`，有则写入、无则不写，禁止用「原始开源链接」覆盖或替代，也不得沿用旧版本声明。

9. 上传/修改模块包必须同时做 VirusTotal、Root 提权/宿主 root 桥接、格机/破坏性代码或脚本检测和敏感权限检测；本地检测必须覆盖 `su -c/s`、root 路径、`su` + `-c` 参数组合、`FanBridgeService`/`com.liquidglass.chatnotify.FanBridge`、`modules_refresh/launch/manager`（仅官方模块 `originmodifier` 允许调用 ConfigProvider root 代理，`fan_rpm_cache` 是共享设置键不作为桥接入口），以及格机脚本（`rm -rf` 绝对路径、`mkfs`（含 `mkfs.ext4`）、`dd` 写入设备/分区或 `dd if=/dev/zero/random/urandom`、`chattr +i` 锁定文件、`chmod -R` 使用 `000`/`111` 等纯 `0/1` 权限递归作用于 `/data`、`/system`、根目录等关键路径、`>`/`>>`/`>|` 等重定向写入设备或系统分区（含根目录 `/`、`/dev/*`，以及 `/dev/block`、`/dev/mapper`、`/dev/sd*`、`/dev/mmcblk*`、`/system`、`/vendor`、`/boot`、`/data/system`、`/proc/sysrq-trigger`）、`fastboot erase/-w`、`wipe data`、`--wipe_data` 等）；命中 Root 提权/宿主 root 桥接、格机脚本或敏感权限时与恶意代码一样通过 `ModuleRejected` 自动驳回（评论原因、标记已驳回、关闭 `not_planned`）。扫描要覆盖原始上传包（含 `.sh/.py/.js` 等脚本）与最终规范包。任何形式的驳回都必须按模块编号精确调用 `module_files.cleanup_module`，删除对应仓库中该模块的 `modules/<id>.zip`、`source/<id>/` 全部文件、`images/<id>-*`/`images/<id>.*`、`adapters-src/<id>.zip` 及索引条目，并回读确认删除；禁止误删其他模块或公共文件。
10. 同一账号累计两次恶意上传（VirusTotal 报毒或本地检测命中 Root 提权/宿主 root 桥接/格机破坏性代码，按 Issue 去重）时，上传流程必须自动写入 `.github/upload-blocklist.json` 永久拉黑，打上「永久拉黑」标签并关闭 Issue；被拉黑账号的后续上传必须在解析前直接拦截，不能只关闭当前 Issue。单次恶意上传记录 1/2 并警告；单纯敏感权限驳回不计入恶意次数。

11. 源码包发布必须支持 Java、Kotlin 与混编：`publish_module.py` 使用 kotlinc + javac + D8，将 `kotlin-stdlib` 一起打进单文件 `classes.dex`，从 `assets/xposed_init` 定位 Hook 入口并按传递依赖裁剪掉无关 Compose/UI 源码，同时兼容 Gradle Kotlin DSL 的 `namespace`/`versionCode`/`versionName` 与 Kotlin `object` 单例入口。禁止再提示「源码包目前只支持 Java 源码」；每次改动必须通过 `scripts/module-upload/verify_source_builder.py`（Kotlin Xposed、Kotlin 原生插件、Java Xposed 三组回归）。

12. 系统框架作用域在模块仓库中统一写成 `system`：`publish_module.py` 入库前必须把 Xposed 清单里的 `android`/`System` 归一为 `system` 并同步归一 `scopeNames` 键，禁止原样写成 `android`（否则宿主显示「Android 系统」且无法注入系统框架）；`normalize_changelog` 必须剔除 `<!-- ... -->` 隐藏注释，Issue 编辑触发的注释不能进入 `updateLog`；`verify_source_builder.py` 必须覆盖这两项回归。
13. 系统框架模块加载包名必须双向对齐：`publish_module.py` 的 `XposedPluginAdapter` 必须把仓库作用域 `system` 转换为原 Xposed 模块使用的 `android` 后再设置 `param.packageName`（否则原模块入口直接 return，Hook 全部不生效），仓库 `scope` 保持 `system`；宿主 `HookEntry.loadPlugins` 在系统框架进程内必须把 libxposed 上报的 `android` 归一为 `system` 再匹配插件；宿主的 `system` 作用域模块更新必须更换 token 使旧钩子失效并触发新 DEX 加载（`killScopes` 不会重启系统框架）。`verify_source_builder.py` 必须校验适配器转换与 `param.packageName` 赋值；修复后必须同步构建发布并回读 DEX 与索引。

14. 兼容层 `XposedHelpers.findMethodExact` 禁止复用会丢弃最后一项的 `parameterTypes`（那是给 `findAndHookMethod`/`findAndHookConstructor` 排除末尾回调的）；必须改用保留全部参数类型的 `classTypes`，找不到类/方法时用 `CompatRuntime.log` 输出「未找到类 ...」「未找到方法 ...」再抛错。`verify_source_builder.py` 必须断言 `findMethodExact` 使用 `classTypes(parameterTypes)` 且 `classTypes` 使用 `new Class<?>[values.length]`；已发生事故：iQOO 后置光效模块无参查找触发 `NegativeArraySizeException` 并被模块静默吞掉，表现为 system_server 已加载但完全不生效。

15. 系统框架类加载不能依赖 `onPackageReady("system")` 的包默认 ClassLoader：它看不到 `vivo-services.jar` 里的 `com.vivo.services.vivolight.*`，会导致所有目标类「未找到类」且 Hook 全部不生效；宿主提前写入 `loadedPlugins` 后还会跳过后面的正确 `selfLoader` 重试。兼容层 `XposedPluginAdapter` 必须把模块入口异常抛回宿主以触发重试（`verify_source_builder.py` 断言 `throw new RuntimeException(error);`）；`XposedHelpers.findClass` 必须回退传入 loader 父链与线程上下文 ClassLoader；系统框架模块入口解析不到可用 ClassLoader 时必须抛错等待重试，并用目标固件 dex 做离线校验。
