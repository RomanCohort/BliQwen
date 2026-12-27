#!/usr/bin/env python3
"""B站账号每日复盘 v2：完整采集 → 分视频摘要 → 全局分析 → 报告 + 待办。

数据完整度：
  视频  标题/简介/标签/分区/时长/发布时间 + 播放/赞/币/藏/转/评/弹幕
  评论  全部分页拉取（每视频上限 MAX_COMMENTS），带作者、点赞、楼中楼数
  账号  粉丝数、关注数
  动态  最近 20 条，含点赞/评论数

分析分两级（避免上下文爆炸又不丢信息）：
  一、有评论的视频逐个摘要（主题/问题/情绪）
  二、摘要 + 全局统计 + 增量 → 全局建议

用法:
    .venv/bin/python daily_review.py
    .venv/bin/python daily_review.py --dry-run
"""
from __future__ import annotations

import datetime
import json
import os
import sys
import time
import urllib.parse
import urllib.request

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)

import strategies as strat

DATA = os.path.join(ROOT, "data")
REVIEW_DIR = os.path.join(DATA, "daily_review")
SNAP_DIR = os.path.join(REVIEW_DIR, "snapshots")
REPORT_DIR = os.path.join(REVIEW_DIR, "reports")
TASK_DIR = os.path.join(REVIEW_DIR, "tasks")

# 主模型：本地 8095 Qwen4（经 8096 精确转发，免费，走服务器反向隧道）
LLM_URL = os.environ.get("REVIEW_LLM_URL", "http://127.0.0.1:8096/v1/chat/completions")
LLM_MODEL = os.environ.get("REVIEW_LLM_MODEL", "qwen4")
# 兜底：DeepSeek chat（便宜版，非思考）
FALLBACK_URL = "https://api.deepseek.com/v1/chat/completions"
FALLBACK_MODEL = "deepseek-chat"

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0 Safari/537.36")

VIDEO_LIMIT = 20
MAX_COMMENTS = 100      # 每个视频最多拉多少条主评论
COMMENT_PAGES = 5       # 分页次数（每页 49）
REQUEST_GAP = 0.6       # 请求间隔，避免风控


def _mkdirs() -> None:
    for d in (SNAP_DIR, REPORT_DIR, TASK_DIR):
        os.makedirs(d, exist_ok=True)


def load_config() -> dict:
    with open(os.path.join(ROOT, "config.json"), encoding="utf-8") as f:
        return json.load(f)


def cookie_str(cfg: dict) -> str:
    return "SESSDATA=%s; bili_jct=%s; DedeUserID=%s" % (
        cfg.get("SESSDATA", ""), cfg.get("BILI_JCT", ""), cfg.get("DEDE_USER_ID", ""))


def http_json(url: str, cookie: str, referer: str = "https://www.bilibili.com/",
              timeout: int = 20) -> dict:
    req = urllib.request.Request(url, headers={
        "User-Agent": UA, "Referer": referer, "Cookie": cookie})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)


# ---------- 采集 ----------

def fetch_follower(cfg: dict, ck: str) -> dict:
    d = http_json("https://api.bilibili.com/x/relation/stat?vmid=%d"
                  % cfg["OWNER_MID"], ck)
    data = d.get("data") or {}
    return {"follower": data.get("follower"), "following": data.get("following")}


def fetch_insights(cfg: dict, ck: str) -> dict:
    """主动评论表现：msgfeed/like 的评论获赞、动态获赞、Top 评论；msgfeed/reply 的回复数。"""
    out = {"comment_likes": 0, "dynamic_likes": 0, "video_likes": 0,
           "top_comments": [], "reply_count": 0, "error": None}
    try:
        req = urllib.request.Request(
            "https://api.bilibili.com/x/msgfeed/like?build=0&mobi_app=web",
            headers={"User-Agent": UA, "Cookie": ck,
                     "Referer": "https://message.bilibili.com/"})
        d = json.load(urllib.request.urlopen(req, timeout=20))
        items = (((d.get("data") or {}).get("total") or {}).get("items")) or []
        for it in items:
            b = it.get("item") or {}
            n = len(it.get("users") or [])
            biz = b.get("business") or b.get("type") or ""
            if biz == "评论":
                out["comment_likes"] += n
                out["top_comments"].append({
                    "likes": n, "text": (b.get("title") or "")[:100],
                    "uri": (b.get("uri") or "")})
            elif biz == "动态":
                out["dynamic_likes"] += n
            elif biz == "视频":
                out["video_likes"] += n
        out["top_comments"].sort(key=lambda x: -x["likes"])
        out["top_comments"] = out["top_comments"][:5]
    except Exception as e:
        out["error"] = "like: " + str(e)[:120]
    try:
        req = urllib.request.Request(
            "https://api.bilibili.com/x/msgfeed/reply?build=0&mobi_app=web",
            headers={"User-Agent": UA, "Cookie": ck,
                     "Referer": "https://message.bilibili.com/"})
        d = json.load(urllib.request.urlopen(req, timeout=20))
        out["reply_count"] = len(((d.get("data") or {}).get("items")) or [])
    except Exception as e:
        out["error"] = (out["error"] or "") + " reply: " + str(e)[:100]
    return out


