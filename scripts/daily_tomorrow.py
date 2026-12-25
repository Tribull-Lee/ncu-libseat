#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Daily 17:00 NCU tomorrow-booking runner (official prereserve.save).

It waits until tomorrow_trigger_time (default 17:00:00) and then:
  login check → read tomorrow libLayout → wait → prereserve.save in preference
  order → on code 40006 enter official WebSocket queue → retry same seat once
  → read-only prereserve verification.

The Cookie must still be valid for 17:00.  Run scripts/refresh_cookie_from_wechat.py
after (re)opening the library seat page in the already logged-in PC WeChat if
needed.  Never handles captcha by automation: code 1000 stops immediately.
"""
from __future__ import annotations

import argparse
import ctypes
import logging
import os
import sys
import time
from collections import deque
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import bot  # noqa: E402
import cookie_utils  # noqa: E402


def _single_instance():
    """Windows named mutex; prevents DSH agent and Task Scheduler double-run."""
    if os.name != "nt":
        return True
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_bool, ctypes.c_wchar_p]
    k.CreateMutexW.restype = ctypes.c_void_p
    ctypes.set_last_error(0)
    h = k.CreateMutexW(None, False, "Local\\NCU-LibSeat-DailyTomorrow")
    if not h:
        return True
    if ctypes.get_last_error() == 183:  # ERROR_ALREADY_EXISTS
        return False
    _single_instance.handle = h  # keep handle alive for process lifetime
    return True


def main(argv=None):
    ap = argparse.ArgumentParser(description="NCU 每天 17:00 明日预约")
    ap.add_argument("--config", default=str(ROOT / "config.json"))
    ap.add_argument("--data-dir", default=None)
    ap.add_argument("--at", default=None, help="覆盖 tomorrow_trigger_time (HH:MM:SS)")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--now", action="store_true")
    args = ap.parse_args(argv)

    bot.setup_logging()
    log = logging.getLogger("libseat")
    if not _single_instance():
        log.warning("已有 daily_tomorrow 实例在运行，本实例退出（防止重复预约）")
        return 0
    cfg_path = Path(args.config).resolve()
    base = Path(args.data_dir).resolve() if args.data_dir else cfg_path.parent
    try:
        cfg = bot.read_config(cfg_path)
    except Exception as exc:  # noqa: BLE001
        print(f"[!] 配置读取失败：{exc}", file=sys.stderr)
        return 1
    try:
        (base / "logs").mkdir(parents=True, exist_ok=True)
        fh = logging.FileHandler(base / "logs" / f"daily-tomorrow-{datetime.now():%Y%m%d}.log",
                                 encoding="utf-8")
        fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        log.addHandler(fh)
    except Exception:
        pass
    _path, text, bundle = bot.load_cookie(base, cfg)
    c = bot.Client.from_config(cfg, text)
    time_str = args.at or str(cfg.get("tomorrow_trigger_time") or "17:00:00")
    target_ts = datetime.combine(datetime.now().date(), bot.parse_time(time_str)).timestamp()
    now_mode = bool(args.now)
    if not now_mode and target_ts <= time.time():
        log.warning("今天 %s 已过；立即尝试一次（官方明日预约窗口 17:00–23:59，若仍开放）", time_str)
        now_mode = True
    if not now_mode and not args.dry_run:
        ok, why, _st = cookie_utils.check_cookie_window(bundle, cfg, target_ts)
        if not ok:
            log.error("%s", why)
            log.error("请先重新打开电脑版微信里的图书馆座位预约页触发 OAuth，再运行 refresh_cookie_from_wechat.py")
            return 2

    events = deque(maxlen=1)

    def on_result(res):
        events.append(res)
        log.info("%s：%s", "演练结果" if res.get("dry_run") else "最终结果", bot.short_json(res, 400))

    rc = bot.run_tomorrow(
        cfg, c, now_mode=now_mode, time_str=time_str, dry_run=args.dry_run,
        on_result=on_result,
    )
    log.info("daily_tomorrow 退出码 %s；结果=%s", rc,
             bot.short_json(events[-1] if events else {}, 300))
    return rc


if __name__ == "__main__":
    sys.exit(main())
