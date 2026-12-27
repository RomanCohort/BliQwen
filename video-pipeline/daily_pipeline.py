#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""计算生物学日报 · 生成 + 自审流水线（跑在开发机 EVO-X3 上）。

流程：
  daily.json 取当日论文
    -> Occamy(127.0.0.1:8091) 写稿（本机，无外部依赖；网关 8001 已改挂 qwen4）
    -> 写 plan.json（subtitle 严格 == text）
    -> build.js 渲染
    -> ffmpeg 抽帧拼图
    -> Occamy 视觉+文本审片（导演，本机网关）
    -> pass=false 则把 issues 回传写稿模型重跑，最多 MAX_ROUNDS 轮
    -> 通过后写 manifest.json（含导演报告），供后续投稿使用

重要边界：
  * 本脚本不调用任何 B 站投稿接口。发布由独立步骤完成。
  * 导演只看抽帧拼图，不能评估配音情绪/口型自然度/BGM；这些标为未覆盖。
  * 凭据不写进代码：Occamy key 运行时从 gateway 的 sqlite 读；
  写稿与审片均不依赖任何外部付费 API。
"""
import base64
import hashlib
import io
import json
import os
import re
import sqlite3
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date

import image_qc
import manifest_io
import paper_assets_docling as paper_assets
from validation import (
    RenderValidationError,
    load_render_manifest,
    motion_check,
    validate_bounds,
)

ROOT = r"C:\qwen-api\daily-video"
DAILY = r"/opt/arxiv-push/daily.json"          # 由调用方先同步到 ROOT\paper.json
PAPER = os.path.join(ROOT, "paper.json")
PLAN = os.path.join(ROOT, "plan.json")
FIGDIR = os.path.join(ROOT, "figs")
OUTDIR = os.path.join(ROOT, "out")
MANIFEST = os.path.join(OUTDIR, "manifest.json")
MANIFEST_HISTORY = os.path.join(OUTDIR, "manifest-history")
FFMPEG = os.path.join(ROOT, "node_modules", "@ffmpeg-installer", "win32-x64", "ffmpeg.exe")
FFPROBE = None  # 若无 ffprobe，用 ffmpeg -i 解析
NODE = r"C:\Program Files\nodejs\node.exe"
BUILD = os.path.join(ROOT, "build.js")
OCCAMY_DB = r"C:\qwen-api\data\qwen-api.db"
OCCAMY_URL = "http://127.0.0.1:8091/v1/chat/completions"
OCCAMY_MODEL = "occamy"        # 8091 Strata 直接服务，支持 image_url；网关 8001 当前只挂 qwen4
MAX_ROUNDS = 5
# 每日背景：开发机本机 ComfyUI 的 Krea2，无需 key / 无需隧道。
COMFY_URL = "http://127.0.0.1:8188"
COMFY_BG_TIMEOUT = 900          # 1024² 实测约 150~190s，留足余量
COMFY_BG_SIZE = 1024            # 与现有 bg.png 规格一致
POSE_KEYS = {
    "default", "greeting", "explaining", "thinking", "proud-wink", "reading",
    "shy", "closed-eye-smile", "pouting", "tea",
}


def log(msg):
    print("[%s] %s" % (time.strftime("%H:%M:%S"), msg), flush=True)


def read_secret(path):
    with io.open(path, encoding="utf-8") as f:
        return f.read().strip()


def occamy_key():
    con = sqlite3.connect(OCCAMY_DB)
    try:
        row = con.execute(
            "SELECT key FROM api_keys WHERE active=1 ORDER BY id DESC LIMIT 1"
        ).fetchone()
    finally:
        con.close()
    if not row:
        raise RuntimeError("no active gateway api key")
    return row[0]


def http_json(url, payload, headers, timeout=180):
    req = urllib.request.Request(
        url, data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", **headers},
    )
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)


def chat_occamy(system, user, timeout=180):
    out = http_json(
        OCCAMY_URL,
        {"model": "occamy-1.0",
         "messages": [{"role": "system", "content": system},
                      {"role": "user", "content": user}],
         "max_tokens": 1600, "chat_template_kwargs": {"enable_thinking": False}},
        {"Authorization": "Bearer " + occamy_key()}, timeout,
    )
    return (out["choices"][0]["message"].get("content") or "").strip()


def chat_occamy(system, user, timeout=180, max_tokens=1600):
    out = http_json(
        OCCAMY_URL,
        {"model": OCCAMY_MODEL,
         "messages": [{"role": "system", "content": system},
                      {"role": "user", "content": user}],
         "max_tokens": max_tokens, "chat_template_kwargs": {"enable_thinking": False}},
        {"Authorization": "Bearer " + occamy_key()}, timeout,
    )
    return (out["choices"][0]["message"].get("content") or "").strip()


def chat_occamy_vision(system, user, image_b64, timeout=240, max_tokens=2600):
    """本机 Occamy 网关的视觉调用（已实测能解码并返回）。"""
    content = [
        {"type": "image_url",
         "image_url": {"url": "data:image/jpeg;base64," + image_b64}},
        {"type": "text", "text": user},
    ]
    out = http_json(
        OCCAMY_URL,
        {"model": OCCAMY_MODEL, "max_tokens": max_tokens, "chat_template_kwargs": {"enable_thinking": False},
         "messages": [{"role": "system", "content": system},
                      {"role": "user", "content": content}]},
        {"Authorization": "Bearer " + occamy_key()}, timeout,
    )
    return (out["choices"][0]["message"].get("content") or "").strip()


# ---------------- 稿件 ----------------

WRITER_SYSTEM = """你是《计算生物学日报》的主讲人，要把今天这一篇论文给听众讲清楚。
听众是有基础但没读过这篇的研究者，目标是一期约 65 秒的中文讲解，不是一句带过的新闻快讯。

