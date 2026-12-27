import base64
import io
import os
import subprocess

os.chdir(os.environ.get('BILI_BOT_ROOT') or os.path.dirname(os.path.abspath(__file__)))
import config

# 开发机经服务器 2222 反向隧道可达；凭据不进命令行，只走 stdin。
DEV_SSH = ["ssh", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=no",
           "-o", "ConnectTimeout=15", "-p", "2222", "颜子壹@127.0.0.1"]
DEV_PY = os.environ.get("DEV_PYTHON") or sys.executable
DEV_COOKIES = os.environ.get("DEV_COOKIES_FILE") or os.path.join(os.path.dirname(os.path.abspath(__file__)), "cookies.txt")


def _cookie_text(cfg):
    lines = ["# Netscape HTTP Cookie File\n"]
    for key, name in (("SESSDATA", "SESSDATA"), ("BILI_JCT", "bili_jct"),
                      ("DEDE_USER_ID", "DedeUserID")):
        lines.append(".bilibili.com\tTRUE\t/\tFALSE\t0\t%s\t%s\n" % (name, cfg[key]))
    return "".join(lines)


def _sync_cookies():
    """从 config.json 重建服务器 cookies.txt，并同步到开发机。失败只记日志。"""
    try:
        cfg = config._load_config()
        text = _cookie_text(cfg)
        with io.open("cookies.txt", "w", encoding="utf-8") as f:
            f.write(text)
        print("OK: 服务器 cookies.txt 已从 config.json 重建", flush=True)

        b64 = base64.b64encode(text.encode("utf-8")).decode("ascii")
        script = (
            "import base64,io,os\n"
            "p=r'%s'\n"
            "raw=base64.b64decode('%s')\n"
            "io.open(p,'wb').write(raw)\n"
            "m=p+'.master'\n"
            "io.open(m,'wb').write(raw)\n"
            "print('DEV_COOKIES_OK',os.path.getsize(p),os.path.getsize(m))\n" % (DEV_COOKIES, b64)
        )
        r = subprocess.run(DEV_SSH + [DEV_PY, "-X", "utf8", "-"],
                           input=script.encode("utf-8"),
                           capture_output=True, timeout=90)
        out = (r.stdout or b"").decode("utf-8", "replace").strip()
        err = (r.stderr or b"").decode("utf-8", "replace").strip()
        if r.returncode == 0 and "DEV_COOKIES_OK" in out:
            print("OK: 开发机 cookies.txt 已同步 -> %s" % out, flush=True)
        else:
            print("WARN: 开发机同步失败 rc=%s out=%s err=%s" % (
                r.returncode, out[-200:], err[-200:]), flush=True)
    except Exception as e:
        print("WARN: cookies 同步异常: %s" % str(e)[:200], flush=True)


ok, msg = config.refresh_bili_cookie()
print(("OK: " if ok else "FAIL: ") + msg, flush=True)

if ok and "刷新成功" in msg:
    subprocess.run(["systemctl", "restart", "bilibili-bot.service"], check=False)
    print("restarted bilibili-bot to pick up new cookie", flush=True)

# 无论是否发生刷新，都保证 cookies.txt 与 config.json 一致（含自愈）
_sync_cookies()
