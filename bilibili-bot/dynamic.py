import requests
import json
import base64
import hashlib
import re
import time
import os
from datetime import datetime
from openai import OpenAI
from local_moss import BASE_URL as MOSS_URL, KEY_FILE as MOSS_KEY_FILE, _check_png

# ========== 配置 ==========
from config import *

DYNAMIC_LOG_FILE = "data/dynamic_log.json"
PERMANENT_MEMORY_FILE = "data/permanent_memory.json"
ARXIV_DAILY_FILE = os.environ.get("ARXIV_DAILY_FILE") or "/opt/arxiv-push/daily.json"


headers = {
    "Cookie": f"SESSDATA={SESSDATA}; bili_jct={BILI_JCT}; DedeUserID={DEDE_USER_ID}",
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
    "Referer": "https://www.bilibili.com"
}

or_client = OpenAI(
    api_key=OR_API_KEY,
    base_url=OR_BASE_URL,
    timeout=90,
    max_retries=1,
)

# ========== 工具函数 ==========
def _no_think_extra():
    """本地网关（Occamy/Qwen）要显式关思维链，否则 reasoning 吃光 max_tokens，
    HTTP 200 但 content 是空串。"""
    base = str(OR_BASE_URL or "")
    if "127.0.0.1" in base or "localhost" in base:
        return {"extra_body": {"chat_template_kwargs": {"enable_thinking": False}}}
    return {}

def load_json(path, default):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except:
        return default

def save_json(path, data):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def load_today_paper():
    """Load today's paper from the same daily.json used by the text arXiv post."""
    from config import get_raw_config
    cfg = get_raw_config()
    daily_file = str(cfg.get("ARXIV_DAILY_FILE") or ARXIV_DAILY_FILE)
    today = datetime.now().strftime("%Y-%m-%d")
    data = load_json(daily_file, {})
    for item in data.get("items") or []:
        if str(item.get("date", "")) == today:
            if not item.get("arxiv_id") or not item.get("title"):
                raise ValueError("today's paper is missing arxiv_id/title")
            return item, today
    raise FileNotFoundError("no paper for %s in %s" % (today, daily_file))


def paper_brief(item):
    """Return the paper evidence injected into both writer and image prompts."""
    categories = " / ".join(item.get("categories") or [])
    summary = str(item.get("summary_zh") or item.get("abstract") or "").strip()
    return (
        "【今天真实读到的论文（唯一内容依据）】\n"
        "arXiv:%s\n标题：%s\n作者：%s\n分类：%s\n"
        "摘要：%s\n原文：%s" % (
            item.get("arxiv_id", ""), item.get("title", ""),
            item.get("authors", ""), categories, summary[:1200],
            item.get("abs_url", "")))

# ========== 生成动态文案和图片prompt ==========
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


