"""Image QC via Occamy vision. Returns strict JSON decisions for generated images."""
import base64
import json
import re

import daily_pipeline as daily

SYSTEM = (
    "You are a strict image QA inspector for a science news video. "
    "Reply with JSON only: {\"ok\": bool, \"reason\": \"one short sentence\"}. "
    "Set ok=false ONLY for obvious hard defects: missing main subject, severe deformity, "
    "garbled/wrong text or watermark, or a nearly empty/blank frame. "
    "Do NOT reject for style, color, taste, or fine detail. If acceptable, ok=true."
)


def check_image(png_bytes, label=""):
    b64 = base64.b64encode(png_bytes).decode("ascii")
    raw = daily.chat_occamy_vision(
        SYSTEM,
        "Inspect this generated %s image." % (label or "background"),
        b64,
        timeout=120,
        max_tokens=300,
    )
    try:
        data = json.loads(raw)
    except Exception:
        m = re.search(r"\{.*\}", raw, re.S)
        if not m:
            raise ValueError("image QC returned no JSON: %s" % raw[:120])
        data = json.loads(m.group(0))
    if not isinstance(data, dict) or not isinstance(data.get("ok"), bool):
        raise ValueError("image QC invalid verdict: %s" % raw[:120])
    # A verdict with ok=false but no reason is an unreliable response (e.g. the
    # vision gateway returning HTTP 400). Treat it as unavailable, not a defect.
    if not data["ok"] and not str(data.get("reason", "")).strip():
        raise ValueError("image QC empty reason: %s" % raw[:120])
    return data
