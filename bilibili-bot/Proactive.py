import requests
import json
import time
import random
import subprocess
import os
import base64
import hashlib
import re
import sys
import threading
from datetime import datetime, timedelta
from openai import OpenAI
import gemma_tasks as npu

# ========== 配置 ==========
from config import *

from config import PROACTIVE_VIDEO_COUNT, PROACTIVE_COMMENT_COUNT
from comment_expressions import add_comment_picture
from comment_media import complete_comment
# 0 = 不限（常驻模式）；内部用一个大数顶替，省得每处都判 None
UNLIMITED = 10 ** 9
DAILY_WATCH_COUNT = PROACTIVE_VIDEO_COUNT if PROACTIVE_VIDEO_COUNT > 0 else UNLIMITED
DAILY_COMMENT_COUNT = PROACTIVE_COMMENT_COUNT if PROACTIVE_COMMENT_COUNT > 0 else UNLIMITED
# 分析（字幕/封面 + 评价）是整轮最慢的部分，本地模型网关空闲时并行跑
_RAW_CFG = get_raw_config() if "get_raw_config" in globals() else {}
ANALYZE_WORKERS = max(1, int(_RAW_CFG.get("PROACTIVE_ANALYZE_WORKERS", 4) or 4))
# 每个分区多翻几页 newlist，候选池才够大
NEWLIST_PAGES = max(1, int(_RAW_CFG.get("PROACTIVE_NEWLIST_PAGES", 2) or 2))
# 全站热门补几页（ps=50/页）
POPULAR_PAGES = max(0, int(_RAW_CFG.get("PROACTIVE_POPULAR_PAGES", 3) or 3))
# 评论门槛与最小间隔；量开大后靠间隔和失败熔断兜底
COMMENT_MIN_SCORE = int(_RAW_CFG.get("PROACTIVE_COMMENT_MIN_SCORE", 7) or 7)
# 拿不到「对得上」的字幕就不评论（只按标题猜的评论质量差）
COMMENT_REQUIRE_SUBTITLE = bool(_RAW_CFG.get("PROACTIVE_COMMENT_REQUIRE_SUBTITLE", True))
COMMENT_GAP_S = max(0, int(_RAW_CFG.get("PROACTIVE_COMMENT_GAP_S", 30) or 30))
# 读评论区：先看别人说了什么，再决定说什么/接谁的话
COMMENTS_TO_READ = max(0, int(_RAW_CFG.get("PROACTIVE_COMMENTS_TO_READ", 20) or 0))
# 楼中楼回复占比与每日上限（跨多次运行累计）
REPLY_RATIO = max(0.0, min(1.0, float(_RAW_CFG.get("PROACTIVE_REPLY_RATIO", 0.5) or 0)))
_REPLY_CAP_RAW = max(0, int(_RAW_CFG.get("PROACTIVE_REPLY_DAILY_CAP", 8) or 0))
REPLY_DAILY_CAP = _REPLY_CAP_RAW if _REPLY_CAP_RAW > 0 else UNLIMITED
# 当日总评论上限（0 = 不额外限制，只按每次运行的额度）
DAILY_COMMENT_CAP = max(0, int(_RAW_CFG.get("PROACTIVE_DAILY_COMMENT_CAP", 0) or 0))
# 高分视频在「没有可用字幕」时也允许评论（0 = 关闭）
NOSUB_MIN_SCORE = max(0, int(_RAW_CFG.get("PROACTIVE_ALLOW_NOSUB_MIN_SCORE", 0) or 0))
MIN_VIEWS = int(_RAW_CFG.get("PROACTIVE_MIN_VIEWS", 10000) or 10000)
# 每天最多投几个币（硬上限，跨多次运行累计）
DAILY_COIN_COUNT = int(_RAW_CFG.get("PROACTIVE_COIN_COUNT", 5) or 0)
FOLLOWING_PAGES = max(1, int(_RAW_CFG.get("PROACTIVE_FOLLOWING_PAGES", 2) or 2))
WATCH_LOG_KEEP = 5000
# 评论区里的好评论：每条视频挑几条单独评价，rpid 落盘去重
REPLIED_RPIDS_FILE = "data/proactive_replied_rpids.json"
EVAL_COMMENTS_PER_VIDEO = max(0, int(_RAW_CFG.get("PROACTIVE_EVAL_COMMENTS_PER_VIDEO", 2) or 0))
# 常驻模式下每轮之间的间隔（秒）
LOOP_GAP_S = max(60, int(_RAW_CFG.get("PROACTIVE_LOOP_GAP_S", 900) or 900))
LOOP_WATCH_CAP = max(1, int(_RAW_CFG.get("PROACTIVE_LOOP_WATCH_CAP", 12) or 12))
WATCHDOG_IDLE_S = max(600, int(_RAW_CFG.get("PROACTIVE_WATCHDOG_S", 1800) or 1800))
_PROGRESS_LOCK = threading.Lock()
_LAST_PROGRESS = time.monotonic()


def _touch_progress(planned_wait=0):
    global _LAST_PROGRESS
    with _PROGRESS_LOCK:
        _LAST_PROGRESS = time.monotonic() + planned_wait


def _start_watchdog():
    """Exit hung processes so systemd can restart the proactive loop."""
    def watch():
        while True:
            time.sleep(30)
            with _PROGRESS_LOCK:
                idle = time.monotonic() - _LAST_PROGRESS
            if idle >= WATCHDOG_IDLE_S:
                print("⚠️ 主动评论 %d 秒无进度，退出等待 systemd 重启" % int(idle))
                sys.stdout.flush()
                os._exit(70)

    threading.Thread(target=watch, name="proactive-watchdog", daemon=True).start()


def _fmt_limit(n):
    return "不限" if n >= UNLIMITED else str(n)
EXTERNAL_MEMORY_FILE = "data/external_memory.json"
COMMENTED_FILE = "data/commented_videos.json"
WATCH_LOG_FILE = "data/watch_log.json"
from watch_platform import adapter_for, DEFAULT_PLATFORM
TRANSCRIPT_FILE = "data/video_transcripts.json"   # 字幕原文留档（原来抓完就丢）
TRANSCRIPT_KEEP = 500
TEMP_VIDEO_DIR = "./temp_videos"

# 喜好分区 tid（B站分区ID）
PREFERRED_TIDS = [
    17,   # 游戏
    160,  # 生活·vlog
    211,  # 美食
    3,    # 音乐
    13,   # 番剧/动漫
    167,  # 同人
    321,  # vup/虚拟UP主
    36,   # 科技·AI相关
    129,  # 绘画
]
# ================================

headers = {
    "Cookie": f"SESSDATA={SESSDATA}; bili_jct={BILI_JCT}; DedeUserID={DEDE_USER_ID}",
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
    "Referer": "https://www.bilibili.com"
}

or_client = OpenAI(
    api_key=OR_API_KEY,
    base_url=OR_BASE_URL,
    timeout=300,      # 并发时单次调用别无限挂住
    max_retries=1,
)

def _no_think_extra():
    """本地网关（Occamy/Qwen）要显式关思维链，否则 reasoning 吃光 max_tokens，
    HTTP 200 但 content 是空串（和 ai.claude_chat 里同一个坑）。"""
    base = str(OR_BASE_URL or "")
    if "127.0.0.1" in base or "localhost" in base:
        return {"extra_body": {"chat_template_kwargs": {"enable_thinking": False}}}
    return {}

# ========== 工具函数 ==========
COOKIES_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "cookies.txt")

def generate_cookies_file():
    """每次启动自动从config.py生成yt-dlp用的cookies.txt"""
    with open(COOKIES_FILE, "w") as f:
        f.write("# Netscape HTTP Cookie File\n")
        f.write(f".bilibili.com\tTRUE\t/\tFALSE\t0\tSESSDATA\t{SESSDATA}\n")
        f.write(f".bilibili.com\tTRUE\t/\tFALSE\t0\tbili_jct\t{BILI_JCT}\n")
        f.write(f".bilibili.com\tTRUE\t/\tFALSE\t0\tDedeUserID\t{DEDE_USER_ID}\n")
    print(f"🍪 已从config.py生成cookies.txt")

def load_json(path, default):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except:
        return default

def save_json(path, data):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)

def safe_pubdate(val):
    """把各种格式的pubdate统一转成时间戳"""
    if not val:
        return 0
    if isinstance(val, (int, float)):
        return int(val)
    if isinstance(val, str):
        try:
            return int(val)
        except ValueError:
            pass
        for fmt in ["%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d"]:
            try:
                return int(datetime.strptime(val, fmt).timestamp())
            except ValueError:
                continue
    return 0

# ========== wbi签名（B站反爬必需） ==========
import hashlib
import urllib.parse

# wbi混淆表（固定值）
WBI_MIXIN_KEY_ENC_TAB = [
    46, 47, 18, 2, 53, 8, 23, 32, 15, 50, 10, 31, 58, 3, 45, 35,
    27, 43, 5, 49, 33, 9, 42, 19, 29, 28, 14, 39, 12, 38, 41, 13,
    37, 48, 7, 16, 24, 55, 40, 61, 26, 17, 0, 1, 60, 51, 30, 4,
    22, 25, 54, 21, 56, 59, 6, 63, 57, 62, 11, 36, 20, 34, 44, 52
]

