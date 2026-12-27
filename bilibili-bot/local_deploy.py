"""Helpers for safe, unconfigured local deployment of the Flask panel.

This module has no third-party dependencies. It is intentionally importable
before the application is configured: it never contacts external services,
never reads credentials from outside this repository, and never prints secrets.
"""

import json
import os
import secrets
import stat
import sys
from datetime import timedelta


REPO_ROOT = os.path.dirname(os.path.abspath(__file__))
CONFIG_FILE = os.path.join(REPO_ROOT, "config.json")
CREDENTIALS_FILE = os.path.join(REPO_ROOT, "data", "local_credentials.json")
DATA_DIR = os.path.join(REPO_ROOT, "data")
LOG_DIR = os.path.join(DATA_DIR, "logs")
IMAGE_DIR = os.path.join(DATA_DIR, "images")
RUNTIME_DIR = os.path.join(DATA_DIR, "run")

SAFE_LOCAL_DEFAULTS = {
    # Account, refresh and API credentials are deliberately blank.
    "SESSDATA": "",
    "BILI_JCT": "",
    "DEDE_USER_ID": "",
    "OWNER_MID": 0,
    "REFRESH_TOKEN": "",
    "OR_API_KEY": "",
    "OR_BASE_URL": "",
    "OR_CHAT_MODEL": "",
    "OR_CHAT_MODEL_FALLBACK": "",
    "OR_CHAT_URL": "",
    "OR_CHAT_KEY": "",
    "OR_VISION_MODEL": "",
    "OR_VISION_MODEL_FALLBACK": "",
    "OR_VISION_URL": "",
    "OR_VISION_KEY": "",
    "OR_SEARCH_MODEL": "",
    "OR_SEARCH_MODEL_FALLBACK": "",
    "OR_SEARCH_URL": "",
    "OR_SEARCH_KEY": "",
    "OR_IMAGE_MODEL": "",
    "OR_IMAGE_MODEL_FALLBACK": "",
    "OR_IMAGE_URL": "",
    "OR_IMAGE_KEY": "",
    "SILICON_API_KEY": "",
    "EMBED_BASE_URL": "",
    "EMBED_MODEL": "",

    # No automatic/external account actions or scheduled inference on first run.
    "ENABLE_WEB_SEARCH": False,
    "ENABLE_PROACTIVE": False,
    "ENABLE_DYNAMIC": False,
    "ENABLE_PERSONALITY_EVOLUTION": False,
    "ENABLE_MOOD": False,
    "ENABLE_AFFECTION": False,
    "ENABLE_PRIVATE_MESSAGES": False,
    "PRIVATE_MESSAGE_AUTO_REPLY": False,
    "PRIVATE_MESSAGE_AUTO_BLOCK": False,
    "PROACTIVE_LIKE": False,
    "PROACTIVE_COIN": False,
    "PROACTIVE_FAV": False,
    "PROACTIVE_FOLLOW": False,
    "PROACTIVE_COMMENT": False,
    "DYNAMIC_ENABLED": False,
    "EVOLVE_HOUR": 1,
    "SLEEP_START": 2,
    "SLEEP_END": 8,

    # Cosmetic defaults only; no Chinese example placeholders.
    "BOT_NAME": "Bot",
    "BOT_AVATAR": "🤖",
    "USER_AVATAR": "🌙",
    "BOT_WELCOME": "你好，有什么想聊的？",
    "BOT_SUBTITLE": "AI 聊天助手",
    "OWNER_NAME": "",
    "OWNER_BILI_NAME": "",
}

# Optional legacy keys retained so a newly created config remains compatible
# with upstream modules that may read additional fields directly.
LEGACY_CONFIG_KEYS = {
    "BOT_WELCOME": "你好，有什么想聊的？",
    "PROMPT_DYNAMIC": "",
    "PROMPT_PROACTIVE_COMMENT": "",
    "PROMPT_VIDEO_EVALUATE": "",
    "PROMPT_PERSONALITY_EVOLVE": "",
    "PROMPT_SEARCH_PREFIX": "",
    "PROMPT_IMAGINE": "",
    "PROMPT_PRIVATE_MESSAGE": "",
    "PRIVATE_MESSAGE_REPLY_SCOPE": "all",
    "PRIVATE_MESSAGE_REPLY_WHITELIST_UIDS": [],
    "PRIVATE_MESSAGE_BLOCK_WHITELIST_UIDS": [],
    "PRIVATE_MESSAGE_TRUSTED_DOMAINS": ["bilibili.com", "b23.tv"],
    "PRIVATE_MESSAGE_MAX_MESSAGE_AGE": 3600,
    "PRIVATE_MESSAGE_MAX_PER_POLL": 3,
    "PROACTIVE_VIDEO_COUNT": 3,
    "PROACTIVE_COMMENT_COUNT": 2,
    "PROACTIVE_TIMES_COUNT": 2,
    "MOOD_WEIGHT": 0.5,
    "ACTIVE_PERSONA": "default",
    "PROACTIVE_FOLLOW_UIDS": [],
    "PREFERRED_TIDS": [17, 160, 211, 3, 13, 167, 321, 36, 129],
    "DYNAMIC_TOPICS": [],
}


