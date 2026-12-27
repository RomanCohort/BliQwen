# -*- coding: utf-8 -*-
"""抖音「今日见闻」采集器 —— 只收文本，不下载视频、不登录、不发评论。

边界（用户明确要求）：
  * 只取公开文本：平台热榜热词 / 作者文案 desc / 公开热评。
  * 不请求视频流、不落盘 mp4、不做 ASR、不写任何评论/回复/点赞。
  * 不内置抖音协议逆向与签名；内容详情接口要 UIFID_TEMP（页面 JS 签名器），
    裸 HTTP 会被 ArgusSecurityPlugin 挡住，所以这里只走游客可读的热榜接口。

为什么写独立 spool 而不是 watch_log.json：
  Proactive.py 是常驻进程、内存里持有 watch_log 副本并整体覆写，
  外部脚本直接写会被它盖掉。这里写 data/glimpse_inbox.jsonl，
  由 ai.py 的消化层在读取时合并（见 load_glimpse_entries）。

用法：
  python douyin_glimpse.py pull-hot                 # 拉热榜热词（游客，纯文本）
  python douyin_glimpse.py pull-hot --dry-run       # 只看不写
  python douyin_glimpse.py ingest --file items.json
  python douyin_glimpse.py ingest --stdin
  python douyin_glimpse.py show
  python douyin_glimpse.py clear

输入 JSON 支持三种形态：
  [ {...}, {...} ] / {"items": [...]} / {"aweme_list": [...]}
每条记录字段：
  aweme_id / content_id   必填，去重键
  desc / description      作者文案
  title                   标题（缺省取 desc 首行）
  author / nickname / up_name  作者名
  comments / hot_comments 热评，可为字符串数组或 [{"text": "..."}]
  time                    "YYYY-MM-DD HH:MM"，缺省用导入时刻
"""
from __future__ import unicode_literals

import argparse
import io
import json
import os
import shutil
import sys
import time
from datetime import datetime

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
SPOOL_FILE = os.path.join(BASE_DIR, "data", "glimpse_inbox.jsonl")
PLATFORM = "douyin"
MAX_TEXT = 400
MAX_COMMENTS = 3
MAX_COMMENT_LEN = 100
SPOOL_CAP = 2000

HOT_URL = "https://www.douyin.com/aweme/v1/web/hot/search/list/"
HOT_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
          "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36")


def _now_str():
    return datetime.now().strftime("%Y-%m-%d %H:%M")


def _as_text_list(value):
    """把热评字段归一成字符串数组；不认识的形状返回空列表。"""
    out = []
    if not value:
        return out
    if isinstance(value, str):
        return [value.strip()] if value.strip() else out
    if not isinstance(value, (list, tuple)):
        return out
    for item in value:
        if isinstance(item, str):
            t = item.strip()
        elif isinstance(item, dict):
            t = str(item.get("text") or item.get("content") or "").strip()
        else:
            t = ""
        if t:
            out.append(t[:MAX_COMMENT_LEN])
        if len(out) >= MAX_COMMENTS:
            break
    return out


def normalize_item(raw, fallback_time=None):
    """把外部记录归一成 glimpse 条目；无效（无ID或无文本）返回 None。"""
    if not isinstance(raw, dict):
        return None
    cid = str(raw.get("content_id") or raw.get("aweme_id") or "").strip()
    if not cid:
        return None

    desc = str(raw.get("desc") or raw.get("description") or "").strip()
    comments = _as_text_list(raw.get("hot_comments") or raw.get("comments"))
    if not desc and not comments:
        return None

    title = str(raw.get("title") or "").strip()
    if not title:
        title = desc.split("\n")[0].strip()[:60] or ("抖音视频 " + cid[-8:])
    author = str(raw.get("up_name") or raw.get("author") or raw.get("nickname")
                 or "").strip()

    return {
        "platform": PLATFORM,
        "content_id": cid,
        "time": str(raw.get("time") or fallback_time or _now_str())[:16],
        "title": title[:120],
        "up_name": author[:60],
        "desc": desc[:MAX_TEXT],
        "hot_comments": comments,
        "source": str(raw.get("source") or "external")[:40],
    }


