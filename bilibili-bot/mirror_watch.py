#!/usr/bin/env python3
"""每天扫一遍代码镜像站（/srv/git），汇总有更新的仓库，
用本地模型生成一条 B站动态，记录到 data/dynamic_drafts.json；
DYNAMIC_PUBLISH_ENABLED=true 时发布到账号，发布后回读校验正文。
"""
import json
import os
import subprocess
import sys
import time
from datetime import datetime

import requests

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
os.chdir(BASE_DIR)
sys.path.insert(0, BASE_DIR)

from openai import OpenAI
import config

SNAPSHOT_FILE = os.path.join(BASE_DIR, "data", "mirror_snapshot.json")
DRAFTS_FILE = os.path.join(BASE_DIR, "data", "dynamic_drafts.json")
LOG_FILE = os.path.join(BASE_DIR, "data", "logs", "mirror_watch.log")

MAX_COMMITS_PER_REPO = 5
MAX_REPOS_IN_PROMPT = 12

_cfg = config.get_raw_config()
MIRROR_ROOT = str(_cfg.get("MIRROR_GIT_ROOT") or "/srv/git")
PUBLISH_ENABLED = bool(_cfg.get("DYNAMIC_PUBLISH_ENABLED", False))

or_client = OpenAI(
    api_key=config.OR_API_KEY,
    base_url=config.OR_BASE_URL,
)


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


def git(repo_path, *args):
    try:
        r = subprocess.run(
            ["git", "-C", repo_path, *args],
            capture_output=True, text=True, timeout=30
        )
        if r.returncode != 0:
            return ""
        return r.stdout.strip()
    except Exception:
        return ""


def scan_mirror():
    """返回 {repo: {sha, ts, ref, subject, author}}"""
    result = {}
    if not os.path.isdir(MIRROR_ROOT):
        log(f"镜像目录不存在：{MIRROR_ROOT}")
        return result
    for name in sorted(os.listdir(MIRROR_ROOT)):
        path = os.path.join(MIRROR_ROOT, name)
        if not name.endswith(".git") or not os.path.isdir(path):
            continue
        line = git(path, "for-each-ref", "--sort=-committerdate",
                   "--format=%(refname)|%(objectname)|%(committerdate:unix)", "--count=1")
        if not line:
            continue
        parts = line.split("|")
        if len(parts) < 3:
            continue
        ref, sha, ts = parts[0], parts[1], parts[2]
        try:
            ts = int(ts)
        except ValueError:
            ts = 0
        result[name[:-4]] = {
            "sha": sha,
            "ts": ts,
            "ref": ref,
            "subject": git(path, "log", "-1", "--format=%s", sha)[:120],
            "author": git(path, "log", "-1", "--format=%an", sha)[:40],
        }
    return result


def commits_since(repo, old_sha, new_sha):
    """取 old..new 的提交；force-push 导致 old 不存在时退回最近几条。
    每条带提交日期，模型才不至于把旧提交说成“今天”。"""
    if old_sha and old_sha != new_sha:
        out = git(os.path.join(MIRROR_ROOT, repo + ".git"),
                  "log", f"{old_sha}..{new_sha}", "-n", str(MAX_COMMITS_PER_REPO),
                  "--date=short", "--format=%ad|%s|%an")
        if out:
            return [line.strip() for line in out.splitlines() if line.strip()]
    out = git(os.path.join(MIRROR_ROOT, repo + ".git"),
              "log", "-n", "3", "--date=short", "--format=%ad|%s|%an", new_sha)
    return [line.strip() for line in out.splitlines() if line.strip()]


def diff_snapshots(old, new):
    changed = []
    for repo, info in new.items():
        prev = old.get(repo)
        if prev and prev.get("sha") == info["sha"]:
            continue
        commits = commits_since(repo, (prev or {}).get("sha"), info["sha"])
        changed.append({
            "repo": repo,
            "new": info["sha"][:8],
            "ts": info["ts"],
            "commits": commits,
        })
    changed.sort(key=lambda c: c["ts"], reverse=True)
    return changed


def persona_prompt():
    active = str(_cfg.get("ACTIVE_PERSONA") or "default")
    for p in load_json(os.path.join(BASE_DIR, "data", "personas.json"), []):
        if p.get("name") == active:
            return (p.get("system_prompt", "") + "\n" + p.get("style_prompt", "")).strip()
    return ""


def no_think_extra():
    base = str(config.OR_BASE_URL or "")
    if "127.0.0.1" in base or "localhost" in base:
        return {"extra_body": {"chat_template_kwargs": {"enable_thinking": False}}}
    return {}


def _ask_model(prompt):
    resp = or_client.chat.completions.create(
        model=config.OR_CHAT_MODEL,
        messages=[
            {"role": "system", "content": persona_prompt()},
            {"role": "user", "content": prompt},
        ],
        max_tokens=300,
        **no_think_extra(),
    )
    return resp.choices[0].message.content.strip()


