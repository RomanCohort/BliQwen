# -*- coding: utf-8 -*-
"""视频侧标签一致性检查表 — 2026-12-15 日报建议（template / high）

发布 B站视频前，核对「视频主题」与「实际挂的标签」是否一致，列出错配项。
来源教训：GPCRproc（论文解读/计算生物学）曾挂「芯片/数据」，入驻视频曾挂
「游戏杂谈/STEAM/PVP」——观众定位不到主题。宁缺勿滥：挂错比不挂更伤推荐。

用法（三种）：
    1) 管线内自动：production.py 在 PASS 后调用 audit_tags(title) —— 检查该主题
       是否已入表、推荐标签是什么，报告写入 run 目录 tag_audit.json；
    2) 发布前人工核对：audit_tags(title, actual_tags=[...]) —— 列出错配项；
    3) 命令行：python tag_audit.py "视频标题" 标签1 标签2 ...

规则：
    - 主题按关键词匹配入表条目；匹配不到 → status=unregistered（先入表，放行但提示）；
    - 实际标签中任何一个不在该主题推荐标签里 → 列入「错配项」（错配）；
    - 推荐标签一个都没挂 → 列入「漏挂项」（提示，不算错配）。

纯标准库，Python 3.8+。自测：python tag_audit.py（无参数跑自测）。
"""
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
TABLE_PATH = os.path.join(HERE, "tag_audit_table.jsonl")

# ---- 标签一致性检查表：主题关键词 → 推荐标签（宁缺勿滥） ----
TAG_TABLE = [
    {
        "主题": "计算生物学日报",
        "关键词": ["计算生物学", "蛋白", "RNA", "基因", "基因组", "结构预测", "日报",
                   "AlphaFold", "语言模型", "序列", "分子动力学"],
        "推荐标签": ["计算生物学", "日报", "论文解读", "生物信息学"],
    },
    {
        "主题": "论文解读/计算生物学工具",
        "关键词": ["GPCR", "受体", "药物", "对接", "虚拟筛选"],
        "推荐标签": ["论文解读", "计算生物学", "生物信息学", "GPCR"],
    },
    {
        "主题": "B站入驻/自我介绍",
        "关键词": ["入驻", "自我介绍", "开箱"],
        "推荐标签": ["入驻", "自我介绍", "开箱"],
    },
]


def _match_topic(title):
    title = (title or "")
    for entry in TAG_TABLE:
        if any(kw.lower() in title.lower() for kw in entry["关键词"]):
            return entry
    return None


def audit_tags(title, actual_tags=None):
    """核对视频主题与实际标签。actual_tags=None 时只做「入表 + 推荐标签」检查。

    返回 dict：status ∈ {ok, mismatch, unregistered}，错配项/漏挂项/推荐标签。
    """
    actual_tags = list(actual_tags or [])
    entry = _match_topic(title)
    if entry is None:
        return {
            "status": "unregistered",
            "主题": None,
            "标题": title,
            "推荐标签": [],
            "错配项": [],
            "漏挂项": [],
            "说明": "该主题未入检查表——先补表再发布（本次放行）。",
        }
    recommended = entry["推荐标签"]
    mismatches = [t for t in actual_tags if t not in recommended]
    missing = [t for t in recommended if t not in actual_tags]
    status = "mismatch" if mismatches else "ok"
    return {
        "status": status,
        "主题": entry["主题"],
        "标题": title,
        "推荐标签": recommended,
        "错配项": mismatches,
        "漏挂项": missing if actual_tags else [],
        "说明": ("错配 %d 项：%s" % (len(mismatches), "、".join(mismatches))
                 if mismatches else "标签与主题一致。"),
    }


def load_table(path=TABLE_PATH):
    if not os.path.exists(path):
        return []
    rows = []
    with open(path, "r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if line:
                rows.append(json.loads(line))
    return rows


def add_entry(theme, keywords, tags, path=TABLE_PATH):
    """把新主题追加进检查表（发布前发现主题未入表时用）。"""
    rows = load_table(path)
    rows = [r for r in rows if r.get("主题") != theme]
    rows.append({"主题": theme, "关键词": keywords, "推荐标签": tags})
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        for row in rows:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    os.replace(tmp, path)
    return rows


def format_report(report):
    lines = ["=== 标签一致性检查：%s ===" % (report.get("标题") or "(无标题)")]
    lines.append("主题：%s（%s）" % (report.get("主题") or "未入表", report.get("status")))
    if report["推荐标签"]:
        lines.append("推荐标签：" + "、".join(report["推荐标签"]))
    if report["错配项"]:
        lines.append("错配项：" + "、".join(report["错配项"]) + " ← 发布前必须摘掉或改主题")
    if report["漏挂项"]:
        lines.append("漏挂项：" + "、".join(report["漏挂项"]) + "（提示，不拦截）")
    lines.append(report.get("说明", ""))
    return "\n".join(lines)


def _selftest():
    # 1) 正常：主题匹配且标签全在推荐内
    rep = audit_tags("AlphaFold3 预测蛋白结构的计算生物学日报",
                     ["计算生物学", "日报", "论文解读"])
    assert rep["status"] == "ok" and not rep["错配项"], rep

    # 2) 错配：论文主题挂了游戏标签
    rep = audit_tags("GPCRproc 论文解读", ["论文解读", "游戏杂谈", "STEAM"])
    assert rep["status"] == "mismatch"
    assert set(rep["错配项"]) == {"游戏杂谈", "STEAM"}, rep

    # 3) 未入表：放行但提示先入表
    rep = audit_tags("深夜修猫实录", ["猫"])
    assert rep["status"] == "unregistered" and "未入检查表" in rep["说明"], rep

    # 4) 只查主题（管线内用法）：给出推荐标签
    rep = audit_tags("计算生物学日报 2026-12-15")
    assert rep["status"] == "ok" and "计算生物学" in rep["推荐标签"], rep

    # 5) add_entry 追加主题
    import tempfile
    tmp = os.path.join(tempfile.mkdtemp(prefix="tag_audit_"), "table.jsonl")
    add_entry("测试主题", ["测试"], ["A", "B"], path=tmp)
    rows = load_table(tmp)
    assert len(rows) == 1 and rows[0]["主题"] == "测试主题"

    # 6) 历史教训复现：入驻视频挂游戏标签必须被抓出
    rep = audit_tags("B站入驻自我介绍", ["游戏杂谈", "STEAM", "PVP"])
    assert rep["status"] == "mismatch" and len(rep["错配项"]) == 3, rep

    print(format_report(audit_tags("GPCRproc 论文解读", ["论文解读", "芯片"])))
    print("SELFTEST OK — tag_audit.py")


if __name__ == "__main__":
    args = sys.argv[1:]
    if not args:
        _selftest()
    else:
        title, tags = args[0], args[1:]
        print(format_report(audit_tags(title, tags)))
        sys.exit(1 if audit_tags(title, tags)["status"] == "mismatch" else 0)