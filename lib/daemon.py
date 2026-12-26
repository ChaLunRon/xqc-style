"""xqc-style · 常驻热键守护进程（原生 Win32 RegisterHotKey，不依赖第三方键盘钩子）

热键（系统级，前台任意应用时都生效；仅在 xqc 收到消息时动作，不拦截按键）：
  Ctrl+Alt+X  就地改写当前焦点输入框里的文字
  Ctrl+Alt+Z  撤销最近一次已写回的改写（仅当当前输入框内容与产物一致时）
  Ctrl+Alt+Q  关闭守护进程（热键注销；也可双击 xqc.bat 或 xqc.py stop 关闭）

实现：RegisterHotKey 注册到本线程消息队列 + PeekMessage 泵 + MsgWaitForMultipleObjects
同时等待消息与停止事件（ctl 的命名 Event）。工作交给后台线程（UIA/粘贴可能耗时数百毫秒），
期间不阻塞消息循环。改写/撤销互斥。托盘图标与气泡（lib/tray.py，pystray）为可选增强，
缺失时自动降级为纯热键模式。启动/停止/改写结果都会写状态文件 logs/daemon.state.json，
并弹 Windows 气泡提示；停掉时托盘图标消失。
"""
from __future__ import annotations

import ctypes
import os
import sys
import threading
import time
from ctypes import wintypes

import adapters
import core
import ctl
import xqc_store
import winfocus

try:
    import tray as tray_mod
except Exception:  # pragma: no cover
    tray_mod = None

user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32

MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_NOREPEAT = 0x4000
WM_HOTKEY = 0x0312
WM_QUIT = 0x0012
PM_REMOVE = 0x0001
QS_ALLINPUT = 0x04FF
PM_NOREMOVE = 0x0000
VK_X, VK_Z, VK_Q = ord("X"), ord("Z"), ord("Q")

HOTKEY_ID_REWRITE = 1
HOTKEY_ID_UNDO = 2
HOTKEY_ID_QUIT = 3
_COMBOS = {
    HOTKEY_ID_REWRITE: [(MOD_CONTROL | MOD_ALT | MOD_NOREPEAT, VK_X)],
    HOTKEY_ID_UNDO: [(MOD_CONTROL | MOD_ALT | MOD_NOREPEAT, VK_Z)],
    HOTKEY_ID_QUIT: [(MOD_CONTROL | MOD_ALT | MOD_NOREPEAT, VK_Q)],
}
_ALT_COMBOS = {
    HOTKEY_ID_REWRITE: [(MOD_CONTROL | MOD_ALT | MOD_SHIFT | MOD_NOREPEAT, VK_X)],   # Ctrl+Alt+Shift+X
    HOTKEY_ID_UNDO: [(MOD_CONTROL | MOD_ALT | MOD_SHIFT | MOD_NOREPEAT, VK_Z)],
}

_lock = threading.Lock()
_quit = threading.Event()
_tray = None
_active_combos: dict[int, str] = {}


class _MSG(ctypes.Structure):
    _fields_ = [("hwnd", wintypes.HWND), ("message", wintypes.UINT),
                ("wParam", wintypes.WPARAM), ("lParam", wintypes.LPARAM),
                ("time", wintypes.DWORD), ("pt", wintypes.POINT)]


