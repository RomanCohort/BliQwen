#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Fetch and derive per-paper visual/text evidence for the daily video.

All artifacts are namespaced by arXiv id and PDF hash. Any download, match, or
figure-extraction failure is fatal; stale assets are never reused.
"""
import hashlib
import io
import json
import os
import re
import time
import urllib.request

import pymupdf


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
        if len(inside) < 1 or area < 4000:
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


# A visual card does not have to be a paper figure. Reviews and perspectives
# often carry only one or two captioned figures, so when the raster and vector
# paths cannot reach the required three cards we fill the gap with a short
# verbatim passage from the PDF body, rendered as a text card. The quote is
# drawn from the same text that backs the narration, so it stays evidence.
TEXT_CARD_LABEL = "正文摘录（文字卡）"
TEXT_CARD_QUOTE_MIN = 55
TEXT_CARD_QUOTE_MAX = 210
TEXT_CARD_BLACKLIST = re.compile(
    r"arxiv:|e-mail|university|institute|department|author|copyright|doi|"
    r"http|©|ref\.?\s*\d|\[\d+\]", re.I)
# Reject title/author lines and broken cross-references ("(Fig." / "Ref.").
TEXT_CARD_SKIP = re.compile(
    r"(?:^|[\s(])(?:Fig\.?|Ref\.?|Sec\.?|Eq\.?|Table)\s*\d|"
    # Author lines and reference entries: short capitalized name followed by
    # initials, commas, or an arabic reference number.
    r"^\d+\s+[\w-]+(?:\s+[\w-]+){0,3}\s*,|"
    r"^\d+\s+[A-Z][\w-]+\s*[a-z]{0,3}\s*(?:,\d+)*\s*,|"
    r"[A-Z][A-Za-z]+,[a-z],\d+|"
    r":\s*$|^[\w\s]+\||roadmap to|predicting emergent phenomena$|"
    r"\(\d+\)|^(?:\d+\)|[A-Z]\))\s", re.I)
TEXT_CARD_SECTION = re.compile(
    r"^(?:\d+\.?\s|[A-Z]\.\s|abstract|introduction|discussion)", re.I)


def _text_card_quote_from_doc(doc, skip_pages):
    """Pick a short, self-contained passage from an open PyMuPDF document."""
    for page_index, page in enumerate(doc, 1):
        if page_index in skip_pages:
            continue
        for block in page.get_text("dict")["blocks"]:
            if block.get("type") != 0:
                continue
            # Join lines with spaces: PyMuPDF splits words at line breaks in
            # these two-column PDFs, so concatenating spans loses boundaries.
            text = _clean_text(" ".join(
                "".join(span["text"] for span in line["spans"])
                for line in block["lines"]))
            if TEXT_CARD_BLACKLIST.search(text):
                continue
            if TEXT_CARD_SKIP.search(text):
                continue
            if TEXT_CARD_SECTION.match(text):
                # Strip the heading/number prefix, keep the statements.
                text = TEXT_CARD_SECTION.sub("", text).strip()
            for sentence in re.split(r"(?<=[.!?])\s+", text):
                sentence = sentence.strip()
                if not (TEXT_CARD_QUOTE_MIN <= len(sentence) <= TEXT_CARD_QUOTE_MAX):
                    continue
                if TEXT_CARD_BLACKLIST.search(sentence):
                    continue
                if TEXT_CARD_SKIP.search(sentence):
                    continue
                if sentence.count("  ") or sentence.count("(("):
                    continue
                return {"page": page_index, "caption": TEXT_CARD_LABEL,
                        "text": sentence, "textcard": True}
    return None


def _render_text_card(path, quote):
    """Render a quote onto a clean PNG card matching the figure card size."""
    from PIL import Image, ImageDraw, ImageFont

    width, height = 1200, 620
    background = (247, 249, 251)
    image = Image.new("RGB", (width, height), background)
    draw = ImageDraw.Draw(image)
    draw.rectangle((0, 0, width - 1, height - 1), outline=(131, 153, 172), width=2)
    draw.rectangle((36, 36, 42, 120), fill=(92, 200, 232))
    font_path = None
    for candidate in (r"C:\Windows\Fonts\segoeui.ttf",
                      r"C:\Windows\Fonts\arial.ttf"):
        if os.path.exists(candidate):
            font_path = candidate
            break
    title_font = ImageFont.truetype(font_path, 30) if font_path else ImageFont.load_default()
    body_font = ImageFont.truetype(font_path, 34) if font_path else ImageFont.load_default()
    meta_font = ImageFont.truetype(font_path, 22) if font_path else ImageFont.load_default()
    draw.text((70, 42), "PAPER EXCERPT / 原文摘录", fill=(20, 40, 60), font=title_font)
    words, lines, current = quote.split(), [], ""
    for word in words:
        trial = (current + " " + word).strip()
        if draw.textlength(trial, font=body_font) > width - 150 and current:
            lines.append(current)
            current = word
        else:
            current = trial
    if current:
        lines.append(current)
    if len(lines) > 8:
        lines = lines[:8]
        lines[-1] = lines[-1][:-3].rstrip() + "..."
    top = 160 + max(0, (8 - len(lines)) * 20)
    for line in lines:
        draw.text((70, top), line, fill=(18, 28, 40), font=body_font)
        top += 48
    draw.text((70, height - 60), "Verbatim from the PDF body — not a figure",
              fill=(90, 108, 126), font=meta_font)
    image.save(path)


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

    request = urllib.request.Request(
        pdf_url, headers={"User-Agent": "cbd-daily/1.0"})
    last_error = None
    raw = b""
    for attempt in range(1, 4):
        try:
            with urllib.request.urlopen(request, timeout=120) as response:
                raw = response.read(MAX_PDF_BYTES + 1)
            if len(raw) > MAX_PDF_BYTES or raw[:5] != b"%PDF-":
                raise RuntimeError("downloaded PDF is invalid (%d bytes)" % len(raw))
            break
        except (OSError, TimeoutError) as exc:
            last_error = exc
            if attempt < 3:
                print("PDF download attempt %d failed: %s" %
                      (attempt, type(exc).__name__), flush=True)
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

    body_parts, bitmap_figs, vector_figs = [], [], []
    for index, page in enumerate(doc):
        text = page.get_text("text")
        body_parts.append(text)
        bitmap_figs.extend(_bitmap_figures(page, index))
        vector_figs.extend(_caption_band_figures(page, index))
    body = re.sub(r"\n{3,}", "\n\n", "\n".join(body_parts)).strip()
    if len(body) < 8000 or (title_key and title_key not in _title_fingerprint(body)):
        doc.close()
        raise RuntimeError("PDF body text is too short or mismatched")

    # Prefer embedded bitmaps; fall back to caption-anchored vector crops, then
    # to a verbatim text card from the body when the paper has too few figures.
    figures = bitmap_figs if len(bitmap_figs) >= 3 else vector_figs
    if len(figures) < 3:
        print("Only %d usable figures; adding body text card(s)" % len(figures),
              flush=True)
        used_pages = {f["page"] for f in figures}
        while len(figures) < 3:
            quote = _text_card_quote_from_doc(doc, used_pages)
            if not quote:
                doc.close()
                raise RuntimeError(
                    "PDF has only %d usable figures and no quotable body text "
                    "for a text card (need 3)" % len(figures))
            figures.append(quote)
            used_pages.add(quote["page"])
    doc.close()

    asset_id = "%s-%s" % (arxiv_id, fingerprint)
    asset_dir = os.path.join(figdir, asset_id)
    os.makedirs(asset_dir, exist_ok=True)
    pdf_path = os.path.join(asset_dir, "paper.pdf")
    body_path = os.path.join(asset_dir, "paper.txt")
    with open(pdf_path, "wb") as f:
        f.write(raw)
    with io.open(body_path, "w", encoding="utf-8") as f:
        f.write(body[:MAX_BODY_CHARS])

    doc = pymupdf.open(pdf_path)
    cards = []
    for index, figure in enumerate(figures[:3], 1):
        name = "fig%d.png" % index
        path = os.path.join(asset_dir, name)
        if figure.get("textcard"):
            _render_text_card(path, figure["text"])
        else:
            page = doc[figure["page"] - 1]
            pix = page.get_pixmap(matrix=pymupdf.Matrix(2, 2),
                                  clip=figure["rect"], alpha=False)
            pix.save(path)
        with open(path, "rb") as f:
            card_sha256 = hashlib.sha256(f.read()).hexdigest()
        min_bytes = 6000 if figure.get("vector") else 10000
        if os.path.getsize(path) < min_bytes:
            raise RuntimeError("generated figure card is too small: %s" % name)
        cards.append({
            "path": "%s/%s" % (asset_id, name),
            "page": figure["page"],
            "caption": figure["caption"],
            "sha256": card_sha256,
            "bytes": os.path.getsize(path),
            "source": "textcard" if figure.get("textcard") else (
                "vector" if figure.get("vector") else "bitmap"),
        })
    doc.close()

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
