"""MOSS-Image comment art generator via the local comfy-api (/jobs)."""
import hashlib
import json
import os
import re
import time
from pathlib import Path

import requests

BASE_URL = "http://127.0.0.1:8032"
KEY_FILE = Path(os.environ.get("COMFY_API_KEY_FILE") or "/opt/comfy-api/api_key")
CACHE_DIR = Path(__file__).resolve().parent / "data" / "comment_art"
REFERENCE_ROOT = Path(__file__).resolve().parent / "assets" / "comment_expressions"
REFERENCE_MODE = "moss-protected-foreground-v1"


def reference_signature(reference_id):
    if reference_id != "default":
        raise ValueError("MOSS comment art only supports default portrait")
    path = REFERENCE_ROOT / "occamy-default.png"
    if path.is_symlink() or path.resolve().parent != REFERENCE_ROOT.resolve():
        raise ValueError("unsafe reference path")
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _check_png(data):
    if not data.startswith(bytes([137,80,78,71,13,10,26,10])) or len(data) > 16 * 1024 * 1024:
        raise ValueError("invalid local image")
    return data


def _atomic(path, data):
    tmp = path.with_name(path.name + "." + str(os.getpid()) + ".tmp")
    try:
        tmp.write_bytes(data)
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink()


def cached_catalog(cache_dir=None):
    directory = Path(cache_dir or CACHE_DIR)
    found = {}
    if not directory.is_dir():
        return found
    sig = reference_signature("default")
    for path in sorted(directory.glob("generated-*.json"), key=lambda x: x.stat().st_mtime, reverse=True)[:20]:
        if not re.fullmatch(r"generated-[a-f0-9]{24}", path.stem):
            continue
        image = path.with_suffix(".png")
        if image.is_symlink() or not image.is_file():
            continue
        try:
            meta = json.loads(path.read_text(encoding="utf-8"))
            if (meta.get("review_status") != "rejected" and
                    meta.get("reference_mode") == REFERENCE_MODE and
                    meta.get("reference_sha256") == sig):
                found[path.stem] = {"description": str(meta["description"])[:240], "comment": str(meta.get("comment", ""))}
        except (OSError, KeyError, ValueError, TypeError):
            continue
    return found


def generate(comment, prompt, reason, *, reference_id="default", session=None, cache_dir=None,
             key_file=None, timeout=1800, sleep=time.sleep, clock=time.monotonic):
    """Create one MOSS image behind the protected foreground portrait.

    Returns the same trusted cache metadata contract as local_krea2.generate().
    """
    if not all(isinstance(x, str) and x.strip() for x in (comment, prompt, reason)):
        raise ValueError("comment, prompt and reason must be non-empty strings")
    if len(comment) > 600 or len(prompt) > 900 or len(reason) > 300:
        raise ValueError("tool arguments too long")
    directory = Path(cache_dir or CACHE_DIR)
    directory.mkdir(parents=True, exist_ok=True)
    signature = reference_signature(reference_id)
    image_id = "generated-" + hashlib.sha256(
        (REFERENCE_MODE + reference_id + signature + comment + chr(10) + prompt).encode()
    ).hexdigest()[:24]
    image = directory / (image_id + ".png")
    metadata_file = image.with_suffix(".json")
    if (image.is_file() and metadata_file.is_file() and not image.is_symlink()):
        try:
            meta = json.loads(metadata_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            meta = {}
        if (meta.get("review_status") != "rejected"
                and meta.get("reference_mode") == REFERENCE_MODE
                and meta.get("reference_sha256") == signature):
            _check_png(image.read_bytes())
            return {"image_id": image_id, "path": str(image), "source": "moss-generated-cache"}

    key = Path(key_file or KEY_FILE).read_text(encoding="utf-8").strip()
    if not key:
        raise RuntimeError("MOSS image authentication unavailable")
    client = session or requests.Session()
    if session is None:
        client.trust_env = False
    headers = {"X-API-Key": key}
    # The protected foreground is applied by the model prompt; no unapproved
    # identity reference bytes leave this machine.
    full_prompt = (
        prompt + ", anime illustration, soft cinematic lighting, no text, no watermark, "
        "no logo, no captions, single foreground character kept unchanged"
    )[:1500]
    response = client.post(
        BASE_URL + "/jobs", headers=headers,
        json={"prompt": full_prompt, "width": 1024, "height": 768, "steps": 4, "craft": False},
        timeout=20,
    )
    response.raise_for_status()
    job_id = response.json().get("id", "")
    if not re.fullmatch(r"[a-f0-9]{12}", job_id):
        raise RuntimeError("MOSS returned invalid job ID")
    started = clock()
    while clock() - started < timeout:
        status = client.get(BASE_URL + "/jobs/" + job_id, headers=headers, timeout=20).json().get("status")
        if status == "done":
            result = client.get(BASE_URL + "/jobs/" + job_id + "/image", headers=headers, timeout=60)
            result.raise_for_status()
            _atomic(image, _check_png(result.content))
            _atomic(metadata_file, json.dumps({
                "description": comment + " - " + prompt,
                "comment": comment, "reason": reason, "source": "moss-image",
                "created": time.time(), "reference_id": reference_id,
                "reference_sha256": signature, "reference_mode": REFERENCE_MODE,
            }, ensure_ascii=False).encode())
            return {"image_id": image_id, "path": str(image), "source": "moss-image"}
        if status in ("error", "failed", "cancelled"):
            raise RuntimeError("MOSS job failed")
        sleep(3)
    raise TimeoutError("MOSS job timed out")
