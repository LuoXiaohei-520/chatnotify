#!/usr/bin/env python3
"""OriginOS-Notify-Island 适配器：取上游源码，替换为宿主 ChatNotifyPlugin 入口并编译。"""

from __future__ import annotations

import io
import json
import os
import re
import sys
import tempfile
import time
import zipfile
from pathlib import Path

import requests

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import _common as common  # noqa: E402

EXCLUDE = {"App.java", "MainActivity.java", "ModuleMain.java", "CoffeeQrSaver.java"}


def find_java_root(root: Path) -> Path | None:
    direct = root / "notify-island/app/src/main/java/com/joelau/notifyisland"
    if direct.is_dir():
        return direct
    for candidate in root.rglob("com/joelau/notifyisland"):
        if candidate.is_dir() and any(candidate.glob("*.java")):
            return candidate
    return None


def fetch_release_source(root: Path) -> Path | None:
    if find_java_root(root):
        return root
    try:
        assets = json.loads(os.environ.get("UPSTREAM_ASSETS_JSON", "[]") or "[]")
    except ValueError:
        assets = []
    for asset in assets:
        name = str(asset.get("name") or "")
        url = str(asset.get("url") or "")
        if not name.lower().endswith(".zip") or not url:
            continue
        response = requests.get(url, timeout=120, headers={"User-Agent": "ChatNotify-Upstream-Sync"})
        if response.status_code != 200:
            continue
        target = root / "_release_asset"
        target.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
            archive.extractall(target)
        if find_java_root(target):
            return target
    return None



FATAL_GUARD = (
    '        try{NativeHeadsUpGuard.install(module,cl,this::suppressNativeHeadsUp);}\n'
    '        catch(Throwable t){module.error("Native heads-up final guard unavailable; aborting SystemUI bridge",t);throw new IllegalStateException("Native heads-up final guard unavailable",t);}\n'
)
SAFE_GUARD = (
    '        // ChatNotify adapter: optional final guard must never abort the SystemUI notification bridge.\n'
    '        try{NativeHeadsUpGuard.install(module,cl,this::suppressNativeHeadsUp);}\n'
    '        catch(Throwable t){module.error("Native heads-up final guard unavailable; continuing without final guard",t);}\n'
)


def patch_fatal_guard(text: str) -> str:
    """上游可选最终防线安装失败不能中止 SystemUI 桥接，否则整个通知上岛会完全失效。"""
    if SAFE_GUARD in text or "continuing without final guard" in text:
        return text
    if FATAL_GUARD in text:
        return text.replace(FATAL_GUARD, SAFE_GUARD, 1)
    raise RuntimeError("上游 SourceBridge 的原生弹窗最终防线逻辑已变化，请先核对并保留非致命降级")