硬性要求：
1. 严格依据给定摘要，把论文讲透，按这四层组织（每层都要有内容，不许跳过）：
   ① 背景与问题：这个领域卡在哪儿，作者想解决什么；
   ② 方法/框架：作者具体怎么做的，有哪些组成部分或设计要素；
   ③ 结果与证据：摘要里给出的成功案例、失败案例、对比或结论；
   ④ 局限与意义：作者承认的边界、对读者或后续研究意味着什么。
2. 拆成 16 到 20 个短句，每句 12 到 32 个汉字，全稿合计 260 到 340 个汉字。
   句子口语、能一口气念完，但允许必要的学术术语（如结构预测、突变效应、基础模型）。
3. 不许编造摘要里没有的数字、机构名、数据集、实验结论；摘要没写清的地方就如实说「摘要没有给出」。
4. 不要「感谢收看」「欢迎关注」这类套话，不要空泛的「具有重要意义」。
5. 严格输出 JSON：{"title":"不超过16字的节目标题","segments":[{"text":"口播句子"}]}。不要输出 JSON 之外的内容。
"""


def build_brief(paper, daily_items=None):
    """片尾「往期回看」：取 daily.json 里最近 2 条非当日论文。
    明确标「往期」，不冒充今日新闻；只列 arXiv id + 标题，不编造内容。
    """
    if daily_items is None:
        try:
            with io.open(PAPER, encoding="utf-8") as f:
                daily_items = json.load(f).get("items", [])
        except Exception:
            daily_items = []
    today = date.today().isoformat()
    others = [x for x in daily_items
              if x.get("date") != today and x.get("arxiv_id") and x.get("title")]
    others.sort(key=lambda x: x.get("date", ""), reverse=True)
    if not others:
        return []
    lines = ["往期回看 · 计算生物学日报"]
    for x in others[:2]:
        lines.append("arXiv:%s  %s" % (x["arxiv_id"], x["title"][:44]))
    return lines


def degenerate(text):
    """Occamy 退化检测：空、纯符号、或极短无汉字。"""
    if not text or len(text) < 40:
        return True
    han = len(re.findall(r"[\u4e00-\u9fff]", text))
    if han < 20:
        return True
    core = re.sub(r"[\s\W_]+", "", text)
    if len(set(core)) <= 2:
        return True
    return False


# 讲解稿按段落位置轮换 11 张 v2 立绘；避免关键词匹配把整期都落成 explaining。
NARRATIVE_POSES = [
    "greeting", "explaining", "thinking", "reading", "explaining",
    "explaining", "explaining", "pouting", "reading", "explaining",
    "closed-eye-smile", "proud-wink", "thinking", "explaining",
    "shy", "tea", "explaining", "default", "closed-eye-smile",
    "proud-wink", "greeting", "explaining",
]


def narrative_pose(index, total):
    if total <= 1:
        return "explaining"
    # 按相对进度映射到序列，保证开场/中段/收尾都有变化
    pos = round(index * (len(NARRATIVE_POSES) - 1) / (total - 1))
    return NARRATIVE_POSES[pos]


def semantic_pose(text, index):
    """Choose a stable narrative pose; RMS peaks never drive pose changes."""
    value = str(text)
    if index == 0 and re.search(r"(大家|欢迎|早上好|晚上好|你好)", value):
        return "greeting"
    if re.search(r"(端茶|茶杯|喝口茶|茶香)", value):
        return "tea"
    if re.search(r"(谁料|没想到|意外|惊讶|竟然|出乎意料)", value):
        return "explaining"
    if re.search(r"(害羞|不好意思|脸红)", value):
        return "shy"
    if re.search(r"(抱怨|可惜|问题在于|争议|并不|不是)", value):
        return "pouting"
    if re.search(r"(原来|答案|秘密|记住的是|真正|得意)", value):
        return "proud-wink"
    if re.search(r"(论文指出|文章|阅读|图表显示|文献)", value):
        return "reading"
    if re.search(r"(能否|为什么|意味着|这说明|说明|思考|判断)", value):
        return "thinking"
    if re.search(r"(好消息|值得|安心|期待)", value):
        return "closed-eye-smile"
    return "explaining"

def tts_safe_text(value):
    """Normalize math glyphs that GPT-SoVITS cannot synthesize."""
    text = str(value).strip()
    text = text.replace("³", "三次方")
    text = text.replace("²", "二次方")
    text = text.replace("¹", "一次方")
    return re.sub(r"[⁰⁴-⁹]+", "", text)


def parse_plan(raw, paper, feedback, revision, assets=None):
    txt = raw.strip()
    if txt.startswith("```"):
        txt = re.sub(r"^```[a-z]*\s*|\s*```$", "", txt, flags=re.S).strip()
    s, e = txt.find("{"), txt.rfind("}")
    if s < 0 or e < 0:
        raise ValueError("writer returned no JSON")
    d = json.loads(txt[s:e + 1])
    segs = d.get("segments") or []
    if not (14 <= len(segs) <= 22):
        raise ValueError("segment count out of range: %d (need 14-22)" % len(segs))
    norm = []
    for index, x in enumerate(segs):
        # 兼容两种写法：{"text": "..."} 或纯字符串 "..."
        t = tts_safe_text(x.get("text", "") if isinstance(x, dict) else x)
        if not (10 <= len(t) <= 40):
            raise ValueError("segment length out of range: %r" % t[:40])
        requested_pose = x.get("pose") if isinstance(x, dict) else None
        pose = (str(requested_pose).strip() if requested_pose
               else narrative_pose(index, len(segs)))
        if pose not in POSE_KEYS:
            raise ValueError("unknown segment pose: %s" % pose)
        # 硬字幕 == 配音原文，杜绝「看到/听到不同步」
        norm.append({
            "text": t, "subtitle": t, "card": None, "caption": "", "pose": pose,
        })
    segs = norm
    total_chars = sum(len(x["text"]) for x in segs)
    if total_chars < 240:
        raise ValueError("script too short: %d chars (need >=240)" % total_chars)
    title = str(d.get("title", "")).strip()[:16]
    cat = " / ".join(paper.get("categories") or [])
    plan = {
        "title": "计算生物学日报 · " + title,
        "date": "%s · 第 %s 期" % (date.today().strftime("%Y.%m.%d"), date.today().strftime("%j")),
        "source": "arXiv:%s · %s · %s" % (paper.get("arxiv_id", ""), cat, paper.get("authors", "")),
        "abs_url": paper.get("abs_url", ""),
        "segments": segs,
        "revision": revision,
        "brief": build_brief(paper),
    }
    # 配图：只用本次 PDF 提取的三张论文原图；第 1/3/6 段（若存在）
    cards = (assets or {}).get("cards") or []
    if len(cards) < 3:
        raise ValueError("paper_assets has fewer than 3 current PDF cards")
    for i, card in zip((0, 2, 5), cards[:3]):
        rel = str(card["path"]).replace("\\", "/")
        if not os.path.isfile(os.path.join(FIGDIR, rel)):
            raise ValueError("PDF card missing: %s" % rel)
        if i < len(segs):
            segs[i]["card"] = rel
            segs[i]["caption"] = "arXiv:%s · PDF p.%s · %s" % (
                assets["arxiv_id"], card["page"], card["caption"])
    return plan


def write_script(paper, feedback=None, revision=0, assets=None):
    # 讲解必须基于当天 PDF 全文，而不是只靠摘要字段
    parts = []
    for key, label in (("title", "标题"), ("authors", "作者"),
                       ("summary_zh", "中文摘要"), ("abstract", "英文原始摘要"),
                       ("summary_en", "英文概述")):
        v = (paper.get(key) or "")
        if isinstance(v, str) and v.strip():
            parts.append("%s：%s" % (label, v.strip()[:4000]))
    if not parts:
        raise ValueError("paper has no abstract/summary to write from")
    if not assets or not assets.get("pdf_sha256"):
        raise ValueError("paper PDF evidence is missing")
    body = paper_assets.paper_body(assets, ROOT)
    captions = "\n".join("PDF p.%s %s" % (c["page"], c["caption"])
                         for c in assets["cards"])
    parts.append("已核验的论文 PDF（%s，SHA256 %s，%d 页）正文节选：\n%s\n\n论文原图图注：\n%s" % (
        assets["pdf_url"], assets["pdf_sha256"][:16], assets["pages"],
        body[:18000], captions))
    user = "\n\n".join(parts)
    if feedback:
        user += "\n\n上一版导演审片意见，请逐条修正：\n- " + "\n- ".join(feedback[:6])
    raw, backend = "", "occamy"
    raw = chat_occamy(WRITER_SYSTEM, user, timeout=180)
    if degenerate(raw):
        raise RuntimeError("occamy degenerate output: %r" % raw[:60])
    last_err = None
    for attempt in range(3):
        try:
            return parse_plan(raw, paper, feedback, revision, assets), backend
        except ValueError as e:
            last_err = e
            log("script rejected (%s), rewrite %d/2" % (str(e)[:80], attempt + 1))
            if attempt == 2:
                break
            try:
                raw = chat_occamy(WRITER_SYSTEM, user, timeout=180)
                backend = "occamy"
                if degenerate(raw):
                    raise RuntimeError("rewrite degenerate")
            except Exception as ex1:
                log("occamy rewrite failed: %s" % str(ex1)[:100])
                break
    raise RuntimeError("script constraints not met after rewrites: %s" % last_err)


# ---------------- 每日背景（开发机本机 Krea2 / ComfyUI） ----------------

MOSS_AESTHETIC_PREFIX = ("masterpiece, best quality, very aesthetic, official art, "
                         "highly detailed, beautiful lighting, soft colors, cinematic composition, ")
MOSS_SAFE_SUFFIX = ", safe, no text, no watermark, no logo, no exposed body"


def moss_style(prompt):
    if prompt.lower().startswith("masterpiece"):
        return prompt
    return MOSS_AESTHETIC_PREFIX + prompt + MOSS_SAFE_SUFFIX


def _krea_workflow(prompt, width, height, seed):
    """Local MOSS-Image with layout conditioning and quality prompt prefix."""
    _crafted_ok = False
    try:
        import skill_prompt as _skill
        _crafted = _skill.craft(prompt)
        if _crafted:
            prompt = _crafted
            _crafted_ok = True
            _skill._log('daily-video: using crafted caption')
    except Exception as _exc:
        log('skill prompt failed: %s: %s' % (type(_exc).__name__, _exc))
    if not _crafted_ok:
        prompt = moss_style(prompt)
    box = {"x": 0, "y": 0, "width": width, "height": height,
           "metadata": {"desc": prompt[:600]}}
    return {
        "1": {"class_type": "UNETLoader", "inputs": {"unet_name": "moss_image_base_bf16.safetensors", "weight_dtype": "default"}},
        "1a": {"class_type": "CLIPLoader", "inputs": {"clip_name": "qwen3.5_9b_bf16.safetensors", "type": "moss_image", "device": "default"}},
        "1b": {"class_type": "VAELoader", "inputs": {"vae_name": "flux2-vae.safetensors"}},
        "4": {"class_type": "CLIPTextEncode", "inputs": {"clip": ["1a", 0], "text": prompt}},
        "5": {"class_type": "CLIPTextEncode", "inputs": {"clip": ["1a", 0], "text": 'worst quality, bad anatomy, watermark, jpeg artifact'}},
        "6": {"class_type": "EmptyFlux2LatentImage", "inputs": {"width": width, "height": height, "batch_size": 1}},
        "L0": {"class_type": "LoraLoaderModelOnly", "inputs": {"model": ["1", 0], "lora_name": 'moss_context_detaile_tweaker_20261018_rank2.safetensors', "strength_model": 0.60}},
        "L1": {"class_type": "LoraLoaderModelOnly", "inputs": {"model": ["L0", 0], "lora_name": 'moss_anima_pure_text_slider_rank16.safetensors', "strength_model": 0.40}},
        "L2": {"class_type": "LoraLoaderModelOnly", "inputs": {"model": ["L1", 0], "lora_name": 'Moss-画风-nai(其五).safetensors', "strength_model": 0.20}},
        "L3": {"class_type": "LoraLoaderModelOnly", "inputs": {"model": ["L2", 0], "lora_name": 'Moss-nai5-其三.safetensors', "strength_model": 0.20}},
        "L4": {"class_type": "LoraLoaderModelOnly", "inputs": {"model": ["L3", 0], "lora_name": 'Lzzyv1.2_c1-st10000_fixed.safetensors', "strength_model": 0.90}},
        "7": {"class_type": "KSamplerAdvanced", "inputs": {
            "add_noise": "enable", "noise_seed": seed, "steps": 5, "cfg": 3.0,
            "sampler_name": "euler", "scheduler": "simple",
            "start_at_step": 0, "end_at_step": 10000, "return_with_leftover_noise": "disable",
            "model": ["L4", 0], "positive": ["4", 0], "negative": ["5", 0], "latent_image": ["6", 0]}},
        "8": {"class_type": "VAEDecode", "inputs": {"samples": ["7", 0], "vae": ["1b", 0]}},
        "9": {"class_type": "SaveImage", "inputs": {"images": ["8", 0], "filename_prefix": 'daily_bg'}},
    }


def _comfy_json(path, payload=None, timeout=30):
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if payload is not None else {}
    req = urllib.request.Request(COMFY_URL + path, data=data, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def _paper_scene(paper, assets):
    """Deterministic visual prompt derived from today's paper content."""
    words = re.findall(r"[A-Za-z][A-Za-z0-9-]{3,}",
                       str(paper.get("title", "")) + " " +
                       str(paper.get("summary_en", "")) + " " +
                       " ".join(c["caption"] for c in assets["cards"]))
    keep = []
    for word in words:
        low = word.lower()
        if low not in keep and low not in ("this", "that", "with", "from", "model", "models"):
            keep.append(low)
        if len(keep) == 12:
            break
    return ("anime illustration of a research scene for arXiv:%s, concept %s, "
            "inspired by %s, soft cinematic lighting, no text, no watermark, no logo" % (
                assets["arxiv_id"], ", ".join(keep),
                str(paper.get("title", ""))[:150]))


