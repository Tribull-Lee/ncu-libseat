# 阶段 1：LibSeat 源码 vs 南大座位系统（兼容性结论）

> 取证时间：2026-12-24（Asia/Shanghai）做未登录只读探测/无凭证 schema 校验/官方前端分析；**2026-12-25 在用户本人微信登录并明确授权后**补齐了真实登录、真实场馆/规则/干跑与当天预约结果，详见 [live 记录](docs/live-verification-2026-12-25.md)。
> 没有伪造或使用他人的 Cookie；使用本人授权会话后的真实写操作仅一次 `reserveSeat`（lib_id=19/座位26，成功）及其只读复核；未绕过验证码/认证。
> 结论：**选 C（部分复用）**——复用 LibSeat 的本地 HTTP 服务、调度、偏好/降级、推送骨架；替换为独立可配置的南大 API 适配层。

## 1. 上游 LibSeat 的协议（commit `1b61ceb`）

来源：[上游 API 笔记](docs/upstream/upstream-API.md)、[上游 README](docs/upstream/upstream-README.md)、`libseat-upstream` 源码中的 `bot.py` / `server.py`。

| 项 | NJX912/libseat 上游 |
|---|---|
| 入口/业务 host | `https://wechat.v2.traceint.com`；前端 `https://web.traceint.com/web/index.html` |
| GraphQL | `POST https://wechat.v2.traceint.com/index.php/graphql/` |
| 请求体 | JSON：`{"operationName":"…","query":"…","variables":{…}}` |
| 客户端头 | `App-Version: 2.2.9`、带 `MicroMessenger` 的 Windows 微信 UA、`Origin/Referer: web.traceint.com` |
| 鉴权 | 微信 OAuth 后 Cookie（`withCredentials`）；上游笔记称 Cookie 内 `Authorization` 是 JWT，`expireAt` 约 2 小时到期 |
| 登录入口 | `GET /index.php/index/boot` → 303 微信 OAuth |
| 用户 | `getCurrentUser` → `userAuth.currentUser`，含 `user_deny.deny_reason` |
| 场馆 | `query list { userAuth { reserve { libs(libType:-1) { … lib_rt { seats_has … } } } } }` |
| 座位图 | `query libLayout($libId:Int,$libType:Int)` → `libs[0].lib_layout.seats[]`，字段 `x y key type name seat_status status` |
| 预约 | **拼写错误**的 mutation `reserueSeat`，参数 `libId, seatKey, captcha, captchaCode`；仅 `captcha=""` 先试，遇 `code=1000` 停 |
| 复核/取消 | `query reserve`；取消 `mutation reserveCancle($sToken:String!)` |
| 座位状态 | 上游实测：`seat_status` 1=可选、2=暂离、3=有人、4=监督；`type=1` 且有名字才是座位 |
| 调度 | 对时后 `trigger_time - prefetch_seconds` 拉图，`trigger_time - advance_ms` 调用；按偏好依次尝试，间隔 80–150ms，`max_attempts` 上限；成功后只读复核并通知 PushPlus/企微 |
| 红线 | 本人账号、当天座位、单并发、不识别验证码、不绕过风控 |

## 2. 南大线上取证结果（只读）

### 2.1 入口与登录：是微信 OAuth，不是 CAS

1. `https://seat-lib.ncu.edu.cn/` 直接打开常是 `200 Content-Length:0`，不是业务页。
2. `GET https://seat-lib.ncu.edu.cn/index.php/reserve/index.html` → `302 Location: /index.php/index/boot.html`。
3. `GET https://seat-lib.ncu.edu.cn/index.php/index/boot.html`（微信 UA）→ `303 Location` 到：
   `https://open.weixin.qq.com/connect/oauth2/authorize?appid=wx06375076e1beb28b&redirect_uri=https%3A%2F%2Fseat-lib.ncu.edu.cn%2Findex.php%2FurlNew%2Fauth.html…&response_type=code&scope=snsapi_userinfo&state=1…`
   未出现 CAS / 统一身份认证跳转，入口是微信 OAuth（`snsapi_userinfo`）。
4. 同一 302 响应下发 `v=5.5` 和 `wechatSESS_ID=<随机值>`（Probe 里该匿名会话 Cookie 的 Max-Age 约 1 小时）。
5. 登录后回调路径为本站 `index.php/urlNew/auth.html`，再回到 `/web/index.html#/pages/index/index…`。

