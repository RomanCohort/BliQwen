# -*- coding: utf-8 -*-
"""观影数据的平台无关契约。

watch_log.json / video_transcripts.json 是共用的，各平台写入时用同一个结构：

    watch_log 条目:
        platform    str   "bilibili" / "douyin" / ...（缺失视为 bilibili，兼容老数据）
        content_id  str   平台内唯一 ID（B 站 bvid、抖音 aweme_id ...）
        time        str   "YYYY-MM-DD HH:MM"
        title / up_name / review / ...
        desc        str   作者文案（抖音的 desc 是唯一现成文本，无字幕轨）
        hot_comments list[str]  热评原文（可选）

    transcripts: { "<platform>:<content_id>" 或 "<content_id>": {"text": ...} }
        新写入用带平台前缀的 key；读的时候带前缀/裸ID/裸bvid 三种都认。

两条并行通道，由 adapter 的 kind 决定：
    "learned"   有真实字幕原文 → 产出「今天刷X学到……」，铁律=不硬编
    "glimpse"   只有作者文案 + 热评（不下载视频、不做 ASR）→ 产出「今日见闻」
                知识量较小，独立成一条记忆，不冒充「学到」

加新平台 = 写一个 WatchAdapter 子类、注册到 ADAPTERS，消化层不用改。
"""
from __future__ import unicode_literals

DEFAULT_PLATFORM = "bilibili"

LEARNED = "learned"
GLIMPSE = "glimpse"


def normalize_entry(raw):
    """把一条 watch_log 记录补成统一字段；老数据没有 platform / content_id 时回落。"""
    e = dict(raw)
    platform = str(e.get("platform") or DEFAULT_PLATFORM)
    cid = str(e.get("content_id") or e.get("bvid") or e.get("aweme_id") or "").strip()
    e["platform"] = platform
    e["content_id"] = cid
    return e


def transcript_key(platform, content_id):
    return "%s:%s" % (platform, content_id)


class WatchAdapter(object):
    """一个平台怎么把自己写进共用数据里。"""

    name = DEFAULT_PLATFORM
    display_name = "B站"
    source_label = "B站视频"
    kind = LEARNED           # 该平台的材料走哪条通道
    creator_label = "UP"

    def platform_of(self, raw_entry):
        return str(raw_entry.get("platform") or self.name)

    def content_id_of(self, entry):
        return str(entry.get("content_id") or entry.get("bvid") or "")

    def decorate(self, entry, video=None):
        e = dict(entry)
        e.setdefault("platform", self.name)
        return e

    def transcript_key_for(self, entry):
        return transcript_key(self.platform_of(entry), self.content_id_of(entry))

    def lookup_transcript(self, transcripts, entry):
        """按 带前缀 → 裸 content_id → 裸 bvid 的顺序找字幕，兼容老存档。"""
        cid = self.content_id_of(entry)
        if not cid:
            return ""
        for key in (self.transcript_key_for(entry), cid, str(entry.get("bvid") or "")):
            if key and key in transcripts:
                return (transcripts[key] or {}).get("text", "") or ""
        return ""

    def material_lines(self, entries, transcripts, max_items=12, max_chars=10000):
        """默认（learned）通道：真实字幕优先，没有字幕就明确标注缺口。

        返回 (lines, used_count)。used 只数「有真实字幕」的条数。
        """
        lines = []
        used = 0
        total = 0
        for entry in entries[:max_items]:
            n = normalize_entry(entry)
            title = n.get("title", "")
            up = n.get("up_name", "")
            tr = self.lookup_transcript(transcripts, n)
            if tr:
                lines.append(("《%s》（%s：%s）字幕节选：" + chr(10) + "%s")
                             % (title, self.creator_label, up, tr[:1200]))
                used += 1
            else:
                remark = (n.get("review") or n.get("comment") or "")[:120]
                lines.append("《%s》（%s：%s）没有字幕，只有当时自己的评价：%s"
                             % (title, self.creator_label, up, remark))
            total = sum(len(x) for x in lines)
            if total > max_chars:
                break
        return lines, used


class BilibiliAdapter(WatchAdapter):
    name = "bilibili"
    display_name = "B站"
    source_label = "B站视频"
    kind = LEARNED
    creator_label = "UP"


