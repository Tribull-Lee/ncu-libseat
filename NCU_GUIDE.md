# 南昌大学专属使用说明（前湖校区图书馆）

> 适用：**你本人的账号、当天座位或官方 17:00 的次日座位**（按你 2026-12-25 的追加要求）。本工具不代抢、不模拟登录、不绕过验证码，也不处理 CAS/统一身份认证。
> 2026-12-25 已用本人电脑版微信完成真实登录（OAuth）并用真实 Cookie 验证：11 个场馆、真实座位图、真实规则、干跑以及当天 `lib_id=19` 的 26 号座位预约均线上成功。脱敏记录见 [docs/live-verification-2026-12-25.md](docs/live-verification-2026-12-25.md)。Cookie 和账号信息不写入文档；请遵守红线，每次预约前确认当前场馆规则。

## 1. 先认清入口

官方路径：

**微信公众号「南昌大学图书馆」→「我的图书馆」→「服务」→「座位预约」→ 去选座**

当前公众号入口实际落到的系统：

* 域名：`https://seat-lib.ncu.edu.cn`
* 登录：`GET https://seat-lib.ncu.edu.cn/index.php/index/boot.html` → **微信 OAuth**（appid `wx06375076e1beb28b`，`snsapi_userinfo`），不是 CAS。
* 页面：`https://seat-lib.ncu.edu.cn/web/`（标题「我去图书馆」）。
* 座位请求：**`POST https://seat-lib.ncu.edu.cn/index.php/graphql/`**，表单编码（`Content-Type: application/x-www-form-urlencoded`），字段 `operationName`、`query`、`variables`。
* 它和公共 `wechat.v2.traceint.com` 是同一套 traceint 家族的**校内部署**，但不能原样照搬上游的预约 mutation/状态映射/配置。请求默认用官方表单；普通无 charset 的 JSON 也能到鉴权层，但带 `;charset=UTF-8` 的 JSON 会触发 EOF 语法错误。

若你在微信里实际看到的是 CAS、统一身份认证页、非 `seat-lib.ncu.edu.cn` 的域名，或系统要求账号密码/短信验证：**停下来，不要继续**。本项目不会自动模拟认证；请把截图和地址发给维护者确认。

## 2. 抓取并填写 Cookie（只抓自己的）

### 2.1 Fiddler Classic（推荐在电脑微信上操作）

1. Fiddler → `Tools → Options → HTTPS`：勾选 `Capture HTTPS CONNECTs`、`Decrypt HTTPS traffic`，点 `Actions → Trust Root Certificate`，弹窗选「是」。
2. 保持 Fiddler 左下角为 `Capturing`。
3. 电脑微信按官方路径进入座位预约，并进入一次场馆/座位列表页面（这样会发出场馆列表或座位图请求；**不用真的点确认预约**）。
4. Fiddler 右下角 QuickExec 输入 `select seat-lib.ncu.edu.cn` 回车，只留该域名的会话。
5. 找一条 **`POST https://seat-lib.ncu.edu.cn/index.php/graphql/`**（`operationName` 是 `list` 或 `libLayout` 最合适）→ 右侧 `Inspectors → Request Headers`。
6. 复制整段 **`Cookie:`** 的值（不是只选 `Authorization=`）。**2026-12-25 真实登录后目标请求的 Cookie 含 `Hm_lvt…`、`Hm_lpvt…`、`HMACCOUNT`、`Authorization`（JWT）等；匿名会话才常看到 `wechatSESS_ID` / `v`。** 不要按单一字段筛选，全部保留。例如形如：

   ```text
   Hm_lvt_...=...; HMACCOUNT=...; Authorization=一长串JWT; Hm_lpvt_...=...
   ```

7. 在程序目录新建 `cookie.txt`（UTF-8），粘贴这一行保存。带不带 `Cookie:` 前缀都可以。

