#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Summarise one day of the daily-video pipeline into a single readable line set.

Reads only artifacts the pipeline already writes (log, manifest, lock, assets)
and never mutates anything. Designed to answer "did today work, and if not at
which step" without opening the raw log.
"""
import paths
import io
import json
import os
import re
import sys
from datetime import date, datetime

ROOT = str(paths.ROOT)
LOGS = os.path.join(ROOT, "logs")
OUT = os.path.join(ROOT, "out")
STATE = os.path.join(ROOT, "state")
REPORT = os.path.join(ROOT, "reports")


def read_json(path):
    try:
        with io.open(path, encoding="utf-8-sig") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def read_text(path):
    try:
        with io.open(path, encoding="utf-8", errors="replace") as f:
            return f.read()
    except OSError:
        return ""


def step_timings(log_text):
    """Extract [HH:MM:SS] step markers so the slowest stage is visible."""
    marks = []
    for line in log_text.splitlines():
        m = re.match(r"^\[(\d{2}:\d{2}:\d{2})\]\s*(.*)$", line)
        if m:
            marks.append((m.group(1), m.group(2)))
    return marks


def power_events(today):
    """Windows unexpected-shutdown / reboot evidence for the incident record."""
    day = datetime.strptime(today, "%Y-%m-%d")
    start = day.replace(hour=0, minute=0, second=0)
    ps = (
        "$e=Get-WinEvent -FilterHashtable @{LogName='System';StartTime=(Get-Date '%s');"
        "EndTime=(Get-Date '%s')} -ErrorAction SilentlyContinue | "
        "Where-Object { $_.Id -in 41,6008,1074 }; "
        "$e | Select-Object TimeCreated,Id,ProviderName | ConvertTo-Json -Compress -Depth 2"
    ) % (start.strftime("%Y-%m-%d %H:%M:%S"),
         (start.replace(hour=23, minute=59, second=59)).strftime("%Y-%m-%d %H:%M:%S"))
    try:
        import subprocess
        out = subprocess.run(["powershell", "-NoProfile", "-Command", ps],
                             capture_output=True, text=True, timeout=30)
        raw = (out.stdout or "").strip()
        events = json.loads(raw) if raw else []
        if isinstance(events, dict):
            events = [events]
        return [{"time": str(e.get("TimeCreated", ""))[:19], "id": e.get("Id"),
                 "provider": e.get("ProviderName")} for e in events]
    except Exception:
        return []


def summarise(today):
    report = {"date": today}
    log_path = os.path.join(LOGS, "%s.log" % today)
    log_text = read_text(log_path)
    report["log_exists"] = bool(log_text)

    runs = log_text.count("===== cbd-daily")
    report["attempts"] = runs

    manifest = read_json(os.path.join(OUT, "manifest.json"))
    lock = (read_json(os.path.join(STATE, "delivered_%s.json" % today))
            or read_json(os.path.join(STATE, "sent_%s.json" % today)))
    prepared = read_json(os.path.join(STATE, "prepared.json")) or {}
    active_batch = lock.get("batch") if lock else None
    if not active_batch and str(prepared.get("generated_at", "")).startswith(today):
        active_batch = prepared.get("batch")
    if manifest and manifest.get("date") != (active_batch or today):
        manifest = None

    if manifest:
        director = manifest.get("director") or {}
        checks = manifest.get("checks") or {}
        report.update({
            "paper": manifest.get("paper"),
            "title": manifest.get("title"),
            "video": manifest.get("video"),
            "duration": manifest.get("duration"),
            "round": manifest.get("round"),
            "director_pass": director.get("pass") is True,
            "checks_ok": all(checks.get(k) is True for k in
                             ("subtitle_eq_voice", "audio_present",
                              "resolution_ok", "motion_ok")),
            "cards": len((manifest.get("paper_assets") or {}).get("cards") or []),
            "assets_reused": bool((manifest.get("paper_assets") or {}).get("reused")),
        })
    else:
        report["manifest"] = None

    report["sent"] = bool(lock)
    if lock:
        report["sent_at"] = lock.get("sent_at")
        report["video_message_id"] = lock.get("message_id") or lock.get("video_message_id")

    # Where did it stop? Prefer the explicit ABORT line over guessing.
    aborts = re.findall(r"\]\s*(?:ABORT(?:\(send-only\))?|FATAL):\s*(.+)", log_text)
    report["abort_lines"] = aborts[-3:]
    if lock:
        report["status"] = "sent"
    elif manifest and (manifest.get("director") or {}).get("pass") is True:
        report["status"] = "approved_not_sent"
    elif aborts:
        report["status"] = "aborted"
    elif log_text:
        report["status"] = "incomplete"
    else:
        report["status"] = "no_log"

    marks = step_timings(log_text)
    if len(marks) >= 2:
        report["last_marker"] = marks[-1][0] + " " + marks[-1][1][:90]
    events = power_events(today)
    report["power_events"] = events
    report["unexpected_shutdown"] = any(e["id"] in (41, 6008) for e in events)
    return report


def format_line(rep):
    icon = {"sent": "OK", "approved_not_sent": "WAIT", "aborted": "FAIL",
            "incomplete": "RUN", "no_log": "NONE"}.get(rep["status"], "?")
    parts = ["%s %s" % (rep["date"], icon)]
    if rep.get("paper"):
        parts.append(rep["paper"])
    if rep.get("duration"):
        parts.append("%.1fs" % rep["duration"])
    if rep.get("cards"):
        parts.append("图卡%d" % rep["cards"])
    if rep.get("attempts"):
        parts.append("尝试%d次" % rep["attempts"])
    if rep["status"] == "aborted" and rep.get("abort_lines"):
        parts.append("停在：%s" % rep["abort_lines"][-1][:80])
    if rep.get("unexpected_shutdown"):
        parts.append("当日有意外关机事件")
    return " | ".join(parts)


def main(argv):
    if len(argv) > 1 and argv[1] != "today":
        day = argv[1]
    else:
        day = date.today().isoformat()
    rep = summarise(day)
    line = format_line(rep)
    os.makedirs(REPORT, exist_ok=True)
    path = os.path.join(REPORT, "%s.json" % day)
    with io.open(path, "w", encoding="utf-8") as f:
        f.write(json.dumps(rep, ensure_ascii=False, indent=2))
    with io.open(os.path.join(REPORT, "history.tsv"), "a",
                 encoding="utf-8", newline="\n") as f:
        f.write("%s\t%s\t%s\n" % (datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                                  day, line))
    print(line)
    return 0 if rep["status"] in ("sent", "approved_not_sent", "incomplete") else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
