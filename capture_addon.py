# -*- coding: utf-8 -*-
"""mitmdump 抓包插件：只记录目标座位系统 GraphQL 请求的 Cookie。

用法（微信/Python 需能走该代理；HTTPS 需先让 mitmproxy 证书受信任）：
    mitmdump -s capture_addon.py --listen-port 8080
    set LIBSEAT_CAPTURE_HOST=seat-lib.ncu.edu.cn   # 可选，默认就是南大入口

只匹配 `POST <target>/index.php/graphql/`，不会记录 OAuth 登录回调或其他域名。
抓完后从 capture.log 复制 `Cookie:` 那一整行到 cookie.txt；文件含本人凭据，
请按敏感文件处理、用完删除。仅复用你自己的登录态，不模拟登录或绕过验证。
"""
import os
import time
from pathlib import Path

from mitmproxy import http

HERE = Path(__file__).resolve().parent
LOG = HERE / "capture.log"
TARGET_HOST = os.environ.get("LIBSEAT_CAPTURE_HOST", "seat-lib.ncu.edu.cn").strip().lower()
TARGET_PATH = os.environ.get("LIBSEAT_CAPTURE_PATH", "/index.php/graphql/").strip()


def _matches(flow: http.HTTPFlow) -> bool:
    host = (flow.request.pretty_host or "").lower()
    return (
        flow.request.method.upper() == "POST"
        and (host == TARGET_HOST or host.endswith("." + TARGET_HOST))
        and flow.request.path.split("?", 1)[0] == TARGET_PATH
    )


def request(flow: http.HTTPFlow) -> None:
    if not _matches(flow):
        return
    cookie = flow.request.headers.get("cookie") or flow.request.headers.get("Cookie") or ""
    try:
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(f"\n=== {time.strftime('%Y-%m-%d %H:%M:%S')} ===\n")
            f.write(f"POST {flow.request.pretty_url}\n")
            if cookie:
                # Keep the whole header; NCU's observed pre-login cookie names
                # are wechatSESS_ID and v, and other names may appear later.
                f.write(f"Cookie: {cookie}\n")
            else:
                f.write("Cookie: [本请求未携带 Cookie]\n")
    except Exception:
        pass


def response(flow: http.HTTPFlow) -> None:
    # Deliberately do not persist GraphQL response bodies: they may contain
    # reservation tokens or personal data. Only append the status code.
    if not _matches(flow):
        return
    try:
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(f"-> status {flow.response.status_code}\n")
    except Exception:
        pass
