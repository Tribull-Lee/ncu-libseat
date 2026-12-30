#!/usr/bin/env python
# -*- coding: utf-8 -*-
import json
import os
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import bot
from tests.mock_server import MockServer

sys.path.insert(0, str(ROOT / "scripts"))
import auto_refresh_login as arl  # noqa: E402
import daily_task_wrapper as dtw  # noqa: E402


class ScriptSmokeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mock = MockServer().start()

    @classmethod
    def tearDownClass(cls):
        cls.mock.stop()

    def setUp(self):
        self.mock.state.reset()
        self.tmp = tempfile.TemporaryDirectory(prefix="ncu-script-test-")
        self.addCleanup(self.tmp.cleanup)
        self.d = Path(self.tmp.name)
        cfg = bot.normalise_config({
            "api": {"provider": "ncu", "base_url": self.mock.url, "transport": "form",
                    "use_system_proxy": False, "verify_tls": False},
            "lib_id": 101, "lib_type": 0, "trigger_time": "05:00:00",
            "attempt_delay_ms": [0, 0], "dry_run_fail_first": 1,
        })
        (self.d / "config.json").write_text(json.dumps(cfg, ensure_ascii=False), encoding="utf-8")
        (self.d / "cookie.txt").write_text("wechatSESS_ID=valid-session", encoding="utf-8")
        self.env = os.environ.copy()
        self.env["PYTHONIOENCODING"] = "utf-8"
        self.env["PYTHONUTF8"] = "1"

    def test_verify_script_prints_at_least_three_free_seats_and_never_writes(self):
        p = subprocess.run(
            [sys.executable, "-I", str(ROOT / "scripts" / "verify_ncu.py"),
             "--config", str(self.d / "config.json")],
            cwd=str(ROOT), env=self.env, capture_output=True, text=True, encoding="utf-8", timeout=20,
        )
        self.assertEqual(p.returncode, 0, p.stdout + "\n" + p.stderr)
        out = p.stdout
        self.assertIn("登录有效：测试同学", out)
        self.assertIn("前湖校区", out)
        self.assertIn("前湖中心馆（测试夹具）", out)
        self.assertIn("A区-001", out)
        self.assertIn("A区-002", out)
        self.assertIn("A区-003", out)
        self.assertNotIn("A区-005  key", out)
        self.assertIn("验证通过", out)
        self.assertNotIn("reserveSeat", [x["operation"] for x in self.mock.state.requests])

    def test_cli_dry_run_now_never_mutates(self):
        p = subprocess.run(
            [sys.executable, "-I", str(ROOT / "bot.py"),
             "--config", str(self.d / "config.json"), "--now", "--dry-run"],
            cwd=str(ROOT), env=self.env, capture_output=True, text=True, encoding="utf-8", timeout=20,
        )
        self.assertEqual(p.returncode, 0, p.stdout + "\n" + p.stderr)
        out = p.stdout + p.stderr
        self.assertIn("演练", out)
        self.assertIn("未发送 reservation mutation", out)
        self.assertEqual(self.mock.state.reserve_calls, 0)

    def test_verify_script_list_mode(self):
        p = subprocess.run(
            [sys.executable, "-I", str(ROOT / "scripts" / "verify_ncu.py"),
             "--config", str(self.d / "config.json"), "--list"],
            cwd=str(ROOT), env=self.env, capture_output=True, text=True, encoding="utf-8", timeout=20,
        )
        self.assertEqual(p.returncode, 0, p.stdout + "\n" + p.stderr)
        self.assertIn("lib_id=101", p.stdout)
        self.assertIn("lib_id=201", p.stdout)
        self.assertIn("东湖校区", p.stdout)

    def test_cli_tomorrow_dry_run_uses_prereserve_layout_but_never_saves(self):
        p = subprocess.run(
            [sys.executable, "-I", str(ROOT / "bot.py"),
             "--config", str(self.d / "config.json"), "--tomorrow", "--now", "--dry-run"],
            cwd=str(ROOT), env=self.env, capture_output=True, text=True, encoding="utf-8", timeout=20,
        )
        self.assertEqual(p.returncode, 0, p.stdout + "\n" + p.stderr)
        out = p.stdout + p.stderr
        self.assertIn("开始明日预约", out)
        self.assertIn("未发送 save mutation", out)
        self.assertEqual(self.mock.state.pre_reserve_calls, 0)
        self.assertTrue(any(x["operation"] == "libLayout" and "prereserve" in x["query"]
                            for x in self.mock.state.requests))


