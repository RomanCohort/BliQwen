import os, base64, time
os.chdir(os.environ.get('BILI_BOT_ROOT') or os.path.dirname(os.path.abspath(__file__)))
from bili_login import BiliQrLoginManager
import config

m = BiliQrLoginManager()
s = m.start()
print("QR_READY", flush=True)
open("data/qr_login.png", "wb").write(base64.b64decode(s["image"].split(",", 1)[1]))
token = s["token"]
deadline = time.time() + 175
last = None
while time.time() < deadline:
    r = m.poll(token)
    st = r.get("status")
    if st != last:
        print("STATUS", st, r.get("message"), flush=True)
        last = st
    if st == "expired":
        break
    if st == "confirmed":
        cfg = dict(r.get("config") or {})
        acct = r.get("account") or {}
        upd = {k: v for k, v in cfg.items() if v}
        if acct.get("mid"):
            upd["OWNER_MID"] = int(acct["mid"])
            upd["OWNER_BILI_NAME"] = acct.get("name") or ""
        config.update_config(upd)
        c = config.get_raw_config()
        lens = [len(str(c.get(k) or "")) for k in ("SESSDATA", "BILI_JCT", "DEDE_USER_ID", "REFRESH_TOKEN")]
        print("CONFIRMED_MID", acct.get("mid"), "COOKIE_LENS", lens, flush=True)
        break
    time.sleep(1.5)
else:
    print("TIMEOUT", flush=True)