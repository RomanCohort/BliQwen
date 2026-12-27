#!/usr/bin/env python3
"""B站视频搜索 CLI —— 给委托路由用。

用法: python3 bili_search_cli.py "<关键词>" [条数]
输出: 一行 JSON {"items":[{title,author,play,url,pubdate,desc}...]} 或 {"error": "..."}

复用项目根目录的登录 Cookie；补 buvid3 + wbi 签名绕 412 风控。
"""
import hashlib
import json
import re
import sys
import time
import urllib.parse
import urllib.request

sys.path.insert(0, os.environ.get("BILI_BOT_ROOT") or os.path.dirname(os.path.abspath(__file__)))
from config import SESSDATA, BILI_JCT, DEDE_USER_ID  # noqa: E402

WBI_API = "https://api.bilibili.com/x/web-interface/wbi/search/type"
NAV_API = "https://api.bilibili.com/x/web-interface/nav"
HOME = "https://www.bilibili.com/"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0 Safari/537.36")
TAG = re.compile(r"<[^>]+>")
MIXIN_TAB = [
    46, 47, 18, 2, 53, 8, 23, 32, 15, 50, 10, 31, 58, 3, 45, 35, 27, 43, 5,
    49, 33, 9, 42, 19, 29, 28, 14, 39, 12, 38, 41, 13, 37, 48, 7, 16, 24,
    55, 40, 61, 26, 17, 0, 1, 60, 51, 30, 4, 22, 25, 54, 21, 56, 59, 6, 63,
    57, 62, 11, 36, 20, 34, 44, 52,
]


def _get(url, cookie=None, timeout=15):
    req = urllib.request.Request(url, headers={
        "User-Agent": UA,
        "Referer": HOME,
        **({"Cookie": cookie} if cookie else {}),
    })
    return urllib.request.urlopen(req, timeout=timeout)


def get_buvid3():
    try:
        with _get(HOME) as r:
            for c in r.headers.get_all("Set-Cookie") or []:
                m = re.match(r"buvid3=([^;]+)", c)
                if m:
                    return m.group(1)
    except Exception:
        pass
    return ""


def get_wbi_keys(cookie):
    with _get(NAV_API, cookie) as r:
        d = json.load(r)
    wbi = (d.get("data") or {}).get("wbi_img") or {}
    img = (wbi.get("img_url") or "").rsplit("/", 1)[-1].split(".")[0]
    sub = (wbi.get("sub_url") or "").rsplit("/", 1)[-1].split(".")[0]
    if not img or not sub:
        raise RuntimeError("wbi keys missing (nav code=%s)" % d.get("code"))
    return img, sub


def mixin_key(img_key, sub_key):
    raw = img_key + sub_key
    return "".join(raw[i] for i in MIXIN_TAB if i < len(raw))[:32]


def sign(params, img_key, sub_key):
    p = dict(params)
    p["wts"] = int(time.time())
    p = dict(sorted(p.items()))
    clean = {k: "".join(c for c in str(v) if c not in "!'()*") for k, v in p.items()}
    query = urllib.parse.urlencode(clean)
    p["w_rid"] = hashlib.md5((query + mixin_key(img_key, sub_key)).encode()).hexdigest()
    return p


def search(keyword, limit=8):
    cookie = "SESSDATA=%s; bili_jct=%s; DedeUserID=%s" % (
        SESSDATA, BILI_JCT, DEDE_USER_ID)
    buvid = get_buvid3()
    if buvid:
        cookie += "; buvid3=" + buvid
    try:
        img, sub = get_wbi_keys(cookie)
    except Exception as exc:
        return {"error": "wbi key fetch failed: %s: %s"
                % (type(exc).__name__, str(exc)[:120])}
    params = sign({"search_type": "video", "keyword": keyword,
                   "page": 1, "order": "totalrank"}, img, sub)
    url = WBI_API + "?" + urllib.parse.urlencode(params)
    try:
        with _get(url, cookie, timeout=20) as r:
            raw = r.read().decode("utf-8", "replace")
    except Exception as exc:
        return {"error": "%s: %s" % (type(exc).__name__, str(exc)[:150])}
    try:
        data = json.loads(raw)
    except Exception:
        return {"error": "non-json response", "head": raw[:80]}
    if data.get("code") != 0:
        return {"error": "code=%s msg=%s" % (data.get("code"), data.get("message"))}
    items = []
    for v in (data.get("data") or {}).get("result") or []:
        if v.get("type") != "video":
            continue
        items.append({
            "title": TAG.sub("", str(v.get("title") or "")).strip(),
            "author": str(v.get("author") or ""),
            "play": v.get("play"),
            "danmaku": v.get("danmaku"),
            "pubdate": v.get("pubdate"),
            "duration": str(v.get("duration") or ""),
            "desc": TAG.sub("", str(v.get("description") or ""))[:160],
            "url": "https://www.bilibili.com/video/" + str(v.get("bvid") or ""),
        })
        if len(items) >= limit:
            break
    return {"items": items}


if __name__ == "__main__":
    kw = sys.argv[1] if len(sys.argv) > 1 else ""
    n = int(sys.argv[2]) if len(sys.argv) > 2 else 8
    if not kw.strip():
        print(json.dumps({"error": "empty keyword"}, ensure_ascii=False))
        sys.exit(1)
    print(json.dumps(search(kw.strip(), n), ensure_ascii=False))
