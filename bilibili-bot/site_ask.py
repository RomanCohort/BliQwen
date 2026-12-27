"""把 B站私信转发给站点问答助手（romancohort.cloud 的 /ask）。

站点那边（character_chat）已经做了镜像仓库/论文/项目的上下文注入和配额，
这里只负责调本地接口，不重复造一份检索。
"""
import os

import requests

ASK_URL = os.environ.get("SITE_ASK_URL", "http://127.0.0.1:8000/ask")
ASK_TIMEOUT = float(os.environ.get("SITE_ASK_TIMEOUT", "180"))
ASK_MAX_CHARS = int(os.environ.get("SITE_ASK_MAX_CHARS", "600"))


class SiteAskError(RuntimeError):
    pass


def ask_site(text, client_id="bilibili", timeout=None):
    """返回站点助手的回复文本；失败抛 SiteAskError。"""
    text = str(text or "").strip()
    if not text:
        raise SiteAskError("问题为空")
    try:
        resp = requests.post(
            ASK_URL,
            json={"text": text[:ASK_MAX_CHARS], "client_id": str(client_id)[:64]},
            timeout=timeout or ASK_TIMEOUT,
        )
    except requests.RequestException as exc:
        raise SiteAskError(f"请求站点助手失败：{exc}") from exc

    if resp.status_code == 429:
        raise SiteAskError("站点问答今日额度已用完")
    if resp.status_code != 200:
        raise SiteAskError(f"站点助手返回 {resp.status_code}")
    try:
        reply = str((resp.json() or {}).get("reply") or "").strip()
    except ValueError as exc:
        raise SiteAskError(f"站点助手返回的不是 JSON：{exc}") from exc
    if not reply:
        raise SiteAskError("站点助手返回空内容")
    return reply
