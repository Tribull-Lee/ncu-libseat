#!/usr/bin/env python
# -*- coding: utf-8 -*-
import copy
import json
import socket
import sys
import threading
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import bot
import providers
import requests
from websockets.sync.server import serve as ws_serve
from tests.mock_server import MockServer, FIXTURE


class ClientAgainstMockTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mock = MockServer().start()

    @classmethod
    def tearDownClass(cls):
        cls.mock.stop()

    def setUp(self):
        self.mock.state.reset()
        self.cfg = bot.normalise_config({
            "api": {"provider": "ncu", "base_url": self.mock.url, "transport": "form",
                    "use_system_proxy": False, "verify_tls": False},
            "lib_id": 101, "lib_type": 0, "max_attempts": 3,
            "attempt_delay_ms": [0, 0], "dry_run_fail_first": 1,
        })
        self.client = bot.Client.from_config(self.cfg, "wechatSESS_ID=valid-session")
        self.seats = FIXTURE["data"]["userAuth"]["reserve"]["libs"][0]["lib_layout"]["seats"]

    def test_me_libs_layout_form_transport_and_groups(self):
        me = self.client.me()
        self.assertEqual(bot.err_code(me), 0)
        self.assertEqual(providers.extract_user(me)["user_student_name"], "测试同学")
        libs, raw = self.client.libs()
        self.assertEqual([x["lib_id"] for x in libs], [101, 201])
        self.assertEqual(libs[0]["group_name"], "前湖校区")
        self.assertEqual(libs[1]["group_name"], "东湖校区")
        self.assertFalse(self.client._last_record_user)
        lay, _raw = self.client.layout(101, 0)
        self.assertEqual(len(lay["seats"]), 15)
        self.assertEqual(bot.seat_counts(lay["seats"], self.client.provider)["free"], 4)
        rule, _raw = self.client.rule(101)
        self.assertEqual(rule["lib_validate_time"], 30)
        self.assertTrue(self.mock.state.requests)
        for req in self.mock.state.requests:
            self.assertEqual(req["content_type"], "application/x-www-form-urlencoded")
            self.assertIn("wechatSESS_ID=valid-session", req["cookie"])

    def test_json_transport_with_plain_content_type_also_works(self):
        cfg = copy.deepcopy(self.cfg)
        cfg["api"]["transport"] = "json"
        c = bot.Client.from_config(cfg, "wechatSESS_ID=valid-session")
        me = c.me()
        self.assertEqual(bot.err_code(me), 0)
        self.assertEqual(self.mock.state.requests[-1]["content_type"], "application/json")

    def test_json_with_charset_parameter_reproduces_eof_quirk(self):
        op = self.client.provider.operations["me"]
        r = requests.post(
            self.mock.url + "/index.php/graphql/",
            data=json.dumps({"operationName": op.name, "query": op.document, "variables": {}}),
            headers={"Content-Type": "application/json;charset=UTF-8"},
            timeout=5, proxies={},
        )
        data = r.json()
        self.assertEqual(data["errors"][0]["code"], 1)
        self.assertIn("Unexpected <EOF>", data["errors"][0]["msg"])

    def test_invalid_cookie_is_auth_error_not_crash(self):
        c = bot.Client.from_config(self.cfg, "wechatSESS_ID=wrong")
        me = c.me()
        self.assertEqual(bot.err_code(me), 40001)
        self.assertTrue(bot.is_auth_error(me))
        libs, raw = c.libs()
        self.assertEqual(libs, [])
        self.assertTrue(bot.is_auth_error(raw))

    def test_reserve_busy_then_success_and_readonly_verify(self):
        self.mock.state.reserve_behavior = "busy_first_then_ok"
        cands = bot.build_candidates(self.seats, [{"mode": "any"}], self.client.provider)
        events = []
        cfg = copy.deepcopy(self.cfg)
        rc = bot.do_grab(cfg, self.client, cands, "mock test", on_result=events.append,
                         dry_run=False, sleep_fn=lambda _s: None)
        self.assertEqual(rc, 0)
        self.assertTrue(events[-1]["ok"])
        self.assertEqual(events[-1]["seat"], "A区-002")
        self.assertFalse(events[-1]["dry_run"])
        self.assertEqual(self.mock.state.reserve_calls, 2)
        last = self.mock.state.last_reserved
        self.assertEqual(last["libId"], 101)
        self.assertEqual(last["seatKey"], "A002")
        self.assertEqual(last["captchaCode"], "")
        self.assertEqual(last["captcha"], "")
        # The fake reservation's token must not leak into the result message.
        self.assertNotIn("cancel-token", events[-1]["message"])
        self.assertEqual(self.client.session.cookies.get("wechatSESS_ID"), "valid-session")

    def test_captcha_error_halts_without_further_attempts(self):
        self.mock.state.reserve_behavior = "captcha"
        cands = bot.build_candidates(self.seats, [{"mode": "any"}], self.client.provider)
        events = []
        rc = bot.do_grab(self.cfg, self.client, cands, "captcha", on_result=events.append,
                         dry_run=False, sleep_fn=lambda _s: None)
        self.assertEqual(rc, 3)
        self.assertEqual(self.mock.state.reserve_calls, 1)
        self.assertEqual(events[-1]["reason"], "captcha")

    def test_clock_sync_uses_http_date(self):
        offset = self.client.sync_clock()
        self.assertLess(abs(offset), 2.5)

    def test_http_500_json_without_errors_is_network_indeterminate_not_success(self):
        class FakeResponse:
            status_code = 500
            text = '{"message":"upstream gateway failed"}'

            def json(self):
                return {"message": "upstream gateway failed"}

        with patch.object(self.client.session, "post", return_value=FakeResponse()):
            resp = self.client.reserve(101, "A001")
        self.assertEqual(bot.classify_reserve(resp, "reserveSeat")[0], "network")

    def test_cancel_wrapper_uses_readonly_token_and_one_mutation(self):
        resp = self.client.cancel_current()
        self.assertEqual(bot.err_code(resp), 0)
        self.assertEqual(self.mock.state.cancel_calls, 1)
        cancel_reqs = [x for x in self.mock.state.requests if x["operation"] == "reserveCancle"]
        self.assertEqual(len(cancel_reqs), 1)
        self.assertEqual(cancel_reqs[0]["variables"], {"sToken": "cancel-token"})

    def test_prereserve_readonly_and_save_wire_format(self):
        libs, _raw = self.client.prereserve_libs()
        self.assertEqual([x["lib_id"] for x in libs], [101, 201])
        self.assertEqual(libs[0]["num"], "8")
        lay, _raw = self.client.prereserve_layout(101)
        self.assertEqual(lay["seats_total"], 8)
        self.assertEqual(len(lay["seats"]), 15)
        self.assertFalse(self.client.prereserve_status()["data"]["userAuth"]["prereserve"]["prereserve"])
        self.mock.state.pre_behavior = "busy_first_then_ok"
        first = self.client.prereserve_save(101, "A001")
        self.assertEqual(bot.classify_prereserve(first)[0], "rejected")
        second = self.client.prereserve_save(101, "A002")
        self.assertEqual(bot.classify_prereserve(second)[0], "success")
        self.assertEqual(self.mock.state.pre_last_reserved["seatKey"], "A002")
        self.assertEqual(self.mock.state.pre_last_reserved["libId"], 101)
        self.assertEqual(self.mock.state.pre_last_reserved["captchaCode"], "")
        st = self.client.prereserve_status()
        self.assertEqual(bot.prereserve_summary(st)["seat_name"], "A区-002")

    def test_run_tomorrow_timed_dry_waits_prefetches_then_runs_without_save(self):
        now = datetime.now()
        target = (now + timedelta(seconds=300)).replace(microsecond=0)
        if target.date() != now.date():
            self.skipTest("crosses local midnight")
        cfg = bot.normalise_config({
            "api": self.cfg["api"], "lib_id": 101, "lib_type": 0,
            "prefetch_seconds": 90, "tomorrow_advance_ms": 0,
            "attempt_delay_ms": [0, 0], "seat_preferences": [{"mode": "any"}],
        })
        self.mock.state.reset()
        waits = []
        events = []

        def fake_wait(ts, stop=None, **kw):
            waits.append(ts)
            return ts

        with patch.object(bot, "wait_until", side_effect=fake_wait):
            rc = bot.run_tomorrow(
                cfg, self.client, now_mode=False, time_str=target.strftime("%H:%M:%S"),
                dry_run=True, on_result=events.append, sleep=lambda _s: None,
            )
        self.assertEqual(rc, 0)
        self.assertEqual(len(waits), 2)
        offset = self.client.offset
        self.assertAlmostEqual(waits[0], target.timestamp() - offset - 90, delta=1.0)
        self.assertAlmostEqual(waits[1], target.timestamp() - offset, delta=1.0)
        self.assertEqual(self.mock.state.pre_reserve_calls, 0)
        self.assertTrue(any(x["operation"] == "libLayout" and "prereserve" in x["query"]
                            for x in self.mock.state.requests))

    def test_run_tomorrow_skips_if_a_tomorrow_reservation_already_exists(self):
        self.mock.state.pre_last_reserved = {"seatKey": "A001", "libId": 101}
        cfg = bot.normalise_config({
            "api": self.cfg["api"], "lib_id": 101, "lib_type": 0,
            "seat_preferences": [{"mode": "any"}],
        })
        events = []
        rc = bot.run_tomorrow(
            cfg, self.client, now_mode=True, time_str="17:00:00", dry_run=False,
            on_result=events.append, sleep=lambda _s: None,
        )
        self.assertEqual(rc, 0)
        self.assertEqual(events[-1]["reason"], "already")
        self.assertEqual(self.mock.state.pre_reserve_calls, 0)