def fetch_dynamics(cfg: dict, ck: str, limit: int = 20) -> list[dict]:
    import bili_search_cli as b
    img, sub = b.get_wbi_keys(ck)
    params = {"host_mid": cfg["OWNER_MID"], "offset": "", "timezone_offset": -480,
              "platform": "web", "features": "itemOpusStyle"}
    params = b.sign(params, img, sub)
    url = ("https://api.bilibili.com/x/polymer/web-dynamic/v1/feed/space?"
           + urllib.parse.urlencode(params))
    d = http_json(url, ck, "https://space.bilibili.com/%s/dynamic" % cfg["OWNER_MID"])
    items = ((d.get("data") or {}).get("items")) or []
    out = []
    for it in items[:limit]:
        mod = it.get("modules") or {}
        stat = mod.get("module_stat") or {}
        desc = ((mod.get("module_dynamic") or {}).get("desc") or {}).get("text") or ""
        out.append({
            "type": it.get("type"),
            "text": (desc or "")[:300],
            "like": (stat.get("like") or {}).get("count", 0),
            "comment": (stat.get("comment") or {}).get("count", 0),
            "forward": (stat.get("forward") or {}).get("count", 0),
        })
    return out


def fetch_video_list(cfg: dict, ck: str, limit: int = VIDEO_LIMIT) -> list[dict]:
    import bili_search_cli as b
    img, sub = b.get_wbi_keys(ck)
    params = {"mid": cfg["OWNER_MID"], "pn": 1, "ps": limit, "order": "pubdate"}
    params = b.sign(params, img, sub)
    url = ("https://api.bilibili.com/x/space/wbi/arc/search?"
           + urllib.parse.urlencode(params))
    d = http_json(url, ck, "https://space.bilibili.com/")
    if d.get("code") != 0:
        raise RuntimeError("arc/search failed: %s %s" % (d.get("code"), d.get("message")))
    return ((d.get("data") or {}).get("list") or {}).get("vlist") or []


def fetch_video_stat(bvid: str, ck: str) -> dict:
    d = http_json("https://api.bilibili.com/x/web-interface/view?bvid=" + bvid, ck)
    data = d.get("data") or {}
    st = data.get("stat") or {}
    return {
        "bvid": bvid, "aid": data.get("aid"), "title": data.get("title"),
        "desc": (data.get("desc") or "")[:500], "tname": data.get("tname"),
        "duration": data.get("duration"), "pubdate": data.get("pubdate"),
        "cids": data.get("cid"),
        "view": st.get("view", 0), "like": st.get("like", 0), "coin": st.get("coin", 0),
        "favorite": st.get("favorite", 0), "share": st.get("share", 0),
        "reply": st.get("reply", 0), "danmaku": st.get("danmaku", 0),
    }


def fetch_tags(bvid: str, ck: str) -> list[str]:
    try:
        d = http_json("https://api.bilibili.com/x/tag/archive/tags?bvid=" + bvid, ck)
        return [x.get("tag_name") for x in (d.get("data") or [])][:12]
    except Exception:
        return []


