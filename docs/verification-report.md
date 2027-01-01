# 旧版 seat-lib 本地验证记录（2026-12-24，历史存档）

> **2027-01-01 更新：** 官方已切换到掌上南大新版，本文记录的 Cookie/GraphQL/prereserve 验证属于旧协议历史存档，不再代表当前线上系统。新版验证见 [verification-2027-01-01.md](verification-2027-01-01.md)。旧协议实现与相应回归测试仍保留在 `api.provider="ncu"` 兼容 profile 中。

> 除了标为“线上只读”的项目，都是对本地合成 mock 的验证；mock 的 `lib_id=101`、`A区-001…`、`测试同学` 均为合成数据，不代表南大真实场馆/账号/座位。

## 1. 自动测试

```powershell
cd E:\lib_script\ncu-libseat
py -I -m unittest discover -s tests
```

结果：**Ran 55 tests — OK**（2026-12-30 新增登录刷新容错、自动启动微信和手动保护回归测试后）。

覆盖：

* Cookie 原始 header / Netscape / `# expires_at` / JWT `expireAt` / JWT `exp` / 配置覆盖和到期安全窗口；
* NCU 状态语义、偏好顺序/去重/free 优先、`undefined` 座位名修复；
* 模拟占座后降级；干跑绝不调用写接口；验证码停；网络不确定不重试；
* 表单与无 charset JSON 到 mock 鉴权层；charset JSON 复现 EOF；HTTP 500 非 JSON 判为结果不确定；
* 启动真实本地 HTTP 服务（子进程）后的只读 API、干跑（立即和 4 秒后的定时倒计时）流程、真实模式 mock 预约→只读复核、取消封装、Cookie 将过期拒绝、Host/Origin/Content-Type/防路径穿越/不泄露 Cookie；
* 最小验证脚本与 CLI 干跑的 subprocess 烟测。

## 2. 南大线上只读/无凭证（未登录）

运行：

```powershell
py -I scripts\probe_public.py
```

最后成功输出（2026-12-24 14:50 左右）：

```text
boot status: 303
Redirect host: open.weixin.qq.com path: /connect/oauth2/authorize
=> WeChat OAuth (not CAS / not a school password login)
web entry: 200 1409 bytes
unauth getCurrentUser (form): ... "code": 40001 ...
unauth getCurrentUser (application/json): 200 ... "code": 40001 ...
unauth getCurrentUser (application/json;charset=UTF-8): 200 {"errors":[{"msg":"Syntax Error: Unexpected <EOF>","code":1}]}
```

另做过的无凭证 schema 校验（详见 [证据记录](evidence/2026-12-24-readonly-probe.md)）：`reserveSeat` 字段存在并返回 40001；`reserueSeat` 返回 `Cannot query field ... Did you mean "reserveSeat"...`。**没有带有效登录态，也没有任何可能落库的预约调用。**

## 3. 前端 headless Chrome 烟测（合成 mock）

用本机 Chrome headless + CDP 打开 `http://127.0.0.1:<测试端口>/`：

* 登录胶囊显示「已登录 · 测试同学」；座位图 8 个 type=1 座位 + 家具渲染；
* 图例为 `有人 | 暂离 | 监督 | 可选 | 本人已约 | 本次点选 | 入口`；状态类含 `seat free/mine/away/supervise/occupied`；
* 点击白色 `A区-001` → `已选 1 个` → 加入偏好后偏好列表出现指定座位 `A区-001` + 任意座位；
* 设置弹窗存在 `cookieExpiresInput`；控制台无 JS exception；
* 勾演练后点「立即尝试」：结果标题「演练完成（未提交）」、座位 `A区-002`、消息包含未提交；mock `reserveSeat` 调用数在前后均为 **0**；history 仍为空；
* 写入了 [演练完成后的界面截图](screenshot-dry-run.png)（1440×1415，合成数据）。

## 4. 构建后的 exe 烟测（合成 mock）

