"""B站公开评论 → /ling/ 的 character_chat 引擎（/api/cc/bili/comment）。

和 site_ask.py 分开：那个走 /ask（公开问答助手，有注入防御，私信仍用它），
这个走 /ling/ 的 Cli 实例（VAD 心境 + 记忆 + 语域 + 采样温度）。

端点就是普通的 say()：B站一个账号 = 一个人格，共享一份心境/记忆/history，
没有按 thread 拆状态。token 与密钥哈希只从服务器本地 0600 文件读。
"""
import io
import os

import requests

BASE = os.environ.get("CC_BILI_URL", "http://127.0.0.1:8000")
HASH_FILE = os.environ.get("BILI_HASH_FILE", "/var/lib/ling/bili_cc_hash")
TOKEN_FILE = os.environ.get("BILI_TOKEN_FILE", "/var/lib/ling/bili_cc_token")
TIMEOUT = float(os.environ.get("CC_BILI_TIMEOUT", "240"))


class CCError(RuntimeError):
    pass


def _read(path):
    try:
        with io.open(path, encoding="utf-8") as fh:
            return fh.read().strip()
    except OSError:
        return ""


def ask_cc(text, timeout=None):
    """返回 /ling/ 引擎生成的纯文本回复；失败抛 CCError。"""
    text = str(text or "").strip()
    if not text:
        raise CCError("评论为空")
    h = _read(HASH_FILE)
    token = _read(TOKEN_FILE)
    if not h or not token:
        raise CCError("B站桥未配置")
    try:
        resp = requests.post(
            BASE + "/api/cc/bili/comment",
            json={"text": text[:2000]},
            headers={"X-CC-Token": token},
            timeout=timeout or TIMEOUT,
        )
    except requests.RequestException as exc:
        raise CCError("请求 /ling/ 引擎失败：%s" % exc) from exc

    if resp.status_code != 200:
        raise CCError("/ling/ 引擎返回 %s" % resp.status_code)
    try:
        reply = str((resp.json() or {}).get("reply") or "").strip()
    except ValueError as exc:
        raise CCError("/ling/ 引擎返回的不是 JSON：%s" % exc) from exc
    if not reply:
        raise CCError("/ling/ 引擎返回空内容")
    return reply