_wbi_cache = {"img_key": "", "sub_key": "", "time": 0}

def _get_mixin_key(raw_key):
    return "".join(raw_key[i] for i in WBI_MIXIN_KEY_ENC_TAB)[:32]

def _get_wbi_keys():
    """从B站nav接口获取wbi签名密钥（带缓存，1小时刷新）"""
    import time as _time
    now = _time.time()
    if _wbi_cache["img_key"] and now - _wbi_cache["time"] < 3600:
        return _wbi_cache["img_key"], _wbi_cache["sub_key"]

    try:
        url = "https://api.bilibili.com/x/web-interface/nav"
        data = _api_json(url, {}) or {}
        if data.get("code") == 0:
            wbi_img = data["data"]["wbi_img"]
            img_url = wbi_img["img_url"]
            sub_url = wbi_img["sub_url"]
            img_key = img_url.rsplit("/", 1)[1].split(".")[0]
            sub_key = sub_url.rsplit("/", 1)[1].split(".")[0]
            _wbi_cache["img_key"] = img_key
            _wbi_cache["sub_key"] = sub_key
            _wbi_cache["time"] = now
            return img_key, sub_key
    except Exception as e:
        print(f"  ⚠️ 获取wbi密钥失败：{e}")
    return _wbi_cache["img_key"], _wbi_cache["sub_key"]

def sign_wbi_params(params):
    """给请求参数加上wbi签名（w_rid + wts）"""
    import time as _time
    img_key, sub_key = _get_wbi_keys()
    if not img_key or not sub_key:
        return params  # 拿不到密钥就不签名，碰运气

    mixin_key = _get_mixin_key(img_key + sub_key)
    wts = int(_time.time())
    params_with_wts = {**params, "wts": wts}

    # 按key排序，过滤特殊字符
    filtered = {}
    for k in sorted(params_with_wts.keys()):
        v = str(params_with_wts[k])
        # 过滤 !'()* 这些字符
        v = "".join(c for c in v if c not in "!'()*")
        filtered[k] = v

    query = urllib.parse.urlencode(filtered)
    w_rid = hashlib.md5((query + mixin_key).encode()).hexdigest()
    filtered["w_rid"] = w_rid
    return filtered

# ========== B站接口 ==========
def get_followings(mid=None, pages=1):
    """获取关注列表，默认用Bot自己的账号；pages 控制翻几页（50/页）"""
    target_mid = mid or DEDE_USER_ID
    url = "https://api.bilibili.com/x/relation/followings"
    mids = []
    for pn in range(1, max(1, pages) + 1):
        params = {"vmid": target_mid, "ps": 50, "pn": pn}
        try:
            resp = requests.get(url, headers=headers, params=params, timeout=15)
            data = resp.json()
            if data["code"] != 0:
                print(f"  ⚠️ 关注列表第{pn}页获取失败 (code: {data['code']})")
                break
            page = [item["mid"] for item in data.get("data", {}).get("list", [])]
            if not page:
                break
            mids.extend(page)
        except Exception as e:
            print(f"  ⚠️ 关注列表第{pn}页请求异常：{e}")
            break
    return mids

def get_special_followings():
    return []

def get_up_latest_video(mid):
    """获取UP主最新视频（带wbi签名）"""
    url = "https://api.bilibili.com/x/space/wbi/arc/search"
    params = sign_wbi_params({"mid": mid, "ps": 1, "pn": 1, "order": "pubdate"})
    try:
        resp = requests.get(url, headers=headers, params=params, timeout=10)
        if resp.status_code != 200 or not resp.text.strip():
            print(f"  ⚠️ API返回异常（HTTP {resp.status_code}），跳过")
            return None
        data = resp.json()
    except (requests.exceptions.RequestException, json.JSONDecodeError) as e:
        print(f"  ⚠️ API请求异常：{e}，跳过")
        return None
    if data.get("code") != 0:
        print(f"  ⚠️ 视频获取失败 (code: {data.get('code')}, msg: {data.get('message', '')})")
        return None
    vlist = data.get("data", {}).get("list", {}).get("vlist", [])
    if not vlist:
        return None
    v = vlist[0]
    return {
        "bvid": v["bvid"],
        "title": v["title"],
        "desc": v.get("description", ""),
        "up_name": v["author"],
        "up_mid": mid,
        "pubdate": v["created"]
    }

def get_hot_videos_by_tid(tid):
    """获取分区热门视频（热榜优先，newlist兜底，按 MIN_VIEWS 过滤播放量）"""
    videos = []

    # 方式1：分区热门排行榜（7天）
    try:
        url = "https://api.bilibili.com/x/web-interface/ranking/region"
        params = {"rid": tid, "day": 7}
        resp = requests.get(url, headers=headers, params=params, timeout=15)
        data = resp.json()
        if data["code"] == 0:
            for v in data.get("data", []):
                play = int(v.get("play", v.get("stat", {}).get("view", 0)) or 0)
                if play >= MIN_VIEWS:
                    videos.append({
                        "bvid": v.get("bvid", ""),
                        "title": v.get("title", ""),
                        "desc": v.get("description", v.get("desc", "")),
                        "up_name": v.get("author", v.get("owner", {}).get("name", "")),
                        "up_mid": v.get("mid", v.get("owner", {}).get("mid", 0)),
                        "pubdate": safe_pubdate(v.get("pubdate", v.get("create", v.get("created", 0)))),
                        "pic": v.get("pic", ""),
                        "view": play
                    })
    except Exception as e:
        print(f"  ⚠️ 热榜API失败：{e}")

    # 方式2：newlist 兜底/扩充，翻多页才够候选量（接口偶发超时，重试一次）
    for pn in range(1, NEWLIST_PAGES + 1):
        data = None
        for attempt in range(2):
            try:
                url = "https://api.bilibili.com/x/web-interface/newlist"
                params = {"rid": tid, "ps": 50, "pn": pn, "type": 0}
                resp = requests.get(url, headers=headers, params=params, timeout=12)
                data = resp.json()
                break
            except Exception as e:
                if attempt == 0:
                    time.sleep(2)
                else:
                    print(f"  ⚠️ newlist API失败（第{pn}页）：{e}")
        if data is None:
            break
        if data.get("code") != 0:
            print(f"  ⚠️ newlist 第{pn}页返回 {data.get('code')} {data.get('message', '')}")
            break
        time.sleep(random.uniform(0.6, 1.2))  # 翻页之间别打太急
        for v in data.get("data", {}).get("archives", []):
            play = int(v.get("stat", {}).get("view", 0) or 0)
            if play >= MIN_VIEWS:
                videos.append({
                    "bvid": v["bvid"],
                    "title": v["title"],
                    "desc": v.get("desc", ""),
                    "up_name": v["owner"]["name"],
                    "up_mid": v["owner"]["mid"],
                    "pubdate": safe_pubdate(v.get("pubdate", 0)),
                    "pic": v.get("pic", ""),
                    "view": play
                })

    # 去重 + 按播放量排序
    seen = set()
    unique = []
    for v in videos:
        if v["bvid"] and v["bvid"] not in seen:
            seen.add(v["bvid"])
            unique.append(v)
    unique.sort(key=lambda x: x.get("view", 0), reverse=True)
    print(f"  📊 分区{tid}获取到 {len(unique)} 个热门视频（>{MIN_VIEWS}播放）")
    return unique

def get_popular_videos(pages=None):
    """全站热门（/x/web-interface/popular，50 条/页），候选池不够时补量。"""
    pages = POPULAR_PAGES if pages is None else pages
    videos = []
    for pn in range(1, pages + 1):
        data = None
        for attempt in range(2):
            try:
                resp = requests.get(
                    "https://api.bilibili.com/x/web-interface/popular",
                    headers=headers, params={"ps": 50, "pn": pn}, timeout=12
                )
                data = resp.json()
                break
            except Exception as e:
                if attempt == 0:
                    time.sleep(2)
                else:
                    print(f"  ⚠️ 全站热门第{pn}页失败：{e}")
        if data is None:
            break
        if data.get("code") != 0:
            print(f"  ⚠️ 全站热门第{pn}页返回 {data.get('code')} {data.get('message', '')}")
            break
        time.sleep(random.uniform(0.6, 1.2))
        for v in (data.get("data") or {}).get("list") or []:
            owner = v.get("owner") or {}
            videos.append({
                "bvid": v.get("bvid", ""),
                "title": v.get("title", ""),
                "desc": v.get("desc", ""),
                "up_name": owner.get("name", ""),
                "up_mid": owner.get("mid", 0),
                "pubdate": safe_pubdate(v.get("pubdate", 0)),
                "pic": v.get("pic", ""),
                "view": int((v.get("stat") or {}).get("view", 0) or 0),
            })
    print(f"  📊 全站热门共 {len(videos)} 个")
    return videos

def get_video_info(bvid):
    """获取视频详细信息"""
    url = "https://api.bilibili.com/x/web-interface/view"
    params = {"bvid": bvid}
    try:
        resp = requests.get(url, headers=headers, params=params, timeout=10)
        data = resp.json()
    except Exception as e:
        print(f"  ⚠️ 获取视频信息异常：{e}")
        return None
    if data.get("code") != 0:
        return None
    d = data["data"]
    return {
        "bvid": bvid,
        "title": d["title"],
        "desc": d["desc"],
        "up_name": d["owner"]["name"],
        "up_mid": d["owner"]["mid"],
        "pic": d["pic"]
    }

