#!/usr/bin/env python
# -*- coding: utf-8 -*-
import base64
import copy
import json
import sys
import threading
import time
import unittest
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import bot
import cookie_utils
import login_guard
import providers
from tests.mock_server import FIXTURE


def make_cfg(**overrides):
    # 旧协议回归测试显式选择 seat-lib profile；新版 ncu_zxsyy 的测试在
    # tests/test_zxsyy.py，默认配置本身也由那里断言。
    cfg = bot.normalise_config({"api": {"provider": "ncu"}})
    for k, v in overrides.items():
        cfg[k] = v
    return cfg


def fake_jwt(claims):
    def enc(obj):
        raw = json.dumps(obj, separators=(",", ":")).encode()
        return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()
    return f"{enc({'alg': 'none', 'typ': 'JWT'})}.{enc(claims)}.signature-not-verified"


class CookieAndConfigTests(unittest.TestCase):
    def test_raw_cookie_parsing_and_naive_comma_join(self):
        b = cookie_utils.parse_cookie_text(
            "Cookie: wechatSESS_ID=abc123; v=5.5, other=value==\n"
        )
        self.assertEqual([(r.name, r.value) for r in b.records],
                         [("wechatSESS_ID", "abc123"), ("v", "5.5"), ("other", "value==")])
        self.assertEqual(cookie_utils.cookie_header_from_bundle(b),
                         "wechatSESS_ID=abc123; v=5.5; other=value==")
        self.assertEqual(cookie_utils.extract_expiry(b)[1], "unknown")

    def test_comment_metadata_and_manual_config_override(self):
        future = time.time() + 7200
        iso = datetime.fromtimestamp(future).astimezone().isoformat(timespec="seconds")
        b = cookie_utils.parse_cookie_text(f"# expires_at={iso}\nCookie: wechatSESS_ID=x")
        exp, source = cookie_utils.extract_expiry(b)
        self.assertAlmostEqual(exp, future, delta=1.5)
        self.assertIn("expires_at", source)
        manual = future + 300
        exp, source = cookie_utils.extract_expiry(b, manual)
        self.assertAlmostEqual(exp, manual, delta=0.01)
        self.assertEqual(source, "config.cookie_expires_at")

    def test_netscape_cookie_expiry(self):
        exp = int(time.time() + 5000)
        text = (
            "# Netscape HTTP Cookie File\n"
            ".ncu.edu.cn\tTRUE\t/\tTRUE\t" + str(exp) + "\twechatSESS_ID\tabc\n"
            ".ncu.edu.cn\tTRUE\t/\tTRUE\t0\tv\t5.5\n"
        )
        b = cookie_utils.parse_cookie_text(text)
        self.assertTrue(b.is_netscape)
        self.assertEqual(len(b.records), 2)
        got, source = cookie_utils.extract_expiry(b)
        self.assertEqual(int(got), exp)
        self.assertEqual(source, "Netscape cookie 到期列")

    def test_memory_cookie_header_rejects_control_bytes(self):
        sys.path.insert(0, str(ROOT / "scripts"))
        import refresh_cookie_from_wechat as rcm
        good = "Hm_lvt_x=1; Authorization=abc.def.ghi"
        self.assertTrue(rcm.header_is_clean(good))
        self.assertFalse(rcm.header_is_clean(good.replace("=", "=\x00", 1)))
        self.assertFalse(rcm.header_is_clean(good + "\r\nInjected: x"))
        self.assertFalse(rcm.header_is_clean("badpart; Authorization=abc.def.ghi"))

    def test_jwt_expireAt_and_exp(self):
        exp_at = int(time.time() + 2000)
        b = cookie_utils.parse_cookie_text(
            "Authorization=" + fake_jwt({"expireAt": exp_at}) + "; v=5.5"
        )
        got, source = cookie_utils.extract_expiry(b)
        self.assertEqual(int(got), exp_at)
        self.assertIn("expireAt", source)
        exp = int(time.time() + 1000)
        b = cookie_utils.parse_cookie_text("token=" + fake_jwt({"exp": exp}))
        self.assertEqual(int(cookie_utils.extract_expiry(b)[0]), exp)

    def test_cookie_window_preflight(self):
        now = 1_800_000_000.0
        iso = datetime.fromtimestamp(now + 900).astimezone().isoformat()
        bundle = cookie_utils.parse_cookie_text(f"# expires_at={iso}\nwechatSESS_ID=x")
        cfg = make_cfg()
        ok, why, st = cookie_utils.check_cookie_window(
            bundle, cfg, target_ts=now + 1200, now_ts=now)
        self.assertFalse(ok)
        self.assertIn("抢座时间", why)
        ok, why, _ = cookie_utils.check_cookie_window(bundle, cfg, now_ts=now)
        self.assertTrue(ok)
        ok, why, _ = cookie_utils.check_cookie_window(bundle, cfg, now_ts=now + 700)
        self.assertFalse(ok)
        self.assertIn("过期", why)
        unknown = cookie_utils.parse_cookie_text("wechatSESS_ID=x")
        cfg["require_known_cookie_expiry"] = True
        ok, why, st = cookie_utils.check_cookie_window(unknown, cfg, now_ts=now)
        self.assertFalse(ok)
        self.assertEqual(st["source"], "unknown")

    def test_config_validation_and_provider_selects(self):
        cfg = make_cfg()
        p = providers.build_provider(cfg)
        self.assertEqual(p.key, "ncu")
        self.assertEqual(p.graphql_url, "https://seat-lib.ncu.edu.cn/index.php/graphql/")
        self.assertEqual(p.transport, "form")
        self.assertEqual(p.reserve_field, "reserveSeat")
        self.assertIn("reserveSeat(", p.operations["reserve"].document)
        with self.assertRaises(providers.ConfigError):
            providers.build_provider(make_cfg(api={"provider": "unknown"}))
        with self.assertRaises(providers.ConfigError):
            providers.build_provider(make_cfg(api={"provider": "ncu", "base_url": "http://example.com"}))
        with self.assertRaises(providers.ConfigError):
            providers.build_provider(make_cfg(api={"provider": "ncu", "transport": "xml"}))
        legacy = providers.build_provider(make_cfg(api={"provider": "traceint"}))
        self.assertEqual(legacy.transport, "json")
        self.assertEqual(legacy.reserve_field, "reserueSeat")
        self.assertIn("wechat.v2.traceint.com", legacy.base_url)
        switched = providers.build_provider(bot.normalise_config({"api": {"provider": "traceint"}}))
        self.assertEqual(switched.base_url, "https://wechat.v2.traceint.com")
        self.assertEqual(switched.transport, "json")
        with self.assertRaises(bot.ConfigError):
            bot.resolve_cookie_path(Path("C:/data"), make_cfg(cookie_file="../secret.txt"))
        with self.assertRaises(bot.ConfigError):
            bot.resolve_cookie_path(Path("C:/data"), make_cfg(cookie_file="C:/secret.txt"))
        self.assertEqual(bot.resolve_cookie_path(Path("C:/data"), make_cfg()),
                         Path("C:/data/cookie.txt").resolve())


