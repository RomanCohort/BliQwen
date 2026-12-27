#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""B 站 Web 上传：preupload -> 分片 PUT -> 输出 filename。
Python 3.6 兼容，只用 stdlib。不提交稿件（提交由独立步骤完成）。
凭据从 /opt/bilibili-ai-bot/cookies.txt 读，不落盘、不打印。
"""
import hashlib
import json
import io
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

VIDEO = None   # 运行时从 out/manifest.json 读
COOKIES = r"C:\qwen-api\daily-video\cookies.txt"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"


def cookie_header():
    parts = []
    for line in open(COOKIES, encoding="utf-8"):
        p = line.rstrip("\n").split("\t")
        if len(p) >= 7 and p[5] in ("SESSDATA", "bili_jct", "DedeUserID"):
            parts.append(p[5] + "=" + p[6])
    return "; ".join(parts)


CK = cookie_header()


def hdr(referer="https://member.bilibili.com/platform/upload/video/frame.html", extra=None):
    h = {"Cookie": CK, "User-Agent": UA, "Referer": referer}
    if extra:
        h.update(extra)
    return h


def req(method, url, data=None, headers=None, timeout=60):
    r = urllib.request.Request(url, data=data, headers=headers or hdr())
    r.get_method = lambda: method
    try:
        resp = urllib.request.urlopen(r, timeout=timeout)
        return resp.status, resp.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def main():
    global VIDEO
    if VIDEO is None:
        mf = r"C:\qwen-api\daily-video\out\manifest.json"
        m = json.load(io.open(mf, encoding="utf-8"))
        VIDEO = os.path.join(r"C:\qwen-api\daily-video\out", m["video"])
    size = os.path.getsize(VIDEO)
    name = os.path.basename(VIDEO)
    print("video %s size=%d" % (name, size), flush=True)

    q = urllib.parse.urlencode({"name": name, "size": size, "r": "upos",
                                "profile": "ugcupos/bup", "ssl": 0,
                                "version": "2.8.12", "build": 2081200})
    st, body = req("GET", "https://member.bilibili.com/preupload?" + q, timeout=40)
    print("preupload http=%d" % st, flush=True)
    if st != 200:
        print("preupload failed: %s" % body[:400].decode("utf-8", "replace"))
        return 1
    info = json.loads(body.decode("utf-8"))
    if info.get("OK") != 1:
        print("preupload not OK: %s" % str(info)[:300])
        return 1

    upos_uri = info["upos_uri"]          # upos://ugcfxever/nXXXX.mp4
    auth = info["auth"]
    biz_id = info["biz_id"]
    chunk_size = info.get("chunk_size") or (4 * 1024 * 1024)
    chunks = (size + chunk_size - 1) // chunk_size
    endpoint = (info.get("endpoint") or info.get("endpoints")[0]).lstrip("/")
    path = "/" + upos_uri.split("://", 1)[1]   # ugcfxever/nXXXX.mp4
    base = "https://" + endpoint + path
    put_query = ""
    print("endpoint host=%s chunks=%d chunk_size=%d biz_id=%s" % (
        endpoint, chunks, chunk_size, biz_id), flush=True)

    # 1) 获取 upload_id
    st, b = req("POST", base + "?uploads&output=json", data=b"",
                headers=hdr(extra={"X-Upos-Auth": auth}), timeout=60)
    print("uploads http=%d body=%s" % (st, b[:200].decode("utf-8", "replace")), flush=True)
    if st != 200:
        return 1
    up = json.loads(b.decode("utf-8"))
    upload_id = up.get("upload_id")
    if not upload_id:
        print("no upload_id")
        return 1

    # 2) 逐片 PUT
    with open(VIDEO, "rb") as f:
        for i in range(chunks):
            data = f.read(chunk_size)
            if not data:
                break
            part_url = (base + ("?partNumber=%d&uploadId=%s&chunk=%d&chunks=%d&size=%d&start=%d&end=%d&total=%d"
                        % (i + 1, upload_id, i, chunks, len(data), i * chunk_size,
                           i * chunk_size + len(data), size)))
            ok = False
            for attempt in range(3):
                st, b = req("PUT", part_url, data=data,
                            headers=hdr(extra={"X-Upos-Auth": auth,
                                               "Content-Type": "application/octet-stream"}),
                            timeout=180)
                if st in (200, 204):
                    ok = True
                    break
                print("  part %d attempt %d http=%d %s" % (
                    i + 1, attempt, st, b[:120].decode("utf-8", "replace")), flush=True)
                time.sleep(2)
            if not ok:
                print("part %d failed" % (i + 1))
                return 1
            print("  part %d/%d uploaded (%d bytes)" % (i + 1, chunks, len(data)), flush=True)

    # 3) 完成上传
    st, b = req("POST", base + ("?output=json&name=%s&uploadId=%s&biz_id=%s"
                                      % (urllib.parse.quote(name), upload_id, biz_id)),
                data=json.dumps({"parts": [{"partNumber": j + 1, "eTag": "etag"}
                                            for j in range(chunks)]}).encode("utf-8"),
                headers=hdr(extra={"X-Upos-Auth": auth,
                                   "Content-Type": "application/json"}), timeout=90)
    print("complete http=%d body=%s" % (st, b[:300].decode("utf-8", "replace")), flush=True)
    if st != 200:
        return 1
    fin = json.loads(b.decode("utf-8"))
    if fin.get("OK") != 1:
        print("complete not OK: %s" % str(fin)[:300])
        return 1
    filename = path.split("/")[-1].split(".")[0]
    print("FILENAME=" + filename, flush=True)
    print("RESULT=" + json.dumps({"filename": filename, "biz_id": biz_id,
                                  "size": size, "title": name}), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
