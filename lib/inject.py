"""xqc-style · 真实输入注入层（Windows SendInput + 剪贴板）

为什么需要它：UIA 的 ValuePattern.SetValue 在 Chromium 的 textarea 上只改了 DOM
属性，不触发 input 事件——React/Vue 受控输入框（网页 AI、QQ NT、微信 NT 的输入区）
的框架状态不会更新，发出去还是旧文字。要像真人一样让任何输入框都认账，只有两条路：
  * 真实键盘事件（SendInput / 粘贴）；
  * 或走各应用自己的接口（做不到通用）。

本模块提供：
  - 剪贴板备份/恢复（CF_UNICODETEXT、CF_HTML 等，优先保存文本类格式，其余尽力）；
  - 用 SendInput 发送 Ctrl+A（全选当前输入框）与 Ctrl+V（粘贴）；
  - 前台窗口安全校验：只有目标窗口当前确实在前台才注入，避免把内容贴到别的窗口；
  - 写入后由调用方回读校验，失败可再恢复。
"""
from __future__ import annotations

import ctypes
import time
from ctypes import wintypes

import win32api
import win32clipboard
import win32con
import win32gui

user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32

INPUT_KEYBOARD = 1
KEYEVENTF_KEYUP = 0x0002
VK_CONTROL = 0x11
VK_A = 0x41
VK_V = 0x56
VK_C = 0x43
VK_X = 0x58

# 发送给 SendInput 的结构
ULONG_PTR = ctypes.c_size_t


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD),
                ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD),
                ("dwExtraInfo", ULONG_PTR)]


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG),
                ("mouseData", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]


class INPUT(ctypes.Structure):
    # SendInput 要求 cbSize == sizeof(INPUT)，而 INPUT 的联合体大小由最大的成员
    # MOUSEINPUT 决定（x64：24+8=32 字节 → 整个结构 40 字节）。只放 KEYBDINPUT
    # 会让 sizeof 变成 32，SendInput 直接返回 0（ERROR_INVALID_PARAMETER）。
    class _U(ctypes.Union):
        _fields_ = [("ki", KEYBDINPUT), ("mi", MOUSEINPUT)]
    _anonymous_ = ("u",)
    _fields_ = [("type", wintypes.DWORD), ("u", _U)]


def _key_event(vk: int, up: bool = False):
    inp = INPUT(type=INPUT_KEYBOARD)
    inp.ki = KEYBDINPUT(wVk=vk, wScan=0, dwFlags=KEYEVENTF_KEYUP if up else 0, time=0, dwExtraInfo=0)
    return inp


def _send(inputs) -> int:
    n = len(inputs)
    arr = (INPUT * n)(*inputs)
    user32.SendInput.restype = wintypes.UINT
    user32.SendInput.argtypes = (wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int)
    return int(user32.SendInput(n, arr, ctypes.sizeof(INPUT)))


def send_ctrl(vk: int) -> bool:
    """发送 Ctrl+<vk>。返回是否全部事件被系统接受。"""
    seq = [_key_event(VK_CONTROL), _key_event(vk), _key_event(vk, True), _key_event(VK_CONTROL, True)]
    ok = _send(seq) == len(seq)
    return ok


def send_key(vk: int) -> bool:
    seq = [_key_event(vk), _key_event(vk, True)]
    return _send(seq) == 2


def send_text_unicode(text: str) -> int:
    """逐字符用 KEYEVENTF_UNICODE 发送（不依赖剪贴板；慢但可靠，表情/生僻字走代理项）。"""
    sent = 0
    data = text.encode("utf-16-le")
    for i in range(0, len(data), 2):
        unit = int.from_bytes(data[i:i + 2], "little")
        down = INPUT(type=INPUT_KEYBOARD)
        down.ki = KEYBDINPUT(wVk=0, wScan=unit, dwFlags=0x0004, time=0, dwExtraInfo=0)  # KEYEVENTF_UNICODE
        up = INPUT(type=INPUT_KEYBOARD)
        up.ki = KEYBDINPUT(wVk=0, wScan=unit, dwFlags=0x0004 | 0x0002, time=0, dwExtraInfo=0)
        sent += _send([down, up])
    return sent