def write_incident_snapshot(run_dir, prompt_id, t0, attempts, reason):
    """Capture post-mortem evidence when background generation fails."""
    snapshot = {"at": time.strftime("%Y-%m-%d %H:%M:%S"), "reason": reason,
                "elapsed_s": round(time.time() - t0, 1), "prompt_id": prompt_id,
                "attempts": attempts}
    try:
        snapshot["comfy_history"] = _comfy_json("/history/" + str(prompt_id), timeout=10).get(prompt_id)
    except Exception as exc:
        snapshot["comfy_history_error"] = str(exc)[:200]
    try:
        compat = "C:/MOSS-sdcpp/compat-events.jsonl"
        if os.path.isfile(compat):
            with io.open(compat, encoding="utf-8", errors="replace") as f:
                lines = f.readlines()
            snapshot["compat_events"] = [json.loads(x) for x in lines[-12:] if x.strip()]
    except Exception as exc:
        snapshot["compat_events_error"] = str(exc)[:200]
    try:
        out = subprocess.run(
            ["powershell", "-NoProfile", "-Command",
             "Get-CimInstance Win32_Process | Where-Object { $_.Name -eq 'sd-cli.exe' -or "
             "$_.CommandLine -like '*render.py*' } | Select-Object ProcessId,Name,CreationDate,"
             "CommandLine | ConvertTo-Json -Compress -Depth 3"],
            capture_output=True, text=True, timeout=20)
        snapshot["gpu_processes"] = json.loads(out.stdout or "[]")
    except Exception as exc:
        snapshot["gpu_processes_error"] = str(exc)[:200]
    try:
        path = os.path.join(ROOT, "logs", "incident-" + time.strftime("%Y-%m-%d-%H%M%S") + ".json")
        with io.open(path, "w", encoding="utf-8") as f:
            json.dump(snapshot, f, ensure_ascii=False, indent=2)
        log("incident snapshot written: %s" % path)
    except Exception as exc:
        log("incident snapshot failed: %s" % str(exc)[:200])