ATTACH_OLD = '        if(context!=null)return;context=c.getApplicationContext();\n'
ATTACH_NEW = (
    '        if(context!=null||c==null)return;\n'
    '        // ChatNotify adapter: SystemUI system/listener context may return null from getApplicationContext().\n'
    '        Context app=c.getApplicationContext();\n'
    '        if(app==null)module.info("SystemUI bridge attached using raw context");\n'
    '        context=app!=null?app:c;\n'
    '        if(prefs instanceof Prefs)((Prefs)prefs).attach(context);\n'
)
HOOK_OLD = 'if(context==null)attach(listener.getApplicationContext());'
HOOK_NEW = 'if(context==null)attach(listener);'
GUARD_OLD = '        return s!=null&&prefs.getBoolean("enabled",true)\n'
GUARD_NEW = '        return s!=null&&context!=null&&prefs.getBoolean("enabled",true)\n'
HOST_ATTACH_OLD = '        if(context!=null)return;context=service.getApplicationContext();\n'
HOST_ATTACH_NEW = (
    '        if(context!=null)return;\n'
    '        Context app=service.getApplicationContext();\n'
    '        context=app!=null?app:service;\n'
    '        if(prefs instanceof Prefs)((Prefs)prefs).attach(context);\n'
)
BODY_FIELD_OLD = '    private boolean wakeErrorLogged;\n'
BODY_FIELD_NEW = '    private boolean wakeErrorLogged;\n    private boolean bodyFallbackLogged;\n'
BODY_OLD = (
    '        String title=bounded(x.getCharSequence(Notification.EXTRA_CONVERSATION_TITLE,x.getCharSequence(Notification.EXTRA_TITLE)),160);\n'
    '        String body=bounded(x.getCharSequence(Notification.EXTRA_BIG_TEXT,x.getCharSequence(Notification.EXTRA_TEXT)),4000);\n'
    '        int number=Math.max(1,n.number);String fingerprint=s.getPostTime()+"\\n"+title+"\\n"+body;\n'
    '        android.os.Parcelable[] messages=x.getParcelableArray(Notification.EXTRA_MESSAGES);\n'
    '        if(messages!=null&&messages.length>0){\n'
    '            number=Math.max(number,messages.length);\n'
    '            if(messages[messages.length-1] instanceof Bundle){\n'
    '                Bundle b=(Bundle)messages[messages.length-1];body=bounded(b.getCharSequence("text"),4000);\n'
    '                android.app.Person person=b.getParcelable("sender_person",android.app.Person.class);\n'
    '                String sender=bounded(person==null?b.getCharSequence("sender"):person.getName(),160);\n'
    '                if(!sender.isEmpty())title=sender;\n'
    '                fingerprint=b.getLong("time")+"\\n"+sender+"\\n"+body;\n'
    '            }\n'
    '        }\n'
)
BODY_NEW = (
    '        // ChatNotify adapter: ignore empty EXTRA_BIG_TEXT / empty message entries instead of hiding the notification body.\n'
    '        String title=bounded(x.getCharSequence(Notification.EXTRA_CONVERSATION_TITLE),160);\n'
    '        if(title.isEmpty())title=bounded(x.getCharSequence(Notification.EXTRA_TITLE),160);\n'
    '        String body=bounded(x.getCharSequence(Notification.EXTRA_BIG_TEXT),4000);\n'
    '        boolean bodyFallback=body.isEmpty();\n'
    '        if(body.isEmpty())body=bounded(x.getCharSequence(Notification.EXTRA_TEXT),4000);\n'
    '        int number=Math.max(1,n.number);String fingerprint=s.getPostTime()+"\\n"+title+"\\n"+body;\n'
    '        android.os.Parcelable[] messages=x.getParcelableArray(Notification.EXTRA_MESSAGES);\n'
    '        if(messages!=null&&messages.length>0){\n'
    '            number=Math.max(number,messages.length);\n'
    '            Bundle newest=null;long newestAt=Long.MIN_VALUE;\n'
    '            for(android.os.Parcelable item:messages){\n'
    '                if(!(item instanceof Bundle))continue;\n'
    '                Bundle b=(Bundle)item;long at=b.getLong("time",0L);\n'
    '                if(newest==null||at>=newestAt){newest=b;newestAt=at;}\n'
    '            }\n'
    '            if(newest!=null){\n'
    '                String text=bounded(newest.getCharSequence("text"),4000);\n'
    '                android.app.Person person=newest.getParcelable("sender_person",android.app.Person.class);\n'
    '                String sender=bounded(person==null?newest.getCharSequence("sender"):person.getName(),160);\n'
    '                // QQ 等应用可能把表情/图片消息正文给成 "-"，此时保留 EXTRA_TEXT 的可见摘要。\n'
    '                if((text.isEmpty()||"-".equals(text.trim()))&&!body.isEmpty()){text=body;bodyFallback=true;}\n'
    '                body=text;\n'
    '                if(!sender.isEmpty())title=sender;\n'
    '                fingerprint=newestAt+"\\n"+sender+"\\n"+body;\n'
    '            }\n'
    '        }\n'
    '        if(bodyFallback&&!bodyFallbackLogged){bodyFallbackLogged=true;module.info("Notification newest message selected; Notification body fallback used");}\n'
)