class LoginGuardTests(unittest.TestCase):
    def test_only_daily_task_scripts_count_as_automatic(self):
        for script in ("daily_task_wrapper.py", "auto_refresh_login.py", "daily_tomorrow.py"):
            self.assertTrue(login_guard.command_invokes_auto_booking(
                ["pythonw.exe", "-I", rf"E:\lib_script\ncu-libseat\scripts\{script}"]))
        self.assertFalse(login_guard.command_invokes_auto_booking(
            ["pythonw.exe", "-I", r"E:\lib_script\ncu-libseat\server.py"]))
        self.assertFalse(login_guard.command_invokes_auto_booking(["notepad.exe", "notes.txt"]))
        self.assertFalse(login_guard.command_invokes_auto_booking(None))

    def test_manual_refresh_is_released_when_automatic_task_failed(self):
        running = lambda: True
        failed = lambda: False
        self.assertEqual(login_guard.manual_refresh_block_reason("16:39", running), "")
        self.assertIn("自动登录准备时段",
                      login_guard.manual_refresh_block_reason("16:45", failed))
        self.assertIn("正在运行",
                      login_guard.manual_refresh_block_reason("16:47", running))
        self.assertEqual(login_guard.manual_refresh_block_reason("16:47", failed), "")
        self.assertEqual(login_guard.manual_refresh_block_reason("17:05", running), "")


