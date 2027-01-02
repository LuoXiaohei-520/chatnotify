#!/usr/bin/env python3
"""源码发布构建器回归校验：Kotlin Xposed、Kotlin 原生插件与 Java Xposed。"""

from __future__ import annotations

import array
import io
import json
import os
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

import publish_module as pm
import sync_review_index as review_scan


def make_zip(files: dict[str, str]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, content in files.items():
            archive.writestr(name, content)
    return buffer.getvalue()


def manifest(extra_manifest: str = "") -> str:
    return f'''<?xml version="1.0" encoding="utf-8"?>
<manifest xmlns:android="http://schemas.android.com/apk/res/android" {extra_manifest}>
    <uses-permission android:name="android.permission.POST_NOTIFICATIONS" />
    <application android:label="@string/app_name">
        <meta-data android:name="xposeddescription" android:value="@string/xposed_description" />
        <meta-data android:name="xposedscope" android:resource="@array/xposed_scope" />
    </application>
</manifest>
'''


RESOURCES = {
    "app/src/main/res/values/strings.xml": """<?xml version="1.0" encoding="utf-8"?>
<resources>
    <string name="app_name">Kotlin 测试</string>
    <string name="xposed_description">Kotlin 入口测试</string>
    <string-array name="xposed_scope"><item>android</item></string-array>
</resources>
""",
}


def check_xposed_kotlin() -> None:
    files = {
        "Demo/app/src/main/AndroidManifest.xml": manifest(),
        "Demo/app/build.gradle.kts": '''android {
    namespace = "com.example.kotlinhook"
    defaultConfig {
        versionCode = 12
        versionName = "2.3.4"
    }
}
''',
        "Demo/app/src/main/assets/xposed_init": "com.example.kotlinhook.DemoHook\n",
        "Demo/app/src/main/java/com/example/kotlinhook/DemoHook.kt": '''package com.example.kotlinhook

import de.robv.android.xposed.IXposedHookLoadPackage
import de.robv.android.xposed.XC_MethodHook
import de.robv.android.xposed.XposedBridge
import de.robv.android.xposed.XposedHelpers
import de.robv.android.xposed.callbacks.XC_LoadPackage

class DemoHook : IXposedHookLoadPackage {
    override fun handleLoadPackage(lpparam: XC_LoadPackage.LoadPackageParam) {
        val loader = lpparam.classLoader ?: return
        val clazz = XposedHelpers.findClass("android.app.Activity", loader)
        val method = XposedHelpers.findMethodExact(clazz, "onResume", *arrayOf<Class<*>>())
        XposedBridge.hookMethod(method, object : XC_MethodHook() {
            override fun afterHookedMethod(param: MethodHookParam) {
                val name = XposedHelpers.callMethod(param.thisObject, "getPackageName")
                if (name == BuildConfig.APPLICATION_ID) return
            }
        })
    }
}
''',
        "Demo/app/src/main/java/com/example/kotlinhook/ui/DemoActivity.kt": '''package com.example.kotlinhook.ui

import androidx.activity.ComponentActivity

class DemoActivity : ComponentActivity()
''',
        **RESOURCES,
    }
    meta, dex = pm.build_source_package(make_zip(files))
    assert meta["id"] == "com-example-kotlinhook", meta
    assert meta["name"] == "Kotlin 测试", meta
    assert meta["version"] == "2.3.4" and meta["versionCode"] == 12, meta
    assert meta["scope"] == ["system"], meta
    assert meta.get("permissions") == ["android.permission.POST_NOTIFICATIONS"], meta
    assert meta["entry"] == "com.chatnotify.compat.XposedPluginAdapter", meta
    assert b"DemoHook" in dex and b"XposedPluginAdapter" in dex
    assert b"kotlin/jvm/internal/Intrinsics" in dex, "Kotlin 运行时未打包进 DEX"
    assert "value.deoptimize(" in pm.COMPAT_RUNTIME_JAVA, "扩展适配器未对目标方法去优化"
    assert 'CompatRuntime.log("扩展适配器异常' in pm.XPOSED_BRIDGE_JAVA, "扩展适配器异常未转发宿主调试日志"
    assert "findMethod(clazz, methodName, classTypes(parameterTypes))" in pm.XPOSED_HELPERS_JAVA, "findMethodExact 参数类型解析错误"
    assert "new Class<?>[values.length]" in pm.XPOSED_HELPERS_JAVA, "classTypes 不能丢弃最后一个参数类型"
    assert "Thread.currentThread().getContextClassLoader()" in pm.XPOSED_HELPERS_JAVA, "findClass 必须回退系统框架线程上下文加载器"
    assert "Class.forName(className, false, candidate)" in pm.XPOSED_HELPERS_JAVA, "findClass 必须逐级尝试候选加载器"
    assert "throw new RuntimeException(error);" in pm.XPOSED_ADAPTER_JAVA, "模块入口加载失败必须抛回宿主以触发系统框架类加载器重试"


def check_xposed_replacement_api() -> None:
    """源码构建器必须兼容常用 Xposed 标准 API，避免上传后才在编译阶段报错。"""
    assert "public static XC_MethodReplacement returnConstant(final Object value)" in pm.XPOSED_REPLACEMENT_JAVA
    assert "returnConstant(int priority, final Object value)" in pm.XPOSED_REPLACEMENT_JAVA
    assert "public static final XC_MethodReplacement DO_NOTHING" in pm.XPOSED_REPLACEMENT_JAVA
    assert "getResultOrThrowable" in pm.XPOSED_HOOK_JAVA
    assert "public static void unhookMethod(" in pm.XPOSED_BRIDGE_JAVA
    assert "public static Object invokeOriginalMethod(" in pm.XPOSED_BRIDGE_JAVA
    assert "de/robv/android/xposed/callbacks/XCallback.java" in pm.compat_source_files("com.example.Hook")
    root = Path(__file__).resolve().parents[2]
    for rel in ("AGENTS.md", ".github/copilot-instructions.md"):
        text = (root / rel).read_text(encoding="utf-8")
        assert "returnConstant" in text and "check_xposed_replacement_api" in text, f"{rel} 缺少 Xposed 兼容回归规则"
    files = {
        "Demo/app/src/main/AndroidManifest.xml": manifest(),
        "Demo/app/build.gradle.kts": '''android {
    namespace = "com.example.widgetlimit"
    defaultConfig {
        versionCode = 2
        versionName = "1.0.1"
    }
}
''',
        "Demo/app/src/main/assets/xposed_init": "com.example.widgetlimit.WidgetLimitHook\n",
        "Demo/app/src/main/java/com/example/widgetlimit/WidgetLimitHook.kt": '''package com.example.widgetlimit

import de.robv.android.xposed.IXposedHookLoadPackage
import de.robv.android.xposed.XC_MethodHook
import de.robv.android.xposed.XC_MethodReplacement
import de.robv.android.xposed.XposedBridge
import de.robv.android.xposed.XposedHelpers
import de.robv.android.xposed.callbacks.XC_LoadPackage

class WidgetLimitHook : IXposedHookLoadPackage {
    override fun handleLoadPackage(lpparam: XC_LoadPackage.LoadPackageParam) {
        val loader = lpparam.classLoader ?: return
        val model = XposedHelpers.findClass("android.app.Activity", loader)
        val method = model.declaredMethods.firstOrNull() ?: return
        XposedBridge.hookMethod(method, XC_MethodReplacement.returnConstant(true))
        XposedBridge.hookMethod(method, XC_MethodReplacement.returnConstant(10, 100000))
        XposedBridge.hookMethod(method, XC_MethodReplacement.DO_NOTHING)
        val hook = object : XC_MethodHook(0) {
            override fun afterHookedMethod(param: MethodHookParam) {
                val result = param.getResultOrThrowable()
                param.setObjectExtra("result", result)
            }
        }
        val unhook = XposedBridge.hookMethod(method, hook)
        XposedBridge.invokeOriginalMethod(method, null, arrayOf<Any?>())
        unhook.unhook()
        XposedBridge.unhookMethod(method, hook)
        if (XposedBridge.getXposedVersion() > 0) return
    }
}
''',
        **RESOURCES,
    }
    meta, dex = pm.build_source_package(make_zip(files))
    assert meta["id"] == "com-example-widgetlimit", meta
    assert meta["version"] == "1.0.1" and meta["versionCode"] == 2, meta
    assert pm.dex_has_class(dex, "de.robv.android.xposed.XC_MethodReplacement")
    assert b"returnConstant" in dex


def check_source_module_metadata() -> None:
    """源码构建必须保留 assets/module.json 里的设置、热切换等元数据，不能只留下基础字段。"""
    assert "public static Map<String, Object> settings()" in pm.COMPAT_RUNTIME_JAVA, "兼容层缺少读取宿主设置的方法"
    files = {
        "Demo/app/src/main/AndroidManifest.xml": manifest('package="com.example.widgetlimit"'),
        "Demo/app/build.gradle.kts": """android {
    namespace = "com.example.widgetlimit"
    defaultConfig {
        versionCode = 10
        versionName = "1.2.4"
    }
}
""",
        "Demo/app/src/main/assets/xposed_init": "com.example.widgetlimit.WidgetLimitHook\n",
        "Demo/app/src/main/assets/module.json": json.dumps({
            "id": "com-liquidglass-widgetlimit",
            "name": "解除桌面原子组件上限限制",
            "settings": [{
                "key": "recents_beautify",
                "title": "后台美化",
                "summary": "去除后台底部按钮、卡片箭头和小锁头，关闭下拉锁定",
                "type": "switch",
                "default": True,
            }],
            "hotToggle": True,
            "hotOff": {"recents_beautify": False},
        }, ensure_ascii=False),
        "Demo/app/src/main/java/com/example/widgetlimit/WidgetLimitHook.java": """package com.example.widgetlimit;

import com.chatnotify.compat.CompatRuntime;
import de.robv.android.xposed.IXposedHookLoadPackage;
import de.robv.android.xposed.callbacks.XC_LoadPackage;
import java.util.Map;

public class WidgetLimitHook implements IXposedHookLoadPackage {
    @Override
    public void handleLoadPackage(XC_LoadPackage.LoadPackageParam lpparam) {
        Map<String, Object> settings = CompatRuntime.settings();
        if (settings.isEmpty()) return;
    }
}
""",
        **RESOURCES,
    }
    meta, dex = pm.build_source_package(make_zip(files))
    assert meta["id"] == "com-liquidglass-widgetlimit", meta
    assert meta["version"] == "1.2.4" and meta["versionCode"] == 10, meta
    assert meta.get("hotToggle") is True, meta
    assert meta.get("hotOff") == {"recents_beautify": False}, meta
    assert meta.get("settings") and meta["settings"][0]["key"] == "recents_beautify", meta
    assert meta["settings"][0]["title"] == "后台美化", meta
    assert b"WidgetLimitHook" in dex and b"XposedPluginAdapter" in dex
    root = Path(__file__).resolve().parents[2]
    for rel in ("AGENTS.md", ".github/copilot-instructions.md"):
        text = (root / rel).read_text(encoding="utf-8")
        assert "assets/module.json" in text and "check_source_module_metadata" in text, f"{rel} 缺少源码元数据保留规则"


def check_native_kotlin() -> None:
    files = {
        "app/src/main/AndroidManifest.xml": manifest('package="com.example.kotbase"'),
        "app/src/main/java/com/example/kotbase/KotlinPlugin.kt": '''package com.example.kotbase

import com.liquidglass.chatnotify.plugin.ChatNotifyPlugin
import com.liquidglass.chatnotify.plugin.PluginContext

class KotlinPlugin : ChatNotifyPlugin {
    override fun onPackageReady(context: PluginContext) {
        val id = context.moduleId()
        if (id.isEmpty()) return
    }
}
''',
        "app/src/main/java/com/example/kotbase/ui/SettingsActivity.kt": '''package com.example.kotbase.ui

import androidx.compose.runtime.Composable

@Composable
fun SettingsScreen() { androidx.compose.material3.Text("settings") }
''',
        **RESOURCES,
    }
    meta, dex = pm.build_source_package(make_zip(files))
    assert meta["id"] == "com-example-kotbase", meta
    assert meta["entry"].endswith("KotlinPlugin"), meta
    assert b"KotlinPlugin" in dex and b"kotlin/jvm/internal/Intrinsics" in dex


def check_java_xposed() -> None:
    files = {
        "app/src/main/AndroidManifest.xml": """<?xml version="1.0" encoding="utf-8"?>
<manifest xmlns:android="http://schemas.android.com/apk/res/android"
    package="com.example.javahook"
    android:versionCode="3"
    android:versionName="1.0.2">
    <application android:label="@string/app_name" />
</manifest>
""",
        "app/src/main/assets/xposed_init": "com.example.javahook.JavaHook\n",
        "app/src/main/java/com/example/javahook/JavaHook.java": '''package com.example.javahook;

import de.robv.android.xposed.IXposedHookLoadPackage;
import de.robv.android.xposed.callbacks.XC_LoadPackage;

public class JavaHook implements IXposedHookLoadPackage {
    @Override
    public void handleLoadPackage(XC_LoadPackage.LoadPackageParam lpparam) {
    }
}
''',
        **RESOURCES,
    }
    meta, dex = pm.build_source_package(make_zip(files))
    assert meta["id"] == "com-example-javahook", meta
    assert meta["version"] == "1.0.2" and meta["versionCode"] == 3, meta
    assert b"JavaHook" in dex and b"XposedPluginAdapter" in dex


def check_legacy_xposed_apk() -> None:
    assert "public static XC_MethodHook.Unhook findAndHookMethod(" in pm.XPOSED_HELPERS_JAVA
    assert "public static XC_MethodHook.Unhook findAndHookConstructor(" in pm.XPOSED_HELPERS_JAVA
    aapt2 = pm.find_aapt2()
    android_jar = pm.find_android_jar()
    javac = pm.find_build_tool("javac", "测试旧版 Xposed APK")
    d8 = pm.find_build_tool("d8", "测试旧版 Xposed APK")
    with tempfile.TemporaryDirectory(prefix="chatnotify-legacy-apk-") as temp:
        root = Path(temp)
        (root / "res/values").mkdir(parents=True)
        (root / "res/values/strings.xml").write_text(
            '<?xml version="1.0" encoding="utf-8"?><resources>'
            '<string name="app_name">旧版测试</string>'
            '<string name="xposed_description">旧版 Xposed 说明</string>'
            '<string-array name="xposed_scope"><item>com.android.packageinstaller</item></string-array>'
            '</resources>', encoding="utf-8")
        (root / "AndroidManifest.xml").write_text("""<?xml version="1.0" encoding="utf-8"?>
<manifest xmlns:android="http://schemas.android.com/apk/res/android" package="com.example.legacyhook"
    android:versionCode="7" android:versionName="1.2.3">
    <application android:label="@string/app_name">
        <meta-data android:name="xposedmodule" android:value="true" />
        <meta-data android:name="xposeddescription" android:value="@string/xposed_description" />
        <meta-data android:name="xposedscope" android:resource="@array/xposed_scope" />
    </application>
</manifest>
""", encoding="utf-8")
        (root / "assets").mkdir()
        (root / "assets/xposed_init").write_text("com.example.legacyhook.LegacyHook\n", encoding="utf-8")
        (root / "src/com/example/legacyhook").mkdir(parents=True)
        (root / "src/com/example/legacyhook/LegacyHook.java").write_text(
            "package com.example.legacyhook; public final class LegacyHook {}", encoding="utf-8")
        compiled = root / "compiled.zip"
        subprocess.run([aapt2, "compile", "--dir", str(root / "res"), "-o", str(compiled)], check=True, capture_output=True)
        apk = root / "legacy.apk"
        subprocess.run([
            aapt2, "link", "-o", str(apk), "-I", android_jar,
            "--manifest", str(root / "AndroidManifest.xml"), "-A", str(root / "assets"),
            "--min-sdk-version", "29", "--target-sdk-version", "34", str(compiled),
        ], check=True, capture_output=True)
        classes = root / "classes"
        classes.mkdir()
        subprocess.run([
            javac, "-source", "8", "-target", "8", "-bootclasspath", android_jar,
            "-d", str(classes), str(root / "src/com/example/legacyhook/LegacyHook.java"),
        ], check=True, capture_output=True)
        classes_jar = root / "classes.jar"
        with zipfile.ZipFile(classes_jar, "w") as jar:
            for path in sorted(classes.rglob("*.class")):
                jar.write(path, path.relative_to(classes).as_posix())
        dex_dir = root / "dex"
        dex_dir.mkdir()
        subprocess.run([
            d8, "--min-api", "29", "--lib", android_jar, "--output", str(dex_dir), str(classes_jar),
        ], check=True, capture_output=True)
        with zipfile.ZipFile(apk, "a", zipfile.ZIP_DEFLATED) as archive:
            archive.write(dex_dir / "classes.dex", "classes.dex")
        meta, dex = pm.parse_upload(apk.read_bytes())
    assert meta["id"] == "com-example-legacyhook", meta
    assert meta["name"] == "旧版测试" and meta["version"] == "1.2.3" and meta["versionCode"] == 7, meta
    assert meta["description"] == "旧版 Xposed 说明" and meta["scope"] == ["com.android.packageinstaller"], meta
    assert meta["entry"] == pm.LEGACY_XPOSED_ENTRY, meta
    assert pm.dex_has_class(dex, "com.example.legacyhook.LegacyHook")
    assert pm.dex_has_class(dex, pm.LEGACY_XPOSED_ENTRY)


def check_compile_only_stub_excluded() -> None:
    """编译期桩类只能用于编译，绝不能打进模块 DEX（否则运行时覆盖系统真实实现）。"""
    assert pm.is_compile_only_source("Demo/stub_src/vivo/util/FtInputFilterUtil.java", "")
    assert pm.is_compile_only_source("Demo/provided/Foo.java", "")
    assert not pm.is_compile_only_source("Demo/src/com/example/DemoHook.java", "class DemoHook {}")
    files = {
        "Demo/AndroidManifest.xml": """<?xml version="1.0" encoding="utf-8"?>
<manifest xmlns:android="http://schemas.android.com/apk/res/android"
    package="com.example.stubtest"
    android:versionCode="13"
    android:versionName="1.12">
    <application android:label="@string/app_name">
        <meta-data android:name="xposeddescription" android:value="@string/xposed_description" />
        <meta-data android:name="xposedscope" android:resource="@array/xposed_scope" />
    </application>
</manifest>
""",
        "Demo/assets/xposed_init": "com.example.stubtest.StubHook\n",
        "Demo/res/values/strings.xml": """<?xml version="1.0" encoding="utf-8"?>
<resources>
    <string name="app_name">桩类测试</string>
    <string name="xposed_description">编译期桩类不能进 DEX</string>
    <string-array name="xposed_scope"><item>com.vivo.gamecube</item></string-array>
</resources>
""",
        "Demo/src/com/example/stubtest/StubHook.java": """package com.example.stubtest;

import android.view.InputEvent;
import de.robv.android.xposed.IXposedHookLoadPackage;
import de.robv.android.xposed.callbacks.XC_LoadPackage;
import vivo.util.FtInputFilterUtil;

public class StubHook implements IXposedHookLoadPackage {
    private final FtInputFilterUtil util = new FtInputFilterUtil(null, null);
    private final FtInputFilterUtil.InputFilterListener listener = new FtInputFilterUtil.InputFilterListener() {
        @Override
        public void onInputEvent(InputEvent event, int policyFlags) {
        }
    };

    @Override
    public void handleLoadPackage(XC_LoadPackage.LoadPackageParam lpparam) {
        util.setInputFilter(listener);
    }
}
""",
        "Demo/stub_src/vivo/util/FtInputFilterUtil.java": """package vivo.util;

import android.content.Context;
import android.os.Looper;
import android.view.InputEvent;

/** Compile-only stub for vivo framework class. */
public class FtInputFilterUtil {
    public FtInputFilterUtil(Context context, Looper looper) {
    }

    public boolean setInputFilter(InputFilterListener listener) {
        return false;
    }

    public static abstract class InputFilterListener {
        public abstract void onInputEvent(InputEvent event, int policyFlags);
    }
}
""",
    }
    meta, dex = pm.build_source_package(make_zip(files))
    assert meta["id"] == "com-example-stubtest" and meta["versionCode"] == 13, meta
    classes = pm.dex_defined_class_descriptors(dex)
    assert "Lcom/example/stubtest/StubHook;" in classes, "主入口类必须打进 DEX"
    assert "Lcom/chatnotify/compat/XposedPluginAdapter;" in classes
    assert "Lvivo/util/FtInputFilterUtil;" not in classes, "编译期桩类不能定义进 DEX"
    assert "Lvivo/util/FtInputFilterUtil$InputFilterListener;" not in classes, "桩类内部类不能定义进 DEX"
    assert b"Lvivo/util/FtInputFilterUtil;" in dex, "主代码必须保留对真实框架类的引用"
    root = Path(__file__).resolve().parents[2]
    for path in ("AGENTS.md", ".github/copilot-instructions.md", "scripts/module-upstream/FIX_LESSONS.md"):
        text = (root / path).read_text(encoding="utf-8")
        assert "编译期桩类" in text and "FtInputFilterUtil" in text, f"{path} 缺少编译期桩类回归规则"


def check_scope_and_changelog_normalization() -> None:
    meta = {
        "id": "com-example-scope",
        "name": "作用域测试",
        "version": "1.0.0",
        "versionCode": 1,
        "entry": "com.example.ScopePlugin",
        "scope": ["android", "System", "com.android.systemui"],
        "scopeNames": {"android": "系统框架", "com.android.systemui": "系统界面"},
    }
    parsed, _ = pm.parse_module_files(
        json.dumps(meta, ensure_ascii=False).encode("utf-8"), b"dex\n035\x00"
    )
    assert parsed["scope"] == ["system", "com.android.systemui"], parsed
    assert parsed["scopeNames"] == {"system": "系统框架", "com.android.systemui": "系统界面"}, parsed
    assert pm.normalize_changelog("首个版本\n\n<!-- 隐藏校验注释 -->") == "1. 首个版本"
    assert pm.normalize_changelog("<!-- 多行\n注释 -->\n1. 修复作用域") == "1. 修复作用域"
    base = {
        "id": "com-example-scope",
        "name": "作用域测试",
        "version": "1.0.0",
        "versionCode": 1,
        "entry": "com.example.ScopePlugin",
        "scope": ["system", "com.android.systemui"],
    }
    pm.validate_meta(base)
    for bad_scope in ("com.example; rm -rf /", "com.example && id", "com.example/foo", "$(id)", "systemui"):
        invalid = dict(base, scope=[bad_scope])
        try:
            pm.validate_meta(invalid)
            raise AssertionError(f"非法 scope 未拦截：{bad_scope}")
        except pm.PublishError:
            pass


def check_adapter_framework_package() -> None:
    adapter = pm.XPOSED_ADAPTER_JAVA
    assert 'if ("system".equals(packageName)) packageName = "android";' in adapter, "系统框架作用域必须向 Xposed 模块传入 android"
    assert "param.packageName = packageName;" in adapter, "适配器必须设置转换后的 packageName"


def check_upload_security_scan() -> None:
    clean = review_scan.local_security_scan("package com.example.demo; class Demo {}")
    assert not clean["root"] and not clean["destructive"] and not clean["rejectReasons"], clean
    benign = review_scan.local_security_scan("super user -cool superuser")
    assert not benign["root"], benign
    noise = review_scan.local_security_scan('class Demo { int a = 0x5375; int b = 0x2d63; } "Su" ' + "x" * 80 + " -c")
    assert not noise["root"], f"二进制/远距离字节不应组合成 su -c 误报：{noise}"
    dex = bytearray(0x80)
    dex[:4] = b"dex\n"
    dex[0x38:0x3C] = (2).to_bytes(4, "little")
    dex[0x3C:0x40] = (0x70).to_bytes(4, "little")
    dex[0x70:0x74] = (0x78).to_bytes(4, "little")
    dex[0x74:0x78] = (0x7C).to_bytes(4, "little")
    dex[0x78:0x7C] = b"\x02-c\x00"
    dex[0x7C:0x80] = b"\x02su\x00"
    extracted = review_scan.dex_strings(bytes(dex))
    assert extracted.splitlines() == ["-c", "su"], extracted
    dex_combo = review_scan.local_security_scan(extracted)
    assert dex_combo["root"] and "Root 提权参数组合（su + -c）" in dex_combo["rejectReasons"][0], dex_combo
    fan = review_scan.local_security_scan('Settings.Global.getInt(cr, "fan_rpm_cache", -1)', "iqoo-fan-rpm")
    assert not fan["root"] and not fan["rejectReasons"], fan
    official = review_scan.local_security_scan('callProvider(context, "modules_refresh", null)', "originmodifier")
    assert not official["root"] and not official["rejectReasons"], official
    cases = {
        "su -c id -u": "Root 提权命令（su）",
        "/system/bin/su": "Root 提权命令（su）",
        'arrayOf("su", "-c")': "Root 提权参数组合（su + -c）",
        "com.liquidglass.chatnotify.FanBridgeService": "宿主 root 桥接入口",
        "com/liquidglass/chatnotify/FanBridge": "宿主 root 桥接入口",
        "com.liquidglass.chatnotify.MainActivity": "访问宿主内部接口",
        "com/liquidglass/chatnotify/PluginStore": "访问宿主内部接口",
        "com/liquidglass/chatnotify/RuntimeGate": "访问宿主内部接口",
        "invoke(probeRoot)": "调用宿主 Root 桥接函数",
        "runRootCaptureCode(bin, cmd)": "调用宿主 Root 桥接函数",
        "killScopeProcess(context, name)": "调用宿主 Root 桥接函数",
    }
    for text, label in cases.items():
        result = review_scan.local_security_scan(text)
        assert result["root"] and result["rejectReasons"], (text, result)
        assert label in result["details"][0] or label in result["rejectReasons"][0], (text, result)
        assert "自动驳回" in result["summary"], (text, result)
    proxy = review_scan.local_security_scan('callProvider(context, "modules_refresh", null)', "com-example-other")
    assert proxy["root"] and proxy["rejectReasons"], proxy
    destructive_cases = {
        "rm -rf /data/system": "rm -rf 绝对路径/变量路径",
        "dd if=/dev/zero of=/data/local/tmp/x": "dd 写入设备/分区命令",
        "dd if=boot.img of=/dev/block/bootdevice/by-name/boot": "dd 写入设备/分区命令",
        "chattr +i /system/bin/app_process64": "chattr +i 锁定文件命令",
        "chattr -R +ai /system": "chattr +i 锁定文件命令",
        "chmod -R 111 /data": "chmod 递归锁死/剥夺权限命令",
        "chmod -R 000 /data": "chmod 递归锁死/剥夺权限命令",
        "chmod 000 -R /data": "chmod 递归锁死/剥夺权限命令",
        "mkfs.ext4 /dev/block/bootdevice/by-name/userdata": "mkfs 格式化命令",
        "cat /dev/zero > /dev/block/bootdevice/by-name/boot": "重定向写入设备/系统分区",
        "cat /dev/zero > /": "重定向写入设备/系统分区",
        "cat /dev/zero > /dev/*": "重定向写入设备/系统分区",
        "echo x>/dev/block/sda": "重定向写入设备/系统分区",
        "echo c > /proc/sysrq-trigger": "重定向写入设备/系统分区",
    }
    for text, label in destructive_cases.items():
        result = review_scan.local_security_scan(text)
        assert result["destructive"] and result["rejectReasons"], (text, result)
        assert label in result["details"][0] or label in result["rejectReasons"][0], (text, result)
    for safe_text in (
        "dd if=/dev/block/bootdevice/by-name/boot of=/sdcard/boot.img",
        "echo ok > /dev/null",
        "cmd 2>&1",
        "cat < /dev/block/bootdevice/by-name/boot",
        "echo log >> /data/local/tmp/log.txt",
        "chmod -R 755 /data/local/tmp/foo",
        "chmod -R 000 /data/local/tmp/foo",
        "chmod 000 /data",
    ):
        assert not review_scan.local_security_scan(safe_text)["destructive"], safe_text


def check_upload_identity_security() -> None:
    assert pm.OWNER_ID == "364814996"
    assert pm.is_admin_user_id(pm.OWNER_ID) and not pm.is_admin_user_id(pm.OWNER_LOGIN)
    assert pm.is_allowed_attachment_url("https://github.com/user-attachments/assets/demo")
    assert not pm.is_allowed_attachment_url("https://attacker.example/?github.com/user-attachments/demo")
    assert not pm.is_allowed_attachment_url("https://github.com:443@evil.example/user-attachments/demo")
    assert not pm.is_allowed_attachment_url("https://github.com/user-attachments/../o/r/raw/x")
    assert not pm.is_allowed_attachment_url("https://raw.githubusercontent.com/o/r/x.zip")
    assert pm.is_allowed_attachment_url("https://raw.githubusercontent.com/o/r/x.zip", redirect=True)
    meta = {"id": "demo", "name": "Demo", "version": "1.0", "versionCode": 1, "entry": "com.example.Demo", "scope": []}
    pm.apply_identity_to_meta(meta, {"uploader": "Victim", "uploaderId": "111", "maintainers": [{"id": "333"}], "developers": [{"id": "444", "login": "upstream-dev"}]})
    assert meta["uploader"] == "Victim" and meta["uploaderId"] == "111"
    assert meta["maintainers"] == [{"id": "333"}], meta
    assert meta["developers"] == [{"id": "444", "login": "upstream-dev"}], meta
    assert pm.maintainer_ids(meta) == {"111", "333"}
    assert pm.developer_ids(meta) == {"444"}
    assert pm.update_authorized_ids(meta) == {"111", "333", "444"}
    forged = {"developers": [{"id": "999", "login": "attacker"}]}
    pm.apply_identity_to_meta(forged, {"uploaderId": "111"})
    assert "developers" not in forged, "无线上身份的伪造 developers 必须清除"
    forged_empty = {"uploader": "attacker", "uploaderId": "999", "maintainers": [{"id": "999"}], "developers": [{"id": "999"}]}
    pm.apply_identity_to_meta(forged_empty, {})
    assert not any(key in forged_empty for key in pm.IDENTITY_KEYS), "空索引身份也必须清除模块包伪造身份"
    merged = pm.merge_identity_entries([
        {"uploader": "old", "uploaderId": "111", "maintainers": [{"id": "333"}], "developers": [{"id": "444", "login": "dev"}]},
        {"uploader": "new", "uploaderId": "222", "developers": [{"id": "555", "login": "dev2"}]},
    ])
    assert merged["uploader"] == "old" and merged["uploaderId"] == "111"
    assert merged["maintainers"] == [{"id": "333"}]
    assert [item["id"] for item in merged["developers"]] == ["444", "555"]

    import os
    from unittest.mock import patch
    import promote_module as promote
    import auto_publish_module as auto

    with patch.object(auto, "_daily_upload_count", return_value=2) as daily_count:
        with patch.dict(os.environ, {
            "ISSUE_AUTHOR_ID": pm.OWNER_ID,
            "ACTOR_ID": pm.OWNER_ID,
            "ISSUE_AUTHOR": pm.OWNER_LOGIN,
        }):
            auto._enforce_daily_limit()
            assert not daily_count.called, "管理员不应触发每日上传次数统计/限制"
        with patch.dict(os.environ, {
            "ISSUE_AUTHOR_ID": "111",
            "ACTOR_ID": "111",
            "ISSUE_AUTHOR": "normal-user",
        }, clear=False):
            try:
                auto._enforce_daily_limit()
            except pm.PublishError as exc:
                assert "每天最多上传或更新 2 次模块" in str(exc)
            else:
                raise AssertionError("普通账号超过每日上传限制未被拦截")
            assert daily_count.called
    root = Path(__file__).resolve().parents[2]
    for template in ("module-upload.yml", "module-update.yml"):
        text = (root / ".github/ISSUE_TEMPLATE" / template).read_text(encoding="utf-8")
        assert "管理员不受每日次数限制" in text, f"{template} 未说明管理员不受每日上传限制"
    for doc in ("AGENTS.md", ".github/copilot-instructions.md"):
        text = (root / doc).read_text(encoding="utf-8")
        assert "管理员不受" in text and "每日" in text, f"{doc} 缺少管理员每日上传豁免规则"

    with patch.object(pm, "resolve_upstream_developers", return_value=[{"id": "666", "login": "upstream"}]):
        resolved_identity = promote.trusted_promote_identity({"upstreamUrl": "https://github.com/upstream/demo"})
    assert resolved_identity.get("developers") == [{"id": "666", "login": "upstream"}]

    uploader_issue = {"user": {"login": "uploader", "id": 111}}
    beta_identity = {"uploaderId": "111", "developers": [{"id": "444", "login": "dev"}], "maintainers": [{"id": "333"}]}
    with patch.dict(os.environ, {"ACTOR_ID": "111", "ACTOR": "uploader"}):
        identity = promote.require_promote_identity(uploader_issue, beta_identity)
        assert identity["uploaderId"] == "111" and identity["developers"][0]["id"] == "444"
    with patch.dict(os.environ, {"ACTOR_ID": "444", "ACTOR": "dev"}):
        promote.require_promote_identity(uploader_issue, beta_identity)
    with patch.dict(os.environ, {"ACTOR_ID": "364814996", "ACTOR": "LuoXiaohei-520"}):
        promote.require_promote_identity(uploader_issue, beta_identity)
    with patch.dict(os.environ, {"ACTOR_ID": "999", "ACTOR": "attacker"}):
        try:
            promote.require_promote_identity(uploader_issue, beta_identity)
        except pm.PublishError:
            pass
        else:
            raise AssertionError("陌生账号不应获得转正权限")
    maintainer_issue = {"user": {"login": "maintainer", "id": 333}}
    with patch.dict(os.environ, {"ACTOR_ID": "333", "ACTOR": "maintainer"}):
        try:
            promote.require_promote_identity(maintainer_issue, beta_identity)
        except pm.PublishError:
            pass
        else:
            raise AssertionError("显式维护者不应获得转正权限")
    stranger_issue = {"user": {"login": "stranger", "id": 999}}
    with patch.dict(os.environ, {"ACTOR_ID": "364814996", "ACTOR": "LuoXiaohei-520"}):
        try:
            promote.require_promote_identity(stranger_issue, beta_identity)
        except pm.PublishError:
            pass
        else:
            raise AssertionError("Issue 作者不是允许身份时管理员代触发也应拒绝")
        promote.require_promote_identity({"user": {"login": "LuoXiaohei-520", "id": 364814996}}, {})
    existing_entry = {"uploaderId": "111", "developers": [{"id": "444", "login": "dev"}], "maintainers": [{"id": "333"}]}
    beta_entry = {"uploaderId": "111", "developers": [{"id": "555", "login": "dev2"}]}
    with patch.dict(os.environ, {"ACTOR_ID": "555", "ACTOR": "dev2"}):
        merged_identity = promote.require_promote_identity(
            {"user": {"login": "dev2", "id": 555}}, beta_entry, existing_entry
        )
        assert {item["id"] for item in merged_identity["developers"]} == {"444", "555"}
    legacy_existing = {"developers": [{"id": "444", "login": "dev"}]}
    with patch.dict(os.environ, {"ACTOR_ID": "111", "ACTOR": "uploader"}):
        try:
            promote.require_promote_identity(uploader_issue, {"uploaderId": "111"}, legacy_existing)
        except pm.PublishError:
            pass
        else:
            raise AssertionError("旧正式版条目无 uploaderId 时不得凭测试版自称上传者身份放行")
    with patch.dict(os.environ, {"ACTOR_ID": "444", "ACTOR": "dev"}):
        legacy_identity = promote.require_promote_identity(
            {"user": {"login": "dev", "id": 444}}, {"uploaderId": "111"}, legacy_existing
        )
        assert legacy_identity.get("developers") == [{"id": "444", "login": "dev"}]
    assert pm.github_repo_owner("https://github.com/LuZe0y/FucSuperX") == "LuZe0y"
    assert pm.github_repo_owner("https://github.com/LuZe0y/FucSuperX.git") == "LuZe0y"
    assert pm.github_repo_owner("https://github.com.evil.example/LuZe0y/FucSuperX") == ""
    assert pm.github_repo_owner("https://github.com/LuZe0y") == ""
    assert pm.github_repo_owner("https://evil.example/github.com/LuZe0y/FucSuperX") == ""
    pm.validate_meta(meta)
    root = Path(__file__).resolve().parents[2]
    for name in ("module-upload.yml", "module-edit.yml", "module-downgrade.yml", "module-promote.yml", "module-unlist.yml"):
        text = (root / ".github/workflows" / name).read_text(encoding="utf-8")
        assert "ISSUE_AUTHOR_ID:" in text and "ACTOR_ID:" in text, f"{name} 缺少身份编号环境变量"
    assert "364814996" in (root / ".github/workflows/admin-verify.yml").read_text(encoding="utf-8")
    assert "维护者 GitHub 账号" in (root / "scripts/module-upload/sync_edit_templates.py").read_text(encoding="utf-8")
    assert "维护者 GitHub 账号" in (root / ".github/ISSUE_TEMPLATE/module-edit.yml").read_text(encoding="utf-8")
    assert pm.update_target_from_title("[模块更新] demo-1") == "demo-1"
    assert pm.update_target_from_title("[模块上传] demo-1") == ""
    for bad_title in ("[模块更新]", "[模块更新] bad id", "[模块更新] ../demo"):
        try:
            pm.update_target_from_title(bad_title)
        except pm.PublishError:
            pass
        else:
            raise AssertionError(f"非法更新标题未被拒绝：{bad_title}")
    upload_workflow = (root / ".github/workflows/module-upload.yml").read_text(encoding="utf-8")
    assert "[模块更新]" in upload_workflow and "ISSUE_TITLE:" in upload_workflow
    temproot_workflow = (root / ".github/workflows/temproot-upload.yml").read_text(encoding="utf-8")
    assert "[方案更新]" in temproot_workflow and "ISSUE_TITLE:" in temproot_workflow
    module_template = (root / ".github/ISSUE_TEMPLATE/module-update.yml").read_text(encoding="utf-8")
    assert 'title: "[模块更新] "' in module_template and "label: 模块包" in module_template
    for label in (
        "label: 模块名称", "label: 模块介绍", "label: 开发者", "label: 开发者关注链接",
        "label: 支持的系统版本", "label: 支持的机型", "label: 支持的作用域版本",
        "label: 原始开源链接", "label: 开源项目声明", "label: 更新日志",
    ):
        assert label in module_template, f"module-update.yml 缺少字段：{label}"
    inherited = {
        "id": "demo", "name": "新包名称", "summary": "新包简介", "description": "新包简介",
        "author": "新包作者", "authorLinks": [], "systems": [], "devices": [], "scopeVersions": [],
        "upstreamUrl": "", "openSource": [{"name": "新包声明", "url": "https://github.com/new/dep"}],
        "scope": ["com.example.app"], "version": "1.3", "versionCode": 4,
    }
    existing = {
        "id": "demo", "name": "旧模块名称", "summary": "旧模块介绍", "description": "旧模块介绍",
        "author": "小芳数码", "authorLinks": [{"platform": "酷安", "handle": "小芳数码", "url": "https://www.coolapk.com/u/1"}],
        "systems": ["OriginOS 7"], "devices": ["支持肩键的机型"], "scopeVersions": ["游戏魔盒V15.0.10.00"],
        "upstreamUrl": "https://github.com/old/source", "openSource": [{"name": "旧声明", "url": "https://github.com/old/dep"}],
        "version": "1.2", "versionCode": 3,
    }
    pm.inherit_existing_module_meta(inherited, [existing])
    assert inherited["name"] == "旧模块名称" and inherited["summary"] == "旧模块介绍"
    assert inherited["description"] == "旧模块介绍" and inherited["author"] == "小芳数码"
    assert inherited["authorLinks"][0]["url"] == "https://www.coolapk.com/u/1"
    assert inherited["systems"] == ["OriginOS 7"] and inherited["devices"] == ["支持肩键的机型"]
    assert inherited["scopeVersions"] == ["游戏魔盒V15.0.10.00"]
    assert inherited["upstreamUrl"] == "https://github.com/old/source"
    assert inherited["openSource"][0]["url"] == "https://github.com/old/dep"
    assert inherited["scope"] == ["com.example.app"] and inherited["versionCode"] == 4
    overridden = {
        "id": "demo", "name": "新包名称", "summary": "新包简介", "author": "新包作者",
        "authorLinks": [], "systems": [], "devices": [], "scopeVersions": [],
    }
    pm.inherit_existing_module_meta(overridden, [existing])
    pm.apply_form_metadata(overridden, "### 模块名称\n\n表单新名称\n\n### 模块介绍\n\n表单新介绍\n\n### 开发者\n\n表单作者\n\n### 更新日志\n\n1. 改动")
    assert overridden["name"] == "表单新名称" and overridden["summary"] == "表单新介绍"
    assert overridden["description"] == "表单新介绍" and overridden["author"] == "表单作者"
    assert overridden["authorLinks"][0]["url"] == "https://www.coolapk.com/u/1"
    assert "inherit_existing_module_meta" in (root / "scripts/module-upload/publish_module.py").read_text(encoding="utf-8")
    auto_publish_src = (root / "scripts/module-upload/auto_publish_module.py").read_text(encoding="utf-8")
    assert "apply_existing_update_metadata" in auto_publish_src
    assert "测试完成后转正式版" in auto_publish_src and "扩展模块 → 测试版" in auto_publish_src
    assert "sync_editable_from_index(meta, current)" in (root / "scripts/module-upload/edit_module.py").read_text(encoding="utf-8")
    temproot_template = (root / ".github/ISSUE_TEMPLATE/temproot-update.yml").read_text(encoding="utf-8")
    assert 'title: "[方案更新] "' in temproot_template and "label: 方案源码 / APK / 方案包" in temproot_template
    for label in (
        "label: 方案名称", "label: 开发者", "label: 开发者关注链接", "label: 适用设备",
        "label: 支持的管理器", "label: 风险提示", "label: 方案简介", "label: 方案说明",
        "label: 开源项目声明", "label: 更新日志",
    ):
        assert label in temproot_template, f"temproot-update.yml 缺少字段：{label}"
    assert "优先沿用线上已有方案" in (root / "AGENTS.md").read_text(encoding="utf-8")
    duplicate_src = (root / "scripts/module-upload/duplicate_detector.py").read_text(encoding="utf-8")
    assert "update_target_from_title" in duplicate_src and "版本必须高于旧版本" in duplicate_src
    assert "update_authorized_ids" in duplicate_src and "原始开源模块开发者" in duplicate_src
    publish_src = (root / "scripts/module-upload/publish_module.py").read_text(encoding="utf-8")
    assert "preservedExisting" in publish_src and "remove_index=False" in publish_src
    assert "resolve_upstream_developers" in publish_src and "developers" in publish_src
    promote_src = (root / "scripts/module-upload/promote_module.py").read_text(encoding="utf-8")
    assert "require_admin_promote" not in promote_src and "仅限站点管理员" not in promote_src
    assert "require_promote_identity" in promote_src and "trusted_promote_identity" in promote_src
    assert "仅原上传者、原始开源模块开发者或站点管理员" in promote_src
    assert "apply_identity_to_meta(meta, identity)" in promote_src
    assert "if any(key in beta_entry" not in promote_src
    assert "is_admin_user_id" in promote_src
    for name in ("AGENTS.md", ".github/copilot-instructions.md"):
        rules = (root / name).read_text(encoding="utf-8")
        assert "仅限站点管理员" not in rules and "不能直接转正" not in rules
        assert "原上传者" in rules and "原始开源" in rules and "转正" in rules
    edit_src = (root / "scripts/module-upload/edit_module.py").read_text(encoding="utf-8")
    assert "resolve_upstream_developers" in edit_src
    assert "原始开源模块开发者" in module_template and "原始开源仓库开发者" in (root / ".github/ISSUE_TEMPLATE/module-upload.yml").read_text(encoding="utf-8")
    assert "原始漏洞方案开发者" in temproot_template and "原始漏洞方案仓库开发者" in (root / ".github/ISSUE_TEMPLATE/temproot-upload.yml").read_text(encoding="utf-8")


def check_security_hardening() -> None:
    root = Path(__file__).resolve().parents[2]
    upload = root / "scripts" / "module-upload"
    upstream_dir = root / "scripts" / "module-upstream"
    publish_src = (upload / "publish_module.py").read_text(encoding="utf-8")
    assert "access_token" not in publish_src
    assert 'Authorization": f"Bearer {GITEE_TOKEN}"' in publish_src
    assert "build_subprocess_env" in publish_src and "redact_secrets" in publish_src
    assert "github_event_payload" in publish_src and "缺少操作者 GitHub 数字 ID，无法确认更新权限" in publish_src
    assert "load_issue_context" in publish_src and 'event.get("issue")' in publish_src
    for name in ("duplicate_detector.py", "unlist_module.py", "sync_review_index.py"):
        text = (upload / name).read_text(encoding="utf-8")
        assert "access_token" not in text, f"{name} 仍在使用 URL access_token"
    duplicate_src = (upload / "duplicate_detector.py").read_text(encoding="utf-8")
    assert "release_signing.verify_index(index)" in duplicate_src
    unlist_src = (upload / "unlist_module.py").read_text(encoding="utf-8")
    assert "base.gitee_request(" in unlist_src and "release_signing.verify_index(index)" in unlist_src
    assert 'Authorization": f"Bearer {token}"' in unlist_src
    sync_review = (upload / "sync_review_index.py").read_text(encoding="utf-8")
    assert 'Authorization": f"Bearer {token}"' in sync_review and "redact_secrets" in sync_review
    promote_src = (upload / "promote_module.py").read_text(encoding="utf-8")
    assert "require_promote_identity" in promote_src and "security_utils.safe_exception_text" in promote_src
    downgrade_src = (upload / "downgrade_module.py").read_text(encoding="utf-8")
    assert "release_signing.verify_index(index)" in downgrade_src and "verify_module_entry(entry)" in downgrade_src
    announcement_src = (upload / "announcement_admin.py").read_text(encoding="utf-8")
    assert "_resolve_public_image_ip" in announcement_src and "ip.is_global" in announcement_src
    assert "_PinnedHTTPSConnection" in announcement_src and "server_hostname=self.host" in announcement_src
    temproot_src = (upload / "temproot_admin.py").read_text(encoding="utf-8")
    assert "oauth2:{token}@" not in temproot_src and "GIT_ASKPASS" in temproot_src
    upstream = (upstream_dir / "sync_upstream.py").read_text(encoding="utf-8")
    assert "archive.extractall" not in upstream
    assert "safe_extract_archive" in upstream and "local_security_scan" in upstream and "virustotal_scan" in upstream
    assert "adapter_env" in upstream and "ACTOR_ID" in upstream and "OWNER_ID" in upstream
    for path in list(upload.glob("*.py")) + list(upstream_dir.glob("*.py")):
        if path.name in ("security_utils.py", "verify_source_builder.py"):
            continue
        text = path.read_text(encoding="utf-8", errors="ignore")
        assert "access_token" not in text, f"{path.name} 仍包含 access_token"
    for name in ("module-upload.yml", "module-promote.yml", "module-edit.yml", "module-unlist.yml", "temproot-upload.yml"):
        text = (root / ".github" / "workflows" / name).read_text(encoding="utf-8")
        assert "contents: read" in text and "sync-templates:" in text, f"{name} 未拆分最小权限模板同步任务"
    upload_wf = (root / ".github" / "workflows" / "module-upload.yml").read_text(encoding="utf-8")
    assert "0352c0a45bd22f80f6b26e485cd04da8047baa5de54865281fb9f89a4a7bcf2a" in upload_wf
    assert "sha256sum -c -" in upload_wf


def check_hot_toggle_rules() -> None:
    root = Path(__file__).resolve().parents[2]
    agents = (root / "AGENTS.md").read_text(encoding="utf-8")
    assert "热切换必须完整原地生效" in agents and "返回 `true`" in agents and "不能交半成品" in agents
    assert "onHostDeactivated" in agents and "实时配置" in agents
    lessons = (root / "scripts/module-upstream/FIX_LESSONS.md").read_text(encoding="utf-8")
    assert "LiquidTab 3.0.8 热切换是半成品" in lessons and "单应用开关" in lessons
    copilot = (root / ".github/copilot-instructions.md").read_text(encoding="utf-8")
    assert "热切换必须完整原地生效" in copilot and "check_hot_toggle_rules" not in copilot
    readme = (root / "README.md").read_text(encoding="utf-8")
    assert "热切换模块规则" in readme
    upstream_readme = (root / "scripts/module-upstream/README.md").read_text(encoding="utf-8")
    assert "热切换必须完整原地生效" in upstream_readme


def check_release_signing_rules() -> None:
    root = Path(__file__).resolve().parents[2]
    upload = root / "scripts" / "module-upload"
    signing = (upload / "release_signing.py").read_text(encoding="utf-8")
    assert "def sign_index(" in signing and "def verify_index(" in signing
    assert "def sign_module_entry(" in signing and "def verify_module_entry(" in signing
    assert "def sign_scheme_entry(" in signing and "def verify_scheme_entry(" in signing
    atomic = (upload / "atomic_index.py").read_text(encoding="utf-8")
    assert "release_signing.verify_index(index)" in atomic
    assert "release_signing.sign_index(index)" in atomic
    assert "release_signing.verify_module_entry(entry)" in atomic
    assert "release_signing.sign_module_entry(entry, canonical)" in atomic
    publish = (upload / "publish_module.py").read_text(encoding="utf-8")
    assert "release_signing.verify_index(index)" in publish
    assert "release_signing.sign_module_entry(entry, canonical)" in publish
    assert "release_signing.sign_index(index)" in publish
    assert "release_signing.verify_module_entry(found)" in publish
    for name, needles in (
        ("edit_module.py", ("release_signing.verify_module_entry(current)", "release_signing.sign_module_entry(entry, canonical)")),
        ("downgrade_module.py", ("release_signing.sign_module_entry(restored, raw)",)),
        ("promote_module.py", ("release_signing.verify_index(index)", "release_signing.verify_module_entry(entry)")),
        ("temproot_admin.py", ("release_signing.verify_index(index)", "release_signing.sign_index(index)", "release_signing.sign_scheme_entry(item)")),
    ):
        source = (upload / name).read_text(encoding="utf-8")
        for needle in needles:
            assert needle in source, f"{name} 缺少签名调用：{needle}"
    upstream = (root / "scripts" / "module-upstream" / "sync_upstream.py").read_text(encoding="utf-8")
    assert "release_signing.verify_index(data)" in upstream
    for name in (
        "module-upload.yml", "module-edit.yml", "module-promote.yml", "module-unlist.yml",
        "module-downgrade.yml", "module-upstream-sync.yml", "temproot-admin.yml", "temproot-upload.yml",
    ):
        text = (root / ".github/workflows" / name).read_text(encoding="utf-8")
        assert "MODULE_SIGNING_KEY: ${{ secrets.MODULE_SIGNING_KEY }}" in text, f"{name} 缺少 MODULE_SIGNING_KEY"
    temproot_upload = (root / ".github/workflows" / "temproot-upload.yml").read_text(encoding="utf-8")
    assert "1306aa0d3f14b0a5c01afcc4c081adedacccc667" in temproot_upload
    assert "9c7e1dad22ffdb774b60ac6ff22a0b61d76f54ca1578e183bd5a95b513c2018d" in temproot_upload
    for template in ("temproot-upload.yml", "temproot-update.yml"):
        assert "cleanup.sh" in (root / ".github" / "ISSUE_TEMPLATE" / template).read_text(encoding="utf-8")
    security_utils = (upload / "security_utils.py").read_text(encoding="utf-8")
    assert "def redact_secrets(" in security_utils and "def safe_exception_text(" in security_utils
    agents = (root / "AGENTS.md").read_text(encoding="utf-8")
    assert "所有模块/方案索引写入必须重新签名" in agents
    copilot = (root / ".github/copilot-instructions.md").read_text(encoding="utf-8")
    assert "所有模块/方案索引写入必须重新签名" in copilot
    readme = (root / "README.md").read_text(encoding="utf-8")
    assert "索引签名校验" in readme


def check_cloud_hardening_round() -> None:
    import ast
    import atomic_index as atomic
    import announcement_admin as ann

    root = Path(__file__).resolve().parents[2]
    upload = root / "scripts" / "module-upload"
    for filename, module_name in (
        ("auto_publish_module.py", "json"),
        ("blocklist.py", "security_utils"),
    ):
        tree = ast.parse((upload / filename).read_text(encoding="utf-8"))
        imported: set[str] = set()
        for node in tree.body:
            if isinstance(node, ast.Import):
                imported.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module.split(".")[0])
        assert module_name in imported, f"{filename} 缺少 import {module_name}"

    for bad_name in ("/tmp/evil.java", "..\\evil.java", "../evil.java", "a/../../evil.java", "C:/evil.java"):
        try:
            pm.normalize_source_name(bad_name)
        except pm.PublishError:
            pass
        else:
            raise AssertionError(f"非法源码路径未被拒绝：{bad_name}")
    assert pm.normalize_source_name("app/src/main/java/A.java") == "app/src/main/java/A.java"
    with tempfile.TemporaryDirectory() as temp:
        target = pm.source_target(Path(temp), "app/src/main/java/A.java")
        assert target == Path(temp) / "app/src/main/java/A.java"
    for bad_package in ("com/example", "../evil", "com..evil", "com.example-x", "1bad.pkg"):
        try:
            pm.validate_java_package(bad_package, "namespace")
        except pm.PublishError:
            pass
        else:
            raise AssertionError(f"非法 Java 包名未被拒绝：{bad_package}")
    assert pm.validate_java_package("com.example.module") == "com.example.module"
    try:
        pm.build_source_package(make_zip({
            "app/src/main/java/A.java": "class A {}",
            "/tmp/evil.java": "class Evil {}",
        }))
    except pm.PublishError as exc:
        assert "路径" in str(exc)
    else:
        raise AssertionError("含绝对路径的源码 zip 未被拒绝")

    base_meta = {
        "id": "com-test-hardening",
        "name": "测试模块",
        "version": "1.0.0",
        "versionCode": 1,
        "entry": "com.example.Hook",
        "scope": ["android"],
    }
    meta = dict(base_meta, padding="x" * 300000)
    pm.validate_meta(meta)
    assert "padding" not in meta and "padding" not in pm.public_meta(meta)
    legacy_meta = dict(base_meta, system="OriginOS 7")
    pm.validate_meta(legacy_meta)
    assert legacy_meta.get("systems") == ["OriginOS 7"] and "system" not in legacy_meta
    parsed_meta, _ = pm.parse_module_files(
        json.dumps(dict(base_meta, padding="y" * 4096), ensure_ascii=False).encode("utf-8"),
        b"dex\n035\x00",
    )
    assert "padding" not in parsed_meta
    huge_meta = dict(base_meta, settings=[
        {"key": f"huge_{i}", "title": "测试", "type": "switch", "summary": "x" * 1024}
        for i in range(400)
    ])
    try:
        pm.validate_meta(huge_meta)
    except pm.PublishError as exc:
        assert "256KB" in str(exc) or "过大" in str(exc), exc
    else:
        raise AssertionError("超大 module.json 元数据未被拒绝")
    try:
        pm.ensure_index_entry_size({"id": "x", "blob": "x" * (300 * 1024)})
    except pm.PublishError:
        pass
    else:
        raise AssertionError("超大索引条目未被拒绝")
    try:
        pm.encode_index({"modules": [{"id": f"m{i}", "blob": "x" * (200 * 1024)} for i in range(12)]})
    except pm.PublishError:
        pass
    else:
        raise AssertionError("超大模块索引未被拒绝")
    assert pm.MAX_MODULE_BYTES == 16 * 1024 * 1024
    assert pm.MAX_DEX_BYTES == 12 * 1024 * 1024
    assert pm.MAX_MODULE_JSON_BYTES == 256 * 1024
    assert pm.MAX_INDEX_BYTES == 2 * 1024 * 1024
    assert pm.MAX_INDEX_ENTRY_BYTES == 256 * 1024
    assert "MAX_INDEX_ENTRY_BYTES" in (upload / "atomic_index.py").read_text(encoding="utf-8")
    assert "MAX_INDEX_BYTES" in (upload / "atomic_index.py").read_text(encoding="utf-8")
    assert "validate_meta(meta)" in (upload / "publish_module.py").read_text(encoding="utf-8")

    official = (
        "https://gitee.com/LuoXiaohei520/chatnotify-modules-beta/raw/"
        + "a" * 40 + "/announcement-images/" + "b" * 32 + ".jpg"
    )
    assert ann.is_official_announcement_image(official)
    for bad in (
        official.replace("https://", "http://"),
        official.replace("gitee.com", "evil.example"),
        official.replace("chatnotify-modules-beta", "other-repo"),
        official.replace("a" * 40, "master"),
        official + "?x=1",
        "https://gitee.com/LuoXiaohei520/chatnotify-modules-beta/raw/master/announcement-images/" + "b" * 32 + ".jpg",
    ):
        assert not ann.is_official_announcement_image(bad), bad
    assert ann.validate_images([{"url": official, "afterLine": 1}]) == [{"url": official, "afterLine": 1}]
    try:
        ann.validate_images([{
            "url": "https://gitee.com/LuoXiaohei520/chatnotify-modules-beta/raw/master/announcement-images/" + "b" * 32 + ".jpg",
            "afterLine": 1,
        }])
    except ann.AdminError:
        pass
    else:
        raise AssertionError("未固定提交的公告图片未被拒绝")
    announcement_src = (upload / "announcement_admin.py").read_text(encoding="utf-8")
    assert "is_official_announcement_image" in announcement_src
    assert "ensure_ascii=True" in announcement_src
    assert 'host == "gitee.com" or' not in announcement_src
    calendar_images = ann.load_calendar_images()
    for calendar in (ann.load_festival_calendar(), ann.load_memorial_calendar()):
        for event in calendar:
            assert event["name"] in calendar_images, f"缺少公告配图：{event['name']}"
    for image_url in calendar_images.values():
        assert ann.is_official_announcement_image(image_url), image_url

    for name in ("unlist_module.py", "promote_module.py"):
        source = (upload / name).read_text(encoding="utf-8")
        assert "preview_match" not in source and "raw/master/(images/" not in source, f"{name} 仍按 preview 任意删图"
    assert "module_image_paths(module_id)" in (upload / "unlist_module.py").read_text(encoding="utf-8")
    assert "cleanup.module_image_paths(module_id)" in (upload / "promote_module.py").read_text(encoding="utf-8")
    assert hasattr(atomic, "mutate_live_index")

    # 纯按钮工具模块（宿主不加载 DEX）转正时必须允许非 dex 占位代码，其他模块仍严格拒绝。
    assert pm.is_utility_tool_module("com-vivo-superx-unlock")
    utility_meta = dict(base_meta, id="com-vivo-superx-unlock")
    utility_meta_bytes = json.dumps(utility_meta, ensure_ascii=False).encode("utf-8")
    try:
        pm.parse_module_files(utility_meta_bytes, b"encrypted-placeholder")
    except pm.PublishError as exc:
        assert "dex" in str(exc)
    else:
        raise AssertionError("普通模块的非 dex classes.dex 未被拒绝")
    _, utility_dex = pm.parse_module_files(utility_meta_bytes, b"encrypted-placeholder", allow_non_dex=True)
    assert utility_dex == b"encrypted-placeholder"
    promote_src = (upload / "promote_module.py").read_text(encoding="utf-8")
    duplicate_src = (upload / "duplicate_detector.py").read_text(encoding="utf-8")
    publish_src = (upload / "publish_module.py").read_text(encoding="utf-8")
    assert "allow_non_dex" in promote_src and "is_utility_tool_module" in promote_src
    assert "is_utility_tool_module" in duplicate_src
    for needle in ("MAX_GITEE_ATTEMPTS", "GITEE_WRITE_TIMEOUT", "GIT_PUSH_THRESHOLD", "put_file_via_git", "git_blob_sha", "is_retryable_gitee_status"):
        assert needle in publish_src, f"publish_module.py 缺少 Gitee 写入重试标记：{needle}"
    for name in ("version_history.py", "atomic_index.py", "unlist_module.py"):
        src = (upload / name).read_text(encoding="utf-8")
        assert "requests.RequestException" in src and "is_retryable_gitee_status" in src, f"{name} 缺少 Gitee 网络重试"

    agents = (root / "AGENTS.md").read_text(encoding="utf-8")
    copilot = (root / ".github/copilot-instructions.md").read_text(encoding="utf-8")
    readme = (root / "README.md").read_text(encoding="utf-8")
    lessons = (root / "scripts/module-upstream/FIX_LESSONS.md").read_text(encoding="utf-8")
    for text, label in ((agents, "AGENTS.md"), (copilot, ".github/copilot-instructions.md")):
        for needle in (
            "normalize_source_name", "256KB", "2MB", "check_cloud_hardening_round",
            "SafeNet.validateUrl()", "纯按钮工具模块", "GITEE_WRITE_TIMEOUT", "GIT_PUSH_THRESHOLD", "put_file_via_git", "allow_non_dex",
        ):
            assert needle in text, f"{label} 缺少安全加固规则：{needle}"
    assert "对话通知匣子" in readme and "http://" not in readme and "https://" not in readme
    assert "模块转正超时" in lessons and "check_cloud_hardening_round" in lessons


