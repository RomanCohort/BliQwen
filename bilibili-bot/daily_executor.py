#!/usr/bin/env python3
"""日报执行器：把 daily_review 的建议派给 Occamy / Qwen4 执行。

分工（写死，不靠模型自觉）:
  occamy  -> 只允许动 shared.yaml 的 voice 段 + 写策略笔记
  qwen4   -> 只允许在 DEV_WORK_DIR 内写代码/模板草稿

用法:
    .venv/bin/python daily_executor.py            # 执行今天的 tasks
    .venv/bin/python daily_executor.py --dry-run  # 只生成任务文件，不调 pi
    .venv/bin/python daily_executor.py --date 2026-12-10
"""
from __future__ import annotations

import datetime
import json
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))
TASK_DIR = os.path.join(ROOT, "data", "daily_review", "tasks")
EXEC_DIR = os.path.join(ROOT, "data", "daily_review", "executed")
NOTE_DIR = os.path.join(ROOT, "data", "daily_review", "notes")

DEV_SSH_HOST = os.environ.get("DEV_SSH_HOST", "dev@127.0.0.1")
DEV_SSH_PORT = os.environ.get("DEV_SSH_PORT", "2222")
DEV_SSH = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15",
           "-p", DEV_SSH_PORT, DEV_SSH_HOST]
DEV_AGENT_DIR = os.environ.get("DEV_AGENT_DIR") or os.path.join(ROOT, "..", "daily-agent")
DEV_HEAT_JOB = os.environ.get("DEV_HEAT_JOB") or os.path.join(ROOT, "..", "coral-video-heat")
DEV_WORK_DIR = os.environ.get("DEV_WORK_DIR") or os.path.join(ROOT, "..", "wenZhao-work")
DEV_PYTHON = os.environ.get("DEV_PYTHON") or "python"
DEV_PI_BIN = os.environ.get("DEV_PI_BIN") or "pi"

def load_coral_strategy():
    """取开发机 CORAL 最新最优评论策略（heat job 的 attempts 最高分）。"""
    cmd = DEV_SSH + ["powershell", "-NoProfile", "-Command",
        "=Get-ChildItem '" + DEV_HEAT_JOB + "/results/*/latest/.coral/public/attempts/*.json' -ErrorAction SilentlyContinue | Sort-Object LastWriteTime -Descending | Select-Object -First 1; if(){ Get-Content .FullName -Raw }"]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
        import json as _j
        a = _j.loads(r.stdout.strip())
        if isinstance(a.get("score"), (int, float)):
            return a
    except Exception:
        pass
    return None


TARGETS = {
    "occamy": {
        "model": "dev-occamy/occamy",
        "tools": "read,write,edit",
        "allowed": [
            os.environ.get("DEV_PERSONAS_FILE", "<DEV_PERSONAS_FILE>") + " 的 voice 段",
            os.path.join(DEV_AGENT_DIR, "notes") + " 下的策略笔记",
        ],
        "forbidden": [
            "shared.yaml 的 identity / knows_about / avoid / source 段",
            "任何 .env / 密钥文件",
            "开发机 /opt 或服务器上的文件",
        ],
    },
    "qwen4": {
        "model": "dev-wenzhao/qwen4-35b-a3b-ud-q4_k_xl",
        "tools": "read,write,edit,bash",
        "allowed": [
            os.environ.get("DEV_WORK_DIR", "<DEV_WORK_DIR>") + " 下的新文件",
            os.path.join(DEV_AGENT_DIR, "notes") + " 下的设计笔记",
            os.path.join(PIPELINE_DIR) + " 的源文件"
            "（production.py / prepare.mjs / render.mjs / align.py，必须先备份）",
        ],
        "forbidden": [
            "node_modules、.env、模型权重、包锁文件",
            "任何密钥文件",
        ],
    },
}

# 视频管线路径，qwen4 改它之前 executor 会自动备份
PIPELINE_DIR = os.environ.get("PIPELINE_DIR") or os.path.join(ROOT, "..", "video-pipeline", "remotion-next-20261129")


def _mkdirs() -> None:
    for d in (EXEC_DIR, NOTE_DIR):
        os.makedirs(d, exist_ok=True)