class DouyinAdapter(WatchAdapter):
    """抖音：轻量「今日见闻」通道。

    不下载视频、不做 ASR —— 抖音接口没有字幕轨，只有作者写的 desc + 公开热评。
    材料里只放这两类原文，并在 prompt 层明确「这是文案和评论，不是视频内容」，
    避免把作者文案当成口播事实。
    """
    name = "douyin"
    display_name = "抖音"
    source_label = "抖音"
    kind = GLIMPSE
    creator_label = "作者"

    def content_id_of(self, entry):
        return str(entry.get("content_id") or entry.get("aweme_id") or "")

    def decorate(self, entry, video=None):
        e = dict(entry)
        e.setdefault("platform", self.name)
        if video and not e.get("content_id"):
            e["content_id"] = str(video.get("aweme_id") or "")
        return e

    def material_lines(self, entries, transcripts, max_items=12, max_chars=10000):
        """glimpse 通道：只用 desc + 热评原文，不查字幕（也没有字幕可查）。"""
        lines = []
        used = 0
        total = 0
        for entry in entries[:max_items]:
            n = normalize_entry(entry)
            title = str(n.get("title", "")).strip()
            up = str(n.get("up_name", "")).strip()
            desc = str(n.get("desc", "") or "").strip()
            hot = n.get("hot_comments") or []
            if not isinstance(hot, (list, tuple)):
                hot = []
            hot = [str(c).strip() for c in hot if str(c).strip()][:3]

            source = str(n.get("source") or "external")
            parts = []
            if source == "hot":
                # 热榜热词：不是视频、没有作者，别写成「作者文案」
                parts.append("热榜话题：" + desc[:400])
                try:
                    pos = int(n.get("position") or 0)
                    vc = int(n.get("video_count") or 0)
                except Exception:
                    pos, vc = 0, 0
                if pos or vc:
                    parts.append("榜位第%s位，关联视频%s个" % (pos or "-", vc or "若干"))
                lines.append("【%s】%s" % (self.display_name, "；".join(parts)))
            else:
                if desc:
                    parts.append("作者文案：" + desc[:400])
                if hot:
                    parts.append("热评：" + " / ".join(c[:100] for c in hot))
                lines.append("《%s》（%s：%s）%s"
                             % (title, self.creator_label, up, "；".join(parts)))
            used += 1
            total = sum(len(x) for x in lines)
            if total > max_chars:
                break
        return lines, used


ADAPTERS = {
    BilibiliAdapter.name: BilibiliAdapter(),
    DouyinAdapter.name: DouyinAdapter(),
}


def adapter_for(name):
    return ADAPTERS.get(str(name or DEFAULT_PLATFORM), ADAPTERS[DEFAULT_PLATFORM])


def group_by_channel(entries):
    """按「通道 + 平台」分组，保留原顺序。

    返回 [(kind, platform, [entry, ...]), ...]。
    """
    groups = {}
    order = []
    for raw in entries:
        e = normalize_entry(raw)
        a = adapter_for(e["platform"])
        key = (a.kind, e["platform"])
        if key not in groups:
            groups[key] = []
            order.append(key)
        groups[key].append(e)
    return [(k, p, groups[(k, p)]) for k, p in order]


def collect_channels(entries, transcripts, per_group=12, max_chars=10000):
    """按通道汇总材料。

    返回 {kind: {"lines": [...], "used": int, "platforms": [...]}}。
    B 站走 learned、抖音走 glimpse，两边各自独立，互不污染。
    """
    out = {}
    for kind, platform, group in group_by_channel(entries):
        a = adapter_for(platform)
        lines, used = a.material_lines(group, transcripts,
                                       max_items=per_group, max_chars=max_chars)
        bucket = out.setdefault(kind, {"lines": [], "used": 0, "platforms": []})
        bucket["lines"].extend(lines)
        bucket["used"] += used
        if platform not in bucket["platforms"]:
            bucket["platforms"].append(platform)
    return out


def source_label_for(platforms):
    """消化文案里显示来源，例如「刷B站」「刷B站+抖音」。"""
    if not platforms:
        return "刷视频"
    labels = []
    for p in platforms:
        a = adapter_for(p)
        if a.display_name not in labels:
            labels.append(a.display_name)
    if len(labels) == 1:
        return "刷" + labels[0]
    return "刷" + "+".join(labels)
