#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""xqc.py — 终端运行的 xQc 风格改写器（Windows）

把当前焦点输入框里的文字（QQ / 微信 / 网页 AI / 本地 AI / 记事本……任意输入框）
就地改写成 xQc 讲话风格；也可以直接把一段文字经命令行变成 xQc 风格。

参考实现：https://github.com/GZT2023/xQcify-for-dsh （MIT，wishlessable 的离线规则引擎）
本工具 = 该规则引擎的纯 Python 移植（lib/xqc_engine.py）+ Windows 输入框读写适配
（lib/winfocus.py / inject.py / adapters.py / core.py）。全部离线，无网络、无模型调用。

用法：
  python xqc.py                  改写当前焦点输入框（把光标放进输入框后运行/按热键）
  python xqc.py daemon           常驻：全局热键 Ctrl+Alt+X 就地改写，Ctrl+Alt+Z 撤销上一次
  python xqc.py "一段文字"        直接改写文字并打印（不碰任何输入框），产物照样入库
  python xqc.py --dry            只预览将要写入当前输入框的内容，不写入
  python xqc.py --stdin          从标准输入读文字（不碰任何输入框）
  python xqc.py --inspect        只读打印当前焦点控件的识别结果（排查兼容性用）
  python xqc.py --list [N]       最近 N 条改写记录（默认 10）
  python xqc.py --export [N]     把最近 N 条记录导出为 exports/xqc-*.txt
  python xqc.py --undo           把上一次已写回的改写恢复成原文（仍需光标在对应输入框里）

产物位置（相对项目目录，即脚本所在目录）：
         records/history.jsonl（每条：时间、来源、原文、改写、是否写回成功），
         日志 logs/daemon.log，导出 exports/。
