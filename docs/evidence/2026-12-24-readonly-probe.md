# 2026-12-24 南大座位系统只读/无凭证协议探测记录

> 2026-12-25 在用户本人微信登录后，已补齐真实登录、真实 `list/libLayout/libRule/htmlRule`、真实干跑和一次成功预约的验证：见 [live-verification-2026-12-25.md](../live-verification-2026-12-25.md)。下文保留第一天未登录探测的原始边界。

> **范围**：没有使用任何有效 Cookie；没有登录；没有发送过任何带有效登录态、可能落库的预约/取消 mutation。只做过无 Cookie 的 GraphQL schema 字段名校验（`reserveSeat` 返回 40001；上游拼写 `reserueSeat` 返回字段不存在错误，均不可能创建预约）。
> 环境：Windows，Python 3.13.1，工作目录 `E:\lib_script`。网络到 `seat-lib.ncu.edu.cn` 偶发 reset；curl 探测使用 `--resolve seat-lib.ncu.edu.cn:443:210.35.251.111` 和 `-k`，Python `requests` 用 `Session.trust_env=False` 直连。应用代码默认保持 `verify_tls=true`。

## 1. DNS 与入口

```text
Resolve-DnsName seat-lib.ncu.edu.cn -> A 210.35.251.111
GET https://seat-lib.ncu.edu.cn/           -> 200, Content-Length: 0, text/html
GET https://seat-lib.ncu.edu.cn/robots.txt -> "User-agent: *\nDisallow: /"
GET https://seat-lib.ncu.edu.cn/index.php/reserve/index.html
  -> 302 Location: https://seat-lib.ncu.edu.cn/index.php/index/boot.html
     Set-Cookie: v=5.5; ... httponly
     Set-Cookie: wechatSESS_ID=<随机值，已省略>; ... httponly
```

跟随 boot（微信 UA，**未带任何登录 Cookie**）：

```text
GET https://seat-lib.ncu.edu.cn/index.php/index/boot.html
  -> HTTP/1.1 303 See Other
     Location: https://open.weixin.qq.com/connect/oauth2/authorize?
       appid=wx06375076e1beb28b&
       redirect_uri=https%3A%2F%2Fseat-lib.ncu.edu.cn%2Findex.php%2FurlNew%2Fauth.html
         %3Fr%3Dhttp%253A%252F%252Fseat-lib.ncu.edu.cn%252Fweb%252Findex.html%2523...
       &response_type=code&scope=snsapi_userinfo&state=1&connect_redirect=1#wechat_redirect
```

结论：入口是**微信 OAuth**（`snsapi_userinfo`），redirect 回到 `seat-lib.ncu.edu.cn/index.php/urlNew/auth.html`，不是 CAS、不是账号密码页面。

## 2. 官方前端与静态资源

```text
GET /template/theme2/images/traceint/logo.png -> 200 image/png 18,616 bytes
GET /web/ -> 200, HTML title「我去图书馆」
  <script src=./static/js/chunk-vendors.c9413a60.js></script>
  <script src=./static/js/index.f2f23a6a.js></script>
```

下载并分析：

* `web/static/js/index.f2f23a6a.js` — 140,324 bytes
* `web/static/js/chunk-vendors.c9413a60.js` — 852,184 bytes
* 45 个懒加载 JS chunk（按 `index.*.js` 里的 webpack chunk map 下载；例如 `pages-reserve-seatMap.2aed80c7.js`、`pages-reserve-list.4235774f.js`、`pages-index-index.8b49e420.js`）

`index.*.js`，模块 `e1c0`（普通生产构建分支）：

```js
a="./", i="/index.php/graphql/", r="/index.php/index/boot", o="/index.php/wxApp"
...
t.exports={version:"1", wxapp:{...}, host:a, api:i, redirect:r,
  projectId:"golib_web", projectName:"我去图书馆", buleApi:o}
```

