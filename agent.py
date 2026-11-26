"""FOCUS Windows Agent — Phase 4 (safe Notepad test).

During an active focus session, the agent sends WM_CLOSE to visible Notepad
windows when the Notepad rule is enabled. This is a graceful close request:
the agent never force-terminates or suspends processes. Unsaved-work prompts
remain under the user's control.
"""
from __future__ import annotations

import json
import logging
import os
import platform
import socket
import sys
import time
import urllib.error
import urllib.request
from logging.handlers import RotatingFileHandler
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
LOG_DIR = BASE_DIR / "logs"
LOG_DIR.mkdir(exist_ok=True)
LOG_FILE = LOG_DIR / "agent.log"
API_BASE = "http://127.0.0.1:8000"
AGENT_VERSION = "0.4.0"
POLL_SECONDS = 5
# Phase 4 deliberately supports only this harmless first test target.
APP_EXECUTABLES = {"Notepad": {"notepad.exe"}}
WM_CLOSE = 0x0010
_CLOSE_REQUEST_COOLDOWN = 30
_last_close_request: dict[int, float] = {}

logger = logging.getLogger("focus-agent")
logger.setLevel(logging.INFO)
handler = RotatingFileHandler(LOG_FILE, maxBytes=1_000_000, backupCount=3, encoding="utf-8")
handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
logger.addHandler(handler)


def http_json(path: str, payload: dict | None = None, timeout: float = 3.0):
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    headers = {"Accept": "application/json"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(API_BASE + path, data=data, headers=headers,
                                     method="GET" if data is None else "POST")
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


def process_snapshot() -> list[str]:
    """Return unique process executable names; never collect command-line args."""
    try:
        import psutil
    except ImportError as exc:
        raise RuntimeError("psutil is missing; run: python -m pip install -r requirements.txt") from exc

    names: set[str] = set()
    for proc in psutil.process_iter(attrs=["name"]):
        try:
            name = proc.info.get("name")
            if name:
                names.add(str(name)[:128])
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            continue
    return sorted(names)[:500]


def request_graceful_close(settings: dict, session: dict) -> list[str]:
    """Ask visible windows of selected test apps to close; never force-kill."""
    if os.name != "nt" or session.get("status") != "running":
        return []
    apps = settings.get("apps", {})
    selected = {
        exe
        for label, executables in APP_EXECUTABLES.items()
        if apps.get(label, False)
        for exe in executables
    }
    if not selected:
        return []

    try:
        import ctypes
        from ctypes import wintypes
        import psutil
    except ImportError as exc:
        raise RuntimeError("Windows enforcement dependencies are missing; install requirements.txt") from exc

    user32 = ctypes.windll.user32
    enum_windows = user32.EnumWindows
    callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    enum_windows.argtypes = [callback_type, wintypes.LPARAM]
    enum_windows.restype = wintypes.BOOL
    get_pid = user32.GetWindowThreadProcessId
    get_pid.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    get_pid.restype = wintypes.DWORD
    is_visible = user32.IsWindowVisible
    is_visible.argtypes = [wintypes.HWND]
    is_visible.restype = wintypes.BOOL
    post_message = user32.PostMessageW
    post_message.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    post_message.restype = wintypes.BOOL

    targets = []
    for proc in psutil.process_iter(attrs=["pid", "name"]):
        try:
            name = (proc.info.get("name") or "").lower()
            if name in selected:
                targets.append((int(proc.info["pid"]), name))
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess, TypeError, ValueError):
            continue

    requested: list[str] = []
    for pid, name in targets:
        now_mono = time.monotonic()
        if now_mono - _last_close_request.get(pid, 0) < _CLOSE_REQUEST_COOLDOWN:
            continue
        found_window = False

        @callback_type
        def enum_callback(hwnd, lparam):
            nonlocal found_window
            owner_pid = wintypes.DWORD()
            get_pid(hwnd, ctypes.byref(owner_pid))
            if owner_pid.value == pid and is_visible(hwnd):
                found_window = True
                post_message(hwnd, WM_CLOSE, 0, 0)
            return True

        enum_windows(enum_callback, 0)
        if found_window:
            _last_close_request[pid] = now_mono
            requested.append(f"{name} (PID {pid})")
            logger.warning("Sent graceful WM_CLOSE request to %s PID %s", name, pid)

    return requested


def single_instance() -> bool:
    """Use a Windows named mutex to avoid duplicate agents for this user session."""
    if os.name != "nt":
        return True
    import ctypes
    kernel32 = ctypes.windll.kernel32
    mutex = kernel32.CreateMutexW(None, False, "Local\\FOCUS_Windows_Agent_Phase4")
    if not mutex:
        logger.error("Could not create single-instance mutex")
        return False
    ERROR_ALREADY_EXISTS = 183
    if kernel32.GetLastError() == ERROR_ALREADY_EXISTS:
        logger.info("Another FOCUS agent instance is already running; exiting")
        return False
    # Keep the handle alive for the lifetime of this process.
    global _MUTEX_HANDLE
    _MUTEX_HANDLE = mutex
    return True


def run() -> None:
    if not single_instance():
        return
    logger.info("FOCUS Agent %s starting on %s", AGENT_VERSION, platform.platform())
    last_api_warning = 0.0
    while True:
        try:
            config = http_json("/api/agent/config")
            processes = process_snapshot()
            requested = request_graceful_close(config.get("settings", {}), config.get("session", {}))
            heartbeat = {
                "version": AGENT_VERSION,
                "pid": os.getpid(),
                "process_count": len(processes),
                "process_names": processes,
                "session_status": config.get("session", {}).get("status", "unknown"),
                "enabled_app_rules": sum(1 for enabled in config.get("settings", {}).get("apps", {}).values() if enabled),
                "enforcement_status": (
                    "graceful_close_requested: " + ", ".join(requested)
                    if requested else
                    ("active" if config.get("session", {}).get("status") == "running"
                     else "idle")
                ),
            }
            http_json("/api/agent/heartbeat", heartbeat)
            logger.debug("Heartbeat sent; %s unique process names observed", len(processes))
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError, ValueError, RuntimeError) as exc:
            now = time.time()
            if now - last_api_warning >= 30:
                logger.warning("FOCUS API unavailable or agent error: %s; retrying", exc)
                last_api_warning = now
        time.sleep(POLL_SECONDS)


if __name__ == "__main__":
    try:
        run()
    except KeyboardInterrupt:
        logger.info("FOCUS Agent stopped by keyboard interrupt")
    except Exception:
        logger.exception("FOCUS Agent stopped unexpectedly")
        raise