def build_task_md(date_str: str, target: str, suggestions: list[dict]) -> str:
    cfg = TARGETS[target]
    L = ["# 任务 %s — %s" % (date_str, target), ""]
    L.append("今天的 B站数据日报给出了以下建议，挑与你自己有关的执行。")
    L.append("")
    L.append("## 日报建议")
    for s in suggestions:
        L.append("### [%s] %s" % (s.get("type"), s.get("risk")))
        L.append("- 做什么：%s" % s.get("detail"))
        L.append("- 预期：%s" % s.get("expected"))
        L.append("")
    # CORAL 每日进化产出的最优评论策略（若成功产出）
    try:
        cs = load_coral_strategy()
        if cs:
            L.append("## CORAL 进化策略（今日最优，优先参考）")
            L.append("- 分数：%s" % cs.get("score"))
            L.append("- 依据：%s" % (cs.get("title") or "")[:200])
            L.append("- 说明：%s" % (cs.get("explanation") or "")[:200])
            L.append("")
    except Exception:
        pass
    L.append("## 你的权限（严格执行，越界即失败）")
    L.append("允许修改：")
    for a in cfg["allowed"]:
        L.append("- %s" % a)
    L.append("")
    L.append("禁止修改：")
    for f in cfg["forbidden"]:
        L.append("- %s" % f)
    L.append("")
    L.append("## 执行要求")
    if target == "occamy":
        L.append("1. 动手前先读 shared.yaml，找到 voice: 段；再读 %s/skills/comment-5star/SKILL.md"
                 "（已沉淀的高赞评论写法）。" % DEV_AGENT_DIR)
        L.append("2. 只做最小改动（不超过 200 字），保持 Occamy 的语气不变成客服腔。")
        L.append("3. 如果建议不需要改提示词（比如只是回复某条评论），**不要改文件**，")
        L.append("   改为把「具体怎么回复/怎么调整」写进策略笔记，并引用 skill 里的句式编号。")
        L.append("4. 改动说明写到 %s/notes/%s-occamy.md" % (DEV_AGENT_DIR, date_str))
    else:
        L.append("1. 产出优先写新文件。如果要改视频生产管线（%s 下的 "
                 "production.py / prepare.mjs / render.mjs / align.py），"
                 "**必须先备份**：把要改的文件复制到 %s/backups/daily-%s/ 再改。"
                 % (PIPELINE_DIR, PIPELINE_DIR, date_str))
        L.append("2. 代码要能直接运行（附带一段 __main__ 自测）。")
        L.append("3. 改完必须验证：`python -m py_compile <改的.py>`；`node --check <改的.mjs>`。"
                 "验证不通过就把备份还原。")
        L.append("4. 写完后自己用 bash 跑一遍自测，确认退出码 0。")
        L.append("5. bash 只用来跑编译/自测；不要改系统配置、不要删文件（备份除外）、不要联网下载。")
        L.append("6. 设计说明写到 %s/notes/%s-qwen4.md" % (DEV_AGENT_DIR, date_str))
    L.append("")
    L.append("完成后用一两段话说明你做了什么、改了什么文件。")
    return "\n".join(L)


def backup_shared_yaml() -> str:
    """改人设前先备份，返回备份路径（失败返回空串）。"""
    import datetime as _dt
    ts = _dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    personas = os.environ.get("DEV_PERSONAS_FILE", "")
    if not personas:
        return ""
    bak = (personas + ".bak-daily-" + ts)
    script = ("import shutil, os, sys\\n"
              "src = %r\\n"
              "dst = %r\\n"
              "if os.path.exists(src):\\n"
              "    shutil.copy2(src, dst)\\n"
              "    print(dst)\\n" % (personas, bak))
    import base64 as _b64
    enc = _b64.b64encode(script.encode()).decode()
    cmd = ('%s -c "import base64;exec(base64.b64decode(\'%s\').decode())"' % DEV_PYTHON
           % enc)
    try:
        r = subprocess.run(DEV_SSH + [cmd], capture_output=True, text=True,
                           timeout=60, encoding="utf-8", errors="replace")
        return (r.stdout or "").strip()
    except Exception:
        return ""


def backup_pipeline(date_str: str) -> str:
    """改视频管线前备份关键源文件。返回备份目录或空串。"""
    import base64 as _b64
    script = (
        "import os, shutil\n"
        "src = %r\n"
        "dst = os.path.join(src, 'backups', 'daily-%s')\n"
        "os.makedirs(dst, exist_ok=True)\n"
        "n = 0\n"
        "for f in ('production.py', 'prepare.mjs', 'render.mjs', 'align.py'):\n"
        "    p = os.path.join(src, f)\n"
        "    if os.path.exists(p):\n"
        "        shutil.copy2(p, os.path.join(dst, f))\n"
        "        n += 1\n"
        "print('BACKUP', dst, n)\n"
    ) % (PIPELINE_DIR, date_str)
    enc = _b64.b64encode(script.encode()).decode()
    cmd = ('%s -c "import base64;exec(base64.b64decode(\'%s\').decode())"' % DEV_PYTHON
           % enc)
    try:
        r = subprocess.run(DEV_SSH + [cmd], capture_output=True, text=True,
                           timeout=60, encoding="utf-8", errors="replace")
        return (r.stdout or "").strip()
    except Exception:
        return ""