> 如果抓到的请求 Header 没有 `Cookie`，先确认选的是 `seat-lib.ncu.edu.cn` 的 POST 请求、且登录已完成；不要拿 OAuth 回调里的 `code` 当 Cookie。
>
> Cookie 就等于你的登录态。不要发到群/仓库、不要提交到 Git；`capture.log`、Fiddler 存档用完删除。

也可以使用仓库里的 mitmproxy 插件（默认只记录 `seat-lib.ncu.edu.cn/index.php/graphql/` 的 Cookie，不记录响应体）：

```powershell
mitmdump -s capture_addon.py --listen-port 8080
```

然后从 `capture.log` 复制 `Cookie:` 那一行。用手机抓包时需把手机 Wi-Fi 代理到电脑；Android 7+ 可能不信任用户证书。

### 2.2 Cookie 到期时间怎么填

上游 LibSeat 的 `Authorization` JWT「约 2 小时过期」**不能直接套到南大**。2026-12-25 实机登录后目标请求的 Cookie 确有 `Authorization` JWT，claims 为 `userId/schId/expireAt`；本次登录 10:20 → `expireAt` 11:20:10，**实测约 1 小时**。程序会优先读取这个 `expireAt` 并提前拒绝，不写死 1/2 小时。

程序会按以下顺序找到期信息（越靠前优先级越高）：

1. 你直接在「设置 → Cookie 到期时刻」选的本地时间，写入 `config.json` 的 `cookie_expires_at`；
2. `cookie.txt` 里的一行元数据：

   ```text
   # expires_at=2026-12-24T16:30:00+08:00
   wechatSESS_ID=...; v=5.5
   ```

3. Cookie 中若有 JWT（含 `expireAt` 或标准 `exp`），只解码 payload 当作到期提示（不验证签名，也不拿它当登录凭据）；
4. 浏览器的 Netscape cookies.txt 导出格式：用有效 Cookie 的到期列（`#HttpOnly_...` 行也支持）；
5. 都读不到就标为「到期时间未知」，**不会编造 TTL**。

到期时刻从哪里看：最省事是保留整段 Cookie 的 `Authorization`（程序会读 JWT 的 `expireAt`），或看 DevTools → Application → Cookies 的 Expires / Max-Age、Fiddler 响应头 `Set-Cookie` 的 `Expires`。

保护行为：

* 已知到期 `< 现在` → 拒绝启动；已知到期在 `cookie_expiry_margin_seconds`（默认 300 秒）内 → 拒绝。
* 定时任务已知到期会早于 `抢座时间 + 安全余量` → 拒绝启动，提示重新抓取。
* 读不出到期时间：默认给黄色横幅提醒，并做**实时 `getCurrentUser` 校验**；你可在设置里同时勾 `require_known_cookie_expiry: true`（直接编辑 config.json）让它更严格，未知到期就直接拒绝定时启动。
* 无论如何，真正开始任务时都会实时检查登录；若期间 40001 则停止并尝试推送。

### 2.3 验证登录与列出场馆

源码运行（先装依赖）：

```powershell
cd E:\lib_script\ncu-libseat
py -I -m pip install -r requirements.txt
py -I scripts\verify_ncu.py --list
```

看到 `登录有效：姓名 @ 南昌大学` 和场馆列表，说明 Cookie、域名、协议都对。**这一步只读**（`getCurrentUser → list`；加 `--lib-id` 才再调 `libLayout`），不会预约。2026-12-25 实际跑通并返回 11 个场馆。

## 3. 前湖校区场馆如何映射（真实 ID 必须现场枚举）

系统里每个「楼层/阅览室」通常就是一个 `lib`。**2026-12-25 实测 11 个场馆，`libGroups=[]`、全部 `lib_group_id=0`，接口没有校区/分组名称**；名称带「东湖校区」的只有 21/22，其余 9 个是前湖中心馆的楼层/学科文献中心：

