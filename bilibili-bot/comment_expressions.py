"""Attach Occamy expression artwork to Bilibili comments when upload succeeds."""

import json
import os

import requests


ASSET_DIR = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "assets", "comment_expressions"
)
UPLOAD_URL = "https://api.bilibili.com/x/dynamic/feed/draw/upload_bfs"

EXPRESSION_CATALOG = {
    "default": "青羽中性站姿，手持展开的羽扇；普通招呼/平静态度",
    "greeting": "青羽打招呼；欢迎和告别",
    "surprised": "青羽惊讶表情；意外发现和反转",
    "shy": "青羽害羞；被夸奖或不好意思",
    "closed-eye-smile": "青羽闭眼微笑；温柔、开心、轻松笑意",
    "pouting": "青羽鼓嘴；轻微不满和吐槽",
    "proud-wink": "青羽拿羽扇眨一只眼；俏皮调侃、得意",
    "explaining": "青羽收起羽扇并指点；认真讲解",
    "reading": "青羽拿书阅读；文献或资料讨论",
    "thinking": "青羽思考；疑惑、审慎推敲",
    "tea": "青羽喝茶；休息和放松",
}
_UPLOAD_CACHE = {}


class CommentText(str):
    """Public text plus trusted, request-local model media metadata."""

    def __new__(cls, text, media=None):
        value = super().__new__(cls, str(text or ""))
        value.media = dict(media or {})
        return value


def choose_expression(*texts):
    """Read the final comment's model choice; never guess from keywords."""
    media = getattr(texts[-1], "media", {}) if texts else {}
    choice = media.get("image_id")
    return choice if isinstance(choice, str) and choice in EXPRESSION_CATALOG else None


def _asset_path(expression):
    if expression not in EXPRESSION_CATALOG:
        return None
    filename = "occamy-{}.png".format(expression)
    path = os.path.join(ASSET_DIR, filename)
    return path if os.path.isfile(path) else None


def upload_expression(expression, headers, csrf):
    """Upload one local portrait and return Bilibili's comment picture record."""
    if expression not in EXPRESSION_CATALOG:
        return None
    return _upload_image(_asset_path(expression), expression, headers, csrf)


def _upload_image(path, cache_key, headers, csrf):
    if cache_key in _UPLOAD_CACHE:
        return dict(_UPLOAD_CACHE[cache_key])
    if not path:
        return None

    try:
        with open(path, "rb") as image_file:
            response = requests.post(
                UPLOAD_URL,
                headers=headers,
                data={"category": "daily", "biz": "new_dyn", "csrf": csrf},
                files={"file_up": (os.path.basename(path), image_file, "image/png")},
                timeout=30,
            )
        payload = response.json()
        if payload.get("code") != 0:
            print("⚠️ 表情图片上传失败，改发纯文字评论：{}".format(
                payload.get("message", payload.get("code"))
            ))
            return None

        data = payload.get("data") or {}
        image_url = data.get("image_url")
        if not image_url:
            print("⚠️ 表情图片上传结果缺少 image_url，改发纯文字评论")
            return None
        picture = {
            "img_src": image_url,
            "img_width": int(data.get("image_width") or 0),
            "img_height": int(data.get("image_height") or 0),
            "img_size": int(data.get("img_size") or 0),
        }
        _UPLOAD_CACHE[cache_key] = picture
        return dict(picture)
    except Exception as exc:
        print("⚠️ 表情图片上传异常，改发纯文字评论：{}".format(exc))
        return None


def add_expression_picture(data, expression, headers, csrf):
    """Mutate reply/add form data with an uploaded portrait, if available."""
    picture = upload_expression(expression, headers, csrf)
    return _attach_picture(data, picture)


def _attach_picture(data, picture):
    if picture:
        data.update({
            "pictures": json.dumps([picture], ensure_ascii=False),
            "plat": 1,
            "at_name_to_mid": "{}",
            "has_vote_option": "true",
            "gaia_source": "main_web",
        })
    return picture is not None


def add_comment_picture(data, comment, headers, csrf):
    """Attach only model-selected stock or a trusted local Krea2 cache file."""
    media = getattr(comment, "media", {})
    choice = choose_expression(comment)
    if choice:
        picture = upload_expression(choice, headers, csrf)
    else:
        from pathlib import Path
        from local_krea2 import CACHE_DIR
        import re
        image_id = media.get("image_id", "")
        if not isinstance(image_id, str):
            return False
        path = CACHE_DIR / (image_id + ".png") if re.fullmatch(r"generated-[a-f0-9]{24}", image_id) else None
        if not path or path.is_symlink() or not path.is_file():
            return False
        if path.resolve().parent != Path(CACHE_DIR).resolve():
            return False
        picture = _upload_image(str(path), image_id, headers, csrf)
    print("[comment-media] source={} image={} attached={}".format(
        media.get("source", "model-existing"), media.get("image_id", "none"), bool(picture)
    ))
    return _attach_picture(data, picture)