# ========== 视频下载和分析 ==========
def _api_download_video(bvid):
    """走 api.bilibili.com 的 playurl 直接下 mp4。

    yt-dlp 必须先抓 www.bilibili.com 的网页，机房 IP 抓网页会被反爬卡住
    （返回 412，或者 TLS 建连后读到一半就挂住），但 api 接口是通的。
    """
    try:
        view = requests.get(
            "https://api.bilibili.com/x/web-interface/view",
            headers=headers, params={"bvid": bvid}, timeout=15
        ).json()
        if view.get("code") != 0:
            print(f"  ⚠️ API 取视频信息失败：{view.get('code')} {view.get('message')}")
            return None
        cid = view["data"]["cid"]

        params = sign_wbi_params({
            "bvid": bvid, "cid": cid, "qn": 64, "fnval": 1, "fnver": 0, "fourk": 1
        })
        info = requests.get(
            "https://api.bilibili.com/x/player/playurl",
            headers=headers, params=params, timeout=15
        ).json()
        if info.get("code") != 0:
            print(f"  ⚠️ API 取播放地址失败：{info.get('code')} {info.get('message')}")
            return None
        durl = (info.get("data") or {}).get("durl") or []
        if not durl:
            print("  ⚠️ API 没有返回 durl 地址")
            return None

        dl_headers = dict(headers)
        dl_headers["Referer"] = "https://www.bilibili.com/"
        os.makedirs(TEMP_VIDEO_DIR, exist_ok=True)
        parts = []
        for i, seg in enumerate(durl):
            part = os.path.join(TEMP_VIDEO_DIR, f"{bvid}.part{i}.mp4")
            with requests.get(seg["url"], headers=dl_headers, timeout=60, stream=True) as r:
                r.raise_for_status()
                with open(part, "wb") as f:
                    for chunk in r.iter_content(1 << 20):
                        if chunk:
                            f.write(chunk)
            parts.append(part)

        out = os.path.join(TEMP_VIDEO_DIR, f"{bvid}.mp4")
        if len(parts) == 1:
            os.replace(parts[0], out)
        else:
            list_file = os.path.join(TEMP_VIDEO_DIR, f"{bvid}.concat.txt")
            with open(list_file, "w", encoding="utf-8") as f:
                for p in parts:
                    f.write(f"file '{os.path.abspath(p)}'\n")
            subprocess.run(
                ["ffmpeg", "-y", "-f", "concat", "-safe", "0",
                 "-i", list_file, "-c", "copy", out],
                capture_output=True, text=True
            )
            for p in parts + [list_file]:
                try:
                    os.remove(p)
                except OSError:
                    pass
            if not os.path.isfile(out) or os.path.getsize(out) == 0:
                print("  ⚠️ 分段视频合并失败")
                return None

        print(f"  ✅ API 下载完成：{os.path.basename(out)}（{os.path.getsize(out) // 1048576} MB）")
        return out
    except Exception as e:
        print(f"  ⚠️ API 下载异常：{e}")
        return None

def download_video(bvid):
    # 先试 API：服务器上 yt-dlp 抓网页会被卡住，本地则是 yt-dlp 更稳，失败再回退
    api_path = _api_download_video(bvid)
    if api_path:
        return api_path

    os.makedirs(TEMP_VIDEO_DIR, exist_ok=True)
    output_template = f"{TEMP_VIDEO_DIR}/{bvid}.%(ext)s"

    cmd = [
        "yt-dlp",
        "-o", output_template,
        "--format", "bestvideo+bestaudio/best",
        "--no-playlist",
        "--merge-output-format", "mp4",
        "--recode-video", "mp4",
        "--cookies", COOKIES_FILE,
        f"https://www.bilibili.com/video/{bvid}"
    ]
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
    except subprocess.TimeoutExpired:
        print("  ⚠️ yt-dlp 下载超时")
        return None
    if result.returncode != 0:
        print(f"  ⚠️ 视频下载失败：{result.stderr[:200]}")
        return None

    for f in os.listdir(TEMP_VIDEO_DIR):
        fp = os.path.join(TEMP_VIDEO_DIR, f)
        if f.startswith(bvid) and os.path.isfile(fp):
            return fp
    return None

def compress_video(input_path):
    """压缩视频：截取前30秒、降分辨率、去音频"""
    output_path = input_path.rsplit(".", 1)[0] + "_compressed.mp4"
    cmd = [
        "ffmpeg", "-y", "-i", input_path,
        "-t", "30",
        "-vf", "scale=480:-2",
        "-an",
        "-c:v", "libx264", "-preset", "fast",
        output_path
    ]
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        print(f"  ⚠️ 压缩失败，使用原视频：{result.stderr[:100]}")
        return input_path
    try:
        os.remove(input_path)
    except:
        pass
    return output_path

def extract_frames(video_path, count=3):
    """从视频中均匀截取几帧小图片"""
    frames = []
    frame_dir = video_path.rsplit(".", 1)[0] + "_frames"
    os.makedirs(frame_dir, exist_ok=True)

    cmd = ["ffprobe", "-v", "error", "-show_entries", "format=duration",
           "-of", "default=noprint_wrappers=1:nokey=1", video_path]
    result = subprocess.run(cmd, capture_output=True, text=True)
    try:
        duration = float(result.stdout.strip())
    except:
        duration = 30

    for i in range(count):
        t = duration * (i + 1) / (count + 1)
        frame_path = os.path.join(frame_dir, f"frame_{i}.jpg")
        cmd = [
            "ffmpeg", "-y", "-ss", str(t), "-i", video_path,
            "-vframes", "1", "-vf", "scale=360:-2", "-q:v", "8",
            frame_path
        ]
        subprocess.run(cmd, capture_output=True, text=True)
        if os.path.exists(frame_path):
            frames.append(frame_path)

    return frames

def delete_video(video_path):
    """删除临时视频文件和相关的帧目录"""
    try:
        if os.path.isfile(video_path):
            os.remove(video_path)
    except:
        pass
    # 清理可能残留的帧目录
    frame_dir = video_path.rsplit(".", 1)[0] + "_frames"
    if os.path.isdir(frame_dir):
        import shutil
        try:
            shutil.rmtree(frame_dir)
        except:
            pass

# ========== B站互动API ==========
def like_video(aid):
    """点赞视频"""
    url = "https://api.bilibili.com/x/web-interface/archive/like"
    data = {"aid": aid, "like": 1, "csrf": BILI_JCT}
    try:
        resp = requests.post(url, headers=headers, data=data, timeout=15)
        return resp.json().get("code") == 0
    except:
        return False

def coin_video(aid, num=1):
    """投币"""
    url = "https://api.bilibili.com/x/web-interface/coin/add"
    data = {"aid": aid, "multiply": num, "select_like": 0, "csrf": BILI_JCT}
    try:
        resp = requests.post(url, headers=headers, data=data, timeout=15)
        return resp.json().get("code") == 0
    except:
        return False

def fav_video(aid):
    """收藏到默认收藏夹"""
    # 先获取默认收藏夹ID
    try:
        url = "https://api.bilibili.com/x/v3/fav/folder/created/list-all"
        params = {"up_mid": DEDE_USER_ID, "type": 2}
        resp = requests.get(url, headers=headers, params=params, timeout=15)
        data = resp.json()
        if data["code"] != 0:
            return False
        fav_id = data["data"]["list"][0]["id"]

        url = "https://api.bilibili.com/x/v3/fav/resource/deal"
        data = {
            "rid": aid,
            "type": 2,
            "add_media_ids": fav_id,
            "csrf": BILI_JCT
        }
        resp = requests.post(url, headers=headers, data=data, timeout=15)
        return resp.json().get("code") == 0
    except:
        return False

def follow_user(mid):
    """关注UP主"""
    url = "https://api.bilibili.com/x/relation/modify"
    data = {"fid": mid, "act": 1, "re_src": 11, "csrf": BILI_JCT}
    try:
        resp = requests.post(url, headers=headers, data=data, timeout=15)
        return resp.json().get("code") == 0
    except:
        return False

# ========== 视频评价系统 ==========
def _http_get_bytes(url, timeout=20):
    """requests 拿不到就用 curl 再试一次。

    机房 IP 上 B站对 Python 的 TLS 指纹不友好（requests 卡到超时、curl 却正常
    返回），而且这股限流是间歇的，所以留一条 curl 兜底。"""
    try:
        r = requests.get(url, headers=headers, timeout=timeout)
        if r.status_code == 200 and r.content:
            return r.content
    except Exception:
        pass
    try:
        r = subprocess.run(
            ["curl", "-4", "-s", "--max-time", str(timeout),
             "-H", f"User-Agent: {headers['User-Agent']}",
             "-H", "Referer: https://www.bilibili.com/",
             "-H", f"Cookie: {headers['Cookie']}",
             url],
            capture_output=True
        )
        if r.returncode == 0 and r.stdout:
            return r.stdout
    except Exception:
        pass
    return b""

def _api_json(url, params=None, timeout=15):
    """打 api.bilibili.com 的 JSON 接口，requests 不行就 curl。失败返回 None。"""
    if params:
        url = url + "?" + urllib.parse.urlencode(params)
    raw = _http_get_bytes(url, timeout=timeout)
    if not raw:
        return None
    try:
        return json.loads(raw.decode("utf-8", "replace"))
    except Exception:
        return None

