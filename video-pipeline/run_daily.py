#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Generate the daily video and email the finished cut from the dev machine.
"""
import io
import json
import os
import smtplib
from pathlib import Path
import subprocess
import sys
import time
from datetime import date, datetime, time as wall_time

import manifest_io

ROOT = r"C:\qwen-api\daily-video"
STATE = os.path.join(ROOT, "state")
LOGS = os.path.join(ROOT, "logs")
OUT = os.path.join(ROOT, "out")
PY = r"C:/ana/envs/ocrgpu/python.exe"
FFMPEG = os.path.join(ROOT, "node_modules", "@ffmpeg-installer", "win32-x64", "ffmpeg.exe")
SERVER = "root@47.79.124.117"
SSH_KEY = r"C:\ProgramData\qwen-tunnel\id_ed25519"
SSH = ["ssh", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=accept-new",
       "-o", "ConnectTimeout=20", "-i", SSH_KEY, SERVER]
SCP = ["scp", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=accept-new",
       "-o", "ConnectTimeout=20", "-i", SSH_KEY]
# 服务器 5:10 / 10:25 同步时写的主副本；上传 403 时纯本地恢复，
# 不依赖开发机->服务器 22 端口（该链路被爆破挤占，实测超时）。
COOKIE_FILE = os.path.join(ROOT, "cookies.txt")
COOKIE_MASTER = os.path.join(ROOT, "cookies.txt.master")


def log(msg):
    line = "[%s] %s" % (time.strftime("%H:%M:%S"), msg)
    print(line, flush=True)
    with io.open(os.path.join(LOGS, "%s.log" % date.today().isoformat()),
                 "a", encoding="utf-8") as f:
        f.write(line + "\n")


def alert(stage, reason):
    """Record the failure and send the operational email independently."""
    try:
        import notify_failure

        body = notify_failure.build(stage, reason)
        if not notify_failure._append(body.replace("\n", " | ")[:1000]):
            log("WARN failure notice could not be recorded locally")
    except Exception as exc:
        log("WARN failure notice raised: %s: %s" % (type(exc).__name__, exc))
        body = "%s\n\n%s" % (stage, reason)
    try:
        sys.path.insert(0, r"C:\qwen-api")
        import mail_notify

        message_id = mail_notify.send("[每日视频失败] %s" % stage, body, [])
        if not message_id:
            raise RuntimeError("The mail server did not return a receipt")
        log("EMAIL_ALERT_SENT stage=%s id=%s" % (stage, message_id))
    except Exception as exc:
        log("WARN email alert failed: %s: %s" % (type(exc).__name__, exc))


def prepared_for_today(path):
    """Return today's prepared payload only when its video is still present."""
    try:
        prepared = json.load(io.open(path, encoding="utf-8"))
    except Exception:
        return None
    generated_at = str(prepared.get("generated_at") or "")
    video_path = str(prepared.get("video") or "")
    if not prepared.get("batch") or prepared.get("director", {}).get("pass") is not True:
        return None
    if not generated_at.startswith(date.today().isoformat()):
        return None
    if not video_path or not os.path.exists(video_path):
        return None
    return prepared


def deliver_when_due(prepared, now=None):
    if "--no-send" in sys.argv[1:] or (now or datetime.now()).time() < wall_time(7):
        log("PREPARED: ready for the 07:00 sender")
        return 0
    return do_send(prepared)


def main():
    for directory in (STATE, LOGS, OUT):
        os.makedirs(directory, exist_ok=True)
    if "--send-only" in sys.argv[1:]:
        return main_send_only()
    with manifest_io.exclusive_lock(os.path.join(STATE, "generation.lock")) as acquired:
        if not acquired:
            log("SKIP: an existing run is still producing today's video")
            return 0
        return generate()


