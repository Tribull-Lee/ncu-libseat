# 每天 17:00 明日预约：全自动运行手册（无 DSH 依赖）

> 用户 2026-12-25 明确要求：**每天下午 17:00 帮本人抢第二天的座位**。这使用官方「明日预约」`prereserve.save`，不是当天的 `reserveSeat`。
>
> 2026-12-25 追加要求：**去掉 DSH 依赖**。现在由 Windows 任务计划程序自己完成「刷新微信登录 → 取新 Cookie → 等 17:00 → 抢座」，DSH 可以关闭。

## 当前部署（以 config.json 为准）

* **Windows 任务计划程序任务** `NCU-LibSeat-DailyTomorrow`：**每天 16:45（Asia/Shanghai）** 启动
  `"D:\Python\Python3.13.1\pythonw.exe" -I "E:\lib_script\ncu-libseat\scripts\daily_task_wrapper.py" --config "E:\lib_script\ncu-libseat\config.json"`。
  - 16:45 先自动刷新微信登录和 Cookie；随后 `daily_tomorrow.py` 等 17:00:00 提交，一般 17:00 后结束。
  - DSH 的 16:45 定时任务已停用；不需要 DSH、浏览器或选座窗口保持打开。
* `scripts/daily_task_wrapper.py` → `scripts/auto_refresh_login.py`（最多尝试 2 次）→ `scripts/daily_tomorrow.py`。
  - `auto_refresh_login.py`：如果 `cookie.txt` 的 `Authorization` 已覆盖 `17:00 + cookie_expiry_margin_seconds`，直接跳过；否则找到电脑版微信窗口（没启动时会尝试自动启动）→ 恢复并打开座位预约页（优先 **服务号 → 底部「服务」→「座位预约」**；找不到服务号时用 `Ctrl+F` 搜索官方账号，再用 OCR 查找入口）→ 点「明日预约」触发登录检查 → 点「登录已经失败，确认重新登录」的确定 → 等微信自己完成 OAuth → 从微信 webview 内存读取**当前** Cookie 写回 `cookie.txt`。**只读刷新，不提交预约。**
- `daily_tomorrow.py`：读取 `config.json` 当前的 `lib_id` 和 `seat_preferences` → 预取明日座位图 → 等 17:00 → 按 1→N（最多 30）调 `prereserve.save`；40006 进入官方 WebSocket 排队后重发同一座位；成功后只读 `query prereserve` 复核。
* **不要改 config 中的用户选择**：`lib_id`、`seat_preferences`（用户在桌面程序里选好的座位及顺序，最多 30 个）由用户管理。`tomorrow_trigger_time="17:00:00"`、`tomorrow_advance_ms=0`、`prefetch_seconds=90`、`max_attempts`（至少应等于优先座位数，最大 30）。
* 日志在 `logs\`：`daily-wrapper-YYYYMMDD.log`、`auto-refresh-YYYYMMDD.log`、`daily-tomorrow-YYYYMMDD.log`。不要把这些日志（可能含姓名/学号信息）发到公开渠道。

## 前提条件（缺一不可）

1. 电脑开机、**不睡眠/不休眠**，网络正常。
2. Windows 当前用户已登录、**桌面未锁屏**。屏幕锁定后 UI 自动化和微信界面点击无法工作。
3. 电脑版微信保持登录，且 16:45 时可在没有手机二次确认的情况下完成 OAuth。
4. 正常运行期间不要点击鼠标键盘抢焦点（16:45–17:00 工具会短暂把微信窗口切到前台并模拟点击/粘贴文本，约 1-3 分钟；之后 `daily_tomorrow.py` 只是等待/发请求）。
5. 官方要求验证码 `1000` 或手机确认时，脚本会停止并在日志中记录，需要你本人在官方页面/手机上处理；本工具不绕过。

## 自动刷新做了什么（独立于 DSH）

独立刷新脚本 `scripts/auto_refresh_login.py` 使用 `uiautomation` + `winocr`（Windows 自带中文 OCR）+ Pillow：

1. 用 `win32gui` 找到微信主窗口；如果电脑版微信没运行，会根据 `config.json` 的 `wechat_exe`、注册表或常见安装目录自动启动；再恢复最小化窗口并切到前台（带 Alt 解锁前台限制的尝试）。
2. 如果当前没有座位预约页：优先用 OCR 定位服务号聊天底部「服务」按钮 → 点击 → 用 UI Automation/屏幕 OCR 查找并点击「座位预约」。若不在服务号聊天，才回退为 `Ctrl+F` 全局搜索公众号，打开账号后再走底部「服务」菜单。
3. 找到「明日预约」入口，点击它检查登录（这一步不会提交预约）；出现「登录已经失败，确认重新登录」时点「确定」。
4. 等待 OAuth 返回首页；用 `refresh_cookie_from_wechat.py` 同款内存扫描拿到最新 Authorization（JWT 约 1 小时），写回 `cookie.txt` 并验证它能覆盖 17:00 + 余量。
5. 成功后启动 `daily_tomorrow.py` 等 17:00。如果第一次失败，wrapper 会再试一次；两次都失败时会弹窗/推送提醒，并写明下一步手动操作。

> OCR 用于定位自定义 Qt/微信页面文字（「服务」「座位预约」等）；全流程不打印 Cookie/token/姓名/学号，不输入密码。失败时仅在 `logs/` 保存微信窗口的本地诊断截图，不上传。

## 手动运行 / 排障

```powershell
cd E:\lib_script\ncu-libseat
py -I -m pip install -r requirements.txt       # 新依赖：uiautomation / winocr / Pillow