def check_security_fixes_round() -> None:
    # 1) DEX 字符串扫描不能截断到前 30 万条，排在前面的填充不能藏住恶意字符串。
    padding_count = 300_000
    string_count = padding_count + 2
    ids_off = 0x70
    data_off = ids_off + string_count * 4
    benign_off = data_off
    su_off = benign_off + 3
    dash_c_off = su_off + 4
    raw = bytearray(data_off + 11)
    raw[:4] = b"dex\n"
    raw[0x38:0x3C] = string_count.to_bytes(4, "little")
    raw[0x3C:0x40] = ids_off.to_bytes(4, "little")
    raw[data_off:data_off + 3] = b"\x01a\x00"
    raw[su_off:su_off + 4] = b"\x02su\x00"
    raw[dash_c_off:dash_c_off + 4] = b"\x02-c\x00"
    ids = array.array("I", [benign_off] * padding_count + [su_off, dash_c_off])
    if sys.byteorder != "little":
        ids.byteswap()
    raw[ids_off:data_off] = ids.tobytes()
    extracted = review_scan.dex_strings(bytes(raw))
    assert "\nsu\n-c\n" in "\n" + extracted + "\n", "第 30 万条之后的 DEX 字符串必须继续扫描"
    padded_scan = review_scan.local_security_scan(extracted)
    assert padded_scan["root"] and "Root 提权参数组合（su + -c）" in padded_scan["rejectReasons"][0], padded_scan

    def single_string_dex(data: bytes) -> bytes:
        dex = bytearray(0x74 + len(data))
        dex[:4] = b"dex\n"
        dex[0x38:0x3C] = (1).to_bytes(4, "little")
        dex[0x3C:0x40] = (0x70).to_bytes(4, "little")
        dex[0x70:0x74] = (0x74).to_bytes(4, "little")
        dex[0x74:] = data
        return bytes(dex)

    for bad_dex in (
        single_string_dex(b"\x03abc"),  # 缺少 NUL 结束符
        single_string_dex(b"\x80\x80\x04" + b"a" * 70000 + b"\x00"),  # 超过单字符串 64KB 上限
        b"not-a-dex",
    ):
        try:
            review_scan.dex_strings(bad_dex)
        except review_scan.SecurityScanError:
            pass
        else:
            raise AssertionError("畸形或超长 DEX 字符串未被失败关闭")

    # 2) 扫描到超大条目时必须直接拒绝，不能静默 continue 跳过。
    oversized = make_zip({"module.json": "{}", "big.txt": "x" * (4 * 1024 * 1024 + 1)})
    try:
        review_scan.collect_scan_text(oversized)
    except review_scan.SecurityScanError as exc:
        assert "过大" in str(exc) or "上限" in str(exc), exc
    else:
        raise AssertionError("超大扫描条目的模块未被失败关闭")

    # 3) 元数据：host_enabled 为宿主保留键；hotToggle/hotOff 必须严格校验。
    base_meta = {
        "id": "com-test-security-fixes",
        "name": "安全修复测试",
        "version": "1.0.0",
        "versionCode": 1,
        "entry": "com.example.Hook",
        "scope": ["android"],
    }
    setting = {"key": "recents_beautify", "title": "后台美化", "type": "switch", "default": True}
    valid_hot = dict(base_meta, settings=[setting], hotToggle=True, hotOff={"recents_beautify": False})
    pm.validate_meta(valid_hot)
    invalid_metas = [
        dict(base_meta, settings=[{"key": "host_enabled", "title": "保留", "type": "switch"}]),
        dict(base_meta, settings=[setting, dict(setting)]),
        dict(base_meta, settings=["not-object"]),
        dict(base_meta, settings=[{"key": "x", "title": "坏类型", "type": "unknown"}]),
        dict(base_meta, settings=[setting], hotToggle="yes"),
        dict(base_meta, settings=[setting], hotToggle=True, hotOff=["bad"]),
        dict(base_meta, settings=[setting], hotToggle=True, hotOff={"host_enabled": True}),
        dict(base_meta, settings=[setting], hotToggle=True, hotOff={"unknown_key": False}),
        dict(base_meta, settings=[setting], hotToggle=True, hotOff={"recents_beautify": [1, 2]}),
        dict(base_meta, settings=[setting], hotToggle=False, hotOff={"recents_beautify": False}),
    ]
    for invalid in invalid_metas:
        try:
            pm.validate_meta(invalid)
        except pm.PublishError:
            pass
        else:
            raise AssertionError(f"非法热切换元数据未被拒绝：{invalid}")
    old_actor = os.environ.get("ACTOR_ID")
    try:
        os.environ["ACTOR_ID"] = "12345"
        try:
            pm.enforce_hot_toggle_policy(valid_hot, None)
        except pm.PublishError:
            pass
        else:
            raise AssertionError("普通上传者新增 hotToggle 模块未被拒绝")
        pm.enforce_hot_toggle_policy(valid_hot, {"hotToggle": True})
        os.environ["ACTOR_ID"] = pm.OWNER_ID
        pm.enforce_hot_toggle_policy(valid_hot, None)
    finally:
        if old_actor is None:
            os.environ.pop("ACTOR_ID", None)
        else:
            os.environ["ACTOR_ID"] = old_actor

    # 4) 源码 zip 读取必须走单项+累计解压预算。
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("big.txt", b"x" * 1000)
    with zipfile.ZipFile(io.BytesIO(buf.getvalue())) as archive:
        try:
            pm.ZipReadBudget(100).read(archive, "big.txt", max_bytes=1000)
        except pm.PublishError as exc:
            assert "总大小" in str(exc) or "上限" in str(exc), exc
        else:
            raise AssertionError("源码 zip 累计解压超限未被拒绝")
        try:
            pm.ZipReadBudget(5000).read(archive, "big.txt", max_bytes=100)
        except pm.PublishError as exc:
            assert "单文件" in str(exc) or "上限" in str(exc), exc
        else:
            raise AssertionError("源码 zip 单文件超限未被拒绝")

    upload = Path(__file__).resolve().parent
    publish_src = (upload / "publish_module.py").read_text(encoding="utf-8")
    review_src = (upload / "sync_review_index.py").read_text(encoding="utf-8")
    for needle in ("MAX_DEX_STRINGS", "MAX_DEX_STRING_BYTES", "MAX_SCAN_TEXT_CHARS", "SecurityScanError"):
        assert needle in review_src, f"sync_review_index.py 缺少扫描加固标记：{needle}"
    for needle in ("ZipReadBudget", "MAX_SOURCE_TOTAL_BYTES", "MAX_SOURCE_ARCHIVE_ENTRIES", "enforce_hot_toggle_policy", "RESERVED_SETTING_KEYS"):
        assert needle in publish_src, f"publish_module.py 缺少安全修复标记：{needle}"
    root = Path(__file__).resolve().parents[2]
    agents = (root / "AGENTS.md").read_text(encoding="utf-8")
    copilot = (root / ".github/copilot-instructions.md").read_text(encoding="utf-8")
    readme = (root / "README.md").read_text(encoding="utf-8")
    for text, label in ((agents, "AGENTS.md"), (copilot, ".github/copilot-instructions.md"), (readme, "README.md")):
        for needle in (
            "全量扫描 DEX 字符串", "SecurityScanError", "host_enabled", "hotToggle",
            "ZipReadBudget", "实时活动查询失败", "MODULE_EVENT",
        ):
            assert needle in text, f"{label} 缺少本轮安全修复规则：{needle}"
    assert "30 万" in agents and "30 万" in copilot
    assert "失败关闭" in agents and "失败关闭" in copilot



