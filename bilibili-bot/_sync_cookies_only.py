import os
os.chdir(os.environ.get('BILI_BOT_ROOT') or os.path.dirname(os.path.abspath(__file__)))
import _refresh_cookie as r
r._sync_cookies()