def fetch_sub_replies(aid: int, root_rpid: int, cfg: dict, ck: str,
                      limit: int = 5) -> list[dict]:
    """拉一条主评论下的楼中楼。"""
    url = ("https://api.bilibili.com/x/v2/reply/reply?oid=%d&type=1&root=%d&pn=1&ps=%d"
           % (aid, root_rpid, max(limit, 10)))
    try:
        d = http_json(url, ck, "https://www.bilibili.com/")
        if d.get("code") != 0:
            return []
        subs = ((d.get("data") or {}).get("replies")) or []
        out = []
        for x in subs[:limit]:
            m = x.get("member") or {}
            c = x.get("content") or {}
            out.append({
                "user": m.get("uname"),
                "is_owner": m.get("mid") == cfg.get("OWNER_MID"),
                "text": (c.get("message") or "")[:300],
                "like": x.get("like", 0),
            })
        return out
    except Exception:
        return []


def fetch_all_comments(aid: int, cfg: dict, ck: str) -> list[dict]:
    """WBI 签名分页，拉全主评论 + 每视频前 15 个热门主楼下的楼中楼。"""
    import bili_search_cli as b
    img, sub = b.get_wbi_keys(ck)
    out, seen, sub_budget = [], set(), 15
    for pn in range(1, COMMENT_PAGES + 1):
        params = {"oid": aid, "type": 1, "mode": 3, "plat": 1,
                  "web_location": 1315875, "pn": pn, "ps": 49}
        params = b.sign(params, img, sub)
        url = ("https://api.bilibili.com/x/v2/reply/wbi/main?"
               + urllib.parse.urlencode(params))
        try:
            d = http_json(url, ck, "https://www.bilibili.com/")
        except Exception:
            break
        if d.get("code") != 0:
            break
        reps = ((d.get("data") or {}).get("replies")) or []
        if not reps:
            break
        for r in reps:
            rpid = r.get("rpid")
            if rpid in seen:
                continue
            seen.add(rpid)
            m = r.get("member") or {}
            c = r.get("content") or {}
            item = {
                "rpid": rpid, "user": m.get("uname"),
                "is_owner": m.get("mid") == cfg.get("OWNER_MID"),
                "text": (c.get("message") or "")[:300],
                "like": r.get("like", 0), "ctime": r.get("ctime"),
                "sub_count": r.get("rcount", 0), "replies": [],
            }
            if r.get("rcount", 0) > 0 and sub_budget > 0:
                item["replies"] = fetch_sub_replies(aid, rpid, cfg, ck)
                sub_budget -= 1
                time.sleep(REQUEST_GAP)
            out.append(item)
            if len(out) >= MAX_COMMENTS:
                break
        if len(out) >= MAX_COMMENTS:
            break
        time.sleep(REQUEST_GAP)
    return out


def collect(cfg: dict) -> dict:
    ck = cookie_str(cfg)
    account = fetch_follower(cfg, ck)
    time.sleep(REQUEST_GAP)
    insights = fetch_insights(cfg, ck)
    time.sleep(REQUEST_GAP)
    try:
        dynamics = fetch_dynamics(cfg, ck)
    except Exception as e:
        dynamics = [{"error": str(e)[:150]}]
    videos = fetch_video_list(cfg, ck)
    out = []
    for v in videos:
        bvid = v.get("bvid")
        if not bvid:
            continue
        try:
            stat = fetch_video_stat(bvid, ck)
            time.sleep(REQUEST_GAP)
            stat["tags"] = fetch_tags(bvid, ck)
            time.sleep(REQUEST_GAP)
            comments = fetch_all_comments(stat["aid"], cfg, ck) if stat.get("aid") else []
        except Exception as e:
            out.append({"stat": {"bvid": bvid, "title": v.get("title")},
                        "error": str(e)[:200]})
            continue
        out.append({"stat": stat, "comments": comments})
    return {"account": account, "insights": insights,
            "dynamics": dynamics, "videos": out}


# ---------- 快照 diff ----------

def _yesterday() -> str:
    return (datetime.date.today() - datetime.timedelta(days=1)).isoformat()


