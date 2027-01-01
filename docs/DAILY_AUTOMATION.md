# 每日 16:45 自动准备与 17:00 次日预约

## 当前配置（Windows 任务计划程序）

任务名：`NCU-LibSeat-DailyTomorrow`
触发：每天 **16:45**
动作（本机示例）：

```text
D:\Python\Python3.13.1\pythonw.exe -I E:\lib_script\ncu-libseat\scripts\daily_task_wrapper.py --config E:\lib_script\ncu-libseat\config.json
```

运行目录为项目根 `E:\lib_script\ncu-libseat`。

## 流程

```text
daily_task_wrapper.py
  ├─ auto_refresh_login.py     （最多 2 次；失败则推送/弹窗并停止）
  │    └─ 若 zxsyy_session.json 不覆盖今日 17:00：
  │         恢复微信 → 官方公众号→服务→座位预约 → 必要时统一认证页点微信图标
  │         → 从微信网络进程内存读取当前 token → /user/me 校验 → 写登录态
  └─ daily_tomorrow.py
       ├─ 登录与到期窗口检查（目标 17:00）
       ├─ 对时、等待、提前 90s 拉取明天座位图（resDate=明天）
       ├─ 到 17:00 用偏好顺序调用 GET /library-reservation/yuyue
       │   参数 buildId / spaceId / seat / resDate
       ├─ 成功后调用 myRes 只读复核
       └─ 失败/取消/验证码/网络未知按不同退出码结束
```

新版没有 WebSocket 排队：旧 `40006` 分支只在 `api.provider="ncu"` 旧 profile 使用。

## 日志与结果

- `logs/auto-refresh-YYYYMMDD.log`
- `logs/daily-tomorrow-YYYYMMDD.log`
- `logs/daily-wrapper-YYYYMMDD.log`
- `history.json`（由界面/服务手动任务写入；计划任务的结果以日志为准）
- 失败时可选本机诊断截图：`logs/login-refresh-fail-*.png`（含微信内容，仅本地保存，请勿上传）

## 运行条件

- Windows 桌面已解锁、电脑不睡眠；
- 电脑版微信已登录，且本机已安装 `uiautomation`、`winocr`、`Pillow`、`psutil` 等 requirements；
- 当天登录态在 17:00 仍有效。程序捕获的 token 真实约 48h，但本地保守记 24h，因此每日任务会每日刷新，不依赖前一天的 24h 估算；
- 若微信要求扫码/手机确认、或官方要求验证码，必须本人处理，脚本不会绕过。

## 手动运行

```powershell
# 只更新/验证登录态
py -I scripts/auto_refresh_login.py --config .\config.json

# 只跑预约主流程（当前时间已到 17:00 时立即尝试；注意这是真实提交）
py -I scripts/daily_tomorrow.py --config .\config.json

# 安全演练（不发送 yuyue）
py -I scripts/daily_tomorrow.py --config .\config.json --dry-run --now
```

## 常见问题

| 日志现象 | 处理 |
|---|---|
| 未找到新版登录态 | 在微信中打开官方座位预约页并完成登录，再运行 `auto_refresh_login.py` |
| 统一认证页仍停留 | 微信窗口必须可见、网络正常；手动点统一认证页的绿色微信图标后重试 |
| 登录态不覆盖 17:00 | 立即点界面「更新登录」或手动运行刷新脚本 |
| `api.libs` 为空 | 检查 `build_id` 是否对应开放馆舍；先 `bot.py --check` 看接口返回 |
| 17:00 返回座位占用 | 程序会按偏好降级；日志里有官方 msg 和候选序号 |
| 网络错误/结果未知 | 不要盲目重跑；先到微信「我的预约」核对是否已成功 |
| 每天反复刷新 | 正常：本地登录态保守记 24h，计划任务每天重读当前 token；真实有效期约 48h |
| 计划任务退出码非 0 | 看当天三个日志文件；失败通知/弹窗会提示 |

## 旧协议（seat-lib）备注

旧版 40006 WebSocket 排队、same-seat retry、prereserve 校验等实现和测试仍保留，仅当 `api.provider="ncu"` 时生效。2027-01-01 起官方入口已改用新版，默认配置不再走旧流程。