def generate():
    today = date.today().isoformat()
    if os.path.isfile(os.path.join(STATE, f"delivered_{today}.json")):
        log("SKIP: today's video delivery is already recorded")
        return 0
    prepared = prepared_for_today(os.path.join(STATE, "prepared.json"))
    if prepared:
        return deliver_when_due(prepared)
    log("===== cbd-daily %s start =====" % today)

    # 1. 同步当日论文数据。上游 arXiv 抓取可能被 systemd 重启后延迟写出，
    # 在 10 分钟内有限等待，避免把「稍晚发布」误判成「今天没有论文」。
    log("[1/6] sync daily.json from server")
    paper = os.path.join(ROOT, "paper.json")
    items = []
    batch = None
    for attempt in range(1, 7):
        r = subprocess.run(SCP + ["%s:/opt/arxiv-push/daily.json" % SERVER, paper],
                           capture_output=True, text=True, timeout=180)
        if r.returncode != 0 or not os.path.exists(paper):
            log("SYNC attempt=%s failed: %s" % (attempt, (r.stderr or "")[:160]))
            # Offline fallback: a scheduled task may not be able to read the
            # SSH key, but a good local paper.json is enough to run today.
            if os.path.exists(paper):
                try:
                    d = json.load(io.open(paper, encoding="utf-8-sig"))
                    allitems = d.get("items", [])
                    dates = sorted({x.get("date") for x in allitems if x.get("date")})
                    batch = today if today in dates else (dates[-1] if dates else None)
                    items = [x for x in allitems if x.get("date") == batch]
                    if items:
                        log("SYNC fallback: using local paper.json (batch=%s)" % batch)
                        break
                except Exception as e:
                    log("SYNC fallback parse failed: %s" % str(e)[:160])
        else:
            try:
                d = json.load(io.open(paper, encoding="utf-8-sig"))
                allitems = d.get("items", [])
                dates = sorted({x.get("date") for x in allitems if x.get("date")})
                # Nightly run: the upstream feed only refreshes at 09:20, so the
                # newest batch is normally yesterday's. Take the newest batch we
                # actually have instead of refusing to run.
                batch = today if today in dates else (dates[-1] if dates else None)
                items = [x for x in allitems if x.get("date") == batch]
            except Exception as e:
                log("SYNC attempt=%s parse failed: %s" % (attempt, str(e)[:160]))
                items = []
            if items:
                break
            log("SYNC attempt=%s: no usable paper batch yet" % attempt)
        if attempt < 6:
            time.sleep(120)
    if not items:
        log("ABORT: no paper batch in daily.json after 6 sync attempts")
        alert("同步论文", "daily.json 里连续 6 次都找不到可用批次")
        return 1
    paper_item = items[0]
    log("paper: batch=%s today=%s | %s | %s" % (
        batch, today, paper_item.get("arxiv_id"), paper_item.get("title", "")[:60]))
    lock = os.path.join(STATE, "sent_%s.json" % batch)
    if os.path.exists(lock):
        log("SKIP: batch %s already sent (%s)" % (batch, lock))
        return 0

    manifest = os.path.join(OUT, "manifest.json")
    m = approved_output(manifest, batch, paper_item["arxiv_id"])
    if m is None:
        log("[2/6] generate + director review")
        generator = os.path.join(ROOT, "remotion-next-20261129", "production.py")
        result = subprocess.run([PY, "-X", "utf8", generator, "--batch", batch], cwd=ROOT,
                                capture_output=True, text=True, encoding="utf-8", errors="replace")
        prodlog = os.path.join(LOGS, "production-%s.log" % batch)
        with io.open(prodlog, "w", encoding="utf-8") as _pf:
            _pf.write("=== STDOUT ===\n" + (result.stdout or ""))
            _pf.write("\n=== STDERR ===\n" + (result.stderr or ""))
        tail = (result.stderr or "").strip()[-600:]
        log("pipeline exit=%s tail=%s prodlog=%s" % (result.returncode, tail.replace("\n", " | "), prodlog))
        m = approved_output(manifest, batch, paper_item["arxiv_id"])
        if m is None:
            log("ABORT: no approved manifest for this paper")
            alert("生成/审片", tail or "管线未产出这批论文的合格成片。")
            return 1
    video = os.path.join(OUT, m["video"])
    motion = m.get("motion", 0)
    motion_value = motion.get("delta_mean", 0) if isinstance(motion, dict) else motion
    log("APPROVED: %s (%.2fs, motion=%.2f)" % (
        m["video"], m.get("duration", 0) or 0, motion_value or 0))

    prepared = {
        "batch": batch,
        "generated_at": datetime.now().isoformat(),
        "paper": {key: paper_item.get(key) or "" for key in ("arxiv_id", "title", "summary_zh")},
        "video": os.path.abspath(video),
        "title": m.get("title"),
        "director": m["director"],
    }
    manifest_io.write_manifest_atomic(os.path.join(STATE, "prepared.json"), prepared)
    return deliver_when_due(prepared)