| 字段 | 含义 | 从哪里来 |
|---|---|---|
| `lib_id` | 预约时真正传的核心 ID | `verify_ncu.py --list` 输出，或页面「刷新场馆」下拉项 |
| `lib_type` | 该场馆的 `lib_type` | 同上，必须和 `lib_id` 成对保存 |
| `lib_group_id` / `group_name` | 分组字段；本次实测所有 `lib_group_id=0`、`group_name` 为空 | 官方 `list` 的 `libGroups`（本次为空）；只用于显示/筛选，不传给预约 mutation |

真实 ID 快照（2026-12-25 10:23；场馆可能调整，以实时 `--list` 为准，`lib_type` 均为 0）：

| lib_id | 楼层 | 场馆名 | 当时状态 |
|---:|---|---|---|
| 4 | 2楼 | 马克思主义理论学科文献中心 | 关闭 |
| 5 | 3楼 | 深联信息共享空间 | 关闭 |
| 6 | 5楼 | 政治学法律学学科文献中心 | 关闭 |
| 9 | 7楼 | 社会学统计学管理学新闻学文化教育军事图情学科文献中心 | 开放，余73/240 |
| 11 | 9楼 | 语言学学科文献中心 | 开放，余109/231 |
| 17 | 11楼 | 数学学科文献中心 | 开放，余119/231 |
| 18 | 13楼 | 生物学科文献中心 | 开放，余136/232 |
| 19 | 17楼 | 材料机械能源学科文献中心 | 开放，余139/232；本次已成功预约 26 号 |
| 20 | 19楼 | 电工电子通信航空航天学科文献中心 | 开放，余130/231 |
| 21 | 东湖校区馆1楼 | (东湖校区)第一阅览室101室 | 开放，余102/227 |
| 22 | 东湖校区馆1楼 | (东湖校区)第二阅览室103室 | 开放，余76/180 |

先运行：

```powershell
py -I scripts\verify_ncu.py --list
# 本次真实可预约例子（它会重新校验当前状态）：
py -I scripts\verify_ncu.py --lib-id 19
# 或按名称关键词扫描（会拉取匹配到的场馆座位图，打印当前白色可选座位）：
py -I scripts\verify_ncu.py --match 材料机械能源 --scan-limit 3
# 不传 lib_id/关键词时默认排除名称带「东湖校区」的场馆（因接口无分组字段）
```

脚本退出码：`0` = 找到了至少 3 个当前可选座位并打印；`4` = 接口/登录正常，但当前扫描范围可选座位不足 3（可能未放号/满座/闭馆，不是程序故障）；`2` = Cookie 无效；`3` = 没匹配到场馆，需用 `--lib-id`。

页面方式：

1. 打开 `http://127.0.0.1:8765/`（或自动打开的地址）。
2. 顶部显示绿色「已登录」后点「刷新场馆」。
3. 下拉框显示 `场馆名 (楼层) · 余X/Y [关闭]`（本次实测没有分组前缀）；选到前湖中心馆对应的项，页面会自动把 `lib_id/lib_type` 写入 `config.json`。
4. 若下拉项太多，先在 `config.json` 里设筛选关键词（只影响 CLI 自动挑选/验证脚本，不替代你的明确选择）：

```json
{
  "lib_id": 19,
  "lib_type": 0,
  "lib_group_id": null,
  "group_keywords": [],
  "venue_keywords": ["材料机械能源"]
}
```

`group_keywords` 只匹配分组名；本次真实数据分组为空，设了也匹配不到。`venue_keywords` 匹配「分组名 + 场馆名」。CLI `--check` 只有在 `lib_id=0` 且关键词**唯一命中**一个场馆时才会自动选它，否则明确提醒你填 `lib_id`——不会盲选第一个空座。最新真实场馆 ID 和当前闭馆情况请先 `--list`。

## 4. 放号时间与签到规则（2026-12-25 实机读取）

以下为当天用真实登录态读取当前场馆 `libRule` 和系统 `htmlRule` 的结果，不是旧攻略：

### 当前规则快照

