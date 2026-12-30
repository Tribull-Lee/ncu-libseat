#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Small, testable guard for the in-app manual login-refresh button.

The daily Windows task runs daily_task_wrapper.py -> auto_refresh_login.py ->
daily_tomorrow.py.  Only those actual scheduler processes should block a
manual refresh.  A failed automatic refresh must not keep the button locked
until 17:05: the user needs that time to recover before 17:00.
"""
from __future__ import annotations


AUTO_SCRIPT_NAMES = (
    "daily_task_wrapper.py",
    "auto_refresh_login.py",
    "daily_tomorrow.py",
)


def command_invokes_auto_booking(cmdline) -> bool:
    """Return True when a process command line is one of the daily-task scripts."""
    if not isinstance(cmdline, (list, tuple)):
        return False
    names = {name.lower() for name in AUTO_SCRIPT_NAMES}
    for token in cmdline:
        base = str(token).replace("\\", "/").rsplit("/", 1)[-1].strip('"').lower()
        if base in names:
            return True
    return False


def auto_booking_running() -> bool:
    """Check live processes without relying on wall-clock time or log files."""
    try:
        import psutil
    except Exception:  # noqa: BLE001
        return False
    try:
        for proc in psutil.process_iter(["cmdline"]):
            try:
                if command_invokes_auto_booking(proc.info.get("cmdline")):
                    return True
            except Exception:  # noqa: BLE001
                continue
    except Exception:  # noqa: BLE001
        return False
    return False


def manual_refresh_block_reason(hm: str, running_fn=None) -> str:
    """Return a user-facing block reason, or '' when manual refresh is allowed.

    * 16:40–16:45: keep clear ahead of the scheduled task.
    * 16:45–16:46: fixed startup grace, even if the task has not yet spawned.
    * 16:46–17:05: block only while an automatic refresh/booking process is
      really running.  Once it has failed and exited, manual recovery is allowed.
    """
    if not ("16:40" <= hm < "17:05"):
        return ""
    if hm < "16:46":
        return (
            "16:40–17:05 是每日自动登录准备时段：16:45 的任务会刷新登录并等待 17:00，"
            "请稍后再试，避免同时操作微信"
        )
    running = auto_booking_running if running_fn is None else running_fn
    if running():
        return (
            "每日 16:45 的自动登录/预约任务正在运行，请不要同时手动更新；"
            "等它结束后再试，若它失败则现在就可以手动更新"
        )
    return ""
