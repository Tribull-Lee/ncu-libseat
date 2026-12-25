#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Reproduce the public, unauthenticated protocol observations for NCU.

Read-only and unauthenticated: follows no OAuth callback, logs in to nothing,
and only sends one harmless getCurrentUser query (which should return 40001).
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import bot  # noqa: E402
import providers  # noqa: E402


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="https://seat-lib.ncu.edu.cn")
    ap.add_argument("--login-path", default="/index.php/index/boot.html")
    args = ap.parse_args(argv)
    cfg = bot.normalise_config({"api": {
        "provider": "ncu", "base_url": args.base_url, "login_path": args.login_path,
        "transport": "form", "use_system_proxy": False,
    }})
    provider = providers.build_provider(cfg)
    c = bot.Client.from_config(cfg, "")
    print("Target:", provider.base_url)
    try:
        r = c.session.get(provider.login_url, allow_redirects=False, timeout=20)
        print("boot status:", r.status_code)
        loc = r.headers.get("Location", "")
        print("Location:", loc[:500] + ("…" if len(loc) > 500 else ""))
        parsed = urlparse(loc)
        print("Redirect host:", parsed.hostname, "path:", parsed.path)
        if parsed.hostname == "open.weixin.qq.com":
            print("=> WeChat OAuth (not CAS / not a school password login)")
        r2 = c.session.get(provider.base_url + "/web/", timeout=20)
        print("web entry:", r2.status_code, len(r2.content), "bytes")
        me = c.me()
        print("unauth getCurrentUser (form):", json.dumps(me, ensure_ascii=False)[:400])
        # Same harmless query but JSON body without a charset parameter.
        r3 = c.session.post(provider.graphql_url, json={
            "operationName": "getCurrentUser",
            "query": provider.operations["me"].document,
            "variables": {},
        }, timeout=20)
        print("unauth getCurrentUser (application/json):", r3.status_code, r3.text[:300])
        # Reproduce the Content-Type quirk: adding charset yields EOF on 2026-12-24.
        r4 = c.session.post(provider.graphql_url,
                            data=json.dumps({
                                "operationName": "getCurrentUser",
                                "query": provider.operations["me"].document,
                                "variables": {},
                            }, ensure_ascii=False),
                            headers={"Content-Type": "application/json;charset=UTF-8"}, timeout=20)
        print("unauth getCurrentUser (application/json;charset=UTF-8):", r4.status_code, r4.text[:300])
    except Exception as exc:  # noqa: BLE001
        print("Probe failed (network/TLS):", type(exc).__name__, str(exc)[:300])
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