CARD_IMPORT_OLD = 'import android.text.TextUtils;\n'
CARD_IMPORT_NEW = 'import android.text.TextPaint;\nimport android.text.TextUtils;\n'
CARD_HANDLE_OLD = '        final int launchBackground=splashBackground(e.pkg);\n        LinearLayout box=new LinearLayout(ctx){\n'
CARD_HANDLE_NEW = (
    '        final int launchBackground=splashBackground(e.pkg);\n'
    '        // ChatNotify adapter: 音乐卡非播放态偏矮，正文必须至少保留一行；空间不足先收手柄、再压顶部留白。\n'
    '        final FrameLayout handleArea=new FrameLayout(ctx);\n'
    '        LinearLayout box=new LinearLayout(ctx){\n'
)
CARD_MEASURE_OLD = (
    '            @Override protected void onMeasure(int widthSpec,int heightSpec){\n'
    '                // The OEM window includes the physical camera area. Keep the whole header\n'
    '                // below it, even when WindowInsets are delivered after this card is created.\n'
    '                WindowInsets insets=getRootWindowInsets();\n'
    '                DisplayCutout cutout=insets==null?null:insets.getDisplayCutout();\n'
    '                int safeTop=dp(32);\n'
    '                if(cutout!=null){\n'
    '                    View root=getRootView();int[] origin=new int[2];root.getLocationOnScreen(origin);\n'
    '                    safeTop=Math.max(safeTop,cutout.getSafeInsetTop()+dp(4)-origin[1]-root.getPaddingTop());\n'
    '                }\n'
    '                if(getPaddingTop()!=safeTop)setPadding(dp(24),safeTop,dp(24),dp(4));\n'
    '                super.onMeasure(widthSpec,heightSpec);\n'
    '            }\n'
)
CARD_MEASURE_NEW = (
    '            @Override protected void onMeasure(int widthSpec,int heightSpec){\n'
    '                int height=MeasureSpec.getMode(heightSpec)==MeasureSpec.EXACTLY\n'
    '                        ?MeasureSpec.getSize(heightSpec):musicCardHeight();\n'
    '                int fixed=dp(28)+dp(34)+dp(4);\n'
    '                boolean roomy=height-fixed-dp(16)>=dp(30)+dp(8);\n'
    '                handleArea.setVisibility(roomy?View.VISIBLE:View.GONE);\n'
    '                int handle=roomy?dp(16):0;\n'
    '                int ceiling=Math.max(dp(8),height-fixed-handle-dp(30));\n'
    '                int safeTop=Math.min(dp(32),ceiling);\n'
    '                WindowInsets insets=getRootWindowInsets();\n'
    '                DisplayCutout cutout=insets==null?null:insets.getDisplayCutout();\n'
    '                if(cutout!=null){\n'
    '                    View root=getRootView();int[] origin=new int[2];root.getLocationOnScreen(origin);\n'
    '                    int below=cutout.getSafeInsetTop()+dp(4)-origin[1]-root.getPaddingTop();\n'
    '                    safeTop=Math.max(safeTop,Math.min(below,ceiling));\n'
    '                }\n'
    '                if(getPaddingTop()!=safeTop)setPadding(dp(24),safeTop,dp(24),dp(4));\n'
    '                super.onMeasure(widthSpec,heightSpec);\n'
    '            }\n'
)
CARD_LAYOUT_OLD = '        box.setLayoutParams(new FrameLayout.LayoutParams(-1,musicCardHeight()));\n'
CARD_LAYOUT_NEW = '        box.setLayoutParams(new FrameLayout.LayoutParams(-1,cardHeight(e.payload.getStringExtra("body"))));\n'
CARD_SCROLL_OLD = '        ScrollView scroll=new ScrollView(ctx);scroll.setFillViewport(false);scroll.addView(body);\n'
CARD_SCROLL_NEW = (
    '        ScrollView scroll=new ScrollView(ctx);scroll.setFillViewport(false);scroll.setVerticalScrollBarEnabled(false);\n'
    '        scroll.setOverScrollMode(View.OVER_SCROLL_NEVER);scroll.addView(body);\n'
)
CARD_HANDLE_DECL_OLD = '        FrameLayout handleArea=new FrameLayout(ctx);box.addView(handleArea,new LinearLayout.LayoutParams(-1,dp(16)));\n'
CARD_HANDLE_DECL_NEW = '        box.addView(handleArea,new LinearLayout.LayoutParams(-1,dp(16)));\n'
CARD_HEIGHT_OLD = '    private int musicCardHeight(){\n'
CARD_HEIGHT_NEW = (
    '    /** 卡片高度跟着正文行数走：一行都不许被裁掉，超过七行再交给卡片内滚动。 */\n'
    '    private int cardHeight(String body){\n'
    '        int base=musicCardHeight();\n'
    '        if(body==null||body.trim().isEmpty())return base;\n'
    '        int width=Math.max(dp(120),ctx.getResources().getDisplayMetrics().widthPixels-dp(48));\n'
    '        TextPaint paint=new TextPaint(TextPaint.ANTI_ALIAS_FLAG);\n'
    '        paint.setTextSize(android.util.TypedValue.applyDimension(android.util.TypedValue.COMPLEX_UNIT_SP,14,ctx.getResources().getDisplayMetrics()));\n'
    '        android.text.StaticLayout layout=android.text.StaticLayout.Builder\n'
    '                .obtain(body,0,body.length(),paint,width).setIncludePad(false).build();\n'
    '        int lines=Math.min(layout.getLineCount(),7);\n'
    '        int bodyHeight=lines*Math.round(paint.getFontMetricsInt(null)*1.12f)+dp(10);\n'
    '        int total=dp(32)+dp(28)+bodyHeight+dp(34)+dp(16)+dp(4);\n'
    '        return Math.max(base,Math.min(total,dp(250)));\n'
    '    }\n'
    '    private int musicCardHeight(){\n'
)
CARD_PROFILE_OLD = '        profile=originOs5?OriginProfile.OS5:density.originOs7?OriginProfile.OS7:OriginProfile.OS6;\n'
CARD_PROFILE_NEW = CARD_PROFILE_OLD + '        host.module.info("Card height adaptive enabled");\n'


