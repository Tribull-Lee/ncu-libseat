# 南昌大学图书馆抢座系统（新版 · 掌上南大）

NCU LibSeat 是一个面向**南昌大学新版图书馆座位预约系统**的 Windows 本机工具。2027-01-01 起官方入口已从旧的 `seat-lib.ncu.edu.cn`（traceint/GraphQL）切换到**掌上南大 `zxsyy.ncu.edu.cn` + 学校统一身份认证**。本项目已经按新系统重写协议层，同时保留旧协议 profile 供历史环境使用。

> 仅用于本人账号的正常预约，请遵守图书馆规则。不识别验证码、不绕过风控、不代抢。
> **验证结果：** 新版登录、场馆、座位设计、实时状态、演练以及 **17:00 真实次日预约**均已用本人账号验证成功。2027-01-01 17:00 第 1 个候选「35」预约 2027-01-02 成功，并由只读 `myRes` 复核确认。

**下载：** [Windows 发行版（Releases）](https://github.com/Tribull-Lee/ncu-libseat/releases/latest)

![新版掌上南大界面（2027-01-01 真实只读数据）](docs/screenshot-zxsyy.png)

*新版界面：掌上南大登录态、7 个可用阅览空间、北区 7 楼 240 座像素座位图与次日预约模式。*

## 新版变化

| 项目 | 旧版 seat-lib | 新版掌上南大 |
|---|---|---|
| 页面 | `/web/` 独立 SPA | `https://zxsyy.ncu.edu.cn/` UniApp |
| 登录 | 微信 OAuth Cookie / Authorization JWT | 学校统一认证，API 使用请求头 `token`，约 48 小时有效 |
| 接口 | `POST /index.php/graphql/` | REST API `https://zxsyy.ncu.edu.cn:9443` |
| 场馆 | `lib_id` + `lib_type` | 馆舍 `buildId` + 阅览空间 `spaceId` |
| 座位图 | GraphQL `libLayout` | `/library-seat-design/{spaceId}` + `/library-space/getSpaceSeats` |
| 预约 | `reserveSeat` / `prereserve.save` | 统一的 `GET /library-reservation/yuyue` |
| 次日预约 | 17:00 `prereserve.save`，40006 WebSocket 排队 | 同一个 `yuyue` 接口多传 `resDate=YYYY-MM-DD`；无 40006、无排队 |
| 座位状态 | `type=1` + `seat_status` 2/4/5 | `type="seat"`；0 可选、1 已占用、2 暂离、3 已预约 |

### 已真实验证的内容（2027-01-01）

- 官方微信入口「南昌大学图书馆 → 服务 → 座位预约」跳转到 `cas.ncu.edu.cn` 统一认证；在微信内完成登录后进入新版预约首页。
- 新 API 登录态有效；`/library-build/options` 返回 4 个馆舍；当天 `getVirtualTable` 返回 7 个开放阅览空间，`/api/libs` 在次日模式返回 7 个空间。
- 北区 7 楼（`buildId=1, spaceId=9`）真实座位图：**240 个座位**，由 240 个 seat + 35 个 desk 图元组成；当天接口状态正常映射为可选 / 已占用 / 暂离 / 已预约。
- 次日（`resDate=2027-01-02`）只读座位图返回 240 个空位；CLI 与本地服务端演练均按座位偏好顺序生成 240 个候选并完成“不提交”的降级演练。
- 自动刷新登录脚本成功从微信页面内存读取当前登录态并写入本地文件，且通过官方 `/user/me` 校验。

### 实测新版预约成功（2027-01-01 17:00）

- 执行入口：Windows 任务 `NCU-LibSeat-DailyTomorrow` → `daily_task_wrapper.py` → `daily_tomorrow.py`。
- 16:45 登录态检查通过，等待 17:00；16:58:30 预取 `resDate=2027-01-02` 的北区 7 楼（`buildId=1, spaceId=9`）座位图，返回 240 个真实座位、240 个候选。
- **17:00:02.812 第 1 个候选座位「35」成功**，官方响应 `code:"200"`，`data:"明日预约成功，请于预约日当天按时签到"`。
- 17:00:03 只读复核：`resDate=2027-01-02`、`spaceId=9`、`seat=35`、记录 `id=2641`、无 `clockoutTime`。
- 计划任务返回码 `0`，总耗时约 2.3 秒；未触发换座、网络不确定或验证码分支。

## 主要功能

- **新版真实座位图**：读取官方像素坐标座位设计 + 实时状态，按比例渲染座位与桌台；8 秒自动刷新。
- **偏好顺序与降级**：一次点选 1 个或多个空位，「加入座位偏好」后成为一组；可添加多组，指定座位合计最多 30 个（另可加任意座位兜底）。严格按组顺序、组内点选顺序尝试。
- **次日预约 / 当天实时**：默认次日 17:00 模式。新版两种模式走同一个官方 `yuyue` 接口；次日模式附带明天日期。
- **定时等待 + 对时**：HTTP Date 对时、提前预取座位图、提前毫秒数可调。
- **本机登录态自动刷新**：一键「更新登录」或 Windows 任务计划每天 16:45 自动走官方微信入口；新版由脚本从微信内存读取 `token` + 到期时间并保存到 `zxsyy_session.json`，不写日志、不回传。
- **安全边界**：本地 HTTP 仅监听 `127.0.0.1`；写请求一次只试一个候选，网络超时/非 JSON 视为“结果未知”立即停止，不盲目重试或换座；验证码相关提示会停止任务。
- **通知**：可选 PushPlus、企业微信机器人；记录历史、阶段与脱敏日志。

## 快速开始（Windows）

需要 Python 3.10+（仅源码运行/重新打包时需要；exe 已内置运行时）。

```powershell
cd <项目目录>
py -I -m pip install -r requirements.txt
copy config.example.json config.json
py -I server.py
```

也可以双击 `start.bat` 或 `NCU-LibSeat.exe`；浏览器自动打开 `http://127.0.0.1:8765/`（端口被占用时顺延）。

### 从 v1.x 升级

v2.0.0 是新版掌上南大的大版本，旧版 `config.json` 中的 `api.provider=ncu`、旧 `lib_id` 和 `cookie.txt` **不能直接用于新版**。覆盖升级时请先备份旧配置和 `cookie.txt`，然后把旧 `config.json` 移走（或改名）让 v2 重新生成默认配置，再在界面里重新选择空间和座位偏好，并点「更新登录」取得新版登录态。`history.json` 可以不删，它只保存历史记录；不要把自己的 `config.json`、`cookie.txt`、`zxsyy_session.json` 或日志提交/上传到 GitHub。

### 1. 登录

首次使用（或登录过期）时：

1. 确保电脑版微信已登录。
2. 在界面点右上角 **「更新登录」**。程序会切到微信，打开「南昌大学图书馆 → 服务 → 座位预约」；如出现学校统一认证登录页，会自动点击「其他方式登录」下的微信图标（不会输入账号密码）。
3. 登录成功后程序从微信页面内存读取当前 `token` 和到期时间，保存到程序目录的 `zxsyy_session.json`，并用官方 `/user/me` 校验。
4. 顶部显示绿色「已登录」即可。

> 登录态文件是个人凭据，已在 `.gitignore` 中排除，请勿提交或发给他人。旧版 `cookie.txt` 仍可用于 `api.provider="ncu"` 的历史环境，新版不使用它。

### 2. 选择场馆和座位

1. 选择预约模式：默认「次日预约 · 17:00」，对应新版 `resDate` 次日预约。
2. 在「场馆 / 阅览空间」选择馆舍 + 空间；下拉项带校区馆舍、楼层、开放状态与余量。
3. 在座位图上点白色空位（可多选），点「加入座位偏好」成为一组；可继续添加下一组。也支持正则匹配与任意座位兜底。
4. 先用「演练（不提交）」点「立即明日尝试」验证流程，再取消演练正式使用。

### 3. 定时自动流程

- 页面点「开始等待 17:00」：本机服务在 17:00 按设置尝试。
- Windows 任务 `NCU-LibSeat-DailyTomorrow` 每天 **16:45** 运行 `scripts/daily_task_wrapper.py`：刷新登录 → 启动 `scripts/daily_tomorrow.py` 等待 17:00 提交明天预约。
- 自动流程需要电脑开机、解锁、不睡眠、电脑版微信保持登录。若需要扫码/手机确认或出现验证码，任务会停止并提醒本人处理。

## 命令行

```powershell
# 只读检查登录态、新版馆舍/空间与座位图
py -I bot.py --check

# 明日预约演练（绝不发送 yuyue 请求）
py -I bot.py --tomorrow --now --dry-run

# 仅更新/验证登录态
py -I scripts/auto_refresh_login.py --config .\config.json

# 直接运行 17:00 次日预约脚本（真实提交）
py -I scripts/daily_tomorrow.py

# 旧协议取消当前预约（真实写操作，需 --yes）
py -I bot.py --cancel --yes
```

`--check` 会打印场馆/空间 ID、余量、候选座位，并把脱敏后的座位图写到 `layout.json`（已 gitignore）。

## 配置说明

配置位于 `config.json`，默认值见 `config.example.json`。新版关键项：

| 配置项 | 默认/本机迁移值 | 说明 |
|---|---|---|
| `api.provider` | `ncu_zxsyy` | 新版掌上南大 REST；旧协议可用 `ncu` |
| `api.base_url` | `https://zxsyy.ncu.edu.cn` | 官方 SPA 根地址 |
| `api.api_url` | `https://zxsyy.ncu.edu.cn:9443` | 新版 API 根地址 |
| `build_id` | 本机迁移为 `1` | 馆舍 ID：北区=`1`、东湖=`3`（以接口为准） |
| `lib_id` | 本机迁移为 `9` | 阅览空间 ID（旧 `lib_id=5` 已不存在，迁移到北区 7 楼） |
| `booking_mode` | `tomorrow` | `tomorrow` 次日 17:00；`today` 当天实时 |
| `seat_preferences` | 保留原有 30 个指定座位 + 任意 | 一组 `names` 即一个偏好项，组内按序尝试；合计最多 30 个指定座位 |
| `tomorrow_trigger_time` | `17:00:00` | 次日预约触发时刻（新版客户端窗口约 17:00–23:59） |
| `max_attempts` | `30`（本机） | 最多尝试候选数 |
| `session_file` | `zxsyy_session.json` | 新版登录态本地文件（数据目录内，拒绝路径穿越） |
| `planned_end_time` | 空 | 可选计划离座时间 `HH:MM`；空则按官方默认 |
| `wechat_exe` | 空 | 电脑版 `Weixin.exe` 路径；留空自动查找 |
| `login_refresh_failure_popup` | `true` | 自动刷新失败时显示本机提醒弹窗 |

更多字段（推送、超时、延迟、演练模拟失败数）见 [config.example.json](config.example.json) 与 [NCU_GUIDE.md](NCU_GUIDE.md)。

## 项目结构

```text
ncu-libseat/
├─ server.py                 本地 HTTP 服务、API 与任务线程
├─ bot.py                    CLI、REST/GraphQL 客户端、调度、候选、降级、复核
├─ providers.py              旧版 GraphQL 与新版 REST profile 配置、座位语义
├─ session_utils.py          新版 token + expirationTime 解析/校验/安全写入
├─ cookie_utils.py           旧版 Cookie 解析（兼容保留）
├─ web/                      本地界面（index.html / app.js / style.css）
├─ scripts/
│  ├─ auto_refresh_login.py  微信官方入口自动登录刷新（新版 + 旧版）
│  ├─ refresh_cookie_from_wechat.py  从微信内存读取当前登录态
│  ├─ daily_task_wrapper.py  每天早上登录刷新 → 预约脚本
│  ├─ daily_tomorrow.py      16:45/17:00 次日预约
│  └─ verify_ncu.py          真实接口只读验证
├─ tests/                    本地单元/mock 测试（不访问真实写接口）
├─ docs/                     新版验证报告、自动运行说明、旧版存档
├─ config.example.json
├─ start.bat / build.ps1
└─ README.md / NCU_GUIDE.md / COMPATIBILITY.md
```

## 测试

```powershell
py -I -m unittest discover -s tests -v
```

共 75 项本地测试，覆盖旧版回归与新版契约：登录态解析/到期窗口/安全路径、token 请求头、空间列表扁平化、座位设计与状态合并（不泄露他人 userid）、像素座位映射、统一 `yuyue` 的今天/明天/可选离座时间参数、成功/占用/登录失效/网络不确定/验证码分类、严格偏好顺序、降级与不重放、以及本地 API 安全边界。

## 新版协议依据

官方新版前端静态资源（2027-01-01 实测）：

- `https://zxsyy.ncu.edu.cn/static/js/pages-library-reservation.5b14a6c9.js`
- `.../pages-library-tomorrow-reservation.e6c6ad22.js`
- `.../pages-library-seat-selection.e23f1218.js`
- `.../pages-library-query.d63fcf77.js`
- `.../pages-login-library-login.738e3e55.js`
- API 根 `https://zxsyy.ncu.edu.cn:9443`

详见 [COMPATIBILITY.md](COMPATIBILITY.md) 与 [docs/verification-2027-01-01.md](docs/verification-2027-01-01.md)。

## 安全与合规

- 本地服务只绑定 `127.0.0.1`，拒绝非本机 Host、跨源 Origin、非 JSON POST。
- `zxsyy_session.json`、`cookie.txt`、`config.json`、`history.json`、`layout.json` 与日志不进版本库；日志/接口响应不返回 token。
- 真实预约写操作只在未启用演练时发生；网络结果不确定时立即停止并要求到官方页面核对。
- 仅用于本人账号；不要多线程并发抢座、不要绕过验证码或风控、不要代抢或转卖。
- 上游骨架：[NJX912/libseat](https://github.com/NJX912/libseat)。