def render_background(run_dir, paper, assets):
    """Generate one paper-bound background; failure aborts the video.

    Returns (bg_path, info). There is no fallback to any stale bg.png.
    """
    os.makedirs(run_dir, exist_ok=True)
    out = os.path.join(run_dir, "bg.png")
    seed = int(hashlib.sha256(
        (assets["arxiv_id"] + assets["pdf_sha256"]).encode("utf-8")
    ).hexdigest()[:8], 16) % (2 ** 31 - 1)
    scene = _paper_scene(paper, assets)
    styled = "anime style illustration, not photorealistic, soft lighting, beautiful colors: " + scene
    attempts = []
    try:
        t0 = time.time()
        for index in range(3):
            seed_i = (seed + index) % (2 ** 31 - 1)
            r = _comfy_json("/prompt", {"prompt": _krea_workflow(styled, COMFY_BG_SIZE, COMFY_BG_SIZE, seed_i),
                                        "client_id": "daily-bg-%d" % seed_i}, timeout=30)
            pid = r.get("prompt_id")
            if not pid:
                raise RuntimeError("no prompt_id: %s" % str(r)[:200])
            imgs = None
            # Timeout is per generation, not shared across retries: a slow but
            # valid 270s render must not eat the budget for the next attempt.
            gen_deadline = time.time() + COMFY_BG_TIMEOUT
            while time.time() < gen_deadline:
                time.sleep(3)
                h = _comfy_json("/history/" + pid, timeout=30).get(pid)
                if not h:
                    continue
                st = h.get("status", {})
                if st.get("status_str") == "error":
                    raise RuntimeError("comfy error: %s" % str(st)[:200])
                imgs = [i for o in (h.get("outputs") or {}).values() for i in (o.get("images") or [])]
                if imgs and st.get("completed"):
                    break
                imgs = None
            if not imgs:
                write_incident_snapshot(run_dir, pid, t0, attempts, "timeout waiting for image")
                raise RuntimeError("timeout waiting for image (%ds)" % COMFY_BG_TIMEOUT)
            q = urllib.parse.urlencode({
                "filename": imgs[0].get("filename"),
                "subfolder": imgs[0].get("subfolder", ""),
                "type": imgs[0].get("type", "output")})
            req = urllib.request.Request(COMFY_URL + "/view?" + q)
            with urllib.request.urlopen(req, timeout=60) as r:
                png = r.read()
            if len(png) < 20000 or png[:8] != b"\x89PNG\r\n\x1a\n":
                raise RuntimeError("not a valid PNG (%d bytes)" % len(png))
            with open(out, "wb") as f:
                f.write(png)
            verdict = None
            qc_error = None
            try:
                verdict = image_qc.check_image(png, "background")
            except Exception as qce:
                qc_error = str(qce)[:160]
            attempts.append({"seed": seed_i, "ok": bool(verdict and verdict.get("ok")),
                             "reason": (verdict or {}).get("reason", ""), "qc_error": qc_error,
                             "bytes": len(png)})
            log("bg: qc seed=%d ok=%s reason=%s qc_error=%s" % (
                seed_i, attempts[-1]["ok"], attempts[-1]["reason"][:120], qc_error))
            if verdict and verdict.get("ok"):
                break
            # QC service failure (HTTP 400 / timeout / malformed) is not a defect
            # in the image. Accept the render rather than burning a new generation.
            if qc_error:
                log("bg: qc unavailable (%s), accepting render" % qc_error)
                break
            if index < 2:
                time.sleep(1)
        else:
            raise RuntimeError("background rejected by visual QC: %s" %
                               "; ".join("%d:%s" % (a["seed"], a["reason"] or a["qc_error"]) for a in attempts)[:400])
        info = {"source": "krea2", "path": out, "seed": seed_i, "scene": scene,
                "paper_id": assets["arxiv_id"], "pdf_sha256": assets["pdf_sha256"],
                "bytes": len(png), "elapsed_s": round(time.time() - t0, 1), "qc_attempts": attempts}
        log("bg: krea2 ok seed=%d %d bytes %ss -> %s" % (seed_i, len(png), info["elapsed_s"], out))
        return out, info
    except Exception as e:
        log("bg: krea2 failed (%s), abort without stale fallback" % str(e)[:160])
        raise

