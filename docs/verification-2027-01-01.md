# 2027-01-01 新版掌上南大座位系统验证记录

时间：2027-01-01 15:50–17:03（Asia/Shanghai）  
账号：本人微信已登录账号；下文不记录姓名、学号、手机号、token 或个人座位号以外的他人信息。

## 1. 官方入口变化

- 通过电脑版微信「南昌大学图书馆」服务入口打开「座位预约」，页面不再直接进入旧 `seat-lib.ncu.edu.cn/web`，而是跳转学校统一身份认证（cas.ncu.edu.cn:8443）。
- 认证页显示账号密码登录和其他方式登录；点击「其他方式登录」下的微信图标后，进入新版预约首页。
- 新版首页标题“预约”，显示“前湖校区北区图书馆”当前预约 1060 / 总座位 1176，以及各楼层空间列表。

## 2. 前端资源与 API

从微信 WebView 内存提取的静态资源（无需账号即可 GET）：

- `https://zxsyy.ncu.edu.cn/static/js/index.7b676660.js` 中 `ac56` 模块给出 `apiUrl:"https://zxsyy.ncu.edu.cn:9443"`。
- 按 chunk map 下载并分析：
  - `pages-library-reservation.5b14a6c9.js`
  - `pages-library-tomorrow-reservation.e6c6ad22.js`
  - `pages-library-seat-selection.e23f1218.js`
  - `pages-library-query.d63fcf77.js`
  - `pages-login-library-login.738e3e55.js`
  - 共享座位组件 `...be9df82d.js`
- 请求封装：`uni.request`，默认 GET；头部注入 `token: uni.getStorageSync("user").token`；响应 `code` 为字符串。
- 登录页保存/读取 user 对象（token + expirationTime），过期时请求 `/sso/library-direct-login` 并整页跳转统一认证。

## 3. 真实只读探测

使用登录后的 token（仅存本机，不在报告/日志出现）得到：

| 接口 | 结果 |
|---|---|
| `GET /user/me` | 200，返回提醒偏好字段 |
| `GET /library-build/options` | 200，4 个馆舍（北区1、南区2、东湖3、青山湖4） |
| `GET /library-space/getVirtualTable`（今天） | 200，2 个馆舍块、7 个空间：北区 6/9/11/17/19，东湖 21/22 |
| 同上 `buildId=1&resDate=2027-01-02` | 200，北区 5 个空间，占用均为 0（尚未放号） |
| `GET /library-seat-design/9` | 200，designData 含 275 图元：240 seat + 35 desk |
| `GET /library-space/getSpaceSeats?spaceId=9` | 200，240 个状态条目；16:08 快照：free 9、occupied 230、reserved 1 |
| 同上 `resDate=2027-01-02` | 200，240 个状态条目全部 status 0 |
| `GET /library-reservation/myRes?pageNum=1&pageSize=6` | 200，records 为空 |
| `GET /library-reservation/myTotalDuration` | 200，数据正常 |

注意：`getSpaceSeats` 含其他用户的 `userid`。项目只映射状态，不保存/显示 userid；测试断言输出不含 userid。

## 4. 登录态自动刷新

- 修复了旧自动刷新脚本的两个问题：
  1. OCR 坐标/服务菜单路径失败时无法进入新版；新增统一的 `_zxsyy_page_present/_zxsyy_login_present` 识别。
  2. 新版 token 在 Chromium 堆中不是连续 JSON 对象；改为扫描实际 `token:` 请求头（要求所在内存块同时含 `zxsyy.ncu.edu.cn`），用 `/user/me` 逐个校验。
- 实测命令：

```powershell
py -I scripts/auto_refresh_login.py --force --config .\config.json
```

退出码 0；日志显示已写入新版登录态（不显示值）、新到期时间、覆盖 17:00 目标 True。
- 说明：捕获时本地到期时间按 24 小时保守估算（真实服务约 48h），每天 16:45 的任务会每日刷新，且始终由官方接口校验。

## 5. 本地服务与界面验证

启动 `py -I server.py` 后依次验证：

- `GET /api/state`：`auth_kind=token`、`has_cookie=True`、到期时间已知、provider `ncu_zxsyy`。
- `POST /api/check`：login ok。
- `POST /api/libs mode=tomorrow`：7 个空间，带 build_id、campus_name、floor、seats_has/total。
- `POST /api/layout`：240 座，候选 240，res_date=2027-01-02。
- `POST /api/seatmap`：240 seats + 35 desks，max_x=1690, max_y=2705；没有 userid 字段；状态统计 free。
- `POST /api/start`（now=true, dry_run=true, mode=tomorrow）退出 busy，result ok、simulated=true；日志显示第 1 个候选模拟占用、第 2 个模拟成功，全程没有发送真实预约。
- 无头 Edge 截图检查：新版界面显示“南昌大学 · 掌上南大（新版）”、7 个空间下拉、240 个座位像素图、次日模式说明、登录态和演练结果。

## 6. 测试

`py -I -m unittest discover -s tests`：75 项通过。其中新增 `tests/test_zxsyy.py` 共 20 项，覆盖：

- 登录态 JSON、毫秒到期、安全路径、提前量校验；
- 默认 profile 与新/旧切换；
- token 请求头、REST 错误/超时、鉴权重定向；
- 空间列表扁平和 resDate；
- 座位设计与状态合并、状态枚举、尺寸/旋转、userid 脱敏；
- yuyue 的今天/明天/plannedEndTime 参数；
- 预约响应分类、myRes 摘要、严格偏好、降级、网络不确定停止、演练绝不写。

## 7. 17:00 真实预约成功

- Windows 任务 `NCU-LibSeat-DailyTomorrow` 于 16:45:01 启动，自动刷新检查判定现有登录态有效并跳过 UI（退出码 0），随后启动 `daily_tomorrow.py`。
- 16:45:05 登录有效；16:45:07 对时偏差 -0.467s；等待 17:00，并提前 90s 于 16:58:30 拉取 `buildId=1/spaceId=9/resDate=2027-01-02` 的新版座位图：240 座、候选 240。
- 17:00:00.467 触发；**17:00:02.812 第 1 个候选 35 成功**，耗时 2344ms。官方响应：

```json
{"code":"200","msg":"","data":"明日预约成功，请于预约日当天按时签到"}
```

- 17:00:03 只读复核 `/library-reservation/myRes`：`id=2641`、`seat=35`、`spaceId=9`、`resDate=2027-01-02`、`clockinTime=null`、`clockoutTime=null`。
- `daily_tomorrow.py` 与 `daily_task_wrapper.py` 退出码均为 0；任务计划程序 LastTaskResult=0。
- 17:03 再次只读 `myRes`，记录仍为上述内容，确认预约持续有效。

真实运行证明：新版登录态、统一 `yuyue` GET 参数（含 `resDate`）、成功响应分类、只读复核和 Windows 计划任务链路全部可用。未执行换座/并发/重复提交。
