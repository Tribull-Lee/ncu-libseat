#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""最小验证：给定有效登录态，读取场馆/座位图并打印可选座位。

Usage:
  python scripts/verify_ncu.py --list
  python scripts/verify_ncu.py --lib-id 123
  python scripts/verify_ncu.py --match 前湖

The real script is read-only: getCurrentUser -> list -> libLayout.  Exit code
0 means >=3 currently selectable type=1 seats were found; exit 4 means the
API worked but there are fewer than 3 free seats right now.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import bot  # noqa: E402
import providers  # noqa: E402
import session_utils  # noqa: E402


def parse_args(argv=None):
    ap = argparse.ArgumentParser(description="南昌大学 LibSeat 只读验证脚本")
    ap.add_argument("--config", default=str(ROOT / "config.json"), help="config.json 路径")
    ap.add_argument("--cookie", default=None, help="直接指定旧 Cookie 或新版登录态 JSON 文件")
    ap.add_argument("--lib-id", type=int, default=None, help="指定场馆 ID；覆盖关键词和 config.lib_id")
    ap.add_argument("--match", action="append", default=None,
                    help="名称/分组关键词（可多次）；未指定 lib_id 时默认看 config 关键词，否则找『前湖』")
    ap.add_argument("--group", action="append", default=None, help="只匹配 lib_group_id 对应的分组名")
    ap.add_argument("--list", action="store_true", help="只列场馆，不拉座位图")
    ap.add_argument("--scan-limit", type=int, default=12, help="最多检查几个匹配场馆（默认 12）")
    ap.add_argument("--seats", type=int, default=10, help="每个场馆最多打印几个可选座位")
    ap.add_argument("--show-empty", action="store_true", help="即使已够 3 个可选座位也继续扫描")
    return ap.parse_args(argv)


def build_client(cfg: dict, args):
    if args.cookie:
        p = Path(args.cookie).expanduser().resolve()
        text = p.read_text(encoding="utf-8-sig")
        if bot.is_token_provider(cfg):
            session_utils.parse_session_text(text)
        else:
            bundle = bot.cookie_utils.parse_cookie_text(text)
            if not bundle.records:
                raise ValueError(f"{p} 没有可解析的 Cookie")
    else:
        p, text, _bundle = bot.load_auth(Path(args.config).resolve().parent, cfg)
    return bot.Client.from_config(cfg, text), p


