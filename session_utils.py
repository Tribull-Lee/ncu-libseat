#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Login-session helpers for the 2027 NCU 掌上南大 (zxsyy) seat system.

The new site is a UniApp SPA.  Its API does not use the old seat-lib Cookie or
GraphQL Authorization JWT.  After CAS/OAuth login it stores a random opaque
``token`` plus an ``expirationTime`` (Unix milliseconds) in the WeChat webview
and sends the token in a plain ``token:`` request header.

This module only parses/checks local session metadata and writes the session
file.  It never logs token values.
"""
from __future__ import annotations

import json
import re
import time
from pathlib import Path

DEFAULT_SESSION_FILE = "zxsyy_session.json"
_TOKEN_RE = re.compile(r"^[A-Za-z0-9._~+/\-=]{8,512}$")


class SessionError(ValueError):
    pass


def parse_session_text(text: str) -> dict:
    """Accept the JSON session file (or a bare token) and validate its shape."""
    raw = str(text or "").strip()
    if not raw:
        raise SessionError("登录态文件为空")
    record = None
    if raw.startswith("{"):
        try:
            record = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise SessionError(f"登录态文件不是有效 JSON：{exc}") from exc
        if not isinstance(record, dict):
            raise SessionError("登录态 JSON 顶层必须是对象")
        token = str(record.get("token") or "").strip()
    else:
        token = raw.splitlines()[0].strip()
        if token.lower().startswith("token:"):
            token = token.split(":", 1)[1].strip()
        record = {"token": token}
    if not _TOKEN_RE.fullmatch(token):
        raise SessionError("登录态 token 格式不正确（应为 8–512 位 ASCII 字符）")
    out = {"token": token}
    exp = record.get("expirationTime")
    if exp is None and record.get("expiration_time") is not None:
        exp = record.get("expiration_time")
    if exp is not None:
        try:
            value = int(exp)
        except (TypeError, ValueError) as exc:
            raise SessionError("expirationTime 必须是 Unix 毫秒时间戳") from exc
        # Be forgiving for hand-copied files: accept seconds as well as ms.
        if value < 10**12:
            value *= 1000
        if value <= 0:
            raise SessionError("expirationTime 必须大于 0")
        out["expirationTime"] = value
    return out


def serialize_session(record: dict) -> str:
    clean = {"token": str(record["token"])}
    if record.get("expirationTime") is not None:
        clean["expirationTime"] = int(record["expirationTime"])
    return json.dumps(clean, ensure_ascii=False, separators=(",", ":"))


def resolve_session_path(base_dir: Path, cfg: dict) -> Path:
    """Resolve session_file under the data directory (same boundary as cookie_file)."""
    base_dir = Path(base_dir).resolve()
    raw = str(cfg.get("session_file") or DEFAULT_SESSION_FILE).strip()
    candidate = Path(raw)
    if candidate.is_absolute():
        raise SessionError("session_file 必须是数据目录内的相对路径")
    path = (base_dir / candidate).resolve()
    try:
        path.relative_to(base_dir)
    except ValueError as exc:
        raise SessionError("session_file 不能指向数据目录之外") from exc
    if path == base_dir:
        raise SessionError("session_file 必须指向文件")
    return path


def read_session(path: Path) -> tuple[str, dict]:
    path = Path(path)
    if not path.exists():
        raise FileNotFoundError(f"缺少 {path.name}，请先点击「更新登录」")
    text = path.read_text(encoding="utf-8-sig")
    return text, parse_session_text(text)


def write_session(path: Path, token: str, expiration_ms: int | float | None) -> dict:
    path = Path(path)
    record = parse_session_text(serialize_session({
        "token": token, "expirationTime": expiration_ms,
    }))
    path.write_text(serialize_session(record) + "\n", encoding="utf-8")
    return record


def session_status(record: dict, cfg: dict | None = None, *, now: float | None = None) -> dict:
    """Return the same metadata shape as cookie_utils.cookie_status.

    New tokens carry an explicit millisecond expiry.  ``expires_at`` is returned
    in Unix seconds to match the existing UI/API fields.
    """
    now = time.time() if now is None else float(now)
    cfg = cfg or {}
    margin = max(0, int(cfg.get("cookie_expiry_margin_seconds", 300) or 0))
    exp_ms = (record or {}).get("expirationTime")
    if exp_ms is None:
        return {"known": False, "source": "session_unknown", "expires_at": None,
                "expired": False, "expires_in": None}
    try:
        expires_at = float(exp_ms) / 1000.0
    except (TypeError, ValueError):
        return {"known": False, "source": "session_unknown", "expires_at": None,
                "expired": False, "expires_in": None}
    remaining = expires_at - now
    return {
        "known": True, "source": "zxsyy_session", "expires_at": expires_at,
        "expired": remaining <= margin, "expires_in": remaining,
    }


def check_session_window(record: dict, cfg: dict, target_ts: float | None = None,
                         *, now: float | None = None) -> tuple[bool, str, dict]:
    """Require a valid token now and, if given, still valid at target_ts."""
    st = session_status(record, cfg, now=now)
    if not st["known"]:
        return False, "登录态缺少到期时间；请重新点击「更新登录」", st
    now = time.time() if now is None else float(now)
    margin = max(0, int(cfg.get("cookie_expiry_margin_seconds", 300) or 0))
    if st["expires_in"] <= 0:
        return False, "登录态已过期，请重新点击「更新登录」", st
    if target_ts is not None and st["expires_at"] < float(target_ts) + margin:
        return False, (
            "登录态会在目标时间前过期（到期 "
            f"{time.strftime('%m-%d %H:%M', time.localtime(st['expires_at']))}）；"
            "请重新点击「更新登录」"
        ), st
    return True, "", st