def compute_delta(today: dict) -> dict:
    prev_path = os.path.join(SNAP_DIR, _yesterday() + ".json")
    if not os.path.exists(prev_path):
        return {"prev_snapshot": None, "deltas": [], "account_delta": None}
    with open(prev_path, encoding="utf-8") as f:
        prev = json.load(f)
    prev_map = {}
    for item in prev.get("videos", []):
        st = item.get("stat") or {}
        if st.get("bvid"):
            prev_map[st["bvid"]] = st
    deltas = []
    for item in today.get("videos", []):
        st = item.get("stat") or {}
        bvid = st.get("bvid")
        if not bvid or bvid not in prev_map:
            continue
        p = prev_map[bvid]
        deltas.append({
            "bvid": bvid, "title": st.get("title"),
            "d_view": st.get("view", 0) - p.get("view", 0),
            "d_like": st.get("like", 0) - p.get("like", 0),
            "d_favorite": st.get("favorite", 0) - p.get("favorite", 0),
            "d_reply": st.get("reply", 0) - p.get("reply", 0),
        })
    acc_delta = None
    pa = prev.get("account") or {}
    ta = today.get("account") or {}
    if pa.get("follower") is not None and ta.get("follower") is not None:
        acc_delta = ta["follower"] - pa["follower"]
    return {"prev_snapshot": _yesterday(), "deltas": deltas, "account_delta": acc_delta}


# ---------- DeepSeek ----------

def load_deepseek_key() -> str:
    key = os.environ.get("REVIEW_DEEPSEEK_KEY", "")
    if key:
        return key
    p = os.path.join(ROOT, ".review_env")
    if os.path.exists(p):
        for line in open(p, encoding="utf-8"):
            if line.strip().startswith("DEEPSEEK_API_KEY="):
                return line.strip().split("=", 1)[1]
    raise RuntimeError("没有 DeepSeek key：设置 REVIEW_DEEPSEEK_KEY 或写 .review_env")


def _call_llm(url: str, model: str, messages: list[dict], want_json: bool,
              timeout: int, key: str = "", enable_thinking: bool = False) -> str:
    body = {"model": model, "messages": messages, "temperature": 0.25}
    if want_json:
        body["response_format"] = {"type": "json_object"}
    if enable_thinking:
        body["chat_template_kwargs"] = {"enable_thinking": True}
    headers = {"Content-Type": "application/json"}
    if key:
        headers["Authorization"] = "Bearer " + key
    req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"),
                                 headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        resp = json.load(r)
    return resp["choices"][0]["message"]["content"]


def _ds(messages: list[dict], want_json: bool = True, timeout: int = 300) -> str:
    """本地 Qwen4（开 thinking）优先；失败则 DeepSeek chat 兜底。"""
    try:
        out = _call_llm(LLM_URL, LLM_MODEL, messages, want_json, timeout,
                        enable_thinking=True)
        if want_json:
            json.loads(out)  # 提前校验，格式坏就走兜底
        return out
    except Exception as local_err:
        print("  本地模型失败(%s)，切 DeepSeek 兜底" % type(local_err).__name__)
        key = load_deepseek_key()
        out = _call_llm(FALLBACK_URL, FALLBACK_MODEL, messages, want_json,
                        timeout, key)
        return out


VIDEO_SUMMARY_SYSTEM = """你在分析 B站一个视频的观众反馈。账号是「35B小千千」，发 AI/生信/科研向视频。
只基于给的评论和元数据，不要编造。输出 JSON：
{"themes": ["观众在讨论什么（最多4条，每条不超过40字）"],
 "issues": ["观众提出的质疑/困惑/不满（没有就空数组）"],
 "sentiment": "overall|positive|mixed|negative 之一",
 "notable": "最值得注意的一条评论或现象（一句话）"}"""


def summarize_video(item: dict) -> dict:
    st = item.get("stat") or {}
    comments = item.get("comments") or []
    L = ["视频：%s" % st.get("title"), "简介：%s" % (st.get("desc") or "（无）"),
         "标签：%s" % "、".join(st.get("tags") or []),
         "数据：播放 %s 赞 %s 币 %s 藏 %s 评论 %s 弹幕 %s"
         % (st.get("view"), st.get("like"), st.get("coin"), st.get("favorite"),
            st.get("reply"), st.get("danmaku")), "", "评论："]
    for c in comments[:60]:
        L.append("- [%s|赞%s] %s: %s"
                 % ("UP" if c.get("is_owner") else "观众", c.get("like"),
                    c.get("user"), c.get("text")))
        for sub in (c.get("replies") or [])[:5]:
            L.append("    └[%s] %s: %s"
                     % ("UP" if sub.get("is_owner") else "观众",
                        sub.get("user"), sub.get("text")))
    try:
        return json.loads(_ds([
            {"role": "system", "content": VIDEO_SUMMARY_SYSTEM},
            {"role": "user", "content": "\n".join(L)}], timeout=90))
    except Exception as e:
        return {"error": str(e)[:150]}


