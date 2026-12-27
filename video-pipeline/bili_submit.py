#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""上传封面 + 提交稿件 + 发布后复核。Python 3.6 兼容，仅 stdlib。
用法: bili_submit.py <filename> <manifest.json>
成功返回 0 并把 bvid/aid 写回 manifest.json。
"""
import base64
import io
import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

COOKIES = r"C:\qwen-api\daily-video\cookies.txt"
COVER = r"C:\qwen-api\daily-video\cbd_cover.jpg"
MANIFEST_SRC = r"C:\qwen-api\daily-video\out\manifest.json"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131.0 Safari/537.36"


def cookies():
    parts = []
    for line in io.open(COOKIES, encoding="utf-8"):
        p = line.rstrip("\n").split("\t")
        if len(p) >= 7 and p[5] in ("SESSDATA", "bili_jct", "DedeUserID"):
            parts.append(p[5] + "=" + p[6])
    return "; ".join(parts), dict(x.split("=", 1) for x in "; ".join(parts).split("; "))


CK, CKV = cookies()
CSRF = CKV.get("bili_jct", "")


def req(method, url, data=None, ctype="application/json", extra=None):
    h = {"Cookie": CK, "User-Agent": UA,
         "Referer": "https://member.bilibili.com/platform/upload/video/frame.html",
         "Content-Type": ctype}
    if extra:
        h.update(extra)
    r = urllib.request.Request(url, data=data, headers=h)
    r.get_method = lambda: method
    try:
        x = urllib.request.urlopen(r, timeout=45)
        return x.status, x.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")
    except Exception as e:
        return 0, "ERR:%s:%s" % (type(e).__name__, str(e)[:150])


def cover_url():
    raw = open(COVER, "rb").read()
    body = urllib.parse.urlencode({
        "cover": "data:image/jpeg;base64," + base64.b64encode(raw).decode(),
        "csrf": CSRF}).encode()
    st, b = req("POST", "https://member.bilibili.com/x/vu/web/cover/up",
                data=body, ctype="application/x-www-form-urlencoded")
    if st != 200:
        raise RuntimeError("cover upload http=%s %s" % (st, b[:200]))
    d = json.loads(b)
    if d.get("code") != 0:
        raise RuntimeError("cover upload code=%s %s" % (d.get("code"), d.get("message")))
    return d["data"]["url"]


def main():
    filename = sys.argv[1]
    mpath = sys.argv[2] if len(sys.argv) > 2 else MANIFEST_SRC
    m = json.load(io.open(mpath, encoding="utf-8"))
    title = m.get("title") or "计算生物学日报"
    # 标题带期号，避免同一天重名
    full_title = "%s（%s）" % (title, m.get("date", ""))
    desc = ("今日论文 arXiv:%s：%s\n本片由自动化流水线生成，经导演自审通过，内容以论文原文为准。\n原文：%s"
            % (m.get("paper", ""), (m.get("director") or {}).get("notes", ""),
               m.get("abs_url", "")))

    print("cover uploading", flush=True)
    cover = cover_url()
    print("cover=", cover, flush=True)

    payload = {
        "copyright": 1, "tid": 201, "cover": cover,
        "title": full_title[:80],
        "desc_format_id": 0, "desc": desc[:2000],
        "desc_v2": None, "dynamic": "",
        "tag": "计算生物学,蛋白质语言模型,论文速递,生物信息学,AI4Science",
        "videos": [{"filename": filename, "title": "", "desc": ""}],
        "dtime": None, "open_subtitle": False, "interactive": 0,
        "mission_id": None, "dolby": 0, "hires": 0,
        "no_reprint": 1, "charging_pay": 0,
        "subtitle": {"open": 0, "lan": ""},
    }
    # 优先用 web/add/v3（今天实测能返回 bvid），失败再退回 web/add
    for api in ("https://member.bilibili.com/x/vu/web/add/v3?csrf=" + CSRF,
                "https://member.bilibili.com/x/vu/web/add?csrf=" + CSRF):
        st, b = req("POST", api, data=json.dumps(payload, ensure_ascii=False).encode("utf-8"))
        print("submit %s -> http=%s body=%s" % (api.split("?")[0].split("/")[-1], st, b[:400]), flush=True)
        if st != 200:
            continue
        try:
            d = json.loads(b)
        except ValueError:
            continue
        if d.get("code") == 0 and (d.get("data") or {}).get("bvid"):
            bvid = d["data"]["bvid"]
            aid = (d["data"] or {}).get("aid")
            m["bvid"], m["aid"] = bvid, aid
            m["published"] = True
            m["published_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
            io.open(mpath, "w", encoding="utf-8").write(json.dumps(m, ensure_ascii=False, indent=2))
            print("SUBMIT_OK bvid=%s aid=%s" % (bvid, aid), flush=True)
            # 发布后复核：view 接口可能仍在审核中，-404 不算失败，但记录下来
            vst, vb = req("GET", "https://api.bilibili.com/x/web-interface/view?bvid=" + bvid,
                          extra={"Referer": "https://www.bilibili.com/"})
            print("view_check http=%s body=%s" % (vst, vb[:200]), flush=True)
            return 0
        if d.get("code") == 21612:
            print("ALREADY_SUBMITTED: %s" % d.get("message"), flush=True)
            return 2
    print("SUBMIT_FAILED", flush=True)
    return 1


if __name__ == "__main__":
    sys.exit(main())
