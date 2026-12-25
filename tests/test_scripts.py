#!/usr/bin/env python
# -*- coding: utf-8 -*-
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import bot
from tests.mock_server import MockServer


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


if __name__ == "__main__":
    unittest.main()