class SeatLogicTests(unittest.TestCase):
    def setUp(self):
        self.cfg = make_cfg()
        self.provider = providers.build_provider(self.cfg)
        self.seats = FIXTURE["data"]["userAuth"]["reserve"]["libs"][0]["lib_layout"]["seats"]

    def test_ncu_seat_semantics_from_official_frontend(self):
        by = {s["name"]: s for s in self.seats if s.get("type") == 1}
        self.assertTrue(providers.is_free(self.provider, by["A区-001"]))
        self.assertEqual(providers.seat_state(self.provider, by["A区-005"]), "mine")
        self.assertEqual(providers.seat_state(self.provider, by["A区-006"]), "away")
        self.assertEqual(providers.seat_state(self.provider, by["A区-007"]), "supervise")
        self.assertEqual(providers.seat_state(self.provider, by["A区-008"]), "occupied")
        furns = {s["type"]: providers.furniture_state(self.provider, s)
                 for s in self.seats if s.get("type") != 1}
        self.assertEqual(furns[3], "entrance")
        self.assertEqual(furns[4], "socket")
        self.assertFalse(providers.is_real_seat({"type": 8, "name": "书架"}))
        self.assertEqual(bot.seat_counts(self.seats, self.provider),
                         {"free": 4, "mine": 1, "away": 1, "supervise": 1, "occupied": 1})

    def test_legacy_semantics_stay_available(self):
        legacy = providers.build_provider(make_cfg(api={"provider": "traceint"}))
        s = {"type": 1, "name": "1", "key": "k", "seat_status": 1, "status": 1}
        self.assertEqual(providers.seat_state(legacy, s), "free")
        self.assertTrue(providers.is_free(legacy, s))
        s["seat_status"] = 2
        self.assertEqual(providers.seat_state(legacy, s), "away")

    def test_preference_order_is_strict_and_deduped(self):
        prefs = [
            {"mode": "names", "values": ["A区-006", "A区-002"]},
            {"mode": "regex", "pattern": r"^A区-00[134]$"},
            {"mode": "any"},
            {"mode": "regex", "pattern": "("},
        ]
        cands = bot.build_candidates(self.seats, prefs, self.provider)
        keys = [s["key"] for s in cands]
        self.assertEqual(len(keys), len(set(keys)))
        self.assertEqual(len(keys), 8)
        # Explicit preferences are STRICT priority order even if the first
        # seat currently looks occupied (it could be released at trigger time).
        self.assertEqual([s["name"] for s in cands[:6]],
                         ["A区-006", "A区-002", "A区-001", "A区-003", "A区-004", "A区-005"])
        self.assertEqual(cands[6]["name"], "A区-007")
        self.assertTrue(all(s["type"] == 1 for s in cands))

    def test_fix_seat_names(self):
        seats = [{"type": 1, "name": str(i), "key": f"k{i}"} for i in range(1, 182)]
        seats += [{"type": 1, "name": "undefined", "key": "u"},
                  {"type": 1, "name": "183", "key": "x"}]
        bot.fix_seat_names(seats)
        self.assertEqual(seats[181]["name"], "182")


