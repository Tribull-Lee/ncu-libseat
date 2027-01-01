#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Fully local, DSH-free login refresh for the daily 17:00 seat task.

Windows Task Scheduler runs this while the user is away.  It restores the
already logged-in PC WeChat window, opens the official library account's seat
page (if needed), clicks the official "登录已经失败,确认重新登录" dialog, lets
WeChat OAuth renew its own Authorization cookie, then reads that CURRENT cookie
from the WeChat webview memory (same helper as the manual refresh).

It never types a password or bypasses a captcha.  If WeChat asks for a phone
confirmation / QR login or the page requires a verification code, it stops and
logs it.  Requires an unlocked desktop, WeChat logged in and PC on.

The DSH agent used to do these UI clicks via computer-use; this file replaces
that dependency with direct Windows UI Automation (uiautomation + pywin32).
"""
from __future__ import annotations

import argparse
import ctypes
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import time
import traceback
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(SCRIPTS))

import bot  # noqa: E402
import cookie_utils  # noqa: E402
import providers  # noqa: E402

log = logging.getLogger("libseat")


class RefreshError(RuntimeError):
    pass


# ---------------------------------------------------------------- Win/UIA helpers

def _uia():
    import uiautomation as auto
    auto.SetGlobalSearchTimeout(2.0)
    return auto


def _win32():
    import win32con
    import win32gui
    return win32con, win32gui


def _window_area(hwnd: int) -> tuple[int, int, int, int]:
    _wc, wg = _win32()
    return wg.GetWindowRect(hwnd)


def force_foreground(hwnd: int) -> bool:
    """Bring WeChat to front even though a scheduled background process is not
    allowed to call SetForegroundWindow unconditionally on Windows."""
    auto = _uia()
    import win32api
    import win32con
    for _ in range(3):
        try:
            if int(auto.GetForegroundWindow()) == int(hwnd):
                return True
        except Exception:
            pass
        try:
            # A recent synthetic Alt tap unlocks SetForegroundWindow for the
            # background process (standard Windows foreground-lock behaviour).
            win32api.keybd_event(win32con.VK_MENU, 0, 0, 0)
            time.sleep(0.05)
            win32api.keybd_event(win32con.VK_MENU, 0, win32con.KEYEVENTF_KEYUP, 0)
            auto.SetForegroundWindow(hwnd)
        except Exception:
            try:
                auto.SetForegroundWindow(hwnd)
            except Exception:
                pass
        time.sleep(0.3)
    try:
        return int(auto.GetForegroundWindow()) == int(hwnd)
    except Exception:
        return False


def find_wechat_hwnd() -> int:
    """Return the main 微信 top-level window handle (works when minimized)."""
    auto = _uia()
    candidates = []
    for c in auto.GetRootControl().GetChildren():
        try:
            # The WeChat main window is Qt (Qt51514QWindowIcon).  WebViews
            # opened *by* WeChat are Chrome_WidgetWin_0 windows also named 微信;
            # never choose those as the main window/foreground target.
            if (c.ControlTypeName == "WindowControl" and (c.Name or "") == "微信"
                    and str(c.ClassName or "").startswith("Qt5")):
                h = int(c.NativeWindowHandle or 0)
                if h:
                    candidates.append(h)
        except Exception:
            pass
    if not candidates:
        # Fallback: enumerate through Win32 and match WeChat's Qt window class.
        _wc, wg = _win32()
        def cb(h, _):
            try:
                if wg.GetWindowText(h) == "微信" and wg.GetClassName(h).startswith("Qt5"):
                    candidates.append(int(h))
            except Exception:
                pass
            return True
        wg.EnumWindows(cb, 0)
    if not candidates:
        raise RefreshError("找不到电脑版微信窗口（微信可能未启动）")
    return candidates[0]


def prepare_window(hwnd: int):
    """Restore a minimized window and put it in the foreground for clicks."""
    auto = _uia()
    _wc, wg = _win32()
    wg.ShowWindow(hwnd, 9)  # SW_RESTORE
    force_foreground(hwnd)
    time.sleep(0.3)
    # If WeChat is showing the small cover window with 进入微信, press it.
    w = auto.ControlFromHandle(hwnd)
    cover = _find_control(w, "进入微信")
    if cover is not None:
        log.info("微信主窗口是入口封面，点击「进入微信」")
        _click_control(cover)
        time.sleep(2.5)
    force_foreground(hwnd)
    time.sleep(0.2)
    return w


def _wechat_main_process_running() -> bool:
    """True when the main Weixin/WeChat process (not a helper subprocess) exists."""
    try:
        import psutil
    except Exception:  # noqa: BLE001
        return False
    try:
        for proc in psutil.process_iter(["name", "cmdline"]):
            name = str(proc.info.get("name") or "").lower()
            if name not in ("weixin.exe", "wechat.exe"):
                continue
            cmdline = proc.info.get("cmdline") or []
            if not any(str(x).lower().startswith("--type=") for x in cmdline):
                return True
    except Exception:  # noqa: BLE001
        return False
    return False


def find_wechat_exe(cfg=None):
    """Locate the installed PC WeChat executable without requiring PATH setup.

    Order: explicit config/env, Windows uninstall registry, running process,
    common install folders.  Returns None if no executable can be found.
    """
    cfg = cfg if isinstance(cfg, dict) else {}
    raw_candidates = [
        os.environ.get("LIBSEAT_WECHAT_EXE") or "",
        str(cfg.get("wechat_exe") or ""),
    ]
    candidates = []
    for raw in raw_candidates:
        raw = raw.strip().strip('"')
        if raw:
            candidates.append(Path(os.path.expandvars(os.path.expanduser(raw))))
    try:
        import winreg
        for hive, subkey in (
            (winreg.HKEY_CURRENT_USER, r"Software\Tencent\Weixin"),
            (winreg.HKEY_CURRENT_USER, r"Software\Tencent\WeChat"),
            (winreg.HKEY_LOCAL_MACHINE, r"Software\Tencent\Weixin"),
            (winreg.HKEY_LOCAL_MACHINE, r"Software\Tencent\WeChat"),
            (winreg.HKEY_LOCAL_MACHINE, r"Software\WOW6432Node\Tencent\Weixin"),
            (winreg.HKEY_LOCAL_MACHINE, r"Software\WOW6432Node\Tencent\WeChat"),
        ):
            try:
                with winreg.OpenKey(hive, subkey) as key:
                    install, _ = winreg.QueryValueEx(key, "InstallPath")
                for exe_name in ("Weixin.exe", "WeChat.exe"):
                    candidates.append(Path(str(install)) / exe_name)
            except OSError:
                continue
    except Exception:  # noqa: BLE001
        pass
    try:
        import psutil
        for proc in psutil.process_iter(["name", "exe"]):
            if str(proc.info.get("name") or "").lower() in ("weixin.exe", "wechat.exe"):
                if proc.info.get("exe"):
                    candidates.append(Path(str(proc.info["exe"])))
    except Exception:  # noqa: BLE001
        pass
    for env_name in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
        base = os.environ.get(env_name)
        if not base:
            continue
        for sub in ("Tencent/Weixin", "Tencent/WeChat", "Weixin", "WeChat"):
            for exe_name in ("Weixin.exe", "WeChat.exe"):
                candidates.append(Path(base) / sub / exe_name)
    for exe_name in ("Weixin.exe", "WeChat.exe"):
        try:
            found = shutil.which(exe_name)
        except Exception:  # noqa: BLE001
            found = None
        if found:
            candidates.append(Path(found))
    seen = set()
    for candidate in candidates:
        try:
            key = str(candidate.resolve()).lower()
            if key in seen:
                continue
            seen.add(key)
            if candidate.is_file():
                return candidate
        except Exception:  # noqa: BLE001
            continue
    return None


def ensure_wechat_window(cfg=None, start_timeout: float = 30.0) -> int:
    """Find the main WeChat window; launch PC WeChat first if it is closed."""
    try:
        return find_wechat_hwnd()
    except RefreshError as exc:
        log.info("%s；检查电脑版微信是否正在运行", exc)
    running = _wechat_main_process_running()
    if not running:
        exe = find_wechat_exe(cfg)
        if exe is None:
            raise RefreshError(
                "找不到电脑版微信窗口，也无法自动定位 Weixin.exe；"
                "请先手动打开微信，或在 config.json 的 wechat_exe 填写完整路径"
            )
        log.info("未检测到电脑版微信主进程，尝试自动启动：%s", exe)
        try:
            subprocess.Popen(
                [str(exe)], cwd=str(exe.parent),
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
            )
        except Exception as exc:  # noqa: BLE001
            raise RefreshError(f"自动启动电脑版微信失败：{exc}") from exc
    else:
        log.info("检测到电脑版微信主进程，等待主窗口出现")
    deadline = time.time() + max(1.0, float(start_timeout))
    while time.time() < deadline:
        time.sleep(0.5)
        try:
            hwnd = find_wechat_hwnd()
            log.info("电脑版微信窗口已就绪")
            return hwnd
        except RefreshError:
            continue
    raise RefreshError(
        "已尝试启动电脑版微信，但在等待时间内没有出现主窗口；"
        "请检查是否被扫码登录、入口封面或安全提示挡住"
    )


def _iter_controls(root, limit: int = 7000):
    """Iterative DFS over the UIA tree (small helper, no external walker)."""
    stack = [root]
    n = 0
    while stack and n < limit:
        cur = stack.pop()
        n += 1
        yield cur
        try:
            children = cur.GetChildren()
        except Exception:
            children = []
        for child in reversed(children):
            stack.append(child)


def _is_usable_rect(c) -> bool:
    try:
        r = c.BoundingRectangle
        return r is not None and r.width() > 0 and r.height() > 0 and not c.IsOffscreen
    except Exception:
        return False


def _find_control(root, name: str, *, exact: bool = True):
    """Find the tightest visible control whose Name equals/contains name."""
    exact_hits = []
    contains_hits = []
    for c in _iter_controls(root):
        nm = (c.Name or "").strip()
        if not nm or not _is_usable_rect(c):
            continue
        if c.ControlTypeName in ("DocumentControl", "WindowControl", "PaneControl"):
            continue
        if nm == name:
            exact_hits.append(c)
        elif len(nm) < 120 and name in nm:
            contains_hits.append(c)
    hits = exact_hits or contains_hits
    if not hits:
        return None
    # Prefer text/tight controls over large containing containers.
    hits.sort(key=lambda c: (c.BoundingRectangle.width() * c.BoundingRectangle.height()))
    return hits[0]


def _click_control(c):
    try:
        top = c.GetTopLevelControl()
        force_foreground(int(top.NativeWindowHandle))
        time.sleep(0.15)
    except Exception:
        pass
    try:
        c.SetFocus()
    except Exception:
        pass
    c.Click(simulateMove=False)


def _wait_for(root, name: str, timeout: float = 12.0):
    end = time.time() + timeout
    while time.time() < end:
        c = _find_control(root, name)
        if c is not None:
            return c
        time.sleep(0.35)
    return None


def wechat_top_windows():
    """All relevant top-level WeChat windows (main Qt + WeChatAppEx WebViews)."""
    auto = _uia()
    for attempt in range(3):
        try:
            out = []
            for c in auto.GetRootControl().GetChildren():
                try:
                    if (c.ControlTypeName == "WindowControl" and (c.Name or "") == "微信"
                            and (str(c.ClassName or "").startswith("Qt5")
                                 or str(c.ClassName or "") == "Chrome_WidgetWin_0")):
                        out.append(c)
                except Exception:  # noqa: BLE001
                    continue
            return out
        except Exception as exc:  # noqa: BLE001
            log.debug("读取微信顶层窗口失败（第 %d 次）：%s", attempt + 1, exc)
            time.sleep(0.2)
    return []


def find_any_control(name: str):
    """The seat page may be in the main Qt window's right pane OR in a
    detached WeChatAppEx search window.  Search every current WeChat window."""
    for attempt in range(3):
        try:
            for w in wechat_top_windows():
                c = _find_control(w, name)
                if c is not None:
                    return c
            return None
        except Exception as exc:  # noqa: BLE001
            log.debug("查找微信控件「%s」暂时失败（第 %d 次）：%s", name, attempt + 1, exc)
            time.sleep(0.2)
    return None


def wait_any_control(name: str, timeout: float = 12.0):
    end = time.time() + timeout
    while time.time() < end:
        c = find_any_control(name)
        if c is not None:
            return c
        time.sleep(0.35)
    return None


def log_wechat_window_state(prefix: str = "等待官方服务入口中"):
    """Log only a small set of navigation-related texts, never chat contents."""
    try:
        dbg = []
        for tw in wechat_top_windows():
            kws = [x for x in _short_texts(tw, 200)
                   if any(k in x for k in ("搜一搜", "搜索", "座位预约", "南昌大学",
                                           "服务", "登录已经失败", "明日预约"))][:8]
            dbg.append((int(tw.NativeWindowHandle), str(tw.ClassName)[:18], kws))
        log.info("%s：%s", prefix, dbg)
    except Exception as exc:  # noqa: BLE001
        log.info("%s时读取窗口失败：%s", prefix, exc)


def _client_click(hwnd: int, x: int, y: int, wait: float = 0.35):
    """Click a coordinate in the WeChat client area (used for the custom Qt
    sidebar / search box whose contents are not exposed as UIA elements)."""
    auto = _uia()
    _wc, wg = _win32()
    force_foreground(hwnd)
    time.sleep(wait)
    sx, sy = wg.ClientToScreen(hwnd, (int(x), int(y)))
    auto.Click(int(sx), int(sy), waitTime=wait)


def _clipboard_paste(text: str):
    """Paste Unicode text without leaving our search term on the clipboard."""
    import win32clipboard as cb
    auto = _uia()
    old = None
    try:
        cb.OpenClipboard()
        try:
            old = cb.GetClipboardData(cb.CF_UNICODETEXT)
        except Exception:
            old = None
        finally:
            cb.CloseClipboard()
    except Exception:
        pass
    cb.OpenClipboard()
    try:
        cb.EmptyClipboard()
        cb.SetClipboardText(text, cb.CF_UNICODETEXT)
    finally:
        cb.CloseClipboard()
    auto.SendKeys("{Ctrl}a", waitTime=0.05)
    auto.SendKeys("{Ctrl}v", waitTime=0.8)
    # WeChat reads the clipboard asynchronously; do not restore it too early.
    time.sleep(0.5)
    # Try to put the user's previous text back (text clipboard only).
    if isinstance(old, str):
        try:
            cb.OpenClipboard()
            cb.EmptyClipboard()
            cb.SetClipboardText(old, cb.CF_UNICODETEXT)
            cb.CloseClipboard()
        except Exception:
            pass


def _short_texts(root, limit: int = 300):
    out = []
    for c in _iter_controls(root):
        nm = (c.Name or "").strip().replace("\n", " ")
        if 0 < len(nm) <= 100 and nm not in out:
            out.append(nm)
            if len(out) >= limit:
                break
    return out


# ---------------------------------------------------------------- the official UI path

def _ocr_find_in_window(hwnd: int, wanted: str, *,
                        bottom_fraction: float = 0.32,
                        allow_extra: bool = False):
    """Find visible Chinese text by local Windows OCR (for the custom Qt
    bottom menu, which is not exposed to UIA). Returns absolute screen point."""
    import winocr
    from PIL import ImageGrab
    _wc, wg = _win32()
    l, t, r, b = wg.GetWindowRect(hwnd)
    # Foreground switching can transiently fail when called from a scheduler;
    # retry if the screen grab captured another window (OCR simply won't see 服务).
    for attempt in range(3):
        force_foreground(hwnd)
        time.sleep(0.25)
        try:
            if int(_uia().GetForegroundWindow()) != int(hwnd):
                log.warning("OCR 前微信未处于前台，重试 %d/3", attempt + 1)
                time.sleep(0.35)
                continue
        except Exception:
            pass
        shot = ImageGrab.grab(bbox=(int(l), int(t), int(r), int(b)))
        top = int(shot.height * (1.0 - bottom_fraction))
        crop = shot.crop((0, top, shot.width, shot.height))
        res = winocr.recognize_pil_sync(crop.resize((crop.width * 2, crop.height * 2)),
                                        lang="zh-Hans-CN")
        for line in res.get("lines", []):
            words = line.get("words") or []
            text = "".join(w["text"] for w in words).replace(" ", "")
            # Exact normalized text only.  "服务" must not match the sidebar's
            # "服务号" row (which sits in the same bottom OCR crop on tall windows).
            if allow_extra:
                if not (text == wanted or (text.startswith(wanted)
                                            and len(text) <= len(wanted) + 8)):
                    continue
            elif text != wanted:
                continue
            boxes = []
            for w in words:
                if w.get("text", "").replace(" ", "") in wanted or any(ch in w["text"] for ch in wanted):
                    boxes.append(w["bounding_rect"])
            if not boxes:
                boxes = [w["bounding_rect"] for w in words]
            xs = [x["x"] for x in boxes]
            ys = [x["y"] for x in boxes]
            x2s = [x["x"] + x["width"] for x in boxes]
            y2s = [x["y"] + x["height"] for x in boxes]
            # both crop and OCR were scaled x2
            cx = l + (min(xs) + max(x2s)) / 4.0
            cy = t + top + (min(ys) + max(y2s)) / 4.0
            return int(cx), int(cy), text, (l, t, r, b)
        time.sleep(0.4)
    return None


def _wechat_window_handles():
    handles = []
    try:
        for w in wechat_top_windows():
            hwnd = int(w.NativeWindowHandle or 0)
            if hwnd and hwnd not in handles:
                handles.append(hwnd)
    except Exception:  # noqa: BLE001
        pass
    try:
        main = find_wechat_hwnd()
        if main not in handles:
            handles.insert(0, main)
    except Exception:  # noqa: BLE001
        pass
    return handles


def _ocr_find_wechat_text(wanted: str, *, allow_extra: bool = False):
    """Search visible WeChat windows by local OCR for a navigation label."""
    for hwnd in _wechat_window_handles():
        try:
            found = _ocr_find_in_window(
                hwnd, wanted, bottom_fraction=1.0, allow_extra=allow_extra
            )
        except Exception as exc:  # noqa: BLE001
            log.debug("OCR 查找「%s」失败（窗口 0x%X）：%s", wanted, hwnd, exc)
            continue
        if found is not None:
            return found
    return None


def find_seat_entry(allow_ocr: bool = True):
    """Return ('uia', control) or ('ocr', point/tuple) for 座位预约, or None."""
    control = find_any_control("座位预约")
    if control is not None:
        return "uia", control
    if allow_ocr:
        point = _ocr_find_wechat_text("座位预约", allow_extra=True)
        if point is not None:
            return "ocr", point
    return None


def click_seat_entry(entry) -> None:
    kind, obj = entry
    if kind == "uia":
        _click_control(obj)
    else:
        auto = _uia()
        auto.Click(int(obj[0]), int(obj[1]), waitTime=0.4)


def wait_seat_entry(timeout: float = 30.0, ocr_interval: float = 1.5):
    """Wait for 座位预约 using UIA plus a throttled local-OCR fallback."""
    end = time.time() + timeout
    next_ocr = 0.0
    while time.time() < end:
        entry = find_seat_entry(allow_ocr=False)
        if entry is not None:
            return entry
        if time.time() >= next_ocr:
            entry = find_seat_entry(allow_ocr=True)
            if entry is not None:
                return entry
            next_ocr = time.time() + ocr_interval
        time.sleep(0.3)
    return None


def _wait_for_seat_page(timeout: float = 25.0) -> bool:
    end = time.time() + timeout
    next_ocr = 0.0
    while time.time() < end:
        if find_any_control("明日预约") is not None or find_any_control("登录已经失败") is not None:
            return True
        if _zxsyy_page_present() or _zxsyy_login_present():
            return True
        if time.time() >= next_ocr:
            if _seat_page_present(allow_ocr=True):
                return True
            next_ocr = time.time() + 2.5
        time.sleep(0.35)
    return False


def navigate_via_service_menu(hwnd: int) -> bool:
    """Correct path: 服务号（南昌大学图书馆）→ bottom「服务」→「座位预约」."""
    shot = None
    try:
        shot = _ocr_find_in_window(hwnd, "服务", bottom_fraction=0.32)
    except Exception as exc:  # noqa: BLE001
        log.warning("OCR 查找「服务」失败：%s", exc)
    if shot is not None:
        cx, cy, text, box = shot
        log.info("OCR 在底部菜单找到「%s」@(%s,%s)，点击", text[:30], cx, cy)
        force_foreground(hwnd)
        _uia().Click(int(cx), int(cy), waitTime=0.4)
        seat = wait_seat_entry(30.0)
        if seat is not None:
            click_seat_entry(seat)
            log.info("点击服务菜单中的「座位预约」（识别方式=%s）", seat[0])
            return _wait_for_seat_page(25.0)
        log.warning("点击服务菜单后 30 秒内没有识别到「座位预约」入口")
        log_wechat_window_state("点击服务后仍未识别到入口")
    return False


def navigate_via_search(hwnd: int, win):
    """Fallback: global search 南昌大学图书馆 → 服务 panel → 座位预约."""
    log.info("微信预约页未打开，准备走官方公众号搜索入口")
    # Ctrl+F focuses WeChat's global search box reliably regardless of window
    # geometry/DPI.  The old fixed coordinate click silently failed when the
    # window was resized or the layout changed.
    force_foreground(hwnd)
    auto = _uia()
    auto.SendKeys("{Ctrl}f", waitTime=0.2)
    time.sleep(0.35)
    _clipboard_paste("南昌大学图书馆")
    auto.SendKeys("{Enter}", waitTime=0.5)
    log.info("已提交微信搜一搜：南昌大学图书馆")

    # The exact-account query usually opens directly on the account's 服务
    # panel in a detached WeChatAppEx window.  Some WeChat versions show an
    # intermediate "搜一搜" search page with a real ButtonControl named 搜索;
    # handle both states without sending a second Enter (which would reset it).
    seat_entry = None
    search_clicked = False
    end = time.time() + 30.0
    last_dbg = 0.0
    next_ocr = 0.0
    next_service_check = time.time() + 2.5
    service_tried = False
    while time.time() < end:
        seat_entry = find_seat_entry(allow_ocr=False)
        if seat_entry is not None:
            break
        if time.time() >= next_ocr:
            seat_entry = find_seat_entry(allow_ocr=True)
            if seat_entry is not None:
                break
            next_ocr = time.time() + 1.5
        if not service_tried and time.time() >= next_service_check:
            next_service_check = time.time() + 3.0
            # With the current WeChat UI the exact-account search opens the
            # 服务号 chat in the main pane; 座位预约 then sits under the bottom
            # 「服务」 popup rather than directly on the search page.
            if (_ocr_find_wechat_text("我的图书馆")
                    or _ocr_find_wechat_text("南昌大学图书馆")):
                service_tried = True
                log.info("搜一搜已打开南昌大学图书馆账号，改走底部「服务」菜单")
                if navigate_via_service_menu(hwnd):
                    return
        search_btn = find_any_control("搜索")
        if (search_btn is not None and not search_clicked
                and search_btn.ControlTypeName.lower().startswith("button")):
            _click_control(search_btn)
            search_clicked = True
            log.info("点击「搜索」")
        if time.time() - last_dbg > 3:
            last_dbg = time.time()
            log_wechat_window_state("等待官方服务入口中")
        time.sleep(0.35)
    if seat_entry is None:
        seat_entry = wait_seat_entry(8.0)
    if seat_entry is None:
        # Fallback for a result card: click the library account name.
        acct = wait_any_control("南昌大学图书馆", timeout=5.0)
        if acct is not None:
            _click_control(acct)
            time.sleep(1.0)
            seat_entry = wait_seat_entry(12.0)
    if seat_entry is None:
        acct_point = _ocr_find_wechat_text("南昌大学图书馆")
        if acct_point is not None:
            _uia().Click(int(acct_point[0]), int(acct_point[1]), waitTime=0.4)
            time.sleep(1.0)
            seat_entry = wait_seat_entry(12.0)
    if seat_entry is None:
        # Last chance: the search may have left the official account chat open.
        if navigate_via_service_menu(hwnd):
            return
    if seat_entry is None:
        log_wechat_window_state("搜索公众号后仍未识别到入口")
        raise RefreshError(
            "已尝试服务菜单和微信搜一搜，但自动识别在超时内没有找到「座位预约」入口"
            "（不代表入口不存在；可能是页面加载慢、窗口被遮挡或微信未停在正确页面）"
        )
    click_seat_entry(seat_entry)
    log.info("点击「座位预约」（识别方式=%s）", seat_entry[0])


def navigate_to_seat_page(hwnd: int, win):
    # Preferred route as pointed out by the user: 服务号 → 服务 → 座位预约.
    if navigate_via_service_menu(hwnd):
        return
    # If the left sidebar is not on the 服务号 chat, fall back to global search.
    navigate_via_search(hwnd, win)


def _seat_page_present(win=None, *, allow_ocr: bool = False) -> bool:
    if _zxsyy_page_present() or _zxsyy_login_present():
        return True
    if (find_any_control("明日预约") is not None or
            find_any_control("登录已经失败") is not None):
        return True
    if allow_ocr:
        return bool(
            _ocr_find_wechat_text("明日预约", allow_extra=True)
            or _ocr_find_wechat_text("登录已经失败", allow_extra=True)
        )
    return False


def _login_failure_visible(*, allow_ocr: bool = False) -> bool:
    if find_any_control("登录已经失败") is not None:
        return True
    return bool(allow_ocr and _ocr_find_wechat_text("登录已经失败", allow_extra=True))


def _click_login_confirm(win, *, allow_ocr: bool = False) -> bool:
    btn = find_any_control("确定") if win is None else _find_control(win, "确定")
    if btn is None and allow_ocr:
        point = _ocr_find_wechat_text("确定")
        if point is not None:
            log.info("OCR 找到「登录已经失败，确认重新登录」的确定按钮，点击")
            _uia().Click(int(point[0]), int(point[1]), waitTime=0.4)
            return True
    if btn is None:
        return False
    log.info("点击「登录已经失败，确认重新登录」的确定按钮")
    _click_control(btn)
    return True


def trigger_login_and_wait(hwnd: int, win, deadline: float):
    """在已过期的预约页唤醒官方微信 OAuth，等到返回登录后的页面。"""
    # If the page was freshly opened, the failure modal is already present.
    if _login_failure_visible(allow_ocr=True):
        _click_login_confirm(None, allow_ocr=True)
    else:
        tile = find_any_control("明日预约")
        if tile is None:
            point = _ocr_find_wechat_text("明日预约", allow_extra=True)
            if point is None:
                return False
            log.info("OCR 找到「明日预约」，点击以触发登录检查（不会提交预约）")
            _uia().Click(int(point[0]), int(point[1]), waitTime=0.4)
        else:
            # Clicking the ordinary 明日预约 tile only opens a page (no booking is
            # submitted). With an expired Authorization it triggers the login dialog.
            log.info("点击「明日预约」以触发登录检查（不会提交预约）")
            _click_control(tile)
        # The API round-trip that reveals 40001 can take a moment. Poll instead
        # of checking once after only 0.8 s.
        dlg = False
        end = time.time() + 8.0
        next_ocr = 0.0
        while time.time() < end:
            if _login_failure_visible(allow_ocr=False):
                dlg = True
                break
            if time.time() >= next_ocr:
                if _login_failure_visible(allow_ocr=True):
                    dlg = True
                    break
                next_ocr = time.time() + 2.0
            time.sleep(0.35)
        if dlg:
            _click_login_confirm(None, allow_ocr=True)
        else:
            # Another visible message (e.g. "不在预约时间内") means the login
            # was still valid; no new token can be minted until it expires.
            return False

    # After 确定, WeChat performs the OAuth redirect itself. Wait for the
    # authenticated page (首页 with 明日预约) or until the script deadline.
    next_ocr = 0.0
    while time.time() < deadline:
        time.sleep(0.8)
        if (find_any_control("明日预约") is not None
                and not _login_failure_visible(allow_ocr=False)):
            return True
        if time.time() >= next_ocr:
            if (_ocr_find_wechat_text("明日预约", allow_extra=True)
                    and not _login_failure_visible(allow_ocr=True)):
                return True
            next_ocr = time.time() + 2.0
    return False


# ---------------------------------------------------------------- 2027 掌上南大 session

def _zxsyy_page_present() -> bool:
    """True when OCR sees the new reservation home page (not a generic '预约')."""
    return bool(_ocr_find_wechat_text("总座位", allow_extra=True)
                or _ocr_find_wechat_text("当前预约", allow_extra=True))


def _zxsyy_login_present() -> bool:
    """CAS/unified-auth page shown when the saved zxsyy token is expired."""
    return bool(_ocr_find_wechat_text("其他方式登录", allow_extra=True)
                or _ocr_find_wechat_text("账号密码登录", allow_extra=True))


def _click_zxsyy_wechat_login() -> bool:
    """Click the green WeChat icon on the unified-auth login page.

    The page offers password login plus two icons under 「其他方式登录」; the
    first (green) icon authenticates through the already logged-in PC WeChat.
    Locate the label by OCR and click slightly left/below it, never a password.
    """
    point = _ocr_find_wechat_text("其他方式登录", allow_extra=True)
    if point is None:
        return False
    # Measured on the official 920x1204 WeChat page: icon center is ~44 px
    # left and ~43 px below the center of the 「其他方式登录」 label.
    _uia().Click(int(point[0] - 44), int(point[1] + 43), waitTime=0.5)
    log.info("已在统一身份认证页点击微信图标（不输入账号密码）")
    return True


def refresh_session_from_memory(cfg, base: Path, target_ts, required: bool = True) -> bool:
    """Validate current zxsyy token candidates and save the newest valid one."""
    import refresh_cookie_from_wechat as rcm
    try:
        cands = rcm.scan_zxsyy_sessions()
    except Exception as exc:  # noqa: BLE001
        if required:
            raise RefreshError(f"扫描微信登录态失败：{exc}") from exc
        log.debug("扫描新版登录态失败：%s", exc)
        return False
    cands = [c for c in cands if c["exp"] > time.time() + 30]
    if not cands:
        if required:
            raise RefreshError("微信页面内存里没有找到有效的 zxsyy 登录态")
        return False
    last = ""
    for cand in sorted(cands, key=lambda x: x["exp"], reverse=True):
        auth_text = json.dumps({"token": cand["token"], "expirationTime": cand["expirationTime"]},
                               separators=(",", ":"))
        try:
            me = bot.Client.from_config(cfg, auth_text).me()
            login_ok = not bot.err_code(me) and bool(providers.extract_user(me))
        except Exception as exc:  # noqa: BLE001
            login_ok = False
            last = f"登录校验异常：{exc}"
        if not login_ok:
            last = last or f"官方接口拒绝该 token（{bot.err_msg(me)[:140]}）"
            continue
        path = bot.session_utils.resolve_session_path(base, cfg)
        bot.session_utils.write_session(path, cand["token"], cand["expirationTime"])
        record = bot.session_utils.parse_session_text(
            json.dumps({"token": cand["token"], "expirationTime": cand["expirationTime"]}))
        ok, why, _st = bot.check_auth_window(record, cfg, target_ts, provider=providers.build_provider(cfg))
        exp = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(cand["exp"]))
        log.info("已写入新版登录态（未显示 token）；到期=%s；覆盖目标 %s=%s%s",
                 exp, time.strftime("%H:%M:%S", time.localtime(target_ts)), ok,
                 "" if ok else "（" + why + "）")
        if ok:
            return True
        last = why
    if required:
        raise RefreshError("新版登录态未通过校验或未覆盖目标窗口：" + (last or "未知原因"))
    log.debug("暂未找到通过校验的新版登录态：%s", last)
    return False


def ensure_session(cfg, base: Path, args) -> int:
    """Refresh the CAS/WeChat zxsyy session through the official UI entry."""
    target = datetime.combine(datetime.now().date(), bot.parse_time(args.target_time))
    target_ts = target.timestamp()
    provider = providers.build_provider(cfg)
    ok0, why0 = False, "缺少登录态文件"
    try:
        _p, _text, record = bot.load_auth(base, cfg)
        ok0, why0, _st = bot.check_auth_window(record, cfg, target_ts, provider=provider)
    except (FileNotFoundError, ValueError) as exc:
        why0 = str(exc)
    if ok0 and not args.force:
        log.info("现有登录态已覆盖 %s 窗口，无需界面刷新", args.target_time)
        return 0
    if ok0 and args.force:
        log.info("已要求强制刷新登录态；开始读取微信当前登录")
    else:
        log.info("新版登录态不满足 %s 目标窗口：%s；开始刷新微信登录", args.target_time, why0)
    hwnd = ensure_wechat_window(cfg)
    win = prepare_window(hwnd)
    if not (_zxsyy_page_present() or _zxsyy_login_present()):
        log_wechat_window_state("当前微信未停在新版预约页")
        navigate_to_seat_page(hwnd, win)
        if not _wait_for_seat_page(30.0):
            log_wechat_window_state("打开座位预约页后")
            raise RefreshError("打开座位预约后未识别到新版预约页或统一身份认证登录页")

    clicked = False
    stale_tab_clicked = False
    loop_started = time.time()
    deadline = time.time() + 75.0
    while time.time() < deadline:
        if not clicked and _zxsyy_login_present():
            clicked = _click_zxsyy_wechat_login()
            if clicked:
                time.sleep(2.0)
        if refresh_session_from_memory(cfg, base, target_ts, required=False):
            return 0
        # A page left open from an earlier day still looks like 「预约」 but its
        # token may already be expired.  A read-only tab click makes the SPA
        # call the API; on 401 its own request wrapper reLaunches library-login
        # and leads to the CAS page where the WeChat icon can mint a new token.
        if not stale_tab_clicked and _zxsyy_page_present() and time.time() - loop_started > 2.0:
            point = _ocr_find_wechat_text("我的预约", allow_extra=True)
            if point is not None:
                log.info("当前登录态未通过校验，点击底部「我的预约」触发官方重新登录")
                _uia().Click(int(point[0]), int(point[1]), waitTime=0.4)
                stale_tab_clicked = True
                time.sleep(2.0)
                continue
        if not clicked and _zxsyy_page_present():
            # The page may already be logged in through an existing WeChat/CAS
            # session; give the frontend a little time to persist its token.
            time.sleep(1.0)
        else:
            time.sleep(1.2)
    if _zxsyy_login_present():
        raise RefreshError("统一身份认证登录页仍停留，未能通过微信图标完成登录；可能需要在微信中确认授权")
    raise RefreshError("刷新后仍未读到覆盖目标的新版登录态；请保持微信预约页打开后重试")


# ---------------------------------------------------------------- cookie extraction

def refresh_cookie_from_memory(cfg, base: Path, target_ts, required: bool = True) -> bool:
    """Read the latest cookie from this user's WeChat webview and write cookie.txt."""
    import refresh_cookie_from_wechat as rcm
    cands = [c for c in rcm.scan()
             if c["exp"] > time.time() + 30 and rcm.header_is_clean(c.get("header", ""))]
    if not cands:
        if required:
            raise RefreshError("微信 webview 内存里没有找到授权 Cookie")
        log.warning("内存里没有找到有效授权 Cookie")
        return False
    path = bot.resolve_cookie_path(base, cfg)
    last = ""
    # Try all clean candidates, newest expiry first.  A heap string can contain
    # a readable JWT but still be malformed (control bytes); never pick a
    # candidate merely because its expireAt is the largest.
    for cand in sorted(cands, key=lambda x: x["exp"], reverse=True):
        header = cand["header"]
        exp = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(cand["exp"]))
        try:
            me = bot.Client.from_config(cfg, header).me()
            login_ok = not bot.err_code(me) and bool(providers.extract_user(me))
        except Exception as exc:  # noqa: BLE001
            login_ok = False
            last = f"登录校验异常：{exc}"
        if not login_ok:
            last = last or f"Cookie 到期时间 {exp}，但登录校验未通过（{bot.err_msg(me)[:160]}）"
            log.warning("忽略一个未通过登录校验的 Cookie 候选（expireAt=%s）", exp)
            continue
        path.write_text(header, encoding="utf-8")
        _path, text, bundle = bot.load_cookie(base, cfg)
        ok, why, _st = cookie_utils.check_cookie_window(bundle, cfg, target_ts)
        log.info("已写入微信当前 Cookie（未显示值）；新 JWT expireAt=%s；覆盖目标 %s=%s%s",
                 exp, time.strftime("%H:%M:%S", time.localtime(target_ts)), ok,
                 "" if ok else "（" + why + "）")
        if ok:
            return True
        last = why
    if not required:
        log.warning("未找到通过登录校验且覆盖目标的 Cookie：%s", last)
        return False
    raise RefreshError("微信当前 Cookie 未通过登录校验或目标窗口：" + last)