"""
from __future__ import annotations

import argparse
import os
import sys
import time

ROOT = os.path.dirname(os.path.abspath(__file__))
LIB = os.path.join(ROOT, "lib")
if LIB not in sys.path:
    sys.path.insert(0, LIB)

# Windows 控制台默认 GBK；统一用 UTF-8 输出，避免中文/引号/特殊符号乱码
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

import xqc_store  # noqa: E402

BANNER = "xqc-style · xQc 风格改写器（离线规则引擎，参考 GZT2023/xQcify-for-dsh）"
RULE = "─" * 46


def _print(s: str = "") -> None:
    print(s, flush=True)


def _print_record(r: dict) -> None:
    _print(f"{r.get('id')}  {r.get('time', '')}  [{r.get('source', '')}]  applied={r.get('applied')}")
    _print(f"  原文: {str(r.get('original', ''))[:80]!r}")
    _print(f"  产物: {str(r.get('output', ''))[:120]!r}")


def cmd_inspect() -> int:
    import adapters
    ad = adapters.Adapter()
    try:
        d = ad.snapshot(ad.focus_target())
    except Exception as e:
        _print(f"[inspect] 未找到输入框：{e}")
        return 1
    t = d["target"]
    _print("[inspect] 当前焦点输入框：")
    _print(f"  进程: {t.get('process')} (pid {t.get('processId')})  框架: {t.get('framework')}")
    _print(f"  控件: {t.get('controlType')} class={t.get('class')!r} name={t.get('name')!r}")
    _print(f"  能力: ValuePattern={t.get('valuePattern')} TextPattern={t.get('textPattern')} 只读={t.get('readOnly')}")
    _print(f"  读取方式: {d['via']}  草稿长度: {len(d['draft'])}")
    _print(f"  草稿: {d['draft']!r}")
    return 0


def cmd_status() -> int:
    import ctl
    st = ctl.status()
    _print(ctl.format_status(st))
    return 0 if st.get("running") else 3


def cmd_start() -> int:
    import ctl
    st = ctl.start()
    if st.get("running"):
        _print(("守护进程本来就在运行。" if st.get("already") else "✓ 守护进程已启动（运行中）。"))
        _print(ctl.format_status(st))
        return 0
    _print("× 守护进程没能启动。最近日志：")
    try:
        lines = (xqc_store.LOGS / "daemon.log").read_text(encoding="utf-8", errors="replace").splitlines()[-5:]
        for ln in lines:
            _print("  " + ln[:180])
    except Exception:
        pass
    return 1


def cmd_stop() -> int:
    import ctl
    was = ctl.status()
    ok = ctl.stop()
    if ok:
        _print("✓ 守护进程已关闭（已停止，热键已注销）。")
        return 0
    _print("× 关闭未完全成功，仍有守护进程存活。请再试一次或重启电脑。")
    return 1


def cmd_toggle() -> int:
    """双击 xqc.bat 的开关逻辑：没开 → 开机并提示；开着 → 关闭并提示。"""
    import ctl
    st = ctl.status()
    if st.get("running"):
        ok = ctl.stop()
        if ok:
            _print("已关闭。守护进程现已停止，热键 Ctrl+Alt+X / Ctrl+Alt+Z 不再起作用。")
            _print("（再次双击 xqc.bat 即可重新开启。）")
            return 0
        _print("关闭超时，仍有守护进程存活；请稍后再双击，或运行 python xqc.py stop。")
        return 1
    st2 = ctl.start()
    if st2.get("running"):
        _print("已开启。守护进程正在运行，热键立即生效：")
        _print(ctl.format_status(st2))
        _print("（再次双击 xqc.bat 即可关闭；运行 python xqc.py status 可查看状态。）")
        return 0
    _print("× 开启失败。最近日志：")
    try:
        for ln in (xqc_store.LOGS / "daemon.log").read_text(encoding="utf-8", errors="replace").splitlines()[-5:]:
            _print("  " + ln[:180])
    except Exception:
        pass
    return 1


def cmd_daemon_foreground() -> int:
    import daemon
    return daemon.run()


def cmd_text(raw: str) -> int:
    import core
    raw = raw.strip("\r\n")
    if not raw.strip():
        _print("没有要改写的文字。用 python xqc.py \"一段文字\" 或 --stdin 传入。")
        return 2
    t0 = time.time()
    try:
        out = core.xqc_engine.rewrite(raw)
    except Exception as e:
        _print(f"[改写失败] {e}")
        xqc_store.append_record({"kind": "error", "source": "cli-text", "stage": "rewrite",
                                 "original": raw, "output": "", "applied": False, "message": str(e)})
        return 1
    rid = xqc_store.append_record({
        "kind": "rewrite", "source": "cli-text", "stage": "done",
        "original": raw, "output": out, "applied": False,
        "message": "命令行文本模式：结果只打印/入库，未写入任何输入框。",
        "elapsed_ms": int((time.time() - t0) * 1000),
    })
    _print(out)
    print(f"[已保存] 记录 {rid} → {xqc_store.RECORDS / 'history.jsonl'}", file=sys.stderr)
    return 0


def cmd_active(dry: bool = False) -> int:
    import adapters
    import core
    res = core.rewrite_active_input(adapters.Adapter(), keep_original=dry, source="cli")
    if res.stage in ("read-target", "read") and not res.output:
        _print(f"[未执行] {res.message}")
        return 1
    if not res.output:
        _print(f"[未执行] {res.message}")
        return 1
    _print("── 原文 " + "─" * 32)
    _print(res.original)
    _print("── xQc 风格 " + "─" * 28)
    _print(res.output)
    _print(RULE)
    if dry:
        _print(f"[预览] 未写入输入框。记录 {res.record_id}")
        return 0
    if res.ok:
        _print(f"[✓] {res.message}（{res.elapsed_ms} ms，记录 {res.record_id}）")
        return 0
    _print(f"[×] {res.message}（{res.elapsed_ms} ms）")
    return 1


def cmd_list(n: int) -> int:
    rows = xqc_store.read_history(n)
    if not rows:
        _print("还没有改写记录。")
        return 0
    for r in rows:
        _print_record(r)
    _print(f"\n共 {len(rows)} 条（全部记录见 {xqc_store.RECORDS / 'history.jsonl'}）")
    return 0


def cmd_export(n: int) -> int:
    rows = xqc_store.read_history(n)
    if not rows:
        _print("还没有改写记录，无可导出内容。")
        return 0
    p = xqc_store.export_text(rows)
    _print(f"已导出 {len(rows)} 条 → {p}")
    return 0


def cmd_undo() -> int:
    import adapters
    rows = [r for r in xqc_store.read_history(50) if r.get("kind") == "rewrite" and r.get("applied")]
    if not rows:
        _print("没有可撤销的改写记录。")
        return 1
    last = rows[-1]
    ad = adapters.Adapter()
    try:
        t = ad.focus_target()
    except Exception as e:
        _print(f"[未执行] {e}")
        return 1
    cur = ad.read_draft(t)
    from winfocus import texts_equal
    if not texts_equal(cur.text, str(last.get("output", ""))):
        _print("当前输入框的内容与最近一次改写产物不一致，没有动它（避免覆盖你后来输入的文字）。")
        return 1
    ok = ad.restore(t, str(last.get("original", "")))
    if ok:
        xqc_store.append_record({
            "kind": "undo", "source": "cli", "stage": "done",
            "original": last.get("output", ""), "output": last.get("original", ""), "applied": True,
            "created_from": last.get("id"),
            "message": f"撤销 {last.get('id')}：把改写产物换回原文。",
        })
        _print(f"[✓] 已恢复为原文（撤销记录 {last.get('id')}）。")
        return 0
    _print("[×] 恢复未确认，请检查输入框。")
    return 1


def build_parser(subcommands: bool = True) -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="xqc.py", description=BANNER, add_help=True, allow_abbrev=False,
                                usage="python xqc.py [选项] | xqc.py \"文字\" | xqc.py daemon|inspect|list|export",
                                formatter_class=argparse.RawDescriptionHelpFormatter,
                                epilog=__doc__.split("用法：", 1)[1] if "用法：" in __doc__ else None)
    p.add_argument("words", nargs="*", help="要改写的文字（不给则作用于当前焦点输入框）")
    p.add_argument("--text", nargs="+", default=None, help="要改写的文字（与位置参数等价）")
    p.add_argument("--stdin", action="store_true", help="从标准输入读要改写的文字")
    p.add_argument("--dry", action="store_true", help="只预览改写结果，不写入当前输入框")
    p.add_argument("--inspect", action="store_true", help="只读查看当前焦点输入框的识别结果")
    p.add_argument("--list", nargs="?", const=10, type=int, metavar="N", help="列出最近 N 条记录")
    p.add_argument("--export", nargs="?", const=50, type=int, metavar="N", help="导出最近 N 条记录")
    p.add_argument("--undo", action="store_true", help="撤销最近一次已写回的改写")
    p.add_argument("--version", action="version", version="xqc-style 1.0")
    if subcommands:
        sub = p.add_subparsers(dest="cmd")
        sub.add_parser("daemon", help="常驻热键守护进程：Ctrl+Alt+X 改写，Ctrl+Alt+Z 撤销")
        sub.add_parser("status", help="查看守护进程是开着还是关着")
        sub.add_parser("start", help="启动守护进程（后台）")
        sub.add_parser("stop", help="关闭守护进程")
        sub.add_parser("toggle", help="开↔关切换（双击 bat 走这个）")
        sub.add_parser("inspect", help="同 --inspect")
        sub.add_parser("list", help="最近记录")
        sub.add_parser("export", help="导出记录")
    return p


SUBCOMMANDS = {"daemon", "status", "start", "stop", "toggle", "inspect", "list", "export"}


def _literal_text_argv(raw_argv: list[str]) -> list[str] | None:
    """判断是不是“直接把一段话当参数传进来”。

    规则：出现这些标志就不算纯文本：以 -- 开头的已知开关、daemon 等子命令作首词。
    否则把整串拼起来当文字（即使其中含有以 - 开头的片段或 --list 之类的文字），
    并转义掉 argparse 会误认的前缀。找不到文字时返回 None。
    """
    if not raw_argv:
        return None
    opts = {"--text", "--stdin", "--dry", "--inspect", "--list", "--export", "--undo", "-h", "--help", "--version"}
    if raw_argv[0] in SUBCOMMANDS and len(raw_argv) == 1:
        return None
    if any(a in opts or a.split("=", 1)[0] in ("--list", "--export") for a in raw_argv):
        return None
    if raw_argv[0] == "--text":
        return None
    # 纯文本：用 --text 之后接 -- 再原样给所有 token，避免被当成选项
    return ["--text", "--"] + raw_argv


def main(argv=None) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    lit = _literal_text_argv(raw_argv)
    if lit is not None:
        return cmd_text(" ".join(raw_argv))
    args = build_parser().parse_args(raw_argv)
    if args.inspect or args.cmd == "inspect":
        return cmd_inspect()
    if args.cmd == "daemon":
        return cmd_daemon_foreground()
    if args.cmd == "status":
        return cmd_status()
    if args.cmd == "start":
        return cmd_start()
    if args.cmd == "stop":
        return cmd_stop()
    if args.cmd == "toggle":
        return cmd_toggle()
    if args.list is not None:
        return cmd_list(args.list)
    if args.export is not None:
        return cmd_export(args.export)
    if args.undo:
        return cmd_undo()
    if args.stdin:
        return cmd_text(sys.stdin.read())
    words = args.text if args.text else args.words
    if words:
        return cmd_text(" ".join(words))
    return cmd_active(dry=bool(args.dry))


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
