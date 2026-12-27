"""Shared, dependency-free process ownership helpers for local scripts."""

import argparse
import json
import os
import sys

from local_deploy import (
    LOG_DIR,
    REPO_ROOT,
    RUNTIME_DIR,
    bot_prerequisites,
    configure_utf8_output,
    ensure_local_setup,
)


PANEL_STATE = os.path.join(RUNTIME_DIR, "panel.json")
BOT_STATE = os.path.join(RUNTIME_DIR, "bot.json")
OWNER_TAG = "bilibili-ai-bot-local"


def read_state(path, process):
    try:
        with open(path, "r", encoding="utf-8") as handle:
            state = json.load(handle)
    except (OSError, ValueError):
        return None
    if not isinstance(state, dict):
        return None
    if state.get("owner") != OWNER_TAG or state.get("role") != process:
        return None
    if state.get("cwd") != REPO_ROOT:
        return None
    return state


def write_state(path, process, pid, host=None, port=None):
    state = {
        "owner": OWNER_TAG,
        "role": process,
        "pid": int(pid),
        "cwd": REPO_ROOT,
    }
    if host is not None:
        state["host"] = host
    if port is not None:
        state["port"] = int(port)
    temp_path = path + ".tmp"
    with open(temp_path, "w", encoding="utf-8") as handle:
        json.dump(state, handle, ensure_ascii=False, indent=2)
    os.replace(temp_path, path)


def remove_state(path):
    try:
        os.remove(path)
    except OSError:
        pass


def load_config():
    import config
    return config.get_raw_config()


def bot_blockers():
    return bot_prerequisites(load_config())


def live_owned_process(process):
    import ctypes

    state = read_state(PANEL_STATE if process == "panel" else BOT_STATE, process)
    if not state:
        return None
    pid = state.get("pid")
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return None
    if pid <= 0:
        return None
    handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)
    if not handle:
        return None
    try:
        exit_code = ctypes.c_ulong()
        if not ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
            return None
        if exit_code.value != 259:  # STILL_ACTIVE
            return None
        size = ctypes.c_ulong(1024)
        buffer = ctypes.create_unicode_buffer(1024)
        if not ctypes.windll.kernel32.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size)):
            return None
        if "python" not in os.path.basename(buffer.value).lower():
            return None
    finally:
        ctypes.windll.kernel32.CloseHandle(handle)
    return state


def common_parser(description):
    parser = argparse.ArgumentParser(description=description)
    parser.add_argument(
        "--bot",
        action="store_true",
        help="explicitly manage the account-automation bot process",
    )
    return parser


def init_process(process):
    """Prepare UTF-8 output and data directories without external calls."""
    configure_utf8_output()
    ensure_local_setup()
    os.chdir(REPO_ROOT)
    return PANEL_STATE if process == "panel" else BOT_STATE


def preflight(process, host="127.0.0.1", port=5000):
    """Validate ownership and configuration before spawning a process."""
    init_process(process)
    if live_owned_process(process):
        raise SystemExit(f"{process} 已在运行；请先运行 stop-local.ps1（可加 -Bot）。")
    if process == "bot":
        blockers = bot_blockers()
        if blockers:
            raise SystemExit("Bot 配置不完整，未启动：" + "；".join(blockers))
    return {"host": host, "port": port}


def record(process, pid, host=None, port=None):
    state_path = init_process(process)
    write_state(state_path, process, pid, host, port)


def status(process):
    init_process(process)
    return live_owned_process(process)


def stop(process):
    import ctypes

    state_path = init_process(process)
    state = live_owned_process(process)
    if not state:
        remove_state(state_path)
        return False
    pid = int(state["pid"])
    handle = ctypes.windll.kernel32.OpenProcess(0x0001, False, pid)  # terminate
    if not handle:
        raise SystemExit(f"无法打开 PID {pid} 进行确认；未终止任何进程。")
    try:
        ctypes.windll.kernel32.TerminateProcess(handle, 0)
    finally:
        ctypes.windll.kernel32.CloseHandle(handle)
    remove_state(state_path)
    return True


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if not argv:
        raise SystemExit("usage: _local_runtime.py preflight|record|status|stop [--bot] [args]")
    action = argv[0]
    rest = argv[1:]
    is_bot = "--bot" in rest
    rest = [value for value in rest if value != "--bot"]
    process = "bot" if is_bot else "panel"
    if action == "preflight":
        preflight(process)
        print("ok")
    elif action == "record":
        if process == "bot":
            record(process, int(rest[0]))
        else:
            record(process, int(rest[0]), rest[1], int(rest[2]))
        print("ok")
    elif action == "status":
        state = status(process)
        print(json.dumps(state or {"running": False}, ensure_ascii=False))
    elif action == "stop":
        print("stopped" if stop(process) else "not-running")
    else:
        raise SystemExit(f"unknown action: {action}")


if __name__ == "__main__":
    main()
