"""xqc-style · 系统托盘图标与气泡提示（pystray，可选增强）

托盘图标是「开着还是关着」最直观的提示：
  * 图标：圆底 + ⚡（绿色底 = 守护进程运行中；灰色底 = 已停止）。
    tooltip 写清状态与热键，例如 “xqc-style：运行中 · Ctrl+Alt+X 改写 / Ctrl+Alt+Z 撤销”。
  * 悬停/右键：菜单第一行显示“● 运行中 (pid 1234)  Ctrl+Alt+X 改写”或“○ 已停止”；
    菜单提供「改写当前输入框」「撤销上一次」「打开记录文件夹」「查看状态」「退出守护进程」。
  * 气泡通知：每次启动/停止、每次改写成功或失败，都弹一个 Windows 通知气泡。
    失败时气泡文案告诉用户原因摘要（如“焦点不在输入框”/“写回校验失败，已恢复原文”）。

本模块完全可选：pystray 没装或初始化失败时，daemon 仍以纯热键模式工作（无托盘），
只写日志与状态文件；不会因托盘问题影响改写。
"""
from __future__ import annotations

import os
import threading
import time

try:
    from PIL import Image, ImageDraw
    import pystray
    _HAS_TRAY = True
except Exception:                        # pragma: no cover - 依赖缺失时静默降级
    _HAS_TRAY = False


def available() -> bool:
    return _HAS_TRAY


def make_icon_image(active: bool, size: int = 64):
    """生成托盘图标：激活=绿色圆底 + 黄色闪电；停止=灰色圆底 + 浅灰闪电。"""
    bg = (34, 197, 94, 255) if active else (148, 163, 184, 235)
    bolt = (255, 214, 10, 255) if active else (241, 245, 249, 255)
    outline = (22, 101, 52, 255) if active else (100, 116, 139, 255)
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    m = max(1, size // 16)
    d.ellipse([m, m, size - m - 1, size - m - 1], fill=bg, outline=outline, width=max(2, size // 24))
    # 闪电（归一化坐标 0..1 → 像素）
    s = size
    pts = [(0.60, 0.14), (0.27, 0.55), (0.47, 0.55), (0.40, 0.86), (0.74, 0.42), (0.53, 0.42)]
    d.polygon([(x * s, y * s) for x, y in pts], fill=bolt)
    return img


class Tray:
    """托盘图标控制器。所有方法线程安全、失败不抛（只记录）。"""

    def __init__(self, callbacks: dict, logger=None):
        """callbacks: on_rewrite, on_undo, on_status, on_open_records, on_stop。"""
        self.cb = callbacks
        self.log = logger or (lambda *a, **k: None)
        self.icon = None
        self._status_text = "○ 已停止"
        self._title = "xqc-style"
        self._active = None
        self._ready = threading.Event()
        self._pending_title = None

    # ------------------------------------------------------------ 生命周期
    def _on_setup(self, icon):
        """pystray 在图标窗口就绪后调用（另起线程）。传入自定义 setup 时必须自己 visible=True。"""
        try:
            icon.visible = True
        except Exception as e:
            self.log(f"tray visible failed: {type(e).__name__}: {e}")
        try:
            if self._pending_title:
                icon.title = self._pending_title
            icon.update_menu()
        except Exception:
            pass
        self._ready.set()
        cb = self.cb.get("on_ready")
        if cb:
            try:
                cb()
            except Exception as e:
                self.log(f"tray on_ready error: {type(e).__name__}: {e}")

    def start(self, title: str = "xqc-style：运行中", status_text: str = "● 运行中") -> bool:
        if not _HAS_TRAY:
            return False
        try:
            self._title = title
            self._pending_title = title
            self._status_text = status_text
            self.icon = pystray.Icon("xqc-style", make_icon_image(True),
                                     title, menu=self._build_menu())
            th = threading.Thread(target=self._run, name="xqc-tray", daemon=True)
            th.start()
            self._thread = th
            return True
        except Exception as e:
            self.log(f"tray start failed: {type(e).__name__}: {e}")
            return False

    def wait_ready(self, timeout: float = 3.0) -> bool:
        return self._ready.wait(timeout)

    def _run(self):
        try:
            self.icon.run(setup=self._on_setup)
        except Exception as e:
            self.log(f"tray loop error: {type(e).__name__}: {e}")

    def stop(self) -> None:
        try:
            if self.icon is not None:
                self.icon.stop()
        except Exception:
            pass
        self.icon = None

    # ------------------------------------------------------------ 菜单
    def _build_menu(self):
        def status_item(_icon, _item):
            self.cb.get("on_status", lambda: None)()
        def rewrite_item(_icon, _item):
            threading.Thread(target=self.cb.get("on_rewrite", lambda: None), daemon=True).start()
        def undo_item(_icon, _item):
            threading.Thread(target=self.cb.get("on_undo", lambda: None), daemon=True).start()
        def open_item(_icon, _item):
            self.cb.get("on_open_records", lambda: None)()
        def exit_item(_icon, _item):
            self.cb.get("on_stop", lambda: None)()
        status_line = pystray.MenuItem(lambda item: self._status_line(), status_item, default=False)
        return pystray.Menu(
            status_line,
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("改写当前输入框（Ctrl+Alt+X）", rewrite_item),
            pystray.MenuItem("撤销上一次改写（Ctrl+Alt+Z）", undo_item),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("查看状态", status_item),
            pystray.MenuItem("打开产物文件夹", open_item),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("关闭守护（退出热键）", exit_item),
        )

    # ------------------------------------------------------------ 更新
    def update(self, active: bool, title: str | None = None, status_text: str | None = None) -> None:
        if self.icon is None:
            return
        try:
            if status_text is not None:
                self._status_text = status_text
            if title is not None:
                self._title = title
                self._pending_title = title
                self.icon.title = title
            if self._active != active:
                self.icon.icon = make_icon_image(active)
                self._active = active
            try:
                self.icon.update_menu()
            except Exception:
                pass
        except Exception as e:
            self.log(f"tray update failed: {type(e).__name__}: {e}")

    def _status_line(self) -> str:
        return self._status_text

    def notify(self, message: str, title: str = "xqc-style") -> None:
        if self.icon is None:
            return
        try:
            self.icon.notify(message, title)
        except Exception:
            pass
