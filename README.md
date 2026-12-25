# LibSeat · 南大适配版

把 [NJX912/libseat](https://github.com/NJX912/libseat)（我去的图书馆 / traceint 抢座工具）的本地服务、定时调度、座位偏好、降级尝试和推送，适配到**南昌大学前湖校区图书馆**的 `seat-lib.ncu.edu.cn` 部署。Windows 优先，Linux/macOS 同样通过 **127.0.0.1 本地 HTTP + 浏览器**交互。

> **2026-12-24** 完成未登录协议探测与本地 mock 验证；**2026-12-25 10:20–10:25** 在用户本人电脑版微信登录并明确授权后，真实走通公众号入口和微信 OAuth，取得登录后的 `Authorization` JWT（实测 `expireAt` 约 1 小时），只读拿到 11 个场馆/真实座位图，真实干跑通过，并成功为本人当天预约 **17 楼材料机械能源学科文献中心 26 号（lib_id=19）**，复核保留至 10:54。完整脱敏记录：[live-verification-2026-12-25.md](docs/live-verification-2026-12-25.md)。请先读 [NCU_GUIDE.md](NCU_GUIDE.md)。

![演练完成后的本地页面（合成 mock 数据）](docs/screenshot-dry-run.png)

*截图是本机 mock 服务 + 合成座位图下的演练结果，不是南大线上真实座位/账号数据。*

## 结论：选 C（部分复用）

南大不是 CAS，入口是微信 OAuth（appid `wx06375076e1beb28b`），底层确实是 traceint 技术栈的**校内部署**；但不能直接跑上游：

* 业务 GraphQL 在 **`https://seat-lib.ncu.edu.cn/index.php/graphql/`**（同域）。
* 官方 PC 前端使用表单 POST；无 Cookie 探测中，表单和无 charset 的 `application/json` 都能到鉴权层（40001），但 `application/json;charset=UTF-8` 会报 `Syntax Error: Unexpected <EOF>`。适配层默认沿用官方表单格式。
* **关键硬差异：上游的 `reserueSeat` 在南大 GraphQL schema 不存在**（无凭证校验直接返回 `Cannot query field "reserueSeat"`，并提示 `reserveSeat`）；官方 PC 前端用拼写正确的 **`reserveSeat`**。
* 南大座位是否可选由 **`status` + `type` + `seat_status`** 决定；上游的「`seat_status=1` 可选」映射不适用。
* 上游「Cookie 内 Authorization JWT 约 2 小时」不能照搬：**南大实机 `Authorization` JWT 的 `expireAt` 约 1 小时**（本次 10:20→11:20）；适配层从 cookie/JWT/配置解析到期并提前拒绝，未知时明确提示并实时校验，不写死 TTL。

所以：**复用**本地 HTTP、对时、倒计时、预取、候选/降级、推送；**重写可配置的南大 API 适配层**，并保留 `traceint` profile 可切回。

完整证据、代码来源和未验证边界：[COMPATIBILITY.md](COMPATIBILITY.md)；只读复现脚本：[scripts/probe_public.py](scripts/probe_public.py)。

## 每天 17:00 自动抢次日座位（当前主用法）

根据你 2026-12-25 的追加要求，已新增**独立于当天 `reserveSeat`** 的官方明日预约链路：

* `scripts/daily_tomorrow.py`：等到本地 17:00:00 → 读取 `prereserve.libLayout` → 按 `seat_preferences` 调 **`prereserve.save`** → 遇到 **40006** 按官方协议连接 `wss://seat-lib.ncu.edu.cn/ws?ns=prereserve/queue` 排队，成功后在 2 分钟窗口内**重发同一座位** → 成功后只读 `query prereserve` 复核。遇 `1000`（验证码）/`40001`（登录失效）/网络结果不确定立即停，不重放、不换座。
* `bot.py --tomorrow [--now|--at 17:00:00] [--dry-run]` 是同一实现的 CLI；**真实只读干跑已通过**（用了真实明日的 232 个座位图，未发 `save`）。
* **桌面程序**：桌面快捷方式「南大图书馆抢座」→ `NCU-LibSeat.exe`。启动后默认就是「次日预约 · 17:00」模式：在座位图上依次点最多 **10 个白色空位**（蓝底数字是点击优先级），点「加入座位偏好」把它们设为最高优先级并自动写入 `config.json`。从 2026-12-25 起，定时任务和页面「开始等待 17:00」都会严格按 `1→2→…→10` 逐个尝试 `prereserve.save`；失败才试下一个，成功后只读复核。界面仍保留「当天实时」模式供开馆后使用。
* **已去掉 DSH 依赖**：Windows 任务计划程序 `NCU-LibSeat-DailyTomorrow` 每天 **16:45** 直接运行 `scripts/daily_task_wrapper.py`；它先用 `scripts/auto_refresh_login.py`（UI Automation + Windows 本地 OCR）自动走微信「服务号 → 服务 → 座位预约 → 登录已失效 → 确定」刷新 OAuth Cookie，再用 `scripts/daily_tomorrow.py` 等到 17:00 提交。DSH 的旧定时任务已停用，DSH 可关闭；原来 16:58 的兜底任务已改到 16:45 由同一个包装脚本执行。
* Cookie 的 Authorization JWT 约 1 小时就过期，16:45 的自动刷新流程就是为它设计的。**前提是电脑开机、不睡眠、Windows 桌面未锁屏、电脑版微信保持登录且 OAuth 不需手机二次确认**；若出现手机确认、扫码或验证码，脚本会停止并在日志中说明，不能绕过。
* 独立刷新已实测（2026-12-25 13:00，DSH 不参与）：旧 Cookie 过期后，`auto_refresh_login.py` 自动走 服务号→服务→座位预约 → 点「明日预约」→ 点登录失败的「确定」→ 微信 OAuth → 从 webview 内存读到新 JWT（11:20 过期 → 14:00:50 过期）。13:00 时新 JWT 覆盖不到 17:00 属预期；16:45 重登会得到覆盖 17:00 的新 JWT。
* **主程序内「更新登录」按钮**：主界面右上角登录状态旁新增该按钮（接口 `/api/refresh_login`）。点击确认后，程序会在后台调用同一套 `scripts/auto_refresh_login.py` 自动走微信 OAuth 并刷新 `cookie.txt`，完成后重新校验登录、刷新场馆列表。约 20–40 秒，期间别动鼠标键盘。新 Cookie 只保约 1 小时；16:40–17:05 会拒绝手动更新，避免与 16:45 的自动任务冲突。

**下一次自动轮次：今天（2026-12-25）16:45 启动、17:00 提交。** 详细流程、前提、日志和失败处理见 [docs/DAILY_AUTOMATION.md](docs/DAILY_AUTOMATION.md)。

## 你会得到什么

| 模块 | 状态 |
|---|---|
| 只读入口/协议探测：boot OAuth 303、GraphQL 端点、表单/JSON 传输边界、schema mutation 名、官方 bundle 分析 | 已线上未登录探测；**2026-12-25 已真实微信 OAuth 登录复核** |
| 本机 HTTP 服务、`127.0.0.1` 绑定、Host/Origin/Content-Type 防护、防路径穿越、无 Cookie 泄露 | 已实现，本地集成测试通过 |
| Cookie 解析（原始 header / Netscape / `# expires_at` / JWT `expireAt`/`exp` / 手动到期）；提前拒绝将过期 Cookie | 已实现并单测 |
| 场馆/楼层/座位图（`lib_rt`、`list`）；南大状态映射与座位图点选 | 已实现；**真实接口返回 11 个场馆**（`libGroups=[]`，各楼层映射见 live 记录） |
| 定时 + HTTP Date 对时 + 提前预取候选 + 偏好顺序 + 降级尝试 | 已实现；带定时等待的端到端测试通过 |
| **干跑**：UI 勾选「演练（不提交）」或 CLI `--dry-run`；完整流程但不调用预约 mutation | mock 与**真实座位图**都通过；真实干跑未提交 |
| 真预约 `reserveSeat` + 成功后只读 `query reserve` 复核 | **线上实机成功**：lib_id=19、座位 26、`reserveSeat:true`、`status=2`、`exp_date_str=10:54` |
| 验证码 `code=1000` 立即停止；网络写请求结果不确定立即停、不重放/不换座 | 已实现并测试 |
| PushPlus / 企业微信通知 | 复用上游；未用真实令牌发过消息 |
| 取消预约封装 `reserveCancle($sToken)`（CLI 需 `--cancel --yes`，UI 未放按钮） | 已实现；线上未发真实取消 |
| `scripts/verify_ncu.py`：给有效 Cookie 只读列出场馆/座位图并打印至少 3 个当前可选座位 | 本地 mock 与**真实登录态**均通过（真实 lib19 当时 139 个可选） |
| 官方**明日预约** `prereserve.save` + 40006 WebSocket 排队 + 17:00 定时 | 已实现、mock 和**真实明日座位图只读干跑**通过；**真实 17:00 首场提交待今天触发** |
| 每天 16:45 Windows 任务全自动（无 DSH 依赖） | `NCU-LibSeat-DailyTomorrow` 独立完成 OCR+UI Automation 刷新微信 Cookie，再等 17:00；需电脑开机不锁屏、微信登录 |

## 快速开始（Windows）

需要 Python 3.10+（开发环境 3.13）。`py -I` 是隔离模式，代码已处理脚本路径导入。

```powershell
cd E:\lib_script\ncu-libseat
py -I -m pip install -r requirements.txt
copy config.example.json config.json        # 首次可省略，启动会自动生成默认配置
```

1. 按 [NCU_GUIDE.md](NCU_GUIDE.md) 的 Fiddler 步骤抓取自己微信会话的整段 Cookie，写入同目录 `cookie.txt`（可只一行，带不带 `Cookie:` 前缀均可）。
2. 只读验证并枚举真实场馆：

   ```powershell
   py -I scripts\verify_ncu.py --list
   py -I scripts\verify_ncu.py --lib-id <真实ID>
   ```

3. 启动本地页面：可直接双击已构建的 **`NCU-LibSeat.exe`**，或双击 `start.bat`（会优先使用 exe）；也可源码启动：

   ```powershell
   py -I server.py
   ```

   也可直接双击桌面快捷方式「南大图书馆抢座」。浏览器自动打开 `http://127.0.0.1:8765/`；端口占用则 8766… 顺延。服务**只绑定 127.0.0.1**。
4. 页面顶部绿色「已登录」→ 预约模式默认「次日预约 · 17:00」→ 刷新场馆选到前湖的场馆 → 在明日座位图上按顺序点最多 **10 个白色空位**（蓝底序号=优先级）→「加入座位偏好」→ 可先勾「演练（不提交）」试流程。**取消勾选后正式走 17:00 等待由定时任务/「开始等待 17:00」执行**。如果只想当天开馆后抢，可切「当天实时」模式。

> 真实 `lib_id`、`lib_type`、楼层名称由 `--list`/页面枚举；2026-12-25 实测 `libGroups=[]`，11 个场馆的确切编号见 [live 记录](docs/live-verification-2026-12-25.md#3-真实场馆列表1023-只读快照) 与 [NCU_GUIDE.md 第 3 节](NCU_GUIDE.md#3-前湖校区场馆如何映射真实-id-必须现场枚举)。`group_keywords` 在本次真实数据中无分组名可匹配，请用 `venue_keywords`/`lib_id`。

## 项目结构

```text
ncu-libseat/
├─ server.py                   本地 HTTP 服务、API、工作线程（只绑定 127.0.0.1）
├─ bot.py                      GraphQL Client、Cookie/定时/候选/降级/复核/干跑/CLI
├─ providers.py                ★ 南大 / traceint 双协议 profile：可配置 endpoint、查询文档、预约字段、状态语义
├─ cookie_utils.py             ★ Cookie 解析与到期窗口判定（不假设固定 2 小时）
├─ capture_addon.py            mitmproxy 抓包插件：只记录目标 GraphQL 的 Cookie
├─ config.example.json         完整配置样例（api 块 + 调度 + 偏好 + 推送）
├─ NCU-LibSeat.exe             已构建的单文件 Windows 程序（dist\ 下也有一份，同一 SHA-256）
├─ start.bat                  双击启动：优先 NCU-LibSeat.exe，否则 py -I server.py
├─ build_exe.bat / build.ps1   PyInstaller 重新打包（产物 dist\NCU-LibSeat.exe）
├─ web/                        本地前端（index.html / app.js / style.css）
├─ scripts/
│  ├─ verify_ncu.py            ★ 有效 Cookie 的最小只读验证：场馆/座位图/≥3 可选座位
│  ├─ daily_tomorrow.py        ★ 每天 17:00 官方 prereserve.save 自动次日预约（含 40006 排队）
│  ├─ daily_task_wrapper.py    ★ Windows 16:45 入口：刷新微信登录/Cookie，再启动 daily_tomorrow
│  ├─ auto_refresh_login.py    ★ 独立 UI 自动化：服务号→服务→座位预约→重新登录→取新 Cookie
│  ├─ refresh_cookie_from_wechat.py  本机微信 webview 当前 Cookie 内存读取辅助（不显示值）
│  └─ probe_public.py          无需 Cookie 的只读协议复现
├─ tests/
│  ├─ mock_server.py           合成本地 NCU 形状 GraphQL 服务端（不是线上数据）
│  ├─ fixtures/ncu_layout.json 合成座位图：4 白/1 已选/1 暂离/1 监督/1 有人 + 各类家具
│  └─ test_core.py / test_mock_integration.py / test_server.py / test_scripts.py
├─ docs/
│  ├─ evidence/2026-12-24-readonly-probe.md
│  ├─ live-verification-2026-12-25.md
│  ├─ DAILY_AUTOMATION.md      每天 17:00 的运行手册/前提/排障
│  ├─ verification-report.md
│  └─ upstream/                上游说明/API/PLAN/截图归档，便于对比
├─ COMPATIBILITY.md            阶段 1：源码分析、南大取证、A/B/C 结论与证据边界
├─ NCU_GUIDE.md                ★ 南大专属使用说明（Cookie、场馆、规则、红线）
└─ README.md                   本文件
```

带 ★ 的是本次新增/重写的核心适配；`web` 页面在保留交互的基础上改了状态图例、场馆分组显示、演练开关、Cookie 到期提示和接口规则展示。

## 新配置项说明

完整可运行样例：[config.example.json](config.example.json)。JSON 不支持注释；以下是重点（逐项表格在 [NCU_GUIDE.md](NCU_GUIDE.md#6-配置项逐项说明)）。

### `api`：域名/路径/传输格式全部集中可配

```json
{
  "api": {
    "provider": "ncu",
    "base_url": "https://seat-lib.ncu.edu.cn",
    "graphql_path": "/index.php/graphql/",
    "login_path": "/index.php/index/boot.html",
    "web_path": "/web/",
    "transport": "form",
    "use_system_proxy": false,
    "verify_tls": true
  }
}
```

* `provider`: `ncu` 或 `traceint`。`traceint` 仅用于兼容旧的公共云端部署（`json` 传输 + `reserueSeat` + 旧状态映射），请勿对南大用。
* `base_url`、`graphql_path`、`login_path`、`web_path`: 全部由 `providers.build_provider` 读取，`bot.py/server.py` 里没有写死学校 URL。`base_url` 对非本机地址强制 HTTPS。`api.headers` 可选附加头。
* `transport`: 默认 **`"form"`**（表单字段 `operationName/query/variables`，`variables` 为 JSON 字符串），与南大官方 `uni.request` 一致；`"json"`（requests 的 `json=`，无 charset）探测也能到鉴权层，但不要手加 `;charset=UTF-8`，否则南大会返回 EOF 语法错误；保留 `json` 主要给旧 traceint。
* `use_system_proxy`: 默认 `false` 直连；本次探测发现 Windows 系统代理会让 Python requests 对南大 TLS 握手失败，直连正常。确实需要代理时才设 `true`。
* `verify_tls`: 默认 `true`。不要在真实使用中随意关证书校验（本地 HTTP mock 测试不涉及）。

### 场馆映射与筛选

* `lib_id` + `lib_type`: 预约时实际提交的一对值，由 UI 或 `verify_ncu.py --list` 得到。
* `lib_group_id`: 回显/确认分组用，**不传给预约 mutation**。
* `group_keywords` / `venue_keywords`: 仅在 `lib_id=0` 时给 CLI 自动选场馆用；两者是 AND，必须唯一命中才自动选，否则提醒你填 `lib_id`。**实机 `libGroups=[]`、所有 `lib_group_id=0`，没有分组名可匹配**；请优先填 `lib_id`，或用 `venue_keywords` 匹配场馆名中的学科词。

### 调度、Cookie、干跑、推送

| 新配置 | 默认 | 作用 |
|---|---|---|
| `booking_mode` | `tomorrow` | 桌面页面默认预约模式：`tomorrow`（17:00 官方明日预约）/`today`（当天实时） |
| `trigger_time` | `07:45:00` | 抢座本地时间；来自 2026-12-25 真实 `libRule`：开馆 08:00 + `advance_booking="15分钟"`（即 07:45 可约）。学期/馆舍可能调整，以 live `libRule` 为准 |
| `tomorrow_trigger_time` | `17:00:00` | 官方明日预约窗口（live `htmlRule`: 当日 17:00–23:59）的准时触发时间；`--tomorrow`/`daily_tomorrow.py` 使用 |
| `tomorrow_advance_ms` | `0` | 明日预约提前毫秒；默认准点 17:00:00 发请求，避免提前被拒浪费候选 |
| `prereserve_queue_timeout_seconds` | `300` | 明日预约返回 40006 时等待官方 WebSocket 排队超时 |
| `advance_ms` | `120` | 提前多少毫秒触发预约；若服务器提前拒绝可设 0 |
| `prefetch_seconds` | `90` | 提前多少秒拉座位图并生成候选 |
| `max_attempts` | `10` | 候选人最多尝试几个（1–30）；默认 10 足够按序尝试全部 10 个优先座位；在界面选 N 个也会至少把上限调到 N |
| `attempt_delay_ms` | `[80,150]` | 被普通拒绝后到下一个候选的随机毫秒间隔 |
| `seat_preferences` | `[{"mode":"any"}]` | 有序偏好：`names`（用户点选的 1–10 个座位，严格按顺序）/ `regex` / `any`（无关顺序时才把当前空位排前） |
| `dry_run_fail_first` | `1` | 演练把前几个候选模拟为占用；1 即先模拟失败再降级成功 |
| `cookie_file` | `cookie.txt` | 数据目录内相对路径；拒绝 `../`/绝对路径 |
| `cookie_expires_at` | `""` | 可选手动到期（ISO/Unix 秒），页面设置可写 |
| `cookie_expiry_margin_seconds` | `300` | 到期安全余量；已知到期早于目标+余量就拒绝启动 |
| `require_known_cookie_expiry` | `false` | 严格模式：到期读不出就拒绝启动；可改 true |
| `request_timeout_seconds` | `20` | 单次 HTTP 超时 |
| `pushplus_token` / `wecom_webhook` | `""` | 推送通道；真实失败会记日志，不影响任务结果 |

原上游配置字段（`lib_id/lib_type/advance_ms/prefetch_seconds/max_attempts/seat_preferences/pushplus_token/wecom_webhook/cookie_file`）继续保留；`config.json`、`cookie.txt`、`history.json` 默认读写程序/脚本同目录，打包后读写 exe 所在目录。

## Cookie：目标域名与筛选条件

* 抓包目标域名：**`seat-lib.ncu.edu.cn`**（不是 `wechat.v2.traceint.com`，也不是 `web.traceint.com`）。
* 筛选：只留 **`POST https://seat-lib.ncu.edu.cn/index.php/graphql/`**，选 `operationName=list` 或 `libLayout` 的请求 → Request Headers → 复制**整段 `Cookie:`**。
* 不要只按 `Authorization=` 搜：实机登录后目标请求的 Cookie 含 `Hm_lvt…`、`Hm_lpvt…`、`HMACCOUNT` 和 `Authorization`（JWT），全部保留；仅登录前的匿名会话才只看到 `wechatSESS_ID` / `v`。
* 到期：**实测 `Authorization.expireAt` 约 1 小时**（本次 10:20 登录 → 11:20:10 到期），不是上游的 2 小时。程序从 JWT 读出；也可从 DevTools 看 Expires 后填到「设置」或 `# expires_at=...`。详见 [NCU_GUIDE 第 2 节](NCU_GUIDE.md#2-抓取并填写-cookie只抓自己的)。

## 干跑（dry-run）与验证

### 页面 / CLI 干跑

* 页面：勾「**演练（不提交）**」，再点「开始等待」（走真实倒计时/预取/候选/降级）或「立即尝试」（跳过等待）。
* CLI：

  ```powershell
  py -I bot.py --dry-run --now
  py -I bot.py --dry-run --at 07:45:00
  ```

干跑绝不调用 `reserveSeat`/`reserveCancle`，不发推送、不写历史；仍完整检查登录（带 Cookie 时实时 check）、拉座位图、生成候选、按 `dry_run_fail_first` 模拟失败并按配置间隔降级。结束后页面标题是「演练完成（未提交）」，不是「抢座成功」。

### 最小验证脚本

```powershell
py -I scripts\verify_ncu.py --list
py -I scripts\verify_ncu.py --lib-id <真实ID>
# 未指定 lib_id/关键词时，默认排除名称含「东湖校区」的场馆（实机无分组字段）
py -I scripts\verify_ncu.py --scan-limit 3
```

它只做 `getCurrentUser → list → libLayout`，打印 `登录有效`、场馆/楼层列表、每个座位的状态统计和最多 10 个白色可选座位；退出码 0 表示当前打印范围内至少找到 3 个可选。少于 3 个（满座/未放号）并不代表接口失败，见脚本提示。本地 mock 测试已验证；2026-12-25 则用真实登录态实际验证通过（lib_id=19 当时打印 139 个可选且未写）。

### 自动测试

```powershell
py -I -m unittest discover -s tests -v
```

测试覆盖（共 **46 项**）：Cookie 原始/Netscape/JWT/元数据与到期门槛；南大状态语义；用户点选 10 个座位的严格优先级/去重，`any` 兜底内部当前空位优先；干跑零写入并模拟降级；验证码立即停；网络超时不确定不重试；表单/无 charset JSON 的模拟服务及 charset EOF 复现；本地 HTTP 的定时倒计时→预取→演练流程；真实模式 `reserveSeat`（仅 mock）→只读复核；取消封装；Host/Origin/Content-Type/防路径穿越；验证脚本/CLI 干跑/无秘密泄露。
2026-12-25 追加覆盖：明日预约 `prereserve.save` 响应分类、40006→官方 WebSocket 排队→同座重试一条链路、明日预约拒绝降级、`--tomorrow --dry-run`、真实只读明日座位图和 `daily_tomorrow.py` 干跑；桌面默认次日模式的 `/api/libs` `/api/seatmap` `/api/start` 演练与真实 mock 流程。

本次实际执行输出、headless Chrome UI 烟测和 exe 烟测记录见 [docs/verification-report.md](docs/verification-report.md)。
真实登录、真实规则、真实预约及官方页面复核见 [docs/live-verification-2026-12-25.md](docs/live-verification-2026-12-25.md)。

## 启动与打包

* **源码**：`py -I server.py` 或 `start.bat`。默认 `127.0.0.1:8765`，端口自动顺延；环境变量 `LIBSEAT_PORT` 可固定起始端口，`LIBSEAT_NO_BROWSER=1` 不自动开浏览器，`LIBSEAT_DATA_DIR=...` 单独指定数据目录。
* **exe**：当前目录及 `dist\` 已提供 `NCU-LibSeat.exe`（14,714,796 字节，SHA-256 `166765D9D3472779C1C136D1D8B418396479E993B702CC4940455108B5D0C34C`，Windows x64，未代码签名）；桌面快捷方式「南大图书馆抢座.lnk」指向它。双击即可，`start.bat` 也会优先选择它。已用合成 mock 对 exe 做过完整干跑烟测（`reserveSeat` 调用数为 0，默认走明日预约 `prereserve` 演练）。自行重新打包：

  ```powershell
  py -I -m pip install -r requirements.txt
  py -I -m PyInstaller --noconfirm --clean --onefile --noconsole `
    --name NCU-LibSeat --icon libseat.ico --add-data "web;web" server.py
  ```

  产物 `dist\NCU-LibSeat.exe`，可连同 `config.json`/`cookie.txt`/`history.json` 放到任意目录（始终读写 exe 同目录）。`build_exe.bat` 封装同样步骤。exe 未做代码签名，Windows SmartScreen 可能提示未知发布者。
* **Linux/macOS**：安装 `requests`，`python -I server.py`；界面不变。`keep_awake` 的 Windows API 调用是可选/静默忽略。

## 安全边界

* HTTP **只绑定 `127.0.0.1`**；拒绝非 loopback Host、跨源 Origin、非 `application/json` 的 POST；静态资源只能读 `web/` 内；API 不回传 Cookie 值；日志对 token/cookie 等键脱敏。
* `cookie_file` 只能是数据目录内的相对路径（防 `../` 读取任意文件）。
* 预约写请求没有自动重试/回放：超时、连接重置或非 JSON 响应时提示「预约结果未知，请人工核对」，不会继续抢下一个座位。普通业务拒绝（说明没成功）才按偏好降级；验证码 `1000` 和登录失效 `40001` 立即停止。
* 所有“预约/取消”写操作的真实执行都只在 `dry_run=false` 且你自己点「开始/立即尝试」或 CLI `--now/--at/--cancel --yes` 时发生；测试只用本地合成 mock。

## 上游与来源

* 上游：NJX912/libseat，commit `1b61cebba1656d590b004596a21013cc170e2c7e`（下载的 main 归档目录 `1b61ceb`）；原文档归档在 [docs/upstream/](docs/upstream/)。保留其设计、中文 UI 与交互；新增南大适配层和测试。
* 南大官方入口：`seat-lib.ncu.edu.cn`；公开规则来源与引用见 [COMPATIBILITY.md 第 5 节](COMPATIBILITY.md#5-放号与签到规则公开来源和接口是两回事) 与 [NCU_GUIDE.md](NCU_GUIDE.md)。

**最终提醒**：不要把 mock 的 `lib_id=101`/`A区-001` 当成南大真实数据；真实编号/规则见 [live 记录](docs/live-verification-2026-12-25.md)，并在每次使用前用 `verify_ncu.py --list` 和 `/api/rules` 复核。`cookie.txt` 是本机敏感凭据且很快过期（本次 JWT 仅到 11:20:10），不要随项目对外分享；`config.json` 和 `history.json` 也属本机数据。
