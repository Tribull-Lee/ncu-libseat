#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Protocol profiles for the two known traceint-family deployments.

Nothing in bot.py/server.py owns a school hostname.  The selected profile and
its URL/path/transport come from config.json's ``api`` block; the presets here
only supply defaults and GraphQL documents.

Verified against the NCU deployment on 2026-12-24 (read-only):
  * https://seat-lib.ncu.edu.cn/index.php/index/boot.html -> WeChat OAuth
  * POST https://seat-lib.ncu.edu.cn/index.php/graphql/ (form encoded)
  * official SPA: https://seat-lib.ncu.edu.cn/web/ (static/js/index.f2f23a6a.js)
"""
from __future__ import annotations

from dataclasses import dataclass
from textwrap import dedent
from urllib.parse import urlparse


class ConfigError(ValueError):
    """The api/config block cannot be turned into a safe provider."""


@dataclass(frozen=True)
class Operation:
    name: str
    document: str


@dataclass(frozen=True)
class Provider:
    key: str
    label: str
    base_url: str
    graphql_url: str
    login_url: str
    queue_ws_path: str
    transport: str
    reserve_field: str
    seat_semantics: str
    origin: str
    web_referer: str
    extra_headers: dict[str, str]
    operations: dict[str, Operation]
    # 2027 掌上南大 REST profile.  Legacy GraphQL profiles leave these empty.
    api_url: str = ""
    site_url: str = ""
    auth_mode: str = "cookie"


Q_NCU_ME = dedent("""\
    query getCurrentUser {
      userAuth {
        currentUser {
          user_id user_nick user_student_no user_student_name
          user_sch user_sch_id area_name
          user_deny { deny_deadline }
          sch { sch_id sch_name }
        }
      }
    }
""")

Q_NCU_LIBS = dedent("""\
    query list {
      userAuth {
        reserve {
          libs(libType: -1) {
            lib_id lib_name lib_floor lib_type is_open lib_group_id lib_comment
            lib_rt {
              seats_total seats_used seats_booking seats_has reserve_ttl
              open_time open_time_str close_time close_time_str advance_booking
            }
          }
          libGroups { id group_name }
          reserve { isRecordUser }
        }
        rule { signRule }
      }
    }
""")

Q_NCU_LAYOUT = dedent("""\
    query libLayout($libId: Int, $libType: Int) {
      userAuth {
        reserve {
          libs(libType: $libType, libId: $libId) {
            lib_id is_open lib_floor lib_name lib_type
            lib_layout {
              seats_total seats_booking seats_used max_x max_y
              seats { x y key type name seat_status status }
            }
          }
        }
      }
    }
""")

Q_NCU_RULE = dedent("""\
    query libRule($libId: Int!) {
      userAuth {
        reserve {
          libRule(libId: $libId) {
            advance_booking lib_seat_ttl lib_hold_ttl lib_renew_time hold_reason
            close_start_date close_end_date
            open_time open_time_str close_time close_time_str lib_validate_time
          }
        }
      }
    }
""")

Q_NCU_RESERVE = dedent("""\
    mutation reserveSeat($libId: Int!, $seatKey: String!, $captchaCode: String, $captcha: String!) {
      userAuth {
        reserve {
          reserveSeat(
            libId: $libId
            seatKey: $seatKey
            captchaCode: $captchaCode
            captcha: $captcha
          )
        }
      }
    }
""")

Q_NCU_MY_RESERVE = dedent("""\
    query reserve {
      userAuth {
        reserve {
          reserve {
            token status user_id user_nick sch_name lib_id lib_name lib_floor
            seat_key seat_name date exp_date exp_date_str validate_date
            diff diff_str mistakeNum hold_date timerange
          }
          getSToken
        }
      }
    }
""")

Q_NCU_CANCEL = dedent("""\
    mutation reserveCancle($sToken: String!) {
      userAuth {
        reserve {
          reserveCancle(sToken: $sToken) {
            timerange img hours mins per
          }
        }
      }
    }
