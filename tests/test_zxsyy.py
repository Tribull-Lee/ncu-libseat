#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Contract tests for the 2027 掌上南大 (zxsyy) REST seat system.

These tests are local only and never touch the school APIs.  The protocol
shapes come from the live read-only probe on 2027-01-01:
  /library-build/options, /library-space/getVirtualTable,
  /library-seat-design/{id}, /library-space/getSpaceSeats,
  /library-reservation/myRes and /library-reservation/yuyue (frontend call).
"""
import copy
import json
import sys
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import bot  # noqa: E402
import providers  # noqa: E402
import session_utils  # noqa: E402


class SessionTests(unittest.TestCase):
    def test_session_roundtrip_and_ms_expiry(self):
        now = 1_800_000_000.0
        rec = {"token": "A1b2C3d4E5f6G7h8I9j0", "expirationTime": int((now + 3600) * 1000)}
        text = session_utils.serialize_session(rec)
        parsed = session_utils.parse_session_text(text)
        self.assertEqual(parsed, rec)
        self.assertTrue(session_utils.check_session_window(parsed, {}, now=now)[0])
        st = session_utils.session_status(parsed, {}, now=now)
        self.assertTrue(st["known"])
        self.assertEqual(st["expires_at"], now + 3600)
        self.assertAlmostEqual(st["expires_in"], 3600, places=3)

    def test_session_rejects_bad_shapes_and_path_escape(self):
        with self.assertRaises(ValueError):
            session_utils.parse_session_text("")
        with self.assertRaises(ValueError):
            session_utils.parse_session_text("has space")
        with self.assertRaises(ValueError):
            session_utils.parse_session_text('{"token":"abcdefgh","expirationTime":"soon"}')
        with self.assertRaises(ValueError):
            session_utils.resolve_session_path(Path("C:/data"), {"session_file": "../x.json"})
        with self.assertRaises(ValueError):
            session_utils.resolve_session_path(Path("C:/data"), {"session_file": "C:/x.json"})
        self.assertEqual(session_utils.resolve_session_path(Path("C:/data"), {"session_file": "a.json"}),
                         Path("C:/data/a.json").resolve())

    def test_target_window_requires_margin(self):
        now = 1_800_000_000.0
        rec = {"token": "A1b2C3d4E5f6G7h8I9j0", "expirationTime": int((now + 600) * 1000)}
        cfg = {"cookie_expiry_margin_seconds": 300}
        ok, why, _st = session_utils.check_session_window(rec, cfg, now + 1200, now=now)
        self.assertFalse(ok)
        self.assertTrue(why)
        ok, _why, _st = session_utils.check_session_window(rec, cfg, now + 100, now=now)
        self.assertTrue(ok)
        expired = {"token": rec["token"], "expirationTime": int((now - 1) * 1000)}
        self.assertFalse(session_utils.check_session_window(expired, cfg, now=now)[0])


class ProviderContractTests(unittest.TestCase):
    def setUp(self):
        self.cfg = bot.normalise_config({})
        self.provider = providers.build_provider(self.cfg)

    def test_default_profile_is_new_rest(self):
        self.assertEqual(self.provider.key, "ncu_zxsyy")
        self.assertEqual(self.provider.auth_mode, "token")
        self.assertEqual(self.provider.transport, "rest")
        self.assertEqual(self.provider.base_url, "https://zxsyy.ncu.edu.cn")
        self.assertEqual(self.provider.api_url, "https://zxsyy.ncu.edu.cn:9443")
        self.assertEqual(self.provider.login_url,
                         "https://zxsyy.ncu.edu.cn/#/pages/login/library-login")
        self.assertTrue(providers.supports_tomorrow(self.provider))

    def test_new_seat_semantics_and_design_types(self):
        seats = [
            {"type": "seat", "name": "1", "seat_status": 0},
            {"type": "seat", "name": "2", "seat_status": 1},
            {"type": "seat", "name": "3", "seat_status": 2},
            {"type": "seat", "name": "4", "seat_status": 3},
        ]
        self.assertEqual([providers.seat_state(self.provider, s) for s in seats],
                         ["free", "occupied", "away", "reserved"])
        self.assertEqual(bot.seat_counts(seats, self.provider),
                         {"free": 1, "occupied": 1, "away": 1, "reserved": 1})
        self.assertEqual(providers.furniture_state(self.provider, {"type": "desk"}), "desk")
        self.assertEqual(providers.furniture_state(self.provider, {"type": "door"}), "entrance")
        self.assertTrue(providers.is_real_seat({"type": "seat", "name": "1"}))
        self.assertFalse(providers.is_real_seat({"type": "desk", "name": "桌子"}))

    def test_legacy_profile_is_retained(self):
        legacy = providers.build_provider(bot.normalise_config({"api": {"provider": "ncu"}}))
        self.assertEqual(legacy.transport, "form")
        self.assertIn("reserveSeat", legacy.operations["reserve"].document)
        self.assertTrue(providers.supports_tomorrow(legacy))


class _Resp:
    def __init__(self, payload, status=200, text=""):
        self.status_code = status
        self._payload = payload
        self.text = text

    def json(self):
        if isinstance(self._payload, Exception):
            raise self._payload
        return self._payload


class RestClientTests(unittest.TestCase):
    def setUp(self):
        self.cfg = bot.normalise_config({"build_id": 1, "lib_id": 9})
        self.tok = "A1b2C3d4E5f6G7h8I9j0"
        self.cfg["_res_date"] = "2027-01-02"
        self.c = bot.Client.from_config(self.cfg, session_utils.serialize_session({
            "token": self.tok, "expirationTime": int((time.time() + 86400) * 1000),
        }))
        self.design = json.dumps([
            {"type": "seat", "x": 40, "y": 40, "rotation": 0, "seatNumber": "1"},
            {"type": "seat", "x": 40, "y": 120, "rotation": 90, "seatNumber": "2"},
            {"type": "seat", "x": 160, "y": 40, "rotation": 0, "seatNumber": "3"},
            {"type": "seat", "x": 160, "y": 120, "rotation": 0, "seatNumber": "4"},
            {"type": "desk", "x": 95, "y": 40, "rotation": 0, "width": 53, "height": 279},
        ])
        self.statuses = {
            "1": {"userid": 99999, "status": 1},
            "2": {"userid": 88888, "status": 2},
            "3": {"userid": 77777, "status": 3},
            # seat 4 intentionally has no status entry -> available
        }

    def test_token_header_and_get_query_routing(self):
        seen = {}

        def fake(method, url, params=None, timeout=None):
            seen.update(method=method, url=url, params=params)
            return _Resp({"code": "200", "msg": "", "data": {"ok": 1}})
        self.c.session.request = fake
        out = self.c.rest("/user/me", {"a": "1"})
        self.assertEqual(seen["method"], "GET")
        self.assertEqual(seen["url"], "https://zxsyy.ncu.edu.cn:9443/user/me")
        self.assertEqual(seen["params"], {"a": "1"})
        self.assertEqual(out["code"], "200")
        self.assertTrue(out["_rest"])
        self.assertEqual(self.c.session.headers["token"], self.tok)

    def test_auth_header_is_not_sent_in_plaintext_log_fields(self):
        # redact_for_log must never accidentally expose the opaque token.
        self.assertNotIn(self.tok, bot.short_json({"token": self.tok, "data": "ok"}))

    def test_rest_errors(self):
        import requests
        self.c.session.request = lambda *a, **k: (_ for _ in ()).throw(requests.Timeout("slow"))
        out = self.c.rest("/library-reservation/yuyue", {"spaceId": 9})
        self.assertTrue(out["network"])
        self.assertEqual(out["code"], "-1")
        self.c.session.request = lambda *a, **k: _Resp({"code": "401", "msg": "登录失效"}, 401)
        out = self.c.rest("/user/me")
        self.assertTrue(bot.is_auth_error(out))
        self.c.session.request = lambda *a, **k: _Resp(ValueError("bad"), 502, "gateway down")
        out = self.c.rest("/user/me")
        self.assertTrue(out["network"])
        self.assertIn("502", out["msg"])

    def _fake_rest(self, path, params=None, method="GET"):
        if path == "/library-space/getVirtualTable":
            return {"_rest": True, "code": "200", "data": [{
                "buildId": 1, "campusBuildName": "前湖校区北区图书馆",
                "occupiedSeats": 1, "totalSeats": 240,
                "spaces": [{
                    "openStatus": 1, "name": "测试空间", "buildId": 1, "id": 9,
                    "floor": 7, "priority": 1, "seats": 240, "occupiedCount": 1,
                    "campusBuildName": "前湖校区北区图书馆", "openTime": None, "closeTime": None,
                }],
            }]}
        if path.startswith("/library-seat-design/"):
            return {"_rest": True, "code": "200", "data": {
                "id": 9, "designData": self.design, "updateTime": "x"}}
        if path == "/library-space/getSpaceSeats":
            return {"_rest": True, "code": "200", "data": self.statuses}
        raise AssertionError(path)

    def test_libs_flattening_and_res_date(self):
        calls = []
        def fake(path, params=None, method="GET"):
            calls.append((path, params))
            return self._fake_rest(path, params)
        self.c.rest = fake
        libs, raw = self.c.libs()
        self.assertEqual(calls[0], ("/library-space/getVirtualTable", {"resDate": "2027-01-02"}))
        self.assertEqual(len(libs), 1)
        x = libs[0]
        self.assertEqual((x["lib_id"], x["build_id"], x["lib_floor"]), (9, 1, 7))
        self.assertEqual((x["seats_has"], x["seats_total"], x["seats_used"]), (239, 240, 1))
        self.assertEqual(x["campus_name"], "前湖校区北区图书馆")
        self.assertTrue(x["is_open"])

    def test_layout_merges_design_and_private_status_map(self):
        self.c.rest = self._fake_rest
        lay, _raw = self.c.layout(9, 0)
        self.assertIsNotNone(lay)
        self.assertEqual(lay["seats_total"], 4)
        seats = {s["name"]: s for s in lay["seats"] if providers.is_real_seat(s)}
        self.assertEqual([providers.seat_state(self.c.provider, seats[n]) for n in ("1", "2", "3", "4")],
                         ["occupied", "away", "reserved", "free"])
        self.assertEqual(seats["2"]["rotation"], 90)
        self.assertEqual(seats["1"]["width"], 40.0)
        # userid from getSpaceSeats must never be forwarded to the UI.
        self.assertNotIn("userid", json.dumps(lay))
        self.assertEqual(lay["max_x"], 200.0)
        self.assertEqual(lay["max_y"], 319.0)
        desk = next(s for s in lay["seats"] if s["type"] == "desk")
        self.assertEqual((desk["width"], desk["height"]), (53.0, 279.0))

    def test_layout_prefers_tomorrow_and_sends_res_date(self):
        calls = []
        def fake(path, params=None, method="GET"):
            calls.append((path, params))
            return self._fake_rest(path, params)
        self.c.rest = fake
        self.c.layout(9, 0)
        self.assertEqual(calls[1], ("/library-space/getSpaceSeats",
                                    {"spaceId": 9, "resDate": "2027-01-02"}))

    def test_reserve_query_for_today_tomorrow_and_optional_end(self):
        calls = []
        def fake(path, params=None, method="GET"):
            calls.append((path, params, method))
            return {"_rest": True, "code": "200", "data": "预约成功"}
        self.c.rest = fake
        self.c.planned_end_time = "12:00"
        resp = self.c.reserve(9, "238")
        self.assertEqual(resp["data"], "预约成功")
        self.assertEqual(calls[-1], ("/library-reservation/yuyue", {
            "buildId": 1, "spaceId": 9, "seat": "238",
            "resDate": "2027-01-02", "plannedEndTime": "12:00",
        }, "GET"))
        c2 = bot.Client.from_config(self.cfg, session_utils.serialize_session({"token": self.tok}))
        c2.res_date = None
        c2.rest = fake
        c2.reserve(9, 6)
        self.assertEqual(calls[-1][1], {"buildId": 1, "spaceId": 9, "seat": "6"})

    def test_classify_rest_response(self):
        self.assertEqual(bot.classify_reserve(
            {"_rest": True, "code": "200", "data": "预约成功"}, "yuyue")[0], "success")
        kind, code, msg = bot.classify_reserve(
            {"_rest": True, "code": "400", "msg": "该座位已被占用"}, "yuyue")
        self.assertEqual((kind, msg), ("rejected", "该座位已被占用"))
        self.assertEqual(bot.classify_reserve(
            {"_rest": True, "code": "-1", "network": True, "msg": "超时"}, "yuyue")[0], "network")
        self.assertEqual(bot.classify_reserve(
            {"_rest": True, "code": "401", "auth": True}, "yuyue")[0], "cookie")
        self.assertEqual(bot.classify_reserve(
            {"_rest": True, "code": "400", "msg": "请输入验证码"}, "yuyue")[0], "captcha")

    def test_my_reserves_summary(self):
        resp = {"_rest": True, "code": "200", "data": {"records": [
            {"id": 1, "seat": "35", "spaceName": "旧记录", "resDate": "2026-12-31", "clockoutTime": "2027-01-01 10:00:00"},
            {"id": 2, "seat": "238", "spaceName": "测试空间", "resDate": "2027-01-02",
             "clockoutTime": None, "clockinTime": None},
        ], "total": 2}}
        summary = bot.my_reserve_summary(resp)
        self.assertEqual(summary["id"], 2)
        self.assertEqual(summary["seat_name"], "238")
        self.assertEqual(summary["lib_name"], "测试空间")
        self.assertEqual(summary["date"], "2027-01-02")
        self.assertFalse(bot.my_reserve_summary(
            {"_rest": True, "code": "200", "data": {"records": []}})["id"])

    def test_me_wrapper_and_auth_error(self):
        self.c.rest = lambda *a, **k: {"_rest": True, "code": "401", "auth": True, "msg": "无token"}
        me = self.c.me()
        self.assertTrue(bot.is_auth_error(me))
        self.assertEqual(bot.err_code(me), 40001)
        self.c.rest = lambda *a, **k: {"_rest": True, "code": "200", "data": {"libraryNoticeMe": True}}
        me = self.c.me()
        self.assertEqual(bot.err_code(me), 0)
        self.assertEqual(providers.extract_user(me)["user_student_name"], "微信用户")


class NewGrabTests(unittest.TestCase):
    def setUp(self):
        self.cfg = bot.normalise_config({"lib_id": 9, "build_id": 1, "max_attempts": 3,
                                         "dry_run_fail_first": 1, "attempt_delay_ms": [0, 0]})
        self.provider = providers.build_provider(self.cfg)
        self.seats = [
            {"key": "35", "name": "35", "type": "seat", "seat_status": 1},
            {"key": "238", "name": "238", "type": "seat", "seat_status": 0},
            {"key": "240", "name": "240", "type": "seat", "seat_status": 0},
            {"key": "9", "name": "9", "type": "seat", "seat_status": 0},
        ]

    def test_preference_groups_keep_strict_order(self):
        prefs = [{"mode": "names", "values": ["35", "238"]},
                 {"mode": "names", "values": ["240"]}, {"mode": "any"}]
        got = [s["name"] for s in bot.build_candidates(self.seats, prefs, self.provider)]
        self.assertEqual(got[:4], ["35", "238", "240", "9"])

    def test_tomorrow_uses_same_single_write_endpoint_and_degrades(self):
        class C:
            provider = self.provider
            def __init__(self):
                self.calls = []
                self.res_date = "2027-01-02"
                self.build_id = 1
            def reserve(self, lib_id, key):
                self.calls.append((lib_id, key))
                if len(self.calls) == 1:
                    return {"_rest": True, "code": "400", "msg": "该座位已被占用"}
                return {"_rest": True, "code": "200", "data": "预约成功"}
            def my_reserve(self):
                return {"_rest": True, "code": "200", "data": {"records": [
                    {"id": 1, "seat": "240", "spaceName": "测试", "resDate": "2027-01-02",
                     "clockoutTime": None}]}}
        c = C()
        cands = bot.build_candidates(self.seats, [{"mode": "names", "values": ["238", "240"]}], self.provider)
        events = []
        rc = bot.do_prereserve(self.cfg, c, 9, cands, "test", on_result=events.append,
                               dry_run=False, sleep_fn=lambda _s: None)
        self.assertEqual(rc, 0)
        self.assertEqual(c.calls, [(9, "238"), (9, "240")])
        self.assertTrue(events[-1]["ok"])
        self.assertIn("240", events[-1]["message"])

    def test_network_uncertainty_stops_without_trying_second_seat(self):
        class C:
            provider = self.provider
            def __init__(self):
                self.calls = 0
            def reserve(self, *_a):
                self.calls += 1
                return {"_rest": True, "code": "-1", "msg": "ReadTimeout", "network": True}
        c = C()
        events = []
        rc = bot.do_prereserve(self.cfg, c, 9, self.seats[:3], "test",
                               on_result=events.append, dry_run=False, sleep_fn=lambda _s: None)
        self.assertEqual(rc, 1)
        self.assertEqual(c.calls, 1)
        self.assertEqual(events[-1]["reason"], "network")

    def test_new_dry_run_never_writes(self):
        class C:
            provider = self.provider
            def reserve(self, *_a):
                raise AssertionError("dry-run called reserve")
        events = []
        rc = bot.do_prereserve(self.cfg, C(), 9, self.seats, "dry", on_result=events.append,
                               dry_run=True, sleep_fn=lambda _s: None)
        self.assertEqual(rc, 0)
        self.assertTrue(events[-1]["simulated"])
        self.assertIn("未提交真实预约", events[-1]["message"])


if __name__ == "__main__":
    unittest.main()