def build_digest(changed):
    lines = []
    for c in changed[:MAX_REPOS_IN_PROMPT]:
        head = "；".join(c["commits"][:3]) or "（无提交信息）"
        lines.append(f"- {c['repo']}：{head}")
    facts = "\n".join(lines)
    prompt = (
        f"事实：代码镜像站这次扫描发现 {len(changed)} 个原来有更新的仓库。"
        f"今天日期是 {datetime.now().strftime('%Y-%m-%d')}。\n{facts}\n\n"
        f"请写一条 B站动态，要求：\n"
        f"- 只依据上面的事实，不要编造任何没写的内容\n"
        f"- 提交带日期，写到日期时按事实写（比如“11月4日”）；只有日期真的是今天才说“今天”\n"
        f"- 汇总成一条，不要逐仓库罗列全部细节，挑最有信息量的说\n"
        f"- 120 字以内，不用话题标签，不 @ 任何人，不要链接\n"
        f"- 用你自己的语气，像随手发的，不要写“很高兴”“欢迎关注”\n"
        f"- 直接输出动态正文"
    )
    return _ask_model(prompt)


def _bili_headers():
    cookie = (
        f"SESSDATA={config.SESSDATA}; bili_jct={config.BILI_JCT}; "
        f"DedeUserID={config.DEDE_USER_ID}"
    )
    return {
        "User-Agent": "Mozilla/5.0",
        "Cookie": cookie,
        "Referer": "https://t.bilibili.com/",
        "Origin": "https://t.bilibili.com",
    }


def is_degenerate_outbound(text):
    """Return True for empty, replacement, or punctuation-collapsed output."""
    if not isinstance(text, str):
        return True
    s = text.strip()
    if not s or "\ufffd" in s:
        return True
    significant = [c for c in s if not c.isspace()]
    if not significant:
        return True
    symbols = frozenset("?!\uff1f\uff01)(.,\u3002\uff0c;\uff1b:\uff1a\u2026\ufffd")
    if len(significant) < 6:
        return False
    if sum(c in symbols for c in significant) / len(significant) >= 0.9:
        return True
    if len(significant) >= 24 and any(
        significant.count(c) / len(significant) >= 0.9
        for c in ("?", "\uff1f", ".", "\u3002")
    ):
        return True
    alnum = sum(1 for c in significant if ("\u4e00" <= c <= "\u9fff") or c.isalnum())
    return float(alnum) / len(significant) < 0.15


def assert_publishable_dynamic(text):
    """Refuse a dynamic whose body is empty or a model degeneration."""
    if is_degenerate_outbound(text):
        raise ValueError("dynamic text rejected: degenerate or empty")
    return text


def publish_dynamic(text):
    """发布一条纯文字动态，返回 dyn_id。

    用旧版 dynamic_svr/create（type=4 文本）：新版 create/dyn 在服务器 IP 上
    只会建出一条 dyn_type=2 的空图片动态，正文被丢掉。
    """
    text = assert_publishable_dynamic((text or "").strip())
    r = requests.post(
        "https://api.vc.bilibili.com/dynamic_svr/v1/dynamic_svr/create",
        data={
            "dynamic_id": 0,
            "type": 4,
            "rid": 0,
            "content": text,
            "extension": '{"emoji_type":1}',
            "at_uids": "",
            "csrf": config.BILI_JCT,
            "csrf_token": config.BILI_JCT,
        },
        headers={**_bili_headers(),
                 "Content-Type": "application/x-www-form-urlencoded"},
        timeout=20,
    )
    data = r.json()
    if data.get("code") != 0:
        raise RuntimeError(f"发布失败：{data.get('code')} {data.get('message')}")
    d = data.get("data") or {}
    dyn_id = str(d.get("dynamic_id_str") or d.get("dynamic_id") or "")
    if not dyn_id:
        raise RuntimeError(f"发布返回里没有 dyn_id：{data}")
    return dyn_id


def dynamic_text(dyn_id):
    """读回动态正文，用来确认发布没被吞成空动态。"""
    r = requests.get(
        "https://api.bilibili.com/x/polymer/web-dynamic/v1/detail",
        params={"id": str(dyn_id)},
        headers=_bili_headers(),
        timeout=15,
    )
    # detail 接口对 create/dyn 建出的动态只回 MAJOR_TYPE_DRAW（opus=null、desc=null），
    # 正文实际只在 space feed 的 major.opus.summary.text 里。先用 space 按 id 匹配。
    try:
        rs = requests.get(
            "https://api.bilibili.com/x/polymer/web-dynamic/v1/feed/space",
            params={"host_mid": config.DEDE_USER_ID, "offset": "", "features": "itemOpusStyle"},
            headers=_bili_headers(),
            timeout=15,
        )
        for it in ((rs.json().get("data") or {}).get("items") or []):
            if str(it.get("id_str") or "") != str(dyn_id):
                continue
            md = (it.get("modules") or {}).get("module_dynamic") or {}
            opus = (md.get("major") or {}).get("opus") or {}
            text = ((opus.get("summary") or {}).get("text") or "").strip()
            if text:
                return text
    except Exception:
        pass
    # 兜底：旧版纯文字动态用 detail 的 module_dynamic.desc.text
    item = ((r.json().get("data") or {}).get("item") or {})
    desc = ((item.get("modules") or {}).get("module_dynamic") or {}).get("desc") or {}
    return desc.get("text") or ""


