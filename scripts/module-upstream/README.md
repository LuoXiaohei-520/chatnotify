# 扩展模块上游自动更新

`upstreams.json` 绑定带原始开源仓库的扩展模块（正式版和测试版都会检测）。`module-upstream-sync.yml` 每 6 小时执行一次 `sync_upstream.py`：

1. 读取上游最新 Release；没有 Release 时读取最新 Tag。
2. 读取上游默认分支最新 commit，与 `.github/upstream-state.json` 中记录的 `headSha` 比对，检测不发 Release 的源码更新。
3. 上游版本与当前版本一致且默认分支没有新提交：只记录状态。
4. 上游出现新版本或默认分支有新提交：下载对应源码包并执行 `adapters/<模块id>.py`。
5. 适配器必须在 `OUTPUT_ZIP` 生成可发布的模块包；随后依次执行：
   - `publish_module.load_package` 与 `validate_meta`
   - 模块 id 与绑定模块一致，versionCode 必须大于当前版本
   - 存在并通过 `adapters/<模块id>_verify.py` 逐项自检
6. 全部通过才自动发布到**测试版仓库** `chatnotify-modules-beta`（不直接覆盖正式版）；测试确认后由维护者在模块详情页转正。
7. 缺少适配器、快照未覆盖新版本、自检失败、构建或校验失败时，只创建/更新 `[上游更新待适配]` 或 `[上游分支更新]` Issue，并 @ 上传开发者，不发布模块包。

上传自动绑定：

- 上传的模块包含 `openSource` GitHub 仓库链接时，`bind_upstream.py` 自动写入 `upstreams.json`（登记 `repo`、`adapter`、`uploader`）。
- 上传发布成功评论会明确告知上传开发者：已开启该上游的新版本与默认分支提交检测，后续适配成功先发测试版，失败会在 Issue 中 @ 上传开发者。

适配器约定：

- 入参：`UPSTREAM_DIR` 为已解压的上游源码目录，`OUTPUT_ZIP` 为必须生成的模块包路径，`UPSTREAM_TAG` 为上游版本或 `branch-<短SHA>`，`UPSTREAM_REPO` 为上游仓库，`UPSTREAM_ASSETS_JSON` 为 Release 资产列表，`STABLE_META_JSON` 为当前模块元数据 JSON 路径。
- `origin-notify-island.py`、`iqoo-fan-rpm.py` 直接从上游源码转换编译。
- `fucsuperx.py`、`originmodifier.py`、`origin-atomiclyric.py` 使用适配源码快照 `adapters-src/<id>.zip`（存放在测试版仓库）；快照版本与上游不一致时明确报错并通过 Issue 通知上传开发者。
- 校验脚本 `adapters/<模块id>_verify.py` 接收同一环境变量，检查入口类、关键类/字符串、设置项与模块包结构，退出码 0 才允许发布。
