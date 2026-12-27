#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Send today's approved video through run_daily.py's existing WeChat path.

Reuses the same node sender and lock file that run_daily.py writes, without
re-running the pipeline. Safe to re-run: exits early when the lock exists.
"""
import io
import json
import os
import shutil
import subprocess
import sys
from datetime import date, datetime

ROOT = r"C:\qwen-api\daily-video"
STATE = os.path.join(ROOT, "state")
OUT = os.path.join(ROOT, "out")


def log(msg):
    print("[%s] %s" % (datetime.now().strftime("%H:%M:%S"), msg), flush=True)


def main():
    today = date.today().isoformat()
    lock = os.path.join(STATE, "sent_%s.json" % today)
    if os.path.exists(lock):
        log("ALREADY_SENT %s" % lock)
        with io.open(lock, encoding="utf-8") as f:
            log(f.read().strip())
        return 0

    manifest_path = os.path.join(OUT, "manifest.json")
    if not os.path.exists(manifest_path):
        log("ABORT: manifest.json missing")
        return 1
    with io.open(manifest_path, encoding="utf-8") as f:
        m = json.load(f)

    if m.get("date") != today:
        log("ABORT: manifest date %s != today %s" % (m.get("date"), today))
        return 1
    director = m.get("director") or {}
    checks = m.get("checks") or {}
    if not (director.get("pass") is True and checks.get("motion_ok") is True
            and checks.get("subtitle_eq_voice") is True):
        log("ABORT: manifest not approved: %s" % str(director)[:200])
        return 1

    video = os.path.join(OUT, str(m["video"]).replace("/", os.sep))
    log("VIDEO=%s exists=%s" % (video, os.path.exists(video)))
    if not os.path.exists(video) or os.path.getsize(video) < 100000:
        log("ABORT: video missing or too small")
        return 1

    choices = os.path.join(STATE, "choices_%s.txt" % today)
    paper = m.get("paper") or ""
    with io.open(choices, "w", encoding="utf-8", newline="\n") as f:
        f.write("论文编号：%s\n" % paper)
        f.write("论文题目：%s\n" % (m.get("source") or ""))
        f.write("视频题名：%s\n" % (m.get("title") or ""))
        f.write("视频路径：%s\n" % video)
    log("choices -> %s" % choices)

    node = shutil.which("node") or r"C:\Program Files\nodejs\node.exe"
    r = subprocess.run(
        [node, os.path.join(ROOT, "send_wechat_video.mjs"), video,
         "--send-path", "--path-file", choices],
        cwd=ROOT, capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout=600)
    out = (r.stdout or "").strip()
    log("sender exit=%s out=%s" % (r.returncode, out[-400:]))
    if r.returncode != 0 or "WECHAT_VIDEO_SENT " not in out or "WECHAT_PATH_SENT " not in out:
        log("ABORT: send failed: %s" % (r.stderr or "")[-400:].replace("\n", " | "))
        return 1

    video_id = [x.split()[-1] for x in out.splitlines()
                if x.startswith("WECHAT_VIDEO_SENT ")][-1]
    path_id = [x.split()[-1] for x in out.splitlines()
               if x.startswith("WECHAT_PATH_SENT ")][-1]
    rec = {
        "date": today,
        "sent_at": datetime.now().isoformat(),
        "video_message_id": video_id,
        "path_message_id": path_id,
        "title": m.get("title"),
        "video_path": video,
        "director": m.get("director"),
    }
    with io.open(lock, "w", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False, indent=2))
    log("DONE video=%s path=%s lock=%s" % (video_id, path_id, lock))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:
        log("ABORT: %s: %s" % (type(exc).__name__, exc))
        sys.exit(1)