| 项 | 2026-12-25 实机值 | 含义 |
|---|---|---|
| 开放时间 | `open_time_str=8:00`，`close_time_str=23:00` | 前湖开放馆当前显示 08:00–23:00 |
| 开馆前预订 | `advance_booking="15分钟"`，官方列表文案「开馆前可提前15分钟预订」 | 当天预计 **07:45** 开始可预订 |
| 预约后签到 | `lib_seat_ttl="30"`；官方规则弹窗「预约成功后 … 需到馆签到」 | **预约成功后 30 分钟内到馆签到**；实际 10:24:40 预约，`exp_date_str=10:54` |
| 暂离/保留 | `lib_hold_ttl="30"`，`hold_reason` 暂离 1800 秒（2 小时 3 次） | 暂离规则按官方页面 |
| 开馆前签到 | `lib_validate_time=-1`（官方不显示该项） | 以页面实际提示为准 |
| 明日预约 | `htmlRule`：“当日 **17:00–23:59** 可提前预约次日某指定座位” | 走**独立** `prereserve.save`；见 [DAILY_AUTOMATION.md](docs/DAILY_AUTOMATION.md) |
| 其他 | 闭馆前 10 分钟停止预约；15 天内 10 次违规 → 拉黑 7 天；监督占座 3 次/天 | 以实时 `htmlRule` 为准 |

因此默认 `config.trigger_time` 已改为 **`07:45:00`**：来自当前真实 `libRule` 的 08:00 开馆 − 15 分钟提前预订。学期、周末、节假日或学校调整后会变：用 UI「查看接口规则」/`py -I bot.py --rules` 看当前值，或官方页面核对。旧公众号攻略里的 05:00/08:20、08:00–22:00、14:00 明日预约**已不是 2026-12-25 的系统当前值**，不要用旧资料。

### 「明日预约」不属于本工具

当前 `htmlRule` 写明次日预约 17:00–23:59。应你 2026-12-25 的追加要求，现已新增**独立**的官方明日预约 `prereserve.save` 流程（`bot.py --tomorrow` / `scripts/daily_tomorrow.py`）。已去掉 DSH 依赖：Windows 任务每天 16:45 用 `scripts/auto_refresh_login.py` 自动刷新电脑微信登录并取新 Cookie，再等 17:00 提交。它不会调用当天 `reserveSeat`，两者不能混用；完整部署/运行条件见 [DAILY_AUTOMATION.md](docs/DAILY_AUTOMATION.md)。

### 签到是硬规则

程序**不会**替你签到，也没有自动签到接口调用。抢座成功只代表线上占到位子：

* 预约后到官方页面/馆内指定方式完成到馆签到；页面会显示「待签到」和截止时间（本次 10:54）。
* **预约成功后 30 分钟内**签到，否则座位可能被释放并计违约；不要帮别人占座。
* 不能按时到馆就不要占座；尽早到官方页面取消，避免违约。`--cancel --yes` 只是取消封装，页面上未放按钮防止误触，最稳妥仍是在官方页面手动取消。

## 5. 页面怎么用（本地 `127.0.0.1`）

1. **配置**：把 `config.example.json` 复制成 `config.json`（或直接第一次启动让它生成），把文件移到自己找得到的位置即可；`cookie.txt` 放在同一目录。
2. **启动**：桌面快捷方式「南大图书馆抢座」→ `NCU-LibSeat.exe`；也可双击 `start.bat`，或 `py -I server.py`。只监听 `127.0.0.1`，默认 `http://127.0.0.1:8765/`，被占用则 8766… 顺延。
3. **登录**：顶部绿色「已登录」。黄色 Cookie 到期提示不是报错；可按第 2.2 节填到期时刻。
4. **选择模式与场馆**：页面默认「次日预约 · 17:00（官方明日预约）」；此模式下列表显示的是**明日余量/明日座位图**（例如 lib19 的 232 个座位）。要抢当天才切「当天实时 · 开馆后」。刷新后选前湖的正确场馆。
5. **点座位生成一组偏好**：一次可以点 **1 个或多个白色空位**，选中后显示蓝底白字序号，再点一次可取消。点「加入座位偏好」后，本次选中的全部座位作为**一组（一个偏好项）**加入，组内保持点选顺序；可以继续选择并加入下一组。所有指定座位合计**最多 30 个**，新组排在 regex/任意座位之前。红/灰/橙/绿色都不可点：
   * 白 = 可选（`type=1` 且 `status` 假）
   * 红 = 有人
   * 灰 = 暂离
   * 橙 = 监督
   * 绿 = 已选 / 本人已约（`seat_status=2`）
   * 蓝 = **你刚点的偏好，还没预约**；不要把它和绿色混淆
   * 浅蓝家具 = 桌子/门/插座/锁/柱/窗/书架，不是座位
