#!/usr/bin/env python3
"""地蛋与洋柿子 · 每日论文解读动态。

每天从《地蛋与洋柿子》(https://www.romancohort.cloud/potatoes/) 的稿件列表里
按日期轮换挑一篇，读它的 PDF 正文，用本地模型写一段解读，发成一条 B站动态。
正文末尾必须标明：100% AI 创作、虚构学术水刊。

只用 PDF 正文里出现过的事实（数字要能在正文里找到原样字符串），
模型给的解读里有正文里查不到的数字，就退回用稿件摘要，不硬发。
"""
import html
import json
import os
import re
import sys
from datetime import datetime

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
os.chdir(BASE_DIR)
sys.path.insert(0, BASE_DIR)

import requests

import config
import mirror_watch as mw

STATE_FILE = os.path.join(BASE_DIR, "data", "potatoes_dynamic_log.json")
LOG_FILE = os.path.join(BASE_DIR, "data", "logs", "potatoes_dynamic.log")

BASE_URL = "https://www.romancohort.cloud/potatoes"
PAPERS_JS = "/var/www/site/potatoes/assets/papers.js"
PDF_DIR = "/var/www/site/potatoes/papers"
GROUP_NAMES = {
    "main": "正刊 · 创刊号",
    "methods": "子刊 · Methods",
    "reviews": "子刊 · Reviews",
    "medicine": "子刊 · Medicine",
    "stupidity": "子刊 · Artificial Stupidity",
}
PDF_MAX_PAGES = 8
PDF_MAX_CHARS = 14000
INTERP_MIN = 120
INTERP_MAX = 380
LABEL = "⚠️ 100% AI 创作 ·《地蛋与洋柿子》是虚构学术水刊（NSSN 9469-7742，无 DOI 效力），别当真。"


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


def clean_text(s):
    s = html.unescape(str(s or ""))
    s = re.sub(r"<[^>]+>", "", s)
    return re.sub(r"\s+", " ", s).strip()


def load_papers():
    """读站点上的 papers.js（本地优先，读不到就从站点拉）。"""
    raw = ""
    try:
        with open(PAPERS_JS, "r", encoding="utf-8") as f:
            raw = f.read()
    except OSError:
        r = requests.get(f"{BASE_URL}/assets/papers.js", timeout=20)
        r.raise_for_status()
        raw = r.text
    m = re.search(r"var\s+PAPERS\s*=\s*(\[.*?\])\s*;", raw, re.S)
    if not m:
        raise RuntimeError("papers.js 里没找到 PAPERS 数组")
    papers = json.loads(m.group(1))
    for p in papers:
        p["t"] = clean_text(p.get("t"))
        p["d"] = clean_text(p.get("d"))
        p["by"] = clean_text(p.get("by"))
    return papers


def pick_paper(papers, today):
    """按日期轮换：同一个日期永远是同一篇，17 天轮一遍。"""
    if not papers:
        return None
    try:
        day = datetime.strptime(today, "%Y-%m-%d").toordinal()
    except ValueError:
        day = datetime.now().toordinal()
    return papers[day % len(papers)]


def extract_pdf_text(key):
    path = os.path.join(PDF_DIR, f"{key}.pdf")
    if not os.path.exists(path):
        r = requests.get(f"{BASE_URL}/papers/{key}.pdf", timeout=30)
        r.raise_for_status()
        tmp = os.path.join("/tmp", f"pt_{key}.pdf")
        with open(tmp, "wb") as f:
            f.write(r.content)
        path = tmp
    from pypdf import PdfReader

    reader = PdfReader(path)
    out = []
    total = 0
    for i, page in enumerate(reader.pages):
        if i >= PDF_MAX_PAGES:
            break
        try:
            txt = page.extract_text() or ""
        except Exception:
            txt = ""
        out.append(txt)
        total += len(txt)
        if total >= PDF_MAX_CHARS:
            break
    text = re.sub(r"[ \t]+", " ", "\n".join(out))
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    return text[:PDF_MAX_CHARS]


def _digits(s):
    return re.sub(r"\D", "", s)


def numbers_ok(interp, source):
    """解读里出现的多位数，必须在正文里找得到（去格式差异后）。"""
    src = _digits(source)
    bad = []
    for tok in re.findall(r"\d[\d,.]{1,}", interp):
        d = _digits(tok)
        if len(d) >= 2 and d not in src:
            bad.append(tok)
    return bad