""")

# The official "明日预约" (tomorrow booking) flow is a separate GraphQL branch
# from today's reserveSeat.  Extracted from the NCU bundle pages-prereserve-seat
# (module d0b7), 2026-12-25.
Q_NCU_PRE_LIBS = dedent("""\
    query prereserveLibs {
      userAuth {
        prereserve {
          libs { is_open lib_floor lib_group_id lib_id lib_name num seats_total }
        }
      }
    }
""")

Q_NCU_PRE_LAYOUT = dedent("""\
    query libLayout($libId: Int!) {
      userAuth {
        prereserve {
          libLayout(libId: $libId) {
            max_x max_y seats_booking seats_total seats_used
            seats { key name seat_status status type x y }
          }
        }
      }
    }
""")

Q_NCU_PRE_STATUS = dedent("""\
    query prereserve {
      userAuth {
        prereserve {
          prereserve { day lib_id seat_key seat_name is_used id lib_name }
        }
      }
    }
""")

Q_NCU_PRE_SAVE = dedent("""\
    mutation save($key: String!, $libid: Int!, $captchaCode: String, $captcha: String) {
      userAuth {
        prereserve {
          save(key: $key, libId: $libid, captcha: $captcha, captchaCode: $captchaCode)
        }
      }
    }
""")

Q_NCU_PRE_AUTO = dedent("""\
    mutation autoReserve($captchaCode: String, $captcha: String, $libId: Int) {
      userAuth {
        prereserve {
          autoReserve(captcha: $captcha, captchaCode: $captchaCode, libId: $libId)
        }
      }
    }
""")

Q_NCU_PRE_CANCEL = dedent("""\
    mutation cancle {
      userAuth { prereserve { cancle } }
    }
""")

# Legacy profile: ported from NJX912/libseat at commit 1b61ceb.  This keeps
# the original traceint GraphQL documents so a different deployment can still
# be selected from config without changing code.
Q_LEGACY_ME = dedent("""\
    query getCurrentUser {
      userAuth { currentUser {
        user_id user_nick user_student_no user_student_name
        user_sch user_deny { deny_deadline deny_reason }
      } }
    }
""")

Q_LEGACY_LIBS = dedent("""\
    query list {
      userAuth { reserve { libs(libType: -1) {
        lib_id lib_name lib_floor lib_type is_open
        lib_rt { seats_total seats_has open_time_str close_time_str advance_booking }
      } } }
    }
""")

Q_LEGACY_LAYOUT = dedent("""\
    query libLayout($libId: Int, $libType: Int) {
      userAuth { reserve { libs(libType: $libType, libId: $libId) {
        lib_layout {
          seats_total seats_booking seats_used
          seats { x y key type name seat_status status }
        }
      } } }
    }
""")

Q_LEGACY_RULE = dedent("""\
    query libRule($libId: Int!) {
      userAuth {
        reserve {
          libRule(libId: $libId) {
            advance_booking open_time open_time_str close_time close_time_str
            lib_seat_ttl lib_hold_ttl lib_renew_time
          }
        }
      }
    }
""")

Q_LEGACY_RESERVE = dedent("""\
    mutation reserueSeat($libId: Int!, $seatKey: String!, $captchaCode: String, $captcha: String!) {
      userAuth { reserve { reserueSeat(
        libId: $libId, seatKey: $seatKey, captchaCode: $captchaCode, captcha: $captcha
      ) } }
    }
""")

Q_LEGACY_MY_RESERVE = dedent("""\
    query reserve {
      userAuth { reserve { reserve { status token seat_name lib_name } getSToken } }
    }
""")

Q_LEGACY_CANCEL = dedent("""\
    mutation reserveCancle($sToken: String!) {
      userAuth { reserve { reserveCancle(sToken: $sToken) } }
    }