_msgwait = user32.MsgWaitForMultipleObjects
_msgwait.argtypes = [wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE), wintypes.BOOL, wintypes.DWORD, wintypes.DWORD]
_msgwait.restype = wintypes.DWORD
_peek = user32.PeekMessageW
_peek.argtypes = [ctypes.POINTER(_MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT, wintypes.UINT]
_peek.restype = wintypes.BOOL


def _log(level: str, msg: str) -> None:
    xqc_store.log_event(level, msg)


def _say(text: str = "") -> None:
    """控制台输出：pythonw 无控制台（sys.stdout 为 None）或编码不兼容时静默跳过。"""
    try:
        if sys.stdout is not None:
            print(text, flush=True)
    except Exception:
        pass


def _notify(message: str) -> None:
    """托盘气泡通知（无托盘时静默跳过）。"""
    t = _tray
    if t is not None:
        try:
            t.notify(message)
        except Exception:
            pass


def _summary(res: core.RewriteResult) -> str:
    t = res.target or {}
    return (f"stage={res.stage} ok={res.ok} elapsed={res.elapsed_ms}ms "
            f"app={t.get('process', '?')}/{t.get('controlType', '?')} "
            f"len={len(res.original)}->{len(res.output)} id={res.record_id}")


def _combo_name(mod: int, vk: int) -> str:
    parts = []
    if mod & MOD_CONTROL: parts.append("ctrl")
    if mod & MOD_ALT: parts.append("alt")
    if mod & MOD_SHIFT: parts.append("shift")
    parts.append(chr(vk).lower() if 32 <= vk < 127 else f"0x{vk:02x}")
    return "+".join(parts)


def _register(ids) -> dict[int, str]:
    """注册热键；主组合被占用时试备用组合。返回 {id: 名称}。"""
    registered = {}
    for hid in ids:
        done = False
        for mod, vk in _COMBOS[hid] + _ALT_COMBOS.get(hid, []):
            if user32.RegisterHotKey(None, hid, mod, vk):
                registered[hid] = _combo_name(mod, vk)
                done = True
                break
        if not done:
            _log("ERROR", f"RegisterHotKey failed for id={hid} err={ctypes.get_last_error()}")
    return registered


def _unregister(ids) -> None:
    for hid in ids:
        try:
            user32.UnregisterHotKey(None, hid)
        except Exception:
            pass


def _com_enter() -> None:
    """工作线程首次访问 UI Automation 前初始化 COM（MTA）。"""
    try:
        ctypes.windll.ole32.CoInitializeEx(None, 0x0)
    except Exception:
        pass


def _com_leave() -> None:
    try:
        ctypes.windll.ole32.CoUninitialize()
    except Exception:
        pass


def _wait_modifiers_released(timeout: float = 1.2) -> None:
    """WM_HOTKEY 在按键按下瞬间就到达；若此时用户还按着 Ctrl/Alt 就去发 Ctrl+A / Ctrl+V，
    组合键会变成 Ctrl+Alt+A / Ctrl+Alt+V，粘贴无效。先等修饰键与触发键都松开。"""
    vks = (0x11, 0x12, 0x10, 0x58, 0x5A, 0x51)  # ctrl alt shift x z q
    t0 = time.time()
    while time.time() - t0 < timeout:
        held = False
        for vk in vks:
            try:
                if user32.GetAsyncKeyState(vk) & 0x8000:
                    held = True
                    break
            except Exception:
                pass
        if not held:
            return
        time.sleep(0.015)


def _result_message(res: core.RewriteResult) -> str:
    """把 RewriteResult 变成一句用户看得懂的气泡提示。"""
    if res.ok:
        return f"✓ 已改写成 xQc 风格（{len(res.original)}→{len(res.output)} 字）。按 Ctrl+Alt+Z 可撤销。"
    if res.stage == "read-target":
        return "没动：当前焦点不在输入框里。先点进要改的输入框，再按 Ctrl+Alt+X。"
    if res.stage == "read":
        return "没动：" + (res.message or "输入框里没有可改写的文字。")
    if res.stage == "verify":
        return "写回核对不一致，已把原文放回输入框（未改动）。"
    return "改写失败：" + (res.message or "未知错误")


def do_rewrite(adapter: adapters.Adapter) -> None:
    if not _lock.acquire(blocking=False):
        _log("INFO", "ignored: previous rewrite/undo still running")
        return
    _com_enter()
    try:
        _wait_modifiers_released()
        time.sleep(0.05)
        res = core.rewrite_active_input(adapter, source="hotkey")
        level = "INFO" if res.ok else "WARN"
        _log(level, f"rewrite {_summary(res)} msg={res.message}")
        try:
            ctl.write_state(last_event=f"rewrite {res.stage} ok={res.ok}", last_event_time=time.time())
        except Exception:
            pass
        _notify(_result_message(res))
    except Exception as e:
        _log("ERROR", f"rewrite crashed: {type(e).__name__}: {e}")
        _notify(f"改写出错：{type(e).__name__}: {e}")
    finally:
        _com_leave()
        _lock.release()


def do_undo(adapter: adapters.Adapter) -> None:
    if not _lock.acquire(blocking=False):
        _log("INFO", "ignored undo: busy")
        return
    _com_enter()
    try:
        _wait_modifiers_released()
        rows = [r for r in xqc_store.read_history(200) if r.get("kind") == "rewrite" and r.get("applied")]
        if not rows:
            _log("INFO", "undo: nothing to undo")
            _notify("没有可撤销的改写。")
            return
        last = rows[-1]
        try:
            t = adapter.focus_target()
            cur = adapter.read_draft(t)
        except Exception as e:
            _log("WARN", f"undo skipped: {e}")
            _notify("没撤销：当前焦点不在输入框里，或读不到输入框内容。")
            return
        if not winfocus.texts_equal(cur.text, str(last.get("output", ""))):
            _log("WARN", f"undo skipped: input does not match last output {last.get('id')}")
            _notify("没撤销：输入框当前内容与上次改写产物不一致（你可能又改过它）。")
            return
        ok = adapter.restore(t, str(last.get("original", "")))
        xqc_store.append_record({
            "kind": "undo", "source": "hotkey", "stage": "done" if ok else "restore",
            "original": last.get("output", ""), "output": last.get("original", ""), "applied": ok,
            "created_from": last.get("id"),
            "message": f"撤销 {last.get('id')}：把改写产物换回原文。",
        })
        _log("INFO" if ok else "WARN", f"undo {last.get('id')} ok={ok}")
        try:
            ctl.write_state(last_event=f"undo ok={ok}", last_event_time=time.time())
        except Exception:
            pass
        _notify("✓ 已撤销，恢复成改写前的原文。" if ok else "撤销未确认：恢复失败，请检查输入框。")
    except Exception as e:
        _log("ERROR", f"undo crashed: {type(e).__name__}: {e}")
        _notify(f"撤销出错：{type(e).__name__}: {e}")
    finally:
        _com_leave()
        _lock.release()


COMBOS_LABEL = {"1": "改写", "2": "撤销", "3": "退出"}


def _tray_title(registered: dict[int, str]) -> str:
    rw = registered.get(HOTKEY_ID_REWRITE, "ctrl+alt+x").upper().replace("CTRL", "Ctrl").replace("ALT", "Alt").replace("SHIFT", "Shift")
    un = registered.get(HOTKEY_ID_UNDO, "ctrl+alt+z").upper().replace("CTRL", "Ctrl").replace("ALT", "Alt").replace("SHIFT", "Shift")
    return f"xqc-style 运行中 · {rw} 改写 / {un} 撤销"


def run(use_tray: bool = True) -> int:
    global _tray
    xqc_store.ensure_dirs()

    # 已有实例在运行 → 不再起第二个（xqc.py daemon 直接运行时的兜底）
    try:
        existing = ctl.status()
    except Exception:
        existing = {"running": False}
    if existing.get("running") and existing.get("pid") != os.getpid():
        _log("INFO", f"daemon already running pid={existing.get('pid')}; use it instead of launching another")
        _say(f"守护进程已在运行（pid {existing.get('pid')}），无需重复启动。热键已由它接管。")
        return 0

    ok, mutex_h = ctl.acquire_instance_lock()
    if not ok:
        _say("守护进程启动失败：无法创建实例锁。")
        return 1
    try:
        ctl._pid_file().write_text(str(os.getpid()), encoding="utf-8")
    except Exception:
        pass
    ev = ctl.event_create()
    ctl.event_reset(ev)

    adapter = adapters.Adapter(logger=lambda m: _log("INFO", str(m)))
    _log("INFO", f"daemon starting pid={os.getpid()}")
    ids = (HOTKEY_ID_REWRITE, HOTKEY_ID_UNDO, HOTKEY_ID_QUIT)
    registered = _register(ids)
    if HOTKEY_ID_REWRITE not in registered:
        _log("ERROR", "rewrite hotkey could not be registered; daemon exits")
        _say("改写热键注册失败（Ctrl+Alt+X 与备用组合都被占用）。可关闭占用程序或稍后再试。")
        _unregister(ids)
        ctl.event_close(ev)
        ctl.release_instance_lock(mutex_h)
        ctl.write_state(running=False, pid=None, error="hotkey-register-failed", stopped_at=time.time())
        return 1
    _active_combos.update(registered)
    _log("INFO", "hotkeys registered: " + " | ".join(f"{v}={k}" for k, v in registered.items()))

    combos_json = {str(k): v for k, v in registered.items()}
    ctl.write_pid(os.getpid())
    ctl.write_state(running=True, pid=os.getpid(), started=time.time(), started_iso=xqc_store.now_iso(),
                    combos=combos_json, last_event=None, last_event_time=None)
    title = _tray_title(registered)

    _say("xqc-style 守护进程已启动（运行中）。")
    for hid, label in ((HOTKEY_ID_REWRITE, "改写当前输入框"), (HOTKEY_ID_UNDO, "撤销上一次改写"), (HOTKEY_ID_QUIT, "关闭守护")):
        if hid in registered:
            _say(f"  {registered[hid]:<22} {label}")
    _say(f"日志与状态：{xqc_store.LOGS}")
    if HOTKEY_ID_REWRITE in registered and registered[HOTKEY_ID_REWRITE] != "ctrl+alt+x":
        _say("[注意] Ctrl+Alt+X 被其它程序占用，改写热键已切到备用组合：" + registered[HOTKEY_ID_REWRITE])

    # 托盘（可选）
    if use_tray and tray_mod is not None and tray_mod.available() and "--no-tray" not in sys.argv:
        def t_rewrite():
            do_rewrite(adapter)

        def t_undo():
            do_undo(adapter)

        def t_status():
            st = ctl.status()
            _tray_notify(ctl.format_status(st))

        def t_open():
            try:
                os.startfile(str(xqc_store.RECORDS))
            except Exception:
                pass

        def t_stop():
            _quit.set()

        _tray = tray_mod.Tray({"on_rewrite": t_rewrite, "on_undo": t_undo, "on_status": t_status,
                               "on_open_records": t_open, "on_stop": t_stop,
                               "on_ready": lambda: _notify(f"守护已开启（运行中）。{registered.get(HOTKEY_ID_REWRITE, '').upper().replace('CTRL', 'Ctrl').replace('ALT', 'Alt')} 就地改写；再次双击 xqc.bat 可关闭。")},
                              logger=lambda m: _log("WARN", m))
        if _tray.start(title=title, status_text=f"● 运行中 (pid {os.getpid()})"):
            _log("INFO", "tray icon started")
            _tray.update(active=True, title=title, status_text=f"● 运行中 (pid {os.getpid()})")
        else:
            _tray = None
    else:
        _tray = None

    msg = _MSG()
    handle_arr = (wintypes.HANDLE * 1)(ev)
    threads: list[threading.Thread] = []

    def worker(fn, *a):
        th = threading.Thread(target=fn, args=a, daemon=True)
        threads.append(th)
        th.start()

    try:
        while not _quit.is_set():
            while _peek(ctypes.byref(msg), None, 0, 0, PM_REMOVE):
                if msg.message == WM_HOTKEY:
                    hid = int(msg.wParam)
                    if hid == HOTKEY_ID_REWRITE:
                        worker(do_rewrite, adapter)
                    elif hid == HOTKEY_ID_UNDO:
                        worker(do_undo, adapter)
                    elif hid == HOTKEY_ID_QUIT:
                        _quit.set()
                elif msg.message == WM_QUIT:
                    _quit.set()
            if _quit.is_set():
                break
            r = _msgwait(1, handle_arr, False, 100, QS_ALLINPUT)
            if r == 0:          # 停止事件
                _quit.set()
                break
    except KeyboardInterrupt:
        _quit.set()
    finally:
        _quit.set()
        _unregister(ids)
        _log("INFO", "daemon stopped")
        for th in threads:
            th.join(timeout=3.0)
        ctl.write_state(running=False, pid=None, stopped_at=time.time(), stopped_iso=xqc_store.now_iso())
        try:
            ctl._pid_file().unlink(missing_ok=True)
        except Exception:
            pass
        ctl.event_close(ev)
        ctl.release_instance_lock(mutex_h)
        _say("xqc-style 守护进程已停止（已关闭，热键已注销）。")
        if _tray is not None:
            _tray.update(active=False, title="xqc-style 已停止", status_text="○ 已停止")
            _tray.notify("守护已关闭（已停止）。热键 Ctrl+Alt+X 现在不起作用；双击 xqc.bat 可重新开启。")
            time.sleep(1.2)
            _tray.stop()
            _tray = None
    return 0


def _tray_notify(message: str) -> None:
    _notify(message)