def main(argv=None):
    args = parse_args(argv)
    try:
        cfg_path = Path(args.config)
        if cfg_path.exists():
            cfg = bot.read_config(cfg_path)
        else:
            cfg = bot.normalise_config({})
            print(f"[!] 未找到 {cfg_path}，使用默认 NCU 配置；可先复制 config.example.json 为 config.json。")
        provider = providers.build_provider(cfg)
        if provider.key not in ("ncu", "ncu_zxsyy"):
            print(f"[!] 此脚本针对南大适配层，但当前 api.provider={provider.key!r}；请切换为 ncu_zxsyy。", file=sys.stderr)
            return 1
        client, cookie_path = build_client(cfg, args)
    except Exception as exc:  # noqa: BLE001
        print(f"[!] 配置/Cookie 读取失败：{exc}", file=sys.stderr)
        return 2

    me = client.me()
    cu = providers.extract_user(me)
    if bot.err_code(me) or not cu:
        print(f"[!] 登录校验失败：{bot.err_msg(me) or '未返回 currentUser'}", file=sys.stderr)
        print("    请确认已在本机微信打开新版座位预约并登录，然后更新登录态。", file=sys.stderr)
        return 2
    print(f"登录有效：{cu.get('user_student_name') or cu.get('user_nick')} @ {cu.get('user_sch') or '南昌大学'}")
    print(f"登录态文件：{cookie_path}")
    print(f"接口：{provider.api_url or provider.graphql_url}（transport={provider.transport}）")

    libs, raw = client.libs()
    if not libs:
        print(f"[!] 场馆列表为空：{bot.err_msg(raw) or '无 libs'}", file=sys.stderr)
        return 1
    print(f"\n可用场馆（共 {len(libs)} 个）：")
    for lib in libs:
        print(
            f"  lib_id={lib.get('lib_id'):<6} [group={lib.get('lib_group_id')}, type={lib.get('lib_type')}, "
            f"floor={lib.get('lib_floor') or '-'}] {lib.get('group_name') or '-'} | {lib.get('lib_name')}"
        )
    if args.list:
        return 0

    lib_id = args.lib_id if args.lib_id is not None else None
    use_match = bool(args.match or args.group)
    if lib_id is None and not use_match and cfg.get("lib_id"):
        lib_id = int(cfg["lib_id"])

    if lib_id is not None:
        matches = [x for x in libs if int(x.get("lib_id") or 0) == int(lib_id)]
        if not matches:
            print(f"\n[!] lib_id={lib_id} 不在场馆列表里，请用 --list 查看。", file=sys.stderr)
            return 3
    else:
        name_kw = args.match if args.match is not None else None
        group_kw = args.group if args.group is not None else None
        auto_exclude_other_campus = False
        if name_kw is None and group_kw is None:
            name_kw = list(cfg.get("venue_keywords") or [])
            group_kw = list(cfg.get("group_keywords") or [])
            if not name_kw and not group_kw:
                # Live 2026-12-25: list returns 11 venues, libGroups=[], all group ids 0.
                # Only the two Donghu rooms contain "东湖校区" in their names; the
                # remaining floors are the Qianhu central library.  Do not guess a
                # "前湖" keyword (it is absent from those names).
                auto_exclude_other_campus = True
        def matches_kw(x):
            text = f"{x.get('group_name') or ''} {x.get('campus_name') or ''} {x.get('lib_name') or ''}".lower()
            group = str(x.get("group_name") or "").lower()
            if auto_exclude_other_campus:
                return "东湖校区" not in text
            if name_kw and not any(str(k).lower() in text for k in name_kw):
                return False
            if group_kw and not any(str(k).lower() in group for k in group_kw):
                return False
            return True
        matches = [x for x in libs if matches_kw(x)]
        if not matches:
            print(f"\n[!] 未匹配到场馆（name={name_kw}, group={group_kw}）；用上面的列表配合 --lib-id 选择。", file=sys.stderr)
            return 3
        if auto_exclude_other_campus:
            print(f"\n接口没有返回分组名且未配置关键词：默认排除名称含「东湖校区」的场馆，"
                  f"余下 {len(matches)} 个按前湖馆舍处理；如非目标，请用 --lib-id 精确指定。")
        elif use_match is False or args.match is None and args.group is None:
            print(f"\n关键词匹配到 {len(matches)} 个场馆；如非目标，请用 --lib-id 精确指定。")

    print(f"\n将只读检查 {min(len(matches), max(1, args.scan_limit))} / {len(matches)} 个匹配场馆…")
    total_seen = 0
    free_collected = 0
    for lib in matches[:max(1, args.scan_limit)]:
        lib_id, lib_type = int(lib.get("lib_id")), int(lib.get("lib_type") or 0)
        lay, raw = client.layout(lib_id, lib_type)
        label = f"[{lib.get('group_name') or '-'}] {lib.get('lib_name')}（lib_id={lib_id}, type={lib_type}）"
        if lay is None:
            print(f"\n- {label}\n  座位图获取失败：{bot.err_msg(raw) or '无 lib_layout'}")
            continue
        seats = lay.get("seats") or []
        total_seen += len(seats)
        counts = bot.seat_counts(seats, client.provider)
        free = [s for s in seats if providers.is_free(client.provider, s)]
        free_collected += len(free)
        print(f"\n- {label}")
        print(f"  座位对象 {len(seats)} 个；type=1 状态统计 {counts}；现在可点选 {len(free)} 个")
        for s in free[:max(0, args.seats)]:
            print(f"    ✓ {s.get('name')}  key={s.get('key')}  x={s.get('x')} y={s.get('y')}")
        if not free:
            print("    （此刻没有自由可选座位：可能已满/未放号/闭馆；这不代表接口失败）")
        if free_collected >= 3 and not args.show_empty:
            break

    print("\n" + "=" * 60)
    if free_collected >= 3:
        print(f"验证通过：真实接口只读返回了 {free_collected}+ 个当前可选座位（打印范围内）。")
        print("提醒：这里的『可选』是接口当前快照；真正预约成功与否则以 reserveSeat 返回为准。")
        return 0
    if free_collected > 0:
        print(f"接口链路已验证，但当前扫描范围内只有 {free_collected} 个可选座位（<3）。")
        print("可增加 --scan-limit、换时段重试或用 --lib-id 查看目标场馆。")
        return 4
    print("接口链路已验证（登录、场馆、座位图都拿到了），但当前扫描范围内没有可选座位。")
    print("这通常意味着满座/未到放号时段/场馆关闭；不代表程序或 Cookie 无效。")
    return 4


if __name__ == "__main__":
    sys.exit(main())