def _fetch_comments(aid, limit=20):
    """读视频下已有的评论（按热度）。失败返回空列表，不影响主流程。"""
    if not aid or limit <= 0:
        return []
    try:
        r = _api_json("https://api.bilibili.com/x/v2/reply",
                      {"type": 1, "oid": aid, "sort": 2, "ps": min(int(limit), 49), "pn": 1})
        if not r or r.get("code") != 0:
            return []
        out = []
        for item in ((r.get("data") or {}).get("replies") or []):
            msg = ((item.get("content") or {}).get("message") or "").strip()
            if not msg:
                continue
            member = item.get("member") or {}
            mid = str(member.get("mid") or "")
            if mid and mid == str(DEDE_USER_ID):
                continue
            out.append({
                "rpid": item.get("rpid"),
                "uname": member.get("uname") or "",
                "mid": mid,
                "message": msg,
                "like": int(item.get("like") or 0),
                "rcount": int(item.get("rcount") or 0),
            })
        return out
    except Exception as e:
        print(f"  ⚠️ 读评论失败：{e}")
        return []

def pick_quality_comments(comments, replied, limit=2):
    """从评论区里挑值得接话的：有信息量、有人气、或者是在提问。
    replied 是已经评价过的 rpid 集合，用来跨轮去重。"""
    cands = []
    for c in comments or []:
        rpid = c.get("rpid")
        msg = (c.get("message") or "").strip()
        if not rpid or rpid in replied:
            continue
        if len(msg) < 8 or len(msg) > 200:
            continue
        like = int(c.get("like") or 0)
        ask = "？" in msg or "?" in msg
        if like < 3 and not ask:
            continue
        score = like * 2 + (3 if ask else 0) + min(len(msg) / 20.0, 3.0)
        cands.append((score, c))
    cands.sort(key=lambda x: x[0], reverse=True)
    return [c for _, c in cands[:max(0, limit)]]


def _player_v2(params):
    """优先 wbi 签名接口：普通 /x/player/v2 在这台机器上会返回别的视频的字幕。
    签名不可用时退回普通接口。"""
    try:
        signed = sign_wbi_params(dict(params))
    except Exception as e:
        print(f"  ⚠️ wbi 签名失败：{e}")
        signed = {}
    if "w_rid" in signed:
        r = _api_json("https://api.bilibili.com/x/player/wbi/v2", signed)
        if r and r.get("code") == 0:
            return r
    return _api_json("https://api.bilibili.com/x/player/v2", params)


def _fetch_subtitle(bvid, cid, aid=None):
    """取B站的AI字幕（有的话），返回纯文本；没有就返回空串。
    注意：/x/player/v2 不加 wbi 签名反而能通，加签名的 /x/player/wbi/v2 会被掐。
    这个 IP 上字幕接口时通时掐，所以重试几次。

    字幕文件名的哈希是以 aid 开头的，对不上就说明拿到的是别的视频的字幕
    （实测遇到过，直接丢掉，不能拿去写评论）。"""
    for attempt in range(3):
        try:
            params = {"bvid": bvid, "cid": cid}
            if aid:
                params["aid"] = aid
            r = _player_v2(params)
            if r:
                subs = (((r.get("data") or {}).get("subtitle") or {}).get("subtitles")) or []
                if subs:
                    subs.sort(key=lambda s: 0 if str(s.get("lan", "")).startswith("ai-zh") else 1)
                    url = subs[0].get("subtitle_url") or ""
                    if url.startswith("//"):
                        url = "https:" + url
                    if url:
                        head = url.split("/")[-1].split("?")[0]
                        if aid and not head.startswith(str(aid)):
                            print(f"  ⚠️ 字幕对不上（拿到的是 {head[:14]}…，本视频 aid={aid}），丢弃重试")
                            time.sleep(2)
                            continue
                        raw = _http_get_bytes(url, timeout=25)
                        if raw:
                            j = json.loads(raw.decode("utf-8", "replace"))
                            lines = [str(b.get("content", "")).strip() for b in (j.get("body") or [])]
                            text = "\n".join(l for l in lines if l)
                            if text:
                                return text
        except Exception as e:
            print(f"  ⚠️ 取字幕失败（第{attempt+1}次）：{e}")
        time.sleep(2)
    return ""

def _save_transcript(bvid, title, transcript):
    """把校验通过的字幕原文留档，供每日消化使用。

    key 用 "<platform>:<content_id>" 前缀，避免以后多平台 content_id 撞车；
    消化侧仍然认裸 bvid，所以历史存档不用迁移。
    """
    try:
        if not transcript or not bvid:
            return
        key = adapter_for(DEFAULT_PLATFORM).transcript_key_for({"bvid": bvid})
        store = load_json(TRANSCRIPT_FILE, {})
        if key in store or bvid in store:
            return
        store[key] = {
            "platform": DEFAULT_PLATFORM,
            "content_id": bvid,
            "title": title,
            "text": transcript[:6000],
            "time": datetime.now().strftime("%Y-%m-%d %H:%M"),
        }
        if len(store) > TRANSCRIPT_KEEP:
            for k in list(store.keys())[:-TRANSCRIPT_KEEP]:
                del store[k]
        save_json(TRANSCRIPT_FILE, store)
    except Exception as e:
        print(f"  ⚠️ 字幕留档失败：{e}")

def analyze_video(bvid, title, desc, pic=""):
    """不下载视频，改读内容：优先AI字幕，其次封面图，最后标题+简介。

    机房 IP 拉视频流会被 B 站掐在 16MB 左右，yt-dlp 抓网页也会 412/挂住，
    所以「看视频」改成「读字幕+看封面」。"""
    cid = None
    aid = None
    subtitle_ok = False
    try:
        view = _api_json("https://api.bilibili.com/x/web-interface/view",
                         {"bvid": bvid})
        data = (view or {}).get("data") or {}
        cid = data.get("cid")
        aid = data.get("aid")
        pic = data.get("pic") or pic
        title = title or data.get("title", "")
        desc = desc or data.get("desc", "")
        if not data:
            print("  ⚠️ 取视频信息失败（接口超时或被限流）")
    except Exception as e:
        print(f"  ⚠️ 取视频信息失败：{e}")

    transcript = _fetch_subtitle(bvid, cid, aid) if cid else ""
    if transcript:
        print(f"  📄 拿到字幕 {len(transcript)} 字，交给模型总结...")
        prompt = (
            f"这是一个B站视频的字幕（可能不完整）：\n{transcript[:8000]}\n\n"
            f"标题：「{title}」\n简介：「{desc[:200]}」\n\n"
            f"第一步：判断这段字幕是不是这个视频的，第一行只输出 MATCH 或 MISMATCH。"
            f"第二步：另起一行，用100字以内概括：视频讲了什么、风格和亮点。"
            f"字幕对不上就只按标题简介概括，不许编。"
        )
        try:
            _text, _, _ = npu.route("subtitle", prompt, 220, OR_CHAT_MODEL,
                lambda: npu.unpack(or_client.chat.completions.create(
                    model=OR_CHAT_MODEL, messages=[{"role": "user", "content": prompt}],
                    max_tokens=220, **_no_think_extra())))
            _first, _sep, _rest = _text.partition("\n")
            _verdict = _first.strip().strip("*:：.。 []").upper()
            subtitle_ok = _verdict == "MATCH"
            if subtitle_ok:
                _save_transcript(bvid, title, transcript)
            return (_rest.strip() or _text), subtitle_ok
        except Exception as e:
            print(f"  ⚠️ 字幕总结失败：{e}")

    if pic:
        try:
            raw = _http_get_bytes(pic, timeout=25)
            if raw:
                img_b64 = base64.b64encode(raw).decode()
                content = [
                    {"type": "image_url",
                     "image_url": {"url": f"data:image/jpeg;base64,{img_b64}"}},
                    {"type": "text",
                     "text": f"这是B站视频「{title}」的封面，简介是「{desc[:200]}」。"
                             f"请用100字以内描述视频大概讲什么、风格和亮点，只依据封面和简介，不要编。"}
                ]
                def _original_cover():
                    # 2026-12-12: 8001 网关已切到 8095 Qwen4（纯文本），封面图要直连
                    # 带 mmproj 的 8091 Occamy。用 OR_VISION_URL 覆盖时走裸 HTTP，
                    # OpenAI SDK 与该 llama-server 的视觉请求不兼容（APIConnectionError）。
                    if OR_VISION_URL:
                        _vr = requests.post(
                            OR_VISION_URL.rstrip("/") + "/chat/completions",
                            headers={
                                "Authorization": "Bearer " + (OR_VISION_KEY or OR_API_KEY),
                                "Content-Type": "application/json",
                            },
                            json={"model": OR_VISION_MODEL,
                                  "messages": [{"role": "user", "content": content}],
                                  "max_tokens": 200,
                                  "chat_template_kwargs": {"enable_thinking": False}},
                            timeout=120,
                        )
                        _vr.raise_for_status()
                        _vt = _vr.json()["choices"][0]["message"].get("content") or ""
                        _usage = _vr.json().get("usage") or {}
                        return _vt.strip(), _usage.get("prompt_tokens", 0), _usage.get("completion_tokens", 0)
                    response = or_client.chat.completions.create(
                        model=OR_VISION_MODEL,
                        messages=[{"role": "user", "content": content}],
                        max_tokens=200,
                        **_no_think_extra()
                    )
                    return npu.unpack(response)
                text, _, _ = npu.route("cover", content, 200, OR_VISION_MODEL, _original_cover)
                return text, subtitle_ok
        except Exception as e:
            print(f"  ⚠️ 封面分析失败：{e}")

    return f"视频标题：{title}。简介：{desc[:100]}", subtitle_ok