`build.ps1` 构建完成：`NCU-LibSeat.exe`，14,714,796 字节；根目录与 `dist\` 副本 SHA-256 相同：

```text
166765D9D3472779C1C136D1D8B418396479E993B702CC4940455108B5D0C34C
```

启动 `NCU-LibSeat.exe`（独立临时数据目录，指向本地 mock）后：

* HTTP API 正常启动（`Server: LibSeat/2.0 ...`），首页含 `dryRunToggle`；
* `/api/check` 绿（mock 用户）、`/api/libs` 返回 2 个合成场馆、`/api/seatmap` 状态为 `free:4, mine:1, away:1, supervise:1, occupied:1`；
* `/api/start`（`now:true, dry_run:true`）后结果 `A区-002`、`未提交`；
* mock `reserveSeat` 调用数 = **0**；通过 `/api/quit` 退出后无残留进程。

## 5. 2026-12-25 真实登录态验证（后续补齐）

用户登录电脑版微信并授权后已补齐：真实微信 OAuth、真实 Cookie（Authorization JWT 约 1 小时）、11 个真实场馆、真实座位图、`libRule/htmlRule`、真实干跑，以及授权的当天真实预约（lib_id=19、17 楼、26 号、10:24:40 提交成功，复核至 10:54；官方微信页面显示「待签到 … 请在10:54前到馆签到」）。完整脱敏证据：[live-verification-2026-12-25.md](live-verification-2026-12-25.md)。

仍未实测：失败/验证码/风控路径、真实推送、线上取消、明日预约的真实 17:00 提交（官方 `prereserve.save` 流程/排队/定时干跑已通过，首场待 2026-12-25 17:00）、其他日期/馆舍规则变化。**当天真实座位预约已于 2026-12-25 成功，不再只是 mock。**

## 6. 独立刷新微信登录（无 DSH 依赖，2026-12-25）

* 窗口路径：服务号「南昌大学图书馆」→ 底部「服务」→「座位预约」→「明日预约」→「登录已经失败，确认重新登录」→「确定」→ 微信 OAuth → 返回首页。
* 13:00 前后旧 Cookie 已过期，`scripts/auto_refresh_login.py` 仅用本机 UI Automation + Windows OCR 完成上述路径（DSH 未参与），从微信 webview 内存读到新 Cookie，JWT `expireAt` 从 **11:20:10 → 14:00:50**（约 1 小时；13:00 时自然覆盖不到 17:00，16:45 的定时重登会覆盖）。
* Windows 任务 `NCU-LibSeat-DailyTomorrow` 已改为每天 **16:45** 启动 `daily_task_wrapper.py`；原 DSH 16:45 定时任务已暂停。真实 17:00 提交仍待当天。
* 主程序内「更新登录」：`server.py` 新增 `POST /api/refresh_login`，界面右上角新增按钮；它会后台调用同一套 `auto_refresh_login.py`，成功后重新校验登录并刷新场馆。已用重建后的 exe 对真实环境做过一次接口烟测（Cookie 仍在有效期内时返回 code 200 / login ok）；独立的桌面快捷方式已移除。
* 2026-12-27 修复：微信进程内存里出现了两份同到期时间的 Cookie，其中一份含 12 个不可见的 NUL/控制字符，旧逻辑按 expireAt 最大选择时可能选中损坏候选，导致 `getCurrentUser` 返回 HTTP 400。现在扫描器只接受可打印 ASCII 的 Cookie，刷新模块会逐个候选调用官方登录接口验证后再写入，并已通过真实登录校验与 47 项测试。
* 2026-12-27 交互调整：座位图一次可选 1 个或多个白色座位，点「加入座位偏好」后本次选择作为一组（一个偏好项），组内按点选顺序；可继续添加多组，前端和后端均限制指定座位合计最多 30 个。48 项测试通过；已用真实页面确认一次点击会保留在本次待加入组内，多个待选座位均有组内序号。
* 2026-12-30 登录刷新加固：微信没启动时会自动查找并启动；「座位预约」识别增加屏幕 OCR 兜底，服务菜单后等待 30 秒，搜一搜改用 `Ctrl+F` 打开官方账号并继续走底部「服务」菜单；UIA 暂时异常会重试，失败时保存本地诊断截图。手动更新保护改为 16:40–16:46 固定预留、之后仅在自动任务进程确实仍运行时拦截；自动任务连续两次失败会推送并弹窗提醒。新增 7 项测试（共 55 项），并用真实微信从普通聊天页完整验证了 `Ctrl+F → 官方账号 → 服务 → 座位预约` 路径（退出码 0）。