GLOBAL_SYSTEM = """你是 B站账号「35B小千千」的数据分析师。账号发 AI/生信/科研向视频，
主角是 AI 角色 Occamy，观众关注她这个人多于论文本身。
你会拿到：账号总量与增量、每个视频的数据与观众反馈摘要、最近动态。
输出会成为两个执行者的任务：Occamy（内容策略/评论策略/自己表达提示词微调）、Qwen4（工具/可视化模板）。

要求：
1. 只用给的数据，不编造。注意 24h 增量与互动率（赞+币+藏+评论/播放），不要只看总量。
2. 归纳跨视频的模式（哪类选题/哪类结构奏效），不要只逐条复述。
3. 建议具体可执行，最多 4 条，标注 risk（low=纯内容, medium=改提示词, high=改代码/自动回复）。
4. **主动评论是主战场**。历史数据：账号收到的赞 80% 来自 Occamy 在别人视频下的评论，
   而不是自制视频。评论覆盖足球/动画/影视/历史/财经等与主业无关的领域也照样得赞。
   所以 comment_strategy 的优先级高于 video_strategy；要分析「哪些领域/话题/语气」的评论容易得赞。
5. **不要把人设互动当成低价值**，禁止产出「把闲聊引向技术讨论」「减少人设比例」这类动作。
6. 如果数据显示问题出在「内容方向本身」，直接指出来并给换方向的建议。
7. 评论风格种群（A/B/C）是进化实验：根据各风格的平均赞/条，判断本周该主推哪个。
   样本不足时说明需要更多数据；样本足够且某风格明显更差时，建议淘汰。
输出 JSON：
{"data_summary":"2-3句","patterns":["跨视频规律，最多3条"],
 "feedback_themes":["观众整体在关心什么，最多3条"],
 "week_style":"A|B|C 之一，本周主推的评论风格",
 "style_reason":"为什么选它（一句话，引用数据）",
 "retire_style":"要淘汰的风格 id，或空字符串",
 "suggestions":[{"target":"occamy|qwen4","type":"video_strategy|comment_strategy|prompt_tweak|tool|template","detail":"","expected":"","risk":"low|medium|high"}]}"""


def analyze_global(today: dict, delta: dict, summaries: dict, prev_tasks: list[dict]) -> dict:
    L = ["账号：粉丝 %s（昨日变化 %s），关注 %s"
         % ((today.get("account") or {}).get("follower"),
            delta.get("account_delta"), (today.get("account") or {}).get("following")), ""]
    ins = today.get("insights") or {}
    L.append("## 主动评论表现（最近收到的赞/回复）")
    L.append("- 评论获赞 %s，动态获赞 %s，视频获赞 %s，收到回复 %s 条"
             % (ins.get("comment_likes"), ins.get("dynamic_likes"),
                ins.get("video_likes"), ins.get("reply_count")))
    for tc in (ins.get("top_comments") or [])[:5]:
        L.append("- +%d赞 | %s" % (tc.get("likes"), (tc.get("text") or "")[:80]))
    L.append("")
    L.append("## 视频数据")
    dmap = {d["bvid"]: d for d in delta.get("deltas", [])}
    for item in today.get("videos", []):
        st = item.get("stat") or {}
        if not st.get("bvid"):
            continue
        d = dmap.get(st["bvid"], {})
        v = max(st.get("view", 1), 1)
        eng = 100.0 * (st.get("like", 0) + st.get("coin", 0)
                       + st.get("favorite", 0) + st.get("reply", 0)) / v
        L.append("- %s | %s | 播放%s(+%s) 赞%s 币%s 藏%s 评%s | 互动率%.2f%%"
                 % (st["bvid"], (st.get("title") or "")[:36], st.get("view"),
                    d.get("d_view", "?"), st.get("like"), st.get("coin"),
                    st.get("favorite"), st.get("reply"), eng))
    L.append("")
    L.append("## 每个有评论视频的观众反馈摘要")
    for bvid, s in summaries.items():
        L.append("### %s" % bvid)
        L.append(json.dumps(s, ensure_ascii=False))
    L.append("")
    L.append("## 最近动态（点赞/评论/转发）")
    for dy in today.get("dynamics", [])[:12]:
        if dy.get("error"):
            continue
        L.append("- [%s] 赞%s 评%s 转%s | %s"
                 % (dy.get("type"), dy.get("like"), dy.get("comment"),
                    dy.get("forward"), (dy.get("text") or "")[:60]))
    st = strat.load()
    L.append("")
    L.append("## 评论风格种群（CORAL 式选择）")
    L.append(strat.summary_text(st))
    L.append("")
    L.append("## 已沉淀的评论技能")
    L.append("comment-5star skill 已整理出四种高赞句式（极端数据+拟人吐槽 / 短句评判+反问收尾 / "
             "锁定最小细节避开宏大叙事 / 划定分工抛回观众），路径 "
             + os.environ.get("COMMENT_SKILL_FILE", "<COMMENT_SKILL_FILE>") + "。建议时可直接引用句式。")
    if prev_tasks:
        L.append("")
        L.append("## 昨天给出的建议（判断是否有效）")
        for t in prev_tasks:
            L.append("- [%s/%s] %s" % (t.get("target"), t.get("type"),
                                       (t.get("detail") or "")[:120]))
    return json.loads(_ds([
        {"role": "system", "content": GLOBAL_SYSTEM},
        {"role": "user", "content": "\n".join(L)}], timeout=150))