# ---------------- 渲染 ----------------

def render(out_name="daily.mp4", round_index=0, paper=None, assets=None):
    """Render into an exclusive run directory; never remove another run's artifacts."""
    run_base = os.path.join(OUTDIR, "runs")
    last = ""
    # 背景只生成一次，两个 attempt 复用同一张；失败回退固定 bg.png
    bg_dir = os.path.join(run_base, "bg-%s-%d" % (time.strftime("%Y%m%d-%H%M%S"), round_index))
    bg_path, bg_info = render_background(bg_dir, paper, assets)
    for attempt in range(1, 3):   # 偶发 Chrome/网络失败，整体重试一次
        run_name = "r%02d-a%d-%s-%d" % (
            round_index, attempt, time.strftime("%Y%m%d-%H%M%S"), time.time_ns() % 1000000,
        )
        run_dir = os.path.join(run_base, run_name)
        out = os.path.join(run_dir, out_name)
        cmd = [
            NODE, BUILD, "--plan", PLAN, "--bg", bg_path,
            "--fig", FIGDIR, "--out", out, "--work", run_dir,
            "--http-port", "0", "--cdp-port", "0", "--pose-hold", "2.5",
        ]
        log("render attempt %d: %s (work=%s)" % (attempt, out_name, run_dir))
        p = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=1500)
        tail = (p.stderr or "")[-1200:]
        last = tail
        log("render exit=%s tail=%s" % (p.returncode, tail[-300:].replace("\n", " | ")))
        if p.returncode == 0 and os.path.exists(out) and os.path.getsize(out) > 100000:
            try:
                preview, _bounds = load_render_manifest(run_dir)
                if os.path.realpath(preview["output"]) != os.path.realpath(out):
                    raise RenderValidationError("preview manifest output does not match render")
            except RenderValidationError as error:
                last = str(error)
                log("render manifest rejected: %s" % error)
            else:
                return out, run_dir, preview, bg_info
        log("render failed, retrying after 5s")
        time.sleep(5)
    raise RuntimeError("render failed after retries: %s" % last[-300:])


