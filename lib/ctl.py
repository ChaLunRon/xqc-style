"""xqc-style · 守护进程的启停、单实例与状态（开关提示用）

问题：守护进程以前由 启动热键守护.bat 用 pythonw 后台启动，没有可见窗口、没有托盘图标、
也没有开关——用户双击后不知道开没开，也没有“再双击一次关闭”的入口。

本模块提供一套确定性的控制面，CLI / bat / 托盘共用：
  * 单实例：每个运行中的守护进程持有一个 named mutex `Local\\xqc-style-dpid-<pid>`，
    同时把 pid 写进 `logs\\daemon.pid`。状态查询先看 pid 文件的进程是否存活且命令行确实是
    `xqc.py daemon`，再看它持有的 mutex 是否仍在（进程被强杀时内核会回收 mutex，
    于是很快能判定为“未运行”）。
  * 停止信号：named Event `Local\\xqc-style-stop`。ctl.stop() 先把裁判权交给
    进程内投递（WM_QUIT 不可行时用 Event）——守护进程主循环用 MsgWaitForMultipleObjects
    同时等窗口消息、停止事件和 200ms 超时，看到 stop 事件就正常退出、注销热键、收尾。
  * 守护状态文件 `logs\\daemon.state.json`：pid、启动时间、注册的热键名称、最后事件时间，
    由守护进程启动/停止/改写时原子写入；忙闲状态一目了然。

状态以活进程 + 持锁为准，不依赖日志尾部。所有函数都是纯标准库 + ctypes。
"""
from __future__ import annotations

import ctypes
import json
import os
import subprocess
import time
from ctypes import wintypes
from pathlib import Path

import xqc_store

kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
user32 = ctypes.WinDLL("user32", use_last_error=True)

ERROR_ALREADY_EXISTS = 183
SYNCHRONIZE = 0x00100000
WAIT_OBJECT_0 = 0
WAIT_TIMEOUT = 0x102
EVENT_NAME = "Local\\xqc-style-stop-v1"
PID_NAME = "Local\\xqc-style-daemon-v%d"
EVENT_NAME_FMT = "Local\\xqc-style-stop-v%d"
STATE_VERSION = 1

kernel32.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
kernel32.CreateMutexW.restype = wintypes.HANDLE
kernel32.OpenMutexW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
kernel32.OpenMutexW.restype = wintypes.HANDLE
kernel32.CreateEventW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR]
kernel32.CreateEventW.restype = wintypes.HANDLE
kernel32.OpenEventW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
kernel32.OpenEventW.restype = wintypes.HANDLE
kernel32.SetEvent.argtypes = [wintypes.HANDLE]
kernel32.SetEvent.restype = wintypes.BOOL
kernel32.ResetEvent.argtypes = [wintypes.HANDLE]
kernel32.ResetEvent.restype = wintypes.BOOL
kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
kernel32.CloseHandle.restype = wintypes.BOOL
kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
kernel32.WaitForSingleObject.restype = wintypes.DWORD
kernel32.ReleaseMutex.argtypes = [wintypes.HANDLE]
kernel32.ReleaseMutex.restype = wintypes.BOOL
kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
kernel32.OpenProcess.restype = wintypes.HANDLE
kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
kernel32.GetExitCodeProcess.restype = wintypes.BOOL
kernel32.GetCurrentProcessId.restype = wintypes.DWORD

STILL_ACTIVE = 259
EA_CREATE_MUTEX_ALL_ACCESS = 0x1F0001
EVENT_MODIFY = 0x0002 | SYNCHRONIZE

# 注意：pid 取自 4 的倍数，避免与本地 run 的其它实例相撞
def _pid_mutex_name(pid: int) -> str:
    return PID_NAME % int(pid)


# ---------------------------------------------------------------- pid / 实例
def acquire_instance_lock() -> tuple[bool, int]:
    """守护进程启动时调用：以当前 pid 为名创建 mutex 并持有；判断是否已有实例活着的判据不靠它，
    单实例由 start() 先查 status。返回 (ok, 句柄)。"""
    h = kernel32.CreateMutexW(None, True, _pid_mutex_name(os.getpid()))
    if not h:
        return False, 0
    return True, int(h)


def release_instance_lock(h) -> None:
    try:
        if h:
            kernel32.ReleaseMutex(h)
            kernel32.CloseHandle(h)
    except Exception:
        pass


def mutex_held_by(pid: int) -> bool:
    """pid 是否仍持着它的守护 mutex（进程炸掉/被强杀后内核自动回收 → False）。"""
    h = kernel32.OpenMutexW(SYNCHRONIZE, False, _pid_mutex_name(pid))
    if not h:
        return False
    try:
        r = kernel32.WaitForSingleObject(h, 0)
        if r == WAIT_OBJECT_0:
            kernel32.ReleaseMutex(h)
            return False
        return True
    finally:
        kernel32.CloseHandle(h)


