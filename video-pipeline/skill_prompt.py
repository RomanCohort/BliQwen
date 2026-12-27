# -*- coding: utf-8 -*-
"""Craft an image prompt under prompt-craft rules using the local Occamy model (dev machine)."""
import json
import os
import re
import time
import urllib.request

OCCAMY_URL = "http://127.0.0.1:8091/v1/chat/completions"
OCCAMY_MODEL = "occamy"
HERE = os.path.dirname(os.path.abspath(__file__))
RULES_FILE = os.path.join(HERE, "skill_rules.txt")
LOG = os.path.join(HERE, "skill_prompt.log")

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


def _rules():
    with open(RULES_FILE, encoding="utf-8") as f:
        return f.read()


MAX_CRAFT_RETRIES = 3


def craft(idea, timeout=900, max_tries=None):
    """Return a caption for the idea, retrying with feedback on validation failure.

    Occamy sometimes writes too many words or uses a banned quality tag. Instead of
    dropping straight back to the raw idea, tell it exactly what was wrong and ask
    it to rewrite. Returns '' only after all retries fail (callers keep their
    existing raw-idea fallback as the last line of defence).
    """
    if max_tries is None:
        max_tries = MAX_CRAFT_RETRIES
    t0 = time.time()
    extra = ''
    for attempt in range(1, max_tries + 1):
        if not extra:
            user_msg = ("Picture idea: %s\n\nWrite this picture's caption (450-700 English words) "
                        'following the system rules. Output only JSON: {"caption": "..."}' % idea)
        else:
            user_msg = extra
        body = json.dumps({
            "model": OCCAMY_MODEL,
            "messages": [{"role": "system", "content": _rules()},
                         {"role": "user", "content": user_msg}],
            "temperature": 0.8,
            "stream": False,
        }).encode("utf-8")
        req = urllib.request.Request(OCCAMY_URL, data=body, headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                d = json.loads(r.read().decode("utf-8"))
        except Exception as exc:
            _log("occamy failed (attempt %d): %r" % (attempt, exc))
            return ""
        raw = d["choices"][0]["message"]["content"]
        m = re.search(r"\{.*\}", raw, re.S)
        if not m:
            _log("no json (attempt %d): %s" % (attempt, raw[:120]))
            if attempt < max_tries:
                extra = ("Picture idea: %s\n\nYour reply was not valid JSON. "
                         'Reply with ONLY: {"caption": "..."}' % idea)
                continue
            return ""
        try:
            cap = json.loads(m.group(0)).get("caption", "").strip()
        except Exception:
            _log("bad json (attempt %d)" % attempt)
            if attempt < max_tries:
                extra = ("Picture idea: %s\n\nYour reply was not valid JSON. "
                         'Reply with ONLY: {"caption": "..."}' % idea)
                continue
            return ""
        words = len(cap.split())
        low = cap.lower()
        bad = [b for b in BANNED if b in low]
        if cap and 350 <= words <= 900 and not bad:
            _log("ok words=%d elapsed=%ds attempt=%d" % (words, time.time() - t0, attempt))
            return cap
        _log("rejected words=%d banned=%r (attempt %d/%d)" % (words, bad, attempt, max_tries))
        if attempt >= max_tries:
            return ""
        bits = []
        if words > 900:
            bits.append("Your last caption had %d words, over the 900-word maximum. Shorten it to 600-750 words." % words)
        elif words < 350:
            bits.append("Your last caption was only %d words, under the 350-word minimum. Expand it to 450-700 words." % words)
        if bad:
            bits.append("Remove these banned phrases completely: %s." % ", ".join(bad))
        if not cap:
            bits.append("The caption field was empty.")
        extra = ("Picture idea: %s\n\nYour last attempt was rejected: %s\n\n"
                 "Rewrite the caption following all system rules (450-700 English words, "
                 'no banned terms). Output only JSON: {"caption": "..."}' % (idea, " ".join(bits)))
        time.sleep(1)

    return ""