def check_derived_apk_update_metadata() -> None:
    """无 assets/module.json 的 APK/源码更新：绑定标题目标编号、继承设置与热切换、自动续版本号。"""
    root = Path(__file__).resolve().parents[2]
    upload = root / "scripts/module-upload"
    publish_src = (upload / "publish_module.py").read_text(encoding="utf-8")
    for needle in (
        "_idDerived", "_apkWithoutModuleJson", "_sourceWithoutModuleJson",
        "inherit_derived_update_metadata", "advance_derived_update_version_code",
        "load_existing_module_meta",
    ):
        assert needle in publish_src, f"publish_module.py 缺少 APK 更新适配标记：{needle}"

    existing_entry = {
        "id": "gameblur", "name": "GameBlur", "summary": "旧简介", "description": "旧说明",
        "author": "Nya 重庆", "authorLinks": [], "systems": ["OriginOS 7"],
        "devices": ["旧机型"], "scopeVersions": ["旧版本"], "version": "1.6", "versionCode": 17,
        "entry": "local.gamecube.sidebar.tint.SidebarTint",
    }
    existing_full = {
        "id": "gameblur", "name": "GameBlur", "version": "1.6", "versionCode": 17,
        "entry": "local.gamecube.sidebar.tint.SidebarTint",
        "scope": ["com.vivo.gamecube", "com.vivo.sdkplugin", "com.bbk.launcher2"],
        "scopeNames": {"com.vivo.gamecube": "游戏魔盒", "com.vivo.sdkplugin": "vivo服务安全插件", "com.bbk.launcher2": "系统桌面"},
        "preview": "https://gitee.com/LuoXiaohei520/chatnotify-modules/raw/master/images/gameblur-hero.png",
        "minHost": 335,
        "settings": [
            {"key": "advanced_material", "type": "switch", "title": "高级材质", "default": True},
            {"key": "kpl_theme", "type": "switch", "title": "补齐 KPL 十周年边框", "default": False},
            {"key": "desktop_gesture", "type": "switch", "title": "桌面双指启动游戏空间", "default": False},
        ],
        "hotToggle": True,
        "hotOff": {"advanced_material": False, "kpl_theme": False, "host_enabled": False, "desktop_gesture": False},
    }
    old_read = pm.read_repo_modules
    old_load = pm.load_existing_module_meta
    old_cache = dict(pm._EXISTING_MODULE_META_CACHE)
    try:
        pm._EXISTING_MODULE_META_CACHE.clear()
        pm.read_repo_modules = lambda repo, branch="master": [] if "beta" in repo else [existing_entry]
        pm.load_existing_module_meta = lambda repo, module_id, entry: dict(existing_full)
        raw_meta = {
            "id": "local-gamecube-sidebar-tint", "name": "GameBlur", "summary": "旧简介",
            "description": "旧说明", "author": "", "authorLinks": [], "systems": [], "devices": [],
            "scopeVersions": [], "scope": ["com.vivo.sdkplugin", "com.bbk.launcher2"],
            "version": "1.7", "versionCode": 17, "entry": pm.LEGACY_XPOSED_ENTRY,
            "_idDerived": True, "_apkWithoutModuleJson": True,
        }
        pm.apply_existing_update_metadata(raw_meta, "[模块更新] gameblur")
        assert raw_meta["id"] == "gameblur", raw_meta
        assert raw_meta["versionCode"] == 18, raw_meta
        assert raw_meta["hotToggle"] is True and raw_meta["hotOff"] == {
            "advanced_material": False, "kpl_theme": False, "desktop_gesture": False,
        }, raw_meta
        assert [item["key"] for item in raw_meta["settings"]] == ["advanced_material", "kpl_theme", "desktop_gesture"]
        assert raw_meta["scope"] == ["com.vivo.gamecube", "com.vivo.sdkplugin", "com.bbk.launcher2"], raw_meta
        assert raw_meta["scopeNames"]["com.vivo.gamecube"] == "游戏魔盒"
        assert raw_meta["minHost"] == 335 and raw_meta["preview"].endswith("gameblur-hero.png")
        pm.validate_meta(raw_meta)
        assert "_idDerived" not in pm.public_meta(raw_meta) and "_apkWithoutModuleJson" not in pm.public_meta(raw_meta)

        # 显式带 module.json 且编号不一致的包仍必须拒绝，不能被标题悄悄改编号。
        explicit = dict(raw_meta, id="other-module", _idDerived=False, _apkWithoutModuleJson=False,
                        version="1.8", versionCode=18)
        explicit["scope"] = ["com.vivo.gamecube", "com.vivo.sdkplugin", "com.bbk.launcher2"]
        pm.apply_existing_update_metadata(explicit, "[模块更新] gameblur")
        assert explicit["id"] == "other-module", explicit
        assert pm.update_target_from_title("[模块更新] gameblur") == "gameblur"

        # 同名版本重复上传不得自动抬版本号。
        duplicate = {
            "id": "local-gamecube-sidebar-tint", "name": "GameBlur", "version": "1.7",
            "versionCode": 17, "entry": pm.LEGACY_XPOSED_ENTRY, "scope": [],
            "_idDerived": True, "_apkWithoutModuleJson": True,
            "summary": "旧简介", "description": "旧说明", "authorLinks": [], "systems": [],
            "devices": [], "scopeVersions": [],
        }
        existing_entry["version"] = "1.7"
        existing_entry["versionCode"] = 18
        pm.apply_existing_update_metadata(duplicate, "[模块更新] gameblur")
        assert duplicate["versionCode"] == 17, duplicate
    finally:
        pm.read_repo_modules = old_read
        pm.load_existing_module_meta = old_load
        pm._EXISTING_MODULE_META_CACHE.clear()
        pm._EXISTING_MODULE_META_CACHE.update(old_cache)

    auto_src = (upload / "auto_publish_module.py").read_text(encoding="utf-8")
    assert "apply_existing_update_metadata" in auto_src
    for path, label in (
        (root / "AGENTS.md", "AGENTS.md"),
        (root / ".github/copilot-instructions.md", ".github/copilot-instructions.md"),
        (root / "README.md", "README.md"),
        (root / "scripts/module-upstream/README.md", "scripts/module-upstream/README.md"),
    ):
        text = path.read_text(encoding="utf-8")
        for needle in ("APK 更新", "_idDerived", "hotOff", "versionCode"):
            assert needle in text, f"{label} 缺少 APK 更新适配规则：{needle}"


