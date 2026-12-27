"""Local Krea2 job client. No cloud provider, model-selected URL or public key."""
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
REFERENCE_ROOT = Path(__file__).resolve().parent / 'assets' / 'comment_expressions'
REFERENCE_MODE = 'protected-foreground-v1'
REFERENCES = {'default', 'greeting', 'explaining', 'thinking', 'proud-wink', 'reading',
              'surprised', 'shy', 'closed-eye-smile', 'pouting', 'tea'}


def reference_signature(reference_id):
    if reference_id not in REFERENCES:
        raise ValueError('unknown approved reference')
    path = REFERENCE_ROOT / ('occamy-' + reference_id + '.png')
    if path.is_symlink() or path.resolve().parent != REFERENCE_ROOT.resolve():
        raise ValueError('unsafe reference path')
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _atomic(path, data):
    temp = path.with_name(path.name + "." + str(os.getpid()) + ".tmp")
    try:
        temp.write_bytes(data)
        os.replace(temp, path)
    finally:
        if temp.exists():
            temp.unlink()


def cached_catalog(cache_dir=None):
    directory = Path(cache_dir or CACHE_DIR)
    found = {}
    signatures = {}
    if not directory.is_dir():
        return found
    for path in sorted(directory.glob("generated-*.json"), key=lambda x: x.stat().st_mtime, reverse=True)[:20]:
        if not re.fullmatch(r"generated-[a-f0-9]{24}", path.stem):
            continue
        image = path.with_suffix(".png")
        if image.is_symlink() or not image.is_file():
            continue
        try:
            metadata = json.loads(path.read_text(encoding="utf-8"))
            if metadata.get("review_status") == "rejected":
                continue
            if metadata.get('reference_mode') != REFERENCE_MODE:
                continue
            ref = metadata.get('reference_id')
            if ref not in signatures:
                signatures[ref] = reference_signature(ref)
            if metadata.get('reference_sha256') != signatures[ref]:
                continue
            found[path.stem] = {"path": str(image), "description": str(metadata["description"])[:240],
                                "comment": str(metadata.get("comment", ""))}
        except (OSError, KeyError, ValueError, TypeError):
            continue
    return found


def _check_png(data):
    if not data.startswith(b"\x89PNG\r\n\x1a\n") or len(data) > 16 * 1024 * 1024:
        raise ValueError("invalid local image")
    return data


def generate(comment, prompt, reason, *, reference_id='default', session=None, cache_dir=None,
             key_file=None, timeout=1800, sleep=time.sleep, clock=time.monotonic):
    """Return trusted cache metadata; submit at most one local job per call."""
    if not all(isinstance(x, str) and x.strip() for x in (comment, prompt, reason)):
        raise ValueError("comment, prompt and reason are required")
    if len(comment) > 600 or len(prompt) > 900 or len(reason) > 300:
        raise ValueError("tool arguments too long")
    directory = Path(cache_dir or CACHE_DIR)
    directory.mkdir(parents=True, exist_ok=True)
    signature = reference_signature(reference_id)
    image_id = "generated-" + hashlib.sha256((REFERENCE_MODE + reference_id + signature + comment + "\n" + prompt).encode()).hexdigest()[:24]
    image = directory / (image_id + ".png")
    metadata_file = image.with_suffix(".json")
    if (image.is_file() and metadata_file.is_file() and not image.is_symlink()
            and json.loads(metadata_file.read_text(encoding="utf-8")).get("review_status") != "rejected"):
        _check_png(image.read_bytes())
        return {"image_id": image_id, "path": str(image), "source": "generated-cache"}

    key = Path(key_file or KEY_FILE).read_text(encoding="utf-8").strip()
    if not key:
        raise RuntimeError("local Krea2 authentication unavailable")
    client = session or requests.Session()
    if session is None:
        client.trust_env = False
    headers = {"X-API-Key": key}
    state_file = directory / (image_id + ".job")
    state = json.loads(state_file.read_text()) if state_file.is_file() else {}
    job_id = state.get("id", "")
    if not re.fullmatch(r"[a-f0-9]{12}", job_id):
        response = client.post(
            BASE_URL + "/reference/jobs", headers=headers,
            json={"prompt": prompt, 'reference_id': reference_id,
                  "width": 1024, "height": 768, "steps": 8},
            timeout=20,
        )
        response.raise_for_status()
        payload = response.json()
        if (payload.get('reference_mode') != REFERENCE_MODE or
                payload.get('reference_sha256') != signature):
            raise RuntimeError('local generation did not confirm the approved reference')
        job_id = payload.get("id", "")
        if not re.fullmatch(r"[a-f0-9]{12}", job_id):
            raise RuntimeError("local Krea2 returned invalid job ID")
        _atomic(state_file, json.dumps({"id": job_id}).encode())

    started = clock()
    while clock() - started < timeout:
        response = client.get(BASE_URL + "/jobs/" + job_id, headers=headers, timeout=20)
        if response.status_code == 404:
            state_file.unlink(missing_ok=True)
        response.raise_for_status()
        status = response.json().get("status")
        if status == "done":
            result = client.get(BASE_URL + "/jobs/" + job_id + "/image", headers=headers, timeout=30)
            result.raise_for_status()
            _atomic(image, _check_png(result.content))
            _atomic(metadata_file, json.dumps({
                "description": comment + " — " + prompt, "comment": comment,
                "reason": reason, "source": "local-krea2", "created": time.time(),
                'reference_id': reference_id, 'reference_sha256': signature,
                'reference_mode': REFERENCE_MODE,
            }, ensure_ascii=False).encode())
            state_file.unlink(missing_ok=True)
            return {"image_id": image_id, "path": str(image), "source": "local-krea2"}
        if status in ("error", "failed", "cancelled"):
            state_file.unlink(missing_ok=True)
            raise RuntimeError("local Krea2 job failed")
        sleep(3)
    raise TimeoutError("local Krea2 job timed out; job retained for resume")