`pages-credit-cutSeat~…f4f1ebb2.js` 中模块 `bce2`（HTTP 客户端）：

```js
uni.request({
  url:e, data:t, withCredentials:!0, method:"POST", timeout:n,
  success:function(e){ var t=d.conv(e.data); 0===t.code ? a(t) : i(t) }, ...
})
```

没有设置 `Authorization` 的自定义 header；浏览器按 `withCredentials` 自动带 Cookie。全 bundle 搜索未发现 `reserueSeat` 查询/变量，座位预约 mutation 是 `reserveSeat`。

`pages-reserve-seatMap.2aed80c7.js` 的 `render()` 座位状态（提取原文）：

```js
1==t.type&&(
 t.status ? (
   t.defaultStyle.background="#F36F6F",
   t.seat_status>0&&(
     2===t.seat_status&&(t.defaultStyle.background="#53B175"),
     4===t.seat_status&&(t.defaultStyle.background="#DADADA"),
     5===t.seat_status&&(t.defaultStyle.background="#FE9B4B")
   )
 ) : (
   t.defaultStyle.background="#FFFFFF",
   t.defaultStyle.border="8rpx solid #F2F2F2",
   t.defaultStyle.borderRadius="8rpx"
 ),
 2==t.type&&(t.nowIcon="./static/seat/desk.png"),
 3==t.type&&(t.nowIcon="./static/seat/entrance.png"),
 4==t.type&&(t.nowIcon="./static/seat/socket.png"),
 5==t.type&&(t.name="",t.nowIcon="./static/seat/lock.png"),
 6==t.type&&(t.nowIcon="./static/seat/pillar.png"),
 7==t.type&&(t.nowIcon="./static/seat/window.png"),
 8==t.type&&(t.name?t.nameIcon="./static/seat/optional.png":t.nowIcon="./static/seat/bookrack.png")
)
```

图例资源 `selected`（对应 seat_status=2）像素主色 `#53B175`、`someone=#F36F6F`、`supervise=#FE9B4B`；`free` 图标白/灰边，`away` 灰。官方图例名称：有人、暂离、监督、可选、已选、入口。

## 3. GraphQL 端点只读探测

请求 URL：`https://seat-lib.ncu.edu.cn/index.php/graphql/`（无 Cookie）。

### 3.1 传输格式控制变量（修正一轮误判）

两者发送同一查询 `query getCurrentUser { userAuth { currentUser { user_id user_nick } } }`：

| Content-Type / 送法 | 无 Cookie 返回 |
|---|---|
| `application/x-www-form-urlencoded`，字段 `operationName` / `query` / `variables` | `{"errors":[{"msg":"Access Denied!","code":40001}],"data":{"userAuth":null}}` |
| `application/json`（**无 charset 参数**，`requests.post(json=...)`） | 同上，40001 |
| `application/json;charset=UTF-8` | `{"errors":[{"msg":"Syntax Error: Unexpected <EOF>","code":1}]}` |
| `GET /index.php/graphql/?query=…` | 40001（只用于探测，程序不用 GET 做预约） |

注意：最早用 `curl --data-binary @file` 时手动加了 `Content-Type: application/json;charset=UTF-8`，得到 EOF；去掉 BOM 后仍一样，于是误以为 JSON 完全不可用。后续控制变量（同 session/同 body，只改 Content-Type；并用 `requests.post(json=body)`）确认是 **charset 参数**的锅，不是 JSON 本身。最终适配层默认仍用 `form`（官方 `uni.request` 的做法），但 `transport="json"` 在生产中保持无参数 `application/json` 也可用。

### 3.2 Schema 校验（无凭证，不执行任何预约）

```json
{"operationName":"getCurrentUser","query":"query getCurrentUser { userAuth { currentUser { user_id user_nick user_sch user_deny { deny_deadline deny_reason } } } }","variables":{}}
```

