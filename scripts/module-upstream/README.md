# 正式版模块上游自动更新

`upstreams.json` 绑定正式版中带原始开源仓库的扩展模块。`module-upstream-sync.yml` 定时读取各仓库最新 Release（没有 Release 时读取最新 Tag）：

1. 上游版本与正式版当前版本一致：只记录状态。
2. 上游出现新版本：下载上游源码包并执行对应 `adapters/<模块id>.py`。
3. 适配器必须在 `dist/<模块id>.zip` 生成可发布的模块包；随后依次执行：
   - `publish_module.load_package` 与 `validate_meta`
   - 模块 id 与正式版一致、versionCode 必须大于当前正式版
   - 存在并通过 `adapters/<模块id>_verify.py` 自检（没有自检脚本不会自动发布）
4. 全部通过才会自动发布到正式版仓库；缺少适配器、自检失败、构建或校验失败时，只创建/更新 `[上游更新待适配]` Issue，绝不覆盖正式版。

适配器约定：

- 入参：`UPSTREAM_DIR` 为已解压的上游源码目录，`OUTPUT_ZIP` 为必须生成的模块包路径，`UPSTREAM_TAG` 为上游版本，`STABLE_META_JSON` 为当前正式版模块元数据 JSON 路径。
- 校验脚本 `adapters/<模块id>_verify.py` 接收同一环境变量，必须检查线上代码路径、Hook 注册、设置项与模块包结构，退出码 0 才允许发布。
