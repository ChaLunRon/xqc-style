"""xqc-style · Windows 输入框定位与读取层（UI Automation）

实测结论（2026-12，Tabbit / Chromium 158，DeepSeek Harness Electron）：
  * GetFocusedControl() 在 Chromium 里常只返回一个没有焦点的 Pane；
    真正带键盘焦点的节点（HasKeyboardFocus=True）要从顶层窗口的 UIA 子树里找。
  * 焦点节点不一定叫 EditControl：
      - <textarea> / <input>              → EditControl，ValuePattern + TextPattern
      - contenteditable（聊天/AI 输入区） → GroupControl/TextControl/Pane，只有
        TextPattern（必须用 GetPattern(PatternId.TextPattern) 取，uiautomation 的
        GetTextPattern() 便捷方法只在 Edit/Document 类上才有）。
      - 整页文档 DocumentControl 也有 TextPattern，但 ValuePattern 只读、范围覆盖全页，
        一律不当输入框。
  * 只要当前焦点节点支持“可读写的 TextPattern 或非只读 ValuePattern”，且不是整页
    文档，就可以当输入框。写入是否生效由 adapters 层负责并回读校验。
"""
from __future__ import annotations

import time
from dataclasses import dataclass

import uiautomation as auto
import win32gui

_CT = auto.ControlType
_PID = auto.PatternId
_MAX_NODES = 7000
_SEARCH_TIMEOUT = 1.5


class InputError(RuntimeError):
    """焦点不在可编辑输入框，或输入框拒绝写入。"""


@dataclass
class Target:
    control: object
    kind: str = "edit"          # 'edit' | 'rich'
    class_name: str = ""
    framework: str = ""
    local_type: str = ""
    process_id: int = 0
    name: str = ""
    read_only: bool = False
    rect: tuple = (0, 0, 0, 0)
    hwnd: int = 0
    has_value: bool = False
    has_text: bool = False
    is_document: bool = False
    extra: dict | None = None

    def describe(self) -> dict:
        try:
            import psutil
            proc = psutil.Process(self.process_id).name()
        except Exception:
            proc = ""
        return {
            "processId": self.process_id, "process": proc, "name": self.name,
            "class": self.class_name, "framework": self.framework,
            "controlType": self.local_type or self.kind, "readOnly": self.read_only,
            "rect": list(self.rect), "hwnd": self.hwnd,
            "valuePattern": self.has_value, "textPattern": self.has_text,
        }


# ---------------------------------------------------------------- 文本工具
def norm_text(s: str | None) -> str:
    if not s:
        return ""
    s = (s.replace("\r\n", "\n").replace("\r", "\n")
          .replace("\u2028", "\n").replace("\u2029", "\n"))
    return s.replace("\x00", "")


def texts_equal(a: str | None, b: str | None) -> bool:
    """草稿比较：统一换行、去掉末尾哨兵/零宽、首尾空白。"""
    x = norm_text(a).replace("\ufeff", "").replace("\u200b", "")
    y = norm_text(b).replace("\ufeff", "").replace("\u200b", "")
    return x.strip() == y.strip()


def _get_pattern(ctrl, name: str):
    try:
        return ctrl.GetPattern(getattr(_PID, name))
    except Exception:
        return None


def _pattern_text(ctrl, tp) -> str | None:
    try:
        return tp.DocumentRange.GetText(-1)
    except Exception:
        return None


def read_text_of(ctrl) -> str | None:
    """读控件当前文字（只读）。顺序：可写 ValuePattern → TextPattern。"""
    vp = _get_pattern(ctrl, "ValuePattern")
    if vp is not None:
        try:
            if not vp.IsReadOnly:
                return vp.Value
        except Exception:
            pass
    tp = _get_pattern(ctrl, "TextPattern")
    if tp is not None:
        return _pattern_text(ctrl, tp)
    if vp is not None:
        try:
            return vp.Value
        except Exception:
            pass
    try:
        lg = ctrl.GetLegacyIAccessiblePattern()
        if lg is not None:
            return lg.Value
    except Exception:
        pass
    return None


def is_read_only(ctrl) -> bool:
    ro = False
    vp = _get_pattern(ctrl, "ValuePattern")
    if vp is not None:
        try:
            ro = bool(vp.IsReadOnly)
        except Exception:
            pass
    tp = _get_pattern(ctrl, "TextPattern")
    if tp is not None:
        try:
            val = tp.DocumentRange.GetAttributeValue(auto.TextAttributeId.IsReadOnlyAttribute)
            if val not in (None, 0) and val is not False:
                ro = True
        except Exception:
            pass
    return ro