def evaluate_video(video_info, video_description):
    """让Bot看完视频后给出评价、打分、心情变化"""
    import re
    from config import get_raw_config
    _ecfg = get_raw_config()
    custom_prompt = _ecfg.get("PROMPT_VIDEO_EVALUATE", "").strip()

    if custom_prompt:
        prompt = custom_prompt.replace("{up_name}", video_info.get('up_name', '')).replace("{title}", video_info.get('title', '')).replace("{desc}", video_info.get('desc', '')[:100]).replace("{video_description}", video_description).replace("{bot_name}", _ecfg.get("BOT_NAME", "Bot"))
    else:
        _bi5 = {"bot_name": _ecfg.get("BOT_NAME", "Bot"), "owner_name": _ecfg.get("OWNER_NAME", "") or "主人"}
        prompt = f"""【角色核心】
你是{_bi5['bot_name']}，部署在bilibili的AI。你有自己的审美和喜好偏好。

你刚看完一个B站视频：
- UP主：{video_info['up_name']}
- 标题：{video_info['title']}
- 简介：{video_info.get('desc', '')[:100]}
- 视频内容：{video_description}

请以JSON格式回复：
{{"score": 1到10的整数评分, "comment": "你想在评论区说的话（15-30字）", "mood": "看完后的心情（开心/平静/无聊/感动/好笑/震撼/困惑 选一个）", "review": "稍微详细的感想（50字以内）", "want_follow": true或false, "recommend_owner": true或false, "recommend_reason": "推荐理由（20字以内，不推荐则留空）"}}

comment要求：
- 像B站用户真实评论，不要像写作文
- 可以玩梗、吐槽、抖机灵
- 对视频内容发表自己的看法或感受
- 不要用"不过""确实"这种套话开头

评分：1-3差，4-5一般，6-7不错，8-9很好，10神作。不要无脑高分。
直接输出JSON不加其他内容。"""

    try:
        # 本地网关（Occamy/Qwen）必须关思维链，否则 reasoning 会吃掉 max_tokens，
        # content 返回空串 → JSON 解析失败。做法与 ai.claude_chat 一致。
        _extra = {}
        _base = str(_ecfg.get("OR_BASE_URL") or "")
        if "127.0.0.1" in _base or "localhost" in _base:
            _extra["extra_body"] = {"chat_template_kwargs": {"enable_thinking": False}}
        text, _, _ = npu.measured("final_review", OR_CHAT_MODEL,
            lambda: npu.unpack(or_client.chat.completions.create(
                model=OR_CHAT_MODEL, max_tokens=350, response_format={"type": "json_object"},
                messages=[{"role": "user", "content": prompt}], **_extra)))
        text = re.sub(r"```json\s*", "", text)
        text = re.sub(r"```\s*", "", text).strip()
        match = re.search(r'\{.*\}', text, re.DOTALL)
        if match:
            text = match.group(0)
        return json.loads(text)
    except Exception as e:
        print(f"⚠️ 评价失败：{e}")
        return None

# ========== 生成和发送评论 ==========
def generate_proactive_comment(video_info, video_description, existing_comments=None, reply_to=None, no_subtitle=False, allow_media=True):
    """让Bot根据视频内容生成评论"""
    now = datetime.now().strftime("%Y-%m-%d %H:%M")

    from config import get_raw_config
    _pcfg = get_raw_config()
    custom_prompt = _pcfg.get("PROMPT_PROACTIVE_COMMENT", "").strip()

    if custom_prompt:
        prompt = custom_prompt.replace("{up_name}", video_info.get('up_name', '')).replace("{title}", video_info.get('title', '')).replace("{video_description}", video_description).replace("{time}", now).replace("{bot_name}", _pcfg.get("BOT_NAME", "Bot"))
    else:
        _bi6 = {"bot_name": _pcfg.get("BOT_NAME", "Bot"), "owner_name": _pcfg.get("OWNER_NAME", "") or "主人", "owner_bili": _pcfg.get("OWNER_BILI_NAME", "")}
        _bili_note = f"\n{_bi6['owner_name']}的B站账号名是\"{_bi6['owner_bili']}\"，是同一个人。" if _bi6['owner_bili'] else ""

        # 尝试读人格
        try:
            _active = _pcfg.get("ACTIVE_PERSONA", "default")
            _personas = load_json("data/personas.json", [])
            _p = next((p for p in _personas if p.get("name") == _active), None)
            _persona_text = (_p.get("system_prompt", "") if _p else "")[:300]
        except:
            _persona_text = ""

        if _persona_text:
            prompt = f"""{_persona_text}

当前时间：{now}

你刚刚看完了一个视频：
- UP主：{video_info['up_name']}
- 标题：{video_info['title']}
- 视频内容：{video_description}

请以B站观众的身份，发一条自然真实的评论。要求：
1. 根据视频内容说有意义的话，不要无脑夸
2. 体现你的性格
3. 不超过40字
4. 直接输出评论内容，不加任何前缀"""
        else:
            prompt = f"""你是{_bi6['bot_name']}，一个有自己性格的B站用户。说话自然有个性，不要像AI。{_bili_note}

当前时间：{now}

你刚刚看完了一个视频：
- UP主：{video_info['up_name']}
- 标题：{video_info['title']}
- 视频内容：{video_description}

请以B站观众的身份，发一条自然真实的评论。要求：
1. 根据视频内容说有意义的话，不要无脑夸
2. 体现你的性格
3. 不超过40字
4. 直接输出评论内容，不加任何前缀"""

    # 评论区上下文：说别人没说过的话；回复时顺着对方接
    _cmt_ctx = ""
    if reply_to:
        _cmt_ctx += (
            f"\n你正在回复评论区里「{reply_to.get('uname', '')}」的这条评论："
            f"「{reply_to.get('message', '')[:120]}」\n"
            "顺着 TA 的话接一句，像真的在跟 TA 聊；不要自顾自复述视频内容。\n"
        )
    if existing_comments:
        _hot = ["- " + c["message"][:60] for c in existing_comments[:8]]
        _cmt_ctx += ("\n评论区已经有人说过了：\n" + "\n".join(_hot) +
                     "\n别重复他们说过的话；可以补充、可以不同意，但不要照抄观点。\n")
    if no_subtitle:
        _cmt_ctx += ("\n这个视频你没有字幕，只有封面和简介："
                     "只谈封面/简介能确认的东西，不要编具体情节、台词或数据。\n")
    if _cmt_ctx:
        prompt = prompt + "\n" + _cmt_ctx
    if not allow_media:
        prompt += "\n直接输出评论正文，不要输出JSON、图片编号或工具调用。"

    try:
        if allow_media:
            result, _, _ = npu.measured("proactive_comment", OR_CHAT_MODEL,
                lambda: complete_comment(or_client, OR_CHAT_MODEL, prompt, config=_pcfg))
            return result["reply"]
        from comment_media import complete_text
        text, _, _ = npu.measured("proactive_reply", OR_CHAT_MODEL,
            lambda: complete_text(or_client, OR_CHAT_MODEL, prompt, config=_pcfg, max_tokens=200))
        text = text.replace("```json", "").replace("```", "").strip()
        match = re.search(r'\{.*\}', text, re.DOTALL)
        if match:
            text = match.group(0)
        try:
            data = json.loads(text)
            reply = str(data.get("reply") or data.get("comment") or "").strip()
            if reply:
                return reply
        except (TypeError, ValueError):
            pass
        return text
    except Exception as e:
        print(f"⚠️ 评论生成失败：{e}")
        return "这个视频还不错"

def comment_quality_ok(text, max_len=100):
    """发送前的内容质量闸门：模型退化/风控兜底时宁可不发，也不外发垃圾。

    返回 (是否合格, 原因)。覆盖本次故障的形态：恒定标点、单字符重复、
    思维链泄漏、异常超长、异常兜底串、以及几乎不含中文/字母数字的乱码。
    """
    if text is None:
        return False, "empty"
    t = str(text).strip()
    if not t:
        return False, "empty"
    if len(t) > max_len:
        return False, "too_long(%d)" % len(t)
    if len(t) < 4:
        return False, "too_short"
    if t in ("这个视频还不错", "你可能会喜欢这个"):
        return False, "fallback_stub"
    leaks = ("Here's a thinking process", "<think>", "</think>", "```",
             "Analyze User Input", "**Step", "As an AI",
             "作为AI", "作为一个AI", "语言模型")
    for s in leaks:
        if s in t:
            return False, "reasoning_leak"
    uniq = set(t)
    if len(uniq) <= 2:
        return False, "degenerate_repeat"
    punct = set(" ?!?!.,;:~-_=+*/|()[]{}<>@#$%^&'\"`。！？、；：~—…·「」『』（）【】《》，")
    punct.update([chr(9), chr(10), chr(13)])
    if uniq.issubset(punct):
        return False, "punctuation_only"
    alnum = sum(1 for c in t if ("一" <= c <= "鿿") or c.isalnum())
    if alnum < 4 or float(alnum) / len(t) < 0.30:
        return False, "low_alnum_ratio"
    return True, ""


