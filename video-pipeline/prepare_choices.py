import json
from pathlib import Path

root = Path(r"C:\qwen-api\daily-video")
text = (root / "logs" / "2026-11-17.log").read_text(encoding="utf-8")
print("LOG_HAS_VIDEO_ID=" + str("WECHAT_VIDEO_SENT weixin-mcp:1794911911683-a2d4ceec" in text))
print("LOG_HAS_PATH_ID=" + str("WECHAT_PATH_SENT weixin-mcp:1794911912310-b876e124" in text))
print("LOG_TAIL=" + "\n".join(text.splitlines()[-12:]))
items = json.loads((root / "paper.json").read_text(encoding="utf-8"))["items"]
x = [i for i in items if i.get("date") == "2026-11-17"][0]
m = json.loads((root / "out" / "manifest.json").read_text(encoding="utf-8"))
video = str(root / "out" / m["video"])
choice = "\n".join([
    "论文编号：" + x["arxiv_id"],
    "论文题目：" + x["title"],
    "中文简介：" + x.get("summary_zh", ""),
    "视频题名：" + m["title"],
    "视频路径：" + video,
])
p = root / "state" / "choices_2026-11-17.txt"
p.write_text(choice, encoding="utf-8", newline="\n")
print("CHOICES_FILE=" + str(p))
print("CHOICES_BYTES=" + str(p.stat().st_size))