> 结论：南大这个入口属于微信 OAuth 体系；不能因为它没使用公共 `wechat.v2.traceint.com` 就判断为 CAS。若你真实登录时看到 CAS/统一身份认证页，请停下来把地址/截图发给维护者，本项目不自动处理 CAS。

### 2.2 它确实是 traceint 技术栈的校内部署

* 资源路径：`/template/theme2/images/traceint/logo.png`、`/data/traceint.ico`、`/index.php/reserve/index.html`。
* 官方 PC 页 `/web/`（HTTP 200，标题「我去图书馆」）引用：
  * `web/static/js/index.f2f23a6a.js`（140,324 字节）
  * `web/static/js/chunk-vendors.c9413a60.js`
  * 45 个懒加载 JS chunk（`pages-reserve-seatMap.*`、`pages-reserve-list.*`、`pages-index-index.*` 等）。
* `index.f2f23a6a.js` 的 `e1c0` 模块里，非 `build-golib / build-sz / …` 的普通构建路径是：
  * host `./`（同域）
  * API `/index.php/graphql/`
  * 登录 `index.php/index/boot`
  * `projectName:"我去图书馆"`、`VUE_APP_NAME:"library"`
  所以校内部署是**同域** `/index.php/graphql/`，而不是 `wechat.v2.traceint.com`。

### 2.3 GraphQL 传输：官方是表单 POST；JSON 也能用，但 Content-Type 有坑

对 `POST https://seat-lib.ncu.edu.cn/index.php/graphql/` 的无 Cookie 探测（同一查询 `getCurrentUser`）：

| 请求 | 返回 |
|---|---|
| `application/x-www-form-urlencoded`，字段 `query=…&variables={}` | `{"errors":[{"msg":"Access Denied!","code":40001}],"data":{"userAuth":null}}` |
| JSON body，`Content-Type: application/json`（**不带 charset**） | 同样到 `40001` |
| JSON body，`Content-Type: application/json;charset=UTF-8` | `{"errors":[{"msg":"Syntax Error: Unexpected <EOF>","code":1}]}` |
| 同查询放 URL query 的 GET | 同样到 `40001`（仅用于探测；程序不复用 GET 做预约） |

**这里修正了第一轮探测的误判**：最早用带 `;charset=UTF-8` 的 `curl` JSON 得到 EOF，一度以为南大完全不接受 JSON；做了控制变量（同 body、只改 Content-Type）后确认：**无参数 `application/json` 和表单都正常到鉴权层，只有带 `charset` 参数的 JSON 才触发 EOF**。所以不应再说“JSON 完全不可用”，但上游 `requests.post(json=...)` 默认发的是无 charset 的 `application/json`，实际上不会因这个坑挂。

官方前端的请求模块 `bce2` 使用 `uni.request({url, data, withCredentials:true, method:"POST"})`，没有设 JSON `Content-Type`，即 `uni-app` 的默认**表单 POST**。适配层默认 `api.transport="form"`，字段 `operationName/query/variables(JSON 字符串)`；保留 `transport="json"` 兼容旧 profile（`requests` 的 `json=` 会自动用无参数 `application/json`，mock 也验证可到鉴权层）。不要用带 charset 的 JSON Content-Type。

### 2.4 GraphQL 操作与 Schema：关键 mutation 名不同

从上述 45 个 JS chunk 中抽取到的官方操作（节选；完整抽取见本地 probe 记录）：

```graphql
# 场馆列表：用 list（不是上游简化的 libs）才能拿到余量 lib_rt 和分组 libGroups
query list {
  userAuth {
    reserve {
      libs(libType: -1) {
        lib_id lib_name lib_floor lib_type is_open lib_group_id
        lib_rt { seats_total seats_used seats_booking seats_has open_time_str close_time_str advance_booking }
      }
      libGroups { id group_name }
      reserve { isRecordUser }
    }
    rule { signRule }
  }
}

# 座位图：字段与上游基本一致
query libLayout($libId: Int, $libType: Int) { … libs(libType:$libType, libId:$libId) {
  lib_layout { seats_total seats_booking seats_used max_x max_y
    seats { x y key type name seat_status status } } } }

# 南大官方前端实际调用的是拼写正确的 reserveSeat（不是 reserueSeat）
mutation reserveSeat($libId: Int!, $seatKey: String!, $captchaCode: String, $captcha: String!) {
  userAuth { reserve { reserveSeat(libId:$libId, seatKey:$seatKey, captchaCode:$captchaCode, captcha:$captcha) } }
}
```