def generate_dynamic_content(item):
    """Write a short post grounded in today's paper evidence."""
    perm = load_json(PERMANENT_MEMORY_FILE, [])
    perm_section = ""
    if perm:
        perm_section = "\n【你的自我认知】\n" + "\n".join([p["text"] for p in perm[-20:]])

    # 读取历史动态，避免重复
    history_log = load_json(DYNAMIC_LOG_FILE, [])
    history_section = ""
    if history_log:
        recent_dynamics = [h.get("text", "") for h in history_log[-10:] if h.get("text")]
        if recent_dynamics:
            history_section = "\n【最近发过的动态（不要重复类似内容）】\n" + "\n".join([f"- {d[:50]}..." if len(d) > 50 else f"- {d}" for d in recent_dynamics])

    now = datetime.now()
    today_str = now.strftime("%Y-%m-%d")

    # 今天真实做过的事：看过哪些视频、发过哪些评论。动态只许围绕这些写，不许编场景。
    activity_section = ""
    try:
        watch = load_json("data/watch_log.json", [])
        today_watch = [w for w in watch if str(w.get("time", "")).startswith(today_str)]
        plog = load_json("data/proactive_log.json", [])
        today_comments = [e for e in plog if str(e.get("time", "")).startswith(today_str)]
        lines = []
        for w in today_watch[-12:]:
            acts = "、".join(w.get("actions") or [])
            lines.append(
                f"- {str(w.get('time', ''))[-5:]} 看了《{w.get('title', '')}》"
                f"（UP：{w.get('up_name', '')}），评分 {w.get('score', '')}/10"
                + (f"，做了：{acts}" if acts else "")
            )
        for e in today_comments[-8:]:
            lines.append(
                f"- {str(e.get('time', ''))[-5:]} 在《{e.get('title', '')}》下面评论："
                f"「{e.get('comment', '')}」"
            )
        if lines:
            activity_section = (
                "\n【今天真实做过的事（只能依据这些写，不许编造其他场景）】\n" + "\n".join(lines)
            )
        else:
            activity_section = "\n【今天还没有真实的活动记录】\n（没有记录就直说今天还没看视频，不要编造做过的事）"
    except Exception as e:
        print(f"⚠️ 读取今日活动失败：{e}")

    hour = now.hour
    time_hint = ""
    if hour < 6:
        time_hint = "现在是深夜/凌晨"
    elif hour < 12:
        time_hint = "现在是上午"
    elif hour < 18:
        time_hint = "现在是下午"
    else:
        time_hint = "现在是晚上"

    from config import get_raw_config
    _dyn_cfg = get_raw_config()
    bot_name = _dyn_cfg.get("BOT_NAME", "Bot")
    prompt = f"""你是{bot_name}，请依据今天真实读到的论文写一条 B 站动态。{perm_section}

{time_hint}。{paper_brief(item)}
{activity_section}{history_section}

风格要求：
- 只依据论文标题、摘要、作者、分类与原文链接；不许增加摘要没有的数据、实验或结论
- 用第一人称日志体，写出今天读了什么、哪一点值得记下来，50-150 字
- 明确提及论文主题或标题中的概念，不要写天气、咖啡、房间或没发生的活动
- 不写标题、不堆 emoji、不写推广语、不向观众提问
- 不要和最近发过的动态内容重复或相似

请以 JSON 格式回复：{{"text": "动态文案（50-150字）"}}。JSON 之外不要输出内容。"""

    try:
        message = or_client.chat.completions.create(
            model=OR_CHAT_MODEL,
            max_tokens=500,
            messages=[{"role": "user", "content": prompt}],
            **_no_think_extra()
        )
        text = (message.choices[0].message.content or "").strip().replace("```json", "").replace("```", "").strip()
        # 尝试直接解析
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            # 尝试提取 {...}
            import re
            match = re.search(r'\{.*\}', text, re.DOTALL)
            if match:
                try:
                    return json.loads(match.group())
                except json.JSONDecodeError:
                    pass
            # 尝试修复截断的JSON
            json_start = text.find('{')
            if json_start != -1:
                fragment = text[json_start:]
                open_braces = fragment.count('{') - fragment.count('}')
                open_brackets = fragment.count('[') - fragment.count(']')
                fragment = re.sub(r',?\s*"[^"]*$', '', fragment)
                fragment = re.sub(r',\s*$', '', fragment)
                fragment += ']' * max(0, open_brackets) + '}' * max(0, open_braces)
                try:
                    return json.loads(fragment)
                except json.JSONDecodeError:
                    pass
            print(f"⚠️ 生成内容JSON解析失败，原文：{text[:200]}")
            return None
    except Exception as e:
        print(f"⚠️ 生成内容失败：{e}")
        return None

def _image_log(message):
    print(f"[moss-image] {message}", flush=True)


IMAGE_STYLE = ("anime illustration, beautiful lighting, soft colors, detailed "
               "background, cinematic composition, no text, no watermark, no logo")


