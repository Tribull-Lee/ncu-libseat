# 协议兼容性与升级记录

## 2027-01-01：官方切换为掌上南大统一认证

### 结论

旧 `seat-lib.ncu.edu.cn` 入口仍能响应部分静态资源，但微信「南昌大学图书馆 → 服务 → 座位预约」已经跳转到 `https://zxsyy.ncu.edu.cn/`，再经 `https://cas.ncu.edu.cn:8443/cas/login` 统一认证。旧 GraphQL Cookie 不再代表新版预约登录态，项目必须切换。

本仓库保留两套 profile：

| profile | 状态 | 说明 |
|---|---|---|
| `ncu_zxsyy`（默认） | 当前线上，真实预约成功 | 新版 UniApp + REST + `token` 请求头 |
| `ncu` | 兼容历史环境 | 旧 seat-lib GraphQL/reserveSeat/prereserve；回归测试保留 |
| `traceint` | 兼容公共上游 | 旧 LibSeat 公共部署 |

### 新版证据链

1. 微信官方入口点击「座位预约」后页面截图显示学校统一认证（账号密码登录 / 其他方式登录），顶部标题“登录 - 南昌大学”。
2. 微信 WebView 内存可见官方资源：
   - `https://zxsyy.ncu.edu.cn/static/js/index.7b676660.js`（API 配置模块 `ac56`：`apiUrl=https://zxsyy.ncu.edu.cn:9443`）
   - `pages-library-reservation.5b14a6c9.js`
   - `pages-library-tomorrow-reservation.e6c6ad22.js`
   - `pages-library-seat-selection.e23f1218.js`
   - `pages-library-query.d63fcf77.js`
   - `pages-login-library-login.738e3e55.js`
3. 登录后实际请求携带 `token` 头（不是 Cookie/JWT）；调用 `/user/me` 返回 `code:"200"`。
4. 用真实账号只读调用：`/library-build/options`、`/library-space/getVirtualTable`、`/library-seat-design/9`、`/library-space/getSpaceSeats`、`/library-reservation/myRes`，均返回 `code:"200"`。

### 新版契约摘要

#### 认证

- 统一认证登录成功后，前端跳回 `/pages/login/library-login?user=...&type=6`，交换得到 user 对象（含 `token`、`expirationTime`、用户基本信息）。
- API 使用请求头 `token: <opaque string>`；未登录响应 `{"code":"401","msg":"无token，请重新登录","data":null}`。
- 实测 `expirationTime` 为登录后约 48 小时的 Unix 毫秒时间戳。
- 自动采集时从微信网络进程内存读取当前 `token:` 请求头；由于对象在 V8 中不连续，本地到期时间按捕获后 24 小时保守估算，且必须通过 `/user/me` 校验才保存。

#### 场馆与座位

- `/library-build/options` → `[{text,value}, ...]`。
- `/library-space/getVirtualTable`：
  - 无 `buildId`：返回当前开放的馆舍块；每块 `{buildId,campusBuildName,totalSeats,occupiedSeats,spaces:[...]}`。
  - `buildId` + 可选 `resDate=YYYY-MM-DD`：返回指定馆舍；次日且 17:00 前也会返回明日空间列表但 `occupiedCount=0`。
  - 每个空间字段：`id,name,floor,buildId,openStatus,seats,occupiedCount,occupancyRate,priority,openTime,closeTime`。
- `/library-seat-design/{spaceId}` → `data.designData` 为 JSON 字符串数组：
  - seat：`{type:"seat",x,y,rotation,seatNumber}`
  - desk：`{type:"desk",x,y,rotation,width,height}`
  - 坐标是画布像素，不再有旧 GraphQL 的 `key/name/seat_status`。
- `/library-space/getSpaceSeats?spaceId=..[&resDate=..]` → `data` 为 `{seatNumber:{status,userid}}`。程序只提取 status，绝不把 userid 发送给前端或写日志。
- 状态枚举（官方组件 `buildItemClass`）：0 available；1 occupied；2 temporarily-away；3 reserved；缺省视为 0 可选。

#### 预约

官方座位选择页 `confirmReservation` 的调用：

```js
this.request({
  url: "/library-reservation/yuyue",
  data: {
    buildId: this.buildId,
    spaceId: this.spaceId,
    seat: this.selectedSeat.seatNumber,
    ...(this.resDate ? { resDate: this.resDate } : {}),
    ...(this.plannedEndTime ? { plannedEndTime: this.plannedEndTime } : {})
  }
})
```

项目 `request()` 默认方法为 `GET`，参数经 uni.request 编为查询串。因此**今天与明天共用同一 GET 写接口**，区别只有 `resDate`。没有 `prereserve.save`，没有 40006 排队，也没有 WebSocket。

- 成功：`code:"200"`，`data` 可能是中文成功提示（如“预约成功，但请注意…”）。
- 失败：`code != "200"`，`msg` 为官方原因；401/403 视为登录失效。
- 客户端只用 `includes("预约成功，但请注意")` 判断是否需要更长提示，不改变成功码。
- `/library-reservation/myRes` 返回分页 `{records,total,...}`；记录主要字段 `id,seat,spaceId,spaceName,buildId,resDate,clockinTime,clockoutTime`。
- 取消：官方查询页调用 `GET /library-reservation/cancel/{id}`。本项目只在 CLI `--cancel --yes` 中调用，且只取消当前无 `clockoutTime` 的记录。

### 迁移注意

- 前端旧接口 `reserveSeat` / `prereserve.save` 相关代码只对新 profile 之外生效。
- 旧 `lib_id=5` 在新版空间列表中不存在；本机迁移到 `buildId=1, spaceId=9`（北区 7F，240 座）。
- 新版客户端明日入口判断为本地小时 `17 <= hour <= 23`；服务端仍可能校验更严格，程序不假设“客户端可点=服务端必成功”。
- 全部写操作仍是单并发、顺序降级；网络不确定不重试。
- 旧版实际成功记录保存在 [docs/live-verification-2026-12-25.md](docs/live-verification-2026-12-25.md)，仅代表旧协议历史，不代表新版已成功预约。

### 2027-01-01 17:00 真实预约结果

- 计划任务实际提交 `GET /library-reservation/yuyue?buildId=1&spaceId=9&seat=35&resDate=2027-01-02`。
- 返回 `{"code":"200","msg":"","data":"明日预约成功，请于预约日当天按时签到"}`；项目识别为成功。
- 只读 `/library-reservation/myRes` 复核：记录 id=2641、seat=35、spaceId=9、resDate=2027-01-02，确认写接口成功分支与复核字段正确。

### 仍需现场确认/已知边界

- 新版当天预约的具体放号/开放时间未在公开 REST 中提供，`trigger_time` 仍可由用户调整，以官方页面为准。
- 本次登录态是通过微信页面完成真实统一认证后读取的；每日任务直接复用了该登录态。`auto_refresh_login.py` 在完全过期后自动点击统一认证微信图标的分支按页面 OCR 坐标实现，尚未等到 48h 过期做端到端实跑；若微信改版或显示扫码/手机确认，需要本人处理并更新截图坐标/OCR 文字。