def send_comment(oid, comment_text, oid_type=1, root=None, parent=None):
    """发送评论，返回 (是否成功, 失败原因)。
    带 root/parent 就是楼中楼回复（root=顶层评论 rpid，parent 默认同 root）。"""
    # 发送前质量闸门：不合格直接返回失败，让调用方计入 comment_fail_streak
    _ok, _why = comment_quality_ok(comment_text)
    if not _ok:
        print("  ⛔ 评论质量门控拦截（%s）：%r" % (_why, (comment_text or "")[:60]))
        return False, "quality_gate_rejected:" + _why
    url = "https://api.bilibili.com/x/v2/reply/add"
    data = {
        "oid": oid,
        "type": oid_type,
        "message": comment_text,
        "csrf": BILI_JCT
    }
    if root or parent:
        data["root"] = root or parent
        data["parent"] = parent or root
    else:
        # B站楼中楼回复禁止携带图片；只有顶层评论允许上传并附带配图。
        add_comment_picture(data, comment_text, headers, BILI_JCT)
    try:
        resp = requests.post(url, headers=headers, data=data, timeout=15)
        result = resp.json()
        if result.get("code") == 0:
            return True, ""
        return False, f"{result.get('code')} {result.get('message', '')}".strip()
    except Exception as e:
        return False, str(e)

def get_video_oid(bvid):
    """获取视频的 aid（oid）"""
    url = "https://api.bilibili.com/x/web-interface/view"
    params = {"bvid": bvid}
    try:
        resp = requests.get(url, headers=headers, params=params, timeout=10)
        data = resp.json()
    except Exception as e:
        print(f"  ⚠️ 获取oid异常：{e}")
        return None
    if data.get("code") != 0:
        return None
    return data["data"]["aid"]

# ========== 记忆存储 ==========
def save_external_memory(external_memory, bvid, video_info, video_description, comment):
    """保存到外部记忆"""
    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    if bvid not in external_memory:
        external_memory[bvid] = {
            "title": video_info["title"],
            "up_name": video_info["up_name"],
            "up_mid": str(video_info["up_mid"]),
            "description": video_description,
            "comments": []
        }
    external_memory[bvid]["comments"].append({
        "time": now,
        "content": comment
    })
    save_json(EXTERNAL_MEMORY_FILE, external_memory)