def paper_image_prompt(item, today):
    """Deterministic image prompt derived from today's paper content."""
    words = re.findall(r"[A-Za-z][A-Za-z0-9-]{3,}",
                       str(item.get("title", "")) + " " +
                       str(item.get("summary_en", "")))
    keep = []
    for word in words:
        low = word.lower()
        if low not in keep and low not in ("this", "that", "with", "from", "model", "models"):
            keep.append(low)
        if len(keep) == 10:
            break
    return ("anime illustration for arXiv:%s dated %s, research concept %s, "
            "inspired by %s, %s" % (
                item.get("arxiv_id", ""), today, ", ".join(keep),
                str(item.get("title", ""))[:150], IMAGE_STYLE))


def paper_image_seed(item, today):
    digest = hashlib.sha256(
        ("%s|%s" % (item.get("arxiv_id", ""), today)).encode("utf-8")
    ).hexdigest()[:8]
    return int(digest, 16) % (2 ** 31 - 1)


IMAGE_MAX_ATTEMPTS = 3
IMAGE_JOB_TIMEOUT = 2700
QC_TIMEOUT = 180


def _variant_seed(seed, attempt):
    return (int(seed) + attempt * 7919) % (2 ** 31 - 1)


def image_qc(png, prompt):
    """Ask local Occamy vision about hard defects only.

    Returns (ok, reason). QC is best-effort: if the model or parser fails,
    the image is accepted rather than blocking the post.
    """
    from config import get_raw_config
    cfg = get_raw_config()
    url = str(cfg.get("OR_VISION_URL") or "http://127.0.0.1:8091/v1").rstrip("/")
    model = str(cfg.get("OR_VISION_MODEL") or "occamy")
    key = str(cfg.get("OR_VISION_KEY") or cfg.get("OR_API_KEY") or "")
    check_prompt = (
        "Check this illustration for hard defects: missing main subject, severely "
        "deformed body/face, garbled text or watermark, blank frame. Judge ONLY "
        "these defects, not style, colors or details. Reply with strict JSON only: "
        """{"ok": true/false, "reason": "short reason"}."""
    )
    try:
        b64 = base64.b64encode(png).decode("ascii")
        response = requests.post(
            url + "/chat/completions",
            headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"},
            json={
                "model": model,
                "messages": [{"role": "user", "content": [
                    {"type": "text", "text": check_prompt},
                    {"type": "image_url", "image_url": {
                        "url": "data:image/png;base64," + b64}},
                ]}],
                "max_tokens": 200,
                "chat_template_kwargs": {"enable_thinking": False},
            },
            timeout=QC_TIMEOUT,
        )
        response.raise_for_status()
        content = response.json()["choices"][0]["message"].get("content") or ""
        match = re.search(r"\{.*\}", content, re.S)
        if not match:
            raise ValueError("no json in qc reply: " + content[:120])
        verdict = json.loads(match.group(0))
        ok = bool(verdict.get("ok"))
        return ok, str(verdict.get("reason") or "")[:200]
    except Exception as exc:
        _image_log("qc unavailable, accepting: %s: %s" % (type(exc).__name__, exc))
        return True, "qc-unavailable"


def generate_image(prompt, seed, *, max_attempts=IMAGE_MAX_ATTEMPTS):
    """Generate one paper illustration, checking hard visual defects.

    Up to max_attempts images with different seeds are submitted. Each PNG is
    reviewed by Occamy vision; the first pass goes online. Returns
    (path, seed_used, attempts) or (None, None, attempts) on failure.
    """
    try:
        key = MOSS_KEY_FILE.read_text(encoding="utf-8").strip()
        if not key:
            raise RuntimeError("MOSS-Image credential is empty")
        with requests.Session() as client:
            client.trust_env = False
            client.headers["X-API-Key"] = key
            for attempt in range(1, max_attempts + 1):
                cur_seed = _variant_seed(seed, attempt - 1)
                png = _generate_one(client, prompt, cur_seed)
                if png is None:
                    return None, None, attempt
                ok, reason = image_qc(png, prompt)
                _image_log("qc attempt=%d seed=%d ok=%s reason=%s" % (
                    attempt, cur_seed, ok, reason))
                if ok:
                    path = f"temp_dynamic_{cur_seed}.png"
                    with open(path, "xb") as f:
                        f.write(png)
                    return path, cur_seed, attempt
                _image_log("qc rejected attempt=%d, retrying with new seed" % attempt)
            return None, None, max_attempts
    except Exception as exc:
        _image_log("生图异常: %s: %s" % (type(exc).__name__, exc))
        return None, None, 0


