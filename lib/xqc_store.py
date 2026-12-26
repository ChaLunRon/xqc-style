"""xqc-style · 记录与日志（默认落在项目目录，即 xqc.py 所在目录）

目录约定（相对项目根 ROOT；ROOT = 本文件父目录的父目录）：
  records/history.jsonl   每次改写一条 JSON（时间戳、来源、原文、产物、是否写回成功）
  logs/daemon.log         热键守护进程的运行日志（不含正文，只记事件与错误）
  exports/                （可选）`xqc.py --export` 导出的纯文本
"""
from __future__ import annotations

import json
import os
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RECORDS = ROOT / "records"
LOGS = ROOT / "logs"
EXPORTS = ROOT / "exports"


def ensure_dirs() -> None:
    for d in (RECORDS, LOGS, EXPORTS):
        d.mkdir(parents=True, exist_ok=True)


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def append_record(rec: dict) -> str:
    """追加一条记录到 records/history.jsonl，返回其 id。"""
    ensure_dirs()
    rec = dict(rec)
    rid = rec.get("id") or f"{datetime.now().strftime('%Y%m%d-%H%M%S')}-{int(time.time() * 1000) % 1000:03d}"
    rec["id"] = rid
    rec.setdefault("time", now_iso())
    path = RECORDS / "history.jsonl"
    with open(path, "a", encoding="utf-8", newline="\n") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    return rid


def read_history(limit: int = 10) -> list[dict]:
    path = RECORDS / "history.jsonl"
    if not path.exists():
        return []
    rows = []
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                rows.append(json.loads(line))
            except Exception:
                continue
    return rows[-limit:] if limit and limit > 0 else rows


def log_event(level: str, message: str) -> None:
    """守护进程日志：只写事件/错误/目标概况，不把用户正文写进日志。"""
    ensure_dirs()
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    line = f"[{ts}] {level}: {message}\n"
    try:
        with open(LOGS / "daemon.log", "a", encoding="utf-8", newline="\n") as f:
            f.write(line)
    except Exception:
        pass


def export_text(records: list[dict]) -> Path:
    ensure_dirs()
    path = EXPORTS / f"xqc-{datetime.now().strftime('%Y%m%d-%H%M%S')}.txt"
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        for r in records:
            f.write(f"# {r.get('time', '')} [{r.get('kind', '')}] {r.get('id', '')}\n")
            f.write("原文：\n" + str(r.get("original", "")) + "\n")
            f.write("xQc风格：\n" + str(r.get("output", "")) + "\n\n")
    return path