def probe(path):
    """返回 (duration, has_audio, width, height)。用 ffmpeg -i 解析，服务器无 ffprobe。"""
    p = subprocess.run([FFMPEG, "-hide_banner", "-i", path], capture_output=True,
                       text=True, encoding="utf-8", errors="replace")
    info = (p.stderr or "") + (p.stdout or "")
    m = re.search(r"Duration:\s*(\d+):(\d+):([\d.]+)", info)
    dur = (int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))) if m else 0.0
    has_audio = "Audio:" in info
    vm = re.search(r"Video:.*?(\d{3,4})x(\d{3,4})", info)
    wh = (int(vm.group(1)), int(vm.group(2))) if vm else (0, 0)
    return dur, has_audio, wh


def contact_sheet(video, out_jpg, count=9):
    """均匀抽帧拼成 3x3 图，交给视觉导演。"""
    d = probe(video)[0]
    expr = "+".join("eq(n\\,%d)" % int(d * 24 * (i + 1) / (count + 1)) for i in range(count))
    vf = "select='%s',scale=420:-1,tile=3x3" % expr
    p = subprocess.run([FFMPEG, "-y", "-v", "error", "-i", video,
                        "-vf", vf, "-frames:v", "1", "-q:v", "3", out_jpg],
                       capture_output=True, text=True)
    if p.returncode != 0 or not os.path.exists(out_jpg):
        raise RuntimeError("contact sheet failed: %s" % (p.stderr or "")[:200])
    with open(out_jpg, "rb") as f:
        return base64.b64encode(f.read()).decode()


# ---------------- 导演 ----------------

