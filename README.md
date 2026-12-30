# 南昌大学图书馆抢座系统

南昌大学图书馆抢座系统（NCU LibSeat）是一个面向**南昌大学图书馆本地座位预约系统**（`seat-lib.ncu.edu.cn`）的 Windows 桌面工具。通过本机网页界面选择场馆和最多 30 个优先座位，在官方预约窗口按优先级自动尝试；支持每天 **17:00 的次日预约**、当天实时预约、自动刷新微信登录态和演练模式。

> 仅用于本人账号的正常预约，请遵守图书馆规则。本项目不识别验证码、不绕过风控、不代抢。

**下载：** [Windows 发行版（Releases）](https://github.com/Tribull-Lee/ncu-libseat/releases/latest)

![登录后的真实主界面（账号姓名与日志已打码）](docs/screenshot-live.png)

*真实账号登录后的主界面（姓名、学号与日志中的身份信息已打码）：顶部显示「已连接」「已登录」和「更新登录」；预约模式为「次日预约 · 17:00」；当前选中的 7 楼场馆显示 240 个可选座位，候选样例为 237、240、238。*

从截图可以看到界面几个区域：

- **顶部状态栏**：连接状态、登录状态、一键「更新登录」按钮和设置入口。
- **左侧抢座区**：倒计时与「开始等待 17:00」「立即明日尝试」；「抢座设置」中切换预约模式、场馆、触发时间和最多尝试数，并显示候选座位样例与座位图。
- **座位图**：按颜色标出可选、已约、暂离等状态；一次可点选 1 个或多个白色座位，点「加入座位偏好」后本次选择成为一组（一项）；可继续添加下一组，合计最多 30 个座位，组内按点选顺序尝试。
- **右侧状态区**：运行阶段、最近记录和日志；默认登录后页面会显示「准备就绪」。

## 实测预约成功案例

**2026-12-25 17:00**，采用本人账号在真实微信登录态下完成了一次官方「明日预约」：

- 目标场馆：7 楼「社会学统计学管理学新闻学文化教育军事图情学科文献中心」（`lib_id=9`）
- 优先座位：`237 → 240 → 238 → 239 → 233 → 234 → 236 → 235 → 197 → 198`
- 结果：**第 1 个候选「237」成功**；预约日期为 **2026-12-26**。

实际接口流程：

1. 17:00 发起 `prereserve.save`，返回 `40006`「请先排队再选座」。
2. 自动进入官方 WebSocket 队列，显示前方排队 1 人，约 1 秒后排队成功。
3. 立即重发同一座位 `237`（`seat_key=42,30`），返回 `save: true`。
4. 只读 `query prereserve` 复核：`day=20261226`、`id=335788`、`lib_id=9`、`seat_name=237`、`seat_key=42,30`、`is_used=0`。

这说明该程序在真实 17:00 窗口下成功完成了「40006 排队 → 同座重试 → 预约成功 → 只读复核」的完整链路。

## 主要功能

### 明日预约（默认模式）

- 每天 **17:00** 按官方「明日预约」流程提交次日座位，使用独立接口 `prereserve.save`，不混用当天的 `reserveSeat`。
- 每次在次日座位图上点选 1 个或多个白色座位并点击「加入座位偏好」，本次选择成为一**组**；可继续添加多组，所有指定座位合计最多 **30 个**。程序先按组（列表项）顺序，再按组内点选顺序依次尝试，前一个失败才试下一个；仍可由「任意座位」兜底。
- 提前读取明日座位图并对时，17:00 准点提交。
- 遇到官方 `40006` 时进入 WebSocket 排队，放行后重试同一座位。
- 成功后调用只读接口复核；验证码、登录失效或网络结果不确定会立即停止，不盲目重试或换座。

### 当天实时预约

- 在开馆前的可预约时段使用 `reserveSeat` 预约当天座位；页面可切换「当天实时」模式。
- 支持定时等待、HTTP Date 对时、提前预取座位图、偏好顺序与失败降级。

### 微信登录态自动刷新

- `Authorization` JWT 约 1 小时过期，Windows 任务计划程序每天 **16:45** 自动运行登录刷新：通过 UI Automation 和本地 OCR 操作已登录的电脑版微信，走「服务号 → 服务 → 座位预约 → 重新登录」的官方 OAuth 流程，再更新 `cookie.txt`。
- 如果电脑版微信没有启动，会自动定位并启动它；查找入口时同时使用 UI Automation 和屏幕 OCR 兜底，点击「服务」后最多等待 30 秒。失败时会在 `logs/` 保存本地诊断截图（不上传），并由定时任务弹窗和推送提醒。
- 每天 16:40–16:46 预留给 16:45 自动任务；之后只有自动刷新/预约进程确实仍在运行时才拦截手动更新。自动任务失败退出后，界面可立即手动「更新登录」补救，不必等到 17:05。
- 刷新完成后启动预约脚本，等待 **17:00** 提交。
- 主界面右上角提供 **「更新登录」** 按钮（接口 `/api/refresh_login`）：点击后同样调用官方 OAuth 刷新流程，并重新校验登录状态、刷新场馆列表。
- 无需额外常驻程序；Cookie 仍有效时会跳过 OAuth，仅刷新登录状态。

### 界面与安全

- 本地 Web 界面仅监听 `127.0.0.1`，默认地址 `http://127.0.0.1:8765/`，端口被占用会自动顺延。
- 座位图支持一次点选多个座位、按组加入偏好、调整/删除组顺序、演练（不提交）、查看日志和历史结果。
- 支持 PushPlus、企业微信机器人通知（可选）。
- Cookie、配置和历史记录只保存在本机，仓库不会提交 `cookie.txt`、`config.json`、`history.json` 和日志。

## 快速开始（Windows）

需要 **Python 3.10+**（Windows 桌面环境）。

```powershell
cd <项目目录>
py -I -m pip install -r requirements.txt
copy config.example.json config.json        # 可选，首次启动会自动创建默认配置
```

### 1. 首次配置 Cookie

按 [NCU_GUIDE.md](NCU_GUIDE.md) 的说明，用 Fiddler 或 mitmproxy 从电脑版微信的座位预约页请求中抓取整段 `Cookie:`，保存为同目录的 `cookie.txt`（可带或不带 `Cookie:` 前缀）。

Cookie 是个人登录凭据，请勿提交、公开或发送给他人。`cookie.txt` 已在 `.gitignore` 中。

### 2. 启动桌面程序

```powershell
py -I server.py
```

也可以双击 `start.bat`（优先使用本地构建的 `NCU-LibSeat.exe`），或运行 `build.ps1` 重新生成 exe。浏览器会自动打开 `http://127.0.0.1:8765/`。

### 3. 选座位与预约

1. 打开页面后选择场馆；默认模式是「次日预约 · 17:00」。
2. 在座位图上点选 1 个或多个白色座位，再点「加入座位偏好」；本次选择会成为一组（一个偏好项），组内保持点选顺序。
3. 可以继续添加下一组，所有指定座位合计最多 **30 个**；程序先按组顺序，再按组内顺序尝试。
4. 可以先勾选「演练（不提交）」测试流程，再取消勾选正式使用。
5. 可以点击页面上的「开始等待 17:00」，也可以让 Windows 任务计划程序每天 16:45 自动准备、17:00 提交。

> 自动流程要求电脑开机、不睡眠、Windows 桌面未锁屏、电脑版微信保持登录。若微信要求扫码/手机确认，或官方要求验证码，脚本会停止并需要本人处理。

## 命令行

```powershell
# 只读检查登录、场馆和座位
py -I bot.py --check

# 明日预约演练（不调用预约 mutation）
py -I bot.py --tomorrow --now --dry-run

# 明日预约：立即尝试 / 定时到 17:00
py -I bot.py --tomorrow --now
py -I bot.py --tomorrow --at 17:00:00

# 明日预约完整脚本（等待并提交）
py -I scripts/daily_tomorrow.py

# 仅验证登录态；如已过期，可自动刷新
py -I scripts/auto_refresh_login.py --config .\config.json
```

完整参数和使用方法见 [NCU_GUIDE.md](NCU_GUIDE.md)。

## 配置说明

配置位于 `config.json`，默认值见 [config.example.json](config.example.json)。常用的项：

| 配置项 | 默认值 | 说明 |
|---|---|---|
| `booking_mode` | `tomorrow` | 默认预约模式：`tomorrow`（次日 17:00 预约）或 `today`（当天实时预约） |
| `lib_id` / `lib_type` | — | 目标场馆和场馆类型；通过 `verify_ncu.py --list` 或页面获取 |
| `seat_preferences` | `[{"mode":"any"}]` | 座位偏好顺序；一个 `names` 项是一组，`values` 内按顺序尝试；`regex` 为名称匹配，`any` 为兜底 |
| `max_attempts` | `10` | 最多尝试候选座位数；选 N 个优先座位时会自动保证至少尝试 N 个 |
| `tomorrow_trigger_time` | `17:00:00` | 次日预约触发时间 |
| `tomorrow_advance_ms` | `0` | 次日预约提前毫秒数 |
| `advance_ms` / `prefetch_seconds` | `120` / `90` | 当天预约的提前量及预取图时间 |
| `attempt_delay_ms` | `[80,150]` | 普通失败后到下一候选的随机延迟（毫秒） |
| `cookie_expiry_margin_seconds` | `300` | Cookie 到期的安全余量 |
| `pushplus_token` / `wecom_webhook` | 空 | 可选推送通道；自动登录刷新失败时也会用于通知 |
| `wechat_exe` | `""` | 可选，电脑版微信 `Weixin.exe` 的完整路径；留空时自动从注册表/常见目录查找 |
| `login_refresh_failure_popup` | `true` | 定时登录刷新失败时是否显示本地 Windows 提醒弹窗 |

场馆、Cookie 与全部配置项的详细说明见 [NCU_GUIDE.md](NCU_GUIDE.md)。

## 项目结构

```text
ncu-libseat/
├─ server.py                    本地 HTTP API、界面服务与任务工作线程
├─ bot.py                       GraphQL 客户端、调度、候选、降级、复核、演练
├─ providers.py                 南大 / traceint 协议配置、查询文档和字段映射
├─ cookie_utils.py              Cookie 解析、JWT 到期与有效期判断
├─ web/                         本地 Web 界面（index.html / app.js / style.css）
├─ scripts/
│  ├─ verify_ncu.py             只读检查登录、场馆、座位图和可选座位
│  ├─ daily_tomorrow.py         明日预约提交与 WebSocket 排队
│  ├─ daily_task_wrapper.py     Windows 日程入口：刷新登录 → 等待 17:00
│  ├─ auto_refresh_login.py     独立微信登录刷新（UI Automation + OCR）
│  ├─ refresh_cookie_from_wechat.py 读取微信 webview 当前 Cookie
│  └─ probe_public.py           无需 Cookie 的只读协议探测
├─ tests/                       本地 mock 和测试（不访问真实预约写接口）
├─ docs/
│  ├─ DAILY_AUTOMATION.md       每天 17:00 自动运行说明
│  ├─ verification-report.md    验证记录
│  ├─ live-verification-2026-12-25.md  真实登录与接口验证记录
│  └─ upstream/                 上游项目文档归档
├─ config.example.json
├─ start.bat                    Windows 双击启动
├─ build.ps1 / build_exe.bat    PyInstaller 构建脚本
├─ NCU_GUIDE.md                 南大专属使用指南
├─ COMPATIBILITY.md             协议兼容性分析
└─ README.md
```

## 测试

```powershell
py -I -m unittest discover -s tests -v
```

测试使用本地合成服务，不访问学校真实预约写接口。覆盖 Cookie 与到期窗口、南大座位状态、严格优先级、40006 排队与同座重试、干跑、失败降级、验证码/登录失效停止、HTTP 安全边界和桌面接口。

## 安全边界

- 本地 HTTP 仅绑定 `127.0.0.1`；拒绝非本机 Host、跨源 Origin、非 JSON 的 POST。
- 静态资源只读取 `web/` 目录；API 不回传 Cookie 值；日志脱敏。
- Cookie 文件路径限制在数据目录内。
- 真实预约写操作只在未启用演练时发生；测试只使用本地 mock。
- 网络写请求结果不确定时会停止并提示到官方页面核对，不自动重放；验证码或登录失效立即停止。

## 上游与文档

- 上游项目：[NJX912/libseat](https://github.com/NJX912/libseat)（本地 Web UI、调度和偏好骨架）。
- 南大入口、Cookie、场馆和规则说明：[NCU_GUIDE.md](NCU_GUIDE.md)。
- 协议分析与证据边界：[COMPATIBILITY.md](COMPATIBILITY.md)。
- 自动运行说明：[docs/DAILY_AUTOMATION.md](docs/DAILY_AUTOMATION.md)。
