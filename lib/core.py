"""xqc-style · 单次改写核心流程（CLI 与守护进程共用）

core.run_rewrite() 做三件事：
  1. 从焦点输入框读出草稿（原文）；
  2. 本地 xQc 规则引擎改写成 xQc 讲话风格（离线、无网络、无模型）；
  3. 把改写结果写回同一个输入框，并回读校验；失败时把原文放回去。

所有对话/改写产物写入 records/history.jsonl（见 xqc_store）。
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field

import adapters
import xqc_engine
import xqc_store
from winfocus import InputError


@dataclass
class RewriteResult:
    ok: bool
    record_id: str = ""
    original: str = ""
    output: str = ""
    stage: str = ""           # 'read-target' | 'read' | 'rewrite' | 'write' | 'verify' | 'done'
    message: str = ""
    target: dict = field(default_factory=dict)
    elapsed_ms: int = 0


def rewrite_active_input(adapter: adapters.Adapter | None = None, *,
                         keep_original: bool = False,
                         source: str = "hotkey",
                         engine=None) -> RewriteResult:
    """读取当前焦点输入框 → 改写 → 回写校验。任何阶段失败都会记录并尽量恢复原文。"""
    t0 = time.time()
    engine = engine or xqc_engine.rewrite
    ad = adapter or adapters.Adapter()
    res = RewriteResult(ok=False)

    # 1) 定位焦点输入框
    try:
        target = ad.focus_target()
    except InputError as e:
        res.stage, res.message = "read-target", str(e)
        return _finish(res, t0)
    res.target = target.describe()

    # 2) 读草稿
    try:
        draft = ad.read_draft(target)
    except Exception as e:
        res.stage, res.message = "read", f"读取草稿失败：{e}"
        return _finish(res, t0)
    original = draft.text
    res.original = original
    if not draft.usable:
        res.stage, res.message = "read", "输入框是空的（没有可改写的文字）。"
        return _finish(res, t0)

    # 3) 改写
    try:
        output = engine(original)
    except Exception as e:
        res.stage, res.message = "rewrite", f"改写失败：{e}"
        res.record_id = xqc_store.append_record({
            "kind": "error", "source": source, "stage": "rewrite",
            "original": original, "output": "", "applied": False,
            "message": str(e), "target": res.target, "via": draft.via,
        })
        return _finish(res, t0)
    res.output = output
    if not output or not output.strip():
        res.stage, res.message = "rewrite", "引擎没有产出文字。"
        return _finish(res, t0)

    # 4) 写回 + 回读校验
    applied = False
    stage = "write"
    message = ""
    try:
        if keep_original:
            applied = False
            message = "仅预览（keep_original），未写回。"
            stage = "done"
        else:
            ok = ad.write(target, output)
            applied = ok
            if ok:
                stage = "done"
                message = "改写已写回输入框并回读确认。"
            else:
                stage = "verify"
                message = "写回后回读内容与改写结果不一致，已把原文放回。"
                try:
                    restored = ad.restore(target, original)
                    message += "原文已恢复。" if restored else "原文恢复未确认，请检查输入框。"
                except Exception as re_err:
                    message += f"恢复原文时出错：{re_err}"
    except Exception as e:
        stage = "write"
        message = f"写回出错：{e}"
        try:
            ad.restore(target, original)
            message += "（已尝试恢复原文）"
        except Exception:
            pass

    res.ok = applied
    res.stage = stage
    res.message = message
    res.record_id = xqc_store.append_record({
        "kind": "rewrite", "source": source, "stage": stage,
        "original": original, "output": output, "applied": applied,
        "message": message, "target": res.target, "via": draft.via,
        "elapsed_ms": int((time.time() - t0) * 1000),
    })
    return _finish(res, t0)


def _finish(res: RewriteResult, t0: float) -> RewriteResult:
    res.elapsed_ms = int((time.time() - t0) * 1000)
    return res
