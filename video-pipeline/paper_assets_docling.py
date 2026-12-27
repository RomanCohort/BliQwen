#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Fetch and derive per-paper visual/text evidence for the daily video.

Docling-backed variant: figure detection uses Docling's layout model (ROCm)
instead of caption-regex crops. Download / hashing / caching / body text are
unchanged from the original module.

Usage in daily_pipeline.py:
    import paper_assets_docling as paper_assets
"""
import os
os.environ.setdefault('HF_ENDPOINT', 'https://hf-mirror.com')
os.environ.setdefault('HF_HUB_OFFLINE', '1')  # all Docling models are cached; never block on remote ref checks
import hashlib
import io
import json
import re
import time
import urllib.request

import pymupdf
from docling.datamodel.base_models import InputFormat
from docling.datamodel.pipeline_options import (PdfPipelineOptions,
                                                TableFormerMode,
                                                TableStructureOptions)
from docling.datamodel.accelerator_options import AcceleratorOptions
from docling.document_converter import DocumentConverter, PdfFormatOption
from docling_core.types.doc import PictureItem, TableItem
from krea_figures import add_cached_card, concept_figure, concept_prompt


MAX_PDF_BYTES = 40 * 1024 * 1024
MAX_BODY_CHARS = 28000

CAPTION_RE = re.compile(r"^\s*(?:Figure|Fig\.|Table)\s*\d+[A-Za-z]?\s*[:.]", re.I)


def _safe_id(value):
    return re.sub(r"[^A-Za-z0-9._-]+", "_", str(value or "").strip())[:80]


def _clean_text(value):
    return re.sub(r"\s+", " ", str(value or "")).strip()


def _title_fingerprint(value):
    """Collapse a title to a whitespace/punctuation-insensitive key.

    arXiv metadata carries the title on one line, while the PDF typesets it
    across two or more lines ("... Multi-Site Rare\nDisease Studies"). A raw
    substring check therefore fails on perfectly matching titles. Keep only
    alphanumerics, fold case, and join with single spaces so both forms meet.
    """
    text = re.sub(r"[:：]", " ", str(value or "")).lower()
    return " ".join(re.findall(r"[^\W_]+", text, flags=re.UNICODE))


def _caption(page_text):
    for line in page_text.splitlines():
        match = re.match(
            r"^\s*((?:Figure|Fig\.|Table)\s*\d+[A-Za-z]?\s*[:.].*)",
            line.strip(), re.I)
        if match and len(match.group(1)) > 18:
            return _clean_text(match.group(1))[:230]
    return ""


def paper_body(assets, root):
    """Read the verified PDF body text for writer/director prompts."""
    path = os.path.join(root, assets["body_path"])
    with io.open(path, encoding="utf-8") as f:
        return f.read()


def _page_captions(page):
    """Return [(caption-rect, caption-text)] for figure/table captions."""
    found = []
    for block in page.get_text("dict")["blocks"]:
        if block.get("type") != 0:
            continue
        text = "".join(span["text"] for line in block["lines"]
                       for span in line["spans"]).strip()
        if CAPTION_RE.match(text) and len(text) > 18:
            found.append((pymupdf.Rect(block["bbox"]), _clean_text(text)[:230]))
    width = page.rect.width
    found.sort(key=lambda item: (item[0].x0 > width / 2, item[0].y0))
    return found


def _graphic_rects(page):
    """Every vector drawing / placed image rect on the page."""
    rects = [drawing["rect"] for drawing in page.get_drawings()]
    for image in page.get_images(full=True):
        rects.extend(page.get_image_rects(image[0]))
    return [r for r in rects if r.width >= 1.5 and r.height >= 1.5]


def _caption_band_figures(page, index):
    """Crop vector figures by anchoring each caption to the graphics above it.

    Many papers draw plots as vector strokes, so ``get_images()`` finds nothing.
    For each caption we take the column band between the previous caption (or
    the top margin) and this caption, keep only the graphics inside that band,
    and clip to their union. Text is excluded by construction.
    """
    captions = _page_captions(page)
    if not captions:
        return []
    graphics = _graphic_rects(page)
    width, height = page.rect.width, page.rect.height
    previous = {}
    figures = []
    for cap_rect, cap_text in captions:
        left = cap_rect.x0 < width / 2
        x0, x1 = (10.0, width / 2) if left else (width / 2, width - 10.0)
        band = pymupdf.Rect(x0, previous.get(left, 30.0), x1, cap_rect.y0 - 2)
        previous[left] = cap_rect.y1
        if band.height < 20 or band.width < 100:
            continue
        inside = []
        for rect in graphics:
            clipped = rect & band
            if clipped.width > 0.5 and clipped.height > 0.5:
                inside.append(clipped)
        area = sum(r.width * r.height for r in inside)
        if len(inside) < 3 or area < 4000:
            continue
        union = pymupdf.Rect(
            min(r.x0 for r in inside), min(r.y0 for r in inside),
            max(r.x1 for r in inside), max(r.y1 for r in inside))
        pad = 4
        clip = pymupdf.Rect(max(band.x0, union.x0 - pad),
                            max(band.y0, union.y0 - pad),
                            min(band.x1, union.x1 + pad),
                            min(band.y1, union.y1 + pad))
        if clip.width < 100 or clip.height < 40:
            continue
        figures.append({"page": index + 1, "caption": cap_text,
                        "rect": clip, "vector": True})
    return figures


def _bitmap_figures(page, index):
    """Fallback: largest embedded raster image on a page that has a caption."""
    caption = _caption(page.get_text("text"))
    if not caption:
        return []
    for image in page.get_images(full=True):
        rects = page.get_image_rects(image[0])
        if not rects:
            continue
        rect = max(rects, key=lambda r: r.width * r.height)
        if rect.width < 180 or rect.height < 90:
            continue
        return [{"page": index + 1, "caption": caption,
                 "rect": rect, "vector": False}]
    return []


def _nearest_caption(pdf_path, page_no, rect):
    """Best-effort caption text near a picture, from PyMuPDF text blocks."""
    with pymupdf.open(pdf_path) as pdf:
        if not 1 <= page_no <= len(pdf):
            return ""
        page = pdf[page_no - 1]
        box = rect.to_top_left_origin(page.rect.height)
        picture = pymupdf.Rect(box.l, box.t, box.r, box.b)
        candidates = []
        for caption_box, caption in _page_captions(page):
            gap = min(abs(caption_box.y0 - picture.y1), abs(picture.y0 - caption_box.y1))
            horizontal_overlap = min(caption_box.x1, picture.x1) - max(caption_box.x0, picture.x0)
            if gap <= 100 and horizontal_overlap > 0:
                candidates.append((gap, caption[:230]))
        return min(candidates, default=(0, ""), key=lambda candidate: candidate[0])[1]



def load_cached_assets(paper, root, figdir):
    """Return previously extracted assets for this exact paper, or None.

    Every byte is re-verified before reuse: the cached PDF must hash to the
    directory's fingerprint, and each card must hash to its recorded digest.
    A mismatch returns None so the caller re-downloads instead of trusting
    stale or tampered files.
    """
    arxiv_id = _safe_id(paper.get("arxiv_id"))
    if not arxiv_id:
        return None
    candidates = []
    if os.path.isdir(figdir):
        for name in os.listdir(figdir):
            if name.startswith(arxiv_id + "-"):
                candidates.append(os.path.join(figdir, name))
    for asset_dir in sorted(candidates, key=os.path.getmtime, reverse=True):
        asset_id = os.path.basename(asset_dir)
        fingerprint = asset_id.split("-", 1)[1]
        pdf_path = os.path.join(asset_dir, "paper.pdf")
        body_path = os.path.join(asset_dir, "paper.txt")
        meta_path = os.path.join(asset_dir, "assets.json")
        if not (os.path.exists(pdf_path) and os.path.exists(body_path)
                and os.path.exists(meta_path)):
            continue
        with open(pdf_path, "rb") as f:
            raw = f.read()
        pdf_sha256 = hashlib.sha256(raw).hexdigest()
        if pdf_sha256[:16] != fingerprint:
            continue
        with io.open(meta_path, encoding="utf-8") as f:
            meta = json.load(f)
        cards = []
        ok = True
        for card in meta.get("cards") or []:
            card_path = os.path.join(asset_dir, os.path.basename(card["path"]))
            if not os.path.exists(card_path):
                ok = False
                break
            with open(card_path, "rb") as f:
                digest = hashlib.sha256(f.read()).hexdigest()
            if digest != card.get("sha256"):
                ok = False
                break
            cards.append(dict(card, bytes=os.path.getsize(card_path)))
        if not ok or len(cards) < 3:
            continue
        add_cached_card(paper, asset_dir, meta, cards)
        with io.open(body_path, encoding="utf-8") as f:
            body = f.read()
        return {
            "arxiv_id": paper.get("arxiv_id"),
            "pdf_url": str(paper.get("pdf_url") or ""),
            "pdf_sha256": pdf_sha256,
            "pdf_bytes": len(raw),
            "pages": meta.get("pages"),
            "body_chars": len(body),
            "body_path": os.path.relpath(body_path, root).replace("\\", "/"),
            "pdf_path": os.path.relpath(pdf_path, root).replace("\\", "/"),
            "cards": cards,
            "reused": True,
        }
    return None


def prepare_paper_assets(paper, root, figdir):
    """Download today's PDF and return evidence for text and three image cards.

    Cards are written below ``figdir/<arxiv_id>-<pdf-hash>/``. Their returned
    paths are relative to ``figdir`` for use in plan segment card fields.
    """
    if not isinstance(paper, dict):
        raise ValueError("paper must be a dict")
    arxiv_id = _safe_id(paper.get("arxiv_id"))
    if not arxiv_id:
        raise ValueError("paper has no arxiv_id")
    pdf_url = str(paper.get("pdf_url") or "").strip()
    if not pdf_url.startswith("https://arxiv.org/pdf/"):
        raise ValueError("paper has no trusted arxiv PDF URL")

    raw = b""
    # A retry may already have saved and verified this PDF before figure
    # extraction failed. Reuse that hash-addressed copy instead of downloading
    # it again on every retry.
    prefix = arxiv_id + "-"
    try:
        candidates = sorted(
            os.listdir(figdir),
            key=lambda name: os.path.getmtime(os.path.join(figdir, name)),
            reverse=True)
    except OSError:
        candidates = []
    for name in candidates:
        if not name.startswith(prefix):
            continue
        fingerprint = name[len(prefix):]
        if not re.fullmatch(r"[0-9a-f]{16}", fingerprint):
            continue
        cached_path = os.path.join(figdir, name, "paper.pdf")
        try:
            if not os.path.isfile(cached_path) or os.path.getsize(cached_path) > MAX_PDF_BYTES:
                continue
            with open(cached_path, "rb") as cached_file:
                candidate = cached_file.read(MAX_PDF_BYTES + 1)
        except OSError:
            continue
        if (len(candidate) <= MAX_PDF_BYTES and candidate[:5] == b"%PDF-"
                and hashlib.sha256(candidate).hexdigest()[:16] == fingerprint):
            raw = candidate
            print("PDF: reusing verified cached copy %s" % name, flush=True)
            break

    if not raw:
        request = urllib.request.Request(
            pdf_url, headers={"User-Agent": "cbd-daily/1.0"})
        last_error = None
        for attempt in range(1, 4):
            try:
                # urlopen's timeout applies to each socket operation. Keep a
                # wall-clock limit too, so a slow trickle cannot hang forever.
                deadline = time.monotonic() + 300
                chunks = []
                total = 0
                with urllib.request.urlopen(request, timeout=60) as response:
                    while True:
                        if time.monotonic() > deadline:
                            raise TimeoutError("PDF download exceeded 300 seconds")
                        chunk = response.read(1024 * 1024)
                        if not chunk:
                            break
                        chunks.append(chunk)
                        total += len(chunk)
                        if total > MAX_PDF_BYTES:
                            break
                raw = b"".join(chunks)
                if total > MAX_PDF_BYTES or raw[:5] != b"%PDF-":
                    raise RuntimeError("downloaded PDF is invalid (%d bytes)" % total)
                break
            except (OSError, TimeoutError) as exc:
                last_error = exc
                if attempt < 3:
                    print("PDF download attempt %d failed: %s" %
                          (attempt, type(last_error).__name__), flush=True)
                    time.sleep(5 * attempt)
        else:
            raise RuntimeError("PDF download failed after 3 attempts: %s: %s" %
                               (type(last_error).__name__, last_error))
    pdf_sha256 = hashlib.sha256(raw).hexdigest()
    fingerprint = pdf_sha256[:16]

    title = _clean_text(paper.get("title"))
    # Metadata title may carry a subtitle after ':', which the PDF page does
    # not repeat verbatim; match on the leading part only.
    title_key = _title_fingerprint(re.split(r"[:：]", title)[0])
    doc = pymupdf.open(stream=raw, filetype="pdf")
    pages = doc.page_count
    if pages < 2:
        doc.close()
        raise RuntimeError("PDF has too few pages: %d" % pages)
    first_page_key = _title_fingerprint(doc[0].get_text("text"))
    if title_key and title_key not in first_page_key:
        doc.close()
        raise RuntimeError(
            "PDF first page does not match daily paper title "
            "(expected %r)" % title_key[:80])

    body_parts = [page.get_text("text") for page in doc]
    body = re.sub(r"\n{3,}", "\n\n", "\n".join(body_parts)).strip()
    doc.close()
    if len(body) < 8000 or (title_key and title_key not in _title_fingerprint(body)):
        raise RuntimeError("PDF body text is too short or mismatched")

    # Persist verified PDF and body before Docling so all downstream steps
    # (including _nearest_caption) can read them from a stable path.
    asset_id = "%s-%s" % (arxiv_id, fingerprint)
    asset_dir = os.path.join(figdir, asset_id)
    os.makedirs(asset_dir, exist_ok=True)
    pdf_path = os.path.join(asset_dir, "paper.pdf")
    body_path = os.path.join(asset_dir, "paper.txt")
    with open(pdf_path, "wb") as f:
        f.write(raw)
    with io.open(body_path, "w", encoding="utf-8") as f:
        f.write(body[:MAX_BODY_CHARS])

    # Docling layout model on AMD ROCm (cuda device alias). Table structure
    # stays enabled in FAST mode — tables remain usable as visual evidence.
    print("Docling: extracting pictures (ROCm, table=FAST) ...", flush=True)
    options = PdfPipelineOptions()
    options.images_scale = 2.0
    options.generate_page_images = False
    options.generate_picture_images = True
    options.table_structure_options = TableStructureOptions(mode=TableFormerMode.FAST)
    options.accelerator_options = AcceleratorOptions(device="cuda", num_threads=4)
    converter = DocumentConverter(
        format_options={InputFormat.PDF: PdfFormatOption(pipeline_options=options)})
    result = converter.convert(pdf_path)
    doc = result.document
    figures = []
    # Figures AND tables are both usable visual evidence. TableFormer runs in
    # FAST mode so a table silhouette is always available as a card.
    for element, _level in doc.iterate_items():
        if not isinstance(element, (PictureItem, TableItem)):
            continue
        kind = "table" if isinstance(element, TableItem) else "figure"
        try:
            image = element.get_image(doc)
            if image is None:
                continue
            w, h = image.size
            if w < 180 or h < 90:
                continue
            provenance = next(iter(element.prov), None)
            page_no = provenance.page_no if provenance else 0
            caption = _clean_text(element.caption_text(doc))[:230]
            if not caption and provenance:
                caption = _nearest_caption(pdf_path, page_no, provenance.bbox)
            figures.append({"image": image, "page": page_no,
                            "caption": caption, "kind": kind, "vector": True})
        except Exception as exc:
            print("Docling %s skipped: %s" % (kind, exc), flush=True)
    figures.sort(key=lambda f: f["image"].size[0] * f["image"].size[1], reverse=True)
    prompt = concept_prompt(paper)
    try:
        concept_seed = int(hashlib.sha256(prompt.encode("utf-8")).hexdigest()[:8], 16) % (2 ** 31 - 1)
        figures.append({"image": concept_figure(prompt, concept_seed),
                        "page": 0, "caption": prompt[:200],
                        "vector": False, "krea": True})
        print("Docling: Krea2 concept card added", flush=True)
    except Exception as exc:
        print("Docling: Krea2 concept failed: %s" % type(exc).__name__, flush=True)
    if len(figures) < 3:
        print("Docling: only %d cards; falling back to page renders" % len(figures),
              flush=True)
    if len(figures) < 3:
        print("Docling: Krea2 unavailable; falling back to page renders", flush=True)
        render_doc = pymupdf.open(pdf_path)
        n_pages = render_doc.page_count
        for idx in range(n_pages):
            if len(figures) >= 3:
                break
            page = render_doc[idx]
            pix = page.get_pixmap(matrix=pymupdf.Matrix(1.5, 1.5), alpha=False)
            from PIL import Image
            img = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
            figures.append({"image": img, "page": idx + 1,
                            "caption": "Page render (figure count insufficient)",
                            "vector": False, "page_render": True})
        render_doc.close()
    if len(figures) < 3:
        raise RuntimeError("cannot build 3 figure cards (paper has %d pages)" % pages)

    originals = [figure for figure in figures if not figure.get("krea")]
    concepts = [figure for figure in figures if figure.get("krea")]
    selected = originals[:6] + concepts[:1]
    cards = []
    for index, figure in enumerate(selected, 1):
        name = "fig%d.png" % index
        path = os.path.join(asset_dir, name)
        figure["image"].save(path, "PNG")
        with open(path, "rb") as f:
            card_sha256 = hashlib.sha256(f.read()).hexdigest()
        if os.path.getsize(path) < 6000:
            raise RuntimeError("generated figure card is too small: %s" % name)
        source = ("krea2" if figure.get("krea") else
                  "page-render" if figure.get("page_render") else
                  "docling-" + figure.get("kind", "figure"))
        cards.append({
            "path": "%s/%s" % (asset_id, name),
            "page": figure["page"],
            "caption": figure["caption"],
            "sha256": card_sha256,
            "bytes": os.path.getsize(path),
            "source": source,
            "prompt_version": 2 if figure.get("krea") else None,
        })

    assets = {
        "arxiv_id": paper.get("arxiv_id"),
        "pdf_url": pdf_url,
        "pdf_sha256": pdf_sha256,
        "pdf_bytes": len(raw),
        "pages": pages,
        "body_chars": len(body),
        "body_path": os.path.relpath(body_path, root).replace("\\", "/"),
        "pdf_path": os.path.relpath(pdf_path, root).replace("\\", "/"),
        "cards": cards,
    }
    # Written last so a half-finished extraction never looks reusable.
    with io.open(os.path.join(asset_dir, "assets.json"), "w",
                 encoding="utf-8") as f:
        f.write(json.dumps({"pages": pages, "cards": cards,
                            "pdf_sha256": pdf_sha256}, ensure_ascii=False,
                           indent=2))
    return assets
