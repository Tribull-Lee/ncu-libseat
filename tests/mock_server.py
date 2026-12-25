#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""A local synthetic NCU-shaped GraphQL server for tests (no school access)."""
from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse


FIXTURE = json.loads(
    (Path(__file__).resolve().parent / "fixtures" / "ncu_layout.json").read_text(encoding="utf-8")
)


class MockState:
    def __init__(self):
        self.lock = threading.Lock()
        self.requests = []
        self.reserve_calls = 0
        self.cookie = "wechatSESS_ID=valid-session"
        self.reserve_behavior = "busy_first_then_ok"
        self.last_reserved = None
        self.cancel_token = "cancel-token"
        self.cancel_calls = 0
        self.pre_reserve_calls = 0
        self.pre_behavior = "busy_first_then_ok"
        self.pre_last_reserved = None

    def reset(self):
        with self.lock:
            self.requests.clear()
            self.reserve_calls = 0
            self.last_reserved = None
            self.cancel_calls = 0
            self.pre_reserve_calls = 0
            self.pre_last_reserved = None


class MockServer:
    def __init__(self):
        self.state = MockState()
        outer = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, fmt, *args):
                pass

            def do_HEAD(self):
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.send_header("Content-Length", "0")
                self.end_headers()

            def do_GET(self):
                if self.path == "/robots.txt":
                    body = b"User-agent: *\nDisallow: /\n"
                    self.send_response(200)
                    self.send_header("Content-Type", "text/plain")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                else:
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html")
                    self.send_header("Content-Length", "0")
                    self.end_headers()

            def do_POST(self):
                parsed = urlparse(self.path)
                if parsed.path != "/index.php/graphql/":
                    body = b'{"errors":[{"msg":"not found","code":404}]}'
                    self.send_response(404)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                n = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(n)
                raw_ctype = self.headers.get("Content-Type") or ""
                ctype = raw_ctype.split(";")[0].strip().lower()
                payload = {}
                try:
                    if ctype == "application/x-www-form-urlencoded":
                        form = parse_qs(raw.decode("utf-8"), keep_blank_values=True)
                        payload = {
                            "operationName": (form.get("operationName") or [""])[0],
                            "query": (form.get("query") or [""])[0],
                            "variables": json.loads((form.get("variables") or ["{}"])[0] or "{}"),
                        }
                    elif ctype == "application/json":
                        payload = json.loads(raw.decode("utf-8") or "{}")
                    else:
                        payload = {}
                except Exception:
                    payload = {}
                op_name = payload.get("operationName", "")
                raw_query = payload.get("query", "")
                if not op_name:
                    for candidate in ("getCurrentUser", "libLayout", "libRule", "reserveSeat", "list", "reserve"):
                        if candidate in raw_query:
                            op_name = candidate
                            break
                with outer.state.lock:
                    outer.state.requests.append({
                        "path": self.path, "content_type": ctype, "operation": op_name,
                        "variables": payload.get("variables") or {},
                        "cookie": self.headers.get("Cookie") or "", "query": raw_query,
                        "at": time.time(),
                    })
                body = outer.handle(op_name, raw_query, payload.get("variables") or {},
                                    ctype, self.headers.get("Cookie") or "", raw_ctype)
                encoded = json.dumps(body, ensure_ascii=False).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json;charset=utf-8")
                self.send_header("Content-Length", str(len(encoded)))
                self.end_headers()
                self.wfile.write(encoded)

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.httpd.daemon_threads = True
        self.port = self.httpd.server_address[1]
        self.url = f"http://127.0.0.1:{self.port}"
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    def start(self):
        self.thread.start()
        return self

    def stop(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=3)

    def handle(self, op, query, variables, ctype, cookie, raw_ctype=""):
        # Emulate the probed NCU quirk: the official form body and plain
        # application/json reach the auth layer; adding a charset parameter to
        # JSON produced an EOF syntax error.
        if (ctype not in ("application/x-www-form-urlencoded", "application/json")
                or (ctype == "application/json" and "charset" in raw_ctype.lower())):
            return {"errors": [{"msg": "Syntax Error: Unexpected <EOF>", "code": 1}]}
        if cookie != self.state.cookie:
            return {"errors": [{"msg": "Access Denied!", "code": 40001}], "data": {"userAuth": None}}
        if op == "getCurrentUser":
            return {"code": 0, "msg": "", "data": {"userAuth": {"currentUser": {
                "user_id": 7, "user_nick": "测试用户", "user_student_no": "TEST0001",
                "user_student_name": "测试同学", "user_sch": "南昌大学", "user_sch_id": 1,
                "area_name": "前湖校区", "user_deny": {}, "sch": {"sch_id": 1, "sch_name": "南昌大学"},
            }}}}
        if op == "list":
            libs = [
                {
                    "lib_id": 101, "lib_name": "前湖中心馆（测试夹具）", "lib_floor": "一楼",
                    "lib_type": 0, "is_open": True, "lib_group_id": 10,
                    "lib_comment": "合成测试数据", "lib_rt": {
                        "seats_total": 8, "seats_used": 4, "seats_booking": 0,
                        "seats_has": 4, "open_time_str": "08:00", "close_time_str": "22:00",
                        "advance_booking": 1,
                    },
                },
                {
                    "lib_id": 201, "lib_name": "（东湖校区）第一阅览室（测试夹具）",
                    "lib_floor": "二楼", "lib_type": 0, "is_open": True, "lib_group_id": 20,
                    "lib_comment": "", "lib_rt": {
                        "seats_total": 20, "seats_used": 5, "seats_booking": 0,
                        "seats_has": 15, "open_time_str": "08:00", "close_time_str": "22:00",
                        "advance_booking": 1,
                    },
                },
            ]
            return {"code": 0, "msg": "", "data": {"userAuth": {
                "reserve": {
                    "libs": libs,
                    "libGroups": [{"id": 10, "group_name": "前湖校区"}, {"id": 20, "group_name": "东湖校区"}],
                    "reserve": {"isRecordUser": False},
                },
                "rule": {"signRule": "预约后请在30分钟内到馆签到"},
            }}}
        if op == "libLayout":
            if "prereserve" in query:
                if int(variables.get("libId") or 0) == 101:
                    layout = FIXTURE["data"]["userAuth"]["reserve"]["libs"][0]["lib_layout"]
                    return {"code": 0, "msg": "", "data": {"userAuth": {"prereserve": {
                        "libLayout": layout
                    }}}}
                return {"errors": [{"msg": "明日预约场馆不存在", "code": 1}]}
            if int(variables.get("libId") or 0) == 101:
                return FIXTURE
            return {"code": 0, "msg": "", "data": {"userAuth": {"reserve": {"libs": []}}}}
        if op == "prereserveLibs":
            return {"code": 0, "msg": "", "data": {"userAuth": {"prereserve": {"libs": [
                {"lib_id": 101, "lib_name": "前湖中心馆（测试夹具）", "lib_floor": "一楼",
                 "lib_group_id": "0", "is_open": True, "num": "8", "seats_total": "8"},
                {"lib_id": 201, "lib_name": "（东湖校区）第一阅览室（测试夹具）", "lib_floor": "二楼",
                 "lib_group_id": "0", "is_open": True, "num": "20", "seats_total": "20"},
            ]}}}}
        if op == "prereserve":
            r = self.state.pre_last_reserved
            if not r:
                return {"code": 0, "msg": "", "data": {"userAuth": {"prereserve": {"prereserve": None}}}}
            return {"code": 0, "msg": "", "data": {"userAuth": {"prereserve": {"prereserve": {
                "day": "2026-12-26", "lib_id": r["libId"], "seat_key": r["seatKey"],
                "seat_name": "A区-002" if r["seatKey"] == "A002" else "A区-001",
                "is_used": 0, "id": 77, "lib_name": "前湖中心馆（测试夹具）",
            }}}}}
        if op == "save":
            with self.state.lock:
                self.state.pre_reserve_calls += 1
                call_no = self.state.pre_reserve_calls
                behavior = self.state.pre_behavior
            if behavior == "captcha":
                return {"code": 1000, "msg": "请输入验证码", "data": None}
            if behavior == "queue_first" and call_no == 1:
                return {"code": 40006, "msg": "当前选座需要先排队", "data": None}
            if behavior == "busy_first_then_ok" and call_no == 1:
                return {"code": 409, "msg": "该座位已被占用", "data": None}
            self.state.pre_last_reserved = {
                "seatKey": variables.get("key"), "libId": variables.get("libid"),
                "captchaCode": variables.get("captchaCode"), "captcha": variables.get("captcha"),
            }
            return {"code": 0, "msg": "", "data": {"userAuth": {"prereserve": {"save": True}}}}
        if op == "autoReserve":
            return {"code": 0, "msg": "", "data": {"userAuth": {"prereserve": {"autoReserve": True}}}}
        if op == "libRule":
            return {"code": 0, "msg": "", "data": {"userAuth": {"reserve": {"libRule": {
                "advance_booking": 1, "lib_seat_ttl": 240, "lib_hold_ttl": 30,
                "lib_renew_time": 30, "hold_reason": "", "close_start_date": "",
                "close_end_date": "", "open_time": "08:00", "open_time_str": "08:00",
                "close_time": "22:00", "close_time_str": "22:00", "lib_validate_time": 30,
            }}}}}
        if op == "reserveSeat":
            with self.state.lock:
                self.state.reserve_calls += 1
                call_no = self.state.reserve_calls
                behavior = self.state.reserve_behavior
            if behavior == "captcha":
                return {"code": 1000, "msg": "请输入验证码", "data": None}
            if behavior == "cookie":
                return {"errors": [{"msg": "Access Denied!", "code": 40001}], "data": {"userAuth": None}}
            if behavior == "busy_first_then_ok" and call_no == 1:
                return {"code": 409, "msg": "该座位已被占用", "data": None}
            if behavior == "always_busy":
                return {"code": 409, "msg": "该座位已被占用", "data": None}
            self.state.last_reserved = {
                "seatKey": variables.get("seatKey"), "libId": variables.get("libId"),
                "captchaCode": variables.get("captchaCode"), "captcha": variables.get("captcha"),
            }
            return {"code": 0, "msg": "", "data": {"userAuth": {"reserve": {"reserveSeat": True}}}}
        if op == "reserve" and "reserveSeat" not in query:
            r = self.state.last_reserved or {}
            return {"code": 0, "msg": "", "data": {"userAuth": {"reserve": {
                "reserve": {
                    "status": 1, "seat_name": "A区-002" if r.get("seatKey") == "A002" else "",
                    "lib_name": "前湖中心馆（测试夹具）", "exp_date_str": "22:00",
                },
                "getSToken": self.state.cancel_token,
            }}}}
        if op == "reserveCancle":
            if str(variables.get("sToken") or "") != self.state.cancel_token:
                return {"code": 409, "msg": "取消令牌无效（只允许取消本人当前预约）", "data": None}
            with self.state.lock:
                self.state.cancel_calls += 1
                self.state.last_reserved = None
            return {"code": 0, "msg": "", "data": {"userAuth": {"reserve": {
                "reserveCancle": {"timerange": "", "img": "", "hours": 0, "mins": 0, "per": 0}
            }}}}
        return {"errors": [{"msg": "Unknown operation: " + repr(op), "code": 1}]}


if __name__ == "__main__":
    srv = MockServer().start()
    print(srv.url, flush=True)
    try:
        threading.Event().wait()
    except KeyboardInterrupt:
        srv.stop()
