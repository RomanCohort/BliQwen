#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Real-media validation for the isolated daily video renderer."""
from __future__ import annotations

import json
import math
import os
import re
import subprocess
import tempfile


MOTION_MIN = 2.0
BLANK_STDDEV_MAX = 4.0


class RenderValidationError(RuntimeError):
    pass


def probe_duration(ffmpeg, path):
    proc = subprocess.run(
        [ffmpeg, "-hide_banner", "-i", path],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    text = (proc.stderr or "") + (proc.stdout or "")
    match = re.search(r"Duration:\s*(\d+):(\d+):([\d.]+)", text)
    if not match:
        raise RenderValidationError("could not read video duration")
    return (
        int(match.group(1)) * 3600
        + int(match.group(2)) * 60
        + float(match.group(3))
    )


def sample_times(duration, count=6):
    """Return interior, evenly spaced samples for the actual clip duration."""
    duration = float(duration)
    count = int(count)
    if not math.isfinite(duration) or duration <= 0:
        raise RenderValidationError("duration must be positive")
    if count < 2:
        raise RenderValidationError("at least two character samples are required")
    return [round(duration * (index + 1) / (count + 1), 3) for index in range(count)]


def validate_bounds(bounds, frame_width=1280, frame_height=720, min_side=24):
    if not isinstance(bounds, dict):
        raise RenderValidationError("render manifest has no character bounds")
    values = []
    for key in ("x", "y", "width", "height"):
        value = bounds.get(key)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise RenderValidationError("character bounds.%s is not numeric" % key)
        if not math.isfinite(float(value)):
            raise RenderValidationError("character bounds.%s is not finite" % key)
        values.append(float(value))
    x, y, width, height = values
    if width < min_side or height < min_side:
        raise RenderValidationError("character bounds are too small: %sx%s" % (width, height))
    if x < 0 or y < 0 or x + width > frame_width or y + height > frame_height:
        raise RenderValidationError("character bounds fall outside the video frame")
    return {
        "x": int(round(x)),
        "y": int(round(y)),
        "width": int(round(width)),
        "height": int(round(height)),
    }


def load_render_manifest(work_dir):
    path = os.path.join(work_dir, "preview-manifest.json")
    if not os.path.isfile(path):
        raise RenderValidationError("render preview manifest is missing: %s" % path)
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError) as error:
        raise RenderValidationError("cannot read render preview manifest: %s" % error)
    if data.get("status") != "rendered":
        raise RenderValidationError("render preview did not reach rendered status")
    engine = data.get("engine") or {}
    if engine.get("renderer") != "poses":
        raise RenderValidationError("renderer is not poses")
    if engine.get("continuous_lip_sync") is not False:
        raise RenderValidationError("poses renderer must report continuous_lip_sync=false")
    if not engine.get("engine") or not engine.get("asset_version"):
        raise RenderValidationError("render engine/version diagnostics are missing")
    bounds = validate_bounds(
        engine.get("bounds"),
        int(data.get("width") or 1280),
        int(data.get("height") or 720),
    )
    return data, bounds


def extraction_filter(bounds):
    return "crop=%d:%d:%d:%d,scale=160:-2,format=gray" % (
        bounds["width"],
        bounds["height"],
        bounds["x"],
        bounds["y"],
    )


def motion_check(
    video,
    bounds,
    work_dir,
    duration=None,
    ffmpeg="ffmpeg",
    sample_count=6,
    min_motion=MOTION_MIN,
    blank_stddev_max=BLANK_STDDEV_MAX,
):
    """Measure actual character pixels at duration-relative timestamps."""
    from PIL import Image, ImageChops, ImageStat

    if duration is None:
        duration = probe_duration(ffmpeg, video)
    times = sample_times(duration, sample_count)
    bounds = validate_bounds(bounds)
    frames = []
    with tempfile.TemporaryDirectory(prefix="motion-", dir=work_dir) as temp_dir:
        for index, timestamp in enumerate(times):
            output = os.path.join(temp_dir, "sample-%02d.png" % index)
            proc = subprocess.run(
                [
                    ffmpeg,
                    "-y",
                    "-v",
                    "error",
                    "-ss",
                    str(timestamp),
                    "-i",
                    video,
                    "-vf",
                    extraction_filter(bounds),
                    "-frames:v",
                    "1",
                    output,
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            if proc.returncode != 0 or not os.path.isfile(output):
                raise RenderValidationError(
                    "character sample extraction failed at %.3fs: %s"
                    % (timestamp, (proc.stderr or "")[:200])
                )
            frames.append(Image.open(output).convert("L"))

    stddevs = [round(ImageStat.Stat(frame).stddev[0], 3) for frame in frames]
    deltas = [
        round(ImageStat.Stat(ImageChops.difference(left, right)).mean[0], 3)
        for left, right in zip(frames, frames[1:])
    ]
    blank_indexes = [
        index for index, value in enumerate(stddevs) if value <= blank_stddev_max
    ]
    mean_delta = round(sum(deltas) / len(deltas), 3) if deltas else 0.0
    min_delta = round(min(deltas), 3) if deltas else 0.0
    not_blank = not blank_indexes
    moving = mean_delta >= min_motion and min_delta > 0
    return {
        "motion_ok": bool(not_blank and moving),
        "sample_times": times,
        "sample_count": len(times),
        "bounds": bounds,
        "stddevs": stddevs,
        "blank_frame_indexes": blank_indexes,
        "delta_mean": mean_delta,
        "delta_min": min_delta,
        "thresholds": {
            "motion_min": float(min_motion),
            "blank_stddev_max": float(blank_stddev_max),
            "status": "calibrated_stage2_real_preview",
        },
    }