def _set_timeouts(seconds: float = _SEARCH_TIMEOUT) -> None:
    try:
        auto.SetGlobalSearchTimeout(seconds)
    except Exception:
        pass


# ---------------------------------------------------------------- 定位
class _FocusWalker:
    def __init__(self):
        self.visited = 0

    def collect(self, root) -> list:
        out = []
        self._walk(root, out, 0)
        return out

    def _walk(self, node, out, depth):
        if depth > 16 or self.visited >= _MAX_NODES:
            return
        try:
            kids = node.GetChildren()
        except Exception:
            return
        for k in kids:
            self.visited += 1
            try:
                hf = bool(k.HasKeyboardFocus)
            except Exception:
                hf = False
            if hf:
                out.append((depth, k))
            # 带焦点的叶子编辑控件无需再下钻；其他容器继续
            if hf:
                try:
                    if k.GetChildren() == [] or len(k.GetChildren()) == 0:
                        continue
                except Exception:
                    pass
            self._walk(k, out, depth + 1)


def _top_of(ctrl) -> int:
    try:
        top = ctrl.GetTopLevelControl()
        if top is not None:
            h = int(top.NativeWindowHandle or 0)
            if h:
                return h
    except Exception:
        pass
    try:
        h = int(ctrl.NativeWindowHandle or 0)
        if h:
            return int(win32gui.GetAncestor(h, 2) or h)  # GA_ROOT=2
    except Exception:
        pass
    return 0


def _wrap(ctrl, is_document: bool, has_value: bool, has_text: bool) -> Target:
    rect = (0, 0, 0, 0)
    try:
        r = ctrl.BoundingRectangle
        rect = (r.left, r.top, r.right, r.bottom)
    except Exception:
        pass
    return Target(
        control=ctrl,
        kind="edit" if ctrl.ControlType in (_CT.EditControl, _CT.ComboBoxControl) else "rich",
        class_name=ctrl.ClassName or "",
        framework=ctrl.FrameworkId or "",
        local_type=ctrl.LocalizedControlType or ctrl.ControlTypeName or "",
        process_id=int(ctrl.ProcessId or 0),
        name=ctrl.Name or "",
        read_only=is_read_only(ctrl),
        rect=rect,
        hwnd=_top_of(ctrl),
        has_value=has_value, has_text=has_text, is_document=is_document,
    )


def _is_candidate(node, depth: int, doc_depth: int | None) -> Target | None:
    """带焦点节点是否为输入框？返回 Target 或 None。"""
    try:
        if node.IsPassword:
            return None
    except Exception:
        pass
    vp = _get_pattern(node, "ValuePattern")
    tp = _get_pattern(node, "TextPattern")
    has_value = vp is not None
    has_text = tp is not None
    if not (has_value or has_text):
        return None
    try:
        if not node.IsEnabled:
            return None
    except Exception:
        pass
    ct = node.ControlType
    is_doc = (ct == _CT.DocumentControl)
    if is_really_main_document(node, is_doc, has_value, has_text, vp):
        return None
    try:
        if node.IsOffscreen:
            return None
    except Exception:
        pass
    # 只读空壳（如按钮、静态文本）排除
    if is_read_only(node) and not has_text:
        return None
    t = _wrap(node, is_doc, has_value, has_text)
    if t.read_only and not has_text:
        return None
    return t


def is_really_main_document(node, is_doc, has_value, has_text, vp) -> bool:
    """整页/整窗口文档（非输入区）：DocumentControl 且 ValuePattern 只读（值为 URL），
    或 Document 的文本包含整页 UI 文本。Editor 的 CodeMirror/Avalon 文档一般 ValuePattern 可写。"""
    if not is_doc:
        # 有些 Chromium 把可编辑区域整体挂成 GroupControl，需要 TextPattern
        return False
    if has_value and vp is not None:
        try:
            if vp.IsReadOnly:
                return True
        except Exception:
            pass
    return False


