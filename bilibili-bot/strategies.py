#!/usr/bin/env python3
"""评论风格种群 —— CORAL 式的 population + selection，用在 B站评论策略上。

结构：
  styles   : 当前存活的风格变体（每个有 uses/likes 计数）
  history  : 已淘汰风格的归档
  current  : 本周主风格

机制（简化版进化）：
  1. 每个风格记录 使用次数 / 累计获赞
  2. 日报每天读取排行榜，选出"本周主风格"
  3. 每周结算：淘汰最差的，用最好的风格衍生一个新变体（desc 由分析器给）
"""
from __future__ import annotations

import datetime
import json
import os

BASE = os.path.dirname(os.path.abspath(__file__))
STATE_FILE = os.path.join(BASE, "data", "daily_review", "strategies", "comment_styles.json")

DEFAULT_STYLES = [
    {"id": "A", "name": "短吐槽",
     "desc": "一句话情绪化吐槽，带简短语气词（如呵/算了），不解释不科普"},
    {"id": "B", "name": "细节锚点+观点",
     "desc": "引用对方原文里的一个具体细节，再给一句判断"},
    {"id": "C", "name": "问句勾互动",
     "desc": "给出观点后，用一个问题收尾引对方接话"},
]


def _default_state() -> dict:
    return {
        "updated": datetime.date.today().isoformat(),
        "current": "A",
        "styles": [dict(s, uses=0, likes=0, week="") for s in DEFAULT_STYLES],
        "history": [],
    }


def load() -> dict:
    if not os.path.exists(STATE_FILE):
        return _default_state()
    try:
        with open(STATE_FILE, encoding="utf-8") as f:
            st = json.load(f)
        if not st.get("styles"):
            return _default_state()
        return st
    except Exception:
        return _default_state()


VERSIONS_DIR = os.path.join(os.path.dirname(STATE_FILE), "versions")
MAX_VERSIONS = 30


def save(state: dict) -> None:
    os.makedirs(os.path.dirname(STATE_FILE), exist_ok=True)
    state["updated"] = datetime.date.today().isoformat()
    # 写前先存档旧版本，最多保留 MAX_VERSIONS 份
    if os.path.exists(STATE_FILE):
        vdir = VERSIONS_DIR
        os.makedirs(vdir, exist_ok=True)
        ts = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
        try:
            with open(STATE_FILE, encoding="utf-8") as f:
                old = f.read()
            with open(os.path.join(vdir, ts + ".json"), "w", encoding="utf-8") as f:
                f.write(old)
        except Exception:
            pass
        files = sorted(os.listdir(vdir))
        for stale in files[:-MAX_VERSIONS]:
            try:
                os.remove(os.path.join(vdir, stale))
            except Exception:
                pass
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=1)


def rollback(version_name: str | None = None) -> str:
    """回滚到指定版本（默认上一个）。返回结果说明。"""
    if not os.path.isdir(VERSIONS_DIR):
        return "没有可用版本"
    files = sorted(os.listdir(VERSIONS_DIR))
    if not files:
        return "没有可用版本"
    if version_name and version_name in files:
        target = version_name
    else:
        target = files[-1]
    src = os.path.join(VERSIONS_DIR, target)
    with open(src, encoding="utf-8") as f:
        state = json.load(f)
    save(state)
    return "已回滚到 %s" % target


def list_versions() -> list[str]:
    if not os.path.isdir(VERSIONS_DIR):
        return []
    return sorted(os.listdir(VERSIONS_DIR))



def avg(style: dict) -> float:
    uses = style.get("uses") or 0
    if not uses:
        return 0.0
    return round((style.get("likes") or 0) / uses, 2)


def leaderboard(state: dict) -> list[dict]:
    """按 平均赞/条 排序，样本太少的（<3）排后面。"""
    rows = []
    for s in state.get("styles", []):
        rows.append({"id": s["id"], "name": s["name"], "desc": s.get("desc", ""),
                     "uses": s.get("uses", 0), "likes": s.get("likes", 0),
                     "avg": avg(s), "reliable": (s.get("uses") or 0) >= 3})
    rows.sort(key=lambda r: (r["reliable"], r["avg"]), reverse=True)
    return rows


def pick_week_style(state: dict) -> str:
    """选本周主风格：有可靠样本就取最高平均；否则轮换到 uses 最少的。"""
    rows = leaderboard(state)
    reliable = [r for r in rows if r["reliable"]]
    if reliable:
        return reliable[0]["id"]
    rows.sort(key=lambda r: r["uses"])
    return rows[0]["id"] if rows else "A"


def record_use(state: dict, style_id: str, likes_delta: int = 0, uses_delta: int = 1) -> None:
    for s in state.get("styles", []):
        if s["id"] == style_id:
            s["uses"] = (s.get("uses") or 0) + uses_delta
            s["likes"] = (s.get("likes") or 0) + likes_delta
            return


def evolve(state: dict, retire_below: float = 0.5) -> dict:
    """淘汰最差风格（样本够且平均低于阈值），归档进 history。"""
    rows = leaderboard(state)
    if len(rows) <= 2:
        return {"retired": None, "reason": "至少保留 2 个风格"}
    worst = rows[-1]
    if not worst["reliable"]:
        return {"retired": None, "reason": "最差的样本还不够，暂不淘汰"}
    if worst["avg"] >= retire_below:
        return {"retired": None, "reason": "都达标，暂不淘汰"}
    state["styles"] = [s for s in state["styles"] if s["id"] != worst["id"]]
    state.setdefault("history", []).append(
        {"id": worst["id"], "name": worst["name"], "avg": worst["avg"],
         "uses": worst["uses"], "retired_on": datetime.date.today().isoformat()})
    return {"retired": worst["id"], "reason": "平均 %.2f < %.2f" % (worst["avg"], retire_below)}


def summary_text(state: dict) -> str:
    """给分析器的文字摘要。"""
    rows = leaderboard(state)
    L = ["当前本周主风格：%s" % state.get("current"),
         "风格池（按平均赞/条）："]
    for r in rows:
        L.append("- %s %s：%s 条，累计 %s 赞，平均 %.2f/条%s"
                 % (r["id"], r["name"], r["uses"], r["likes"], r["avg"],
                    "" if r["reliable"] else "（样本不足）"))
    if state.get("history"):
        L.append("已淘汰：%s" % "、".join(h["name"] for h in state["history"]))
    return "\n".join(L)