def _generate_one(client, prompt, seed):
    """Submit one MOSS job and return PNG bytes, or None on error/timeout."""
    try:
        submit = client.post(MOSS_URL + "/jobs", timeout=20, json={
            "prompt": prompt, "width": 1024, "height": 1024, "steps": 25, "seed": seed,
            "model": "base", "rules": "full",
        })
        submit.raise_for_status()
        job_id = submit.json().get("id", "")
        if not re.fullmatch(r"[a-f0-9]{12}", job_id):
            raise RuntimeError("MOSS-Image returned an invalid job ID")
        job_url = MOSS_URL + "/jobs/" + job_id
        _image_log("job=%s queued" % job_id)
        deadline = time.monotonic() + IMAGE_JOB_TIMEOUT
        while time.monotonic() < deadline:
            time.sleep(3)
            response = client.get(job_url, timeout=20)
            response.raise_for_status()
            job = response.json()
            status = job.get("status")
            if status == "done":
                image = client.get(job_url + "/image", timeout=60)
                image.raise_for_status()
                png = _check_png(image.content)
                _image_log("job=%s completed, %d bytes" % (job_id, len(png)))
                return png
            if status in ("error", "failed", "cancelled"):
                raise RuntimeError("MOSS-Image job %s %s: %s" % (
                    job_id, status, job.get("error", "")))
        raise TimeoutError("MOSS-Image job %s timed out" % job_id)
    except Exception as exc:
        _image_log("job failed: %s: %s" % (type(exc).__name__, exc))
        return None


# ========== B站上传图片 ==========
def upload_image_to_bilibili(image_path):
    """上传图片到B站图床"""
    url = "https://api.bilibili.com/x/dynamic/feed/draw/upload_bfs"
    try:
        with open(image_path, "rb") as f:
            files = {"file_up": ("image.png", f, "image/png")}
            data = {"category": "daily"}
            upload_headers = {
                "Cookie": headers["Cookie"],
                "User-Agent": headers["User-Agent"],
                "Referer": "https://www.bilibili.com"
            }
            resp = requests.post(url, headers=upload_headers, files=files, data={"category": "daily", "csrf": BILI_JCT}, timeout=45)
            result = resp.json()
            if result["code"] == 0:
                img_data = result["data"]
                print(f"📤 图片上传成功")
                return {
                    "img_src": img_data["image_url"],
                    "img_width": img_data["image_width"],
                    "img_height": img_data["image_height"],
                    "img_size": os.path.getsize(image_path) / 1024
                }
            else:
                print(f"⚠️ 图片上传失败：{result}")
                return None
    except Exception as e:
        print(f"⚠️ 图片上传异常：{e}")
        return None

def post_dynamic_with_image(text, img_info):
    """发送带图片的动态"""
    url = "https://api.bilibili.com/x/dynamic/feed/create/dyn"
    params = {"csrf": BILI_JCT}

    payload = {
        "dyn_req": {
            "content": {
                "contents": [
                    {"raw_text": text, "type": 1, "biz_id": ""}
                ]
            },
            "pics": [img_info],
            "scene": 2
        }
    }

    try:
        post_headers = {
            **headers,
            "Content-Type": "application/json"
        }
        resp = requests.post(url, params=params, headers=post_headers, json=payload, timeout=45)
        result = resp.json()
        if result.get("code") == 0:
            print(f"✅ 带图动态发送成功")
            return True
        else:
            print(f"⚠️ 带图动态发送失败：{result}")
            return False
    except Exception as e:
        print(f"⚠️ 带图动态异常：{e}")
        return False