def _owner_only(path):
    """Best-effort restrictive permissions on POSIX; Windows uses its ACL."""
    try:
        os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)
    except OSError:
        pass


def _write_json_private(path, payload):
    temp_path = path + ".tmp"
    with open(temp_path, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
    _owner_only(temp_path)
    os.replace(temp_path, path)
    _owner_only(path)


def _read_json(path):
    try:
        with open(path, "r", encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return {}


def ensure_local_setup():
    """Create unconfigured config/password/secret files only when absent.

    Existing user configuration is never replaced. Returns a dict containing
    the panel password and session secret; callers must not log its values.
    """
    os.makedirs(DATA_DIR, exist_ok=True)
    os.makedirs(IMAGE_DIR, exist_ok=True)
    os.makedirs(LOG_DIR, exist_ok=True)
    os.makedirs(RUNTIME_DIR, exist_ok=True)

    if not os.path.exists(CONFIG_FILE):
        # Merge with any legacy defaults without importing config.py first:
        # that module prints emoji, which can fail on a GBK Windows console.
        config = dict(LEGACY_CONFIG_KEYS)
        config.update(SAFE_LOCAL_DEFAULTS)
        _write_json_private(CONFIG_FILE, config)

    credentials = _read_json(CREDENTIALS_FILE)
    changed = False
    if not str(credentials.get("CHAT_PASSWORD") or ""):
        credentials["CHAT_PASSWORD"] = secrets.token_urlsafe(24)
        changed = True
    if not str(credentials.get("SECRET_KEY") or ""):
        credentials["SECRET_KEY"] = secrets.token_hex(32)
        changed = True
    if changed or not os.path.exists(CREDENTIALS_FILE):
        _write_json_private(CREDENTIALS_FILE, credentials)
    return credentials


def configure_utf8_output():
    """Make redirected logs and console output UTF-8 on Windows."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure:
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except (OSError, ValueError):
                pass


def load_credentials():
    """Read only this repository's local credentials file; never create it here."""
    return _read_json(CREDENTIALS_FILE)


def configure_app(app, credentials):
    """Apply local-host-safe session settings without changing auth exemptions."""
    app.secret_key = (
        os.environ.get("SECRET_KEY")
        or credentials.get("SECRET_KEY")
        or secrets.token_hex(32)
    )
    app.permanent_session_lifetime = timedelta(days=30)
    app.config.update(
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=False,  # local deployment defaults to plain HTTP
        SESSION_COOKIE_NAME="bilibili_panel_session",
    )


def required_model_config(cfg, model_type):
    """Return a user-facing missing-config message, or None when configured."""
    prefix = "OR_" + model_type.upper()
    base_url = cfg.get(prefix + "_URL") or cfg.get("OR_BASE_URL") or ""
    api_key = cfg.get(prefix + "_KEY") or cfg.get("OR_API_KEY") or ""
    model = cfg.get(prefix + "_MODEL") or ""
    missing = []
    if not str(base_url).strip():
        missing.append("API Base URL")
    if not str(api_key).strip():
        missing.append("API Key")
    if not str(model).strip():
        missing.append("模型 ID")
    if missing:
        return (
            "尚未配置" + model_type + "模型的 " + "、".join(missing)
            + "。请在「系统设置」中填写并保存；本次请求未发送。"
        )
    return None


def bot_prerequisites(cfg):
    """Describe why the account-automation bot may not be started yet."""
    missing = []
    for key, label in (
        ("SESSDATA", "SESSDATA"),
        ("BILI_JCT", "bili_jct"),
        ("DEDE_USER_ID", "DedeUserID"),
    ):
        if not str(cfg.get(key) or "").strip():
            missing.append("B站登录信息 " + label)
    if not str(cfg.get("OR_BASE_URL") or "").strip():
        missing.append("API Base URL")
    if not str(cfg.get("OR_API_KEY") or "").strip():
        missing.append("API Key")
    if not str(cfg.get("OR_CHAT_MODEL") or "").strip():
        missing.append("对话模型 ID")
    return missing
