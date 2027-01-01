#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""LibSeat NCU adaptation: local-only HTTP UI + API + worker threads.

Only binds 127.0.0.1.  Run:  py -I server.py  (or start.bat)
"""
from __future__ import annotations

import copy
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import webbrowser
from collections import Counter, deque
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

# Isolated mode (py -I) does not add the script directory to sys.path.
sys.path.insert(0, str(Path(__file__).resolve().parent))

import bot  # noqa: E402
import cookie_utils  # noqa: E402
import login_guard  # noqa: E402
import providers  # noqa: E402
import session_utils  # noqa: E402


def _application_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


APP_DIR = _application_dir()
WEB = (Path(getattr(sys, "_MEIPASS", APP_DIR)) / "web").resolve()
BASE = Path(os.environ.get("LIBSEAT_DATA_DIR") or APP_DIR).resolve()
CONFIG_FILE = BASE / "config.json"
HISTORY_FILE = BASE / "history.json"

log = logging.getLogger("libseat")
PORT = int(os.environ.get("LIBSEAT_PORT", "8765"))


def ensure_config() -> dict:
    BASE.mkdir(parents=True, exist_ok=True)
    if not CONFIG_FILE.exists():
        CONFIG_FILE.write_text(
            json.dumps(bot.DEFAULT_CONFIG, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    try:
        raw = json.loads(CONFIG_FILE.read_text(encoding="utf-8-sig"))
        cfg = bot.normalise_config(raw if isinstance(raw, dict) else {})
    except Exception:
        log.exception("config.json 读取失败，本次使用默认配置")
        cfg = bot.normalise_config({})
    cfg.pop("lan_token", None)
    return cfg


def save_config(cfg: dict) -> None:
    CONFIG_FILE.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")


def _cookie_info(cfg: dict) -> dict:
    """Snapshot metadata only; never put Cookie/token values in API responses.

    Kept under the legacy ``cookie_*``/``has_cookie`` keys so the existing UI
    can consume both login styles; new clients may also read ``auth_kind``.
    """
    out = {
        "has_cookie": False, "cookie_mtime": None, "cookie_exp": None,
        "cookie_expiry_known": False, "cookie_expiry_source": "unknown",
        "cookie_expired": False, "cookie_expires_in": None,
    }
    try:
        provider = providers.build_provider(cfg)
        out["auth_kind"] = provider.auth_mode
        path = bot.resolve_auth_path(BASE, cfg)
    except Exception:
        return out
    if not path.exists():
        return out
    try:
        text = path.read_text(encoding="utf-8-sig")
        if provider.auth_mode == "token":
            auth = session_utils.parse_session_text(text)
            st = session_utils.session_status(auth, cfg)
        else:
            bundle = cookie_utils.parse_cookie_text(text)
            st = cookie_utils.cookie_status(bundle, cfg.get("cookie_expires_at"))
        out.update({
            "has_cookie": True,
            "cookie_mtime": datetime.fromtimestamp(path.stat().st_mtime).strftime("%m-%d %H:%M"),
            "cookie_exp": st["expires_at"],
            "cookie_expiry_known": st["known"],
            "cookie_expiry_source": st["source"],
            "cookie_expired": st["expired"],
            "cookie_expires_in": st["expires_in"],
        })
    except Exception as exc:  # noqa: BLE001
        out["cookie_error"] = str(exc)
    return out


class State:
    def __init__(self):
        self.lock = threading.RLock()
        self.config = ensure_config()
        self.logs = deque(maxlen=800)
        self.seq = 0
        self.phase = "idle"
        self.last_phase = "idle"
        self.busy = False
        self.countdown_end = None
        self.countdown_start = None
        self.offset = 0.0
        self.login = {"ok": None, "name": "", "msg": "未检查"}
        self.libs = []
        self.result = None
        self.stop = threading.Event()
        self.dry_run = False
        self.history = self._load_history()

    def _load_history(self):
        try:
            data = json.loads(HISTORY_FILE.read_text(encoding="utf-8"))
            return data if isinstance(data, list) else []
        except Exception:
            return []

    def save_history(self):
        try:
            HISTORY_FILE.write_text(
                json.dumps(self.history[:20], ensure_ascii=False, indent=2), encoding="utf-8"
            )
        except Exception:
            log.exception("保存历史失败")

    def add_log(self, msg, level="info"):
        with self.lock:
            self.seq += 1
            self.logs.append({
                "seq": self.seq, "t": datetime.now().strftime("%H:%M:%S"),
                "level": level, "msg": str(msg),
            })

    def set_phase(self, phase):
        with self.lock:
            self.phase = phase
            if phase != "error":
                self.last_phase = phase

    def set_login(self, ok, name="", msg=""):
        with self.lock:
            self.login = {"ok": ok, "name": name, "msg": msg}

    def snapshot(self, since=0):
        with self.lock:
            cfg = self.config
            try:
                provider = providers.build_provider(cfg)
                api_view = {
                    "provider": provider.key, "label": provider.label,
                    "base_url": provider.base_url, "transport": provider.transport,
                    "graphql_url": provider.graphql_url, "login_url": provider.login_url,
                    "api_url": provider.api_url or provider.graphql_url,
                    "auth_mode": provider.auth_mode,
                }
            except Exception as exc:  # bad config should be visible, not crash polling
                api_view = {"provider": str((cfg.get("api") or {}).get("provider") or "?"),
                            "label": "配置错误", "error": str(exc)}
            return {
                "app": "ncu-libseat",
                "seq": self.seq,
                "phase": self.phase,
                "last_phase": self.last_phase,
                "busy": self.busy,
                "countdown_end": self.countdown_end,
                "countdown_start": self.countdown_start,
                "offset": self.offset,
                "login": dict(self.login),
                "libs": self.libs,
                "result": self.result,
                "history": self.history[:10],
                "dry_run": self.dry_run,
                "api": api_view,
                "logs": [x for x in self.logs if x["seq"] > since],
                **_cookie_info(cfg),
            }


state = State()
_login_refresh_lock = threading.Lock()


class LogBridge(logging.Handler):
    def emit(self, record):
        try:
            state.add_log(record.getMessage(), record.levelname.lower())
        except Exception:
            pass


# ---------------------------------------------------------------- worker

def _run_worker_today_original(opts):
    st = state
    dry_run = bool(opts.get("dry_run"))
    try:
        bot.keep_awake()
        st.set_phase("checking")
        st.add_log("演练开始：绝不调用预约 mutation" if dry_run else "任务开始")
        path, cookie_text, bundle = bot.load_auth(BASE, st.config)
        client = bot.Client.from_config(st.config, cookie_text)
        provider = client.provider
        if providers.is_new_ncu(provider):
            client.res_date = None
            client.build_id = int(opts.get("build_id") or st.config.get("build_id") or 0)

        me = client.me()
        if bot.err_code(me) or not providers.extract_user(me):
            msg = f"{bot.auth_label(provider)}失效：{bot.err_msg(me) or '未返回 currentUser'}"
            st.set_login(False, msg=msg)
            if not dry_run:
                bot.notify(st.config, f"{bot.auth_label(provider)}已过期", msg)
            raise RuntimeError(msg)
        cu = providers.extract_user(me)
        name = cu.get("user_student_name") or cu.get("user_nick") or "已登录"
        st.set_login(True, name=name, msg="已登录")
        st.add_log(f"登录有效：{name}")

        now_mode = bool(opts.get("now"))
        time_str = opts.get("time") or st.config.get("trigger_time", "07:45:00")
        target_dt = datetime.combine(datetime.now().date(), bot.parse_time(time_str))
        prefetch = int(opts["prefetch_seconds"])
        advance = int(opts["advance_ms"])

        if not now_mode:
            client.sync_clock()
            with st.lock:
                st.offset = client.offset
            st.add_log(f"对时完成，偏差 {client.offset:+.3f}s（HTTP Date 精度约 1s）")
            if not dry_run:
                ok, why, _st = bot.check_auth_window(
                    bundle, st.config, target_dt.timestamp(), provider=provider)
                if not ok:
                    raise RuntimeError(why)
            target_local = target_dt.timestamp() - client.offset
            if target_local <= time.time():
                raise RuntimeError("该时间今天已经过了，请改用「立即尝试」")
            with st.lock:
                st.set_phase("waiting")
                st.countdown_end = target_local
                st.countdown_start = time.time()
            st.add_log(f"等待至 {target_dt:%H:%M:%S}（提前 {prefetch}s 拉座位图）")
            bot.wait_until(target_local - prefetch, st.stop)
        else:
            target_local = time.time()

        if st.stop.is_set():
            raise InterruptedError
        st.set_phase("prefetch")
        st.add_log("获取座位图…")
        lib_id = int(opts["lib_id"])
        lib_type = int(opts["lib_type"])
        lay, raw = client.layout(lib_id, lib_type)
        if lay is None:
            raise RuntimeError("座位图获取失败：" + bot.short_json(raw, 260))
        prefs = opts.get("seat_preferences") or st.config.get("seat_preferences") or []
        cands = bot.build_candidates(lay.get("seats") or [], prefs, provider)
        st.add_log(f"座位图 {lay.get('seats_total')} 个，偏好命中 {len(cands)} 个")
        if not cands:
            raise RuntimeError("没有匹配的候选座位，请检查座位偏好")
        if st.stop.is_set():
            raise InterruptedError
        if not now_mode:
            bot.wait_until(target_local - advance / 1000.0, st.stop)

        st.set_phase("grabbing")
        cfg = copy.deepcopy(st.config)
        cfg.update({
            "lib_id": lib_id, "lib_type": lib_type, "advance_ms": advance,
            "max_attempts": int(opts["max_attempts"]),
            "prefetch_seconds": prefetch,
        })

        def on_result(res):
            with st.lock:
                st.result = res
                if not res.get("dry_run"):
                    st.history.insert(0, {
                        "time": datetime.now().strftime("%m-%d %H:%M:%S"),
                        "ok": bool(res.get("ok")), "seat": res.get("seat") or "",
                        "message": res.get("message") or "",
                    })
                    del st.history[20:]
                    st.save_history()

        rc = bot.do_grab(
            cfg, client, cands, "演练（不提交）" if dry_run else ("立即" if now_mode else f"定时 {time_str}"),
            stop=st.stop, on_result=on_result, dry_run=dry_run,
        )
        if rc == 0:
            st.set_phase("done")
        elif rc == 4:
            st.set_phase("idle")
        else:
            st.set_phase("error")
    except InterruptedError:
        st.add_log("已手动停止")
        with st.lock:
            st.set_phase("idle")
            st.result = {"ok": False, "reason": "stopped", "message": "已停止",
                         "dry_run": dry_run, "at": datetime.now().strftime("%H:%M:%S")}
    except Exception as exc:  # noqa: BLE001
        st.add_log(str(exc), "error")
        with st.lock:
            st.set_phase("error")
            st.result = {"ok": False, "reason": "error", "message": str(exc),
                         "dry_run": dry_run, "at": datetime.now().strftime("%H:%M:%S")}
    finally:
        with st.lock:
            st.busy = False
            st.dry_run = False
            st.countdown_end = None
            st.countdown_start = None


def _run_worker_tomorrow(opts):
    """Worker for next-day booking (new REST resDate or legacy prereserve.save)."""
    st = state
    dry_run = bool(opts.get("dry_run"))
    try:
        bot.keep_awake()
        st.set_phase("checking")
        st.add_log("明日预约演练开始：绝不发送预约请求" if dry_run else "明日预约任务开始")
        _path, cookie_text, bundle = bot.load_auth(BASE, st.config)
        client = bot.Client.from_config(st.config, cookie_text)
        provider = client.provider
        if not providers.supports_tomorrow(provider):
            raise RuntimeError("当前 API profile 没有明日预约接口")
        tomorrow_date = (datetime.now().date() + timedelta(days=1)).isoformat()
        if providers.is_new_ncu(provider):
            client.res_date = tomorrow_date
            client.build_id = int(opts.get("build_id") or st.config.get("build_id") or 0)
        me = client.me()
        cu = providers.extract_user(me)
        if bot.err_code(me) or not cu:
            msg = f"{bot.auth_label(provider)}失效：{bot.err_msg(me) or '未返回 currentUser'}"
            st.set_login(False, msg=msg)
            if not dry_run:
                bot.notify(st.config, f"{bot.auth_label(provider)}已过期", msg)
            raise RuntimeError(msg)
        name = cu.get("user_student_name") or cu.get("user_nick") or "已登录"
        st.set_login(True, name=name, msg="已登录")
        st.add_log(f"登录有效：{name}")

        now_mode = bool(opts.get("now"))
        time_str = opts.get("time") or st.config.get("tomorrow_trigger_time", "17:00:00")
        target_dt = datetime.combine(datetime.now().date(), bot.parse_time(time_str))
        prefetch = int(opts["prefetch_seconds"])
        advance = int(opts["advance_ms"])
        lib_id = int(opts["lib_id"])

        if not dry_run and providers.is_new_ncu(provider):
            current = client.my_reserve()
            if bot.is_auth_error(current):
                st.set_login(False, msg="登录态已失效")
                raise RuntimeError("登录态已失效：" + bot.err_msg(current))
            if str(current.get("code")) == "200":
                records = ((current.get("data") or {}).get("records") or [])
                existing = next((x for x in records if isinstance(x, dict)
                                 and str(x.get("resDate") or "") == tomorrow_date
                                 and not x.get("clockoutTime")), None)
                if existing is not None:
                    st.add_log("已有明日预约，未重复提交：" + bot.short_json(existing, 220))
                    with st.lock:
                        st.result = {
                            "ok": True, "seat": str(existing.get("seat") or ""),
                            "reason": "already", "message": "次日已有预约，未重复提交",
                            "dry_run": False, "at": datetime.now().strftime("%H:%M:%S"),
                        }
                    st.set_phase("done")
                    return
            else:
                st.add_log("读取已有明日预约失败，继续尝试并在成功后复核：" + bot.err_msg(current), "warning")
        elif not dry_run:
            st_raw = client.prereserve_status()
            if bot.err_code(st_raw) == 40001:
                st.set_login(False, msg="Cookie 已失效")
                raise RuntimeError("Cookie 已失效：" + bot.err_msg(st_raw))
            if bot.err_code(st_raw):
                st.add_log("读取已有明日预约失败，继续尝试并在成功后复核：" + bot.err_msg(st_raw), "warning")
            else:
                existing = bot.prereserve_summary(st_raw)
                if any(existing.get(k) not in (None, "", 0, False) for k in
                       ("id", "seat_name", "seat_key", "lib_id")):
                    st.add_log("已有明日预约，未重复提交：" + bot.short_json(existing, 240))
                    with st.lock:
                        st.result = {
                            "ok": True, "seat": str(existing.get("seat_name") or ""),
                            "reason": "already", "message": "次日已有预约，未重复提交",
                            "dry_run": False, "at": datetime.now().strftime("%H:%M:%S"),
                        }
                    st.set_phase("done")
                    return

        if not now_mode:
            client.sync_clock()
            with st.lock:
                st.offset = client.offset
            st.add_log(f"对时完成，偏差 {client.offset:+.3f}s（HTTP Date 精度约 1s）")
            if not dry_run:
                ok, why, _cst = bot.check_auth_window(
                    bundle, st.config, target_dt.timestamp(), provider=provider)
                if not ok:
                    raise RuntimeError(why)
            target_local = target_dt.timestamp() - client.offset
            if target_local <= time.time():
                raise RuntimeError("该时间今天已经过了，请改用「立即尝试」或修改时间")
            with st.lock:
                st.set_phase("waiting")
                st.countdown_end = target_local
                st.countdown_start = time.time()
            st.add_log(f"等待至 {target_dt:%H:%M:%S}（提前 {prefetch}s 拉明日座位图）")
            bot.wait_until(target_local - prefetch, st.stop)
        else:
            target_local = time.time()

        if st.stop.is_set():
            raise InterruptedError
        st.set_phase("prefetch")
        st.add_log("获取明日预约座位图…")
        if providers.is_new_ncu(provider):
            st.add_log(f"获取新版明日座位图（spaceId={lib_id}，resDate={tomorrow_date}）…")
            lay, raw = client.layout(lib_id, 0)
        else:
            lay, raw = client.prereserve_layout(lib_id)
        if lay is None:
            raise RuntimeError("明日预约座位图获取失败：" + bot.short_json(raw, 260))
        prefs = opts.get("seat_preferences") or st.config.get("seat_preferences") or []
        cands = bot.build_candidates(lay.get("seats") or [], prefs, client.provider)
        st.add_log(f"明日座位图 {lay.get('seats_total')} 个，偏好命中 {len(cands)} 个")
        if not cands:
            raise RuntimeError("没有匹配的候选座位，请检查座位偏好")
        if st.stop.is_set():
            raise InterruptedError
        if not now_mode:
            bot.wait_until(target_local - advance / 1000.0, st.stop)

        st.set_phase("grabbing")
        cfg = copy.deepcopy(st.config)
        cfg.update({
            "lib_id": lib_id, "tomorrow_advance_ms": advance,
            "max_attempts": int(opts["max_attempts"]), "prefetch_seconds": prefetch,
            "build_id": int(opts.get("build_id") or st.config.get("build_id") or 0),
        })
        if providers.is_new_ncu(provider):
            cfg["_res_date"] = tomorrow_date

        def on_result(res):
            with st.lock:
                st.result = res
                if not res.get("dry_run"):
                    st.history.insert(0, {
                        "time": datetime.now().strftime("%m-%d %H:%M:%S"),
                        "ok": bool(res.get("ok")), "seat": res.get("seat") or "",
                        "message": res.get("message") or "",
                    })
                    del st.history[20:]
                    st.save_history()

        rc = bot.do_prereserve(
            cfg, client, lib_id, cands,
            "演练（不提交）" if dry_run else ("立即" if now_mode else f"明日预约 {time_str}"),
            stop=st.stop, on_result=on_result, dry_run=dry_run,
        )
        if rc == 0:
            st.set_phase("done")
        elif rc == 4:
            st.set_phase("idle")
        else:
            st.set_phase("error")
    except InterruptedError:
        st.add_log("已手动停止")
        with st.lock:
            st.set_phase("idle")
            st.result = {"ok": False, "reason": "stopped", "message": "已停止",
                         "dry_run": dry_run, "at": datetime.now().strftime("%H:%M:%S")}
    except Exception as exc:  # noqa: BLE001
        st.add_log(str(exc), "error")
        with st.lock:
            st.set_phase("error")
            st.result = {"ok": False, "reason": "error", "message": str(exc),
                         "dry_run": dry_run, "at": datetime.now().strftime("%H:%M:%S")}
    finally:
        with st.lock:
            st.busy = False
            st.dry_run = False
            st.countdown_end = None
            st.countdown_start = None


def run_worker(opts):
    if (opts.get("mode") or "today") == "tomorrow":
        return _run_worker_tomorrow(opts)
    return _run_worker_today_original(opts)


# ---------------------------------------------------------------- API helpers

def require_cookie():
    try:
        return bot.load_auth(BASE, state.config)
    except FileNotFoundError as exc:
        raise RuntimeError(str(exc)) from exc


def _client_from_cookie():
    _path, text, _bundle = require_cookie()
    return bot.Client.from_config(state.config, text)


def _bounded_int(body, key, default, lo, hi):
    raw = body.get(key, default)
    try:
        value = int(raw if raw not in (None, "") else default)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{key} 必须是整数") from exc
    if not lo <= value <= hi:
        raise ValueError(f"{key} 必须在 {lo} 到 {hi} 之间")
    return value


def validate_preferences(prefs) -> list[dict]:
    if not isinstance(prefs, list) or not prefs:
        raise ValueError("请至少添加一个座位偏好")
    if len(prefs) > 50:
        raise ValueError("座位偏好最多 50 项")
    clean = []
    name_count = 0
    seen_names = set()
    for p in prefs:
        if not isinstance(p, dict):
            raise ValueError("座位偏好必须是对象")
        mode = p.get("mode")
        if mode == "names":
            values = p.get("values")
            if not isinstance(values, list) or not values:
                raise ValueError("指定座位偏好需要非空 values 列表")
            vals = [str(v).strip() for v in values if str(v).strip()]
            if not vals:
                raise ValueError("指定座位偏好不能为空")
            # 一次选择（一个 names 项）就是一组，组内保持原有座位顺序。
            group = []
            for v in vals:
                if v in seen_names:
                    continue
                seen_names.add(v)
                name_count += 1
                if name_count > 30:
                    raise ValueError("指定座位合计最多 30 个（按组内座位数计算）")
                group.append(v)
            if not group:
                raise ValueError("指定座位偏好没有新增座位")
            clean.append({"mode": "names", "values": group})
        elif mode == "regex":
            pattern = str(p.get("pattern") or "")
            try:
                re.compile(pattern)
            except re.error as exc:
                raise ValueError(f"正则表达式无效：{exc}") from exc
            if not pattern:
                raise ValueError("正则表达式不能为空")
            clean.append({"mode": "regex", "pattern": pattern})
        elif mode == "any":
            clean.append({"mode": "any"})
        else:
            raise ValueError("偏好 mode 只能是 names / regex / any")
    return clean


def _login_name(cu: dict) -> str:
    return str(cu.get("user_student_name") or cu.get("user_nick") or "已登录")


def api_check(_body):
    c = _client_from_cookie()
    me = c.me()
    cu = providers.extract_user(me)
    if bot.err_code(me) or not cu:
        msg = bot.err_msg(me) or "未返回用户信息"
        state.set_login(False, msg=msg)
        state.add_log(f"登录检查失败：{msg}", "warning")
        return {"ok": True, "login": {"ok": False, "msg": msg}}
    name = _login_name(cu)
    state.set_login(True, name=name, msg="已登录")
    student_no = cu.get("user_student_no") or ""
    state.add_log(f"登录有效：{name}" + (f"（{student_no}）" if student_no else ""))
    return {"ok": True, "login": {
        "ok": True, "name": name,
        "student_no": cu.get("user_student_no") or "",
        "school": cu.get("user_sch") or (cu.get("sch") or {}).get("sch_name") or "",
    }}


def _python_for_login_refresh():
    """Find a real Python interpreter for the independent UI-automation helper.
    When running as PyInstaller one-file exe, sys.executable is the exe itself."""
    candidates = []
    for env_name in ("LIBSEAT_PYTHON_EXE", "LIBSEAT_PYTHON"):
        val = os.environ.get(env_name)
        if val:
            candidates.append(val)
    if not getattr(sys, "frozen", False):
        candidates.append(sys.executable)
    for name in ("python.exe", "python", "py.exe", "py"):
        p = shutil.which(name)
        if p:
            candidates.append(p)
    candidates.extend([
        str(Path(sys.executable).with_name("python.exe")),
        r"D:\Python\Python3.13.1\python.exe",
    ])
    seen = set()
    for p in candidates:
        if not p or p in seen:
            continue
        seen.add(p)
        if (Path(p).is_file()
                and not (getattr(sys, "frozen", False)
                         and Path(p).resolve() == Path(sys.executable).resolve())):
            return p
    return None


def api_refresh_login(_body):
    """In-app「更新登录」button: run the official WeChat entry flow locally,
    then reload/verify the new token session (or legacy Cookie)."""
    if state.busy:
        raise RuntimeError("当前正在执行抢座任务，请等它结束再更新登录")
    hm = datetime.now().strftime("%H:%M")
    block_reason = login_guard.manual_refresh_block_reason(hm)
    if block_reason:
        raise RuntimeError(block_reason)
    if not _login_refresh_lock.acquire(blocking=False):
        raise RuntimeError("已经有一个登录更新正在进行，请稍候")
    try:
        script = APP_DIR / "scripts" / "auto_refresh_login.py"
        if not script.is_file():
            raise RuntimeError(f"找不到登录更新模块：{script}（请保持程序目录完整）")
        py = _python_for_login_refresh()
        if not py:
            raise RuntimeError("找不到可用的 Python 解释器来运行登录更新模块")
        before_expired = bool(_cookie_info(state.config).get("cookie_expired"))
        state.add_log("开始自动更新微信登录：会短暂操作微信窗口，请不要动鼠标键盘…")
        now = datetime.now().strftime("%H:%M:%S")
        try:
            cp = subprocess.run(
                [py, "-I", str(script), "--config", str(CONFIG_FILE), "--target-time", now],
                cwd=str(APP_DIR), env=os.environ.copy(), capture_output=True,
                text=True, encoding="utf-8", errors="replace", timeout=240,
            )
        except subprocess.TimeoutExpired as exc:
            state.add_log("自动更新登录超时（240 秒）", "warning")
            raise RuntimeError("更新登录超时；请查看 logs 或确认微信窗口没有被挡住") from exc
        if cp.returncode != 0:
            lines = (cp.stdout or "").strip().splitlines()
            detail = next((ln for ln in reversed(lines) if "ERROR" in ln or "失败" in ln),
                          lines[-1] if lines else "")
            state.add_log("自动更新登录失败：" + detail[:300], "warning")
            raise RuntimeError("更新登录失败：" + (detail[:300] or f"退出码 {cp.returncode}"))
        result = api_check({})
        if not result.get("login", {}).get("ok"):
            raise RuntimeError("登录态已刷新但校验仍未通过：" + str(result.get("login", {}).get("msg") or ""))
        state.add_log("已更新微信登录并重新验证成功")
        return {
            "ok": True, "login": result["login"],
            "message": "登录已更新并验证成功" if before_expired else "当前登录已有效，无需更新",
        }
    finally:
        _login_refresh_lock.release()


def _booking_mode(body) -> str:
    mode = str((body or {}).get("mode") or state.config.get("booking_mode") or "tomorrow").strip().lower()
    if mode not in ("today", "tomorrow"):
        raise ValueError("mode 只能是 today 或 tomorrow")
    return mode


def api_libs(_body):
    c = _client_from_cookie()
    mode = _booking_mode(_body)
    if providers.is_new_ncu(c.provider):
        c.res_date = ((datetime.now().date() + timedelta(days=1)).isoformat()
                      if mode == "tomorrow" else None)
        libs, raw = c.libs()
        if not libs:
            msg = bot.err_msg(raw) or "场馆列表为空"
            if bot.is_auth_error(raw):
                state.set_login(False, msg=msg)
            raise RuntimeError(f"场馆列表为空：{msg}")
        data = [{**x, "mode": mode} for x in libs]
        with state.lock:
            state.libs = data
        state.add_log(f"{'明日预约' if mode == 'tomorrow' else '当天'}场馆列表已刷新，共 {len(data)} 个")
        return {"ok": True, "libs": data, "mode": mode}
    libs, raw = c.libs()
    if not libs:
        msg = bot.err_msg(raw) or "场馆列表为空"
        if bot.is_auth_error(raw):
            state.set_login(False, msg=msg)
        raise RuntimeError(f"场馆列表为空：{msg}")
    pre_map = {}
    if mode == "tomorrow":
        pre_libs, pre_raw = c.prereserve_libs()
        if not pre_libs:
            raise RuntimeError("明日预约场馆列表为空：" + (bot.err_msg(pre_raw) or "无 prereserve.libs"))
        pre_map = {str(x.get("lib_id")): x for x in pre_libs}
    data = []
    for x in libs:
        rt = x.get("lib_rt") or x.get("lib_policy") or {}
        is_open = x.get("is_open")
        seats_has, seats_total = rt.get("seats_has"), rt.get("seats_total")
        seats_used, seats_booking = rt.get("seats_used"), rt.get("seats_booking")
        if mode == "tomorrow":
            p = pre_map.get(str(x.get("lib_id")))
            if p is not None:
                is_open = p.get("is_open")
                seats_has, seats_total = p.get("num"), p.get("seats_total")
                seats_used = seats_booking = None
        data.append({
            "lib_id": x.get("lib_id"), "lib_name": x.get("lib_name"),
            "lib_floor": x.get("lib_floor"), "lib_type": x.get("lib_type"),
            "lib_group_id": x.get("lib_group_id"),
            "group_name": x.get("group_name") or "",
            "is_open": is_open, "seats_has": seats_has, "seats_total": seats_total,
            "seats_booking": seats_booking, "seats_used": seats_used,
            "open_time_str": rt.get("open_time_str"), "close_time_str": rt.get("close_time_str"),
            "advance_booking": rt.get("advance_booking"),
            "mode": mode,
        })
    with state.lock:
        state.libs = data
    state.add_log(f"{'明日预约' if mode == 'tomorrow' else '当天'}场馆列表已刷新，共 {len(data)} 个")
    resp = {"ok": True, "libs": data, "mode": mode}
    if getattr(c, "_last_record_user", False):
        resp["warning"] = "接口报告 isRecordUser=true：固定座位模式可能不适用普通预约流程"
        state.add_log(resp["warning"], "warning")
    return resp


def api_layout(body):
    c = _client_from_cookie()
    mode = _booking_mode(body)
    lib_id = _bounded_int(body, "lib_id", state.config.get("lib_id", 0), 0, 2_147_483_647)
    if not lib_id:
        raise ValueError("请先选择场馆")
    lib_type = _bounded_int(body, "lib_type", 0, -10, 10)
    if providers.is_new_ncu(c.provider):
        c.build_id = _bounded_int(body, "build_id", state.config.get("build_id", 0),
                                  0, 2_147_483_647)
        c.res_date = ((datetime.now().date() + timedelta(days=1)).isoformat()
                      if mode == "tomorrow" else None)
        lay, raw = c.layout(lib_id, 0)
    elif mode == "tomorrow":
        lay, raw = c.prereserve_layout(lib_id)
    else:
        lay, raw = c.layout(lib_id, lib_type)
    if lay is None:
        raise RuntimeError(("明日预约" if mode == "tomorrow" else "") + "座位图获取失败：" + bot.short_json(raw, 220))
    seats = lay.get("seats") or []
    prefs = body.get("seat_preferences") or state.config.get("seat_preferences") or []
    cands = bot.build_candidates(seats, prefs, c.provider)
    return {
        "ok": True, "mode": mode, "total": lay.get("seats_total") or len(seats),
        "candidates": len(cands), "sample": [s.get("name") for s in cands[:12]],
        "status_counts": bot.seat_counts(seats, c.provider),
        "res_date": lay.get("res_date") or "",
    }


def normalize_seat(provider, s: dict) -> dict:
    real = providers.is_real_seat(s)
    raw_status = s.get("seat_status")
    try:
        raw_int = int(raw_status) if raw_status is not None else None
    except (TypeError, ValueError):
        raw_int = None
    return {
        "key": s.get("key"), "name": str(s.get("name") or "").strip(),
        "x": s.get("x"), "y": s.get("y"), "type": s.get("type"),
        "width": s.get("width"), "height": s.get("height"),
        "rotation": s.get("rotation") or 0,
        "raw": raw_int, "seat": real,
        "state": providers.seat_state(provider, s) if real else providers.furniture_state(provider, s),
    }


def api_seatmap(body):
    c = _client_from_cookie()
    mode = _booking_mode(body)
    lib_id = _bounded_int(body, "lib_id", state.config.get("lib_id", 0), 0, 2_147_483_647)
    if not lib_id:
        raise ValueError("请先选择场馆")
    lib_type = _bounded_int(body, "lib_type", 0, -10, 10)
    if providers.is_new_ncu(c.provider):
        c.build_id = _bounded_int(body, "build_id", state.config.get("build_id", 0),
                                  0, 2_147_483_647)
        c.res_date = ((datetime.now().date() + timedelta(days=1)).isoformat()
                      if mode == "tomorrow" else None)
        lay, raw = c.layout(lib_id, 0)
    elif mode == "tomorrow":
        lay, raw = c.prereserve_layout(lib_id)
    else:
        lay, raw = c.layout(lib_id, lib_type)
    if lay is None:
        raise RuntimeError(("明日预约" if mode == "tomorrow" else "") + "座位图获取失败：" + bot.short_json(raw, 220))
    all_seats = [normalize_seat(c.provider, s) for s in lay.get("seats") or []]
    valid = []
    for s in all_seats:
        try:
            float(s["x"]); float(s["y"])
        except (TypeError, ValueError):
            continue
        valid.append(s)
    counts = Counter(s["state"] for s in valid if s["seat"])
    xs = [float(s["x"]) for s in valid]
    ys = [float(s["y"]) for s in valid]
    return {
        "ok": True, "lib_id": lib_id, "mode": mode,
        "max_x": max(xs) if xs else 0, "max_y": max(ys) if ys else 0,
        "total": lay.get("seats_total") or sum(counts.values()),
        "seats_left": counts.get("free", 0),
        "status_counts": dict(counts), "seats": valid, "fetched_at": time.time(),
        "res_date": lay.get("res_date") or "",
    }


def api_rules(body):
    c = _client_from_cookie()
    lib_id = _bounded_int(body, "lib_id", state.config.get("lib_id", 0), 0, 2_147_483_647)
    if not lib_id:
        raise ValueError("请先选择场馆")
    rule, raw = c.rule(lib_id)
    if rule is None:
        raise RuntimeError("规则读取失败：" + bot.short_json(raw, 220))
    return {"ok": True, "rule": rule}


def api_start(body):
    if state.busy:
        raise RuntimeError("已有任务在运行，请先停止")
    mode = _booking_mode(body)
    try:
        provider = providers.build_provider(state.config)
    except Exception as exc:
        raise RuntimeError(f"API 配置错误：{exc}") from exc
    lib_id = _bounded_int(body, "lib_id", state.config.get("lib_id", 0), 1, 2_147_483_647)
    lib_type = _bounded_int(body, "lib_type", state.config.get("lib_type", 0), -10, 10)
    build_id = (_bounded_int(body, "build_id", state.config.get("build_id", 0),
                             0, 2_147_483_647)
                if providers.is_new_ncu(provider) else 0)
    if providers.is_new_ncu(provider) and not build_id:
        raise RuntimeError("缺少 build_id；请先点「刷新场馆」并重新选择场馆")
    prefs = validate_preferences(body.get("seat_preferences") or state.config.get("seat_preferences"))
    now_mode = bool(body.get("now"))
    dry_run = bool(body.get("dry_run"))
    if mode == "tomorrow":
        if not providers.supports_tomorrow(provider):
            raise RuntimeError("当前 API profile 没有明日预约接口")
        default_time = state.config.get("tomorrow_trigger_time") or "17:00:00"
        default_advance = state.config.get("tomorrow_advance_ms", 0)
    else:
        default_time = state.config.get("trigger_time") or "07:45:00"
        default_advance = state.config.get("advance_ms", 120)
    time_str = str(body.get("time") or default_time)
    target_dt = datetime.combine(datetime.now().date(), bot.parse_time(time_str))
    try:
        advance = _bounded_int(body, "advance_ms", default_advance, 0, 5000)
        attempts = _bounded_int(body, "max_attempts", state.config.get("max_attempts", 10), 1, 30)
        prefetch = _bounded_int(body, "prefetch_seconds", state.config.get("prefetch_seconds", 90), 0, 3600)
    except ValueError as exc:
        raise RuntimeError(str(exc)) from exc

    if not now_mode and target_dt.timestamp() <= time.time():
        raise RuntimeError("该时间今天已经过了，请改用「立即尝试」或修改时间")
    if mode == "tomorrow" and now_mode and not dry_run and datetime.now().time() < bot.parse_time(time_str):
        raise RuntimeError(
            f"官方明日预约窗口从每天 {time_str} 开始；现在尚未开放。"
            "请先勾「演练（不提交）」点「立即明日尝试」检查流程，或设好时间后点「开始等待」。"
        )

    path, text, bundle = require_cookie()
    import providers as _providers  # local name avoids confusing the module with local variable
    assert isinstance(provider, _providers.Provider)
    if not dry_run:
        ok, why, cst = bot.check_auth_window(
            bundle, state.config, None if now_mode else target_dt.timestamp(),
            provider=provider,
        )
        if not ok:
            raise RuntimeError(why)
        if not cst["known"]:
            state.add_log("登录态无到期元数据；已允许启动，但会在真正提交前实时校验登录。", "warning")

    # Basic structural validation before persisting.
    for key in ("pushplus_token", "wecom_webhook"):
        if not isinstance(state.config.get(key, ""), str):
            raise RuntimeError(f"config.{key} 必须是字符串")

    opts = {
        "lib_id": lib_id, "lib_type": lib_type, "build_id": build_id,
        "time": time_str, "now": now_mode,
        "dry_run": dry_run, "advance_ms": advance, "max_attempts": attempts,
        "prefetch_seconds": prefetch, "seat_preferences": prefs, "mode": mode,
    }
    with state.lock:
        if state.busy:  # re-check atomically: two simultaneous POST /api/start must not both win
            raise RuntimeError("已有任务在运行，请先停止")
        state.config.update({
            "lib_id": lib_id, "lib_type": lib_type, "build_id": build_id,
            "booking_mode": mode,
            "max_attempts": attempts, "prefetch_seconds": prefetch,
            "seat_preferences": prefs,
        })
        if mode == "tomorrow":
            state.config["tomorrow_trigger_time"] = time_str
            state.config["tomorrow_advance_ms"] = advance
        else:
            state.config["trigger_time"] = time_str
            state.config["advance_ms"] = advance
        state.busy = True
        state.stop.clear()
        state.result = None
        state.dry_run = dry_run
        state.set_phase("checking")
        state.countdown_end = None
        state.countdown_start = None
        save_config(state.config)
    state.add_log(("明日预约" if mode == "tomorrow" else "当天") +
                  ("演练任务已启动（不提交预约）" if dry_run else "任务已启动"))
    threading.Thread(target=run_worker, args=(opts,), daemon=True).start()
    return {"ok": True}


def api_stop(_body):
    state.stop.set()
    state.add_log("收到停止请求")
    return {"ok": True}


def api_push_test(_body):
    if not (state.config.get("pushplus_token") or "").strip() and \
            not (state.config.get("wecom_webhook") or "").strip():
        raise RuntimeError("还没有配置推送通道，请先填写 Token 或 Webhook")
    bot.notify(state.config, "NCU LibSeat 测试推送", "如果你看到这条消息，推送通道正常。")
    return {"ok": True}


def api_config(_body):
    return {"ok": True, "config": state.config}


def api_config_save(body):
    allowed = {
        "pushplus_token", "wecom_webhook", "cookie_file", "seat_preferences",
        "wechat_exe", "login_refresh_failure_popup",
        "trigger_time", "advance_ms", "prefetch_seconds", "max_attempts",
        "tomorrow_trigger_time", "tomorrow_advance_ms", "booking_mode",
        "lib_id", "lib_type", "build_id", "cookie_expires_at", "session_file",
        "planned_end_time",
    }
    with state.lock:
        cfg = copy.deepcopy(state.config)
        for k in allowed & set(body):
            cfg[k] = body[k]
        try:
            if "seat_preferences" in body:
                cfg["seat_preferences"] = validate_preferences(body["seat_preferences"])
            if "trigger_time" in body:
                bot.parse_time(str(cfg["trigger_time"]))
            if "tomorrow_trigger_time" in body:
                bot.parse_time(str(cfg["tomorrow_trigger_time"]))
            if "tomorrow_advance_ms" in body:
                cfg["tomorrow_advance_ms"] = _bounded_int(
                    body, "tomorrow_advance_ms", cfg.get("tomorrow_advance_ms", 0), 0, 5000)
            if "booking_mode" in body:
                cfg["booking_mode"] = str(cfg["booking_mode"]).strip().lower()
                if cfg["booking_mode"] not in ("today", "tomorrow"):
                    raise ValueError("booking_mode 只能是 today 或 tomorrow")
            if "advance_ms" in body:
                cfg["advance_ms"] = _bounded_int(body, "advance_ms", cfg["advance_ms"], 0, 5000)
            if "max_attempts" in body:
                cfg["max_attempts"] = _bounded_int(body, "max_attempts", cfg["max_attempts"], 1, 30)
            if "prefetch_seconds" in body:
                cfg["prefetch_seconds"] = _bounded_int(body, "prefetch_seconds", cfg["prefetch_seconds"], 0, 3600)
            cfg["cookie_file"] = str(cfg.get("cookie_file") or "cookie.txt")
            cfg["session_file"] = str(cfg.get("session_file") or "zxsyy_session.json")
            try:
                bot.resolve_auth_path(BASE, cfg)
            except (ValueError, bot.ConfigError):
                # A stale cookie_file/session_file from the other profile must
                # not make saving unrelated settings impossible.
                if "session_file" in body or "cookie_file" in body:
                    raise
            cov = cookie_utils.parse_expiry_value(cfg.get("cookie_expires_at"))
            if cfg.get("cookie_expires_at") not in ("", None) and cov is None:
                raise ValueError("cookie_expires_at 需要 ISO 时间（如 2026-12-24T16:30:00+08:00）或 unix 秒")
            if "lib_id" in body:
                cfg["lib_id"] = _bounded_int(body, "lib_id", 0, 0, 2_147_483_647)
            if "lib_type" in body:
                cfg["lib_type"] = _bounded_int(body, "lib_type", 0, -10, 10)
            if "build_id" in body:
                cfg["build_id"] = _bounded_int(body, "build_id", 0, 0, 2_147_483_647)
            if "planned_end_time" in body:
                value = str(cfg.get("planned_end_time") or "").strip()
                if value:
                    bot.parse_time(value)
                cfg["planned_end_time"] = value
        except (ValueError, TypeError, bot.ConfigError) as exc:
            raise RuntimeError(str(exc)) from exc
        state.config = cfg
        save_config(cfg)
    return {"ok": True, "config": state.config}


def api_history(_body):
    return {"ok": True, "history": state.history[:10]}


def api_quit(_body):
    state.stop.set()
    state.add_log("程序退出")

    def _exit_soon():
        time.sleep(0.25)
        os._exit(0)

    threading.Thread(target=_exit_soon, daemon=True).start()
    return {"ok": True}


ROUTES = {
    ("GET", "/api/config"): api_config,
    ("GET", "/api/history"): api_history,
    ("POST", "/api/check"): api_check,
    ("POST", "/api/refresh_login"): api_refresh_login,
    ("POST", "/api/libs"): api_libs,
    ("POST", "/api/layout"): api_layout,
    ("POST", "/api/rules"): api_rules,
    ("POST", "/api/start"): api_start,
    ("POST", "/api/stop"): api_stop,
    ("POST", "/api/push/test"): api_push_test,
    ("POST", "/api/config"): api_config_save,
    ("POST", "/api/quit"): api_quit,
    ("POST", "/api/seatmap"): api_seatmap,
}


# ---------------------------------------------------------------- HTTP

MIME = {
    ".html": "text/html; charset=utf-8", ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8", ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml", ".png": "image/png", ".ico": "image/x-icon",
    ".woff2": "font/woff2",
}

SECURITY_HEADERS = [
    ("X-Content-Type-Options", "nosniff"),
    ("X-Frame-Options", "DENY"),
    ("Referrer-Policy", "no-referrer"),
    ("Content-Security-Policy",
     "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; "
     "script-src 'self'; connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"),
]


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "LibSeat/2.0"

    def log_message(self, fmt, *args):
        pass

    def _host_ok(self) -> bool:
        host = (self.headers.get("Host") or "").strip().lower()
        if not host:
            # HTTP/1.0 clients may omit Host; do not allow remote abuse via a
            # false X-Forwarded-Host, since the listener is loopback-only.
            return self.client_address[0] in ("127.0.0.1", "::1")
        name = host.rsplit(":", 1)[0] if not host.startswith("[") else host.split("]")[0][1:]
        return name in ("127.0.0.1", "localhost")

    def _origin_ok(self) -> bool:
        origin = (self.headers.get("Origin") or "").strip().lower()
        if not origin:
            return True
        host = (self.headers.get("Host") or "").strip().lower()
        return origin == f"http://{host}" and self._host_ok()

    def _send(self, code, payload, ctype="application/json; charset=utf-8", headers=None):
        if isinstance(payload, (dict, list)):
            payload = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        elif isinstance(payload, str):
            payload = payload.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        for k, v in SECURITY_HEADERS:
            self.send_header(k, v)
        for k, v in headers or []:
            self.send_header(k, v)
        self.end_headers()
        try:
            self.wfile.write(payload)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _body(self):
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError as exc:
            raise ValueError("无效 Content-Length") from exc
        if n < 0 or n > 1_000_000:
            raise ValueError("请求体过大")
        if not n:
            return {}
        raw = self.rfile.read(n)
        try:
            value = json.loads(raw.decode("utf-8"))
        except Exception as exc:
            raise ValueError("请求体不是有效 JSON") from exc
        if not isinstance(value, dict):
            raise ValueError("请求体必须是 JSON 对象")
        return value

    def do_GET(self):
        if not self._host_ok():
            return self._send(403, {"ok": False, "error": "invalid host"})
        parsed = urlparse(self.path)
        if parsed.path == "/api/state":
            qs = parse_qs(parsed.query)
            try:
                since = int((qs.get("since") or ["0"])[0] or 0)
            except ValueError:
                since = 0
            return self._send(200, state.snapshot(since))
        if parsed.path.startswith("/api/"):
            fn = ROUTES.get(("GET", parsed.path))
            if not fn:
                return self._send(404, {"ok": False, "error": "not found"})
            return self._safe(fn, {})
        self._static(parsed.path)

    def do_POST(self):
        if not self._host_ok():
            self.close_connection = True
            return self._send(403, {"ok": False, "error": "invalid host"},
                              headers=[("Connection", "close")])
        if not self._origin_ok():
            # The request body may still be unread. Close the keep-alive
            # connection so it cannot be parsed as the next request line.
            self.close_connection = True
            return self._send(403, {"ok": False, "error": "cross-origin request blocked"},
                              headers=[("Connection", "close")])
        ctype = (self.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
        if ctype != "application/json":
            self.close_connection = True
            return self._send(415, {"ok": False, "error": "Content-Type must be application/json"},
                              headers=[("Connection", "close")])
        parsed = urlparse(self.path)
        fn = ROUTES.get(("POST", parsed.path))
        if not fn:
            return self._send(404, {"ok": False, "error": "not found"})
        self._safe(fn, None, parse_body=True)

    def do_OPTIONS(self):
        return self._send(405, {"ok": False, "error": "CORS not enabled"})

    def _safe(self, fn, body, parse_body=False):
        try:
            if parse_body:
                body = self._body()
            res = fn(body)
            if res is None:
                res = {"ok": True}
            self._send(200, res)
        except Exception as exc:  # noqa: BLE001
            log.warning("API 失败：%s", exc)
            self._send(400, {"ok": False, "error": str(exc)})

    def _static(self, path):
        if path in ("/", ""):
            rel = "index.html"
        elif path == "/favicon.ico":
            rel = "favicon.ico"
        elif path.startswith("/static/"):
            rel = path[len("/static/"):]
        else:
            return self._send(404, "not found", "text/plain; charset=utf-8")
        p = (WEB / rel).resolve()
        try:
            p.relative_to(WEB)
        except ValueError:
            return self._send(403, "forbidden", "text/plain; charset=utf-8")
        if not p.is_file():
            if rel == "favicon.ico":
                return self._send(204, b"", "image/x-icon")
            return self._send(404, "not found", "text/plain; charset=utf-8")
        self._send(200, p.read_bytes(), MIME.get(p.suffix.lower(), "application/octet-stream"))


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def fatal(msg):
    try:
        (BASE / "startup-error.log").write_text(f"{datetime.now()} {msg}\n", encoding="utf-8")
    except Exception:
        pass
    if getattr(sys, "frozen", False) and os.name == "nt":
        try:
            import ctypes
            ctypes.windll.user32.MessageBoxW(0, msg, "NCU LibSeat 启动失败", 0x10)
        except Exception:
            pass


def existing_instance():
    if os.environ.get("LIBSEAT_PORT"):
        return None
    import urllib.request
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    for p in range(8765, 8785):
        try:
            with opener.open(f"http://127.0.0.1:{p}/api/state", timeout=0.35) as r:
                if not r.headers.get("Server", "").startswith("LibSeat"):
                    continue
                data = json.loads(r.read().decode("utf-8"))
                if data.get("app") == "ncu-libseat" and "seq" in data and "phase" in data:
                    return p
        except Exception:
            continue
    return None


def main():
    has_console = sys.stderr is not None
    if has_console:
        logging.basicConfig(level=logging.INFO)
    log.setLevel(logging.INFO)
    log.addHandler(LogBridge())
    log.propagate = has_console
    try:
        (BASE / "logs").mkdir(parents=True, exist_ok=True)
        fh = logging.FileHandler(BASE / "logs" / f"libseat-{datetime.now():%Y%m%d}.log", encoding="utf-8")
        fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        log.addHandler(fh)
    except Exception:
        pass

    old = existing_instance()
    if old:
        url = f"http://127.0.0.1:{old}/"
        if not os.environ.get("LIBSEAT_NO_BROWSER"):
            webbrowser.open(url)
        return 0

    global PORT
    start_port = int(os.environ.get("LIBSEAT_PORT", "8765"))
    httpd = None
    for p in range(start_port, start_port + 20):
        try:
            httpd = Server(("127.0.0.1", p), Handler)
            PORT = p
            break
        except OSError:
            continue
    if httpd is None:
        fatal(f"端口 {start_port}-{start_port + 19} 都被占用了")
        return 1

    url = f"http://127.0.0.1:{PORT}/"
    if has_console:
        print(f"NCU LibSeat 已启动：{url}")
        print(f"数据目录：{BASE}")
        print("关闭本窗口即退出程序。")
    if not os.environ.get("LIBSEAT_NO_BROWSER"):
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:  # noqa: BLE001
        import traceback
        fatal(f"{exc}\n\n{traceback.format_exc()}")
        raise