def patch_attach_context(text: str) -> str:
    """SystemUI 的 Context#getApplicationContext() 可能为 null，attach 不能把 context 置空。"""
    if 'attached using raw context' in text:
        if '((Prefs)prefs).attach(context)' not in text:
            marker = '        context=app!=null?app:c;\n'
            if marker not in text:
                raise RuntimeError("上游 SourceBridge.attach 已变化，无法挂接设置事件监听")
            text = text.replace(marker, marker + '        if(prefs instanceof Prefs)((Prefs)prefs).attach(context);\n', 1)
        return text
    if ATTACH_OLD not in text:
        raise RuntimeError("上游 SourceBridge.attach 的上下文处理逻辑已变化，请先核对空 Context 修复")
    text = text.replace(ATTACH_OLD, ATTACH_NEW, 1)
    if HOOK_OLD not in text or GUARD_OLD not in text:
        raise RuntimeError("上游 SourceBridge 的通知回调/原生弹窗抑制逻辑已变化，请先核对空 Context 修复")
    text = text.replace(HOOK_OLD, HOOK_NEW, 1)
    return text.replace(GUARD_OLD, GUARD_NEW, 1)


def patch_body_extraction(text: str) -> str:
    """通知正文按最新一条消息提取，不能用空值或 QQ 的 "-" 占位覆盖已有正文。"""
    if 'Notification newest message selected' in text:
        return text
    if BODY_FIELD_OLD not in text or BODY_OLD not in text:
        raise RuntimeError("上游 SourceBridge 的通知正文提取逻辑已变化，请核对空正文回退修复")
    text = text.replace(BODY_FIELD_OLD, BODY_FIELD_NEW, 1)
    return text.replace(BODY_OLD, BODY_NEW, 1)


def patch_card_layout(text: str) -> str:
    """展开卡片高度必须随正文行数增长，避免音乐卡偏矮时正文被挤成不可见的一条缝。"""
    if 'Card height adaptive enabled' in text:
        return text
    if CARD_IMPORT_OLD not in text or CARD_HANDLE_OLD not in text or CARD_MEASURE_OLD not in text \
            or CARD_LAYOUT_OLD not in text or CARD_SCROLL_OLD not in text \
            or CARD_HANDLE_DECL_OLD not in text or CARD_HEIGHT_OLD not in text or CARD_PROFILE_OLD not in text:
        raise RuntimeError("上游 NativeIsland 的展开卡片布局已变化，请核对卡片高度自适应与正文留白修复")
    text = text.replace(CARD_IMPORT_OLD, CARD_IMPORT_NEW, 1)
    text = text.replace(CARD_HANDLE_OLD, CARD_HANDLE_NEW, 1)
    text = text.replace(CARD_MEASURE_OLD, CARD_MEASURE_NEW, 1)
    text = text.replace(CARD_LAYOUT_OLD, CARD_LAYOUT_NEW, 1)
    text = text.replace(CARD_SCROLL_OLD, CARD_SCROLL_NEW, 1)
    text = text.replace(CARD_HANDLE_DECL_OLD, CARD_HANDLE_DECL_NEW, 1)
    text = text.replace(CARD_HEIGHT_OLD, CARD_HEIGHT_NEW, 1)
    text = text.replace(CARD_PROFILE_OLD, CARD_PROFILE_NEW, 1)
    return text