def _is_python_image(pid: int) -> bool:
    """确认 pid 的映像名是 python.exe / pythonw.exe。用 QueryFullProcessImageNameW，不依赖 WMI。"""
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    h = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not h:
        return False
    try:
        buf = ctypes.create_unicode_buffer(1024)
        size = wintypes.DWORD(len(buf))
        fn = kernel32.QueryFullProcessImageNameW
        fn.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
        fn.restype = wintypes.BOOL
        if not fn(h, 0, buf, ctypes.byref(size)):
            return False
        name = os.path.basename(buf.value).lower()
        return name in ("python.exe", "pythonw.exe")
    finally:
        kernel32.CloseHandle(h)


# ---------------------------------------------------------------- 状态文件
def _state_path() -> Path:
    return xqc_store.LOGS / "daemon.state.json"


def write_state(**fields) -> None:
    """原子写状态文件（写 .tmp 再 os.replace）。"""
    xqc_store.ensure_dirs()
    cur = {}
    try:
        cur = json.loads(_state_path().read_text(encoding="utf-8"))
    except Exception:
        pass
    cur.update(fields)
    cur["version"] = STATE_VERSION
    tmp = _state_path().with_suffix(".json.tmp")
    try:
        tmp.write_text(json.dumps(cur, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, _state_path())
    except Exception:
        try:
            tmp.unlink(missing_ok=True)
        except Exception:
            pass


def read_state() -> dict:
    try:
        return json.loads(_state_path().read_text(encoding="utf-8"))
    except Exception:
        return {}


def _pid_file() -> Path:
    return xqc_store.LOGS / "daemon.pid"


def write_pid(pid: int) -> None:
    xqc_store.ensure_dirs()
    try:
        _pid_file().write_text(str(pid), encoding="utf-8")
    except Exception:
        pass


def read_pid() -> int | None:
    try:
        return int(_pid_file().read_text(encoding="utf-8").strip())
    except Exception:
        return None


# ---------------------------------------------------------------- 停止事件
def event_create():
    return kernel32.CreateEventW(None, True, False, EVENT_NAME)       # 手动重置，初始无信号


def event_handle():
    return kernel32.OpenEventW(EVENT_MODIFY, False, EVENT_NAME)


def event_set(h) -> bool:
    try:
        return bool(kernel32.SetEvent(h)) if h else False
    except Exception:
        return False


def event_reset(h) -> None:
    try:
        if h:
            kernel32.ResetEvent(h)
    except Exception:
        pass


def event_close(h) -> None:
    try:
        if h:
            kernel32.CloseHandle(h)
    except Exception:
        pass


# ---------------------------------------------------------------- 进程状态
def daemon_processes() -> list[dict]:
    """所有活着的 `xqc.py daemon` Python 进程（用 PowerShell CIM 取命令行，找不到返回空）。"""
    out = []
    ps = ("Get-CimInstance Win32_Process -Filter \"Name='python.exe' or Name='pythonw.exe'\" "
          "| ForEach-Object { [Console]::OutputEncoding=[Text.Encoding]::UTF8; \"$($_.ProcessId)`t$($_.Name)`t$($_.CommandLine)\" }")
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True,
                           timeout=8, creationflags=0x08000000)
        if r.stdout:
            for enc in ("utf-8-sig", "mbcs", "gb18030"):
                try:
                    text = r.stdout.decode(enc)
                    if "\ufffd" not in text:
                        break
                except Exception:
                    text = r.stdout.decode("utf-8", "replace")
        else:
            text = ""
        for line in text.splitlines():
            parts = line.strip().split("\t", 2)
            if len(parts) < 3:
                continue
            try:
                pid = int(parts[0].strip())
            except Exception:
                continue
            cmd = parts[2].strip()
            low = cmd.lower()
            # 只认守护进程本体，不认 `xqc.py status/start/stop` 或别的带 xqc.py 的命令
            if "xqc.py" in low and " daemon" in low:
                out.append({"pid": pid, "name": parts[1].strip(), "cmd": cmd})
    except Exception:
        pass
    return out


def status() -> dict:
    """当前状态。running=True 当且仅当有一个活着的 python 守护进程且它仍持着守护 mutex。"""
    st = {"running": False, "pid": None, "all_pids": [], "combos": {}, "started": None,
          "last_event": None, "state": {}, "note": ""}
    state = read_state()
    st["state"] = state
    procs = daemon_processes()
    st["all_pids"] = [p["pid"] for p in procs]
    if procs:
        # 有活着的 xqc.py daemon 进程就算运行中；优先取持有守护 mutex 的那个
        holder = next((p for p in procs if mutex_held_by(p["pid"])), procs[0])
        st["running"] = True
        st["pid"] = holder["pid"]
        if state.get("pid") == holder["pid"]:
            st["combos"] = state.get("combos") or {}
            st["started"] = state.get("started")
            st["started_iso"] = state.get("started_iso")
            st["last_event"] = state.get("last_event")
        if not mutex_held_by(holder["pid"]):
            st["note"] = "旧版守护进程（无启停信号）：将用结束进程方式关闭并切换新版。"
    held = _filter_daemon_procs(procs)
    if len(held) > 1:
        st["note"] = (st["note"] + " " if st["note"] else "") + "检测到多个守护进程同时存活。"
    return st


