"""Local Krea2 concept illustrations and verified cache augmentation."""
import hashlib
import io
import json
import os
import re
import time
import urllib.parse
import urllib.request


COMFY_URL = "http://127.0.0.1:8188"
TIMEOUT_SECONDS = 900  # sd.cpp ROCm generation is slower than ComfyUI
IMAGE_SIZE = 1024
PROMPT_VERSION = 3


def _safe_id(value):
    return re.sub(r"[^A-Za-z0-9._-]+", "_", str(value or "").strip())[:80]


def _comfy(path, payload=None, timeout=30):
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if payload is not None else {}
    request = urllib.request.Request(COMFY_URL + path, data=data, headers=headers)
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


def concept_prompt(paper):
    terms = re.findall(
        r"[A-Za-z][A-Za-z0-9-]{3,}",
        str(paper.get("title", "")) + " " + str(paper.get("summary_en", "")),
    )
    keep = []
    for word in terms:
        low = word.lower()
        if low not in keep and low not in (
            "this", "that", "with", "from", "model", "models",
        ):
            keep.append(low)
        if len(keep) == 12:
            break
    return (
        "refined abstract scientific cover illustration inspired by concepts %s from arXiv:%s. "
        "A single continuous biomolecular interaction scene with translucent blue molecular "
        "ribbons, small amber energy highlights and soft depth. Editorial science-art style, "
        "clean white background, no diagram panels, no flow chart, no labels, no typography, "
        "no words, no letters, no captions"
        % (", ".join(keep), _safe_id(paper.get("arxiv_id")))
    )


MOSS_AESTHETIC_PREFIX = ("masterpiece, best quality, very aesthetic, official art, "
                         "highly detailed, beautiful lighting, soft colors, cinematic composition, ")
MOSS_SAFE_SUFFIX = ", safe, no text, no watermark, no logo, no exposed body"


