"""Shared, environment-overridable path configuration for the Bilibili bot.

Legacy machine-specific absolute paths are replaced by defaults relative to
this directory plus environment variables (see config.example.env).
"""
import os
from pathlib import Path

ROOT = Path(os.environ.get("BILI_BOT_ROOT") or Path(__file__).resolve().parent).resolve()
ASSETS = ROOT / "assets"
DATA = ROOT / "data"
LOGS = ROOT / "logs"

ARXIV_DAILY_FILE = os.environ.get("ARXIV_DAILY_FILE") or "/opt/arxiv-push/daily.json"
EMBED_ONNX = os.environ.get("BILI_EMBED_ONNX") or str(ASSETS / "embedding" / "model_quantized.onnx")
EMBED_TOKENIZER = os.environ.get("BILI_EMBED_TOKENIZER") or str(ASSETS / "embedding" / "tokenizer.json")
COMFY_API_KEY_FILE = os.environ.get("COMFY_API_KEY_FILE") or "/opt/comfy-api/api_key"
RULES_FILE = os.environ.get("SKILL_RULES_FILE") or str(ROOT / "skill_rules.txt")
LOG_FILE = os.environ.get("SKILL_LOG_FILE") or str(LOGS / "skill_prompt.log")