其他关键差异/确认：

* **预约 mutation 名是硬差异**。无 Cookie 只做 GraphQL schema 校验（`variables` 为空 captcha，不写数据）的结果：
  * `mutation reserveSeat { … }` → `40001 Access Denied!`（字段存在，到鉴权层）；
  * `mutation reserueSeat { … }` → `Cannot query field "reserueSeat" on type "ReserveMutationType". Did you mean "reserveSeat", "reserveHold", "reserveMark", or "reserveRelease"?`（code 1）。
  即：**上游 LibSeat 原封不动发 `reserueSeat` 到南大会被 GraphQL schema 拒绝**，这不是猜的；适配层用 `reserveSeat`。
* 分组：官方 `list` 有 `libGroups { id group_name }` 字段，但 **2026-12-25 实机返回 `libGroups=[]`、所有 `lib_group_id=0`、`group_name` 为空**，所以 live 数据里没有校区/分组名称（只有 21/22 名称中写东湖校区）。适配层仍兼容有分组的数据，UI 仅在有 group_name 时显示；`group_keywords` 对当前数据无匹配，选前湖要用 `lib_id` 或 `venue_keywords`。
* `getCurrentUser`：官方 bundle 选的是精简字段（不含 `deny_reason`），但无 Cookie 的 schema 校验显示上游查询带 `user_deny { deny_deadline deny_reason }` 也被 schema 接受（返回 40001，不是字段错误）。适配层选官方 bundle 中出现的字段是保守选择，不能据此说上游字段“不存在”。
* `libRule`：官方 bundle 选的字段比上游多（增加 `hold_reason / close_start_date / close_end_date / lib_validate_time`），适配层按官方 bundle 字段请求。
* 取消仍是 `mutation reserveCancle($sToken:String!)`（官方前端拼写就是 Cancle）；`sToken` 从只读 `query reserve` 的 `getSToken` 取。已封装为 `Client.cancel_current()`，CLI 需 `--cancel --yes`。
* 官方前端明确在 `code === 1000` 时弹图形验证码，代码里有 `query captcha`、`verifyCaptcha` 等，但本项目**不接入验证码识别/绕过**：遇到 1000 立即停止、提示去官方页面人工处理。
* 官方 bundle 全文未发现手动设置 `Authorization` 请求头的 JS 代码；客户端只是 `withCredentials`，由浏览器自动带 Cookie。**2026-12-25 真实登录后**目标请求 Cookie 实测含 `Hm_lvt…`、`Hm_lpvt…`、`HMACCOUNT` 和 `Authorization`（JWT claims `userId/schId/expireAt`）；本次登录 10:20 → `expireAt` 11:20:10，**有效期约 1 小时，不是 2 小时**。适配层从 JWT 读取 `expireAt`，提前拒绝到期，且不写死时长。

### 2.5 座位状态语义不同（前端解析必须改）

官方 `pages-reserve-seatMap` 的 `render()` 逻辑（原样提取）：

```js
1 == t.type && (
  t.status ? (
    t.defaultStyle.background = "#F36F6F",
    t.seat_status > 0 && (
      2 === t.seat_status && (t.defaultStyle.background = "#53B175"),
      4 === t.seat_status && (t.defaultStyle.background = "#DADADA"),
      5 === t.seat_status && (t.defaultStyle.background = "#FE9B4B")
    )
  ) : (
    t.defaultStyle.background = "#FFFFFF", ...
  )
)
```

即南大：**只有 `type=1` 且 `status` 为假才是白色可选**；`status` 为真时，`seat_status=2` 绿色（官方图例「已选」/本人已约）、`4` 灰色暂离、`5` 橙色监督，其余红色有人。上游的 `seat_status=1 可选` 映射在南大不适用（会把可选座位判定错）。其他 `type` 是桌子/门/插座/锁/柱子/窗/书架，不能作为座位预约。

适配层据此：

* 可选：`type=1` 且有名字且 `status` 为假（`providers.seat_state == "free"`）。
* `seat_status=2` 映射成 `mine`（避免和界面「本次点选」的蓝块冲突）。
* 候选队列仍保留所有真实座位，只把当前白色可选排前面——因为放号前整张图很可能都显示不可选，不能把红色座位永久剔除（与上游设计一致）。

