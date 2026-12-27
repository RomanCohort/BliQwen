"""Shared, environment-overridable path configuration for the video pipeline.

All legacy machine-specific absolute paths are replaced by defaults relative to
this repository plus environment variables (see config.example.env).
"""
import os
from pathlib import Path

ROOT = Path(os.environ.get("DAILY_VIDEO_ROOT") or Path(__file__).resolve().parent).resolve()

# External services / sibling modules (override for your deployment)
PARENT_DIR = Path(os.environ.get("DAILY_VIDEO_PARENT") or ROOT.parent).resolve()
import sys
PYTHON = os.environ.get("DAILY_VIDEO_PYTHON") or sys.executable
NODE = os.environ.get("DAILY_VIDEO_NODE") or "node"
SERVER = os.environ.get("DAILY_VIDEO_SERVER") or "root@127.0.0.1"
SSH_KEY = os.environ.get("DAILY_VIDEO_SSH_KEY") or ""
SSH_KNOWN_HOSTS = os.environ.get("DAILY_VIDEO_SSH_KNOWN_HOSTS") or ""
SSH_BIN = os.environ.get("DAILY_VIDEO_SSH_BIN") or "ssh"
SCP_BIN = os.environ.get("DAILY_VIDEO_SCP_BIN") or "scp"
ARXIV_DAILY_FILE = os.environ.get("ARXIV_DAILY_FILE") or str(ROOT / "paper.json")
MAIL_NOTIFY_DIR = os.environ.get("MAIL_NOTIFY_DIR") or str(PARENT_DIR)
WECHAT_BRIDGE_SCRIPT = os.environ.get("WECHAT_BRIDGE_SCRIPT") or str(PARENT_DIR / "wechat-bridge" / "video-transfer.mjs")
COMPAT_EVENTS_FILE = os.environ.get("COMPAT_EVENTS_FILE") or str(ROOT / "logs" / "compat-events.jsonl")
WHISPER_MODEL = os.environ.get("WHISPER_MODEL") or str(ROOT / "models" / "faster-whisper-large-v3-turbo")
OCCAMY_DB = os.environ.get("OCCAMY_DB") or str(ROOT / "data" / "qwen-api.db")
CHROME_CANDIDATES = [
    p for p in (
        os.environ.get("CHROME_BIN"),
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        "/usr/bin/chromium",
        "/usr/bin/google-chrome",
    ) if p
]


def ssh_args(server=None, key=None, known_hosts=None):
    args = ["-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=accept-new", "-o", "ConnectTimeout=20"]
    if key or SSH_KEY:
        args += ["-i", key or SSH_KEY]
    if known_hosts or SSH_KNOWN_HOSTS:
        args += ["-o", "UserKnownHostsFile=%s" % (known_hosts or SSH_KNOWN_HOSTS)]
    return args + [server or SERVER]


def env_or(path, default):
    return os.environ.get(path) or default
