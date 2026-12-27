import json
import hashlib
import re
import traceback
from pathlib import Path
from datetime import date, datetime

ROOT = Path(r"C:\qwen-api\daily-video")
PREV = {
    "paper": "2504.17878",
    "pdf_sha": "1E5888F2F79D889BDF787D2F1250972628EC972D2937C33E46827D22B2F10523",
    "card_shas": [
        "B3A515750C6278E5D37144251BBF532C2ED9F7EB9A3779C0B7247406340CE828",
        "0E66C6272CF688D5DD842934FF4D8F076459D40F83B3843157E0B2BE5DC5C823",
        "6D3DAC80B039D4001034C347177E790998979BD612FED4EF87ABD3F12BD0202E",
    ],
}


def read_json(p):
    return json.loads(Path(p).read_text(encoding="utf-8-sig"))


def sha(p):
    return hashlib.sha256(Path(p).read_bytes()).hexdigest().upper()


def resolve(rel):
    if not rel:
        return None
    p = ROOT / "out" / rel
    if p.exists():
        return p
    p2 = ROOT / "out" / "figs" / rel
    return p2 if p2.exists() else p


def mtime(p):
    return datetime.fromtimestamp(p.stat().st_mtime).isoformat()


def main():
    today = date.today().isoformat()
    res = {"today": today}

    log = ROOT / "logs" / (today + ".log")
    res["log_exists"] = log.exists()
    if log.exists():
        text = log.read_text(encoding="utf-8-sig", errors="replace")
        res["log_bytes"] = len(text.encode("utf-8"))
        res["log_mtime"] = mtime(log)
        res["log_tail"] = text.splitlines()[-35:]
        res["log_video_ids"] = re.findall(r"WECHAT_VIDEO_SENT\s+(\S+)", text)
        res["log_path_ids"] = re.findall(r"WECHAT_PATH_SENT\s+(\S+)", text)
        res["log_has_patched_sender"] = "send full-quality video and local path to WeChat" in text
        res["log_has_bili_upload"] = any(
            k in text for k in ["bili_upload.py", "SUBMIT_OK", "DONE bvid="])

    for label, name in [("lock", "sent_" + today + ".json"),
                        ("published_lock", "published_" + today + ".json")]:
        p = ROOT / "state" / name
        res[label + "_exists"] = p.exists()
        if label == "lock" and p.exists():
            res["lock"] = read_json(p)

    choices = ROOT / "state" / ("choices_" + today + ".txt")
    res["choices_exists"] = choices.exists()
    choice_text = ""
    if choices.exists():
        choice_text = choices.read_text(encoding="utf-8-sig")
        res["choices_bytes"] = len(choice_text.encode("utf-8"))
        res["choices_sha"] = hashlib.sha256(choice_text.encode("utf-8")).hexdigest().upper()
        res["choices_fields"] = {
            k: (k in choice_text)
            for k in ["论文编号：", "论文题目：", "中文简介：", "视频题名：", "视频路径："]
        }
        res["choices_text"] = choice_text

    manifest = ROOT / "out" / "manifest.json"
    res["manifest_exists"] = manifest.exists()
    m = {}
    vp = None
    if manifest.exists():
        res["manifest_mtime"] = mtime(manifest)
        m = read_json(manifest)
        res["manifest"] = {
            k: m.get(k)
            for k in ["date", "paper", "title", "video", "run_dir", "duration",
                      "resolution", "published"]
        }
        res["director"] = m.get("director")
        res["checks"] = m.get("checks")
        pa = m.get("paper_assets") or {}
        res["paper_assets"] = pa
        cards = pa.get("cards") or []
        res["cards_count"] = len(cards)
        card_checks = []
        for c in cards:
            p = resolve(c.get("path"))
            item = {
                "declared_path": c.get("path"),
                "page": c.get("page"),
                "declared_sha": str(c.get("sha256", "")).upper(),
                "exists": bool(p and p.exists()),
            }
            if p and p.exists():
                actual = sha(p)
                item.update({
                    "resolved_path": str(p),
                    "bytes": p.stat().st_size,
                    "actual_sha": actual,
                    "sha_matches": actual == str(c.get("sha256", "")).upper(),
                    "mtime": mtime(p),
                })
            card_checks.append(item)
        res["card_checks"] = card_checks

        pdfp = resolve(pa.get("pdf_path"))
        pdf_check = {"declared_path": pa.get("pdf_path"),
                     "exists": bool(pdfp and pdfp.exists())}
        if pdfp and pdfp.exists():
            actual = sha(pdfp)
            declared = str(pa.get("pdf_sha256", "")).upper()
            pdf_check.update({
                "resolved_path": str(pdfp),
                "bytes": pdfp.stat().st_size,
                "actual_sha": actual,
                "declared_sha": declared,
                "sha_matches": actual == declared,
                "mtime": mtime(pdfp),
            })
        res["pdf_check"] = pdf_check

        vp = ROOT / "out" / m["video"] if m.get("video") else None
        vf = {"path": str(vp) if vp else None, "exists": bool(vp and vp.exists())}
        if vp and vp.exists():
            vf.update({"bytes": vp.stat().st_size, "sha": sha(vp),
                       "mtime": mtime(vp)})
        res["video_file"] = vf

        checks = m.get("checks") or {}
        director = m.get("director") or {}
        res["acceptance"] = {
            "director_pass": director.get("pass") is True,
            "director_unavailable_absent": not director.get("director_unavailable"),
            "subtitle_eq_voice": checks.get("subtitle_eq_voice") is True,
            "motion_ok": checks.get("motion_ok") is True,
            "resolution_1280x720": m.get("resolution") == "1280x720",
            "published_false": m.get("published") is False,
            "manifest_date_today": m.get("date") == today,
            "cards_count_3": len(cards) == 3,
            "cards_sha_all_match": all(x.get("sha_matches") for x in card_checks),
            "pdf_sha_matches": pdf_check.get("sha_matches", False),
            "paper_assets_id_matches_manifest": pa.get("arxiv_id") == m.get("paper"),
            "no_previous_pdf_reuse": str(pa.get("pdf_sha256", "")).upper() != PREV["pdf_sha"],
            "no_previous_card_reuse": all(
                str(c.get("sha256", "")).upper() not in PREV["card_shas"]
                for c in cards),
            "no_previous_paper_reuse": pa.get("arxiv_id") != PREV["paper"],
        }

    paper = ROOT / "paper.json"
    res["paper_exists"] = paper.exists()
    if paper.exists():
        res["paper_mtime"] = mtime(paper)
        d = read_json(paper)
        items = [x for x in d.get("items", []) if x.get("date") == today]
        res["paper_item_count"] = len(items)
        res["paper_updated"] = d.get("updated")
        if items:
            x = items[0]
            res["paper_item"] = {
                k: x.get(k)
                for k in ["date", "arxiv_id", "title", "authors", "categories",
                          "abs_url", "pdf_url"]
            }
            res["paper_summary_zh"] = x.get("summary_zh")
            res["paper_id_matches_manifest"] = x.get("arxiv_id") == m.get("paper")
            res["paper_id_in_choices"] = x.get("arxiv_id", "") in choice_text
            res["video_path_in_choices"] = bool(vp and str(vp) in choice_text)
            res["title_in_choices"] = bool(m.get("title") and m.get("title") in choice_text)

    lv = (res.get("lock") or {}).get("video_message_id")
    lp = (res.get("lock") or {}).get("path_message_id")
    fields = res.get("choices_fields") or {}
    res["delivery"] = {
        "lock_video_id": lv,
        "lock_path_id": lp,
        "log_video_ids": res.get("log_video_ids", []),
        "log_path_ids": res.get("log_path_ids", []),
        "ids_present": bool(lv and lp),
        "ids_in_log": bool(
            lv and lp and lv in res.get("log_video_ids", [])
            and lp in res.get("log_path_ids", [])),
        "choices_fields_all": bool(fields) and all(fields.values()),
    }
    for label, name in [("run_daily", "run_daily.py"),
                        ("send_wechat_video", "send_wechat_video.mjs")]:
        p = ROOT / name
        res[label + "_sha"] = sha(p) if p.exists() else None
        res[label + "_mtime"] = mtime(p) if p.exists() else None
    print(json.dumps(res, ensure_ascii=True, indent=2))


try:
    main()
except Exception as e:
    print(json.dumps({"fatal": repr(e),
                      "traceback": traceback.format_exc()[-3000:]},
                     ensure_ascii=True, indent=2))