def dynamic_text_ex(dyn_id):
    """返回 (正文, 是否在 space feed 里看到了这条动态)。"""
    found = False
    text = ""
    try:
        rs = requests.get(
            "https://api.bilibili.com/x/polymer/web-dynamic/v1/feed/space",
            params={"host_mid": config.DEDE_USER_ID, "offset": "",
                    "features": "itemOpusStyle"},
            headers=_bili_headers(),
            timeout=15,
        )
        for it in ((rs.json().get("data") or {}).get("items") or []):
            if str(it.get("id_str") or "") != str(dyn_id):
                continue
            found = True
            md = (it.get("modules") or {}).get("module_dynamic") or {}
            opus = (md.get("major") or {}).get("opus") or {}
            text = ((opus.get("summary") or {}).get("text") or "").strip()
            break
    except Exception:
        pass
    if not found:
        try:
            r = requests.get(
                "https://api.bilibili.com/x/polymer/web-dynamic/v1/detail",
                params={"id": str(dyn_id)},
                headers=_bili_headers(),
                timeout=15,
            )
            item = ((r.json().get("data") or {}).get("item") or {})
            if item:
                found = True
                desc = (((item.get("modules") or {}).get("module_dynamic") or {})
                        .get("desc") or {})
                text = desc.get("text") or ""
        except Exception:
            pass
    return text, found


def delete_dynamic(dyn_id):
    r = requests.post(
        "https://api.vc.bilibili.com/dynamic_svr/v1/dynamic_svr/rm_dynamic",
        data={"dynamic_id": str(dyn_id)},
        headers={**_bili_headers(),
                 "Content-Type": "application/x-www-form-urlencoded"},
        timeout=20,
    )
    data = r.json()
    if data.get("code") != 0:
        raise RuntimeError(f"删除失败：{data.get('code')} {data.get('message')}")
    return True


# 新动态进 space feed 有分钟级延迟：第一轮 6 次 × 2s 偏短，会把刚发好的
# 动态误判成空动态然后删掉（2026-11-18 10:01 就是这么丢的）。
READBACK_WAIT_S = (
    2, 3, 4, 5, 6, 8, 10, 12, 15, 20, 30,
    45, 60, 90, 120,
)


def publish_verified(text):
    """发布并回读校验。

    发布接口返回成功就是主事实；回读只用于尽早确认正文。
    space feed 的 Opus 字段可能延迟数分钟才填充，自动删除会把已经发好的
    内容误删。因此无论回读是否完成校验，都保留并返回 dyn_id，让调用方落盘
    去重；人工可再处理异常动态。
    """
    dyn_id = publish_dynamic(text)
    target = text.strip()
    saw_item = False
    for wait in READBACK_WAIT_S:
        try:
            got, visible = dynamic_text_ex(dyn_id)
        except Exception as e:
            got, visible = "", False
            log(f"动态 {dyn_id} 回读异常：{e}")
        if got.strip() == target:
            return dyn_id
        if visible:
            saw_item = True
        time.sleep(wait)
    if saw_item:
        log(f"动态 {dyn_id} 已可见，但正文尚未回读到；保留并记录发布成功")
    else:
        log(f"动态 {dyn_id} 回读未出现（feed 延迟或接口报错）；保留并记录发布成功")
    return dyn_id


QUIET_WINDOW_DAYS = 30


def _ts_date(ts):
    try:
        return datetime.fromtimestamp(int(ts)).strftime("%Y-%m-%d")
    except (ValueError, OSError, TypeError):
        return "日期未知"


def recent_active(new, days=QUIET_WINDOW_DAYS, limit=MAX_REPOS_IN_PROMPT):
    """取最近 days 天内有提交的仓库，按时间倒序。
    一个都没有时退回全站最新的 3 个，window 返回 0 表示放宽到了全部。"""
    cutoff = time.time() - days * 86400
    items = [dict(info, repo=repo) for repo, info in new.items()
             if int(info.get("ts") or 0) >= cutoff]
    window = days
    if not items:
        items = sorted((dict(info, repo=repo) for repo, info in new.items()),
                       key=lambda x: int(x.get("ts") or 0), reverse=True)[:3]
        window = 0
    else:
        items.sort(key=lambda x: int(x.get("ts") or 0), reverse=True)
    return items[:limit], window