### 2.6 其他行为

* 官方 `libLayout` 的 `libs(libType, libId)` 返回第一项；我们的 `layout()` 解析 `libs[0]`，与官方代码一致。
* 官方 `list` 在 `isRecordUser=true` 时可能走 `record.libs`（固定常用座位模式）。本项目普通预约主要面向 `isRecordUser=false`，检测到固定座位模式会在 UI/日志给出警告。
* 未登录的 `libs` 数据拿不到；真正的前湖 `lib_id`、场馆名、`lib_type`、分组名、座位数**必须用你的有效 Cookie 枚举**，本项目没有也不应该凭空编造真实 ID。
* 上游服务器对时是 `HEAD` 的 `Date` 头；适配层同样用 `Date`（失败则保持本机时钟），精度约 1 秒，不能精确到毫秒。

## 3. 为什么不选 A / B

| 路线 | 判断 |
|---|---|
| A 完全复用 | 不成立：host 不同（需改 endpoint）；**已确认上游 `reserueSeat` 在南大 schema 不存在、官方是 `reserveSeat`**；南大前端的座位状态判定和上游不同；Cookie 到期也不能照搬上游 `Authorization` 2 小时假设（JSON 不是硬阻塞：无 charset 的 JSON 也能到鉴权层） |
| B 全部重写 | 没必要：本地 HTTP、定时等待、偏好正则/点选、降级、推送、日志等骨架可直接复用 |
| **C 部分复用（采用）** | 保留本地服务与任务骨架，抽出 [providers.py](providers.py) 的 `ncu`/`traceint` 双 profile 和可配置 `api` 块；座位解析、Cookie 到期判定、南大 `reserveSeat`、取消封装全部在南大侧 |

## 4. 证据边界（必读）

**已在南大线上未登录确认（2026-12-24）**

* `seat-lib.ncu.edu.cn` 是微信 OAuth 入口（appid `wx06375076e1beb28b`），不是 CAS。
* 官方前端及 45 个 JS chunk；`/index.php/graphql/` 存在；表单/无 charset JSON/GET probe 返回 40001；带 charset 的 JSON 报 EOF（已用控制变量确认）。
* NCU 官方前端使用 `reserveSeat`；无凭证 schema 校验确认 `reserueSeat` 字段不存在；状态渲染逻辑和 `list/libLayout/libRule/getCurrentUser` 字段。
* 首页/入口入口路径和同域资源。

**已在南大线上真实登录后确认（2026-12-25，用户本人微信授权）**

* 从公众号「南昌大学图书馆」→ 服务 →「座位预约」实际打开 `v1.chaoxing.com` 服务菜单 → `seat-lib.ncu.edu.cn` webview，经微信 OAuth 登录成功。
* Cookie 结构和 TTL：`Authorization` JWT `expireAt` 约 1 小时（10:20→11:20:10）。
* 真实 `list`：11 个场馆（lib_id 4/5/6/9/11/17/18/19/20/21/22），`libGroups=[]`；真实 `libLayout`（lib_id=19：348 个对象、232 个 type=1）；真实 `libRule`/`htmlRule`。
* 真实 `reserveSeat` **当天预约成功**：lib_id=19、seat_name=26、key=4,22，响应 `reserveSeat:true`，读回 `status=2`、`exp_date_str=10:54`；官方微信页面同步显示「待签到 … 26 号 … 请在10:54前到馆签到」。详见 [live 记录](docs/live-verification-2026-12-25.md)。

**已在本地用合成 mock 服务端到端验证**

* 表单/无 charset JSON 传输（并模拟 charset EOF 坑）、Cookie 解析/到期门槛、座位状态归一化、候选与降级、定时/预取/到点、干跑零 mutation、成功后只读复核、验证码停止、网络不确定不重试、取消封装、UI 静态与本地 HTTP 安全边界、打包 exe 的本地 mock 烟测。

**原「无有效登录态无法确认」项已在 2026-12-25 补齐；仍未验证的是**