返回 40001（即上游带 `deny_reason` 的查询 schema 合法；不能把“官方 bundle 没选这个字段”说成字段不存在）。对照一个故意乱写的字段 `definitely_not_a_real_field_xyz` 会返回 `Cannot query field ... code 1`。

mutation 字段名的无凭证校验（变量 `libId=1, seatKey="x", captchaCode="", captcha=""`；**没有有效登录 Cookie，服务端只返回鉴权错误或 schema 校验错误，不会创建预约**）：

* `reserveSeat` → HTTP 200 `{"errors":[{"msg":"Access Denied!","code":40001}],"data":{"userAuth":null}}`
* `reserueSeat`（上游拼写）→ `Cannot query field "reserueSeat" on type "ReserveMutationType". Did you mean "reserveSeat", "reserveHold", "reserveMark", or "reserveRelease"?`，code 1

即南大 schema **不存在** 上游使用的 `reserueSeat`，官方可用的预约字段是 `reserveSeat`。这是选 C 的硬证据。

## 4. 官方 bundle 里提取到的关键操作

完整抽取曾写到本地 `probe/ncu-queries.txt`（82 个含 `userAuth`/预约关键字的 operation 定义；不随交付打包，可用 `scripts/probe_public.py` 重新取 bundle 核对）。

```graphql
query list {
  userAuth {
    reserve {
      libs(libType: -1) {
        lib_id lib_name lib_floor lib_type is_open lib_group_id lib_comment
        lib_rt { seats_total seats_used seats_booking seats_has reserve_ttl
                 open_time open_time_str close_time close_time_str advance_booking }
      }
      libGroups { id group_name }
      reserve { isRecordUser }
    }
    rule { signRule }
  }
}
```

```graphql
mutation reserveSeat($libId: Int!, $seatKey: String!, $captchaCode: String, $captcha: String!) {
  userAuth { reserve { reserveSeat(libId:$libId, seatKey:$seatKey, captchaCode:$captchaCode, captcha:$captcha) } }
}
```

```graphql
query libLayout($libId: Int, $libType: Int) {
  userAuth { reserve { libs(libType:$libType, libId:$libId) {
    lib_id is_open lib_floor lib_name lib_type
    lib_layout { seats_total seats_booking seats_used max_x max_y
      seats { x y key type name seat_status status } }
  } } }
}
```

`libLayout` 的 `seats` 字段与上游一致；`getCurrentUser` 官方字段没有 `deny_reason`；`libRule` 有 `lib_validate_time`。`pages-reserve-list` 在 `isRecordUser` 为真时用 `userAuth.record.libs` 替代 `userAuth.reserve.libs`。

验证码触发（官方 `pages-reserve-list` / `pages-reserve-seatMap` 的 `reserveSeat(...).catch`）：

```js
if (1e3 == a.code) {
  if (e.captchaShow) return void e.$util.showError("验证码错误");
  e.showCaptcha(t)
}
```

## 5. 本次没有做的事

* 没有发送任何带有效登录态的 `reserveSeat`、`reserveCancle`、`reserveHold` 等 mutation；只在第 3.2 节做了两次无 Cookie 的 schema 字段校验，服务端返回 40001/字段错误，没有任何有效登录态，不能落库。
* 没有跟随 OAuth 登录或尝试获取 access token。
* 没有验证登录后的 Cookie 名称、到期时间、账号实际可见场馆和真实座位图。
* 没有确认当前学期的每日放号精确时分；公开规则与冲突见 [COMPATIBILITY.md 第 5 节](../../COMPATIBILITY.md#5-放号与签到规则公开来源和接口是两回事)。

## 6. 复现

```powershell
cd E:\lib_script\ncu-libseat
py -I scripts\probe_public.py
```

脚本只请求 boot、`/web/` 和未登录的 `getCurrentUser`（表单、无 charset JSON、带 charset JSON 各一次），不会读取本机 Cookie 文件、不会登录、不会调用预约或 mutation。