def check_upstream_monitor_rules() -> None:
    root = Path(__file__).resolve().parents[2]
    workflow = (root / ".github" / "workflows" / "module-upstream-sync.yml").read_text(encoding="utf-8")
    assert 'cron: "7,37 * * * *"' in workflow, "上游同步必须每 30 分钟扫描"
    upstreams = json.loads((root / "scripts" / "module-upstream" / "upstreams.json").read_text(encoding="utf-8"))
    modules = upstreams.get("modules") if isinstance(upstreams, dict) else None
    assert isinstance(modules, list)
    liquidtab = next((item for item in modules if isinstance(item, dict) and item.get("id") == "liquidtab"), None)
    assert liquidtab and liquidtab.get("repo") == "big-dictator/LiquidTab", "LiquidTab 必须登记到上游监控"
    assert str(liquidtab.get("adapter") or "").endswith("adapters/liquidtab.py")
    sync_src = (root / "scripts" / "module-upstream" / "sync_upstream.py").read_text(encoding="utf-8")
    assert 'entry.get("notifiedTag") != tag' in sync_src, "同一失败版本不能每 30 分钟重复尝试"
    promote_src = (root / "scripts" / "module-upload" / "promote_module.py").read_text(encoding="utf-8")
    assert "bind_upstream.bind_upstream(beta_entry" in promote_src, "转正后必须补登记上游监控"
    edit_src = (root / "scripts" / "module-upload" / "edit_module.py").read_text(encoding="utf-8")
    assert 'bind_upstream.bind_upstream(meta, author) if str(meta.get("upstreamUrl") or "").strip() else {}' in edit_src
    bind_src = (root / "scripts" / "module-upstream" / "bind_upstream.py").read_text(encoding="utf-8")
    assert '"unchanged": True' in bind_src, "已登记且一致时不得重复写 upstreams.json"
    for path in (
        "AGENTS.md",
        ".github/copilot-instructions.md",
        "README.md",
        "scripts/module-upstream/README.md",
        "scripts/module-upstream/FIX_LESSONS.md",
    ):
        text = (root / path).read_text(encoding="utf-8")
        assert "30 分钟" in text and "LiquidTab" in text and "notifiedTag" in text, f"{path} 缺少上游监控规则"


if __name__ == "__main__":
    check_xposed_kotlin()
    check_xposed_replacement_api()
    check_source_module_metadata()
    check_native_kotlin()
    check_java_xposed()
    check_compile_only_stub_excluded()
    check_legacy_xposed_apk()
    check_scope_and_changelog_normalization()
    check_adapter_framework_package()
    check_upload_security_scan()
    check_upload_identity_security()
    check_hot_toggle_rules()
    check_release_signing_rules()
    check_security_hardening()
    check_cloud_hardening_round()
    check_security_fixes_round()
    check_derived_apk_update_metadata()
    check_upstream_monitor_rules()
    print("源码构建器校验通过：源码元数据保留、Kotlin Xposed、Kotlin 原生插件、Java Xposed、编译期桩类排除、作用域与日志规范化、框架包名适配、上传 Root 安全检测、上传身份与附件下载安全、原始开源开发者更新授权、更新校验与已有模块保护、热切换规则回写、索引签名与密钥传递、云端路径/元数据/索引/公告图片/清理安全加固、上游监控绑定与去重")