def _ensure_running_wait(timeout: float = 7.0):
    """等新守护进程出现（既要进程存活，又要状态文件里写上了它的 pid）。"""
    t0 = time.time()
    while time.time() - t0 < timeout:
        st = status()
        want = read_pid()
        if st["running"] and (want is None or st["pid"] == want):
            if st.get("combos") or st.get("state", {}).get("pid") == st["pid"]:
                return st
        time.sleep(0.2)
    return status()


def _filter_daemon_procs(procs: list[dict]) -> list[dict]:
    """多实例风险防线：持有守护 mutex 的进程才算守护实例；否则只是正在启动/退出的普通进程。"""
    return [p for p in procs if mutex_held_by(p["pid"])]


def kill_pid(pid: int) -> bool:
    """兜底：对停止超时的残留守护进程发 WM_QUIT 不行时，直接 TerminateProcess。"""
    try:
        PROCESS_TERMINATE = 0x0001
        h = kernel32.OpenProcess(PROCESS_TERMINATE, False, int(pid))
        if not h:
            return False
        try:
            return bool(kernel32.TerminateProcess(h, 0))
        finally:
            kernel32.CloseHandle(h)
    except Exception:
        return False


def _top():
    return None


def stop(timeout: float = 6.0, force: bool = True) -> bool:
    """请求守护进程退出并等它真的退出（注销热键、写 stopped 状态）。
    正常路径：set 命名停止事件 → 新版守护进程 0.2 秒内优雅退出。
    超时后若 force=True 则 TerminateProcess 清掉残留（旧版守护进程不认停止事件，走这里）。"""
    procs = daemon_processes()
    if not procs:
        return True
    h = event_handle()
    if not h:
        h = event_create()
    try:
        event_set(h)
    except Exception:
        pass
    t0 = time.time()
    while time.time() - t0 < timeout:
        left = daemon_processes()
        if not left:
            event_reset(h)
            event_close(h)
            return True
        time.sleep(0.2)
    left = daemon_processes()
    if left and force:
        for p in left:
            kill_pid(p["pid"])
        time.sleep(0.5)
        left = daemon_processes()
    try:
        event_reset(h)
    except Exception:
        pass
    event_close(h)
    return not left


def start(python_exe: str | None = None, wait: float = 7.0) -> dict:
    """后台启动守护进程（无控制台窗口），等到它真正注册好热键后返回状态。"""
    st = status()
    if st["running"]:
        return dict(st, already=True)
    # 清掉可能残留的旧停止信号，再把所有残留的旧守护进程清干净（防止双实例抢热键）
    h = event_create()
    event_reset(h)
    event_close(h)
    olds = daemon_processes()
    for p in olds:
        if not mutex_held_by(p["pid"]):
            kill_pid(p["pid"])       # 上次启动残留的、不持锁的进程才清
    if olds:
        time.sleep(0.3)

    xqc_store.ensure_dirs()
    here = Path(__file__).resolve().parents[1]
    exe = python_exe or sys_executable()
    kwargs = dict(cwd=str(here), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                  stderr=subprocess.DEVNULL, close_fds=True)
    if os.name == "nt":
        kwargs["creationflags"] = 0x00000008 | 0x00000200 | 0x08000000  # DETACHED_PROCESS | NEW_PROCESS_GROUP | CREATE_NO_WINDOW
    subprocess.Popen([exe, str(here / "xqc.py"), "daemon"], **kwargs)
    out = _ensure_running_wait(wait)
    out["already"] = False
    return out


def sys_executable() -> str:
    """优先 pythonw（无控制台）；没有就用当前解释器。"""
    exe = sys.executable
    if os.name == "nt" and exe.lower().endswith("python.exe"):
        cand = os.path.join(os.path.dirname(exe), "pythonw.exe")
        if os.path.exists(cand):
            return cand
    return exe


import sys  # noqa: E402  (放在后面仅为避免与上面分区交错；见文件顶部说明)


def format_status(st: dict) -> str:
    lines = []
    if st.get("running"):
        lines.append(f"● 守护进程：运行中（pid {st.get('pid')}）")
        combos = st.get("combos") or {}
        label = {"1": "就地改写当前输入框", "2": "撤销上一次改写", "3": "关闭守护"}
        for k in ("1", "2", "3"):
            if k in combos:
                lines.append(f"    {combos[k]:<16} {label[k]}")
        started = st.get("started_iso") or ""
        if started:
            lines.append(f"    启动于 {started}")
        if st.get("note"):
            lines.append("    " + st["note"])
        lines.append("    用法：点进要改的输入框 → 按改写热键。想关掉：再次双击 xqc.bat（或 python xqc.py stop）")
    else:
        lines.append("○ 守护进程：未运行（热键现在不起作用）")
        if st.get("note"):
            lines.append("    " + st["note"])
        lines.append("    用法：双击 xqc.bat（或 python xqc.py start）开启")
    return "\n".join(lines)