def approved_output(manifest, batch, paper_id):
    result = read_state(manifest)
    if not result or result.get("date") != batch or result.get("paper") != paper_id:
        return None
    verdict = result.get("director") or {}
    checks = result.get("checks") or {}
    if (verdict.get("pass") is not True or verdict.get("director_unavailable") or verdict.get("issues")
            or (result.get("engine") or {}).get("renderer") != "remotion"
            or not all(checks.get(key) is True for key in
                       ("subtitle_eq_voice", "motion_ok", "duration_ok", "audio_present", "resolution_ok"))):
        return None
    video = (Path(OUT) / result.get("video", "")).resolve()
    if video.is_relative_to(Path(OUT).resolve()) and video.is_file() and video.stat().st_size >= 100000:
        return result
    return None


def read_state(path):
    try:
        with open(path, encoding="utf-8-sig") as handle:
            return json.load(handle)
    except (FileNotFoundError, json.JSONDecodeError):
        return None


def receipt(attempt):
    batch, day = attempt["batch"], attempt["delivery_date"]
    shared = {key: attempt[key] for key in ("channel", "sent_at", "message_id", "title", "video_path")}
    batch_lock = "sent_%s.json" % batch
    manifest_io.write_manifest_atomic(os.path.join(STATE, batch_lock),
        {**shared, "date": batch, "director": attempt["director"]})
    manifest_io.write_manifest_atomic(os.path.join(STATE, "delivered_%s.json" % day),
        {**shared, "delivery_date": day, "batch": batch, "batch_lock": batch_lock})


def do_send(prepared):
    """Use the existing mailer and hold ambiguous attempts for reconciliation."""
    batch = prepared["batch"]
    day = date.today().isoformat()
    if date.fromisoformat(batch).isoformat() != batch:
        raise ValueError("Invalid delivery batch")
    with manifest_io.exclusive_lock(os.path.join(STATE, "delivery.lock")) as acquired:
        if not acquired:
            log("SKIP: another sender owns the delivery lock")
            return 0
        journal = Path(STATE) / "mail-attempts"
        current = journal / f"{batch}.json"
        for item in journal.glob("*.json"):
            previous = read_state(item)
            if not previous or (item != current and previous.get("delivery_date") != day):
                continue
            if previous["status"] == "accepted":
                receipt(previous)
                log(f"SKIP: mail acceptance already recorded for {previous['batch']}")
                return 0
            if previous["status"] in {"sending", "unknown"}:
                log(f"HOLD: delivery of {previous['batch']} is uncertain; reconcile the mail receipt before retry")
                return 1
        if any(os.path.isfile(os.path.join(STATE, name)) for name in (f"sent_{batch}.json", f"delivered_{day}.json")):
            log(f"SKIP: delivery already recorded for {batch}")
            return 0
        return send_email(prepared, current, day)


def send_email(prepared, journal, day):
    batch, video = prepared["batch"], prepared["video"]
    if not os.path.isfile(video) or prepared.get("director", {}).get("pass") is not True:
        log("ABORT: the approved attachment is missing")
        return 1
    sys.path.insert(0, r"C:\qwen-api")
    import mail_notify
    paper = prepared["paper"]
    subject = f"计算生物学日报 {batch} · {paper['arxiv_id']}"
    body = "\n".join([f"论文：{paper['arxiv_id']}", f"标题：{paper['title']}", f"中文简介：{paper['summary_zh']}",
                      f"视频题名：{prepared['title']}"])
    attempt = {"status": "sending", "batch": batch, "delivery_date": day, "channel": "email",
               "started_at": datetime.now().isoformat(), "title": prepared["title"], "video_path": video,
               "director": prepared["director"], "subject": subject}
    manifest_io.write_manifest_atomic(str(journal), attempt)
    log(f"Send video by email (batch={batch})")
    try:
        mid = mail_notify.send(subject, body, [video])
        if not mid:
            raise RuntimeError("The mail server did not return a receipt")
    except (smtplib.SMTPConnectError, smtplib.SMTPHeloError, smtplib.SMTPAuthenticationError,
            smtplib.SMTPRecipientsRefused, smtplib.SMTPSenderRefused, smtplib.SMTPDataError,
            ConnectionRefusedError) as exc:
        attempt.update(status="rejected", failure=type(exc).__name__)
        manifest_io.write_manifest_atomic(str(journal), attempt)
        log(f"ABORT: mail explicitly rejected ({type(exc).__name__})")
        alert("邮件发送", f"{batch} 的视频投递被拒绝（{type(exc).__name__}），可重新发送。")
        return 1
    except Exception as exc:
        attempt.update(status="unknown", failure=type(exc).__name__)
        manifest_io.write_manifest_atomic(str(journal), attempt)
        log(f"HOLD: mail outcome is unknown ({type(exc).__name__}); no automatic resend")
        alert("邮件发送", f"{batch} 的邮件结果不明确（{type(exc).__name__}），需核对发件记录后再补发。")
        return 1
    attempt.update(status="accepted", message_id=mid, sent_at=datetime.now().isoformat())
    manifest_io.write_manifest_atomic(str(journal), attempt)
    receipt(attempt)
    log("MAIL_SENT id=%s" % mid)
    log("DONE email sent (batch=%s)" % batch)
    return 0