6. **偏好顺序**：先按偏好列表的组顺序，同一组内再按点选顺序；组内/组间都绝不因当前状态重排（放号前可能显示占用）。`any` 兜底才把当前空位排前。可以上下移动/删除整组。「+ 添加偏好」可手动加指定/正则/任意；手动一次输入多个座位时，这一批同样作为一组，按输入顺序尝试。
7. **演练**：勾选「演练（不提交）」，点「开始等待」走对时、等待、预取、候选和模拟失败降级；点「立即尝试」跳过等待只演练流程。**明日模式演练绝不调用 `save`/`autoReserve`**，当天模式演练绝不调用 `reserveSeat`；都不发推送、不写历史；`dry_run_fail_first: 1` 表示模拟第一个候选被占、第二个成功。
8. **正式**：明日模式（默认）取消演练后设时间并用「开始等待 17:00」，到点走官方 `prereserve.save`（遇 40006 自动排队后同座重试）；「立即明日尝试」只在官方 17:00–23:59 窗口开放。当天模式才走 `reserveSeat`。成功后自动只读复核并尝试 PushPlus/企业微信推送；验证码/登录过期/网络错误会醒目提示。
9. **停止**：任何时候点「停止」或关程序窗口（退出会中止任务）。

**建议顺序**：只读 `verify` → 点图设偏好 → 勾演练「立即尝试」/「开始等待」看日志 → 正式 `now` 小范围试（确需抢座时）→ 正式定时。

## 6. 配置项逐项说明

完整示例见 [config.example.json](config.example.json)（JSON 不支持注释，下面用表格解释）。

### 协议（全部可配置，不写死在预约代码里）

| 字段 | 说明 |
|---|---|
| `api.provider` | `"ncu"`（默认）或 `"traceint"`；决定 GraphQL 文档集/预约字段/状态语义/默认传输 |
| `api.base_url` | 南大 `https://seat-lib.ncu.edu.cn`；可以改成同协议镜像。非本机地址必须 https |
| `api.graphql_path` | `/index.php/graphql/`；改部署路径时同步改 |
| `api.login_path` | `/index.php/index/boot.html`；只用于抓包说明/对时兜底 |
| `api.web_path` | `/web/`；仅作 `Referer` |
| `api.transport` | 南大默认 `"form"`（`x-www-form-urlencoded`，与官方前端一致）；无 charset 的 `"json"` 探测也能到鉴权层，但带 charset 参数会 EOF；旧 traceint profile 默认 `"json"` |
| `api.use_system_proxy` | 默认 `false`（直连；本机本次探测若走系统代理会 TLS reset）。只在必须走代理的网络设为 `true` |
| `api.verify_tls` | 默认 `true`，保持证书验证；不要生产环境随意改 false。本地 mock 测试才用 http |
| `api.headers` | 可选，额外请求头（不会覆盖 `Host/Content-Length/Cookie`） |

### 场馆与座位偏好

