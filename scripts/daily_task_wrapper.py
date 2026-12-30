#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Windows Task Scheduler entry (no DSH/agent): renew the PC-WeChat login via
Windows UI Automation, read the resulting Cookie from the WeChat webview,
then run the waiting/17:00 booking script once.
"""
from __future__ import annotations

import logging
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(ROOT))


def run(script: str, *extra: str) -> int:
    cmd = [sys.executable, "-I", str(SCRIPTS / script), *extra]
    return subprocess.call(cmd, cwd=str(ROOT))


def _spawn_failure_popup(title: str, message: str) -> None:
    """Show a non-blocking local Windows alert (the wrapper process can exit)."""
    code = (
        "import ctypes; "
        f"ctypes.windll.user32.MessageBoxW(0, {message!r}, {title!r}, 0x50030)"
    )
    flags = (getattr(subprocess, "DETACHED_PROCESS", 0)
             | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))
    subprocess.Popen(
        [sys.executable, "-I", "-c", code], cwd=str(ROOT),
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        creationflags=flags, close_fds=True,
    )


def notify_refresh_failure() -> None:
    message = (
        "每天自动刷新微信登录失败，今天 17:00 的预约可能无法自动执行。\n\n"
        "请立即打开 NCU-LibSeat，点击右上角「更新登录」。现在手动更新已允许；"
        "如果仍失败，请先打开电脑版微信并停在图书馆座位预约页再试。"
    )
    cfg = {}
    try:
        import bot
        cfg = bot.read_config(ROOT / "config.json")
        bot.notify(cfg, "NCU LibSeat 登录刷新失败", message)
    except Exception:  # noqa: BLE001
        logging.exception("发送登录刷新失败通知时出错")
    if bool(cfg.get("login_refresh_failure_popup", True)):
        try:
            _spawn_failure_popup("NCU LibSeat 登录刷新失败", message)
        except Exception:  # noqa: BLE001
            logging.exception("显示登录刷新失败弹窗时出错")


def main() -> int:
    config = str(ROOT / "config.json")
    try:
        (ROOT / "logs").mkdir(parents=True, exist_ok=True)
        logging.basicConfig(
            filename=str(ROOT / "logs" / f"daily-wrapper-{datetime.now():%Y%m%d}.log"),
            level=logging.INFO, encoding="utf-8",
            format="%(asctime)s %(levelname)s %(message)s",
        )
    except Exception:
        pass
    logging.info("daily_task_wrapper 开始：检查/刷新微信 Cookie，随后等待 17:00")
    rc = 3
    for attempt in range(1, 3):
        try:
            rc = run("auto_refresh_login.py", "--config", config)
        except Exception as exc:  # noqa: BLE001
            logging.exception("调用 auto_refresh_login.py 异常：%s", exc)
            rc = 3
        logging.info("auto_refresh_login.py 第 %d 次退出码 %s", attempt, rc)
        if rc == 0:
            break
        if attempt < 2:
            time.sleep(8)
    if rc != 0:
        logging.error("微信登录 Cookie 自动刷新失败，退出码 %s；不再启动抢座脚本。", rc)
        notify_refresh_failure()
        return rc
    rc = run("daily_tomorrow.py", "--config", config)
    logging.info("daily_tomorrow.py 退出码 %s", rc)
    return rc


if __name__ == "__main__":
    sys.exit(main())
