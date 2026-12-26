"""xqc-style · 统一输入框适配层

职责：找焦点输入框 → 读草稿 → 写回改写 → 回读校验 → 失败时恢复原文。

策略（按目标类型）：
  * Chromium / Electron / WebView（FrameworkId=Chrome，或类名/进程名命中）：
    不管它暴露的是 <textarea>/<input>（EditControl）还是 contenteditable
    （TextPattern-only 的 GroupControl/Pane），统一用真实粘贴（Ctrl+A → Ctrl+V）。
    原因：UIA 的 ValuePattern.SetValue 在受控输入框里只改 DOM 属性、不触发 input
    事件，React/Vue 表单状态不更新，发出去还是旧文字。
  * 原生 Win32 Edit / RichEdit（记事本、WinUI、经典对话框等）：
    先试 ValuePattern.SetValue 并回读；不行再用粘贴。
  * UWP / 其他 UIA 可读可写的非 Chromium 文档：同上。

回读：
  * 有 ValuePattern 或 TextPattern 的控件直接读出当前文字比较；
  * contenteditable 的 TextPattern 也能读（实测 Chromium 158 的 GroupControl 带
    TextPattern，必须用 GetPattern(PatternId.TextPattern) 取）。
"""
from __future__ import annotations

import time
from dataclasses import dataclass

import inject
import winfocus
from winfocus import InputError, Target

_PASTE_SETTLE = 0.16
_VERIFY_TRIES = 10
_VERIFY_DELAY = 0.04

_CHROMIUM_HINTS = (
    "chrome", "msedge", "brave", "firefox", "tabbit", "wechat", "weixin", "wechatappex",
    "qq", "discord", "slack", "telegram", "feishu", "lark", "dingtalk", "teams",
    "code", "cursor", "windsurf", "trae", "antigravity", "kiro", "obsidian", "typora",
    "notion", "electron", "webview", "deepseek", "dsh",
)


@dataclass
class Draft:
    target: Target
    text: str
    via: str                    # 'value' | 'text' | 'clipboard-copy'
    raw: str | None = None      # UIA 原始返回（用于对比）

    @property
    def usable(self) -> bool:
        return self.text.strip() != ""


class Adapter:
    def __init__(self, logger=None):
        self.log = logger or (lambda *a, **k: None)

    # ------------------------------------------------------------ 分类
    def focus_target(self) -> Target:
        return winfocus.focused_input()

    def is_chromium_like(self, t: Target) -> bool:
        fw = (t.framework or "").lower()
        if fw in ("chrome", "gecko"):
            return True
        if fw == "win32" or fw == "winui" or fw == "xaml":
            return False
        try:
            import psutil
            name = (psutil.Process(t.process_id).name() or "").lower()
        except Exception:
            name = ""
        base = name[:-4] if name.endswith(".exe") else name
        return any(h in base for h in _CHROMIUM_HINTS)

    # ------------------------------------------------------------ 读取
    def read_draft(self, t: Target) -> Draft:
        if t.read_only and not t.has_text:
            raise InputError("当前输入框是只读的，不往里写。")
        raw = winfocus.read_text_of(t.control)
        via = "value" if t.has_value else ("text" if t.has_text else "other")
        if raw is not None and (raw.strip() != "" or not self.is_chromium_like(t)):
            return Draft(t, raw, via, raw)
        if raw is not None and raw.strip() != "":
            return Draft(t, raw, via, raw)
        # 浏览器输入框 UIA 读出来是空：用可靠的办法确认——剪贴板复制法
        copied = self._copy_all(t)
        if copied is not None:
            return Draft(t, copied, "clipboard-copy", raw)
        return Draft(t, raw or "", via, raw)

    def _copy_all(self, t: Target) -> str | None:
        """Ctrl+A → Ctrl+C 取草稿全文；先放哨兵区分“复制失败”与“空框”；最后恢复剪贴板。"""
        if not self._foreground_ok(t):
            return None
        backup = inject.ClipboardBackup().save()
        sentinel = "\u2063xqc-probe-%d\u2063" % int(time.time() * 1000)
        try:
            if not inject.set_clipboard_text(sentinel):
                return None
            if not inject.send_ctrl(inject.VK_A):
                return None
            time.sleep(0.05)
            if not inject.send_ctrl(inject.VK_C):
                return None
            got = sentinel
            for _ in range(12):
                time.sleep(0.035)
                cur = inject.get_clipboard_text()
                if cur != sentinel:
                    got = cur
                    break
            if got == sentinel or got is None:
                return None
            # Chromium 复制整页文档时可能带尾部哨兵/换行，交给 texts_equal 归一化
            return got
        finally:
            time.sleep(0.02)
            backup.restore()

    def _foreground_ok(self, t: Target) -> bool:
        fg = inject.foreground_hwnd()
        return (not t.hwnd) or fg == t.hwnd

    # ------------------------------------------------------------ 写入
    def write(self, t: Target, text: str) -> bool:
        """把 text 写进 t；成功（回读一致）返回 True。失败不改回原文——由调用方用 restore。"""
        if t.read_only:
            self.log("输入框只读，跳过写入。")
            return False
        if not self._foreground_ok(t):
            self.log("目标窗口已不在前台，放弃写入。")
            return False
        if not self.is_chromium_like(t) and t.has_value and not t.read_only:
            if winfocus.set_value(t, text):
                return True
        return self._paste_replace(t, text)

    def _paste_replace(self, t: Target, text: str) -> bool:
        if not self._foreground_ok(t):
            return False
        inject.paste_text(text, t.hwnd, select_all_first=True, settle=_PASTE_SETTLE)
        return self._wait_readback(t, text)

    def _wait_readback(self, t: Target, expected: str) -> bool:
        for _ in range(_VERIFY_TRIES):
            time.sleep(_VERIFY_DELAY)
            if not self._foreground_ok(t):
                return False
            cur = winfocus.read_text_of(t.control)
            if cur is not None and winfocus.texts_equal(cur, expected):
                return True
        return False

    # ------------------------------------------------------------ 恢复
    def restore(self, t: Target, original: str) -> bool:
        if t.read_only or not self._foreground_ok(t):
            return False
        if not self.is_chromium_like(t) and t.has_value and not t.read_only:
            if winfocus.set_value(t, original):
                return True
        inject.paste_text(original, t.hwnd, select_all_first=True, settle=_PASTE_SETTLE)
        return self._wait_readback(t, original)

    def snapshot(self, t: Target) -> dict:
        """调试/日志用：目标概况 + 实际读到的草稿。"""
        d = self.read_draft(t)
        return {"target": t.describe(), "draft": d.text, "via": d.via,
                "readOnly": t.read_only, "usable": d.usable}