class LoginRefreshHelperTests(unittest.TestCase):
    def test_explicit_wechat_path_is_used(self):
        with tempfile.TemporaryDirectory(prefix="ncu-wechat-test-") as td:
            exe = Path(td) / "Weixin.exe"
            exe.write_bytes(b"fake")
            self.assertEqual(Path(arl.find_wechat_exe({"wechat_exe": str(exe)})), exe)

    def test_closed_wechat_is_launched_then_window_is_awaited(self):
        with tempfile.TemporaryDirectory(prefix="ncu-wechat-test-") as td:
            exe = Path(td) / "Weixin.exe"
            exe.write_bytes(b"fake")
            with patch.object(arl, "find_wechat_hwnd",
                              side_effect=[arl.RefreshError("no window"), 4321]), \
                    patch.object(arl, "_wechat_main_process_running", return_value=False), \
                    patch.object(arl, "find_wechat_exe", return_value=exe), \
                    patch.object(arl.subprocess, "Popen") as popen:
                self.assertEqual(
                    arl.ensure_wechat_window({"wechat_exe": str(exe)}, start_timeout=1.5),
                    4321,
                )
                popen.assert_called_once()
                self.assertEqual(popen.call_args.args[0], [str(exe)])

    def test_seat_entry_falls_back_to_ocr_when_uia_misses(self):
        point = (12, 34, "座位预约", (0, 0, 100, 100))
        with patch.object(arl, "find_any_control", return_value=None), \
                patch.object(arl, "_ocr_find_wechat_text", return_value=point) as ocr:
            self.assertEqual(arl.find_seat_entry(allow_ocr=True), ("ocr", point))
            ocr.assert_called_once_with("座位预约", allow_extra=True)
        with patch.object(arl, "find_any_control", return_value=None), \
                patch.object(arl, "_ocr_find_wechat_text") as ocr:
            self.assertIsNone(arl.find_seat_entry(allow_ocr=False))
            ocr.assert_not_called()

    def test_failure_capture_is_local_and_keeps_only_recent_files(self):
        with tempfile.TemporaryDirectory(prefix="ncu-login-shot-") as td:
            base = Path(td)
            logs = base / "logs"
            logs.mkdir()
            for i in range(12):
                (logs / f"login-refresh-fail-old-{i}.png").write_bytes(b"old")
            with patch.object(arl, "_wechat_window_handles", return_value=[]), \
                    patch.object(arl, "log_wechat_window_state"):
                arl.capture_failure_screenshot(base)
            self.assertEqual(len(list(logs.glob("login-refresh-fail-*.png"))), 9)

    def test_scheduled_failure_sends_push_and_local_popup(self):
        with patch.object(bot, "read_config", return_value={"login_refresh_failure_popup": True}), \
                patch.object(bot, "notify") as notify, \
                patch.object(dtw, "_spawn_failure_popup") as popup:
            dtw.notify_refresh_failure()
            notify.assert_called_once()
            popup.assert_called_once()
        with patch.object(bot, "read_config", return_value={"login_refresh_failure_popup": False}), \
                patch.object(bot, "notify") as notify, \
                patch.object(dtw, "_spawn_failure_popup") as popup:
            dtw.notify_refresh_failure()
            notify.assert_called_once()
            popup.assert_not_called()


if __name__ == "__main__":
    unittest.main()