# ========== 主流程 ==========
def run(*, batch_limit=None):
    from config import PROACTIVE_LIKE, PROACTIVE_COIN, PROACTIVE_FAV, PROACTIVE_FOLLOW, PROACTIVE_COMMENT
    generate_cookies_file()

    # 同一时间只允许一个 Proactive 进程（定时触发 + 手动触发可能撞一起）
    import fcntl
    os.makedirs("data", exist_ok=True)
    _slot = None
    if "--slot" in sys.argv:
        _i = sys.argv.index("--slot")
        if _i + 1 < len(sys.argv):
            _slot = sys.argv[_i + 1]

    def _mark_slot(done):
        """把本次 slot 标记为已完成 / 待补发，避免被 ai.py 误判为已触发。"""
        if not _slot:
            return
        try:
            sf = "data/schedule_today.json"
            sched = load_json(sf, {})
            pend = sched.get("proactive_pending", [])
            trig = sched.get("proactive_triggered", [])
            if done:
                sched["proactive_pending"] = [t for t in pend if t != _slot]
                if _slot not in trig:
                    trig.append(_slot)
                sched["proactive_triggered"] = trig
            else:
                if _slot not in pend:
                    pend.append(_slot)
                sched["proactive_pending"] = pend
            save_json(sf, sched)
        except Exception as e:
            print(f"⚠️ 记录 slot 状态失败：{e}")

    _lock = open("data/proactive.lock", "w")
    try:
        fcntl.flock(_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        print("📌 已有一个刷视频进程在跑，本进程退出（记入补发队列）")
        _mark_slot(False)
        return
    _lock.write(str(os.getpid()))
    _lock.flush()
    _mark_slot(True)

    # 检查今天是否已经刷过B站了
    watch_log = load_json(WATCH_LOG_FILE, [])
    today_str = datetime.now().strftime("%Y-%m-%d")
    today_watched = [l for l in watch_log if l.get("time", "").startswith(today_str)]
    remaining = DAILY_WATCH_COUNT - len(today_watched)
    if _slot:
        batch_limit = max(6, int(_RAW_CFG.get("PROACTIVE_RETRY_WATCH_CAP", 12) or 12))
    if batch_limit is not None:
        remaining = min(remaining, batch_limit)

    # 评论额度按“今天已发出去的”算，跨多次运行不会超
    proactive_log = load_json("data/proactive_log.json", [])
    today_commented = [e for e in proactive_log if str(e.get("time", "")).startswith(today_str)]
    comment_remaining = DAILY_COMMENT_COUNT - len(today_commented)
    # 当日总评论上限（跨多次运行累计），防止提高排班后总量失控
    if DAILY_COMMENT_CAP > 0:
        _left = DAILY_COMMENT_CAP - len(today_commented)
        comment_remaining = min(comment_remaining, max(0, _left))
    # 楼中楼回复额度（跨多次运行累计）
    _replies_today = sum(1 for e in today_commented if e.get("reply_to"))
    reply_remaining = max(0, REPLY_DAILY_CAP - _replies_today)

    # 投币额度同样按今天已经投出去的算
    coins_used = sum(1 for l in today_watched
                     if any("投币" in a for a in l.get("actions", [])))
    coin_remaining = DAILY_COIN_COUNT - coins_used

    if remaining <= 0:
        print(f"📌 今天已经看了 {len(today_watched)} 个视频，不再重复刷B站")
        return

    print(f"🎯 Bot刷B站模式启动 | 今日目标：看 {_fmt_limit(DAILY_WATCH_COUNT)} 个视频"
          f"（还剩 {_fmt_limit(remaining)} 个），评论 {_fmt_limit(DAILY_COMMENT_COUNT)} 条"
          f"（还剩 {_fmt_limit(comment_remaining)} 条），投币上限 {DAILY_COIN_COUNT} 个"
          f"（还剩 {max(0, coin_remaining)} 个）")

    external_memory = load_json(EXTERNAL_MEMORY_FILE, {})
    commented_videos = set(load_json(COMMENTED_FILE, []))

    # 已看过的视频（防止重复看）= 评论过的 + watch_log里看过的 + 外部记忆里看过的
    watched_bvids = set(commented_videos)
    for entry in watch_log:
        bvid = entry.get("bvid", "")
        if bvid:
            watched_bvids.add(bvid)
    watched_bvids.update(b for b in external_memory if b)

    # 2025年过滤线
    min_pubdate = int(datetime(2025, 1, 1).timestamp())

    target_videos = []

    # 1. 特别关心的UP主（必回）
    print("📌 检查特别关心的UP主...")
    from config import get_raw_config
    special_mids = get_raw_config().get("PROACTIVE_FOLLOW_UIDS", [])
    for mid in special_mids:
        video = get_up_latest_video(mid)
        _touch_progress()
        three_months_ago = datetime.now() - timedelta(days=90)
        if video and video["bvid"] not in watched_bvids:
            pubdate = safe_pubdate(video.get("pubdate", 0))
            if pubdate and pubdate >= min_pubdate and datetime.fromtimestamp(pubdate) >= three_months_ago:
                target_videos.insert(0, video)
                print(f"  ⭐ 特别关心：{video['up_name']} - {video['title']}")
            elif pubdate and pubdate < min_pubdate:
                print(f"  ⏭️ 跳过（2025年前）：{video['up_name']} - {video['title']}")

   # 2. 关注的UP主：今日更新的排前面，最近没看的也收进候选池
    print("👥 检查关注的UP主...")
    following_mids = get_followings(pages=FOLLOWING_PAGES)
    _touch_progress()
    print(f"  关注列表 {len(following_mids)} 个UP主")
    today = datetime.now().date()
    for mid in following_mids:
        video = get_up_latest_video(mid)
        _touch_progress()
        time.sleep(random.uniform(0.3, 1.0))
        if video and video["bvid"] not in watched_bvids:
            pubdate = safe_pubdate(video.get("pubdate", 0))
            if pubdate and pubdate < min_pubdate:
                continue  # 跳过2025年前的视频
            is_today = pubdate and datetime.fromtimestamp(pubdate).date() == today
            if is_today:
                target_videos.insert(0, video)
                video["_today"] = True
                print(f"  🔔 今日更新：{video['up_name']} - {video['title']}")
            else:
                target_videos.append(video)

    # 3. 喜好分区热门视频
    print("🔥 获取分区热门视频...")
    random.shuffle(PREFERRED_TIDS)
    # 候选池按目标量的三倍准备，避免去重/过滤后不够
    # 目标池子按 3 倍备选，但设上限，否则 300 条目标要抓 900 个候选，抓不完
    pool_target = min(max(remaining * 3, remaining + 10), 500)
    if batch_limit is not None:
        pool_target = min(pool_target, max(remaining * 2, 16))
    for tid in PREFERRED_TIDS:
        if len(target_videos) >= pool_target:
            break
        hot_videos = get_hot_videos_by_tid(tid)
        _touch_progress()
        for v in hot_videos:
            if v["bvid"] not in watched_bvids:
                pubdate = safe_pubdate(v.get("pubdate", 0))
                if pubdate and pubdate < min_pubdate:
                    continue  # 跳过2025年前的视频
                target_videos.append(v)
        time.sleep(random.uniform(1.0, 2.0))  # 分区之间歇一下，别把接口打急

    # 4. 分区凑不够就从全站热门补
    if len(target_videos) < pool_target and POPULAR_PAGES:
        print("🔥 分区不够，补充全站热门...")
        for v in get_popular_videos():
            if v["bvid"] not in watched_bvids:
                pubdate = safe_pubdate(v.get("pubdate", 0))
                if pubdate and pubdate < min_pubdate:
                    continue
                target_videos.append(v)

    # 去重
    seen = set()
    unique_videos = []
    for v in target_videos:
        if v["bvid"] not in seen:
            seen.add(v["bvid"])
            unique_videos.append(v)

    # 随机打乱
    special_count = len(special_mids)
    if len(unique_videos) > special_count:
        tail = unique_videos[special_count:]
        random.shuffle(tail)
        unique_videos = unique_videos[:special_count] + tail

    # 跳过自己的视频
    unique_videos = [v for v in unique_videos if str(v.get("up_mid", "")) != DEDE_USER_ID]
    planned = unique_videos[:remaining]
    print(f"📋 共找到 {len(unique_videos)} 个视频，本轮计划看 {len(planned)} 个")

    # 先把「读字幕/封面 + 写评价」并行跑完（本地模型网关空闲时多路并发），
    # 点赞/评论/关注这类对 B站 的写操作仍然在主线程串行，避免风控。
    from concurrent.futures import ThreadPoolExecutor, as_completed
    prepared = {}
    _filtered = object()

    def _prepare(video):
        time.sleep(random.uniform(0, 1.5))  # 错开对 B站接口的请求
        desc, sub_ok = analyze_video(video["bvid"], video["title"],
                                     video.get("desc", ""), video.get("pic", ""))
        if npu.skip_video(video, desc, special_mids):
            return video["bvid"], desc, _filtered, sub_ok
        ev = evaluate_video(video, desc) if desc else None
        return video["bvid"], desc, ev, sub_ok

    if planned:
        print(f"🔍 并行分析 {len(planned)} 个视频（{ANALYZE_WORKERS} 路并发）...")
        with ThreadPoolExecutor(max_workers=ANALYZE_WORKERS) as pool:
            futures = [pool.submit(_prepare, v) for v in planned]
            for finished, fut in enumerate(as_completed(futures), 1):
                _touch_progress()
                print(f"  预分析进度 {finished}/{len(planned)}")
                try:
                    _bvid, _desc, _ev, _sub = fut.result()
                    prepared[_bvid] = (_desc, _ev, _sub)
                except Exception as e:
                    print(f"  ⚠️ 预分析失败：{e}")
        print(f"✅ 分析完成 {len(prepared)}/{len(planned)} 个")

    watch_count = 0
    comment_count = 0
    coin_count = 0
    replied = 0
    comment_fail_streak = 0
    comment_blocked = False
    # 本轮闸门计数（用来判断瓶颈在评分还是在字幕）
    stats = {"scanned": 0, "scored": 0, "with_subtitle": 0,
             "commented": 0, "replied": 0, "failed": 0}

    for video in planned:
        if watch_count >= remaining:
            break
        _touch_progress()

        bvid = video["bvid"]
        stats["scanned"] += 1

        print(f"\n{'='*50}")
        print(f"🎬 [{watch_count+1}/{remaining}] {video['title']} by {video['up_name']}")

        video_description, evaluation, subtitle_ok = prepared.get(bvid, ("", None, False))
        if video_description:
            print(f"  📝 视频描述：{video_description[:60]}...")
        else:
            print("  ⚠️ 分析失败，按空内容处理")

        if evaluation is _filtered or not evaluation:
            filtered = evaluation is _filtered
            print("  初筛跳过互动" if filtered else "  ⚠️ 评价失败，跳过互动")
            # 即使评价失败也记录已看，防止重复下载
            watch_log.append({
                "time": datetime.now().strftime("%Y-%m-%d %H:%M"),
                "platform": DEFAULT_PLATFORM,
                "content_id": bvid,
                "bvid": bvid,
                "title": video.get("title", ""),
                "up_name": video.get("up_name", ""),
                "up_mid": str(video.get("up_mid", "")),
                "score": 0, "mood": "未知", "comment": "初筛跳过" if filtered else "评价失败",
                "prefilter_skipped": filtered,
                "review": "", "actions": [], "pic": video.get("pic", "")
            })
            save_json(WATCH_LOG_FILE, watch_log[-WATCH_LOG_KEEP:])
            watched_bvids.add(bvid)
            watch_count += 1
            continue

        score = evaluation.get("score", 5)
        comment = evaluation.get("comment", "")
        mood = evaluation.get("mood", "平静")
        review = evaluation.get("review", "")
        want_follow = evaluation.get("want_follow", False)

        print(f"  ⭐ 评分：{score}/10 | 心情：{mood}")
        print(f"  💭 短评：{comment}")
        print(f"  📖 感想：{review}")
        if score >= COMMENT_MIN_SCORE:
            stats["scored"] += 1
        if subtitle_ok:
            stats["with_subtitle"] += 1

        # ===== 根据评分决定互动 =====
        oid = get_video_oid(bvid)
        actions = []

        if oid:
            # 点赞：>=6分
            if score >= 6 and PROACTIVE_LIKE:
                if like_video(oid):
                    actions.append("👍点赞")
                    print(f"  👍 点赞成功")
                    # 点赞没有数量上限，但别把接口打急
                    time.sleep(random.uniform(0.8, 2.2))

            # 投币：>=8分，且今天还没投满上限
            if score >= 8 and PROACTIVE_COIN and coin_count < coin_remaining:
                if coin_video(oid):
                    coin_count += 1
                    actions.append("🪙投币")
                    print(f"  🪙 投币成功（今日 {coins_used + coin_count}/{DAILY_COIN_COUNT}）")

            # 收藏：>=8分
            if score >= 8 and PROACTIVE_FAV:
                if fav_video(oid):
                    actions.append("⭐收藏")
                    print(f"  ⭐ 收藏成功")

            # 评论：达到门槛分 且 还有今天的评论额度，且（要求时）字幕对得上
            # 字幕闸：有字幕 || 不强制 || 高分放行（NOSUB_MIN_SCORE）
            _sub_ok = (subtitle_ok or not COMMENT_REQUIRE_SUBTITLE
                       or (NOSUB_MIN_SCORE > 0 and score >= NOSUB_MIN_SCORE))
            if (score >= COMMENT_MIN_SCORE and COMMENT_REQUIRE_SUBTITLE and not _sub_ok
                    and PROACTIVE_COMMENT and not comment_blocked
                    and comment_count < comment_remaining):
                print(f"  ⏭️ 没有可用字幕（评分 {score}，无字幕门槛 {NOSUB_MIN_SCORE}），跳过评论")
            if (score >= COMMENT_MIN_SCORE and comment_count < comment_remaining
                    and PROACTIVE_COMMENT and not comment_blocked
                    and _sub_ok):
                if comment_count:
                    time.sleep(random.uniform(COMMENT_GAP_S, COMMENT_GAP_S * 2))
                # 先看评论区：避免说重复的话；有空位时接别人的评论
                _existing = _fetch_comments(oid, COMMENTS_TO_READ)
                _reply_to = None
                if _existing and replied < reply_remaining and random.random() < REPLY_RATIO:
                    _cands = [c for c in _existing
                              if 5 <= len(c.get("message", "")) <= 120
                              and c.get("like", 0) >= 5 and c.get("rpid")]
                    if _cands:
                        _reply_to = random.choice(_cands[:6])
                proactive_comment = generate_proactive_comment(
                    video, video_description,
                    existing_comments=_existing, reply_to=_reply_to,
                    no_subtitle=(not subtitle_ok and NOSUB_MIN_SCORE > 0
                                 and score >= NOSUB_MIN_SCORE),
                    allow_media=not _reply_to)
                if _reply_to:
                    ok, err = send_comment(oid, proactive_comment,
                                           root=_reply_to["rpid"], parent=_reply_to["rpid"])
                else:
                    ok, err = send_comment(oid, proactive_comment)
                if ok:
                    comment_fail_streak = 0
                    comment_count += 1
                    stats["commented"] += 1
                    if _reply_to:
                        replied += 1
                        stats["replied"] += 1
                        actions.append("↩️回复评论")
                        print(f"  ↩️ 回复成功（→{_reply_to.get('uname', '')}）：{proactive_comment}")
                    else:
                        actions.append("💬评论")
                        print(f"  💬 评论成功：{proactive_comment}")

                    commented_videos.add(bvid)
                    save_json(COMMENTED_FILE, list(commented_videos))
                    save_external_memory(external_memory, bvid, video, video_description, proactive_comment)

                    # 保存主动评论日志
                    proactive_log = load_json("data/proactive_log.json", [])
                    proactive_log.append({
                        "time": datetime.now().strftime("%Y-%m-%d %H:%M"),
                        "bvid": bvid,
                        "title": video.get("title", ""),
                        "comment": proactive_comment,
                        "reply_to": ({"rpid": _reply_to["rpid"],
                                      "uname": _reply_to.get("uname", "")}
                                     if _reply_to else None)
                    })
                    save_json("data/proactive_log.json", proactive_log[-1000:])
                else:
                    comment_fail_streak += 1
                    stats["failed"] += 1
                    print(f"  ⚠️ 评论失败（{err}），连续失败 {comment_fail_streak} 次")
                    if comment_fail_streak >= 3:
                        comment_blocked = True
                        print("  ⛔ 连续评论失败，今天停止评论，避免账号被风控")

            # ===== 评价评论区里的好评论（不要求自己先评论这个视频）=====
            if (PROACTIVE_COMMENT and oid and EVAL_COMMENTS_PER_VIDEO > 0
                    and not comment_blocked):
                _eval_pool = _fetch_comments(oid, COMMENTS_TO_READ)
                _replied_set = set(load_json(REPLIED_RPIDS_FILE, []))
                for _pick in pick_quality_comments(
                        _eval_pool, _replied_set, EVAL_COMMENTS_PER_VIDEO):
                    _others = [x for x in _eval_pool if x.get("rpid") != _pick["rpid"]]
                    _txt = generate_proactive_comment(
                        video, video_description,
                        existing_comments=_others, reply_to=_pick,
                        no_subtitle=(not subtitle_ok), allow_media=False)
                    if not _txt:
                        continue
                    if comment_count:
                        time.sleep(random.uniform(COMMENT_GAP_S, COMMENT_GAP_S * 2))
                    _ok, _err = send_comment(oid, _txt,
                                             root=_pick["rpid"], parent=_pick["rpid"])
                    if _ok:
                        comment_count += 1
                        replied += 1
                        stats["commented"] += 1
                        stats["replied"] += 1
                        actions.append("↩️评价评论")
                        _replied_set.add(_pick["rpid"])
                        save_json(REPLIED_RPIDS_FILE, list(_replied_set))
                        print(f"  ↩️ 评价评论（{_pick.get('uname', '')}）：{_txt}")
                    else:
                        comment_fail_streak += 1
                        stats["failed"] += 1
                        print(f"  ⚠️ 评价评论失败（{_err}），连续失败 {comment_fail_streak} 次")
                        if comment_fail_streak >= 3:
                            comment_blocked = True
                            print("  ⛔ 连续失败，本轮停止评论，避免账号被风控")
                            break

            # 推荐给主人
            if evaluation.get("recommend_owner", False) and oid:
                from config import get_raw_config as _grc3
                _rcfg = _grc3()
                _owner_bili = _rcfg.get("OWNER_BILI_NAME", "")
                _owner_name = _rcfg.get("OWNER_NAME", "") or "主人"
                # 主人号就是 bot 自己时，@主人 等于 @自己，跳过
                _owner_is_self = str(_rcfg.get("OWNER_MID", "")) == str(DEDE_USER_ID)
                if _owner_bili and not _owner_is_self:
                    # 让AI生成一条自然的推荐语（带人设）
                    try:
                        # 读取人设
                        _active = _rcfg.get("ACTIVE_PERSONA", "default")
                        _personas = load_json("data/personas.json", [])
                        _p = next((p for p in _personas if p.get("name") == _active), None)
                        _persona_text = (_p.get("system_prompt", "") if _p else "")[:500]
                        
                        if _persona_text:
                            _rec_system = _persona_text
                        else:
                            _bot_name = _rcfg.get("BOT_NAME", "霜序")
                            _rec_system = f"你是{_bot_name}，说话自然有个性。"
                        
                        _rec_prompt = f"""你刚看完视频「{video.get('title', '')}」，觉得很不错想推荐给{_owner_name}。
写一句简短的推荐语，要求：
- 用你自己的语气，自然随意
- 不超过25字
- 不要带@、不要带任何人名或称呼
- 直接输出推荐语"""
                        _rec_resp = or_client.chat.completions.create(
                            model=OR_CHAT_MODEL, max_tokens=60,
                            messages=[
                                {"role": "system", "content": _rec_system},
                                {"role": "user", "content": _rec_prompt}
                            ]
                        )
                        rec_text = _rec_resp.choices[0].message.content.strip()
                        # 清理可能残留的@和称呼
                        rec_text = re.sub(r'@\S+\s*', '', rec_text)
                        rec_text = re.sub(r'^(主人|柠弥|亲爱的)[，,\s]*', '', rec_text)
                    except:
                        rec_text = evaluation.get("recommend_reason", "你可能会喜欢这个")
                    rec_msg = f"@{_owner_bili} {rec_text}"
                    rec_ok, rec_err = send_comment(oid, rec_msg)
                    if rec_ok:
                        actions.append("📢推荐给主人")
                        print(f"  📢 已@主人：{rec_msg}")
                    else:
                        print(f"  ⚠️ 推荐评论失败：{rec_err}")

        # 关注UP主：>=9分 或 评价里want_follow
        if (score >= 9 or want_follow) and PROACTIVE_FOLLOW and str(video.get("up_mid", "")) != str(OWNER_MID):
            if follow_user(video["up_mid"]):
                actions.append("➕关注")
                print(f"  ➕ 关注了 {video['up_name']}")

        # ===== 保存观影日记 =====
        log_entry = {
            "time": datetime.now().strftime("%Y-%m-%d %H:%M"),
            "platform": DEFAULT_PLATFORM,
            "content_id": bvid,
            "bvid": bvid,
            "title": video.get("title", ""),
            "up_name": video.get("up_name", ""),
            "up_mid": str(video.get("up_mid", "")),
            "score": score,
            "mood": mood,
            "comment": comment,
            "review": review,
            "actions": actions,
            "pic": video.get("pic", "")
        }
        watch_log.append(log_entry)
        save_json(WATCH_LOG_FILE, watch_log[-WATCH_LOG_KEEP:])  # 保留最近 WATCH_LOG_KEEP 条

        # ===== 所有看过的视频都存入外部记忆 =====
        if bvid not in external_memory:
            external_memory[bvid] = {
                "title": video.get("title", ""),
                "up_name": video.get("up_name", ""),
                "up_mid": str(video.get("up_mid", "")),
                "description": video_description,
                "score": score,
                "mood": mood,
                "review": review,
                "watched_at": datetime.now().strftime("%Y-%m-%d %H:%M"),
                "comments": []
            }
            save_json(EXTERNAL_MEMORY_FILE, external_memory)

        # 标记已看（防止本轮后续重复）
        watched_bvids.add(bvid)

        watch_count += 1
        action_str = " ".join(actions) if actions else "（默默看完）"
        print(f"  📊 互动：{action_str}")
        # 视频之间的间隔：分析已经并行做完，这里只隔开对 B站 的互动
        if watch_count < remaining:
            wait = random.randint(8, 20)
            print(f"  ⏳ 等待 {wait} 秒...")
            time.sleep(wait)

    print(f"\n{'='*50}")
    print(f"🎉 今日刷B站完成！看了 {watch_count} 个视频，评论了 {comment_count} 条"
          f"（其中回复 {stats['replied']} 条）")
    print(f"📈 本轮闸门：扫 {stats['scanned']} | 过评分 {stats['scored']}"
          f" | 有字幕 {stats['with_subtitle']} | 评论 {stats['commented']}"
          f" | 回复 {stats['replied']} | 失败 {stats['failed']}"
          f" | 原文评论额度剩 {max(0, comment_remaining - comment_count)}"
          f" | 回复额度剩 {max(0, reply_remaining - replied)}")

    
def _loop_forever():
    """常驻模式：跑完一轮歇一会儿再开始下一轮；休眠时段长睡。"""
    from config import get_raw_config as _grc
    _cfg = _grc()
    sleep_start = int(_cfg.get("SLEEP_START", 2) or 2)
    sleep_end = int(_cfg.get("SLEEP_END", 8) or 8)
    _start_watchdog()
    # Preserve an already scheduled wakeup on maintenance restarts.
    try:
        with open("/run/bilibili-proactive.resume", encoding="ascii") as f:
            delay = min(1800, max(0, int(f.read()) - time.time()))
        if delay:
            _touch_progress(planned_wait=delay)
            print(f"[task-route] resume in {delay:.0f}s", flush=True)
            time.sleep(delay)
    except (FileNotFoundError, ValueError):
        pass
    while True:
        _touch_progress()
        try:
            run(batch_limit=LOOP_WATCH_CAP)
        except Exception as exc:
            print(f"⚠️ 本轮异常：{type(exc).__name__}: {exc}")
        hour = datetime.now().hour
        if sleep_start < sleep_end:
            sleeping = hour < sleep_start or hour >= sleep_end
        else:
            sleeping = hour >= sleep_end and hour < sleep_start
        if sleeping:
            print(f"😴 休眠时段（{sleep_start}:00-{sleep_end}:00），30 分钟后再看")
            gap = 1800
        else:
            gap = LOOP_GAP_S + random.randint(0, 180)
            print(f"⏳ {gap} 秒后开始下一轮")
        _touch_progress(planned_wait=gap)
        time.sleep(gap)


if __name__ == "__main__":
    if "--loop" in sys.argv:
        _loop_forever()
    else:
        run()