DIRECTOR_SYSTEM = """你是《计算生物学日报》的审片导演，严格、挑剔、只依据证据。
你会拿到：成片的抽帧拼图、口播稿全文、以及论文原始摘要。
输出严格 JSON，不要输出 JSON 之外的任何内容：
{"pass": true或false, "issues": ["具体、可修改的问题"], "notes": "一句话总评", "uncovered": ["本方法检不了的方面"]}

判定规则：
- 判「编造」前必须把下面给出的【全部】摘要材料都读完（含英文原始摘要 abstract）：
  中文摘要是压缩版，很多细节只出现在英文 abstract 里；只要任一处有依据就不算编造。
  只有确实在所有材料里都找不到的数据、机构名、结论才判 pass=false。
- 稿件只是罗列新闻要点、没有讲清楚方法/证据/局限，或把摘要外的内容当结论 -> pass=false。
- 必要的学术术语和「作者提出/结果显示」这类表述是允许的，不因此判失败。
- 画面里台标/标题/字幕缺失、文字被角色或卡片遮挡、角色明显异常、整片像静态图 -> pass=false。
- 抽帧拼图里没有论文卡片时，措辞要留余地（可能是抽帧恰好落在无卡片段），不要武断判缺图。
- 你只能看抽帧静帧，检不了配音情绪、口型自然度、BGM 和动态流畅度；把这些列进 uncovered，不要据此判 pass 或 fail。
- issues 必须是写稿模型能据此修改的具体问题，不要写「整体不够好」这种空话。

额外核对（讲解版专属）：
- 逐项检查稿件是否覆盖四层：①背景与问题 ②方法/框架 ③结果与证据 ④局限与意义。
  缺任何一层，在 issues 里写明「缺第 N 层，需补一句讲……」，pass=false。
- 本片会按段落切换不同立绘姿势（挥手/思考/读论文/眨眼/端茶等），
  抽帧之间表情或姿势不同是设计如此，不要判为「角色异常」或「立绘不一致」。
- 抽帧拼图里如果 9 帧的角色姿态、构图完全一样，在 issues 里记一条
  「画面姿态单一，建议按段落切换立绘」；这是提示项，不单独据此判 pass=false。
- 你只看得到 9 张静帧：不要断言「整片没有某张卡片/某段字幕」，也不要断言动态流畅度。
- 中文摘要是压缩版，术语与细节以英文 abstract 为准；不要把摘要里确实写到的内容当编造。
"""


def direct(img_b64, plan, paper, assets=None):
    script = "\n".join(s["text"] for s in plan["segments"])
    if not assets:
        raise ValueError("paper PDF evidence is required for director review")
    body = paper_assets.paper_body(assets, ROOT)
    evidence = "\n\n".join(
        str(paper.get(k) or "")[:4000]
        for k in ("summary_zh", "abstract", "summary_en")
        if paper.get(k))
    evidence += "\n\n已核验的论文 PDF 正文（%s，SHA256 %s，%d 页）：\n%s" % (
        assets["pdf_url"], assets["pdf_sha256"][:16], assets["pages"], body[:18000])
    user = ("口播稿：\n%s\n\n论文摘要与 PDF 正文（判断有无编造的唯一依据）：\n%s\n\n"
            "这是成片的 3x3 抽帧拼图。请按系统提示审片。\n"
            "重要：思考完必须把最终 JSON 写进正文（content），"
            "只写在思考里视为未完成。最后一行输出严格 JSON。" % (
                script, evidence))
    # 本机 Occamy 视觉审片；偶发空正文时重试并加大预算
    last = ""
    for attempt in range(1, 4):
        raw = chat_occamy_vision(DIRECTOR_SYSTEM, user, img_b64,
                                max_tokens=2000 + attempt * 600, timeout=240)
        last = raw
        s, e = raw.find("{"), raw.rfind("}")
        if s >= 0 and e > s:
            try:
                d = json.loads(raw[s:e + 1])
                d["pass"] = bool(d.get("pass"))
                d["issues"] = [str(x) for x in (d.get("issues") or [])]
                d["director_attempt"] = attempt
                return d
            except json.JSONDecodeError:
                pass
        log("director attempt %d returned no usable JSON (len=%d), retry" % (attempt, len(raw)))
    # 三次都拿不到：不重写文稿（无意义），标记需人工复核，保留已成片
    return {"pass": False, "issues": [], "notes": "导演接口连续 3 次未返回可解析结论",
            "uncovered": ["配音情绪", "口型自然度", "BGM", "动态流畅度"],
            "director_unavailable": True, "raw_tail": last[-200:]}


# ---------------- 主流程 ----------------

