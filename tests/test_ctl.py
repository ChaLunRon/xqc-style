"""启停/状态逻辑单元测试（不碰真实守护进程）：ctl 的纯函数、CLI 输出格式、开关语义。

运行：python tests/test_ctl.py
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "lib"))
sys.path.insert(0, str(ROOT))

import ctl  # noqa: E402
import xqc_store  # noqa: E402


class CtlFormatTests(unittest.TestCase):
    def test_format_running_shows_status_hotkeys_and_pid(self):
        st = {"running": True, "pid": 4321, "combos": {"1": "ctrl+alt+x", "2": "ctrl+alt+z", "3": "ctrl+alt+q"},
              "started_iso": "2026-12-17T00:00:00+08:00", "note": ""}
        text = ctl.format_status(st)
        self.assertIn("运行中", text)
        self.assertIn("4321", text)
        self.assertIn("ctrl+alt+x", text)
        self.assertIn("就地改写", text)
        self.assertIn("Ctrl+Alt+Z", text.upper().replace("CTRL+ALT+Z", "Ctrl+Alt+Z"))
        self.assertNotIn("未运行", text)

    def test_format_stopped_is_unmistakable(self):
        text = ctl.format_status({"running": False, "combos": {}})
        self.assertIn("未运行", text)
        self.assertIn("不起作用", text)
        self.assertIn("双击 xqc.bat", text)
        self.assertNotIn("运行中", text)

    def test_format_note_is_surfaced(self):
        text = ctl.format_status({"running": True, "pid": 1, "combos": {}, "note": "多个守护进程"})
        self.assertIn("多个守护进程", text)

    def test_status_uses_combos_only_for_matching_pid(self):
        state = {"pid": 999, "combos": {"1": "ctrl+alt+x"}, "started_iso": "X"}
        with mock.patch.object(ctl, "read_state", return_value=state), \
             mock.patch.object(ctl, "daemon_processes", return_value=[{"pid": 111, "name": "pythonw.exe", "cmd": "xqc.py daemon"}]), \
             mock.patch.object(ctl, "mutex_held_by", return_value=False):
            st = ctl.status()
        self.assertTrue(st["running"])
        self.assertEqual(st["pid"], 111)
        self.assertEqual(st["combos"], {})           # 旧实例 pid 不同 → 不显示旧热键
        self.assertIn("旧版", st["note"])

    def test_status_reports_stopped_when_no_process(self):
        with mock.patch.object(ctl, "read_state", return_value={"running": True, "pid": 1}), \
             mock.patch.object(ctl, "daemon_processes", return_value=[]):
            st = ctl.status()
        self.assertFalse(st["running"])
        self.assertIsNone(st["pid"])

    def test_state_file_roundtrip_and_atomic(self):
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            old = ctl.xqc_store.LOGS
            ctl.xqc_store.LOGS = Path(td)
            try:
                ctl.write_state(running=True, pid=123, combos={"1": "ctrl+alt+x"})
                st = ctl.read_state()
                self.assertEqual(st["pid"], 123)
                self.assertTrue(st["running"])
                ctl.write_state(running=False, pid=None)
                st = ctl.read_state()
                self.assertFalse(st["running"])
                self.assertEqual(st["combos"], {"1": "ctrl+alt+x"})   # 未传字段保留
            finally:
                ctl.xqc_store.LOGS = old

    def test_pid_mutex_name_is_per_pid(self):
        self.assertEqual(ctl._pid_mutex_name(100), "Local\\xqc-style-daemon-v100")
        self.assertNotEqual(ctl._pid_mutex_name(100), ctl._pid_mutex_name(101))


class ToggleSemanticsTests(unittest.TestCase):
    def _cli(self):
        import xqc
        return xqc

    def test_toggle_starts_when_stopped(self):
        xqc = self._cli()
        out = []
        with mock.patch.object(xqc, "_print", side_effect=lambda s="": out.append(str(s))):
            with mock.patch.object(ctl, "status", return_value={"running": False}), \
                 mock.patch.object(ctl, "start", return_value={"running": True, "pid": 7, "combos": {"1": "ctrl+alt+x"}, "already": False}) as m:
                rc = xqc.cmd_toggle()
        self.assertEqual(rc, 0)
        self.assertEqual(m.call_count, 1)
        text = "\n".join(out)
        self.assertIn("已开启", text)
        self.assertIn("运行中", text)
        self.assertIn("再次双击 xqc.bat", text)

    def test_toggle_stops_when_running(self):
        xqc = self._cli()
        out = []
        with mock.patch.object(xqc, "_print", side_effect=lambda s="": out.append(str(s))):
            with mock.patch.object(ctl, "status", return_value={"running": True, "pid": 7}), \
                 mock.patch.object(ctl, "stop", return_value=True) as m, \
                 mock.patch.object(ctl, "start") as ms:
                rc = xqc.cmd_toggle()
        self.assertEqual(rc, 0)
        self.assertEqual(m.call_count, 1)
        self.assertEqual(ms.call_count, 0)
        text = "\n".join(out)
        self.assertIn("已关闭", text)
        self.assertIn("不再起作用", text)

    def test_toggle_reports_failure(self):
        xqc = self._cli()
        out = []
        with mock.patch.object(xqc, "_print", side_effect=lambda s="": out.append(str(s))):
            with mock.patch.object(ctl, "status", return_value={"running": False}), \
                 mock.patch.object(ctl, "start", return_value={"running": False}):
                rc = xqc.cmd_toggle()
        self.assertEqual(rc, 1)
        self.assertIn("开启失败", "\n".join(out))

    def test_status_exit_code_reflects_running(self):
        xqc = self._cli()
        out = []
        with mock.patch.object(xqc, "_print", side_effect=lambda s="": out.append(str(s))):
            with mock.patch.object(ctl, "status", return_value={"running": True, "pid": 3, "combos": {}}):
                self.assertEqual(xqc.cmd_status(), 0)
            with mock.patch.object(ctl, "status", return_value={"running": False, "combos": {}}):
                self.assertEqual(xqc.cmd_status(), 3)
        text = "\n".join(out)
        self.assertIn("运行中", text)
        self.assertIn("未运行", text)


class TrayImageTests(unittest.TestCase):
    def test_icons_generated_active_vs_inactive(self):
        try:
            import tray
        except Exception as e:
            self.skipTest(f"tray deps unavailable: {e}")
        on = tray.make_icon_image(True)
        off = tray.make_icon_image(False)
        self.assertEqual(on.size, (64, 64))
        # 运行中图标中心是绿色圆底；停止图标是灰色
        r, g, b, a = on.getpixel((12, 32))
        self.assertGreater(g, r)
        self.assertGreater(g, 150)
        r2, g2, b2, a2 = off.getpixel((12, 32))
        self.assertNotEqual((r, g, b), (r2, g2, b2))
        self.assertGreater(max(r2, g2, b2) - min(r2, g2, b2), -1)   # 灰色系（差异小）
        self.assertLess(abs(g2 - r2), 60)


if __name__ == "__main__":
    unittest.main(verbosity=2)
