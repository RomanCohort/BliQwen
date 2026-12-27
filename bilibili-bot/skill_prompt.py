# -*- coding: utf-8 -*-
"""Craft an image prompt under prompt-craft rules using the local Qwen4 model.

Flow: paper keywords/title/summary -> Qwen4 (8095 via 8096) with skill_rules.txt -> caption.
Returns '' on any failure so the caller can fall back to its legacy template.
"""
import json
import os
import re
import time
import urllib.request
from pathlib import Path

ROOT = Path(os.environ.get("BILI_BOT_ROOT") or Path(__file__).resolve().parent)
OCCAMY_URL = "http://127.0.0.1:8096/v1/chat/completions"
OCCAMY_MODEL = "qwen4"
RULES_FILE = os.environ.get("SKILL_RULES_FILE") or str(ROOT / "skill_rules.txt")
LOG = os.environ.get("SKILL_LOG_FILE") or str(ROOT / "logs" / "skill_prompt.log")

BANNED = ("masterpiece", "best quality", "8k", "ultra detailed", "cinematic",
          "dramatic lighting", "film grain", "paper fibre", "offset ink",
          "dry-brush", "one coarse visible grain layer")


def _log(msg):
    line = "[%s] %s" % (time.strftime("%Y-%m-%d %H:%M:%S"), msg)
    print(line, flush=True)
    try:
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass


def _keywords(item, limit=10):
    words = re.findall(r"[A-Za-z][A-Za-z0-9-]{3,}",
                       str(item.get("title", "")) + " " + str(item.get("summary_en", "")))
    keep = []
    for w in words:
        low = w.lower()
        if low not in keep and low not in ("this", "that", "with", "from", "model", "models"):
            keep.append(low)
        if len(keep) == limit:
            break
    return keep


def _rules():
    with open(RULES_FILE, encoding="utf-8") as f:
        return f.read()


def _ask(user, timeout=300):
    body = json.dumps({
        "model": OCCAMY_MODEL,
        "messages": [{"role": "system", "content": _rules()},
                     {"role": "user", "content": user}],
        "temperature": 0.8,
        "stream": False,
        "chat_template_kwargs": {"enable_thinking": False},
    }).encode("utf-8")
    req = urllib.request.Request(OCCAMY_URL, data=body,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        d = json.loads(r.read().decode("utf-8"))
    return d["choices"][0]["message"]["content"]


def craft_image_prompt(item, today, timeout=300):
    t0 = time.time()
    title = str(item.get("title", ""))[:300]
    summary = str(item.get("summary_en", ""))[:1200]
    kw = ", ".join(_keywords(item))
    user = ("Paper title: %s\nAbstract: %s\nKeywords: %s\n\n"
            "Write this picture's caption (450-700 English words) following the system rules. "
            'Output only JSON: {"caption": "..."}' % (title, summary, kw))
    try:
        raw = _ask(user, timeout=timeout)
    except Exception as exc:
        _log("qwen4 call failed: %r" % (exc,))
        return ""
    m = re.search(r"\{.*\}", raw, re.S)
    if not m:
        _log("no json in reply: %s" % raw[:160])
        return ""
    try:
        caption = json.loads(m.group(0)).get("caption", "").strip()
    except Exception as exc:
        _log("json parse failed: %r" % (exc,))
        return ""
    words = len(caption.split())
    low = caption.lower()
    bad = [b for b in BANNED if b in low]
    if not caption or not (350 <= words <= 900) or bad:
        _log("rejected words=%d banned=%r" % (words, bad))
        return ""
    _log("ok words=%d elapsed=%ds" % (words, time.time() - t0))
    return caption