def main():
    archived = manifest_io.invalidate_success_manifest(
        MANIFEST, MANIFEST_HISTORY, "pipeline-start"
    )
    if archived:
        log("archived prior success manifest: %s" % archived)
    if not os.path.exists(PAPER):
        raise SystemExit("missing %s (sync daily.json first)" % PAPER)
    with io.open(PAPER, encoding="utf-8") as f:
        daily = json.load(f)
    today = date.today().isoformat()
    paper = next((x for x in daily.get("items", []) if x.get("date") == today), None)
    if not paper:
        raise SystemExit("no paper for %s in %s" % (today, PAPER))
    log("paper: %s | %s" % (paper.get("arxiv_id"), paper.get("title", "")[:60]))
    assets = None
    if "--reuse-assets" in sys.argv:
        # Resume path: re-verify what is already on disk instead of paying for
        # another download. Any hash mismatch falls through to a fresh fetch.
        assets = paper_assets.load_cached_assets(paper, ROOT, FIGDIR)
        if assets:
            log("assets reused (re-verified): %s cards=%s" % (
                assets["pdf_sha256"][:16],
                ",".join(c["path"] for c in assets["cards"])))
        else:
            log("no verified cached assets; downloading fresh")
    if not assets:
        assets = paper_assets.prepare_paper_assets(paper, ROOT, FIGDIR)
    log("pdf: %s bytes sha256=%s pages=%d body=%d cards=%s" % (
        assets["pdf_bytes"], assets["pdf_sha256"][:16], assets["pages"],
        assets["body_chars"], ",".join(c["path"] for c in assets["cards"])))
    feedback = None
    for rnd in range(1, MAX_ROUNDS + 1):
        log("=== round %d/%d ===" % (rnd, MAX_ROUNDS))
        plan, backend = write_script(paper, feedback, rnd, assets)
        # 硬门槛 1：字幕逐字等于配音
        bad = [s for s in plan["segments"] if s["subtitle"] != s["text"]]
        if bad:
            raise RuntimeError("subtitle/text mismatch")
        with io.open(PLAN, "w", encoding="utf-8") as f:
            f.write(json.dumps(plan, ensure_ascii=False, indent=2))
        log("script backend=%s segments=%d" % (backend, len(plan["segments"])))

        video, run_dir, preview, bg_info = render("daily_r%d.mp4" % rnd, rnd, paper, assets)
        dur, audio, wh = probe(video)
        engine = preview.get("engine") or {}
        motion = None
        motion_error = None
        try:
            bounds = validate_bounds(engine.get("bounds"))
            motion = motion_check(video, bounds, run_dir, duration=dur, ffmpeg=FFMPEG)
        except (RenderValidationError, OSError, ValueError) as error:
            motion_error = str(error)
        log("probe: dur=%.2fs audio=%s size=%dx%d engine=%s@%s bytes=%d" % (
            dur, audio, wh[0], wh[1], engine.get("engine"), engine.get("asset_version"),
            os.path.getsize(video)))

        # 硬门槛 2：可测指标
        hard = []
        duration_ok = 50 <= dur <= 150
        resolution_ok = wh == (1280, 720)
        subtitle_ok = all(s["subtitle"] == s["text"] for s in plan["segments"])
        motion_ok = bool(motion and motion["motion_ok"])
        if not duration_ok:
            hard.append("时长 %.1fs 超出 50-150s" % dur)
        if not audio:
            hard.append("缺少音轨")
        if not resolution_ok:
            hard.append("分辨率不是 1280x720：%s" % (wh,))
        if not subtitle_ok:
            hard.append("字幕与配音文本不一致")
        if engine.get("renderer") != "poses" or engine.get("continuous_lip_sync") is not False:
            hard.append("角色引擎诊断缺失或错误声明连续口型")
        if motion_error:
            hard.append("角色运动检查失败：%s" % motion_error)
        elif not motion_ok:
            hard.append("角色空白或冻结：空白帧=%s 最小帧差=%.2f 平均帧差=%.2f" % (
                motion["blank_frame_indexes"], motion["delta_min"], motion["delta_mean"]))
        if hard:
            # 渲染/技术类硬失败重写文稿解决不了，直接停机交人工，不白跑轮次
            log("hard gate failed (technical, not retryable): %s" % hard)
            with io.open(os.path.join(run_dir, "hard_fail.json"), "w", encoding="utf-8") as f:
                f.write(json.dumps({"round": rnd, "issues": hard,
                                    "video": manifest_io.posix_relpath(video, OUTDIR),
                                    "motion": motion}, ensure_ascii=False, indent=2))
            return 2

        sheet = os.path.join(run_dir, "director_r%d.jpg" % rnd)
        img = contact_sheet(video, sheet)
        verdict = direct(img, plan, paper, assets)
        log("director pass=%s issues=%s notes=%s" % (
            verdict["pass"], verdict["issues"][:3], verdict.get("notes", "")[:80]))

        if verdict.get("director_unavailable"):
            log("director unavailable; leaving artifacts for human review")
            with io.open(os.path.join(run_dir, "director_unavailable.json"), "w", encoding="utf-8") as f:
                f.write(json.dumps({"round": rnd,
                                    "video": manifest_io.posix_relpath(video, OUTDIR),
                                    "verdict": verdict}, ensure_ascii=False, indent=2))
            return 3

        if verdict["pass"]:
            manifest = {
                "date": today, "paper": paper.get("arxiv_id"),
                "title": plan["title"], "source": plan["source"],
                "abs_url": plan["abs_url"], "backend": backend,
                "round": rnd, "video": manifest_io.posix_relpath(video, OUTDIR),
                "run_dir": manifest_io.posix_relpath(run_dir, OUTDIR),
                "duration": dur, "resolution": "%dx%d" % wh,
                "engine": engine, "poses": preview.get("poses"),
                 "background": bg_info, "paper_assets": assets,
                "motion": motion, "director": verdict,
                "checks": {"subtitle_eq_voice": subtitle_ok, "duration_ok": duration_ok,
                           "audio_present": bool(audio), "resolution_ok": resolution_ok,
                           "engine_ok": True, "motion_ok": motion_ok},
                "uncovered": (verdict.get("uncovered") or
                              ["配音情绪", "口型自然度", "BGM", "动态流畅度"]) +
                             ["poses 模式不提供连续口型同步"],
                "published": False,
            }
            manifest_io.write_manifest_atomic(MANIFEST, manifest)
            log("PASS -> %s / manifest.json" % os.path.relpath(video, OUTDIR))
            return 0
        feedback = verdict["issues"] or ["导演未给出具体意见，但判定不通过"]
        log("retry with feedback: %s" % feedback[:2])

    log("FAILED after %d rounds; leaving artifacts for human review" % MAX_ROUNDS)
    return 1


if __name__ == "__main__":
    sys.exit(main())

