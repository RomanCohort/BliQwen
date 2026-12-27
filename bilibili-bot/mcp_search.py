"""Real MCP web search for the B站 bot, called on demand via needs_search()."""
import asyncio
import threading
from datetime import timedelta

from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

_DEFAULT_URL = "http://127.0.0.1:8130/mcp"
_DEFAULT_TOOL = "web_search"
_DEFAULT_TIMEOUT = 25

_loop_lock = threading.Lock()
_loop_holder = {}


def _loop():
    with _loop_lock:
        loop = _loop_holder.get("loop")
        if loop is None or loop.is_closed():
            loop = asyncio.new_event_loop()
            threading.Thread(target=loop.run_forever, name="mcp-search-loop", daemon=True).start()
            _loop_holder["loop"] = loop
        return loop


async def _call(url, tool, query, timeout):
    t = timedelta(seconds=timeout)
    async with streamablehttp_client(url, timeout=t, sse_read_timeout=t) as (read, write, _):
        async with ClientSession(read, write, read_timeout_seconds=t) as session:
            await session.initialize()
            result = await session.call_tool(tool, {"query": query, "max_results": 5})
            return "\n".join(
                getattr(block, "text", "") for block in result.content
                if getattr(block, "text", "")
            ).strip()


def mcp_web_search(query, *, url=None, tool=None, timeout=None):
    url = url or _DEFAULT_URL
    tool = tool or _DEFAULT_TOOL
    timeout = int(timeout or _DEFAULT_TIMEOUT)
    if not query or not query.strip():
        return ""
    try:
        return asyncio.run_coroutine_threadsafe(
            _call(url, tool, query[:500], timeout), _loop()
        ).result(timeout=timeout + 5)
    except Exception as exc:
        print("[mcp-search] failed: {}: {}".format(type(exc).__name__, str(exc)[:160]))
        return ""