* 不同日期/学期、其他馆舍的规则变化；本次是 2026-12-25 10:23 的快照（当前开放 8:00–23:00，提前 15 分钟，今日 30 分钟内签到，明日预约 17:00–23:59）。
* 预约失败、触发验证码、被风控/拉黑的实际路径（本次一次真实预约直接成功，未触发验证码）；代码按官方 bundle 和保守逻辑处理。
* 次日预约 `prereserve.save` 的真实 17:00 预约结果：接口与定时流程已按官方 bundle 实现、本地 mock/真实只读明日座位图干跑通过，**尚未在 17:00 窗口正式提交**（首场由 2026-12-25 16:45 自动准备 / 17:00 触发）；取消失联后第三方页面状态（只封装未对线上实际取消）。
* 微信对同账号并发/异地/UA 绑定的实际限制（程序仍只单并发、遇验证码即停）。

证据整理见 [docs/evidence/2026-12-24-readonly-probe.md](docs/evidence/2026-12-24-readonly-probe.md)；复现脚本见 [scripts/probe_public.py](scripts/probe_public.py)。

## 5. 放号与签到规则（2026-12-25 实机 `libRule`/`htmlRule`）

2026-12-25 真实登录后，前湖开放馆的 `libRule` 返回：`open_time_str="8:00"`、`close_time_str="23:00"`、`advance_booking="15分钟"`、`lib_seat_ttl="30"`、`lib_hold_ttl="30"`、`lib_validate_time=-1`。官方前端把 `lib_seat_ttl` 展示为「预约座位保留时间：预约成功后 … 需到馆签到」；本次真实预约提交 10:24:40，`exp_date_str=10:54`，签到窗口正是 30 分钟。

* 当前开馆 08:00–23:00；列表「开馆前可提前15分钟预订」→ 当天约 **07:45** 起可预订（默认 `trigger_time=07:45:00` 依据）。
* 预约成功后 **30 分钟内到馆签到**（本次官方页面写「待签到…请在10:54前到馆签到」）；未按时可能释放并记违约。
* 当前 `htmlRule`：闭馆前 10 分钟停止预约；15 天内 10 次违规拉黑 7 天；暂离 2 小时内 3 次、单次保留 1800 秒；监督占座 3 次/天，被监督 8 分钟内回签有效；**明日预约 17:00–23:59**（不是旧攻略的 14:00）。
* 根据用户 2026-12-25 的追加要求，现已新增官方明日预约 `prereserve.save` 链路（`--tomorrow` / `scripts/daily_tomorrow.py`），只在官方 17:00–23:59 窗口预约次日座位；它和当天 `reserveSeat` 是两条独立接口，见 [DAILY_AUTOMATION.md](docs/DAILY_AUTOMATION.md)。真实线上 17:00 首次自动提交尚待当天验证。
* 这些值来自 2026-12-25 当前校区/时段，考试周、假期、学期调整都可能变化；正式定时前请以 live `libRule/htmlRule` 和官方页面为准。先前依据 2024–2025 公众号攻略/在校生转载整理的 05:00–08:00、08:20、08:00–22:00、14:00 旧规则已不再匹配本日系统值，保留作为变化警示。

来源（检索日期 2026-12-24）：

* 南昌大学图书馆公众号文章[《读书“不打烊”！图书馆自习约座攻略》](https://mp.weixin.qq.com/s?__biz=MzIxMzIyNTgwMQ==&mid=2649991676&idx=1&sn=4254f97a1a9d246ad41abc763caa4179)（搜索摘要与校园转载；列出 05:00–08:00、14:00–23:00、30 分钟规则）。
* 南昌大学图书馆公众号[《新生攻略｜南昌大学自习攻略！》](http://mp.weixin.qq.com/s?__biz=MzkwMDYzMzIwOQ==&mid=2247492984&idx=2&sn=b931475d11f6102d5839fee30f6ff469)（2025 在校生转载；列出 5:00–8:20 / 30 分钟规则）。
* [南昌大学学生事务攻略（2026-09，搜狐转载）](https://www.sohu.com/a/1081898074_121124015)：前湖中心馆周一至周日 8:00–22:00。
* [南昌大学图书馆（2025 在校生整理）](https://www.xiaohongshu.com/discovery/item/6878abe5000000001001284a)：列出去程/暂离/退座规则与 30 分钟签到。
* [南昌大学图书馆预约及注意事项（2026 在校生帖）](https://www.xiaohongshu.com/discovery/item/6a54b011000000001102f10c) 称「前一天五点后约次日」——与官方攻略冲突，只作为“需要以当季公告核实”的证据。

更详细使用说明见 [NCU_GUIDE.md](NCU_GUIDE.md)。