class QueueWebSocketTests(unittest.TestCase):
    def test_prereserve_queue_waits_for_data_zero_and_sends_namespace_heartbeat(self):
        received = []
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        s.close()

        def handler(conn):
            try:
                for raw in conn:
                    received.append(raw)
                    if len(received) == 1:
                        conn.send(json.dumps({"code": 0, "data": 3, "msg": ""}))
                    else:
                        conn.send(json.dumps({"code": 0, "data": 0, "msg": "排队成功"}))
                        break
            finally:
                conn.close()

        server = ws_serve(handler, "127.0.0.1", port)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            cfg = bot.normalise_config({
                "api": {"provider": "ncu", "base_url": f"http://127.0.0.1:{port}",
                        "transport": "form", "use_system_proxy": False},
            })
            c = bot.Client.from_config(cfg, "wechatSESS_ID=valid-session")
            logs = []
            res = c.prereserve_queue(timeout=5, log_fn=logs.append)
            self.assertTrue(res["ok"], res)
            self.assertEqual(res["message"], "排队成功")
            self.assertEqual(received[0], json.dumps({"ns": "prereserve/queue", "msg": ""}))
            self.assertGreaterEqual(len(received), 2)
            self.assertTrue(any("3" in x for x in logs))
        finally:
            server.shutdown()
            thread.join(timeout=5)


if __name__ == "__main__":
    unittest.main()