| 字段 | 说明 |
|---|---|
| `lib_id` / `lib_type` | 预约调用的核心对；必须从真实 `--list` 或 UI 选定后保存。默认 0=未选 |
| `lib_group_id` | 列表回显的分组 ID，仅参考；不传给 `reserveSeat` |
| `group_keywords` / `venue_keywords` | 仅 CLI/验证脚本在 `lib_id=0` 时筛选；都非空是 AND；必须唯一命中才自动选，否则要手填 lib_id |
| `seat_preferences` | 有序数组：`{"mode":"names","values":["座位名"]}`、`{"mode":"regex","pattern":"^A区-"}`、`{"mode":"any"}`；按顺序去重；当前白色可选排在不可选前面，但不可选也会保留到正式尝试列表（放号前常见全红） |

### 定时/重试/干跑

| 字段 | 默认 | 说明 |
|---|---|---|
| `booking_mode` | `tomorrow` | 桌面页面默认模式：`tomorrow`=官方次日预约（17:00 开放），`today`=当天实时 |
| `trigger_time` | `07:45:00` | 本地时区 `HH:MM[:SS]`；当前由实机 `open_time=8:00` + `advance_booking=15分钟` 得来。当天该时刻已过会拒绝定时，改用 `now` 或明天；学校调整后以 live `libRule` 为准 |
| `tomorrow_trigger_time` | `17:00:00` | 官方明日预约窗口（htmlRule 当日 17:00–23:59）的准点时间，仅供 `--tomorrow`/`daily_tomorrow.py` |
| `tomorrow_advance_ms` | `0` | 明日预约提前毫秒（默认 0，17:00:00 发请求） |
| `prereserve_queue_timeout_seconds` | `300` | 明日预约返回 40006 时等待官方排队 WebSocket 的超时 |
| `advance_ms` | `120` | 比目标时刻提前多少毫秒发预约动作；不保证服务器已放号，可设 0 |
| `prefetch_seconds` | `90` | 提前多少秒拉 `libLayout` 并生成候选；0 表示到点才拉 |
| `max_attempts` | `10` | 最多尝试多少个候选（1–30）；只能覆盖前 N 个候选。界面已有 N 个指定座位时会自动把上限调到 N（最大 30），改完请点保存 |
| `attempt_delay_ms` | `[80,150]` | 非验证码/非 Cookie 的普通拒绝候选之间随机等待毫秒范围 |
| `dry_run_fail_first` | `1` | 演练时把前几个候选模拟为已占用；用于验证降级。0=立即模拟成功 |
| `request_timeout_seconds` | `20` | 单次 HTTP 超时 |

### Cookie/到期/推送

| 字段 | 默认 | 说明 |
|---|---|---|
| `cookie_file` | `cookie.txt` | 必须是数据目录内的相对路径；不能 `../` 或绝对路径 |
| `cookie_expires_at` | `""` | 可选，ISO 时间/Unix 秒；可由页面设置写入 |
| `cookie_expiry_margin_seconds` | `300` | 到期前多少秒视为不安全 |
| `require_known_cookie_expiry` | `false` | true 时，到期未知直接拒绝启动；想严格定时可改 true |
| `pushplus_token` / `wecom_webhook` | `""` | 结果推送通道；留空只写页面/日志 |
| `wechat_exe` | `""` | 可选，电脑版微信 `Weixin.exe` 的完整路径；留空时自动查找 |
| `login_refresh_failure_popup` | `true` | 自动登录刷新失败时显示本地 Windows 提醒弹窗 |

`config.json` 由页面自动保存；高级开关（`require_known_cookie_expiry`、`attempt_delay_ms`、`api.*` 等）可退出程序后用任意 UTF-8 编辑器改。数据文件默认在程序/脚本同目录；也可用环境变量 `LIBSEAT_DATA_DIR` 指向专用数据目录。

## 7. 命令行速查

