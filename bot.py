#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""NCU-adapted LibSeat core.

CLI examples:
    py -I bot.py --check
    py -I bot.py --rules
    py -I bot.py --now --dry-run      # never sends a reservation mutation
    py -I bot.py --at 07:45:00        # waits, then real reserveSeat attempts

The protocol layer lives in providers.py; scheduling / preference ordering /
downgrade attempts / notifications below are reused from NJX912/libseat.
"""
from __future__ import annotations

import argparse
import copy
import json
import logging
import random
import re
import sys
import time
from collections import Counter
from datetime import datetime, timedelta
from email.utils import parsedate_to_datetime
from pathlib import Path

import requests

try:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass

# `py -I bot.py` (isolated mode) does not add the script directory to sys.path.
sys.path.insert(0, str(Path(__file__).resolve().parent))

import cookie_utils
import providers
import session_utils

HERE = Path(__file__).resolve().parent

# Same browser fingerprint as upstream LibSeat.  Kept in one place and fully
# independent from any school hostname.
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/144.0.0.0 Safari/537.36 NetType/WIFI "
    "MicroMessenger/7.0.20.1781(0x6700143B) WindowsWechat(0x63090a13) "
    "UnifiedPCWindowsWechat(0xf2542035) XWEB/26134 Flue"
)

DEFAULT_CONFIG = {
    "api": {
        "provider": "ncu_zxsyy",
        "base_url": "https://zxsyy.ncu.edu.cn",
        "api_url": "https://zxsyy.ncu.edu.cn:9443",
        "login_path": "/#/pages/login/library-login",
        "web_path": "/",
        "transport": "rest",
        "use_system_proxy": False,
        "verify_tls": True,
    },
    # 新版：build_id = 校区馆舍，lib_id = 具体阅览空间（页面仍统称「场馆」）。
    "build_id": 0,
    "lib_id": 0,
    "lib_type": 0,
    "lib_group_id": None,
    "group_keywords": [],
    "venue_keywords": [],
    "booking_mode": "tomorrow",
    # Live 2026-12-25 libRule: open 08:00, advance_booking "15分钟" => 07:45 release.
    # Still verify on your target date/venue; the school can change it.
    "trigger_time": "07:45:00",
    # Official htmlRule 2026-12-25: tomorrow seats open 17:00-23:59.
    "tomorrow_trigger_time": "17:00:00",
    "tomorrow_advance_ms": 0,
    "prereserve_queue_timeout_seconds": 300,
    "advance_ms": 120,
    "prefetch_seconds": 90,
    "max_attempts": 10,
    "attempt_delay_ms": [80, 150],
    "seat_preferences": [{"mode": "any"}],
    "pushplus_token": "",
    "wecom_webhook": "",
    # Optional explicit PC WeChat path for automatic login refresh. Empty means
    # auto-discover via the Windows uninstall registry/common install folders.
    "wechat_exe": "",
    # Show a local Windows alert when the scheduled login refresh fails.
    "login_refresh_failure_popup": True,
    # 新版登录态（token + expirationTime）保存位置；旧协议仍使用 cookie_file。
    "session_file": "zxsyy_session.json",
    "cookie_file": "cookie.txt",
    "cookie_expires_at": "",
    "cookie_expiry_margin_seconds": 300,
    "require_known_cookie_expiry": False,
    "dry_run_fail_first": 1,
    "request_timeout_seconds": 20,
    # 新版可选「计划离座时间」HH:MM；留空表示按官方默认规则。
    "planned_end_time": "",
}


class ConfigError(ValueError):
    pass


def _merge_defaults(defaults: dict, given: dict) -> dict:
    out = copy.deepcopy(defaults)
    for key, value in (given or {}).items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _merge_defaults(out[key], value)
        else:
            out[key] = value
    return out


def normalise_config(raw: dict | None) -> dict:
    raw = raw if isinstance(raw, dict) else {}
    out = copy.deepcopy(DEFAULT_CONFIG)
    for key, value in raw.items():
        # Do not deep-merge api across providers: a user switching provider
        # must get that provider's defaults rather than stale NCU transport /
        # hostname values left in this process's default api object.
        if key == "api" and isinstance(value, dict):
            out["api"] = copy.deepcopy(value)
        elif isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _merge_defaults(out[key], value)
        else:
            out[key] = value
    return out


def read_config(path) -> dict:
    path = Path(path)
    if not path.exists():
        raise ConfigError(f"缺少 {path.name}，请从 config.example.json 复制")
    try:
        raw = json.loads(path.read_text(encoding="utf-8-sig"))
    except json.JSONDecodeError as exc:
        raise ConfigError(f"{path.name} 不是有效 JSON：{exc}") from exc
    if not isinstance(raw, dict):
        raise ConfigError(f"{path.name} 顶层必须是 JSON 对象")
    return normalise_config(raw)


def resolve_cookie_path(base_dir: Path, cfg: dict) -> Path:
    """Resolve cookie_file under the data directory (no ../ or absolute escape)."""
    base_dir = Path(base_dir).resolve()
    raw = str(cfg.get("cookie_file") or "cookie.txt").strip()
    candidate = Path(raw)
    if candidate.is_absolute():
        raise ConfigError("cookie_file 必须是数据目录内的相对路径")
    path = (base_dir / candidate).resolve()
    try:
        path.relative_to(base_dir)
    except ValueError as exc:
        raise ConfigError("cookie_file 不能指向数据目录之外") from exc
    if path == base_dir:
        raise ConfigError("cookie_file 必须指向文件")
    return path


def load_cookie(base_dir: Path, cfg: dict) -> tuple[Path, str, cookie_utils.CookieBundle]:
    path = resolve_cookie_path(base_dir, cfg)
    if not path.exists():
        raise FileNotFoundError(f"缺少 {path.name}，请先抓取并写入 Cookie")
    text = path.read_text(encoding="utf-8-sig")
    bundle = cookie_utils.parse_cookie_text(text)
    if not bundle.records:
        raise ValueError(f"{path.name} 里没有解析到 Cookie 键值对")
    return path, text, bundle


def is_token_provider(cfg_or_provider) -> bool:
    """True for the 2027 掌上南大 REST profile (token header, not Cookie)."""
    if isinstance(cfg_or_provider, providers.Provider):
        provider = cfg_or_provider
    else:
        provider = providers.build_provider(cfg_or_provider or {})
    return provider.auth_mode == "token"


def resolve_auth_path(base_dir: Path, cfg: dict) -> Path:
    if is_token_provider(cfg):
        return session_utils.resolve_session_path(base_dir, cfg)
    return resolve_cookie_path(base_dir, cfg)


def load_auth(base_dir: Path, cfg: dict):
    """Load Cookie (legacy) or JSON token session (new), based on api.provider."""
    if is_token_provider(cfg):
        path = session_utils.resolve_session_path(base_dir, cfg)
        text, record = session_utils.read_session(path)
        return path, text, record
    return load_cookie(base_dir, cfg)


def check_auth_window(auth, cfg: dict, target_ts: float | None = None, *,
                      provider: providers.Provider | None = None,
                      now: float | None = None) -> tuple[bool, str, dict]:
    """Unified expiry gate used by CLI, HTTP API and scheduled scripts."""
    provider = provider or providers.build_provider(cfg)
    if provider.auth_mode == "token":
        record = auth if isinstance(auth, dict) else session_utils.parse_session_text(str(auth))
        return session_utils.check_session_window(record, cfg, target_ts, now=now)
    return cookie_utils.check_cookie_window(auth, cfg, target_ts)


def auth_label(provider: providers.Provider | None = None) -> str:
    return "登录态" if providers.is_new_ncu(provider) else "Cookie"


def setup_logging():
    log = logging.getLogger("libseat")
    if not log.handlers:
        log.setLevel(logging.INFO)
        fmt = logging.Formatter("%(asctime)s %(levelname)s %(message)s")
        if sys.stdout is not None:
            sh = logging.StreamHandler(sys.stdout)
            sh.setFormatter(fmt)
            log.addHandler(sh)
    return log


log = logging.getLogger("libseat")


def keep_awake():
    """等待期间阻止系统空闲休眠（Windows）。"""
    try:
        import ctypes
        ES_CONTINUOUS, ES_SYSTEM_REQUIRED = 0x80000000, 0x00000001
        ctypes.windll.kernel32.SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED)
    except Exception:
        pass


# ---------------------------------------------------------------- client

class Client:
    """Small requests client; read-only queries and the single reserve write."""

    def __init__(self, provider: providers.Provider, cookie_text: str, *,
                 timeout: float = 20.0, verify_tls: bool = True,
                 use_system_proxy: bool = False):
        self.provider = provider
        self.timeout = float(timeout)
        self.session = requests.Session()
        self.session.trust_env = bool(use_system_proxy)
        self.session.verify = bool(verify_tls)
        self.session.headers.update({
            "User-Agent": UA,
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "zh-CN,zh;q=0.9",
            "Origin": provider.origin,
            "Referer": provider.web_referer,
        })
        self.session.headers.update(provider.extra_headers)
        self.build_id = 0
        self.res_date = None
        self.planned_end_time = ""
        self._space_cache: list[dict] = []
        if provider.auth_mode == "token":
            self.bundle = None
            self.token_data = session_utils.parse_session_text(cookie_text)
            self.session.headers["token"] = self.token_data["token"]
        else:
            self.token_data = None
            self.bundle = cookie_utils.parse_cookie_text(cookie_text)
            for rec in self.bundle.records:
                self.session.cookies.set(
                    rec.name, rec.value, path=rec.path or "/",
                    **({"domain": rec.domain} if rec.domain else {}),
                )
        self.offset = 0.0
        self.last_response = None

    @classmethod
    def from_config(cls, cfg: dict, cookie_text: str) -> "Client":
        api = cfg.get("api") or {}
        client = cls(
            providers.build_provider(cfg), cookie_text,
            timeout=float(cfg.get("request_timeout_seconds", 20)),
            verify_tls=bool(api.get("verify_tls", True)),
            use_system_proxy=bool(api.get("use_system_proxy", False)),
        )
        client.build_id = _to_int(cfg.get("build_id"))
        client.res_date = cfg.get("_res_date") or cfg.get("res_date") or None
        client.planned_end_time = str(cfg.get("planned_end_time") or "").strip()
        return client

    def rest(self, path: str, params: dict | None = None, *, method: str = "GET") -> dict:
        """Call the 2027 zxsyy REST API.  Responses always carry ``_rest``.

        Query parameters are URL-encoded by requests.  A transport failure or a
        non-JSON body is marked ``network`` so a write is never auto-replayed.
        """
        if self.provider.auth_mode != "token":
            return {"_rest": True, "code": "-1", "msg": "当前 profile 不是新版 REST 接口",
                    "network": False}
        url = self.provider.api_url.rstrip("/") + "/" + str(path).lstrip("/")
        clean = {k: v for k, v in (params or {}).items() if v is not None and v != ""}
        try:
            r = self.session.request(method, url, params=clean, timeout=self.timeout)
            self.last_response = r
        except requests.RequestException as exc:
            return {"_rest": True, "code": "-1", "msg": f"网络错误：{exc}",
                    "network": True}
        try:
            data = r.json()
        except ValueError:
            text = (r.text or "").replace("\n", " ")[:160]
            return {"_rest": True, "code": str(r.status_code) if r.status_code >= 400 else "-1",
                    "msg": f"HTTP {r.status_code} 非 JSON 响应：{text}",
                    "network": True, "http_status": r.status_code}
        if not isinstance(data, dict):
            return {"_rest": True, "code": "-1", "msg": "服务器返回的 JSON 不是对象",
                    "network": True, "http_status": r.status_code}
        out = dict(data)
        out["_rest"] = True
        out["http_status"] = r.status_code
        if r.status_code in (401, 403):
            out["auth"] = True
            if str(out.get("code") or "") in ("", "200"):
                out["code"] = str(r.status_code)
            out.setdefault("msg", "登录已失效，请重新更新登录")
        return out

    def gql(self, name: str, query: str, variables: dict | None = None) -> dict:
        payload = {"operationName": name, "query": query, "variables": variables or {}}
        try:
            if self.provider.transport == "form":
                # The official uni.request SPA sends this form shape. On
                # 2026-12-24 it reached the auth layer (40001). Plain
                # `application/json` also did, but
                # `application/json;charset=UTF-8` returned an EOF GraphQL
                # syntax error. Keep form as the deployment-matching default.
                r = self.session.post(
                    self.provider.graphql_url,
                    data={
                        "operationName": name,
                        "query": query,
                        "variables": json.dumps(variables or {}, ensure_ascii=False),
                    },
                    timeout=self.timeout,
                )
            else:
                r = self.session.post(
                    self.provider.graphql_url, json=payload, timeout=self.timeout
                )
            self.last_response = r
        except requests.RequestException as exc:
            return {"errors": [{"msg": f"网络错误：{exc}", "code": -1, "network": True}]}
        try:
            data = r.json()
        except ValueError:
            text = (r.text or "").replace("\n", " ")[:200]
            return {"errors": [{"msg": f"HTTP {r.status_code} 非 JSON 响应：{text}",
                                "code": r.status_code, "network": True}]}
        if not isinstance(data, dict):
            return {"errors": [{"msg": "服务器返回的 JSON 不是对象", "code": -1}]}
        if r.status_code >= 400:
            # A non-2xx response is never a successful reservation, even if a
            # proxy returned a JSON object without GraphQL's usual fields.
            if data.get("errors"):
                return data
            return {"errors": [{"msg": f"HTTP {r.status_code}：{(r.text or '')[:200]}",
                                "code": r.status_code, "network": True}]}
        return data

    def op(self, key: str, variables: dict | None = None) -> dict:
        operation = self.provider.operations[key]
        return self.gql(operation.name, operation.document, variables or {})

    def sync_clock(self) -> float:
        """Best-effort HTTP Date clock sync; failure leaves local clock unchanged."""
        try:
            t0 = time.time()
            r = self.session.head(
                self.provider.base_url + "/", timeout=min(self.timeout, 10), allow_redirects=False
            )
            t1 = time.time()
            if not r.headers.get("Date"):
                r = self.session.get(
                    self.provider.login_url, timeout=min(self.timeout, 10), allow_redirects=False
                )
                t1 = time.time()
            date = r.headers.get("Date")
            if date:
                server = parsedate_to_datetime(date).timestamp()
                self.offset = server + (t1 - t0) / 2.0 - t1
                log.info("对时完成，服务器偏差 %+.3fs（HTTP Date 精度约 1s）", self.offset)
            else:
                self.offset = 0.0
                log.warning("对时失败：响应没有 Date 头，按本机时间运行")
        except Exception as exc:  # noqa: BLE001
            self.offset = 0.0
            log.warning("对时失败，按本机时间运行：%s", exc)
        return self.offset

    def me(self) -> dict:
        if self.provider.auth_mode == "token":
            raw = self.rest("/user/me")
            if str(raw.get("code")) == "200":
                return {"code": 0, "msg": "", "data": {"userAuth": {"currentUser": {
                    "user_id": "zxsyy", "user_nick": "微信用户", "user_student_name": "微信用户",
                }}}, "_raw": raw}
            return {"errors": [{"code": 40001 if is_auth_error(raw) else err_code(raw),
                                "msg": err_msg(raw) or "登录校验失败"}],
                    "_raw": raw, "network": bool(raw.get("network"))}
        return self.op("me")

    def libs(self) -> tuple[list[dict], dict]:
        if self.provider.auth_mode == "token":
            params = {}
            if self.res_date:
                params["resDate"] = self.res_date
            raw = self.rest("/library-space/getVirtualTable", params=params)
            if str(raw.get("code")) != "200":
                return [], raw
            data = raw.get("data")
            blocks = data if isinstance(data, list) else []
            out = []
            for block in blocks:
                if not isinstance(block, dict):
                    continue
                build_id = _to_int(block.get("buildId"))
                for space in block.get("spaces") or []:
                    if not isinstance(space, dict) or space.get("id") is None:
                        continue
                    seats_total = _to_int(space.get("seats"))
                    occupied = _to_int(space.get("occupiedCount"))
                    bid = _to_int(space.get("buildId"), build_id) or build_id
                    out.append({
                        "lib_id": _to_int(space.get("id")),
                        "lib_name": str(space.get("name") or ""),
                        "lib_floor": space.get("floor"),
                        "lib_type": 0,
                        "lib_group_id": None,
                        "group_name": "",
                        "build_id": bid,
                        "campus_name": str(space.get("campusBuildName") or block.get("campusBuildName") or ""),
                        "is_open": _to_int(space.get("openStatus"), 0) == 1,
                        "open_status": _to_int(space.get("openStatus"), 0),
                        "seats_has": max(0, seats_total - occupied),
                        "seats_total": seats_total,
                        "seats_used": occupied,
                        "seats_booking": None,
                        "open_time_str": space.get("openTime"),
                        "close_time_str": space.get("closeTime"),
                        "advance_booking": None,
                        "priority": space.get("priority"),
                    })
            self._space_cache = out
            return out, raw
        resp = self.op("libs")
        libs, access_error, record_user = providers.extract_libs(resp)
        self._last_record_user = record_user
        if access_error and not resp.get("errors"):
            # Preserve the contract of the old Client.libs(): empty list + raw.
            return [], resp
        return libs, resp

    def layout(self, lib_id: int, lib_type: int) -> tuple[dict | None, dict]:
        if self.provider.auth_mode == "token":
            return self._rest_layout(int(lib_id))
        resp = self.op("layout", {"libId": int(lib_id), "libType": int(lib_type)})
        lay, _err = providers.extract_layout(resp)
        if lay is not None:
            fix_seat_names(lay.get("seats") or [])
        return lay, resp

    def rule(self, lib_id: int) -> tuple[dict | None, dict]:
        if self.provider.auth_mode == "token":
            libs, raw = self.libs()
            if not libs:
                return None, raw
            space = next((x for x in libs if _to_int(x.get("lib_id")) == _to_int(lib_id)), None)
            if space is None:
                return None, {"_rest": True, "code": "404", "msg": "未找到该场馆/空间"}
            return {
                "campus_name": space.get("campus_name") or "",
                "open_time_str": space.get("open_time_str"),
                "close_time_str": space.get("close_time_str"),
                "advance_booking": "次日预约：每日 17:00–23:59（客户端入口）",
                "seat_status": "0 可选；1 已占用；2 暂离；3 已预约",
                "reservation_api": "/library-reservation/yuyue",
                "note": "新版没有公开的 libRule 接口；放号时刻以官方页面与服务端校验为准。",
            }, {"_rest": True, "code": "200", "data": space}
        resp = self.op("rule", {"libId": int(lib_id)})
        if resp.get("errors"):
            return None, resp
        try:
            value = resp["data"]["userAuth"]["reserve"]["libRule"]
        except (KeyError, TypeError):
            return None, resp
        return value, resp

    def reserve(self, lib_id: int, seat_key: str) -> dict:
        """Send exactly one mutation. Callers must not replay on timeout."""
        if self.provider.auth_mode == "token":
            build_id = _to_int(self.build_id)
            if not build_id:
                space = self._find_space(int(lib_id))
                build_id = _to_int((space or {}).get("build_id"))
            if not build_id:
                return {"_rest": True, "code": "400", "msg": "缺少 build_id，请刷新场馆后重试"}
            params = {
                "buildId": build_id, "spaceId": int(lib_id), "seat": str(seat_key),
            }
            if self.res_date:
                params["resDate"] = self.res_date
            if self.planned_end_time:
                params["plannedEndTime"] = self.planned_end_time
            return self.rest("/library-reservation/yuyue", params=params)
        return self.op("reserve", {
            "libId": int(lib_id), "seatKey": str(seat_key),
            "captchaCode": "", "captcha": "",
        })

    def my_reserve(self) -> dict:
        if self.provider.auth_mode == "token":
            return self.rest("/library-reservation/myRes", {"pageNum": 1, "pageSize": 20})
        return self.op("my_reserve")

    def cancel_current(self) -> dict:
        """Cancel only the account's current reservation using its sToken.

        This is a write; it is exposed through a guarded CLI flag, not the web
        UI.  Callers must have obtained the token from this same account's
        read-only ``reserve`` query.
        """
        current = self.my_reserve()
        if self.provider.auth_mode == "token":
            if str(current.get("code")) != "200":
                return current
            records = ((current.get("data") or {}).get("records") or [])
            active = next((x for x in records if isinstance(x, dict) and x.get("id") is not None
                           and not x.get("clockoutTime")), None)
            if active is None:
                return {"_rest": True, "code": "404", "msg": "当前没有可取消的预约"}
            return self.rest(f"/library-reservation/cancel/{active['id']}")
        if err_code(current):
            return current
        try:
            token = current["data"]["userAuth"]["reserve"]["getSToken"]
        except (KeyError, TypeError):
            token = None
        if not token:
            return {"errors": [{"msg": "当前没有可取消的预约（getSToken 为空）", "code": 404}]}
        return self.op("cancel", {"sToken": str(token)})

    # ------------------------- 2027 掌上南大 REST seat map -------------------------

    def _find_space(self, lib_id: int) -> dict | None:
        target = _to_int(lib_id)
        found = next((x for x in self._space_cache if _to_int(x.get("lib_id")) == target), None)
        if found is not None:
            return found
        libs, _raw = self.libs()
        return next((x for x in libs if _to_int(x.get("lib_id")) == target), None)

    def _rest_layout(self, lib_id: int) -> tuple[dict | None, dict]:
        design_resp = self.rest(f"/library-seat-design/{lib_id}")
        if str(design_resp.get("code")) != "200":
            return None, design_resp
        data = design_resp.get("data")
        raw_design = data.get("designData") if isinstance(data, dict) else None
        try:
            items = json.loads(raw_design) if isinstance(raw_design, str) else raw_design
        except (TypeError, ValueError) as exc:
            return None, {"_rest": True, "code": "500",
                          "msg": f"座位设计数据无法解析：{exc}", "data": data}
        if not isinstance(items, list):
            return None, {"_rest": True, "code": "500", "msg": "座位设计数据为空或格式异常",
                          "data": data}

        params = {"spaceId": lib_id}
        if self.res_date:
            params["resDate"] = self.res_date
        status_resp = self.rest("/library-space/getSpaceSeats", params=params)
        if str(status_resp.get("code")) != "200":
            return None, status_resp
        status_raw = status_resp.get("data")
        status_map = status_raw if isinstance(status_raw, dict) else {}

        default_sizes = {
            "seat": (40, 40), "desk": (80, 40), "door": (60, 30),
            "platform": (100, 30), "window": (60, 30), "row-number": (40, 40),
        }
        seats: list[dict] = []
        max_x = max_y = 0
        for item in items:
            if not isinstance(item, dict):
                continue
            typ = str(item.get("type") or "")
            try:
                x, y = float(item.get("x") or 0), float(item.get("y") or 0)
            except (TypeError, ValueError):
                continue
            default_w, default_h = default_sizes.get(typ, (40, 40))
            try:
                width = float(item.get("width") or default_w)
                height = float(item.get("height") or default_h)
            except (TypeError, ValueError):
                width, height = float(default_w), float(default_h)
            max_x = max(max_x, x + width)
            max_y = max(max_y, y + height)
            if typ == "seat":
                number = str(item.get("seatNumber") if item.get("seatNumber") is not None
                             else item.get("name") or "").strip()
                if not number:
                    continue
                entry = status_map.get(number)
                if isinstance(entry, dict):
                    state = _to_int(entry.get("status"), 0)
                else:
                    state = _to_int(entry, 0)
                seats.append({
                    "key": number, "name": number, "x": x, "y": y,
                    "width": width, "height": height,
                    "rotation": item.get("rotation") or 0, "type": "seat",
                    "seat_status": state, "status": bool(state),
                })
            else:
                seats.append({
                    "key": None, "name": "", "x": x, "y": y,
                    "width": width, "height": height,
                    "rotation": item.get("rotation") or 0, "type": typ,
                    "seat_status": None, "status": False,
                })
        real = [s for s in seats if providers.is_real_seat(s)]
        if not real:
            return None, {"_rest": True, "code": "500", "msg": "座位设计里没有可用座位"}
        layout = {
            "seats": seats,
            "seats_total": len(real),
            "seats_used": sum(1 for s in real if _to_int(s.get("seat_status")) != 0),
            "seats_booking": 0,
            "max_x": max_x, "max_y": max_y,
            "res_date": self.res_date or "",
        }
        return layout, status_resp

    # ------------------------- official 明日预约 (next-day prereserve) -------------------------

    def prereserve_libs(self) -> tuple[list[dict], dict]:
        resp = self.op("pre_libs")
        libs, _err = providers.extract_prereserve_libs(resp)
        return libs, resp

    def prereserve_layout(self, lib_id: int) -> tuple[dict | None, dict]:
        resp = self.op("pre_layout", {"libId": int(lib_id)})
        lay, _err = providers.extract_prereserve_layout(resp)
        if lay is not None:
            fix_seat_names(lay.get("seats") or [])
        return lay, resp

    def prereserve_status(self) -> dict:
        return self.op("pre_status")

    def prereserve_save(self, lib_id: int, seat_key: str) -> dict:
        """Official 明日预约 chosen-seat mutation. ONE attempt; never auto-replayed."""
        return self.op("pre_save", {
            "key": str(seat_key), "libid": int(lib_id),
            "captchaCode": "", "captcha": "",
        })

    def prereserve_auto(self, lib_id: int) -> dict:
        """Official random-seat next-day mutation (optional recovery path)."""
        return self.op("pre_auto", {
            "libId": int(lib_id), "captchaCode": "", "captcha": "",
        })

    def prereserve_cancel(self) -> dict:
        return self.op("pre_cancel")

    def prereserve_queue(self, *, timeout: float = 300, stop=None, log_fn=None) -> dict:
        """Official 40006 queue: wss://host/ws?ns=prereserve/queue.

        The web page sends {"ns":"prereserve/queue","msg":""} on connect and
        every second.  Server messages with data==0 mean "you may choose a seat
        within 2 minutes"; larger numeric data is the queue position.
        """
        if self.provider.key != "ncu" or "pre_layout" not in self.provider.operations:
            return {"ok": False, "reason": "unsupported", "error": "当前 provider 没有明日预约队列"}
        try:
            import ssl
            import websocket
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "reason": "dependency", "error": f"缺少 websocket-client：{exc}"}
        from urllib.parse import urlparse
        parsed = urlparse(self.provider.base_url)
        scheme = "wss" if parsed.scheme == "https" else "ws"
        url = f"{scheme}://{parsed.netloc}{self.provider.queue_ws_path}"
        cookie_header = "; ".join(f"{r.name}={r.value}" for r in self.bundle.records)
        headers = [
            f"Cookie: {cookie_header}", f"Origin: {self.provider.origin}",
            f"User-Agent: {UA}",
        ]
        sslopt = None
        if scheme == "wss":
            sslopt = {"cert_reqs": ssl.CERT_REQUIRED if self.session.verify else ssl.CERT_NONE}
        deadline = time.time() + max(1.0, float(timeout))
        last_error = ""
        for attempt in range(3):
            if stop is not None and stop.is_set():
                return {"ok": False, "reason": "stopped", "error": "已停止"}
            ws = None
            try:
                ws = websocket.create_connection(
                    url, header=headers, timeout=10, sslopt=sslopt, suppress_origin=True
                )
                ws.settimeout(1.0)
                hello = json.dumps({"ns": "prereserve/queue", "msg": ""})
                ws.send(hello)
                last_send = time.time()
                while time.time() < deadline:
                    if stop is not None and stop.is_set():
                        return {"ok": False, "reason": "stopped", "error": "已停止"}
                    try:
                        raw = ws.recv()
                        if raw is None or raw == "":
                            continue
                        if isinstance(raw, bytes):
                            raw = raw.decode("utf-8", "replace")
                        msg = json.loads(raw)
                        if not isinstance(msg, dict):
                            continue
                        msg_text = str(msg.get("msg") or "")
                        code = _to_int(msg.get("code"), 0)
                        if msg_text == "1000" or code == 40001:
                            return {"ok": False, "reason": "cookie", "code": 40001,
                                    "error": msg_text or "排队鉴权失效"}
                        if code:
                            return {"ok": False, "reason": "queue", "code": code,
                                    "error": msg_text or f"排队返回 code={code}"}
                        data = msg.get("data")
                        if data in (0, "0"):
                            return {"ok": True, "reason": "ready", "message": msg_text or "排队成功"}
                        if log_fn is not None and data not in (None, "", "null"):
                            log_fn(msg_text or f"前方排队 {data} 人")
                    except Exception as recv_exc:  # timeout or transient frame error
                        if "timed out" in str(recv_exc).lower() or "timeout" in type(recv_exc).__name__.lower():
                            if time.time() - last_send >= 1.0:
                                ws.send(hello)
                                last_send = time.time()
                            continue
                        raise
                return {"ok": False, "reason": "timeout", "error": "排队等待超时"}
            except Exception as exc:  # noqa: BLE001
                last_error = str(exc)
                if attempt < 2:
                    time.sleep(1.0)
            finally:
                try:
                    if ws is not None:
                        ws.close()
                except Exception:
                    pass
        return {"ok": False, "reason": "network", "error": f"排队连接失败：{last_error[:180]}"}


def fix_seat_names(seats: list[dict]) -> None:
    """Repair blank/undefined type=1 seat names by the first missing number."""
    nums = set()
    for s in seats:
        n = str(s.get("name") or "").strip()
        if n.isdigit():
            nums.add(int(n))
    for s in seats:
        if _to_int(s.get("type")) != 1:
            continue
        raw = str(s.get("name") or "").strip()
        if raw and raw.lower() not in ("undefined", "null", "none"):
            continue
        missing = next(
            (n for n in range(1, (max(nums) if nums else 0) + 2) if n not in nums), None
        )
        if missing is not None:
            s["name"] = str(missing)
            nums.add(missing)
            log.warning("座位 %s 官方名称为 %r，按唯一缺号补为 %s", s.get("key"), raw, missing)
        else:
            s["name"] = f"座位{s.get('key')}"


# ---------------------------------------------------------------- response helpers

def _to_int(value, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def err_code(resp: dict) -> int:
    if not isinstance(resp, dict):
        return -1
    errors = resp.get("errors")
    if errors:
        first = errors[0] if isinstance(errors[0], dict) else {}
        return _to_int(first.get("code"), -1) if first.get("code") is not None else -1
    if resp.get("code") is not None:
        return _to_int(resp.get("code"), -1)
    return 0


def err_msg(resp: dict) -> str:
    if not isinstance(resp, dict):
        return "响应格式异常"
    errors = resp.get("errors")
    if errors:
        first = errors[0] if isinstance(errors[0], dict) else {}
        return str(first.get("msg") or first.get("message") or "未知错误")
    return str(resp.get("msg", ""))


def is_auth_error(resp: dict) -> bool:
    if not isinstance(resp, dict):
        return False
    return bool(resp.get("auth")) or err_code(resp) in (40001, 401, 403)


_SENSITIVE_KEYS = {
    "token", "getSToken", "sToken", "authorization", "authorizationtoken",
    "cookie", "user_mobile", "user_student_no", "stoken",
}


def redact_for_log(value, depth: int = 0):
    if depth > 8:
        return "[truncated]"
    if isinstance(value, dict):
        return {
            k: ("[redacted]" if str(k).lower() in {x.lower() for x in _SENSITIVE_KEYS}
                else redact_for_log(v, depth + 1))
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [redact_for_log(v, depth + 1) for v in value[:100]]
    if isinstance(value, str) and len(value) > 300:
        return value[:300] + "…"
    return value


def short_json(value, limit: int = 420) -> str:
    return json.dumps(redact_for_log(value), ensure_ascii=False)[:limit]


def classify_reserve(resp: dict, field_name: str) -> tuple[str, int, str]:
    """Return (kind, code, message); kind in success/captcha/cookie/network/rejected."""
    if isinstance(resp, dict) and resp.get("_rest"):
        code = err_code(resp)
        msg = err_msg(resp)
        if is_auth_error(resp):
            return "cookie", code, msg or "登录态已失效，请更新登录"
        if resp.get("network") or code == -1:
            return "network", code, msg or "网络错误"
        if code == 200:
            data = resp.get("data")
            text = str(data) if isinstance(data, str) and data.strip() else (msg or "预约成功")
            return "success", code, text
        if "验证码" in msg or "captcha" in msg.lower():
            return "captcha", code, msg or "触发验证码"
        return "rejected", code, msg or "请求失败"
    code = err_code(resp)
    msg = err_msg(resp)
    if code == 1000:
        return "captcha", code, msg or "触发图片验证码"
    if code == 40001:
        return "cookie", code, msg or "Cookie 已失效"
    if code != 0:
        first = (resp.get("errors") or [{}])[0] if resp.get("errors") else {}
        kind = "network" if isinstance(first, dict) and (first.get("network") or code == -1) else "rejected"
        return kind, code, msg or "请求失败"
    try:
        value = resp["data"]["userAuth"]["reserve"][field_name]
    except (KeyError, TypeError):
        value = None
    # Success shapes seen in traceint docs vary: {code:0,data:{...}} or a
    # truthy scalar at reserve.reserveSeat.  A literal false is a failure.
    if value is False:
        return "rejected", 409, msg or "预约未成功（该座位可能已被占用）"
    return "success", code, msg or "预约成功"


def my_reserve_summary(resp: dict) -> dict:
    if isinstance(resp, dict) and resp.get("_rest"):
        records = ((resp.get("data") or {}).get("records") if isinstance(resp.get("data"), dict) else None) or []
        active = next((x for x in records if isinstance(x, dict) and not x.get("clockoutTime")), None)
        if active is None:
            return {"status": None, "seat_name": None, "lib_name": None, "date": None,
                    "exp_date_str": None, "id": None, "empty": True}
        return {
            "id": active.get("id"), "status": active.get("status"),
            "seat_name": active.get("seat") or active.get("seatName"),
            "lib_name": active.get("spaceName") or active.get("space_name"),
            "lib_id": active.get("spaceId") or active.get("space_id"),
            "date": active.get("resDate") or active.get("res_date"),
            "exp_date_str": active.get("clockoutTime") or active.get("plannedEndTime"),
            "clockin": active.get("clockinTime"),
        }
    try:
        reserve = resp["data"]["userAuth"]["reserve"]["reserve"] or {}
    except (KeyError, TypeError):
        reserve = {}
    return {
        "status": reserve.get("status"),
        "seat_name": reserve.get("seat_name"),
        "lib_name": reserve.get("lib_name"),
        "date": reserve.get("date"),
        "exp_date_str": reserve.get("exp_date_str"),
    }


def classify_prereserve(resp: dict) -> tuple[str, int, str]:
    """Classify the official 明日预约 save response.

    kinds: success / captcha / cookie / queue (40006) / network / rejected.
    """
    code = err_code(resp)
    msg = err_msg(resp)
    if code == 1000:
        return "captcha", code, msg or "触发图片验证码"
    if code == 40001:
        return "cookie", code, msg or "Cookie 已失效"
    if code == 40006:
        return "queue", code, msg or "当前选座需要先排队"
    if code != 0:
        first = (resp.get("errors") or [{}])[0] if resp.get("errors") else {}
        is_net = isinstance(first, dict) and (first.get("network") or code == -1)
        return ("network" if is_net else "rejected"), code, msg or "请求失败"
    try:
        value = resp["data"]["userAuth"]["prereserve"]["save"]
    except (KeyError, TypeError):
        value = None
    if value is False:
        return "rejected", 409, msg or "明日预约未成功（该座位可能已被占用）"
    return "success", code, msg or "明日预约成功"


def prereserve_summary(resp: dict) -> dict:
    try:
        obj = resp["data"]["userAuth"]["prereserve"]["prereserve"] or {}
    except (KeyError, TypeError):
        obj = {}
    if not isinstance(obj, dict):
        obj = {}
    return {
        "day": obj.get("day"), "id": obj.get("id"),
        "lib_id": obj.get("lib_id"), "lib_name": obj.get("lib_name"),
        "seat_key": obj.get("seat_key"), "seat_name": obj.get("seat_name"),
        "is_used": obj.get("is_used"),
    }


# ---------------------------------------------------------------- preferences

def build_candidates(seats: list[dict], prefs: list[dict],
                     provider: providers.Provider | None = None) -> list[dict]:
    """Build the ordered, de-duplicated candidate list.

    User priority is strict: named seats are tried in exactly the configured
    order and regex groups keep layout order, even if a seat currently looks
    occupied (it may become available at release).  Only the catch-all
    ``any`` group is sorted with currently-free seats first.  No real seat is
    dropped merely because it looks unavailable before release.
    """
    if provider is None:
        raise ValueError("build_candidates 需要 provider 以使用正确座位状态语义")
    real = [s for s in seats if providers.is_real_seat(s)]
    out, seen = [], set()

    def add(seat):
        key = seat.get("key")
        if key not in (None, "") and key not in seen:
            seen.add(key)
            out.append(seat)

    for p in prefs or []:
        if not isinstance(p, dict):
            continue
        mode = str(p.get("mode") or "").lower()
        if mode == "names":
            wanted = p.get("values") or []
            if not isinstance(wanted, list):
                wanted = [wanted]
            by_name = {}
            for s in real:
                by_name.setdefault(str(s.get("name")), s)
            for name in wanted:
                seat = by_name.get(str(name))
                if seat is not None:
                    add(seat)
        elif mode == "regex":
            try:
                pattern = re.compile(str(p.get("pattern") or "$^"))
            except re.error as exc:
                log.warning("偏好正则无效 %r：%s", p.get("pattern"), exc)
                continue
            for s in real:
                if pattern.search(str(s.get("name") or "")):
                    add(s)
        elif mode == "any":
            remaining = [s for s in real if s.get("key") not in seen]
            for s in sorted(remaining, key=lambda x: 0 if providers.is_free(provider, x) else 1):
                add(s)
    return out


def seat_counts(seats: list[dict], provider: providers.Provider) -> dict:
    counts = Counter()
    for s in seats:
        if providers.is_real_seat(s):
            counts[providers.seat_state(provider, s)] += 1
    return dict(counts)


# ---------------------------------------------------------------- timing / notifications

def parse_time(s: str):
    text = (s or "").strip()
    for fmt in ("%H:%M:%S", "%H:%M"):
        try:
            return datetime.strptime(text, fmt).time()
        except ValueError:
            continue
    raise ValueError(f"时间格式应为 HH:MM[:SS]：{s!r}")


def wait_until(target_local_ts: float, stop=None, *,
               clock=time.time, sleep=time.sleep) -> float:
    """Sleep until local unix timestamp after applying server-clock offset."""
    while True:
        if stop is not None and stop.is_set():
            raise InterruptedError
        remaining = target_local_ts - clock()
        if remaining <= 0:
            return clock()
        if remaining > 0.2:
            sleep(min(remaining - 0.15, 0.5))
        else:
            sleep(0.001)


def notify(cfg: dict, title: str, content: str) -> None:
    log.info("通知：%s | %s", title, content)
    token = str(cfg.get("pushplus_token") or "").strip()
    if token:
        try:
            requests.post("https://www.pushplus.plus/send", json={
                "token": token, "title": title, "content": content, "template": "txt",
            }, timeout=10)
        except Exception as exc:  # noqa: BLE001
            log.warning("PushPlus 推送失败：%s", exc)
    hook = str(cfg.get("wecom_webhook") or "").strip()
    if hook:
        try:
            requests.post(hook, json={"msgtype": "text",
                                      "text": {"content": f"{title}\n{content}"}}, timeout=10)
        except Exception as exc:  # noqa: BLE001
            log.warning("企业微信推送失败：%s", exc)


def _report(cb, ok, seat=None, reason="", message="", dry_run=False):
    if cb is None:
        return
    try:
        cb({
            "ok": bool(ok), "seat": seat, "reason": reason, "message": message,
            "dry_run": bool(dry_run), "simulated": bool(dry_run and ok),
            "at": datetime.now().strftime("%H:%M:%S"),
        })
    except Exception:  # noqa: BLE001
        log.exception("on_result 回调失败")


def _sleep_between(cfg: dict, sleep=time.sleep) -> None:
    delays = cfg.get("attempt_delay_ms") or [80, 150]
    if isinstance(delays, (int, float)):
        low = high = max(0.0, float(delays))
    else:
        try:
            low, high = max(0.0, float(delays[0])), max(0.0, float(delays[1]))
        except (ValueError, TypeError, IndexError):
            low, high = 80.0, 150.0
    if high < low:
        low, high = high, low
    sleep(random.uniform(low, high) / 1000.0)


def do_grab(cfg: dict, c: Client, cands: list[dict], reason: str, stop=None,
            on_result=None, *, dry_run: bool = False, sleep_fn=time.sleep) -> int:
    """Try candidates in order.  dry_run replaces every write with a local sim."""
    lib_id = int(cfg["lib_id"])
    max_n = max(1, int(cfg.get("max_attempts", 10)))
    provider = c.provider
    field_name = provider.reserve_field
    fail_first = max(0, int(cfg.get("dry_run_fail_first", 1)))
    log.info("%s开始：%s，候选 %d 个，本次最多尝试 %d",
             "[演练/不提交] " if dry_run else "", reason, len(cands), max_n)
    last = None
    for idx, seat in enumerate(cands[:max_n], 1):
        if stop is not None and stop.is_set():
            log.info("已手动停止")
            _report(on_result, False, reason="stopped", message="已停止", dry_run=dry_run)
            return 4
        name, key = seat.get("name"), seat.get("key")
        t0 = time.time()

        if dry_run:
            if idx <= fail_first:
                resp = {"simulated": True, "code": 409, "msg": "演练：模拟该座位已被占用"}
                kind = "rejected"
                log.info("[演练] 尝试 %d/%d %s(%s) -> 模拟占用，继续降级",
                         idx, min(max_n, len(cands)), name, key)
                _sleep_between(cfg, sleep_fn)
                last = resp
                continue
            simulated = {
                "simulated": True, "code": 0, "msg": "演练：未提交真实预约",
                "seat": name, "lib_id": lib_id,
            }
            log.info("[演练] 尝试 %d/%d %s(%s) -> 模拟成功（未发送预约请求）",
                     idx, min(max_n, len(cands)), name, key)
            _report(on_result, True, seat=str(name), reason="ok",
                    message=f"演练完成：未提交真实预约；按顺序模拟到「{name}」成功",
                    dry_run=True)
            return 0

        resp = c.reserve(lib_id, key)
        cost = (time.time() - t0) * 1000
        kind, code, msg = classify_reserve(resp, field_name)
        log.info("尝试 %d/%d %s(%s) %.0fms -> %s code=%s %s",
                 idx, min(max_n, len(cands)), name, key, cost, kind, code,
                 short_json(resp, 300))
        last = resp
        if kind == "success":
            log.info("预约成功：%s", name)
            sleep_fn(0.5)
            verify = c.my_reserve()
            summary = my_reserve_summary(verify)
            log.info("只读复核：%s", short_json(summary, 300))
            notify(cfg, "抢座成功",
                   f"{name} 已预约\n只读复核：{short_json(summary, 260)}")
            _report(on_result, True, seat=str(name), reason="ok",
                    message=f"{name} 已预约")
            return 0
        if kind == "captcha":
            notify(cfg, "抢座需要验证码", f"{name} 触发验证码，已停止；请到官方页面手动处理")
            _report(on_result, False, seat=str(name), reason="captcha",
                    message="触发验证码：已停止，不识别、不绕过，请到官方页面手动处理")
            return 3
        if kind == "cookie":
            label = auth_label(c.provider)
            notify(cfg, f"{label}已过期", f"请点击「更新登录」重新授权 {c.provider.base_url}")
            _report(on_result, False, reason="cookie", message=f"{label}已失效，请更新登录")
            return 2
        if kind == "network":
            # A timeout/reset/non-JSON response after sending a POST is an
            # indeterminate write: the server may already have reserved it.
            # Never replay or downgrade automatically in that case.
            detail = ("预约请求结果未知（网络错误/超时/非 JSON）；请先到官方页面核对是否已预约，"
                      "不要盲目重试或抢第二个座位：" + (msg or err_msg(resp))[:120])
            log.error(detail)
            notify(cfg, "预约结果未知，请人工核对", detail)
            _report(on_result, False, seat=str(name), reason="network", message=detail)
            return 1
        _sleep_between(cfg, sleep_fn)

    detail = "候选座位全部失败"
    if last is not None and isinstance(last, dict) and last.get("simulated"):
        detail = "演练：候选均被模拟占用（未提交任何真实预约）"
    else:
        detail = "候选座位全部失败，最后响应：" + short_json(last or {}, 220)
    if not dry_run:
        notify(cfg, "抢座失败", detail)
    _report(on_result, False, reason="no_seat", message=detail, dry_run=dry_run)
    return 1


def do_prereserve(cfg: dict, c: Client, lib_id: int, cands: list[dict], reason: str,
                  stop=None, on_result=None, *, dry_run: bool = False,
                  sleep_fn=time.sleep, clock=time.time) -> int:
    """Official 明日预约 (next-day) attempt loop: save → optional queue → retry.

    Unlike same-day reserveSeat, this calls prereserve.save, and code 40006
    enters the official WebSocket queue before the SAME candidate is retried.
    It never auto-replays an indeterminate network write.
    """
    # 2027 新版用同一个 GET /library-reservation/yuyue，仅多传 resDate；
    # 没有 prereserve.save、没有 40006，也没有 WebSocket 排队。
    if providers.is_new_ncu(c.provider):
        return do_grab(cfg, c, cands, reason, stop=stop, on_result=on_result,
                       dry_run=dry_run, sleep_fn=sleep_fn)
    max_n = max(1, int(cfg.get("max_attempts", 10)))
    fail_first = max(0, int(cfg.get("dry_run_fail_first", 1)))
    log.info("%s开始明日预约：%s，lib_id=%s，候选 %d 个，本次最多尝试 %d",
             "[演练/不提交] " if dry_run else "", reason, lib_id, len(cands), max_n)
    last = None
    for idx, seat in enumerate(cands[:max_n], 1):
        if stop is not None and stop.is_set():
            log.info("已手动停止")
            _report(on_result, False, reason="stopped", message="已停止", dry_run=dry_run)
            return 4
        name, key = seat.get("name"), seat.get("key")
        if dry_run:
            if idx <= fail_first:
                log.info("[演练] 明日预约 %d/%d %s(%s) -> 模拟占用，继续降级",
                         idx, min(max_n, len(cands)), name, key)
                _sleep_between(cfg, sleep_fn)
                last = {"simulated": True, "code": 409}
                continue
            log.info("[演练] 明日预约 %d/%d %s(%s) -> 模拟成功（未发送 save mutation）",
                     idx, min(max_n, len(cands)), name, key)
            _report(on_result, True, seat=str(name), reason="ok", dry_run=True,
                    message=f"演练完成：未提交明日预约；按顺序模拟到「{name}」成功")
            return 0

        t0 = clock()
        resp = c.prereserve_save(lib_id, key)
        kind, code, msg = classify_prereserve(resp)
        log.info("明日预约尝试 %d/%d %s(%s) %.0fms -> %s code=%s %s",
                 idx, min(max_n, len(cands)), name, key, (clock() - t0) * 1000,
                 kind, code, short_json(resp, 300))
        last = resp
        if kind == "queue":
            log.info("明日预约返回 40006，进入官方 WebSocket 排队（不换座/不并发）…")
            qres = c.prereserve_queue(
                timeout=float(cfg.get("prereserve_queue_timeout_seconds", 300)),
                stop=stop, log_fn=lambda m: log.info("明日预约排队：%s", m),
            )
            if not qres.get("ok"):
                qkind = qres.get("reason") or "queue"
                if qkind == "stopped":
                    _report(on_result, False, reason="stopped", message="排队时已停止")
                    return 4
                if qkind == "cookie":
                    notify(cfg, "Cookie 已过期", "明日预约排队时登录失效，请更新 Cookie")
                    _report(on_result, False, reason="cookie", message="排队时 Cookie 已失效")
                    return 2
                detail = "明日预约排队未成功：" + str(qres.get("error") or "未知错误")[:160]
                notify(cfg, "明日预约排队失败", detail)
                _report(on_result, False, seat=str(name), reason="queue", message=detail)
                return 1
            log.info("排队成功：%s；立即重发同一候选的 save", qres.get("message") or "ready")
            resp = c.prereserve_save(lib_id, key)
            kind, code, msg = classify_prereserve(resp)
            log.info("排队后重发同一座位 %s(%s) -> %s code=%s %s",
                     name, key, kind, code, short_json(resp, 300))
            last = resp
        if kind == "success":
            log.info("明日预约成功：%s", name)
            sleep_fn(0.5)
            verify = c.prereserve_status()
            summary = prereserve_summary(verify)
            log.info("明日预约只读复核：%s", short_json(summary, 320))
            notify(cfg, "明日预约成功",
                   f"次日 {name} 已预约\n只读复核：{short_json(summary, 260)}")
            _report(on_result, True, seat=str(name), reason="ok",
                    message=f"明日预约成功：{name}（次日）")
            return 0
        if kind == "captcha":
            notify(cfg, "明日预约需要验证码", f"{name} 触发验证码，已停止；请到官方页面手动处理")
            _report(on_result, False, seat=str(name), reason="captcha",
                    message="明日预约触发验证码：已停止，不识别、不绕过，请到官方页面手动处理")
            return 3
        if kind == "cookie":
            notify(cfg, "Cookie 已过期", "请重新抓取 seat-lib.ncu.edu.cn 的 Cookie 并更新 cookie.txt")
            _report(on_result, False, reason="cookie", message="Cookie 已失效，请重新抓取")
            return 2
        if kind == "network":
            detail = ("明日预约请求结果未知（网络错误/超时/非 JSON）；请先到官方页面核对是否已预约，"
                      "不要盲目重试或换第二个座位：" + (msg or err_msg(resp))[:120])
            log.error(detail)
            notify(cfg, "明日预约结果未知，请人工核对", detail)
            _report(on_result, False, seat=str(name), reason="network", message=detail)
            return 1
        _sleep_between(cfg, sleep_fn)
    detail = "明日预约候选座位全部失败"
    if isinstance(last, dict) and last.get("simulated"):
        detail = "演练：明日预约候选均被模拟占用（未提交任何真实明日预约）"
    elif last is not None:
        detail += "，最后响应：" + short_json(last, 220)
    if not dry_run:
        notify(cfg, "明日预约失败", detail)
    _report(on_result, False, reason="no_seat", message=detail, dry_run=dry_run)
    return 1


# ---------------------------------------------------------------- CLI

def _print_libs(cfg: dict, libs: list[dict], provider: providers.Provider) -> None:
    kw = [str(x).lower() for x in cfg.get("venue_keywords") or []]
    gkw = [str(x).lower() for x in cfg.get("group_keywords") or []]
    if providers.is_new_ncu(provider):
        print("\n场馆/阅览空间列表（新版：build_id 馆舍 / lib_id 空间）：")
        for lib in libs:
            has_total = lib.get("seats_total")
            print(
                f"  lib_id={lib.get('lib_id'):<6} build_id={lib.get('build_id'):<4} "
                f"{'开放' if lib.get('is_open') else '关闭'} "
                f"余{lib.get('seats_has', '-')}/{has_total if has_total is not None else '-'} "
                f"{lib.get('campus_name') or '-'} · {lib.get('lib_floor', '-')}F  "
                f"{lib.get('lib_name')}"
            )
        return
    print("\n场馆列表（按接口返回；[] 内为 lib_group_id / lib_type）：")
    for lib in libs:
        rt = lib.get("lib_rt") or {}
        group = lib.get("group_name") or ""
        mark = ""
        text = (group + " " + str(lib.get("lib_name") or "")).lower()
        if gkw and not any(k in (group or "").lower() for k in gkw):
            mark = "  [被 group_keywords 排除]"
        elif kw and not any(k in text for k in kw):
            mark = "  [不在 venue_keywords]"
        print(
            f"  lib_id={lib.get('lib_id'):<6} [{lib.get('lib_group_id')}/{lib.get('lib_type')}] "
            f"{'关闭' if lib.get('is_open') is False else '开放'} "
            f"余{rt.get('seats_has', '-')}/{rt.get('seats_total', '-')} "
            f"{rt.get('open_time_str') or '-'}-{rt.get('close_time_str') or '-'} "
            f"advance={rt.get('advance_booking')}  组={group or '-'}  {lib.get('lib_name')}{mark}"
        )


def choose_library(cfg: dict, libs: list[dict]) -> dict | None:
    lib_id = _to_int(cfg.get("lib_id"))
    if lib_id:
        return next((x for x in libs if _to_int(x.get("lib_id")) == lib_id), None)
    gkw = [str(x).lower() for x in cfg.get("group_keywords") or []]
    kw = [str(x).lower() for x in cfg.get("venue_keywords") or []]
    if not gkw and not kw:
        return None
    hits = []
    for lib in libs:
        group = str(lib.get("group_name") or "").lower()
        text = group + " " + str(lib.get("lib_name") or "").lower()
        if gkw and not any(k in group for k in gkw):
            continue
        if kw and not any(k in text for k in kw):
            continue
        hits.append(lib)
    return hits[0] if len(hits) == 1 else None


def cmd_check(cfg: dict, c: Client) -> int:
    provider = c.provider
    me = c.me()
    cu = providers.extract_user(me)
    if err_code(me) or not cu:
        log.error("%s无效或无权限：%s (code=%s)", auth_label(provider), err_msg(me), err_code(me))
        return 2
    log.info("登录有效：%s / %s @ %s", cu.get("user_student_name"),
             cu.get("user_student_no"), cu.get("user_sch") or cu.get("sch", {}).get("sch_name"))
    if cu.get("user_deny"):
        log.warning("账号限制：%s", short_json(cu["user_deny"], 240))

    libs, raw = c.libs()
    if not libs:
        log.error("场馆列表为空：%s", err_msg(raw) or "响应无 libs")
        return 1
    _print_libs(cfg, libs, provider)
    record_user = bool(getattr(c, "_last_record_user", False))
    if record_user:
        log.warning("接口报告 isRecordUser=true（固定座位模式）；普通座位预约流程可能不适用")

    target = choose_library(cfg, libs)
    if target is None:
        if _to_int(cfg.get("lib_id")):
            print("\n[!] config.lib_id 不在返回的场馆列表中，请重新 --check 并填写 lib_id")
        else:
            print("\n[!] 还未选定唯一场馆：把 lib_id（和 lib_type）写入 config.json，"
                  "或设置 group_keywords/venue_keywords 使匹配唯一")
        return 0
    lib_id, lib_type = _to_int(target.get("lib_id")), _to_int(target.get("lib_type"))
    lay, raw = c.layout(lib_id, lib_type)
    if lay is None:
        log.error("座位图获取失败：%s", short_json(raw, 400))
        return 1
    seats = lay.get("seats") or []
    print(f"\n场馆：{target.get('lib_name')}（lib_id={lib_id}, lib_type={lib_type}）")
    print(f"座位对象 {lay.get('seats_total')} 个；状态统计（仅 type=1）：{seat_counts(seats, provider)}")
    cands = build_candidates(seats, cfg.get("seat_preferences") or [], provider)
    print(f"偏好命中 {len(cands)} 个，前 10：")
    for s in cands[:10]:
        st = providers.seat_state(provider, s) if providers.is_real_seat(s) else "fixture"
        print("   ", s.get("name"), s.get("key"), "state=", st)
    saved_layout = lay if providers.is_new_ncu(provider) else raw
    (HERE / "layout.json").write_text(
        json.dumps(saved_layout, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"\n原始座位图已存 {HERE / 'layout.json'}")
    return 0


def cmd_rules(cfg: dict, c: Client, lib_id: int) -> int:
    rule, raw = c.rule(lib_id)
    if rule is None:
        log.error("规则读取失败：%s", short_json(raw, 400))
        return 1
    print(json.dumps(rule, ensure_ascii=False, indent=2))
    return 0


def run_timed(cfg: dict, c: Client, *, now_mode: bool, time_str: str,
              dry_run: bool, stop=None, on_result=None, clock=time.time,
              sleep=time.sleep) -> int:
    """Full schedule used by CLI and GUI: check → clock → countdown → prefetch →
    trigger → preference-ordered attempts.  With dry_run no reserve call occurs."""
    provider = c.provider
    me = c.me()
    cu = providers.extract_user(me)
    if err_code(me) or not cu:
        label = auth_label(provider)
        if not dry_run:
            notify(cfg, f"{label}失效", f"{err_msg(me)}，请点击更新登录")
        log.error("%s无效：%s", label, err_msg(me))
        return 2
    log.info("登录有效：%s", cu.get("user_student_name") or cu.get("user_nick") or "已登录")

    if not now_mode:
        c.sync_clock()

    prefetch = max(0, int(cfg.get("prefetch_seconds", 90)))
    advance_ms = max(0, int(cfg.get("advance_ms", 120)))
    now_dt = datetime.fromtimestamp(clock())
    target_dt = datetime.combine(now_dt.date(), parse_time(time_str))
    target_ts = target_dt.timestamp()
    target_local = target_ts - c.offset
    if not now_mode and target_local <= clock():
        log.error("已过触发时间 %s，用 --now 立即尝试或修改 trigger_time", time_str)
        return 1

    if not now_mode:
        log.info("等待至 %s，提前 %ds 预取（%s）", target_dt.strftime("%H:%M:%S"),
                 prefetch, "演练/不提交" if dry_run else "真实模式")
        wait_until(target_local - prefetch, stop, clock=clock, sleep=sleep)

    lib_id = _to_int(cfg.get("lib_id"))
    lib_type = _to_int(cfg.get("lib_type"))
    log.info("获取座位图（lib_id=%s, lib_type=%s）…", lib_id, lib_type)
    lay, raw = c.layout(lib_id, lib_type)
    if lay is None:
        msg = "座位图获取失败：" + short_json(raw, 300)
        log.error(msg)
        if not dry_run:
            notify(cfg, "座位图获取失败", msg)
        return 1
    cands = build_candidates(lay.get("seats") or [], cfg.get("seat_preferences") or [], provider)
    log.info("座位图 %s 个；偏好命中 %d 个", lay.get("seats_total"), len(cands))
    if not cands:
        log.error("没有匹配的候选座位，请检查 seat_preferences")
        return 1
    if not now_mode:
        wait_until(target_local - advance_ms / 1000.0, stop, clock=clock, sleep=sleep)
    log.info("触发时刻：%s（提前 %dms）", datetime.fromtimestamp(clock()).strftime("%H:%M:%S.%f")[:-3],
             advance_ms)
    return do_grab(cfg, c, cands, "立即" if now_mode else f"定时 {time_str}",
                   stop=stop, on_result=on_result, dry_run=dry_run, sleep_fn=sleep)


def run_tomorrow(cfg: dict, c: Client, *, now_mode: bool, time_str: str,
                 dry_run: bool, stop=None, on_result=None, clock=time.time,
                 sleep=time.sleep) -> int:
    """Official 明日预约 scheduler: login → clock → prefetch tomorrow layout →
    wait until 17:00 → prereserve.save with preference/downgrade + 40006 queue."""
    if not providers.supports_tomorrow(c.provider):
        log.error("当前 API profile 没有明日预约接口")
        return 1
    provider = c.provider
    tomorrow_date = (datetime.fromtimestamp(clock()).date() + timedelta(days=1)).isoformat()
    if providers.is_new_ncu(provider):
        c.res_date = tomorrow_date
    me = c.me()
    cu = providers.extract_user(me)
    if err_code(me) or not cu:
        label = auth_label(provider)
        if not dry_run:
            notify(cfg, f"{label}失效", f"{err_msg(me)}，请点击更新登录")
        log.error("%s无效：%s", label, err_msg(me))
        return 2
    log.info("登录有效：%s", cu.get("user_student_name") or cu.get("user_nick") or "已登录")

    if not now_mode:
        c.sync_clock()
    prefetch = max(0, int(cfg.get("prefetch_seconds", 90)))
    advance_ms = max(0, int(cfg.get("tomorrow_advance_ms", 0)))
    now_dt = datetime.fromtimestamp(clock())
    target_dt = datetime.combine(now_dt.date(), parse_time(time_str))
    target_local = target_dt.timestamp() - c.offset
    if not now_mode and target_local <= clock():
        log.error("已过明日预约触发时间 %s；可用 --now 立即尝试（官方窗口内）或修改 tomorrow_trigger_time", time_str)
        return 1

    if not dry_run and providers.is_new_ncu(provider):
        current = c.my_reserve()
        if is_auth_error(current):
            log.error("登录态已失效：%s", err_msg(current))
            return 2
        if str(current.get("code")) == "200":
            records = ((current.get("data") or {}).get("records") or [])
            existing = next((x for x in records if isinstance(x, dict)
                             and str(x.get("resDate") or "") == tomorrow_date
                             and not x.get("clockoutTime")), None)
            if existing is not None:
                log.info("次日已有预约，无需重复提交：%s", short_json(existing, 320))
                _report(on_result, True, seat=str(existing.get("seat") or ""),
                        reason="already", message=f"次日已有预约（{tomorrow_date}），未重复提交")
                return 0
        else:
            log.warning("读取已有预约失败（继续尝试，提交后仍会复核）：%s", err_msg(current))
    elif not dry_run:
        st_raw = c.prereserve_status()
        if err_code(st_raw) == 40001:
            log.error("Cookie 已失效：%s", err_msg(st_raw))
            return 2
        if err_code(st_raw):
            log.warning("读取已有明日预约失败（继续尝试，提交后仍会复核）：%s", err_msg(st_raw))
        else:
            existing = prereserve_summary(st_raw)
            if any(existing.get(k) not in (None, "", 0, False) for k in
                   ("id", "seat_name", "seat_key", "lib_id")):
                log.info("已有明日预约，无需重复提交：%s", short_json(existing, 320))
                _report(on_result, True, seat=str(existing.get("seat_name") or ""),
                        reason="already", message="次日已有预约，未重复提交")
                return 0
    else:
        log.info("[演练] 不检查已有明日预约；不会发送预约请求")

    if not now_mode:
        log.info("等待至 %s（提前 %ds 预取明日座位图，%s）", target_dt.strftime("%H:%M:%S"),
                 prefetch, "演练/不提交" if dry_run else "真实模式")
        wait_until(target_local - prefetch, stop, clock=clock, sleep=sleep)

    lib_id = _to_int(cfg.get("lib_id"))
    log.info("获取明日预约座位图（lib_id=%s）…", lib_id)
    if providers.is_new_ncu(provider):
        log.info("获取新版明日座位图（space_id=%s，resDate=%s）…", lib_id, tomorrow_date)
        lay, raw = c.layout(lib_id, 0)
    else:
        log.info("获取明日预约座位图（lib_id=%s）…", lib_id)
        lay, raw = c.prereserve_layout(lib_id)
    if lay is None:
        msg = "明日预约座位图获取失败：" + short_json(raw, 300)
        log.error(msg)
        if not dry_run:
            notify(cfg, "明日预约座位图失败", msg)
        return 1
    cands = build_candidates(lay.get("seats") or [], cfg.get("seat_preferences") or [], c.provider)
    log.info("明日座位图 seats_total=%s、seats_used=%s；真实座位 %d；偏好命中 %d",
             lay.get("seats_total"), lay.get("seats_used"),
             sum(1 for s in lay.get("seats") or [] if providers.is_real_seat(s)), len(cands))
    if not cands:
        log.error("明日预约没有匹配的候选座位，请检查 seat_preferences")
        return 1
    if not now_mode:
        wait_until(target_local - advance_ms / 1000.0, stop, clock=clock, sleep=sleep)
    log.info("明日预约触发时刻：%s（提前 %dms）",
             datetime.fromtimestamp(clock()).strftime("%H:%M:%S.%f")[:-3], advance_ms)
    if providers.is_new_ncu(provider):
        cfg["_res_date"] = tomorrow_date
    return do_prereserve(
        cfg, c, lib_id, cands, "立即" if now_mode else f"明日预约 {time_str}",
        stop=stop, on_result=on_result, dry_run=dry_run,
        sleep_fn=sleep, clock=clock,
    )


def main(argv=None):
    ap = argparse.ArgumentParser(description="NCU-adapted LibSeat CLI")
    ap.add_argument("--check", action="store_true", help="只读：登录态、场馆、座位图/偏好")
    ap.add_argument("--rules", action="store_true", help="只读：打印 libRule")
    ap.add_argument("--now", action="store_true", help="立即按偏好尝试")
    ap.add_argument("--dry-run", action="store_true", help="演练：绝不调用预约 mutation")
    ap.add_argument("--tomorrow", action="store_true", help="明日预约（新版 resDate；旧版 prereserve.save）")
    ap.add_argument("--cancel", action="store_true", help="取消本人当前预约（写操作，需同时给 --yes）")
    ap.add_argument("--yes", action="store_true", help="确认执行 --cancel")
    ap.add_argument("--at", help="覆盖 trigger_time，HH:MM:SS")
    ap.add_argument("--lib-id", type=int, help="覆盖 config.lib_id（配合 --rules 或 --check）")
    ap.add_argument("--config", default=str(HERE / "config.json"), help="配置文件路径")
    ap.add_argument("--data-dir", default=None, help="读取登录态文件的目录（默认配置文件目录）")
    args = ap.parse_args(argv)

    setup_logging()
    try:
        cfg = read_config(args.config)
        base_dir = Path(args.data_dir).resolve() if args.data_dir else Path(args.config).resolve().parent
        if args.lib_id is not None:
            cfg["lib_id"] = args.lib_id
        _path, _text, bundle = load_auth(base_dir, cfg)
        c = Client.from_config(cfg, _text)
    except (ConfigError, ValueError, FileNotFoundError) as exc:
        print(f"[!] {exc}", file=sys.stderr)
        return 1

    if args.check:
        return cmd_check(cfg, c)
    if args.rules:
        lib_id = _to_int(cfg.get("lib_id"))
        if not lib_id:
            print("[!] 请先 --check 并填写 lib_id", file=sys.stderr)
            return 1
        return cmd_rules(cfg, c, lib_id)
    if args.cancel:
        if not args.yes:
            print("[!] --cancel 会调用 reserveCancle 释放当前本人预约；确认请同时加 --yes。", file=sys.stderr)
            return 1
        resp = c.cancel_current()
        field = "yuyue" if providers.is_new_ncu(c.provider) else c.provider.operations["cancel"].name
        kind, code, msg = classify_reserve(resp, field)
        if kind == "success":
            log.info("取消当前预约成功")
            notify(cfg, "NCU LibSeat 已取消预约", "已按你的确认发送取消请求，请到官方页面核对状态。")
            return 0
        log.error("取消预约失败：%s (code=%s)", msg, code)
        return 2 if kind == "cookie" else 1
    if not _to_int(cfg.get("lib_id")):
        print("[!] config.json 里 lib_id 还没填，先跑 --check", file=sys.stderr)
        return 1

    time_str = args.at or str(
        cfg.get("tomorrow_trigger_time", "17:00:00") if args.tomorrow
        else cfg.get("trigger_time") or "07:45:00"
    )
    if not args.now:
        # CLI preflight before waiting: same known-expiry gate as the HTTP API.
        target_dt = datetime.combine(datetime.now().date(), parse_time(time_str))
        ok, why, _st = check_auth_window(bundle, cfg, target_dt.timestamp(), provider=c.provider)
        if not ok:
            print(f"[!] {why}", file=sys.stderr)
            return 2
    else:
        ok, why, _st = check_auth_window(bundle, cfg, provider=c.provider)
        if not ok and not args.dry_run:
            print(f"[!] {why}", file=sys.stderr)
            return 2

    def on_result(res):
        label = "演练结果" if res.get("dry_run") else "结果"
        log.info("%s：%s", label, short_json(res, 400))

    if args.tomorrow:
        return run_tomorrow(cfg, c, now_mode=args.now, time_str=time_str,
                            dry_run=args.dry_run, on_result=on_result)
    return run_timed(cfg, c, now_mode=args.now, time_str=time_str,
                     dry_run=args.dry_run, on_result=on_result)


if __name__ == "__main__":
    sys.exit(main())
