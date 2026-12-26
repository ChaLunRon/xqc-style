"""核心流程单元测试（不碰真实桌面）：用假的适配器驱动 core.rewrite_active_input。

运行：python tests/test_core.py

2026-12-17 验收更新：用户反馈旧引擎会把原文整句原样复读一遍，且输出重复率高。
原断言 ``assertIn(res.original, res.output)`` 已移除，改为：
* 写回的是引擎给出的改写结果（非原文照抄）；
* 输出保留了原文的关键内容词（跑题不跑偏）；
* 输出非空、不含控制字符，且不是对输入的整句复读。
"""
from __future__ import annotations

import random
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "lib"))

import adapters  # noqa: E402
import core  # noqa: E402
import xqc_engine  # noqa: E402
import xqc_store  # noqa: E402
import winfocus  # noqa: E402

sys.path.insert(0, str(ROOT / "tests"))
import _quality_metrics as qm  # noqa: E402


class FakeTarget:
    def __init__(self):
        self.hwnd = 0

    def describe(self):
        return {"process": "fake-app", "controlType": "编辑", "class": "fake", "readOnly": False}


class FakeAdapter:
    def __init__(self, original="帮我把周报写短一点", write_ok=True, focus_error=None, restore_ok=True):
        self.original = original
        self.write_ok = write_ok
        self.focus_error = focus_error
        self.restore_ok = restore_ok
        self.written = None
        self.restored = None

    def focus_target(self):
        if self.focus_error:
            raise winfocus.InputError(self.focus_error)
        return FakeTarget()

    def read_draft(self, t):
        return adapters.Draft(target=t, text=self.original, via="value")

    def write(self, t, text):
        self.written = text
        return self.write_ok

    def restore(self, t, original):
        self.restored = original
        return self.restore_ok


class CoreFlowTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self._orig = (xqc_store.RECORDS, xqc_store.LOGS, xqc_store.EXPORTS)
        xqc_store.RECORDS, xqc_store.LOGS, xqc_store.EXPORTS = base / "records", base / "logs", base / "exports"
        # 新契约 C：模块级变化记忆在测试间必须清理；新引擎的自然化层也有近期记忆，
        # 一并复位，保证每个测试从同一初始状态出发、可重复。
        qm.reset_engine_state(xqc_engine)
        random.seed(20261217)

    def tearDown(self):
        xqc_store.RECORDS, xqc_store.LOGS, xqc_store.EXPORTS = self._orig
        qm.reset_engine_state(xqc_engine)
        self.tmp.cleanup()

    def test_success_writes_rewrite_and_record(self):
        ad = FakeAdapter()
        res = core.rewrite_active_input(ad)
        self.assertTrue(res.ok)
        self.assertEqual(res.stage, "done")
        self.assertEqual(ad.written, res.output)
        # 新契约 A1：不再要求“原文被织进产物”（那正是用户抱怨的整句复读）。
        # 改为：写回的是非空改写文本；不包含原文整句；仍保留关键内容词“周报”。
        self.assertIsInstance(res.output, str)
        self.assertTrue(res.output.strip())
        self.assertNotIn(res.original, res.output, "output should not copy the whole input verbatim")
        self.assertIn("周报", res.output, "rewrite should stay on topic (anchor keyword kept)")
        self.assertFalse(qm.has_control(res.output), "output must not contain control chars")
        # 长度合理：是点评式改写（比输入长），但不应无节制膨胀（<= 输入 20 倍且 <= 1200 字符）。
        self.assertGreater(len(res.output), len(res.original))
        self.assertLessEqual(len(res.output), max(len(res.original) * 20, 1200))
        rows = xqc_store.read_history(10)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["original"], res.original)
        self.assertEqual(rows[0]["output"], res.output)
        self.assertTrue(rows[0]["applied"])
        self.assertEqual(rows[0]["kind"], "rewrite")

    def test_dry_run_does_not_write_but_records(self):
        ad = FakeAdapter()
        res = core.rewrite_active_input(ad, keep_original=True)
        self.assertFalse(res.ok)
        self.assertIsNone(ad.written)
        self.assertEqual(res.stage, "done")
        rows = xqc_store.read_history(10)
        self.assertEqual(len(rows), 1)
        self.assertFalse(rows[0]["applied"])
        self.assertEqual(rows[0]["output"], res.output)

    def test_failed_write_restores_original(self):
        ad = FakeAdapter(write_ok=False)
        res = core.rewrite_active_input(ad)
        self.assertFalse(res.ok)
        self.assertEqual(res.stage, "verify")
        self.assertEqual(ad.restored, "帮我把周报写短一点")
        self.assertIn("原文已恢复", res.message)
        row = xqc_store.read_history(10)[-1]
        self.assertFalse(row["applied"])
        self.assertEqual(row["original"], "帮我把周报写短一点")

    def test_focus_not_input_reports_without_record(self):
        ad = FakeAdapter(focus_error="当前焦点不在可编辑输入框上")
        res = core.rewrite_active_input(ad)
        self.assertFalse(res.ok)
        self.assertEqual(res.stage, "read-target")
        self.assertIn("焦点", res.message)
        self.assertEqual(xqc_store.read_history(10), [])

    def test_empty_draft_skips(self):
        ad = FakeAdapter(original="   ")
        res = core.rewrite_active_input(ad)
        self.assertFalse(res.ok)
        self.assertEqual(res.stage, "read")
        self.assertIsNone(ad.written)
        self.assertEqual(xqc_store.read_history(10), [])

    def test_engine_error_is_recorded(self):
        ad = FakeAdapter()

        def boom(_):
            raise RuntimeError("引擎炸了")
        res = core.rewrite_active_input(ad, engine=boom)
        self.assertFalse(res.ok)
        self.assertEqual(res.stage, "rewrite")
        rows = xqc_store.read_history(10)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["kind"], "error")

    def test_multiple_rewrites_vary(self):
        # 新契约 B2：同一输入多次改写应产出多种不同输出（低重复）；
        # 20 次里至少 14 种不同输出（重复率 <= 30%，与 B2 的 40 次 >= 28 同口径）。
        outs = {xqc_engine.rewrite("帮我把周报写短一点") for _ in range(20)}
        self.assertGreaterEqual(len(outs), 14)
        for out in outs:
            # 变体不是靠复读原文凑出来的：每条都不得包含整句输入。
            self.assertNotIn("帮我把周报写短一点", out)
            self.assertIn("周报", out)

    def test_texts_equal_tolerates_newlines_and_sentinels(self):
        self.assertTrue(winfocus.texts_equal("a\r\nb", "a\nb"))
        self.assertTrue(winfocus.texts_equal(" 你好\u200b", "你好"))
        self.assertTrue(winfocus.texts_equal("abc\x00", "abc"))
        self.assertFalse(winfocus.texts_equal("abc", "abd"))

    def test_text_normalization_and_export(self):
        out = xqc_store.export_text([{"time": "t", "kind": "rewrite", "id": "1", "original": "A", "output": "B"}])
        self.assertTrue(out.exists())
        self.assertIn("原文：\nA", out.read_text(encoding="utf-8"))
        self.assertIn("xQc风格：\nB", out.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
