#!/usr/bin/env python3
"""arXiv 日报动态。

读外部 arxiv-push 产出的 daily.json（路径由 ARXIV_DAILY_FILE 指定），
把当天选中的那篇论文写成一条 B站动态发出去。

只用 daily.json 里的真实字段（标题、作者、分类、summary_zh、abs_url），
不额外让模型改写，避免编造。末尾附实验室站点。
"""
import json
import os
import sys
from datetime import datetime

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
os.chdir(BASE_DIR)
sys.path.insert(0, BASE_DIR)

import config
import mirror_watch as mw

STATE_FILE = os.path.join(BASE_DIR, "data", "arxiv_dynamic_log.json")
LOG_FILE = os.path.join(BASE_DIR, "data", "logs", "arxiv_dynamic.log")
DEFAULT_DAILY_FILE = os.environ.get("ARXIV_DAILY_FILE") or "/opt/arxiv-push/daily.json"
DEFAULT_SITE_URL = "https://www.romancohort.cloud"
SUMMARY_MAX = 260


def log(msg):
    line = f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] {msg}"
    print(line, flush=True)
    try:
        os.makedirs(os.path.dirname(LOG_FILE), exist_ok=True)
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass


def load_json(path, default):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def save_json(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def pick_today_item(daily_file, today):
    data = load_json(daily_file, {})
    for it in (data.get("items") or []):
        if str(it.get("date", "")) == today:
            return it
    return None


def build_text(item, site_url):
    title = str(item.get("title", "")).strip()
    authors = str(item.get("authors", "")).strip()
    cats = "、".join(item.get("categories") or [])
    summary = str(item.get("summary_zh") or item.get("abstract") or "").strip()
    if len(summary) > SUMMARY_MAX:
        summary = summary[:SUMMARY_MAX].rstrip() + "……"
    d = str(item.get("date", ""))
    try:
        md = f"{int(d[5:7])}月{int(d[8:10])}日"
    except (ValueError, IndexError):
        md = d

    lines = [
        f"arXiv 今日论文（{md}）",
        "",
        title,
        f"{authors} · {cats}" if cats else authors,
        "",
        summary,
        "",
    ]
    if item.get("abs_url"):
        lines.append(f"原文 {item['abs_url']}")
    if site_url:
        lines.append(site_url)
    return "\n".join(lines).strip()


def main():
    dry_run = "--dry-run" in sys.argv

    cfg = config.get_raw_config()
    if not bool(cfg.get("ARXIV_DYNAMIC_ENABLED", True)):
        log("ARXIV_DYNAMIC_ENABLED=false，跳过")
        return 0

    daily_file = str(cfg.get("ARXIV_DAILY_FILE") or DEFAULT_DAILY_FILE)
    site_url = str(cfg.get("SITE_URL") or DEFAULT_SITE_URL).strip()
    today = datetime.now().strftime("%Y-%m-%d")

    state = load_json(STATE_FILE, [])
    if any(str(s.get("date")) == today for s in state):
        log(f"{today} 已经发过 arXiv 动态，跳过")
        return 0

    item = pick_today_item(daily_file, today)
    if not item:
        log(f"{daily_file} 里没有 {today} 的论文，跳过")
        return 1

    text = build_text(item, site_url)
    if not text:
        log("正文为空，跳过")
        return 1

    log(f"论文 {item.get('arxiv_id')}：{item.get('title', '')[:60]}")
    log(f"正文：\n{text}")

    if dry_run:
        log("--dry-run：不发布")
        return 0

    try:
        dyn_id = mw.publish_verified(text)
    except Exception as e:
        log(f"发布失败：{e}")
        return 1

    state.append({
        "date": today,
        "time": datetime.now().strftime("%H:%M"),
        "arxiv_id": item.get("arxiv_id", ""),
        "title": item.get("title", ""),
        "dyn_id": dyn_id,
    })
    save_json(STATE_FILE, state)
    log(f"已发布 dyn_id={dyn_id}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