PIPELINE_VERIFY = '''
import subprocess, os, sys
src = PIPELINE_DIR
ok = True
for f in ("production.py", "align.py"):
    p = os.path.join(src, f)
    if os.path.exists(p):
        r = subprocess.run([DEV_PYTHON, "-m", "py_compile", p],
                           capture_output=True, text=True)
        print("PIPE", "OK" if r.returncode == 0 else "FAIL", f)
        if r.returncode:
            ok = False
            print((r.stderr or "")[-500:])
for f in ("prepare.mjs", "render.mjs"):
    p = os.path.join(src, f)
    if os.path.exists(p):
        r = subprocess.run(["node", "--check", p], capture_output=True, text=True)
        print("PIPE", "OK" if r.returncode == 0 else "FAIL", f)
        if r.returncode:
            ok = False
            print((r.stderr or "")[-500:])
sys.exit(0 if ok else 2)
'''


def verify_pipeline() -> dict:
    import base64 as _b64
    enc = _b64.b64encode(PIPELINE_VERIFY.encode()).decode()
    cmd = ("%s -c \"import base64;exec(base64.b64decode('%s').decode())\"" % DEV_PYTHON
           % enc)
    try:
        r = subprocess.run(DEV_SSH + [cmd], capture_output=True, text=True,
                           timeout=180, encoding="utf-8", errors="replace")
        return {"ok": r.returncode == 0,
                "output": ((r.stdout or "") + (r.stderr or ""))[-1500:]}
    except Exception as e:
        return {"ok": False, "output": "verify pipeline err: %s" % str(e)[:100]}


def push_and_run(date_str: str, target: str, task_md: str) -> dict:
    cfg = TARGETS[target]
    remote_task = "%s/tasks/%s-%s.md" % (DEV_AGENT_DIR, date_str, target)
    # 1) 确保目录存在并写入任务文件（base64 避免引号问题）
    import base64
    b64 = base64.b64encode(task_md.encode("utf-8")).decode()
    cmd = ("mkdir \"" + DEV_AGENT_DIR + "\\tasks\" 2>nul & "
           "mkdir \"" + DEV_AGENT_DIR + "\\notes\" 2>nul & "
           "powershell -NoProfile -Command \"[IO.File]::WriteAllBytes('%s', [Convert]::FromBase64String('%s'))\""
           % (remote_task, b64))
    subprocess.run(DEV_SSH + [cmd], capture_output=True, text=True, timeout=60)
    # 2) 调 pi
    prompt = ("读 %s 并严格执行里面的任务。只做允许的事，越界即失败。"
              % remote_task)
    pi_cmd = ("cd /d \"" + DEV_AGENT_DIR + "\" && \"" + DEV_PI_BIN + "\" "
              "--no-skills --model %s --tools %s "
              "--session-dir \"" + os.path.join(DEV_AGENT_DIR, ".pi-sessions") + "\" "
              "--append-system-prompt \"" + os.path.join(DEV_AGENT_DIR, "INFRA.md") + "\" -p \"%s\""
              % (cfg["model"], cfg.get("tools", "read,write,edit"), prompt))
    try:
        r = subprocess.run(DEV_SSH + [pi_cmd], capture_output=True, text=True,
                           timeout=600, encoding="utf-8", errors="replace")
        return {"target": target, "ok": r.returncode == 0,
                "returncode": r.returncode,
                "stdout": (r.stdout or "")[-4000:],
                "stderr": (r.stderr or "")[-2000:]}
    except subprocess.TimeoutExpired:
        return {"target": target, "ok": False, "error": "timeout 900s"}


VERIFY_SCRIPT = '''
import os, glob, subprocess, time, sys
d = DEV_WORK_DIR
cutoff = time.time() - 1200
files = sorted([p for p in glob.glob(d + "/*.py") if os.path.getmtime(p) > cutoff])
if not files:
    print("NO_NEW_FILES")
    sys.exit(0)
ok = True
for p in files:
    r = subprocess.run([DEV_PYTHON, p], capture_output=True,
                       text=True, timeout=120, encoding="utf-8", errors="replace")
    status = "OK" if r.returncode == 0 else "FAIL"
    if r.returncode != 0:
        ok = False
    print("VERIFY %s %s rc=%d" % (status, os.path.basename(p), r.returncode))
    if r.returncode != 0:
        print((r.stderr or "")[-600:])
sys.exit(0 if ok else 2)
'''


def verify_outputs() -> dict:
    """跑 qwen4 新产出的 .py 自测，返回验证结果。"""
    import base64
    enc = base64.b64encode(VERIFY_SCRIPT.encode()).decode()
    cmd = ("%s -c \"import base64;exec(base64.b64decode('%s').decode())\"" % DEV_PYTHON
           % enc)
    try:
        r = subprocess.run(DEV_SSH + [cmd], capture_output=True, text=True,
                           timeout=300, encoding="utf-8", errors="replace")
        return {"ok": r.returncode == 0, "rc": r.returncode,
                "output": ((r.stdout or "") + (r.stderr or ""))[-2000:]}
    except subprocess.TimeoutExpired:
        return {"ok": False, "rc": -1, "output": "verify timeout"}


