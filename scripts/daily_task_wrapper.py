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


def run(script: str, *extra: str) -> int:
    cmd = [sys.executable, "-I", str(SCRIPTS / script), *extra]
    return subprocess.call(cmd, cwd=str(ROOT))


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
        return rc
    rc = run("daily_tomorrow.py", "--config", config)
    logging.info("daily_tomorrow.py 退出码 %s", rc)
    return rc


if __name__ == "__main__":
    sys.exit(main())