def main_send_only():
    """Morning step: send whatever the nightly run prepared."""
    log("===== cbd-daily send-only start =====")
    path = os.path.join(STATE, "prepared.json")
    today = date.today().isoformat()
    sent_today = os.path.join(STATE, "delivered_%s.json" % today)

    if os.path.exists(sent_today):
        log("SKIP(send-only): sent today already (%s)" % sent_today)
        return 0

    prepared = prepared_for_today(path)
    if not prepared:
        with manifest_io.exclusive_lock(os.path.join(STATE, "generation.lock")) as idle:
            if not idle:
                log("WAIT: morning delivery will be handled when the current generation finishes")
                return 0
        prepared = prepared_for_today(path)
    if not prepared and not os.path.exists(path):
        # 2026-11-19: the old check looked at the last THREE days, so a failed
        # nightly run was silently skipped whenever yesterday happened to have
        # a send record. Only "sent today" or "no paper today" is a valid
        # reason to skip; anything else is a real gap and must alert.
        log_path = os.path.join(LOGS, "%s.log" % today)
        no_paper = False
        failed = False
        if os.path.exists(log_path):
            try:
                with io.open(log_path, encoding="utf-8", errors="replace") as f:
                    text = f.read()
                no_paper = "no paper for %s" % today in text
                failed = ("ABORT:" in text or "pipeline exit=1" in text
                          or "FATAL" in text)
            except OSError:
                pass

        if no_paper:
            log("SKIP(send-only): no paper for today")
            return 0
        if failed:
            log("ABORT(send-only): nightly run failed today and nothing prepared")
            alert("早间补发", "昨晚的每日视频管线失败，今早没有可发送的视频。")
            return 1
        # No log at all is also suspicious: the scheduled task may not have run.
        log("ABORT(send-only): no send record, no prepared.json, no clean skip")
        alert("早间补发", "今天既没有发送记录、没有 prepared.json，也没有「今日无论文」的日志。请检查计划任务是否运行。")
        return 1
    if prepared is None:
        log("ABORT(send-only): prepared.json is stale or its video is missing")
        alert("早间补发", "prepared.json 不是今天生成，或对应视频文件已经不存在；"
                          "为避免重发旧视频，本次没有发送。")
        return 1
    return do_send(prepared)


def write_health_report():
    """Record one summary line for today. Never changes the pipeline result."""
    try:
        r = subprocess.run(
            [PY, "-X", "utf8", os.path.join(ROOT, "daily_report.py"), "today"],
            cwd=ROOT, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=120)
        line = (r.stdout or "").strip()
        if line:
            log("HEALTH %s" % line)
    except Exception as exc:
        log("WARN health report raised: %s: %s" % (type(exc).__name__, exc))


if __name__ == "__main__":
    try:
        code = main()
    except Exception:
        import traceback
        _tb = traceback.format_exc()
        try:
            log("FATAL uncaught exception:\n" + _tb[-1500:])
        except Exception:
            pass
        alert("未处理异常", _tb[-1500:])
        sys.stderr.write(_tb)
        code = 1
    write_health_report()
    sys.exit(code)