def patch_host_attach(text: str) -> str:
    """原子岛服务 Context 兜底，并挂接宿主 MODULE_EVENT 以实时同步常驻等设置。"""
    if '((Prefs)prefs).attach(context)' in text:
        return text
    if HOST_ATTACH_OLD not in text:
        raise RuntimeError("上游 IslandHost.attach 已变化，请核对设置事件监听与 Context 兜底")
    return text.replace(HOST_ATTACH_OLD, HOST_ATTACH_NEW, 1)


def main() -> int:
    tag = os.environ.get("UPSTREAM_TAG", "").strip()
    version = common.clean_version(tag)
    if not version:
        raise RuntimeError("缺少 UPSTREAM_TAG")
    root = Path(os.environ["UPSTREAM_DIR"])
    source_root = fetch_release_source(root)
    if source_root is None:
        raise RuntimeError("上游 tag 源码包只有说明文件，且 Release 资产里没有可用源码 zip")
    java_root = find_java_root(source_root)
    assert java_root is not None
    with tempfile.TemporaryDirectory(prefix="notify-island-adapter-") as temp:
        work = Path(temp)
        src = work / "src/com/joelau/notifyisland"
        src.mkdir(parents=True)
        for path in sorted(java_root.glob("*.java")):
            if path.name in EXCLUDE:
                continue
            text = path.read_text(encoding="utf-8")
            text = re.sub(r"\bModuleMain\b", "HostModule", text)
            if path.name == "SourceBridge.java":
                text = patch_fatal_guard(text)
                text = patch_attach_context(text)
                text = patch_body_extraction(text)
            if path.name == "IslandHost.java":
                text = patch_host_attach(text)
            if path.name == "NativeIsland.java":
                text = patch_card_layout(text)
            (src / path.name).write_text(text, encoding="utf-8")
        helpers = work / "helpers"
        helpers.mkdir(parents=True)
        base = os.environ.get(
            "ADAPTER_SNAPSHOT_BASE",
            "https://gitee.com/LuoXiaohei520/chatnotify-modules-beta/raw/master/adapters-src",
        ).rstrip("/")
        helper_zip = requests.get(f"{base}/notify-island-helpers.zip", timeout=60,
                                  params={"t": int(time.time() * 1000)})
        if helper_zip.status_code != 200:
            raise RuntimeError(f"读取宿主别名适配模板失败：HTTP {helper_zip.status_code}")
        with zipfile.ZipFile(io.BytesIO(helper_zip.content)) as archive:
            archive.extractall(helpers)
        for name in ("HostModule.java", "Prefs.java", "NotifyIslandPlugin.java"):
            (src / name).write_text((helpers / name).read_text(encoding="utf-8"), encoding="utf-8")
        api = work / "api"
        common.copy_plugin_api(api)
        meta = common.base_meta()
        meta = common.write_meta(meta, version, f"1. 同步上游 OriginOS-Notify-Island {version}。")
        desc = str(meta.get("description") or "")
        desc = re.sub(r"(OriginOS-Notify-Island\s+)[0-9]+(?:\.[0-9]+)+", r"\g<1>" + version, desc)
        if "点击消息岛直接打开小窗" not in desc:
            desc = desc + " 新增点击消息岛直接打开小窗开关。"
        if version not in desc:
            desc = f"基于 joelau0503/OriginOS-Notify-Island {version} 适配。" + desc
        meta["description"] = desc
        settings = meta.get("settings") if isinstance(meta.get("settings"), list) else []
        if not any(isinstance(item, dict) and item.get("key") == "notify_click_small_window" for item in settings):
            entry = {
                "key": "notify_click_small_window", "type": "switch", "section": "消息岛样式",
                "title": "点击打开小窗",
                "summary": "开启后点击消息岛直接以小窗打开应用；关闭后按原逻辑进入应用。",
                "default": False,
            }
            index = next((i for i, item in enumerate(settings)
                          if isinstance(item, dict) and item.get("section") == "消息岛样式"), len(settings))
            settings.insert(index, entry)
            meta["settings"] = settings
        common.build_java_module([work / "src"], api, meta, os.environ["OUTPUT_ZIP"])
    print(f"[origin-notify-island] {version}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