def normalize_hot_item(raw, day, fallback_time):
    """把热榜热词归一成 glimpse 条目。

    content_id 带日期，所以同一话题不同天各算一条（见闻本来就该按天记）。
    source="hot" 让渲染层用「热榜话题」措辞，不冒充作者文案。
    """
    if not isinstance(raw, dict):
        return None
    word = str(raw.get("word") or "").strip()
    sid = str(raw.get("sentence_id") or raw.get("group_id") or "").strip()
    if not word or not sid:
        return None
    try:
        pos = int(raw.get("position") or 0)
    except Exception:
        pos = 0
    try:
        hot_value = int(raw.get("hot_value") or 0)
    except Exception:
        hot_value = 0
    try:
        video_count = int(raw.get("video_count") or 0)
    except Exception:
        video_count = 0

    return {
        "platform": PLATFORM,
        "content_id": "hot:%s:%s" % (day, sid),
        "time": str(fallback_time or _now_str())[:16],
        "title": ("热榜第%s位：%s" % (pos or "-", word))[:120],
        "up_name": "抖音热榜",
        "desc": word[:MAX_TEXT],
        "hot_comments": [],
        "source": "hot",
        "hot_value": hot_value,
        "position": pos,
        "video_count": video_count,
    }


def fetch_hot_words(limit=20, timeout=10):
    """游客身份拉热榜热词；只用 stdlib，返回 word_list 里的 dict 列表。"""
    import urllib.request
    req = urllib.request.Request(HOT_URL, headers={
        "User-Agent": HOT_UA,
        "Referer": "https://www.douyin.com/",
        "Accept": "application/json, text/plain, */*",
    })
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        body = resp.read().decode("utf-8", "replace")
    data = json.loads(body)
    words = (data.get("data") or {}).get("word_list") or []
    return [w for w in words[:limit] if isinstance(w, dict)]


def extract_items(payload):
    """从三种输入形态里取出记录数组。"""
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        for key in ("items", "aweme_list", "data", "word_list"):
            v = payload.get(key)
            if isinstance(v, list):
                return v
    return []