def concept_figure(prompt, seed):
    _crafted_ok = False
    try:
        import skill_prompt as _skill
        _crafted = _skill.craft(prompt)
        if _crafted:
            prompt = _crafted
            _crafted_ok = True
    except Exception:
        pass
    if not _crafted_ok and not prompt.lower().startswith("masterpiece"):
        prompt = MOSS_AESTHETIC_PREFIX + prompt + MOSS_SAFE_SUFFIX
    box = {"x": 0, "y": 0, "width": IMAGE_SIZE, "height": IMAGE_SIZE,
           "metadata": {"desc": prompt[:600]}}
    workflow = {
        "1": {"class_type": "UNETLoader", "inputs": {"unet_name": "moss_image_base_bf16.safetensors", "weight_dtype": "default"}},
        "1a": {"class_type": "CLIPLoader", "inputs": {"clip_name": "qwen3.5_9b_bf16.safetensors", "type": "moss_image", "device": "default"}},
        "1b": {"class_type": "VAELoader", "inputs": {"vae_name": "flux2-vae.safetensors"}},
        "4": {"class_type": "CLIPTextEncode", "inputs": {"clip": ["1a", 0], "text": prompt}},
        "5": {"class_type": "CLIPTextEncode", "inputs": {"clip": ["1a", 0], "text": 'worst quality, bad anatomy, watermark, jpeg artifact'}},
        "6": {"class_type": "EmptyFlux2LatentImage", "inputs": {"width": IMAGE_SIZE, "height": IMAGE_SIZE, "batch_size": 1}},
        "L0": {"class_type": "LoraLoaderModelOnly", "inputs": {"model": ["1", 0], "lora_name": 'moss_context_detaile_tweaker_20261018_rank2.safetensors', "strength_model": 0.60}},
        "L1": {"class_type": "LoraLoaderModelOnly", "inputs": {"model": ["L0", 0], "lora_name": 'moss_anima_pure_text_slider_rank16.safetensors', "strength_model": 0.40}},
        "L2": {"class_type": "LoraLoaderModelOnly", "inputs": {"model": ["L1", 0], "lora_name": 'Moss-画风-nai(其五).safetensors', "strength_model": 0.20}},
        "L3": {"class_type": "LoraLoaderModelOnly", "inputs": {"model": ["L2", 0], "lora_name": 'Moss-nai5-其三.safetensors', "strength_model": 0.20}},
        "L4": {"class_type": "LoraLoaderModelOnly", "inputs": {"model": ["L3", 0], "lora_name": 'Lzzyv1.2_c1-st10000_fixed.safetensors', "strength_model": 0.90}},
        "7": {"class_type": "KSamplerAdvanced", "inputs": {
            "add_noise": "enable", "noise_seed": seed, "steps": 5, "cfg": 3.0,
            "sampler_name": "euler", "scheduler": "simple",
            "start_at_step": 0, "end_at_step": 10000, "return_with_leftover_noise": "disable",
            "model": ["L4", 0], "positive": ["4", 0], "negative": ["5", 0], "latent_image": ["6", 0]}},
        "8": {"class_type": "VAEDecode", "inputs": {"samples": ["7", 0], "vae": ["1b", 0]}},
        "9": {"class_type": "SaveImage", "inputs": {"images": ["8", 0], "filename_prefix": 'daily_fig'}},
    }

    result = _comfy(
        "/prompt",
        {"prompt": workflow, "client_id": "daily-fig-%d" % seed},
        timeout=30,
    )
    prompt_id = result.get("prompt_id")
    if not prompt_id:
        raise RuntimeError("Krea2 returned no prompt_id")
    started = time.time()
    images = None
    while time.time() - started < TIMEOUT_SECONDS:
        time.sleep(3)
        history = _comfy("/history/" + prompt_id, timeout=30).get(prompt_id)
        if not history:
            continue
        status = history.get("status", {})
        if status.get("status_str") == "error":
            raise RuntimeError("Krea2 generation failed")
        images = [
            image
            for output in (history.get("outputs") or {}).values()
            for image in (output.get("images") or [])
        ]
        if images and status.get("completed"):
            break
        images = None
    if not images:
        raise TimeoutError("Krea2 generation timed out")
    query = urllib.parse.urlencode({
        "filename": images[0].get("filename"),
        "subfolder": images[0].get("subfolder", ""),
        "type": images[0].get("type", "output"),
    })
    with urllib.request.urlopen(COMFY_URL + "/view?" + query, timeout=60) as response:
        png = response.read()
    if len(png) < 20000 or png[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError("Krea2 returned an invalid PNG")
    from PIL import Image
    image = Image.open(io.BytesIO(png)).convert("RGB")
    try:
        import image_qc
        verdict = image_qc.check_image(png, "concept illustration")
        if not verdict.get("ok"):
            raise RuntimeError("concept illustration rejected by visual QC: %s" % verdict.get("reason", "")[:160])
    except ImportError:
        pass
    return image


def add_cached_card(paper, asset_dir, meta, cards):
    """Add one labelled concept illustration to an already verified cache."""
    current = next((card for card in cards if card.get("source") == "krea2"), None)
    if current and current.get("prompt_version") == PROMPT_VERSION:
        return
    prompt = concept_prompt(paper)
    seed = int(hashlib.sha256(prompt.encode("utf-8")).hexdigest()[:8], 16) % (2 ** 31 - 1)
    try:
        image = concept_figure(prompt, seed)
        path = os.path.join(asset_dir, "concept.png")
        image.save(path, "PNG")
        with open(path, "rb") as handle:
            digest = hashlib.sha256(handle.read()).hexdigest()
        card = {
            "path": "%s/concept.png" % os.path.basename(asset_dir),
            "page": 0,
            "caption": prompt[:200],
            "sha256": digest,
            "bytes": os.path.getsize(path),
            "source": "krea2",
            "prompt_version": PROMPT_VERSION,
        }
        cards[:] = [item for item in cards if item.get("source") != "krea2"]
        cards.append(card)
        meta["cards"] = [dict(item) for item in cards]
        temp = os.path.join(asset_dir, "assets.json.%d.tmp" % os.getpid())
        with io.open(temp, "w", encoding="utf-8") as handle:
            handle.write(json.dumps(meta, ensure_ascii=False, indent=2))
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, os.path.join(asset_dir, "assets.json"))
        print("Docling: added Krea2 concept card to cache", flush=True)
    except Exception as exc:
        print("Docling: cached Krea2 concept failed: %s" % type(exc).__name__, flush=True)