# ---------- 输出 ----------

def record_attempts(date_str: str, today: dict, style_id: str) -> int:
    """把今天的评论表现记成 attempts 链：一条评论 = 一次尝试，带风格和赞数。"""
    path = os.path.join(REVIEW_DIR, "attempts.jsonl")
    ins = today.get("insights") or {}
    rows = []
    for tc in (ins.get("top_comments") or []):
        rows.append({"date": date_str, "kind": "comment", "style": style_id,
                     "likes": tc.get("likes"),
                     "text": (tc.get("text") or "")[:120],
                     "uri": tc.get("uri")})
    if rows:
        with open(path, "a", encoding="utf-8") as f:
            for r in rows:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")
    return len(rows)


def render_markdown(date_str: str, today: dict, delta: dict, report: dict) -> str:
    L = ["# B站日报 %s" % date_str, ""]
    acc_d = delta.get("account_delta")
    acc_txt = "首日无对比" if acc_d is None else ("%+d" % acc_d)
    L.append("粉丝 **%s**（变化 %s）"
             % ((today.get("account") or {}).get("follower"), acc_txt))
    L.append("")
    L.append("## 数据总结")
    L.append(report.get("data_summary", ""))
    L.append("")
    ins = today.get("insights") or {}
    L.append("## 主动评论（主战场）")
    L.append("评论获赞 **%s** ｜ 动态获赞 %s ｜ 收到回复 %s 条"
             % (ins.get("comment_likes"), ins.get("dynamic_likes"),
                ins.get("reply_count")))
    for tc in (ins.get("top_comments") or [])[:5]:
        L.append("- +%d赞 ｜ %s" % (tc.get("likes"), (tc.get("text") or "")[:70]))
    L.append("")
    L.append("## 跨视频规律")
    for p in report.get("patterns", []):
        L.append("- " + p)
    L.append("")
    L.append("## 观众在说什么")
    for t in report.get("feedback_themes", []):
        L.append("- " + t)
    L.append("")
    L.append("## 建议")
    for i, s in enumerate(report.get("suggestions", []), 1):
        L.append("%d. **[%s/%s/%s]** %s（预期：%s）"
                 % (i, s.get("target"), s.get("type"), s.get("risk"),
                    s.get("detail"), s.get("expected")))
    L.append("")
    L.append("## 数据明细")
    dmap = {d["bvid"]: d for d in delta.get("deltas", [])}
    for item in today.get("videos", []):
        st = item.get("stat") or {}
        if not st.get("bvid"):
            continue
        d = dmap.get(st["bvid"], {})
        L.append("- %s | 播放 %s (+%s) | 赞 %s (+%s) | 评论 %s"
                 % ((st.get("title") or "")[:34], st.get("view"),
                    d.get("d_view", "?"), st.get("like"),
                    d.get("d_like", "?"), st.get("reply")))
    return "\n".join(L)