def ensure_cookie(cfg, base: Path, args) -> int:
    target = datetime.combine(datetime.now().date(), bot.parse_time(args.target_time))
    target_ts = target.timestamp()
    _p, text, bundle = bot.load_cookie(base, cfg)
    ok0, why0, _st = cookie_utils.check_cookie_window(bundle, cfg, target_ts)
    if ok0 and not args.force:
        log.info("现有 Cookie 已覆盖 %s 窗口，无需界面刷新", args.target_time)
        return 0
    log.info("Cookie 不满足 %s 目标窗口：%s；开始独立刷新微信登录", args.target_time, why0)
    hwnd = ensure_wechat_window(cfg)
    win = prepare_window(hwnd)
    if not _seat_page_present(win):
        log_wechat_window_state("当前微信未停在座位预约页")
        navigate_to_seat_page(hwnd, win)
        # Wait for the page after click: either login failure dialog or 首页.
        if not _wait_for_seat_page(25.0):
            log_wechat_window_state("打开座位预约页后")
            raise RefreshError("打开座位预约页后既没有识别到登录失败提示，也没有识别到明日预约入口")
    if not trigger_login_and_wait(hwnd, win, time.time() + 30):
        # A stale page from before expiry may not surface its auth error on the
        # first click. Re-open it once through the normal service menu; a
        # freshly loaded page shows the official login-failed dialog at once.
        log.warning("首次点击未出现登录失败提示；通过服务号「服务」重新打开页面再试")
        if navigate_via_service_menu(hwnd) and _login_failure_visible(allow_ocr=True):
            trigger_login_and_wait(hwnd, win, time.time() + 30)
        elif not _login_failure_visible(allow_ocr=True):
            log.warning("未出现登录失败提示（可能是当前登录尚未过期，无法签新 JWT）")
    # The OAuth response is asynchronous; retry the memory read briefly.
    last = ""
    for _i in range(8):
        try:
            if refresh_cookie_from_memory(cfg, base, target_ts, required=True):
                return 0
        except Exception as exc:  # noqa: BLE001
            last = str(exc)
            time.sleep(0.8)
    raise RefreshError("微信登录刷新后仍未读到覆盖目标的 Cookie：" + last)