""")


def _ops(mapping):
    return {key: Operation(name, doc) for key, (name, doc) in mapping.items()}


PRESETS = {
    "ncu_zxsyy": {
        "label": "南昌大学（掌上南大 · 新版图书馆预约）",
        "base_url": "https://zxsyy.ncu.edu.cn",
        "api_url": "https://zxsyy.ncu.edu.cn:9443",
        "login_path": "/#/pages/login/library-login",
        "web_path": "/",
        "transport": "rest",
        "auth_mode": "token",
        "extra_headers": {},
        "operations": {},
    },
    "ncu": {
        "label": "南昌大学（seat-lib / traceint 校内部署）",
        "base_url": "https://seat-lib.ncu.edu.cn",
        "graphql_path": "/index.php/graphql/",
        "login_path": "/index.php/index/boot.html",
        "web_path": "/web/",
        "transport": "form",
        "extra_headers": {},
        "operations": _ops({
            "me": ("getCurrentUser", Q_NCU_ME),
            "libs": ("list", Q_NCU_LIBS),
            "layout": ("libLayout", Q_NCU_LAYOUT),
            "rule": ("libRule", Q_NCU_RULE),
            "reserve": ("reserveSeat", Q_NCU_RESERVE),
            "my_reserve": ("reserve", Q_NCU_MY_RESERVE),
            "cancel": ("reserveCancle", Q_NCU_CANCEL),
            "pre_libs": ("prereserveLibs", Q_NCU_PRE_LIBS),
            "pre_layout": ("libLayout", Q_NCU_PRE_LAYOUT),
            "pre_status": ("prereserve", Q_NCU_PRE_STATUS),
            "pre_save": ("save", Q_NCU_PRE_SAVE),
            "pre_auto": ("autoReserve", Q_NCU_PRE_AUTO),
            "pre_cancel": ("cancle", Q_NCU_PRE_CANCEL),
        }),
    },
    "traceint": {
        "label": "我去图书馆（traceint 公共云端）",
        "base_url": "https://wechat.v2.traceint.com",
        "graphql_path": "/index.php/graphql/",
        "login_path": "/index.php/index/boot",
        "web_path": "/",
        "transport": "json",
        "extra_headers": {"App-Version": "2.2.9"},
        "operations": _ops({
            "me": ("getCurrentUser", Q_LEGACY_ME),
            "libs": ("list", Q_LEGACY_LIBS),
            "layout": ("libLayout", Q_LEGACY_LAYOUT),
            "rule": ("libRule", Q_LEGACY_RULE),
            "reserve": ("reserueSeat", Q_LEGACY_RESERVE),
            "my_reserve": ("reserve", Q_LEGACY_MY_RESERVE),
            "cancel": ("reserveCancle", Q_LEGACY_CANCEL),
        }),
    },
}


def _normalise_path(value: str, field: str) -> str:
    value = str(value or "").strip()
    if not value:
        raise ConfigError(f"api.{field} 不能为空")
    return value if value.startswith("/") else "/" + value


def _join(base: str, path: str) -> str:
    return base.rstrip("/") + "/" + path.lstrip("/")


def _validate_base_url(value: str) -> str:
    base = str(value or "").strip().rstrip("/")
    parsed = urlparse(base)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ConfigError("api.base_url 必须是完整的 http(s)://主机[:端口] 地址")
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ConfigError("api.base_url 不允许携带账号、查询串或片段")
    if parsed.scheme != "https" and parsed.hostname not in ("127.0.0.1", "localhost", "::1"):
        raise ConfigError("api.base_url 对非本机地址必须使用 https")
    return base


def build_provider(cfg: dict) -> Provider:
    """Build a Provider from config without making any network request."""
    api = cfg.get("api")
    if not isinstance(api, dict):
        raise ConfigError("config.json 缺少 api 配置块；请从 config.example.json 复制")
    key = str(api.get("provider") or "ncu_zxsyy").strip().lower()
    if key not in PRESETS:
        raise ConfigError(f"api.provider 仅支持：{', '.join(sorted(PRESETS))}")
    preset = PRESETS[key]
    base = _validate_base_url(api.get("base_url") or preset["base_url"])
    if key == "ncu_zxsyy":
        api_url = _validate_base_url(api.get("api_url") or preset["api_url"])
        login_path = _normalise_path(api.get("login_path") or preset["login_path"], "login_path")
        web_path = _normalise_path(api.get("web_path") or preset.get("web_path", "/"), "web_path")
        headers = dict(preset.get("extra_headers") or {})
        if isinstance(api.get("headers"), dict):
            for k, v in api["headers"].items():
                if str(k).lower() not in ("host", "content-length", "cookie", "token"):
                    headers[str(k)] = str(v)
        origin = f"{urlparse(base).scheme}://{urlparse(base).netloc}"
        return Provider(
            key=key,
            label=preset["label"],
            base_url=base,
            graphql_url="",
            login_url=_join(base, login_path),
            queue_ws_path="",
            transport="rest",
            reserve_field="yuyue",
            seat_semantics=key,
            origin=origin,
            web_referer=_join(base, web_path),
            extra_headers=headers,
            operations={},
            api_url=api_url,
            site_url=base,
            auth_mode="token",
        )
    graphql_path = _normalise_path(api.get("graphql_path") or preset["graphql_path"], "graphql_path")
    login_path = _normalise_path(api.get("login_path") or preset["login_path"], "login_path")
    web_path = _normalise_path(api.get("web_path") or preset.get("web_path", "/"), "web_path")
    queue_ws_path = str(api.get("queue_ws_path") or "/ws?ns=prereserve/queue").strip()
    if not queue_ws_path.startswith("/"):
        queue_ws_path = "/" + queue_ws_path
    transport = str(api.get("transport") or preset["transport"]).strip().lower()
    if transport not in ("form", "json"):
        raise ConfigError("api.transport 只能是 form 或 json")
    ops = preset["operations"]
    extra_headers = dict(preset.get("extra_headers") or {})
    if isinstance(api.get("headers"), dict):
        # Header overrides are optional, e.g. a deployment-specific App-Version.
        for k, v in api["headers"].items():
            if str(k).lower() not in ("host", "content-length", "cookie"):
                extra_headers[str(k)] = str(v)
    origin = f"{urlparse(base).scheme}://{urlparse(base).netloc}"
    return Provider(
        key=key,
        label=preset["label"],
        base_url=base,
        graphql_url=_join(base, graphql_path),
        login_url=_join(base, login_path),
        queue_ws_path=queue_ws_path,
        transport=transport,
        reserve_field=ops["reserve"].name,
        seat_semantics=key,
        origin=origin,
        web_referer=_join(base, web_path),
        extra_headers=extra_headers,
        operations=ops,
    )


def _as_flag(value) -> bool:
    if isinstance(value, str):
        return value.strip().lower() not in ("", "0", "false", "null", "none", "no")
    return bool(value)


def _as_int(value, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def is_real_seat(seat: dict) -> bool:
    """Only type=1 objects with a usable name are seats; others are fixtures."""
    if not isinstance(seat, dict):
        return False
    raw_type = seat.get("type")
    if isinstance(raw_type, str):
        return raw_type == "seat" and bool(str(seat.get("name") or seat.get("seatNumber") or "").strip())
    return _as_int(raw_type) == 1 and bool(str(seat.get("name") or "").strip())


def seat_state(provider: Provider, seat: dict) -> str:
    """Return the frontend state name using the selected deployment's rules.

    NCU (reverse engineered from /web/static/js/pages-reserve-seatMap.2aed80c7.js):
      status falsy -> white/free;
      status truthy -> default red/occupied; seat_status 2 green/mine (本人已选),
      4 grey/away, 5 orange/supervise.
    The legacy traceint profile keeps LibSeat's observed mapping:
      seat_status 1=free, 2=away, 3=occupied, 4=supervise.
    """
    if provider.seat_semantics == "ncu_zxsyy":
        # pages-library-seat-selection.5b14a6c9.js:
        # 0/undefined=available, 1=occupied, 2=temporarily away, 3=reserved.
        raw = _as_int(seat.get("seat_status"), 0)
        return {0: "free", 1: "occupied", 2: "away", 3: "reserved"}.get(raw, "occupied")
    if provider.seat_semantics == "ncu":
        if not _as_flag(seat.get("status")):
            return "free"
        raw = _as_int(seat.get("seat_status"))
        return {2: "mine", 4: "away", 5: "supervise"}.get(raw, "occupied")
    raw = _as_int(seat.get("seat_status"), -1)
    return {1: "free", 2: "away", 3: "occupied", 4: "supervise"}.get(raw, "occupied")


def is_free(provider: Provider, seat: dict) -> bool:
    return is_real_seat(seat) and seat_state(provider, seat) == "free"


def furniture_state(provider: Provider, seat: dict) -> str:
    raw_type = seat.get("type")
    if provider.seat_semantics == "ncu_zxsyy":
        return {
            "seat": "free", "desk": "desk", "door": "entrance",
            "window": "window", "platform": "bar", "row-number": "bar",
        }.get(str(raw_type), "bar")
    raw = _as_int(raw_type)
    if provider.seat_semantics == "ncu":
        return {
            2: "desk",
            3: "entrance",
            4: "socket",
            5: "lock",
            6: "pillar",
            7: "window",
            8: "bookshelf",
        }.get(raw, "bar")
    return {2: "desk", 7: "entrance"}.get(raw, "bar")


def supports_tomorrow(provider: Provider) -> bool:
    """Both the legacy NCU prereserve branch and the new REST date field do."""
    return provider.seat_semantics == "ncu_zxsyy" or "pre_layout" in provider.operations


def is_new_ncu(provider: Provider | None) -> bool:
    return bool(provider is not None and provider.seat_semantics == "ncu_zxsyy")


def extract_user(resp: dict) -> dict:
    """Return currentUser from either successful or Access Denied responses."""
    try:
        return resp["data"]["userAuth"]["currentUser"] or {}
    except (KeyError, TypeError):
        return {}


def extract_libs(resp: dict) -> tuple[list[dict], str | None, bool]:
    """Extract libraries and enrich each with its group name.

    Returns (libs, access_denied_message, record_user).
    """
    if resp.get("errors"):
        err = resp["errors"][0] or {}
        return [], str(err.get("msg") or "GraphQL error"), False
    try:
        reserve = resp["data"]["userAuth"]["reserve"] or {}
    except (KeyError, TypeError):
        return [], "响应里没有 userAuth.reserve（可能登录失效或接口已变更）", False
    raw = reserve.get("libs") or []
    groups = {str(g.get("id")): str(g.get("group_name") or "") for g in (reserve.get("libGroups") or [])
              if isinstance(g, dict)}
    out = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        lib = dict(item)
        gid = lib.get("lib_group_id")
        lib["group_name"] = groups.get(str(gid), "") if gid is not None else ""
        out.append(lib)
    record_user = bool(((reserve.get("reserve") or {}).get("isRecordUser")))
    return out, None, record_user


def extract_layout(resp: dict) -> tuple[dict | None, str]:
    if resp.get("errors"):
        return None, str((resp["errors"][0] or {}).get("msg") or "GraphQL error")
    try:
        lib = resp["data"]["userAuth"]["reserve"]["libs"][0]
        layout = lib.get("lib_layout")
    except (KeyError, TypeError, IndexError):
        return None, "响应里没有 lib_layout（可能登录失效或场馆类型不匹配）"
    if not isinstance(layout, dict):
        return None, "座位图为空"
    return layout, ""


def extract_prereserve_libs(resp: dict) -> tuple[list[dict], str]:
    if resp.get("errors"):
        return [], str((resp["errors"][0] or {}).get("msg") or "GraphQL error")
    try:
        libs = resp["data"]["userAuth"]["prereserve"]["libs"]
    except (KeyError, TypeError):
        return [], "响应里没有 userAuth.prereserve.libs"
    return ([x for x in libs if isinstance(x, dict)] if isinstance(libs, list) else []), ""


def extract_prereserve_layout(resp: dict) -> tuple[dict | None, str]:
    if resp.get("errors"):
        return None, str((resp["errors"][0] or {}).get("msg") or "GraphQL error")
    try:
        layout = resp["data"]["userAuth"]["prereserve"]["libLayout"]
    except (KeyError, TypeError):
        return None, "响应里没有 prereserve.libLayout"
    if not isinstance(layout, dict):
        return None, "明日预约座位图为空"
    return layout, ""