class ResponseAndGrabTests(unittest.TestCase):
    def setUp(self):
        self.provider = providers.build_provider(make_cfg())
        self.seats = FIXTURE["data"]["userAuth"]["reserve"]["libs"][0]["lib_layout"]["seats"]
        self.cfg = make_cfg(lib_id=101, max_attempts=4, dry_run_fail_first=1,
                            attempt_delay_ms=[0, 0])

    def test_classify_reserve(self):
        ok = {"code": 0, "msg": "", "data": {"userAuth": {"reserve": {"reserveSeat": True}}}}
        self.assertEqual(bot.classify_reserve(ok, "reserveSeat")[0], "success")
        no_code = {"data": {"userAuth": {"reserve": {"reserveSeat": True}}}}
        self.assertEqual(bot.classify_reserve(no_code, "reserveSeat")[0], "success")
        false_val = {"code": 0, "data": {"userAuth": {"reserve": {"reserveSeat": False}}}}
        self.assertEqual(bot.classify_reserve(false_val, "reserveSeat")[0], "rejected")
        self.assertEqual(bot.classify_reserve({"code": 1000, "msg": "x"}, "reserveSeat")[0], "captcha")
        self.assertEqual(bot.classify_reserve({"errors": [{"code": 40001}]}, "reserveSeat")[0], "cookie")
        self.assertEqual(bot.classify_reserve({"errors": [{"code": -1, "network": True}]}, "reserveSeat")[0], "network")
        self.assertEqual(bot.err_code({"errors": [{"msg": "no code"}]}), -1)

    def test_redaction_removes_secrets(self):
        s = bot.short_json({"getSToken": "SECRET_TOKEN", "nested": {"cookie": "SECRET_COOKIE", "ok": 1}})
        self.assertNotIn("SECRET_TOKEN", s)
        self.assertNotIn("SECRET_COOKIE", s)
        self.assertIn("[redacted]", s)

    def test_dry_run_grab_never_calls_reserve_and_degrades(self):
        class FailOnWrite:
            provider = self.provider

            def reserve(self, *_a, **_k):
                raise AssertionError("dry-run called reserve()")

            def my_reserve(self):
                raise AssertionError("dry-run called my_reserve()")

        cands = bot.build_candidates(self.seats, [{"mode": "any"}], self.provider)
        events = []
        rc = bot.do_grab(self.cfg, FailOnWrite(), cands, "unit dry", on_result=events.append,
                         dry_run=True, sleep_fn=lambda _s: None)
        self.assertEqual(rc, 0)
        self.assertEqual(events[-1]["seat"], "A区-002")
        self.assertTrue(events[-1]["ok"])
        self.assertTrue(events[-1]["dry_run"])
        self.assertTrue(events[-1]["simulated"])
        self.assertIn("未提交", events[-1]["message"])

    def test_dry_run_all_simulated_busy_does_not_write(self):
        class FailOnWrite:
            provider = self.provider

            def reserve(self, *_a, **_k):
                raise AssertionError("dry-run called reserve()")

            def my_reserve(self):
                raise AssertionError("dry-run called my_reserve()")

        cfg = copy.deepcopy(self.cfg)
        cfg["max_attempts"] = 1
        cands = bot.build_candidates(self.seats, [{"mode": "any"}], self.provider)
        events = []
        rc = bot.do_grab(cfg, FailOnWrite(), cands, "unit dry-fail",
                         on_result=events.append, dry_run=True, sleep_fn=lambda _s: None)
        self.assertEqual(rc, 1)
        self.assertFalse(events[-1]["ok"])
        self.assertTrue(events[-1]["dry_run"])
        self.assertEqual(events[-1]["reason"], "no_seat")

    def test_captcha_stops_immediately(self):
        class CaptchaClient:
            provider = self.provider

            def __init__(self):
                self.calls = 0

            def reserve(self, *_a, **_k):
                self.calls += 1
                return {"code": 1000, "msg": "请输入验证码"}

        c = CaptchaClient()
        cands = bot.build_candidates(self.seats, [{"mode": "any"}], self.provider)
        events = []
        rc = bot.do_grab(self.cfg, c, cands, "unit captcha", on_result=events.append,
                         dry_run=False, sleep_fn=lambda _s: None)
        self.assertEqual(rc, 3)
        self.assertEqual(c.calls, 1)
        self.assertEqual(events[-1]["reason"], "captcha")

    def test_network_error_after_write_is_indeterminate_and_never_retried(self):
        class NetworkClient:
            provider = self.provider

            def __init__(self):
                self.calls = 0

            def reserve(self, *_a, **_k):
                self.calls += 1
                return {"errors": [{"msg": "ReadTimeout", "code": -1, "network": True}]}

        c = NetworkClient()
        cands = bot.build_candidates(self.seats, [{"mode": "any"}], self.provider)
        events = []
        rc = bot.do_grab(self.cfg, c, cands, "unit timeout", on_result=events.append,
                         dry_run=False, sleep_fn=lambda _s: None)
        self.assertEqual(rc, 1)
        self.assertEqual(c.calls, 1)
        self.assertEqual(events[-1]["reason"], "network")
        self.assertIn("结果未知", events[-1]["message"])

    def test_wait_until_uses_injected_clock_and_honours_stop(self):
        now = [100.0]
        def clock():
            return now[0]
        def sleep(sec):
            now[0] += sec
        bot.wait_until(100.5, clock=clock, sleep=sleep)
        self.assertAlmostEqual(now[0], 100.5, delta=0.002)
        ev = threading.Event()
        ev.set()
        with self.assertRaises(InterruptedError):
            bot.wait_until(200.0, stop=ev, clock=clock, sleep=sleep)

    def test_parse_time(self):
        self.assertEqual(bot.parse_time("5:00").hour, 5)
        self.assertEqual(bot.parse_time("05:00:01").second, 1)
        with self.assertRaises(ValueError):
            bot.parse_time("25:00")

    def test_classify_prereserve(self):
        ok = {"code": 0, "msg": "", "data": {"userAuth": {"prereserve": {"save": True}}}}
        self.assertEqual(bot.classify_prereserve(ok)[0], "success")
        self.assertEqual(bot.classify_prereserve({"code": 40006, "msg": "排队"})[0], "queue")
        self.assertEqual(bot.classify_prereserve({"code": 1000})[0], "captcha")
        self.assertEqual(bot.classify_prereserve({"errors": [{"code": 40001}]})[0], "cookie")
        self.assertEqual(bot.classify_prereserve({"errors": [{"code": -1, "network": True}]})[0], "network")
        false_val = {"code": 0, "data": {"userAuth": {"prereserve": {"save": False}}}}
        self.assertEqual(bot.classify_prereserve(false_val)[0], "rejected")

    def test_tomorrow_dry_run_never_calls_save(self):
        class FailOnWrite:
            provider = self.provider

            def prereserve_save(self, *_a, **_k):
                raise AssertionError("dry-run called prereserve_save()")

            def prereserve_status(self):
                raise AssertionError("dry-run called prereserve_status()")

        cands = bot.build_candidates(self.seats, [{"mode": "any"}], self.provider)
        events = []
        rc = bot.do_prereserve(self.cfg, FailOnWrite(), 101, cands, "dry tomorrow",
                               on_result=events.append, dry_run=True, sleep_fn=lambda _s: None)
        self.assertEqual(rc, 0)
        self.assertEqual(events[-1]["seat"], "A区-002")
        self.assertTrue(events[-1]["dry_run"])
        self.assertIn("未提交明日预约", events[-1]["message"])

    def test_prereserve_40006_queues_then_retries_same_seat(self):
        class QClient:
            provider = self.provider

            def __init__(self):
                self.saved = []
                self.queues = 0
                self.status_calls = 0

            def prereserve_save(self, _lib_id, key):
                self.saved.append(key)
                if len(self.saved) == 1:
                    return {"code": 40006, "msg": "当前选座需要先排队"}
                return {"code": 0, "data": {"userAuth": {"prereserve": {"save": True}}}}

            def prereserve_queue(self, **_kw):
                self.queues += 1
                return {"ok": True, "reason": "ready", "message": "排队成功"}

            def prereserve_status(self):
                self.status_calls += 1
                return {"code": 0, "data": {"userAuth": {"prereserve": {"prereserve": {
                    "day": "2026-12-26", "seat_name": "A区-001", "seat_key": "A001",
                }}}}}

        c = QClient()
        cands = bot.build_candidates(self.seats, [{"mode": "any"}], self.provider)
        events = []
        rc = bot.do_prereserve(self.cfg, c, 101, cands, "queue test", on_result=events.append,
                               dry_run=False, sleep_fn=lambda _s: None)
        self.assertEqual(rc, 0)
        self.assertEqual(c.queues, 1)
        self.assertEqual(c.saved, ["A001", "A001"])
        self.assertEqual(c.status_calls, 1)
        self.assertEqual(events[-1]["seat"], "A区-001")
        self.assertIn("明日预约成功", events[-1]["message"])

    def test_prereserve_rejected_seat_degrades_to_next(self):
        class BusyFirst:
            provider = self.provider

            def __init__(self):
                self.saved = []

            def prereserve_save(self, _lib_id, key):
                self.saved.append(key)
                if len(self.saved) == 1:
                    return {"code": 409, "msg": "该座位已被占用"}
                return {"code": 0, "data": {"userAuth": {"prereserve": {"save": True}}}}

            def prereserve_status(self):
                return {"code": 0, "data": {"userAuth": {"prereserve": {"prereserve": {
                    "day": "2026-12-26", "seat_name": "A区-002", "seat_key": "A002",
                }}}}}

        c = BusyFirst()
        cands = bot.build_candidates(self.seats, [{"mode": "any"}], self.provider)
        events = []
        rc = bot.do_prereserve(self.cfg, c, 101, cands, "degrade test",
                               on_result=events.append, dry_run=False, sleep_fn=lambda _s: None)
        self.assertEqual(rc, 0)
        self.assertEqual(c.saved, ["A001", "A002"])
        self.assertEqual(events[-1]["seat"], "A区-002")


if __name__ == "__main__":
    unittest.main()
