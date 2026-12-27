#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Log-only failure notice for the daily video pipeline.

WeChat delivery is deliberately disabled: the iLink bot behind
character_chat is a personal conversation channel, not an operations
alerter. Failure notices stay in logs/notify-failures.log; run_daily.py
still sends the operational alert by email."""
import paths
import io
import os
from datetime import datetime

ROOT = str(paths.ROOT)
LOG_DIR = os.path.join(ROOT, "logs")
MAX_BODY = 1500


def _log(msg):
    print("[%s] %s" % (datetime.now().strftime("%H:%M:%S"), msg), flush=True)


def tail_of(path, limit=900):
    try:
        with io.open(path, encoding="utf-8", errors="replace") as f:
            text = f.read()
    except OSError:
        return ""
    return text[-limit:].strip()


def _append(msg):
    path = os.path.join(LOG_DIR, "notify-failures.log")
    try:
        os.makedirs(LOG_DIR, exist_ok=True)
        with io.open(path, "a", encoding="utf-8", newline="\n") as f:
            f.write("[%s] %s\n" % (
                datetime.now().strftime("%Y-%m-%d %H:%M:%S"), msg))
        return True
    except OSError as exc:
        _log("notice log failed: %s" % exc)
        return False


def build(stage, reason, today=None):
    today = today or datetime.now().date().isoformat()
    lines = [
        "【每日论文视频 · 失败】",
        "%s 停止在 %s" % (today, stage),
        "原因：%s" % (reason or "未提供"),
    ]
    tail = tail_of(os.path.join(LOG_DIR, "%s.log" % today), 700)
    if tail:
        lines.append("日志尾部：")
        lines.append(tail)
    return "\n".join(lines)[:MAX_BODY]


def main(argv):
    stage = argv[1] if len(argv) > 1 else "未知阶段"
    reason = " ".join(argv[2:]) if len(argv) > 2 else ""
    text = build(stage, reason)
    flat = text.replace("\n", " | ")
    ok = _append(flat[:1000])
    if ok:
        _log("notice logged locally (WeChat disabled): %s" % flat[:120])
    return 0 if ok else 1


if __name__ == "__main__":
    import sys
    try:
        sys.exit(main(sys.argv))
    except Exception as exc:
        _log("notice aborted: %s: %s" % (type(exc).__name__, exc))
        sys.exit(0)
