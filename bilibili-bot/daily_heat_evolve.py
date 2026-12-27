#!/usr/bin/env python3
"""每天 22:20：把当天 B站数据摘要推到开发机，触发 CORAL 评论策略进化。

读取 data/daily_review/{snapshots,report}/ 当天文件 → 生成 data_digest.json
→ scp 到开发机 DEV_HEAT_JOB/seed/ → 通过 SSH 调 WMI 启动 CORAL
→ 记录 job 到 data/daily_review/heat_jobs.jsonl。
"""
from __future__ import annotations
import datetime, json, os, subprocess, sys

ROOT = os.path.dirname(os.path.abspath(__file__))
REV = os.path.join(ROOT, "data", "daily_review")
SNAP = os.path.join(REV, "snapshots")
REPORT = os.path.join(REV, "reports")
DEV_SSH = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15",
           "-p", os.environ.get("DEV_SSH_PORT", "2222"), os.environ.get("DEV_SSH_HOST", "dev@127.0.0.1")]
DEV_JOB = os.environ.get("DEV_HEAT_JOB") or os.path.join(ROOT, "..", "coral-video-heat")
CORAL_PY = os.environ.get("CORAL_PYTHON") or ""
CORAL_BIN = os.environ.get("CORAL_BIN") or ""
REMOTE_PS = (
    "$r=([wmiclass]'Win32_Process').Create("
    "'C:\\Windows\\System32\\cmd.exe /c \\\"\\\"%s\\\" "
    "\\\"%s\\\" start -c task.yaml run.session=local "
    "> %s\\run.log 2>&1\\\"', '%s'); "
    "Write-Output ('rc='+$r.ReturnValue+' pid='+$r.ProcessId)"
) % (CORAL_PY, CORAL_BIN, DEV_JOB, DEV_JOB)

def _load(p):
    try:
        with open(p, encoding="utf-8") as f: return json.load(f)
    except Exception: return None

def build_digest(date_str):
    today = _load(os.path.join(SNAP, date_str + ".json")) or {}
    rep = _load(os.path.join(REPORT, date_str + ".json")) or {}
    ins = today.get("insights") or {}
    top = (ins.get("top_comments") or [])[:5]
    # style like-rate from attempts history: avg likes per style
    tries = []
    ap = os.path.join(REV, "attempts.jsonl")
    if os.path.exists(ap):
        for line in open(ap, encoding="utf-8"):
            try: tries.append(json.loads(line))
            except Exception: pass
    rate = {}
    for style in ("A", "B", "C"):
        rows = [t for t in tries if t.get("style") == style]
        rate[style] = round(min(1.0, sum(max(0, t.get("likes") or 0) for t in rows)/max(1, len(rows))/5), 3) if rows else 0.5
    videos = []
    for v in (today.get("videos") or [])[:8]:
        st = v.get("stat") or {}
        view = max(st.get("view") or 1, 1)
        videos.append({"title": (v.get("title") or "")[:50], "view": st.get("view"),
                       "like": st.get("like"), "eng": round(100*(st.get("like",0)+st.get("coin",0)+st.get("favorite",0)+st.get("reply",0))/view, 2)})
    sug = (rep.get("report") or {}).get("suggestions") or []
    return {"date": date_str, "style_like_rate": rate,
            "comment_likes": ins.get("comment_likes"), "video_likes": ins.get("video_likes"),
            "top_comments": [{"likes": c.get("likes"), "text": (c.get("text") or "")[:120]} for c in top],
            "videos": videos,
            "suggestions": [{"type": s.get("type"), "detail": (s.get("detail") or "")[:150]} for s in sug if s.get("target") == "occamy"][:5]}

def main():
    date_str = datetime.date.today().isoformat()
    if "--date" in sys.argv:
        date_str = sys.argv[sys.argv.index("--date") + 1]
    digest = build_digest(date_str)
    local = os.path.join(REV, "heat_digest_" + date_str + ".json")
    with open(local, "w", encoding="utf-8") as f: json.dump(digest, f, ensure_ascii=False, indent=1)
    # push digest to dev seed
    scp = subprocess.run(["scp", "-o", "BatchMode=yes", "-P", "2222", local,
                          "dev@127.0.0.1:" + DEV_JOB + "/seed/data_digest.json"], capture_output=True, text=True)
    if scp.returncode != 0:
        print("scp failed:", scp.stderr[:300]); return 1
    print("digest pushed (%d top comments, %d videos)" % (len(digest["top_comments"]), len(digest["videos"])))
    # trigger CORAL via WMI on dev (detached)
    r = subprocess.run(DEV_SSH + ["powershell", "-NoProfile", "-Command", REMOTE_PS], capture_output=True, text=True, timeout=60)
    out = (r.stdout + r.stderr).strip()
    print("CORAL launch:", out[:300])
    rec = {"date": date_str, "digest": local, "launch": out[:200]}
    with open(os.path.join(REV, "heat_jobs.jsonl"), "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    return 0 if "rc=0" in out else 1

if __name__ == "__main__":
    raise SystemExit(main())