def focused_input() -> Target:
    """定位当前键盘焦点所在的输入框；不在输入框上抛 InputError。"""
    _set_timeouts()
    focused = auto.GetFocusedControl()
    if focused is None:
        raise InputError("当前没有可用的焦点控件（桌面锁屏或切换中？）。")

    # 1) 焦点本身就是可编辑控件（原生 Edit、WinUI/UWP 等）
    try:
        ct = focused.ControlType
        if ct in (_CT.EditControl, _CT.DocumentControl):
            if focused.IsPassword:
                raise InputError("焦点在密码框上，不对密码框做改写。")
            t = _is_candidate(focused, 0, None)
            if t is not None:
                return t
    except InputError:
        raise
    except Exception:
        pass

    # 2) 遍历顶层窗口的 UIA 树，找 HasKeyboardFocus=True 的节点
    try:
        fg = int(win32gui.GetForegroundWindow() or 0)
    except Exception:
        fg = 0
    fg_chromium = False
    try:
        if fg and win32gui.GetClassName(fg).lower() == "chrome_widgetwin_1":
            fg_chromium = True
    except Exception:
        pass

    tops = []
    seen = set()

    def add_top(ctrl):
        if ctrl is None:
            return
        try:
            h = int(ctrl.NativeWindowHandle or 0)
            if h and h not in seen:
                seen.add(h)
                tops.append((h, ctrl))
        except Exception:
            pass

    if fg_chromium:
        # Chromium 系的窗口 UIA 树很浅，UIA 查询本身不切前台，直接遍历系统前台窗口
        try:
            add_top(auto.ControlFromHandle(fg))
        except Exception:
            pass
    else:
        hit = False
        if fg:
            try:
                cand = auto.ControlFromHandle(fg)
                if cand is not None:
                    w = _FocusWalker()
                    nodes = w.collect(cand)
                    t = _pick_from_focused_nodes(nodes)
                    if t is not None:
                        add_top(cand)
                        hit = True
            except Exception:
                pass
        if not hit:
            try:
                top = focused.GetTopLevelControl()
                add_top(top)
            except Exception:
                pass
            if fg:
                try:
                    add_top(auto.ControlFromHandle(fg))
                except Exception:
                    pass
    if not tops:
        try:
            add_top(auto.ControlFromHandle(fg) if fg else focused.GetTopLevelControl())
        except Exception:
            pass

    for h, top in tops:
        try:
            w = _FocusWalker()
            nodes = w.collect(top)
        except Exception:
            nodes = []
        t = _pick_from_focused_nodes(nodes)
        if t is not None:
            return t

    raise InputError(
        f"当前焦点不在可编辑输入框上（焦点：{focused.ControlTypeName}"
        f"{'「' + focused.Name + '」' if focused.Name else ''}）。请先点一下要改写的输入框，把光标放进去再触发。"
    )


def _pick_from_focused_nodes(nodes) -> Target | None:
    """从 HasKeyboardFocus 节点里挑输入框。多候选时优先非地址栏、非只读。"""
    cands = []
    for depth, node in nodes:
        try:
            t = _is_candidate(node, depth, None)
        except Exception:
            t = None
        if t is not None:
            # 若焦点落在输入框内部的文本子节点，而父级才是可写控件，交给父级
            cands.append((depth, node, t))
    if not cands:
        return None
    # 优先：非地址栏 Omnibox、可写、深度更大（更具体的输入区域）
    def score(item):
        depth, node, t = item
        s = 0
        if "Omnibox" in (t.class_name or ""):
            s -= 50
        if not t.read_only:
            s += 10
        if t.has_value:
            s += 3
        if t.kind == "edit":
            s += 2
        s += depth
        return s
    cands.sort(key=score, reverse=True)
    return cands[0][2]


def resolve_under(t: Target) -> Target | None:
    """沿父链找同一个输入框的可写祖先（某些应用中编辑区是内部文本框）。"""
    node = t.control
    for _ in range(4):
        try:
            node = node.GetParentControl()
        except Exception:
            break
        if node is None:
            break
        try:
            tp = _get_pattern(node, "TextPattern")
            vp = _get_pattern(node, "ValuePattern")
            if tp is None and vp is None:
                continue
            if vp is not None:
                try:
                    if vp.IsReadOnly:
                        continue
                except Exception:
                    pass
            if is_read_only(node):
                continue
            return _wrap(node, node.ControlType == _CT.DocumentControl, vp is not None, tp is not None)
        except Exception:
            continue
    return None


# ---------------------------------------------------------------- 值读写（原生 Edit 用）
def _wait(check, tries=8, delay=0.03) -> bool:
    for _ in range(tries):
        if check():
            return True
        time.sleep(delay)
    return check()


def set_value(t: Target, text: str) -> bool:
    """ValuePattern.SetValue 写入并回读校验（仅对非 Chromium 的原生 Edit 使用）。"""
    vp = _get_pattern(t.control, "ValuePattern")
    if vp is None or t.read_only:
        return False
    try:
        if vp.IsReadOnly:
            return False
        vp.SetValue(text)
    except Exception:
        return False
    return _wait(lambda: texts_equal(_value_of(t.control), text), tries=10, delay=0.04)


def _value_of(ctrl) -> str | None:
    vp = _get_pattern(ctrl, "ValuePattern")
    if vp is not None:
        try:
            return vp.Value
        except Exception:
            pass
    return None


def get_draft(t: Target) -> str | None:
    if t.read_only:
        return None
    return read_text_of(t.control)