def build_quiet_digest(active, total, window):
    """没有任何新提交时，仍然发一条：说明本次无变动，再回顾最近活跃的仓库。"""
    nl = chr(10)
    lines = [
        f"- {a['repo']}：{_ts_date(a.get('ts'))}｜{a.get('subject') or '（无提交信息）'}"
        for a in active[:MAX_REPOS_IN_PROMPT]
    ]
    facts = "\n".join(lines) or "- （没有任何仓库的提交信息）"
    scope = (f"最近 {window} 天内有写过东西的仓库" if window
             else "镜像站里最近有提交的仓库（最近 30 天全部安静）")
    prompt = (
        f"事实：今天日期是 {datetime.now().strftime('%Y-%m-%d')}，"
        f"代码镜像站扫了 {total} 个仓库，本次没有任何新提交。"
        f"下面是{scope}和它们最后一次提交：{nl}{facts}{nl}{nl}"
        f"请写一条 B站动态，要求：{nl}"
        f"- 只依据上面的事实，不要编造任何没写的内容{nl}"
        f"- 如实说明这次扫描没有新变动，不要假装有更新{nl}"
        f"- 回顾这些仓库最近在做什么，挑最有信息量的说，不要逐仓库罗列{nl}"
        f"- 日期按事实写（比如“11 月 4 日”），不要把这些旧提交说成“今天”{nl}"
        f"- 120 字以内，不用话题标签，不 @ 任何人，不要链接{nl}"
        f"- 用你自己的语气，像随手发的，不要写“很高兴”“欢迎关注”{nl}"
        f"- 直接输出动态正文"
    )
    return _ask_model(prompt)


def emit(text, repos, kind="update"):
    """写草稿并发布，返回进程退出码。"""
    entry = {
        "date": datetime.now().strftime("%Y-%m-%d"),
        "time": datetime.now().strftime("%H:%M"),
        "text": text,
        "repos": repos,
        "kind": kind,
        "status": "draft",
    }
    if PUBLISH_ENABLED:
        try:
            entry["dyn_id"] = publish_verified(text)
            entry["status"] = "published"
            log(f"动态已发布 dyn_id={entry['dyn_id']}：{text}")
        except Exception as e:
            entry["status"] = "publish_failed"
            entry["error"] = str(e)
            log(f"发布失败，保留草稿：{e}")
    else:
        log(f"动态草稿已写入：{text}")

    drafts = load_json(DRAFTS_FILE, [])
    drafts.append(entry)
    save_json(DRAFTS_FILE, drafts)
    return 0 if entry["status"] != "publish_failed" else 1


def already_published_today():
    """当天已经发布成功过就跳过，避免补发和定时任务重复发。"""
    today = datetime.now().strftime("%Y-%m-%d")
    for e in reversed(load_json(DRAFTS_FILE, [])):
        if e.get("date") == today and e.get("status") == "published":
            return e
    return None


def main():
    log(f"开始扫描镜像：{MIRROR_ROOT}")
    old = load_json(SNAPSHOT_FILE, {})
    new = scan_mirror()
    if not new:
        log("没有扫到任何仓库，保留旧快照")
        return 1

    if not old:
        save_json(SNAPSHOT_FILE, new)
        log(f"首次运行，建立基线快照（{len(new)} 个仓库），不生成动态")
        return 0

    changed = diff_snapshots(old, new)
    log(f"仓库总数 {len(new)}，有更新 {len(changed)} 个")
    for c in changed:
        log(f"  {c['repo']} @ {c['new']}：{c['commits'][:2]}")

    # 先落快照，避免模型失败导致重复处理
    save_json(SNAPSHOT_FILE, new)
    prev = already_published_today()
    if prev:
        log(f"今天已经发过动态（{prev.get('time')} dyn_id={prev.get('dyn_id')}），跳过")
        return 0


    if not changed:
        active, window = recent_active(new)
        log(f"今天没有新提交，改发无更新动态：活跃仓库 {len(active)} 个"
            f"（窗口 {'最近 %d 天' % window if window else '已放宽到全部'}）")
        try:
            text = build_quiet_digest(active, len(new), window)
        except Exception as e:
            log(f"生成动态失败：{e}")
            return 1
        if not text:
            log("模型返回空内容，未写入草稿")
            return 1
        return emit(text, [a["repo"] for a in active], kind="quiet")

    try:
        text = build_digest(changed)
    except Exception as e:
        log(f"生成动态失败：{e}")
        return 1
    if not text:
        log("模型返回空内容，未写入草稿")
        return 1

    return emit(text, [c["repo"] for c in changed])


if __name__ == "__main__":
    sys.exit(main())