def terms_ok(interp, source):
    """误报/漏报这类术语不要互换：正文里没有对应说法就退回摘要。"""
    src = source.lower()
    bad = []
    if "误报" in interp and "false positive" not in src and "假阳性" not in src:
        bad.append("误报")
    if "漏报" in interp and "false negative" not in src and "假阴性" not in src:
        bad.append("漏报")
    return bad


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


def interpret(paper, body):
    if not body.strip():
        log("PDF 没抽到文字，退回稿件摘要")
        return paper["d"]
    prompt = (
        f"下面是虚构学术刊物《地蛋与洋柿子》里一篇稿件的正文节选（标题：{paper['t']}）。\n"
        f"请写一段 {INTERP_MIN}–{INTERP_MAX} 字的解读，给非同行看：\n"
        f"- 只说正文里写了的东西；数字必须来自正文，一个都不许自己造\n"
        f"- 讲清：它在问什么问题、怎么做的、得到什么结果、作者自己承认的局限是什么（正文没有就不写）\n"
        f"- 不要标题、不要「本文」开头、不要列点、不要提“AI”“模型写稿”这类元信息\n"
        f"- 术语照原文：false negative 是漏报/假阴性，false positive 是误报/假阳性，不许互换\n"
        f"- 语言平实，像在跟人讲这篇稿子哪里有意思、哪里值得怀疑\n"
        f"- 直接输出正文\n\n"
        f"===== 正文节选 =====\n{body}"
    )
    try:
        resp = mw.or_client.chat.completions.create(
            model=config.OR_CHAT_MODEL,
            messages=[
                {"role": "system", "content": mw.persona_prompt()},
                {"role": "user", "content": prompt},
            ],
            max_tokens=700,
            **mw.no_think_extra(),
        )
        text = (resp.choices[0].message.content or "").strip()
    except Exception as e:
        log(f"模型调用失败：{e}，退回稿件摘要")
        return paper["d"]
    if len(text) < 60 or is_degenerate_outbound(text):
        log(f"模型输出退化（{len(text)} 字），退回稿件摘要")
        return paper["d"]
    bad = numbers_ok(text, body)
    if bad:
        log(f"解读里有正文查不到的数字 {bad}，退回稿件摘要")
        return paper["d"]
    bad_terms = terms_ok(text, body)
    if bad_terms:
        log(f"解读里术语和正文对不上 {bad_terms}，退回稿件摘要")
        return paper["d"]
    if len(text) > INTERP_MAX + 120:
        text = text[: INTERP_MAX + 120].rstrip() + "……"
    return text


def build_text(paper, interp):
    group = GROUP_NAMES.get(paper.get("g"), "正刊")
    by = paper.get("by") or ("RomanCohort" if paper.get("acc") == "tomato" else "Solanum Press")
    lines = [
        f"地蛋与洋柿子 · 论文每日解读",
        "",
        f"《{paper['t']}》",
        f"{group}｜{by}",
        "",
        interp,
        "",
        f"原稿 PDF {BASE_URL}/papers/{paper['k']}.pdf",
        f"期刊 {BASE_URL}/",
        "",
        LABEL,
    ]
    return "\n".join(lines).strip()


def main():
    dry_run = "--dry-run" in sys.argv

    cfg = config.get_raw_config()
    if not bool(cfg.get("POTATOES_DYNAMIC_ENABLED", True)):
        log("POTATOES_DYNAMIC_ENABLED=false，跳过")
        return 0

    today = datetime.now().strftime("%Y-%m-%d")
    state = load_json(STATE_FILE, [])
    if any(str(s.get("date")) == today for s in state):
        log(f"{today} 已经发过解读动态，跳过")
        return 0

    try:
        papers = load_papers()
    except Exception as e:
        log(f"读稿件列表失败：{e}")
        return 1
    paper = pick_paper(papers, today)
    if not paper:
        log("稿件列表为空，跳过")
        return 1

    body = ""
    try:
        body = extract_pdf_text(paper["k"])
        log(f"PDF 抽出 {len(body)} 字")
    except Exception as e:
        log(f"PDF 读取失败：{e}")

    interp = interpret(paper, body)
    text = build_text(paper, interp)
    log(f"今天选：{paper['k']}《{paper['t']}》")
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
        "key": paper["k"],
        "title": paper["t"],
        "dyn_id": dyn_id,
    })
    save_json(STATE_FILE, state)
    log(f"已发布 dyn_id={dyn_id}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