def main() -> int:
    _mkdirs()
    dry = "--dry-run" in sys.argv
    date_str = datetime.date.today().isoformat()

    cfg = load_config()
    today = collect(cfg)
    with open(os.path.join(SNAP_DIR, date_str + ".json"), "w", encoding="utf-8") as f:
        json.dump(today, f, ensure_ascii=False, indent=1)
    delta = compute_delta(today)
    print("采集完成：%d 视频，粉丝 %s，动态 %d 条，评论 %d 条"
          % (len(today["videos"]), (today.get("account") or {}).get("follower"),
             len(today.get("dynamics", [])),
             sum(len(v.get("comments") or []) for v in today["videos"])))

    if dry:
        return 0

    # 阶段一：有评论的视频逐个摘要
    summaries = {}
    for item in today["videos"]:
        if item.get("comments"):
            bvid = (item.get("stat") or {}).get("bvid")
            summaries[bvid] = summarize_video(item)
            print("  摘要 %s: %d 条评论" % (bvid, len(item["comments"])))

    # 阶段二：全局
    prev_path = os.path.join(TASK_DIR, _yesterday() + ".json")
    prev_tasks = []
    if os.path.exists(prev_path):
        with open(prev_path, encoding="utf-8") as f:
            prev_tasks = json.load(f).get("suggestions", [])
    report = analyze_global(today, delta, summaries, prev_tasks)

    with open(os.path.join(REPORT_DIR, date_str + ".json"), "w", encoding="utf-8") as f:
        json.dump({"date": date_str, "delta": delta, "summaries": summaries,
                   "report": report}, f, ensure_ascii=False, indent=1)
    with open(os.path.join(REPORT_DIR, date_str + ".md"), "w", encoding="utf-8") as f:
        f.write(render_markdown(date_str, today, delta, report))
    with open(os.path.join(TASK_DIR, date_str + ".json"), "w", encoding="utf-8") as f:
        json.dump({"date": date_str, "suggestions": report.get("suggestions", []),
                   "week_style": report.get("week_style", "")},
                  f, ensure_ascii=False, indent=1)

    # 记录 attempts 链（一条评论=一次尝试，带风格/赞数）
    try:
        st_before = strat.load()
        n_att = record_attempts(date_str, today, st_before.get("current", "A"))
        if n_att:
            print("attempts 记录 %d 条（风格 %s）" % (n_att, st_before.get("current")))
    except Exception as e:
        print("attempts 记录失败：%s" % str(e)[:100])

    # 更新风格种群：把今天的评论赞增量记到当前主风格，按分析器建议切换/淘汰
    try:
        st = strat.load()
        prev_ins = {}
        prev_path = os.path.join(SNAP_DIR, _yesterday() + ".json")
        if os.path.exists(prev_path):
            with open(prev_path, encoding="utf-8") as f:
                prev_ins = json.load(f).get("insights") or {}
        today_likes = (today.get("insights") or {}).get("comment_likes") or 0
        # 只有存在昨日基线时才算增量；首日没有基线，不能把历史累计赞记到某个风格上
        d_likes = 0
        if prev_ins.get("comment_likes") is not None:
            d_likes = today_likes - (prev_ins.get("comment_likes") or 0)
            if d_likes > 0:
                strat.record_use(st, st.get("current", "A"), likes_delta=d_likes)
        ws = (report.get("week_style") or "").strip()
        if ws in [s["id"] for s in st["styles"]]:
            st["current"] = ws
        rid = (report.get("retire_style") or "").strip()
        if rid and len(st["styles"]) > 2:
            victim = next((s for s in st["styles"] if s["id"] == rid), None)
            if victim:
                st["styles"] = [s for s in st["styles"] if s["id"] != rid]
                st.setdefault("history", []).append({
                    "id": victim["id"], "name": victim["name"],
                    "avg": strat.avg(victim), "uses": victim.get("uses", 0),
                    "retired_on": date_str})
        strat.save(st)
        print("风格池：当前 %s，记录今日 +%d 赞" % (st.get("current"), max(d_likes, 0)))
    except Exception as e:
        print("风格池更新失败（不影响报告）：%s" % str(e)[:150])

    print("报告已写：%s" % os.path.join(REPORT_DIR, date_str + ".md"))
    print(json.dumps(report, ensure_ascii=False, indent=1)[:1800])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
