#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Windows helper: read the CURRENT NCU login state from this user's WeChat
webview memory and save it locally.

* 旧 seat-lib profile：读取当前请求头 Cookie，写入 cookie.txt。
* 2027 新版 zxsyy profile：读取 UniApp 本地登录对象中的 token 与
  expirationTime，校验后写入 zxsyy_session.json。

Use only on your own Windows session, after the seat page is open/loaded in
your already logged-in PC WeChat.  It does not log in, decrypt credentials,
bypass verification, or output the Cookie/token values.  The JWT must contain
userId/schId/expireAt and the nearby request memory must mention
seat-lib.ncu.edu.cn.  Prefer Fiddler/DevTools whenever you need a portable
capture; this is an optional convenience for the scheduled daily task.
"""
from __future__ import annotations

import argparse
import base64
import ctypes
import json
import re
import sys
import time
from ctypes import wintypes
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import bot  # noqa: E402
import cookie_utils  # noqa: E402
import providers  # noqa: E402
import session_utils  # noqa: E402

try:
    import psutil
except Exception:  # noqa: BLE001
    psutil = None


class MBI(ctypes.Structure):
    _fields_ = [
        ("BaseAddress", ctypes.c_void_p), ("AllocationBase", ctypes.c_void_p),
        ("AllocationProtect", wintypes.DWORD), ("PartitionId", wintypes.WORD),
        ("RegionSize", ctypes.c_size_t), ("State", wintypes.DWORD),
        ("Protect", wintypes.DWORD), ("Type", wintypes.DWORD),
    ]


def _jwt_claims(value):
    try:
        p = value.split(".")[1]
        return json.loads(base64.urlsafe_b64decode(p + "=" * (-len(p) % 4)))
    except Exception:  # noqa: BLE001
        return {}


def header_is_clean(header: str) -> bool:
    """A Cookie header copied from process memory must be printable ASCII only.

    Chrome's heap can contain partially-written request strings with NUL/control
    bytes.  Such a header can still contain a parsable JWT with a future
    expireAt, but the gateway rejects the malformed Cookie with HTTP 400.
    """
    if not isinstance(header, str) or not header or len(header) > 4000:
        return False
    if any(ord(ch) < 0x20 or ord(ch) > 0x7E for ch in header):
        return False
    for part in header.split(";"):
        part = part.strip()
        if not part:
            continue
        if "=" not in part or not part.split("=", 1)[0].strip():
            return False
    return True


def scan():
    if psutil is None:
        raise RuntimeError("需要 psutil；运行 py -I -m pip install -r requirements.txt")
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k.OpenProcess.restype = wintypes.HANDLE
    k.VirtualQueryEx.argtypes = [wintypes.HANDLE, ctypes.c_void_p, ctypes.POINTER(MBI), ctypes.c_size_t]
    k.VirtualQueryEx.restype = ctypes.c_size_t
    k.ReadProcessMemory.argtypes = [wintypes.HANDLE, ctypes.c_void_p, ctypes.c_void_p,
                                   ctypes.c_size_t, ctypes.POINTER(ctypes.c_size_t)]
    k.ReadProcessMemory.restype = wintypes.BOOL
    k.CloseHandle.argtypes = [wintypes.HANDLE]
    readable = {0x02, 0x04, 0x08, 0x20, 0x40, 0x80}
    MEM_COMMIT = 0x1000
    found = {}
    for proc in psutil.process_iter(["pid", "name"]):
        if proc.info["name"] != "WeChatAppEx.exe":
            continue
        pid = proc.pid
        h = k.OpenProcess(0x410, False, pid)
        if not h:
            continue
        addr = 0
        try:
            while addr < 0x7FFFFFFFFFFFFFFF:
                mbi = MBI()
                if not k.VirtualQueryEx(h, addr, ctypes.byref(mbi), ctypes.sizeof(mbi)):
                    break
                base = int(mbi.BaseAddress or 0)
                size = int(mbi.RegionSize)
                if size <= 0:
                    break
                prot = mbi.Protect & 0xFF
                if (mbi.State == MEM_COMMIT and prot in readable
                        and size <= 60 * 1024 * 1024):
                    buf = ctypes.create_string_buffer(size)
                    got = ctypes.c_size_t(0)
                    if k.ReadProcessMemory(h, base, buf, size, ctypes.byref(got)) and got.value:
                        data = buf.raw[:got.value]
                        pos = 0
                        while True:
                            i = data.find(b"Cookie: ", pos)
                            if i < 0:
                                break
                            j = data.find(b"\r\n", i)
                            if j < 0:
                                j = min(len(data), i + 4000)
                            head = data[i + 8:j]
                            if 50 < len(head) < 4000 and b"Authorization=" in head:
                                pre = data[max(0, i - 8000):i]
                                if b"seat-lib.ncu.edu.cn" in pre:
                                    try:
                                        hs = head.decode("latin1").strip()
                                    except Exception:
                                        hs = ""
                                    if not header_is_clean(hs):
                                        pos = i + 8
                                        continue
                                    pairs = {}
                                    for p in hs.split(";"):
                                        if "=" in p:
                                            kk, vv = p.split("=", 1)
                                            pairs[kk.strip()] = vv.strip()
                                    claims = _jwt_claims(pairs.get("Authorization", ""))
                                    exp = claims.get("expireAt")
                                    if exp and claims.get("userId") is not None and claims.get("schId") is not None:
                                        exp = float(exp) / 1000 if exp > 10**12 else float(exp)
                                        if hs not in found or exp > found[hs]["exp"]:
                                            found[hs] = {"header": hs, "exp": exp, "claims_keys": sorted(claims)}
                            pos = i + 8
                addr = base + size
        finally:
            k.CloseHandle(h)
    return list(found.values())


def scan_zxsyy_sessions():
    """Return candidate ``{token, exp, expirationTime}`` from WeChatAppEx heap.

    The token is a random opaque value (not a JWT).  Chromium stores request
    headers in separate heap strings, so a parsed JS object is not reliably
    contiguous.  We read the CURRENT ``token:`` request header instead and add
    a conservative local expiry estimate (24 h; the observed server lifetime is
    about 48 h).  This makes the scheduled daily task refresh daily while never
    trusting an estimate beyond a known-valid API response.  Values are never
    printed; every candidate is validated against the official API first.
    """
    if psutil is None:
        raise RuntimeError("需要 psutil；运行 py -I -m pip install -r requirements.txt")
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k.OpenProcess.restype = wintypes.HANDLE
    k.VirtualQueryEx.argtypes = [wintypes.HANDLE, ctypes.c_void_p, ctypes.POINTER(MBI), ctypes.c_size_t]
    k.VirtualQueryEx.restype = ctypes.c_size_t
    k.ReadProcessMemory.argtypes = [wintypes.HANDLE, ctypes.c_void_p, ctypes.c_void_p,
                                   ctypes.c_size_t, ctypes.POINTER(ctypes.c_size_t)]
    k.ReadProcessMemory.restype = wintypes.BOOL
    k.CloseHandle.argtypes = [wintypes.HANDLE]
    readable = {0x02, 0x04, 0x08, 0x20, 0x40, 0x80}
    found = {}
    # Only actual outgoing HTTP header strings, in a heap region that also
    # mentions the zxsyy site.  This avoids treating JS source or UI text as a
    # token (which would otherwise cause dozens of pointless API calls).
    header_re = re.compile(rb"token: ([A-Za-z0-9._~+/\-=]{20,300})")
    for proc in psutil.process_iter(["pid", "name"]):
        if proc.info["name"] != "WeChatAppEx.exe":
            continue
        h = k.OpenProcess(0x410, False, proc.pid)
        if not h:
            continue
        addr = 0
        try:
            while addr < 0x7FFFFFFFFFFFFFFF:
                mbi = MBI()
                if not k.VirtualQueryEx(h, addr, ctypes.byref(mbi), ctypes.sizeof(mbi)):
                    break
                base = int(mbi.BaseAddress or 0)
                size = int(mbi.RegionSize)
                if size <= 0:
                    break
                prot = mbi.Protect & 0xFF
                if (mbi.State == 0x1000 and prot in readable
                        and size <= 80 * 1024 * 1024):
                    buf = ctypes.create_string_buffer(size)
                    got = ctypes.c_size_t(0)
                    if k.ReadProcessMemory(h, base, buf, size, ctypes.byref(got)) and got.value:
                        data = buf.raw[:got.value]
                        if b"token: " in data and b"zxsyy.ncu.edu.cn" in data:
                            for mt in header_re.finditer(data):
                                token = mt.group(1).decode("ascii", "ignore")
                                try:
                                    session_utils.parse_session_text(json.dumps({"token": token}))
                                except Exception:
                                    continue
                                # Conservative local estimate (observed server lifetime ~48h).
                                now_ms = int(time.time() * 1000)
                                exp_ms = now_ms + 24 * 3600 * 1000
                                found[token] = {
                                    "token": token, "exp": exp_ms / 1000.0,
                                    "expirationTime": exp_ms, "estimated": True,
                                }
                addr = base + size
        finally:
            k.CloseHandle(h)
    return list(found.values())


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=str(ROOT / "config.json"))
    ap.add_argument("--min-valid-seconds", type=int, default=60)
    args = ap.parse_args(argv)
    cfg = bot.read_config(args.config)
    base = Path(args.config).resolve().parent
    if bot.is_token_provider(cfg):
        try:
            cands = scan_zxsyy_sessions()
        except Exception as exc:  # noqa: BLE001
            print(f"[!] 扫描失败：{exc}", file=sys.stderr)
            return 2
        cands = [x for x in cands if x["exp"] > time.time() + args.min_valid_seconds]
        if not cands:
            print("[!] 没有在微信页面内存找到有效的新版登录态。"
                  "请先电脑版微信进入南昌大学图书馆→服务→座位预约并完成登录。", file=sys.stderr)
            return 3
        path = session_utils.resolve_session_path(base, cfg)
        last = ""
        for cand in sorted(cands, key=lambda x: x["exp"], reverse=True):
            try:
                me = bot.Client.from_config(cfg, session_utils.serialize_session(cand)).me()
                if bot.err_code(me) or not providers.extract_user(me):
                    last = bot.err_msg(me)
                    continue
            except Exception as exc:  # noqa: BLE001
                last = str(exc)
                continue
            session_utils.write_session(path, cand["token"], cand["expirationTime"])
            print("已取到当前微信新版登录态（未显示 token），写入：", path)
            print("到期：", time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(cand["exp"])),
                  "剩余秒：", int(cand["exp"] - time.time()))
            return 0
        print("[!] 找到候选登录态但均未通过官方接口校验：" + (last or "未知原因"), file=sys.stderr)
        return 3
    try:
        cands = scan()
    except Exception as exc:  # noqa: BLE001
        print(f"[!] 扫描失败：{exc}", file=sys.stderr)
        return 2
    cands = [c for c in cands if c["exp"] > time.time() + args.min_valid_seconds]
    if not cands:
        print("[!] 没有在微信 webview 内存找到有效授权 Cookie。"
              "请先电脑版微信进入南昌大学图书馆→服务→座位预约（必要时点重新登录）。",
              file=sys.stderr)
        return 3
    best = max(cands, key=lambda x: x["exp"])
    path = bot.resolve_cookie_path(base, cfg)
    old = path.read_text(encoding="utf-8-sig") if path.exists() else ""
    path.write_text(best["header"], encoding="utf-8")
    print("已取到当前微信登录 Cookie（未显示值），写入：", path)
    print("字段：", ", ".join(p.split("=", 1)[0] for p in best["header"].split(";") if "=" in p))
    print("JWT expireAt：", time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(best["exp"])),
          "剩余秒：", int(best["exp"] - time.time()))
    print("覆盖了旧 cookie.txt：", old.strip() != best["header"].strip())
    return 0


if __name__ == "__main__":
    sys.exit(main())