# 只测“登录刷新 + 写 cookie.txt”，不进入抢座（通常要等 cookie 到期后才有意义）
py -I scripts\auto_refresh_login.py --config .\config.json

# 手动跑完整自动流程（会等 17:00；不要在已经有另一个 daily_tomorrow 时运行）
py -I scripts\daily_task_wrapper.py

# 只读演练（不调用 save）
py -I scripts\daily_tomorrow.py --dry-run --now
```

* 查看任务：`schtasks /Query /TN "NCU-LibSeat-DailyTomorrow" /FO LIST /V`
* 查看最近日志（PowerShell）：`Get-Content .\logs\auto-refresh-YYYYMMDD.log -Tail 30`
* **主程序内一键更新登录**：主界面右上角的「更新登录」按钮 → `POST /api/refresh_login`。确认后，程序在后台调用同一套 `auto_refresh_login.py` 完成微信 OAuth 并刷新 `cookie.txt`，随后重新校验登录、刷新场馆。新 Cookie 约 1 小时过期。
* **16:40–17:05 的保护规则**：16:40–16:46 预留给 16:45 自动任务；之后只有自动刷新/预约进程确实在运行时才拦截手动更新。自动任务失败退出后，界面可立即手动更新，不必等到 17:05。连续两次自动失败时，wrapper 会通过 PushPlus/企业微信推送（如已配置）并弹窗提醒。
* 如果 `auto_refresh_login.py` 报「没有找到服务入口」：先确认电脑版微信已打开并登录；脚本现在会自动用 `Ctrl+F` 搜索账号、OCR 找入口并等待最多 30 秒，失败时查看 `logs/auto-refresh-YYYYMMDD.log` 和 `logs/login-refresh-fail-*.png`。
* 如果报 `USER_ACTIVE` / 输入没生效：可能是你正在操作电脑/微信；请停手等它自己执行，或在 16:45 前确认桌面解锁、微信已登录。
* 如果用户当时有未读或弹窗挡住微信，自动化可能失败；不要依赖本工具处理手机验证码、扫码登录、账户风控或学校规则变化。

## 成功/失败处理

* 成功：`daily_tomorrow.py` 会只读复核 `query prereserve`，日志有 `明日预约成功` / `day` / `seat_name`；真实结果以官方页面为准。
* 1000=验证码，停止，去官方页面手动完成；40001=Cookie 登录失效，检查微信是否还在登录；40006=已自动进入 WebSocket 排队；网络写请求结果不确定时脚本会停止并提示去官方页面核对（不重放、不换座）。
* 17:00 后如果任务没启动过：先看 Windows 任务「上次运行结果」，再看 `logs\daily-wrapper-YYYYMMDD.log` 是否成功运行。DSH 是否开启与现在的任务无关。

## 边界

* 每天规则/放号时间可能变化；当前 `htmlRule` 写“当日 17:00–23:59 可提前预约次日某指定座位”。脚本按配置的 17:00 发起，若官方调整时间/规则，以官方为准。
* 只用于用户本人账号的次日座位；不代抢、不换号、不绕过验证码。40006 排队是官方 WebSocket 协议，不是绕过。