def capture_failure_screenshot(base: Path):
    """Save local-only diagnostic screenshots of visible WeChat windows."""
    try:
        from PIL import ImageGrab
        logs = base / "logs"
        logs.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        saved = []
        for idx, hwnd in enumerate(_wechat_window_handles()[:3], start=1):
            try:
                left, top, right, bottom = _window_area(hwnd)
                if right - left < 80 or bottom - top < 80:
                    continue
                if left < -10000 or top < -10000:
                    continue
                image = ImageGrab.grab(bbox=(int(left), int(top), int(right), int(bottom)))
                path = logs / f"login-refresh-fail-{stamp}-{idx}.png"
                image.save(path)
                saved.append(path.name)
            except Exception:  # noqa: BLE001
                continue
        if saved:
            log.info("已保存微信失败诊断截图（仅本地 logs，不会上传）：%s", "、".join(saved))
        old = sorted(logs.glob("login-refresh-fail-*.png"),
                     key=lambda p: p.stat().st_mtime, reverse=True)[9:]
        for path in old:
            try:
                path.unlink()
            except OSError:
                pass
        log_wechat_window_state("失败时微信窗口状态")
    except Exception as exc:  # noqa: BLE001
        log.warning("保存失败诊断信息时出错：%s", exc)


def main(argv=None):
    ap = argparse.ArgumentParser(description="独立刷新电脑微信预约登录态（不依赖 DSH）")
    ap.add_argument("--config", default=str(ROOT / "config.json"))
    ap.add_argument("--data-dir", default=None)
    ap.add_argument("--target-time", default="17:00:00")
    ap.add_argument("--force", action="store_true", help="即使现有登录态已覆盖目标也走界面")
    args = ap.parse_args(argv)

    cfg_path = Path(args.config).resolve()
    base = Path(args.data_dir).resolve() if args.data_dir else cfg_path.parent
    try:
        (base / "logs").mkdir(parents=True, exist_ok=True)
        fh = logging.FileHandler(base / "logs" / f"auto-refresh-{datetime.now():%Y%m%d}.log", encoding="utf-8")
        fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        root_log = logging.getLogger()
        root_log.setLevel(logging.INFO)
        root_log.addHandler(fh)
        if sys.stdout is not None:
            sh = logging.StreamHandler(sys.stdout)
            sh.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
            root_log.addHandler(sh)
        cfg = bot.read_config(cfg_path)
        log.info("开始独立检查微信登录刷新：target=%s", args.target_time)
        rc = ensure_session(cfg, base, args) if bot.is_token_provider(cfg) else ensure_cookie(cfg, base, args)
        log.info("独立刷新结束，退出码 %s", rc)
        return rc
    except Exception as exc:  # noqa: BLE001
        try:
            capture_failure_screenshot(base)
        except Exception:  # noqa: BLE001
            pass
        log.error("独立刷新失败：%s", exc)
        log.debug("traceback:\n%s", traceback.format_exc())
        return 2


if __name__ == "__main__":
    sys.exit(main())
