#!/usr/bin/env python
# -*- coding: utf-8 -*-
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import bot
from tests.mock_server import MockServer


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


class RunningApp:
    def __init__(self, mock, *, overrides=None, cookie="wechatSESS_ID=valid-session"):
        self.mock = mock
        self.mock.state.reset()
        self.mock.state.cookie = cookie
        self.tmp = tempfile.TemporaryDirectory(prefix="ncu-libseat-test-")
        self.data = Path(self.tmp.name)
        self.port = free_port()
        self.url = f"http://127.0.0.1:{self.port}"
        self.proc = None
        self.log = None
        cfg = bot.normalise_config({
            "api": {
                "provider": "ncu", "base_url": mock.url, "transport": "form",
                "use_system_proxy": False, "verify_tls": False,
            },
            # Legacy tests below exercise today's reserveSeat flow explicitly;
            # production/UI default is now "tomorrow".
            "booking_mode": "today",
            "lib_id": 101, "lib_type": 0, "max_attempts": 5,
            "attempt_delay_ms": [0, 0], "dry_run_fail_first": 1,
            "prefetch_seconds": 30, "advance_ms": 0,
        })
        cfg.update(overrides or {})
        (self.data / "config.json").write_text(
            json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        (self.data / "cookie.txt").write_text(cookie, encoding="utf-8")
        self.session = requests.Session()
        self.session.trust_env = False

    def start(self):
        env = os.environ.copy()
        env.update({
            "LIBSEAT_DATA_DIR": str(self.data), "LIBSEAT_PORT": str(self.port),
            "LIBSEAT_NO_BROWSER": "1", "PYTHONIOENCODING": "utf-8",
        })
        self.log = open(self.data / "test-server.log", "w", encoding="utf-8")
        self.proc = subprocess.Popen(
            [sys.executable, "-I", str(ROOT / "server.py")], cwd=str(ROOT), env=env,
            stdout=self.log, stderr=subprocess.STDOUT,
        )
        deadline = time.time() + 10
        while time.time() < deadline:
            if self.proc.poll() is not None:
                self.log.flush()
                raise RuntimeError("server exited early:\n" + (self.data / "test-server.log").read_text(encoding="utf-8"))
            try:
                r = self.session.get(self.url + "/api/state", timeout=0.4)
                if r.status_code == 200 and "seq" in r.json():
                    return self
            except Exception:
                time.sleep(0.05)
        raise RuntimeError("server did not start in time")

    def get_state(self):
        r = self.session.get(self.url + "/api/state", timeout=5)
        r.raise_for_status()
        return r.json()

    def post(self, path, body):
        return self.session.post(self.url + path, json=body, timeout=10)

    def wait_result(self, timeout=12):
        deadline = time.time() + timeout
        last = None
        while time.time() < deadline:
            last = self.get_state()
            if not last.get("busy") and last.get("result") is not None:
                return last
            time.sleep(0.08)
        raise AssertionError(f"worker did not finish; last phase={last and last.get('phase')} logs={last and last.get('logs')}")

    def stop(self):
        try:
            if self.proc is not None and self.proc.poll() is None:
                self.proc.terminate()
                try:
                    self.proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    self.proc.kill()
                    self.proc.wait(timeout=3)
        finally:
            if self.log:
                self.log.close()
            self.tmp.cleanup()


class ServerEndToEndTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mock = MockServer().start()

    @classmethod
    def tearDownClass(cls):
        cls.mock.stop()

    def app(self, **kwargs):
        a = RunningApp(self.mock, **kwargs).start()
        self.addCleanup(a.stop)
        return a

    def test_security_headers_host_origin_content_type_and_state_privacy(self):
        app = self.app()
        r = app.session.get(app.url + "/", timeout=5)
        self.assertEqual(r.status_code, 200)
        self.assertIn("演练（不提交）", r.text)
        self.assertIn("本次点选", r.text)
        self.assertIn("default-src 'self'", r.headers.get("Content-Security-Policy", ""))
        self.assertEqual(r.headers.get("X-Frame-Options"), "DENY")
        st = app.get_state()
        self.assertEqual(st["api"]["provider"], "ncu")
        self.assertEqual(st["api"]["base_url"], self.mock.url)
        self.assertTrue(st["has_cookie"])
        self.assertNotIn("valid-session", json.dumps(st))
        self.assertNotIn("wechatSESS_ID", json.dumps(st))

        bad_origin = app.session.post(
            app.url + "/api/stop", json={}, headers={"Origin": "http://evil.example"}, timeout=5
        )
        self.assertEqual(bad_origin.status_code, 403)
        bad_ctype = app.session.post(
            app.url + "/api/stop", data="{}", headers={"Content-Type": "text/plain"}, timeout=5
        )
        self.assertEqual(bad_ctype.status_code, 415)
        bad_host = app.session.get(app.url + "/api/state", headers={"Host": "evil.example"}, timeout=5)
        self.assertEqual(bad_host.status_code, 403)
        self.assertEqual(app.session.options(app.url + "/api/stop", timeout=5).status_code, 405)
        traversal = app.post("/api/config", {"cookie_file": "../outside.txt"})
        self.assertEqual(traversal.status_code, 400)
        self.assertIn("cookie_file", traversal.json()["error"])

    def test_seat_preferences_keep_groups_and_cap_at_30_seats(self):
        app = self.app()
        saved = app.post("/api/config", {
            "seat_preferences": [
                {"mode": "names", "values": ["A", "B", "C"]},
                {"mode": "names", "values": ["D", "E"]},
                {"mode": "any"},
            ],
        })
        self.assertEqual(saved.status_code, 200, saved.text)
        prefs = saved.json()["config"]["seat_preferences"]
        self.assertEqual(prefs, [
            {"mode": "names", "values": ["A", "B", "C"]},
            {"mode": "names", "values": ["D", "E"]},
            {"mode": "any"},
        ])
        too_many = app.post("/api/config", {
            "seat_preferences": [{"mode": "names", "values": [f"S{i}" for i in range(31)]}],
        })
        self.assertNotEqual(too_many.status_code, 200)
        self.assertIn("最多 30", too_many.text)

    def test_readonly_apis_and_dry_run_never_mutates(self):
        app = self.app()
        check = app.post("/api/check", {})
        self.assertEqual(check.status_code, 200)
        self.assertTrue(check.json()["login"]["ok"])
        self.assertEqual(check.json()["login"]["name"], "测试同学")

        libs = app.post("/api/libs", {})
        self.assertEqual(libs.status_code, 200)
        data = libs.json()["libs"]
        self.assertEqual([x["lib_id"] for x in data], [101, 201])
        self.assertEqual(data[0]["group_name"], "前湖校区")
        self.assertEqual(data[0]["seats_has"], 4)
        self.assertEqual(data[1]["group_name"], "东湖校区")

        sm = app.post("/api/seatmap", {"lib_id": 101, "lib_type": 0})
        self.assertEqual(sm.status_code, 200)
        j = sm.json()
        self.assertEqual(j["status_counts"], {"free": 4, "mine": 1, "away": 1, "supervise": 1, "occupied": 1})
        self.assertEqual(j["seats_left"], 4)
        self.assertEqual(j["total"], 8)
        by_name = {s["name"]: s for s in j["seats"] if s["seat"]}
        self.assertEqual(by_name["A区-005"]["state"], "mine")
        self.assertEqual(by_name["A区-006"]["state"], "away")
        self.assertEqual(by_name["A区-007"]["state"], "supervise")
        furns = {s["type"]: s["state"] for s in j["seats"] if not s["seat"]}
        self.assertEqual(furns[4], "socket")
        self.assertEqual(furns[5], "lock")

        lay = app.post("/api/layout", {"lib_id": 101, "lib_type": 0, "seat_preferences": [{"mode": "any"}]})
        self.assertEqual(lay.status_code, 200)
        self.assertEqual(lay.json()["candidates"], 8)
        self.assertEqual(lay.json()["status_counts"], j["status_counts"])
        rules = app.post("/api/rules", {"lib_id": 101})
        self.assertEqual(rules.status_code, 200)
        self.assertEqual(rules.json()["rule"]["lib_validate_time"], 30)

        self.mock.state.reset()
        started = app.post("/api/start", {
            "lib_id": 101, "lib_type": 0, "time": "05:00:00", "now": True, "dry_run": True,
            "seat_preferences": [{"mode": "any"}], "max_attempts": 5,
            "advance_ms": 0, "prefetch_seconds": 0,
        })
        self.assertEqual(started.status_code, 200, started.text)
        st = app.wait_result()
        self.assertEqual(st["phase"], "done")
        res = st["result"]
        self.assertTrue(res["ok"])
        self.assertTrue(res["dry_run"])
        self.assertTrue(res["simulated"])
        self.assertEqual(res["seat"], "A区-002")  # A001 simulated busy -> A002 simulated ok
        self.assertIn("未提交", res["message"])
        self.assertEqual(st["history"], [])
        ops = [x["operation"] for x in self.mock.state.requests]
        self.assertNotIn("reserveSeat", ops)
        self.assertEqual(self.mock.state.reserve_calls, 0)
        logs = "\n".join(x["msg"] for x in st["logs"])
        self.assertIn("模拟占用", logs)
        self.assertIn("模拟成功", logs)

    def test_real_now_flow_uses_reserveSeat_and_rechecks(self):
        app = self.app()
        self.mock.state.reserve_behavior = "busy_first_then_ok"
        self.mock.state.reset()
        started = app.post("/api/start", {
            "lib_id": 101, "lib_type": 0, "time": "05:00:00", "now": True, "dry_run": False,
            "seat_preferences": [{"mode": "any"}], "max_attempts": 5,
            "advance_ms": 0, "prefetch_seconds": 0,
        })
        self.assertEqual(started.status_code, 200, started.text)
        st = app.wait_result()
        self.assertEqual(st["phase"], "done")
        self.assertTrue(st["result"]["ok"])
        self.assertFalse(st["result"]["dry_run"])
        self.assertEqual(st["result"]["seat"], "A区-002")
        self.assertEqual(self.mock.state.reserve_calls, 2)
        self.assertEqual(self.mock.state.last_reserved["seatKey"], "A002")
        self.assertEqual(self.mock.state.last_reserved["captchaCode"], "")
        ops = [x["operation"] for x in self.mock.state.requests]
        self.assertEqual(ops.count("reserveSeat"), 2)
        self.assertGreaterEqual(ops.count("reserve"), 1)  # readonly post-success verify
        self.assertEqual(len(st["history"]), 1)
        self.assertTrue(st["history"][0]["ok"])

    def test_cookie_expiring_soon_is_rejected_before_any_network_write(self):
        soon = time.time() + 60
        app = self.app(overrides={"cookie_expires_at": str(int(soon)), "cookie_expiry_margin_seconds": 300})
        self.mock.state.reset()
        r = app.post("/api/start", {
            "lib_id": 101, "lib_type": 0, "time": "05:00:00", "now": True, "dry_run": False,
            "seat_preferences": [{"mode": "any"}],
        })
        self.assertEqual(r.status_code, 400)
        self.assertIn("过期", r.json()["error"])
        self.assertEqual(self.mock.state.reserve_calls, 0)
        # Allowing the dry run is intentional: it is read-only and still checks login.
        r2 = app.post("/api/start", {
            "lib_id": 101, "lib_type": 0, "time": "05:00:00", "now": True, "dry_run": True,
            "seat_preferences": [{"mode": "any"}],
        })
        self.assertEqual(r2.status_code, 200, r2.text)
        st = app.wait_result()
        self.assertTrue(st["result"]["dry_run"])
        self.assertEqual(self.mock.state.reserve_calls, 0)

    def test_timed_dry_run_waits_for_countdown_then_prefetches_and_degrades(self):
        now = datetime.now()
        target = (now + timedelta(seconds=4)).replace(microsecond=0)
        if target.date() != now.date():
            self.skipTest("near midnight; timed schedule test would cross date boundary")
        app = self.app(overrides={"prefetch_seconds": 60})
        self.mock.state.reset()
        started = app.post("/api/start", {
            "lib_id": 101, "lib_type": 0, "time": target.strftime("%H:%M:%S"),
            "now": False, "dry_run": True, "seat_preferences": [{"mode": "any"}],
            "max_attempts": 5, "advance_ms": 0, "prefetch_seconds": 1,
        })
        self.assertEqual(started.status_code, 200, started.text)
        waiting = None
        for _ in range(30):
            s = app.get_state()
            if s["phase"] == "waiting":
                waiting = s
                break
            if not s["busy"]:
                break
            time.sleep(0.05)
        self.assertIsNotNone(waiting, "did not observe waiting phase")
        self.assertIsNotNone(waiting["countdown_end"])
        self.assertAlmostEqual(waiting["countdown_end"], target.timestamp(), delta=1.5)
        st = app.wait_result(timeout=12)
        self.assertEqual(st["phase"], "done")
        self.assertTrue(st["result"]["ok"])
        self.assertTrue(st["result"]["dry_run"])
        self.assertEqual(self.mock.state.reserve_calls, 0)
        texts = [x["msg"] for x in st["logs"]]
        self.assertTrue(any("等待至" in x for x in texts))
        self.assertTrue(any("获取座位图" in x for x in texts))
        self.assertTrue(any("模拟占用" in x for x in texts))
        self.assertTrue(any("模拟成功" in x for x in texts))
        # The prefetch layout call must occur before the target, not at/after it.
        layout_reqs = [x for x in self.mock.state.requests if x["operation"] == "libLayout"]
        self.assertTrue(layout_reqs)
        self.assertLess(layout_reqs[0]["at"], target.timestamp())

    def test_tomorrow_mode_default_ui_apis_and_dry_run_use_prereserve_not_reserve(self):
        app = self.app(overrides={"booking_mode": "tomorrow", "dry_run_fail_first": 0})
        self.mock.state.reset()
        libs = app.post("/api/libs", {})
        self.assertEqual(libs.status_code, 200, libs.text)
        self.assertEqual(libs.json()["mode"], "tomorrow")
        self.assertEqual(libs.json()["libs"][0]["seats_has"], "8")
        self.assertEqual(libs.json()["libs"][0]["mode"], "tomorrow")
        sm = app.post("/api/seatmap", {"lib_id": 101, "lib_type": 0})
        self.assertEqual(sm.status_code, 200, sm.text)
        self.assertEqual(sm.json()["mode"], "tomorrow")
        started = app.post("/api/start", {
            "lib_id": 101, "lib_type": 0, "now": True, "dry_run": True,
            "seat_preferences": [{"mode": "names", "values": ["A区-006", "A区-002"]}],
            "max_attempts": 5, "advance_ms": 0, "prefetch_seconds": 0,
        })
        self.assertEqual(started.status_code, 200, started.text)
        st = app.wait_result()
        self.assertEqual(st["phase"], "done")
        self.assertTrue(st["result"]["dry_run"])
        self.assertEqual(st["result"]["seat"], "A区-006")  # priority is strict even for a non-free seat
        self.assertEqual(self.mock.state.reserve_calls, 0)
        self.assertEqual(self.mock.state.pre_reserve_calls, 0)
        self.assertTrue(any(x["operation"] == "libLayout" and "prereserve" in x["query"]
                            for x in self.mock.state.requests))
        texts = [x["msg"] for x in st["logs"]]
        self.assertTrue(any("明日座位图" in x for x in texts))
        saved = app.post("/api/config", {
            "booking_mode": "tomorrow", "tomorrow_trigger_time": "17:00:00",
            "tomorrow_advance_ms": 0,
        })
        self.assertEqual(saved.status_code, 200, saved.text)
        self.assertEqual(saved.json()["config"]["booking_mode"], "tomorrow")
        self.assertEqual(saved.json()["config"]["tomorrow_advance_ms"], 0)

    def test_tomorrow_real_now_flow_saves_then_verifies(self):
        app = self.app(overrides={"booking_mode": "tomorrow", "tomorrow_trigger_time": "00:00:00"})
        self.mock.state.pre_behavior = "busy_first_then_ok"
        self.mock.state.reset()
        started = app.post("/api/start", {
            "lib_id": 101, "lib_type": 0, "time": "00:00:00", "now": True, "dry_run": False,
            "seat_preferences": [{"mode": "any"}], "max_attempts": 5,
            "advance_ms": 0, "prefetch_seconds": 0,
        })
        self.assertEqual(started.status_code, 200, started.text)
        st = app.wait_result()
        self.assertEqual(st["phase"], "done")
        self.assertTrue(st["result"]["ok"])
        self.assertFalse(st["result"]["dry_run"])
        self.assertEqual(st["result"]["seat"], "A区-002")
        self.assertEqual(self.mock.state.pre_reserve_calls, 2)
        self.assertEqual(self.mock.state.reserve_calls, 0)
        self.assertEqual(self.mock.state.pre_last_reserved["seatKey"], "A002")
        ops = [x["operation"] for x in self.mock.state.requests]
        self.assertEqual(ops.count("save"), 2)
        self.assertGreaterEqual(ops.count("prereserve"), 1)


if __name__ == "__main__":
    unittest.main()