def read_spool():
    """读出 spool 里所有有效条目；坏行跳过。"""
    items = []
    if not os.path.exists(SPOOL_FILE):
        return items
    with io.open(SPOOL_FILE, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except Exception:
                continue
            if isinstance(obj, dict) and obj.get("platform") == PLATFORM:
                items.append(obj)
    return items


def load_glimpse_entries():
    """给 ai.py 用：返回合并去重后的 glimpse 条目（按 content_id 保留最新）。

    这是唯一的跨模块接口，不 import ai.py，避免循环依赖。
    """
    seen = {}
    for item in read_spool():
        cid = str(item.get("content_id") or "")
        if cid:
            seen[cid] = item
    return list(seen.values())


def append_spool(items):
    """追加写入（append-only），返回 (新增, 重复)。"""
    existing = set()
    for it in read_spool():
        existing.add(str(it.get("content_id") or ""))
    directory = os.path.dirname(SPOOL_FILE)
    if not os.path.isdir(directory):
        os.makedirs(directory)
    added = 0
    dup = 0
    with io.open(SPOOL_FILE, "a", encoding="utf-8") as f:
        for it in items:
            cid = str(it.get("content_id") or "")
            if not cid or cid in existing:
                dup += 1
                continue
            f.write(json.dumps(it, ensure_ascii=False) + "\n")
            existing.add(cid)
            added += 1
    _cap_spool()
    return added, dup


def _cap_spool():
    """spool 封顶，防止外部采集器失控把磁盘写满。"""
    items = read_spool()
    if len(items) <= SPOOL_CAP:
        return
    keep = items[-SPOOL_CAP:]
    tmp = SPOOL_FILE + ".tmp"
    with io.open(tmp, "w", encoding="utf-8") as f:
        for it in keep:
            f.write(json.dumps(it, ensure_ascii=False) + "\n")
    os.replace(tmp, SPOOL_FILE)


def cmd_pull_hot(args):
    """拉热榜并写进 spool。失败不写、返回非零，交给 systemd 记录。"""
    day = datetime.now().strftime("%Y-%m-%d")
    now = _now_str()
    words = []
    last_err = None
    for attempt in range(3):
        try:
            words = fetch_hot_words(limit=args.limit, timeout=args.timeout)
            break
        except Exception as e:
            last_err = e
            if attempt < 2:
                time.sleep(2 * (attempt + 1))
    if not words:
        print("热榜拉取失败（重试3次）：%s: %s"
              % (type(last_err).__name__ if last_err else "空", last_err or ""))
        return 1
    if not words:
        print("热榜返回为空（接口变更或被风控），未写入 spool")
        return 1

    norm = [n for n in (normalize_hot_item(w, day, now) for w in words) if n]
    if not norm:
        print("热榜条目全部无效，未写入 spool")
        return 1

    if args.dry_run:
        print("[dry-run] 拉到 %d 条，有效 %d 条，未写入" % (len(words), len(norm)))
        for n in norm[:5]:
            print("  %s | %s | 热度 %s" % (n["content_id"], n["desc"], n["hot_value"]))
        return 0

    added, dup = append_spool(norm)
    print("热榜 %d 条 | 有效 %d | 新增 %d | 重复 %d | spool 现有 %d 条"
          % (len(words), len(norm), added, dup, len(read_spool())))
    return 0


def cmd_ingest(args):
    if args.stdin:
        raw = sys.stdin.read()
    else:
        with io.open(args.file, "r", encoding="utf-8") as f:
            raw = f.read()
    if not raw.strip():
        print("输入为空，未导入")
        return 1
    try:
        payload = json.loads(raw)
    except Exception as e:
        print("JSON 解析失败: %s" % e)
        return 1

    raw_items = extract_items(payload)
    now = _now_str()
    norm = []
    invalid = 0
    for r in raw_items:
        n = normalize_item(r, fallback_time=now)
        if n is None:
            invalid += 1
        else:
            norm.append(n)
    added, dup = append_spool(norm)
    print("输入 %d 条 | 有效 %d | 无效(无ID/无文本) %d | 新增 %d | 重复 %d"
          % (len(raw_items), len(norm), invalid, added, dup))
    print("spool 现有 %d 条" % len(read_spool()))
    return 0


def cmd_show(args):
    items = read_spool()
    print("spool: %s" % SPOOL_FILE)
    print("条目数: %d（上限 %d）" % (len(items), SPOOL_CAP))
    for it in items[-args.limit:]:
        print("  %s | %s | %s | 文案:%d字 热评:%d"
              % (it.get("time"), it.get("content_id"),
                 str(it.get("title"))[:32], len(it.get("desc") or ""),
                 len(it.get("hot_comments") or [])))
    return 0


def cmd_clear(args):
    if not os.path.exists(SPOOL_FILE):
        print("spool 不存在，无需清空")
        return 0
    bak = SPOOL_FILE + ".bak-" + time.strftime("%Y%m%d-%H%M%S")
    shutil.copy2(SPOOL_FILE, bak)
    os.remove(SPOOL_FILE)
    print("已清空，备份: %s" % bak)
    return 0


def main():
    p = argparse.ArgumentParser(description="抖音今日见闻采集器（只收文本）")
    sub = p.add_subparsers(dest="cmd")

    ph = sub.add_parser("pull-hot", help="拉取抖音热榜热词（游客、纯文本、无需浏览器）")
    ph.add_argument("--limit", type=int, default=20, help="取前 N 条热词")
    ph.add_argument("--timeout", type=float, default=10, help="HTTP 超时秒数")
    ph.add_argument("--dry-run", action="store_true", help="只查看不写入")
    ph.set_defaults(func=cmd_pull_hot)

    ing = sub.add_parser("ingest", help="导入外部采集到的文本记录")
    g = ing.add_mutually_exclusive_group(required=True)
    g.add_argument("--file", help="JSON 文件路径")
    g.add_argument("--stdin", action="store_true", help="从标准输入读 JSON")
    ing.set_defaults(func=cmd_ingest)

    sh = sub.add_parser("show", help="查看 spool 内容")
    sh.add_argument("--limit", type=int, default=20)
    sh.set_defaults(func=cmd_show)

    cl = sub.add_parser("clear", help="清空 spool（自动备份）")
    cl.set_defaults(func=cmd_clear)

    args = p.parse_args()
    if not getattr(args, "func", None):
        p.print_help()
        return 2
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
