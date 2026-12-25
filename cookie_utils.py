#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Cookie parsing and expiry checks without guessing a deployment's TTL.

Supported inputs:
  * a raw request-header value such as ``Cookie: wechatSESS_ID=...; v=5.5``
  * a Netscape cookies.txt export (expiry columns are used when present)
  * an optional metadata line: ``# expires_at=2026-12-24T16:00:00+08:00``
  * config.cookie_expires_at, which overrides metadata
  * JWT values inside cookies: claims ``expireAt`` (LibSeat's convention) or
    standard ``exp`` are decoded **without signature verification** and used
    only as an expiry hint.  Login validity itself is always checked live.

No hard-coded "2 hour" TTL is assumed.  The NCU unauth probe only exposed the
opaque ``wechatSESS_ID`` cookie, so a plain raw copy may have unknown expiry;
the caller is told to validate live or set cookie_expires_at.
"""
from __future__ import annotations

import base64
import json
import re
import time
from dataclasses import dataclass
from datetime import datetime
from email.utils import parsedate_to_datetime


@dataclass(frozen=True)
class CookieRecord:
    name: str
    value: str
    domain: str = ""
    path: str = "/"
    secure: bool = False
    expires: float | None = None
    httponly: bool = False


@dataclass(frozen=True)
class CookieBundle:
    records: tuple[CookieRecord, ...]
    explicit_expiry: float | None
    is_netscape: bool


_META_RE = re.compile(
    r"^\s*#\s*(?:cookie[_-])?expires[_-]?at\s*[:=]\s*(.+?)\s*$", re.IGNORECASE | re.MULTILINE
)


def _epoch_from_number(n: float) -> float | None:
    if n > 10_000_000_000:  # milliseconds
        n /= 1000.0
    return n if n > 0 else None


def parse_expiry_value(value) -> float | None:
    """Parse ISO-8601 / HTTP-date / unix epoch, returning a UTC epoch float."""
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        return _epoch_from_number(float(value))
    s = str(value).strip().strip('"').strip("'")
    if not s:
        return None
    try:
        return _epoch_from_number(float(s))
    except ValueError:
        pass
    # Python 3.11+ accepts Z directly; normalise for older interpreters too.
    iso = s[:-1] + "+00:00" if s.endswith(("Z", "z")) else s
    try:
        return datetime.fromisoformat(iso).timestamp()
    except ValueError:
        pass
    try:
        dt = parsedate_to_datetime(s)
        if dt.tzinfo is None:
            dt = dt.astimezone()
        return dt.timestamp()
    except (TypeError, ValueError, OverflowError):
        return None


def _jwt_claims(value: str) -> dict:
    """Best-effort decode of a JWT payload; never verifies its signature."""
    parts = value.split(".")
    if len(parts) != 3 or not parts[1]:
        return {}
    try:
        payload = parts[1] + "=" * (-len(parts[1]) % 4)
        data = json.loads(base64.urlsafe_b64decode(payload.encode("ascii")))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def parse_cookie_text(text: str) -> CookieBundle:
    raw = (text or "").lstrip("\ufeff")
    explicit = None
    m = _META_RE.search(raw)
    if m:
        explicit = parse_expiry_value(m.group(1))

    lines = raw.splitlines()
    is_netscape = any(("netscape" in ln.lower() and "cookie" in ln.lower()) for ln in lines[:5])
    records: list[CookieRecord] = []
    if is_netscape:
        for line in lines:
            if not line.strip() or line.startswith("#") and not line.startswith("#HttpOnly_"):
                continue
            http_only = line.startswith("#HttpOnly_")
            if http_only:
                line = line[len("#HttpOnly_"):]
            parts = line.split("\t")
            if len(parts) < 7:
                continue
            domain, _include_sub, path, secure, exp_s, name, value = parts[:7]
            exp_epoch = parse_expiry_value(exp_s) if exp_s and exp_s != "0" else None
            records.append(CookieRecord(
                name=name.strip(), value=value.strip(), domain=domain.strip(),
                path=path or "/", secure=secure.upper() == "TRUE",
                expires=exp_epoch, httponly=http_only,
            ))
        return CookieBundle(tuple(records), explicit, True)

    # Raw request-header value. Strip comments and an optional "Cookie:" label.
    body = "\n".join(ln for ln in lines if not ln.lstrip().startswith("#")).strip()
    body = re.sub(r"^\s*cookie\s*:\s*", "", body, flags=re.IGNORECASE)
    body = re.sub(r"\r?\n", ";", body)
    # Some tools join cookies with commas. Only split on commas that look like
    # a new "name=" pair so exponent/date-like values remain untouched.
    body = re.sub(r",\s*(?=[A-Za-z0-9_.\-\[\]]+\s*=)", ";", body)
    for part in body.split(";"):
        part = part.strip()
        if not part or "=" not in part:
            continue
        name, value = part.split("=", 1)
        name = name.strip()
        if not name:
            continue
        records.append(CookieRecord(name=name, value=value.strip()))
    return CookieBundle(tuple(records), explicit, False)


def cookie_header_from_bundle(bundle: CookieBundle) -> str:
    return "; ".join(f"{r.name}={r.value}" for r in bundle.records)


def extract_expiry(bundle: CookieBundle, manual_value=None) -> tuple[float | None, str]:
    """Return (expiry_epoch, source). Earliest expiry across hints is used."""
    manual = parse_expiry_value(manual_value)
    if manual is not None:
        return manual, "config.cookie_expires_at"
    if bundle.explicit_expiry is not None:
        return bundle.explicit_expiry, "cookie 文件 # expires_at"

    hints: list[tuple[str, float]] = []
    for rec in bundle.records:
        claims = _jwt_claims(rec.value)
        if not claims:
            continue
        for key, source in (("expireAt", "JWT expireAt"), ("exp", "JWT exp")):
            if key in claims:
                val = parse_expiry_value(claims.get(key))
                if val:
                    hints.append((f"{source} ({rec.name})", val))
    if hints:
        source, val = min(hints, key=lambda x: x[1])
        return val, source

    netscape = [r.expires for r in bundle.records if r.expires is not None]
    if netscape:
        return min(netscape), "Netscape cookie 到期列"
    return None, "unknown"


def cookie_status(bundle: CookieBundle, manual_value=None, now: float | None = None) -> dict:
    now = time.time() if now is None else float(now)
    exp, source = extract_expiry(bundle, manual_value)
    return {
        "expires_at": exp,
        "source": source,
        "known": exp is not None,
        "expired": bool(exp is not None and exp <= now),
        "expires_in": (exp - now) if exp is not None else None,
    }


def check_cookie_window(bundle: CookieBundle, cfg: dict, target_ts: float | None = None,
                        now_ts: float | None = None) -> tuple[bool, str, dict]:
    """Gate a new task using known expiry; unknown expiry is surfaced honestly.

    Returns (ok, error_message_if_not_ok, cookie_status_dict).
    """
    now_ts = time.time() if now_ts is None else float(now_ts)
    margin = max(0, int(cfg.get("cookie_expiry_margin_seconds", 300)))
    st = cookie_status(bundle, cfg.get("cookie_expires_at"), now_ts)
    exp = st["expires_at"]
    if exp is not None:
        if exp <= now_ts:
            return False, "Cookie 已过期，请重新抓取", st
        if exp <= now_ts + margin:
            left = max(0, int(exp - now_ts))
            return False, f"Cookie 将在约 {left} 秒后过期（安全余量 {margin} 秒），请重新抓取", st
        if target_ts is not None and exp <= target_ts + margin:
            return False, (
                "Cookie 会在抢座时间之前或紧邻时间过期（"
                f"{datetime.fromtimestamp(exp):%H:%M:%S} < 目标 + {margin} 秒）；请重新抓取或调整时间"
            ), st
        return True, "", st
    if cfg.get("require_known_cookie_expiry"):
        return False, (
            "Cookie 未携带可读的到期信息，且 require_known_cookie_expiry=true；"
            "请用 Netscape cookies.txt、在首行写 # expires_at=...，或在配置里填 cookie_expires_at"
        ), st
    return True, "", st