```powershell
py -I scripts\verify_ncu.py --list                 # 只读列场馆
py -I scripts\verify_ncu.py --lib-id <真实ID>      # 只读：登录→场馆→座位图→打印 ≥3 个可选座位（若当前够）
py -I bot.py --check                               # Cookie、场馆、座位、候选命中
py -I bot.py --rules                               # 只读 libRule 原始 JSON
py -I bot.py --dry-run --now                       # 立即演练（零预约写入）
py -I bot.py --dry-run --at 07:45:00               # 定时演练（真实等待到点）
py -I bot.py --now                                 # 立即正式尝试：会发 reserveSeat！慎用
py -I bot.py --at 07:45:00                         # 定时正式尝试：会发 reserveSeat！
py -I bot.py --cancel --yes                        # 取消本人当前预约（写操作；先核对当前预约）
```

`--dry-run` 只替换了**写入**：仍实时校验登录/Mock 可替代、拉真实座位图、按同样调度/候选顺序/降级规则运行；不会因为点了「开始等待」就发预约。测试用的本地 `tests/mock_server.py` 是合成数据，不是南大线上数据。

## 8. 故障排查

| 现象 | 处理 |
|---|---|
| `Syntax Error: Unexpected <EOF>` | 通常是 JSON 请求的 `Content-Type` 被加了 `;charset=UTF-8`。保持 `api.transport="form"`、`api.provider="ncu"`，或改用不带 charset 的 `application/json`；不要把旧的带 charset 配置搬过来 |
| 40001 Access Denied / Cookie 失效 | Cookie 抓错或过期；重走微信页面，复制**整段 Cookie** 更新 `cookie.txt`，再 `--check` |
| 顶部显示「已找到 Cookie，但未能推断到期时间」 | 正常现象：可在设置填 Cookie 到期时刻，或使用 Netscape cookies 格式；不会阻止演练/启动 |
| 提示「Cookie 会在抢座时间之前过期」 | 重新抓取，或把到期时刻填正确；读不到时看 `cookie_expiry_margin_seconds` |
| 请求在 Windows Python 下 TLS reset / SSLError | 先把 `api.use_system_proxy` 设 `false` 直连；如必须代理才设 true。仍失败把 `probe_public.py` 输出发给维护者 |
| 座位图全是红/灰，但想抢 | 放号前常见。候选仍保留在你设置的偏好里，到点会按序打；可以先只读 `--check` 看状态分布 |
| 出现「需要验证码」并停止 | 这是设计红线。请到官方页面手动输入并预约，不要把验证码交给本程序 |
| 网络错误/超时后显示「预约结果未知」 | 此时**不会**自动再抢别的座位（避免重复预约）。先去官方页面核对是否已经成功，再决定 |
| 选不到白座 | 该座位此刻不可选，不是程序错误；白色才是可选。绿色「本人已约」和蓝色「本次点选」不要混淆 |
| 场馆列表出现 `isRecordUser=true` 警告 | 你是固定/常用座位模式，普通选座预约流程可能不适用；以官方页面为准 |
| 点开始说今天时间已过 | 设明天的 `trigger_time` 或勾演练/不勾演练点「立即尝试」；本工具不做跨零点自动排期 |
| 端口被占用 | 默认 8765 起顺延最多 20 个；若旧版 LibSeat 也在跑，新版会识别 app 标记后换端口，不会误连旧版 |
| 想换校区/换场馆 | UI 重新选并自动保存；CLI 先 `--list` 再填 `lib_id/lib_type` |

## 9. 底线与合规

* **只用于本人账号的当天或官方次日预约**，不代抢、不转卖、不帮别人抢；不把前一天的校园攻略当成今天放号规则；
* **不绕过验证码**：遇到就停；不注入滑块/点选，不使用打码平台；
* **不模拟登录**：只复用你自己在微信官方页面里的会话 Cookie；遇 CAS/统一认证停；
* **单并发**：同一时间只有一个任务；预约写请求网络结果不确定时停止，不自动重放或抢后一个；
* **低频率**：只有你在页面打开时每 8 秒的座位图刷新，以及手动刷新；没有后台捡漏轮询；
* 被风控/提示异常就停用，不要换号绕过；遵守馆方预约管理规定，按时签到/离馆。