def main() -> int:
    _mkdirs()
    dry = "--dry-run" in sys.argv
    date_str = datetime.date.today().isoformat()
    if "--date" in sys.argv:
        date_str = sys.argv[sys.argv.index("--date") + 1]

    task_path = os.path.join(TASK_DIR, date_str + ".json")
    if not os.path.exists(task_path):
        print("没有今天的任务文件：%s（先跑 daily_review.py）" % task_path)
        return 1
    with open(task_path, encoding="utf-8") as f:
        suggestions = json.load(f).get("suggestions", [])

    by_target = {}
    for s in suggestions:
        by_target.setdefault(s.get("target"), []).append(s)

    results = []
    only = None
    if "--only" in sys.argv:
        only = sys.argv[sys.argv.index("--only") + 1]

    for target, sugg in by_target.items():
        if only and target != only:
            continue
        if target not in TARGETS:
            results.append({"target": target, "ok": False,
                            "error": "unknown target"})
            continue
        task_md = build_task_md(date_str, target, sugg)
        local_task = os.path.join(EXEC_DIR, "%s-%s.md" % (date_str, target))
        with open(local_task, "w", encoding="utf-8") as f:
            f.write(task_md)
        print("=== %s 任务 ===" % target)
        print(task_md[:1200])
        if dry:
            results.append({"target": target, "ok": None, "dry_run": True})
            continue
        backup = ""
        if target == "occamy":
            backup = backup_shared_yaml()
            if backup:
                print("-> 已备份 shared.yaml: %s" % backup)
        elif target == "qwen4":
            backup = backup_pipeline(date_str)
            if backup:
                print("-> 已备份视频管线: %s" % backup)
        r = push_and_run(date_str, target, task_md)
        if backup:
            r["backup"] = backup
        if r.get("ok") and target == "qwen4":
            v = verify_outputs()
            vp = verify_pipeline()
            r["verify"] = v
            r["verify_pipeline"] = vp
            if not v["ok"] or not vp["ok"]:
                if not vp["ok"]:
                    print("-> 视频管线编译失败：%s" % vp["output"][-300:])
                # 验证不过立即回滚到稳定版
                try:
                    rb = subprocess.run(
                        DEV_SSH + [DEV_PYTHON + " " + os.path.join(ROOT, "..", "pipeline_guard.py") + " --rollback"],
                        capture_output=True, text=True, timeout=120,
                        encoding="utf-8", errors="replace")
                    print("-> 已回滚管线：%s" % ((rb.stdout or "").strip())[:200])
                    r["rolled_back"] = True
                except Exception as exc:
                    print("-> 回滚失败：%s" % str(exc)[:100])
                v = {"ok": False,
                     "output": (v.get("output") or "") + "\n" + (vp.get("output") or "")}
            if not v["ok"]:
                print("-> qwen4 自测失败，回传错误重试一次")
                retry_md = (task_md + "\n\n## 自测失败，请修复\n你刚写/改的文件自测不通过，"
                            "错误如下。请定位并修好，修完自己跑一遍确认退出码 0。\n"
                            "```\n" + (v.get("output") or "")[-1800:] + "\n```\n")
                r2 = push_and_run(date_str, target, retry_md)
                if r2.get("ok"):
                    v2 = verify_outputs()
                    r["retry"] = {"ran": True, "verify": v2}
                    if v2["ok"]:
                        r["ok"] = True
                        r["verify"] = v2
                        print("-> qwen4 重试后自测通过")
                    else:
                        r["ok"] = False
                        print("-> qwen4 重试后仍失败：%s" % v2["output"][-300:])
                else:
                    r["ok"] = False
                    r["retry"] = {"ran": True, "error": "retry pi failed"}
        results.append(r)
        print("-> %s: %s" % (target, "OK" if r.get("ok") else "FAIL"))
        if r.get("stdout"):
            print(r["stdout"][:800])

    out_path = os.path.join(EXEC_DIR, date_str + ".json")
    merged = {}
    if os.path.exists(out_path):
        try:
            with open(out_path, encoding="utf-8") as f:
                for old in json.load(f).get("results", []):
                    if old.get("target") and not old.get("dry_run"):
                        merged[old["target"]] = old
        except Exception:
            pass
    for r in results:
        if r.get("target"):
            merged[r["target"]] = r
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump({"date": date_str, "results": list(merged.values())}, f,
                  ensure_ascii=False, indent=1)
    print("已写 %s" % out_path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