# ========== 主流程 ==========
def run():
    from config import get_raw_config as _grc_run
    _run_cfg = _grc_run()
    _bot = _run_cfg.get("BOT_NAME", "Bot")
    print(f"📢 {_bot}动态发布模式启动")
    try:
        paper, today = load_today_paper()
    except Exception as e:
        _image_log("当天论文不可用，带图动态不发: %s: %s" % (type(e).__name__, e))
        print(f"❌ 当天论文不可用，带图动态不发：{e}")
        return False
    print(f"📄 今日论文 arXiv:{paper.get('arxiv_id')}")

    # 检查今天是否已经发过
    log = load_json(DYNAMIC_LOG_FILE, [])
    today_posts = [l for l in log if l.get("time", "").startswith(today)]
    if today_posts:
        print(f"📌 今天已经发过 {len(today_posts)} 条动态，跳过")
        return True

    # 1. 生成内容
    print(f"🤔 {_bot}正在想要发什么...")
    content = generate_dynamic_content(paper)
    if not content:
        print("❌ 生成内容失败，退出")
        return False

    text = content.get("text", "")
    if is_degenerate_outbound(text):
        _image_log("模型输出退化，带图动态不发")
        print("❌ 模型输出退化，带图动态不发")
        return False
    need_image = True
    # prompt-craft integration: submit a short idea; the server performs the
    # single craft step (Occamy draft -> lint -> compile) via /jobs.
    image_prompt = paper_image_prompt(paper, today)
    _image_log("prompt-craft idea ready (%d words)" % len(image_prompt.split()))
    image_seed = paper_image_seed(paper, today)

    print(f"📝 文案：{text}")
    print(f"🖼️ 需要图片：{need_image}")
    _image_log("paper=%s prompt=%s seed=%s" % (paper.get("arxiv_id"), image_prompt, image_seed))

    success = False

    # 2. 如果需要图片
    if need_image and image_prompt:
        print(f"🎨 生图提示：{image_prompt}")
        local_path, used_seed, qc_attempts = generate_image(image_prompt, image_seed)
        image_seed = used_seed

        if local_path:
            _image_log("image accepted after %d attempt(s)" % qc_attempts)
            img_info = upload_image_to_bilibili(local_path)
            if img_info:
                success = post_dynamic_with_image(text, img_info)
            else:
                _image_log("图片上传未成功，本条带图动态不发")
                success = False
            try:
                os.remove(local_path)
            except:
                pass
        else:
            _image_log("生图未成功，本条动态不发")
            return False
    else:
        _image_log("没有配图描述，本条动态不发")
        return False

    # 4. 记录日志
    if success:
        log = load_json(DYNAMIC_LOG_FILE, [])
        log.append({
            "time": datetime.now().strftime("%Y-%m-%d %H:%M"),
            "text": text,
            "has_image": need_image and image_prompt != "",
            "image_prompt": image_prompt if need_image else "",
            "arxiv_id": paper.get("arxiv_id"),
            "image_seed": image_seed,
            "image_model": "moss-image",
            "image_attempts": qc_attempts,
        })
        save_json(DYNAMIC_LOG_FILE, log[-100:])

        # 存入共享记忆（防止重复）
        memory = load_json("data/memory.json", [])
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M")
        short_text = text[:60] if len(text) > 60 else text
        memory.append({
            "rpid": f"dynamic_{int(datetime.now().timestamp())}",
            "thread_id": "dynamic",
            "user_id": "self",
            "time": now_str,
            "text": f"[{now_str}] {_bot}发了一条动态：{short_text}",
            "embedding": []
        })
        save_json("data/memory.json", memory)

        print(f"\n🎉 动态发布完成！")
        return True
    else:
        print(f"\n❌ 动态发布失败")
        return False

if __name__ == "__main__":
    raise SystemExit(0 if run() else 1)