# ---------------------------------------------------------------- 剪贴板
_TEXT_FORMATS = [win32con.CF_UNICODETEXT]
_HTML_FMT = win32clipboard.RegisterClipboardFormat("HTML Format")
_RTF_FMT = win32clipboard.RegisterClipboardFormat("Rich Text Format")


class ClipboardBackup:
    """保存剪贴板里的文本类格式，之后恢复。

    只备份文本类格式（Unicode/HTML/RTF），不碰位图等大对象；恢复时先清空再按序写回。
    剪贴板被别的程序占用时 OpenClipboard 会抛异常，调用方重试或放弃恢复。
    """

    def __init__(self):
        self.saved: dict[int, object] = {}
        self.available = False

    def _open(self, tries: int = 8, delay: float = 0.03) -> bool:
        for _ in range(tries):
            try:
                win32clipboard.OpenClipboard(None)
                return True
            except Exception:
                time.sleep(delay)
        return False

    def save(self) -> "ClipboardBackup":
        if not self._open():
            return self
        try:
            fmt = 0
            while True:
                fmt = win32clipboard.EnumClipboardFormats(fmt)
                if not fmt:
                    break
                if fmt in _TEXT_FORMATS or fmt in (_HTML_FMT, _RTF_FMT, win32con.CF_TEXT, win32con.CF_OEMTEXT):
                    try:
                        data = win32clipboard.GetClipboardData(fmt)
                        self.saved[fmt] = data
                    except Exception:
                        pass
            self.available = True
        finally:
            win32clipboard.CloseClipboard()
        return self

    def restore(self) -> bool:
        if not self.available:
            return False
        if not self._open():
            return False
        try:
            win32clipboard.EmptyClipboard()
            for fmt, data in self.saved.items():
                try:
                    win32clipboard.SetClipboardData(fmt, data)
                except Exception:
                    pass
            return True
        finally:
            win32clipboard.CloseClipboard()


def set_clipboard_text(text: str, tries: int = 10, delay: float = 0.03) -> bool:
    for _ in range(tries):
        try:
            win32clipboard.OpenClipboard(None)
            try:
                win32clipboard.EmptyClipboard()
                win32clipboard.SetClipboardData(win32con.CF_UNICODETEXT, text)
            finally:
                win32clipboard.CloseClipboard()
            return True
        except Exception:
            time.sleep(delay)
    return False


def get_clipboard_text(tries: int = 8, delay: float = 0.03) -> str | None:
    for _ in range(tries):
        try:
            win32clipboard.OpenClipboard(None)
            try:
                if win32clipboard.IsClipboardFormatAvailable(win32con.CF_UNICODETEXT):
                    return win32clipboard.GetClipboardData(win32con.CF_UNICODETEXT)
                return None
            finally:
                win32clipboard.CloseClipboard()
        except Exception:
            time.sleep(delay)
    return None


def foreground_hwnd() -> int:
    return int(win32gui.GetForegroundWindow() or 0)


def paste_text(text: str, hwnd: int, select_all_first: bool = True, settle: float = 0.12) -> bool:
    """把 text 粘贴进当前输入框：备份剪贴板 → 放入 text → 可选 Ctrl+A → Ctrl+V → 等待 → 恢复剪贴板。

    安全：若 hwnd 非 0 且当前前台窗口不是它，拒绝注入并返回 False（防止贴错窗口）。
    返回仅表示输入事件已发出；最终是否生效由调用方回读校验。
    """
    if hwnd and foreground_hwnd() != hwnd:
        return False
    backup = ClipboardBackup().save()
    if not set_clipboard_text(text):
        backup.restore()
        return False
    try:
        ok = True
        if select_all_first:
            send_ctrl(VK_A)
            time.sleep(0.06)
        send_ctrl(VK_V)
        time.sleep(settle)
        return ok
    finally:
        time.sleep(0.03)
        backup.restore()
