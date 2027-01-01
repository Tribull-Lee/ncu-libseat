/* LibSeat 前端逻辑 */
"use strict";

const $ = (sel) => document.querySelector(sel);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({
  "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
}[c]));

const S = {
  cfg: null,
  libs: [],
  prefs: [],
  selectedLibId: 0,
  seq: 0,
  phase: "idle",
  lastPhase: "idle",
  busy: false,
  bookingMode: "tomorrow",
  countdownEnd: null,
  countdownStart: null,
  hasCookie: false,
  cookieKnown: false,
  cookieExpired: false,
  autoInit: false,
  dismissedBanner: false,
  resultKey: "",
  historyKey: "",
  libsKey: "",
  prefMode: "names",
  lastState: null,
  logSeq: 0,
  map: null,
  mapSel: [],
  mapReq: 0,
};

const PHASE = {
  idle:     { eyebrow: "准备就绪", sub: "设置抢座时间，点「开始等待」", ring: "待机" },
  checking: { eyebrow: "正在检查登录…", sub: "验证登录态与账号状态", ring: "检查" },
  waiting:  { eyebrow: "等待触发", sub: "倒计时结束自动发起预约", ring: "等待" },
  prefetch: { eyebrow: "正在获取座位图…", sub: "按偏好生成候选序列", ring: "准备" },
  grabbing: { eyebrow: "正在抢座…", sub: "按偏好顺序逐个尝试", ring: "抢座" },
  done:     { eyebrow: "已完成", sub: "结果见右侧与微信推送", ring: "完成" },
  error:    { eyebrow: "出错了", sub: "查看日志或提示信息", ring: "失败" },
};
const RANK = { idle: -1, checking: 0, waiting: 1, prefetch: 2, grabbing: 3, done: 4, error: 3 };

// ---------------------------------------------------------------- 基础

async function api(path, body) {
  const opts = body === undefined ? {} : {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  };
  const r = await fetch(path, opts);
  let j;
  try { j = await r.json(); } catch (e) { throw new Error("服务响应异常"); }
  if (!r.ok || j.ok === false) throw new Error(j.error || ("HTTP " + r.status));
  return j;
}

function toast(msg, kind = "") {
  const box = $("#toasts");
  const div = document.createElement("div");
  div.className = "toast " + kind;
  div.textContent = msg;
  box.appendChild(div);
  setTimeout(() => {
    div.style.opacity = "0";
    div.style.transform = "translateY(6px)";
    div.style.transition = "all .2s";
    setTimeout(() => div.remove(), 220);
  }, 3200);
}

function setConn(ok) {
  $("#conn").classList.toggle("ok", ok);
  $("#conn").classList.toggle("bad", !ok);
  $("#connText").textContent = ok ? "已连接" : "连接断开";
}

const pad2 = (n) => String(n).padStart(2, "0");
function fmtHMS(sec) {
  sec = Math.max(0, Math.floor(sec));
  return `${pad2(Math.floor(sec / 3600))}:${pad2(Math.floor((sec % 3600) / 60))}:${pad2(sec % 60)}`;
}

// ---------------------------------------------------------------- 启动

async function boot() {
  bindEvents();
  $("#todayLabel").textContent = new Date().toLocaleDateString("zh-CN", {
    month: "long", day: "numeric", weekday: "short",
  });
  try {
    const r = await api("/api/config");
    S.cfg = r.config;
    applyConfig();
  } catch (e) {
    toast("读取配置失败：" + e.message, "error");
  }
  renderPrefs();
  if (location.hash === "#settings") openSettings();
  poll();
  setInterval(ticker, 100);
  setInterval(() => {
    if (document.hidden || S.busy) return;
    if (!$("#mapWrap").closest(".hidden")) fetchSeatMap(true);
  }, 8000);
  setInterval(() => {
    $("#clock").textContent = new Date().toLocaleTimeString("zh-CN", { hour12: false });
  }, 250);
}

function applyConfig() {
  const c = S.cfg || {};
  S.bookingMode = c.booking_mode === "today" ? "today" : "tomorrow";
  $("#modeSelect").value = S.bookingMode;
  loadModeInputs();
  updateModeUi();
  $("#attemptsInput").value = c.max_attempts ?? 10;
  S.prefs = normalizePrefs(c.seat_preferences);
  if (!S.prefs.length) S.prefs = [{ mode: "any" }];
  S.selectedLibId = Number(c.lib_id || 0) || 0;
  $("#pushToken").value = c.pushplus_token || "";
  $("#wecomHook").value = c.wecom_webhook || "";
}

function loadModeInputs() {
  const c = S.cfg || {};
  if (S.bookingMode === "tomorrow") {
    $("#timeInput").value = c.tomorrow_trigger_time || "17:00:00";
    $("#advanceInput").value = c.tomorrow_advance_ms ?? 0;
  } else {
    $("#timeInput").value = c.trigger_time || "07:45:00";
    $("#advanceInput").value = c.advance_ms ?? 120;
  }
}

function updateModeUi() {
  const tomorrow = S.bookingMode === "tomorrow";
  $("#modeSelect").value = S.bookingMode;
  $("#modeNote").textContent = tomorrow
    ? "次日预约：每天 17:00–23:59 在新版「掌上南大」预约次日座位，提交时附带 resDate；先按组顺序、再按组内点选顺序尝试，最多 30 个指定座位。"
    : "当天实时：通过新版「掌上南大」预约当天现有空位；先按组顺序、再按组内点选顺序尝试，最多 30 个指定座位。";
  $("#btnStart").textContent = tomorrow ? "开始等待 17:00" : "开始等待";
  $("#btnNow").textContent = tomorrow ? "立即明日尝试" : "立即尝试";
  $("#mapHint").textContent = tomorrow
    ? "明日预约模式：一次可选 1 个或多个白色空位，点「加入座位偏好」后这一批成为一组；可继续添加下一组，合计最多 30 个座位，组内按点选顺序尝试。红/灰/绿不可点。"
    : "当天实时模式：一次可选 1 个或多个白色空位，点「加入座位偏好」后这一批成为一组；可继续添加下一组，合计最多 30 个座位。绿色「已预约」、红色「已占用」、灰色「暂离」都不能点。蓝色只是本次待加入的一组，尚未预约。";
}

// ---------------------------------------------------------------- 轮询

async function poll() {
  try {
    const st = await api(`/api/state?since=${S.seq}`);
    applyState(st);
    setConn(true);
  } catch (e) {
    setConn(false);
  }
  setTimeout(poll, 600);
}

function applyState(st) {
  S.lastState = st;
  S.seq = st.seq;
  const hadCookie = S.hasCookie;
  S.hasCookie = !!st.has_cookie;
  S.cookieKnown = !!st.cookie_expiry_known;
  S.cookieExpired = !!st.cookie_expired;

  const api = st.api || {};
  const providerShort = api.provider === "ncu_zxsyy"
    ? "南昌大学 · 掌上南大（新版）"
    : api.provider === "ncu" ? "南昌大学 seat-lib（旧版）" : (api.label || api.provider || "traceint");
  $("#providerName").textContent = api.error ? "API 配置错误" : providerShort;
  $("#providerInfo").textContent = api.error
    ? api.error
    : `${api.label || api.provider || ""} · ${api.api_url || api.graphql_url || api.base_url || ""}`;

  // 登录状态
  const login = st.login || {};
  const pill = $("#loginPill");
  pill.classList.remove("ok", "bad");
  if (login.ok === true) {
    pill.classList.add("ok");
    $("#loginText").textContent = login.name ? `已登录 · ${login.name}` : "已登录";
  } else if (login.ok === false) {
    pill.classList.add("bad");
    $("#loginText").textContent = "登录失效";
  } else {
    $("#loginText").textContent = "未检查登录";
  }

  // 登录态提示条：没有文件或已过期时提醒
  S.cookieExp = st.cookie_exp || 0;
  const expired = S.cookieKnown && S.cookieExp && S.cookieExp * 1000 <= Date.now();
  const banner = $("#cookieBanner");
  const bannerTitle = $("#cookieBannerTitle");
  const bannerText = $("#cookieBannerText");
  const apiHost = String(api.base_url || "座位预约系统").replace(/^https?:\/\//, "");
  const isNewApi = api.auth_mode === "token";
  if (S.dismissedBanner) {
    banner.classList.add("hidden");
  } else if (!st.has_cookie) {
    banner.classList.remove("hidden");
    bannerTitle.textContent = "还没检测到登录态";
    bannerText.innerHTML = isNewApi
      ? `在电脑版微信进入「南昌大学图书馆 → 服务 → 座位预约」，完成新版统一认证登录后，点右上角 <b>更新登录</b>，程序会自动读取并保存登录态。`
      : `在微信里打开图书馆座位预约页面，用 Fiddler 抓取 <code>${esc(apiHost)}</code> 的 Cookie，写入程序目录下的 <code>cookie.txt</code>。`;
  } else if (expired) {
    banner.classList.remove("hidden");
    bannerTitle.textContent = isNewApi ? "登录态已过期，请更新登录" : "Cookie 已过期，请重新抓包";
    bannerText.textContent = isNewApi
      ? "点右上角「更新登录」，程序会重新走微信内的官方统一认证并保存新的登录态。"
      : "请重新在微信中打开图书馆座位预约页面，把新的整段 Cookie 覆盖写入 cookie.txt，再检查登录。";
  } else if (!S.cookieKnown) {
    banner.classList.remove("hidden");
    bannerTitle.textContent = "已找到登录态，但未能读取到期时间";
    bannerText.textContent = "仍可启动，程序会实时校验登录；如反复失败，请点「更新登录」重新保存。";
  } else {
    banner.classList.add("hidden");
  }

  if (st.cookie_mtime) {
    const expTxt = S.cookieKnown && S.cookieExp
      ? `，到期 ${new Date(S.cookieExp * 1000).toLocaleString("zh-CN", {
          hour12: false, month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit",
        })}（来源：${st.cookie_expiry_source || "推断"}）${expired ? "（已过期）" : ""}`
      : "；到期时间未知，可在设置里填写";
    const authName = st.auth_kind === "token" ? "新版登录态" : "cookie.txt";
    $("#cookieInfo").textContent = `已找到${authName}（更新于 ${st.cookie_mtime}${expTxt}）`;
    $("#loginPill").title = S.cookieKnown && S.cookieExp
      ? `登录有效期至 ${new Date(S.cookieExp * 1000).toLocaleString("zh-CN", { hour12: false })}${expired ? "（已过期）" : ""}`
      : "点击检查登录";
  } else {
    $("#cookieInfo").textContent = st.auth_kind === "token" ? "未找到新版登录态" : "未找到 cookie.txt";
  }

  // 场馆（服务端缓存）
  if (Array.isArray(st.libs) && st.libs.length) {
    const libMode = st.libs[0].mode || "today";
    if (libMode === S.bookingMode) {
      const key = S.bookingMode + "|" + st.libs.map((x) => `${x.lib_id}:${x.build_id ?? ""}:${x.seats_has ?? ""}`).join(",");
      if (key !== S.libsKey) {
        S.libsKey = key;
        S.libs = st.libs;
        renderLibs();
        fetchLayout();
        fetchSeatMap(true);
      }
    }
  }

  // 阶段
  if (st.last_phase) S.lastPhase = st.last_phase;
  if (st.phase !== S.phase) setPhase(st.phase);
  setBusy(!!st.busy);

  // 倒计时
  S.countdownEnd = st.countdown_end;
  S.countdownStart = st.countdown_start;
  if (st.offset !== undefined) {
    const ms = (st.offset * 1000).toFixed(0);
    $("#heroMeta").textContent = (st.offset >= 0 ? "校时 +" : "校时 ") + ms + "ms";
  }

  renderResult(st.result);
  renderHistory(st.history || []);
  appendLogs(st.logs || []);

  if (!S.autoInit) {
    S.autoInit = true;
    if (st.has_cookie) S.pendingAuto = true;
  }
  if (st.has_cookie && !hadCookie) S.pendingAuto = true;
  if (S.pendingAuto) {
    S.pendingAuto = false;
    checkLogin(true).then((ok) => { if (ok) refreshLibs().catch(() => {}); });
  }
}

// ---------------------------------------------------------------- 阶段与计时

function setPhase(phase) {
  if (phase !== "error") S.lastPhase = phase;
  S.phase = phase;
  const meta = PHASE[phase] || PHASE.idle;
  $("#phaseEyebrow").textContent = meta.eyebrow;
  $("#phaseSub").textContent = meta.sub;

  const items = [...$("#timeline").children];
  const r = RANK[phase] ?? -1;
  const errIdx = phase === "error" ? Math.max(0, RANK[S.lastPhase] ?? 0) : -1;
  items.forEach((li, i) => {
    li.classList.toggle("done", phase !== "error" && i < r);
    li.classList.toggle("active", phase !== "error" && i === r);
    li.classList.toggle("error", phase === "error" && i === errIdx);
  });

  if (phase === "idle") {
    $("#countdown").textContent = "--:--:--";
    setProgress(0);
    $("#ringLabel").textContent = "待机";
    $("#ringValue").textContent = "0%";
    document.title = "LibSeat · 南大图书馆座位预约";
  } else if (phase === "done") {
    $("#countdown").textContent = "00:00:00";
    setProgress(100);
    $("#ringLabel").textContent = "完成";
    $("#ringValue").textContent = "100%";
  } else if (phase === "error") {
    $("#countdown").textContent = "--:--:--";
    $("#ringLabel").textContent = "失败";
    setTimeout(() => {
      if (S.phase === "error") document.title = "出错 · LibSeat";
    }, 0);
  } else {
    $("#ringLabel").textContent = meta.ring;
  }
}

function setProgress(pct) {
  pct = Math.min(100, Math.max(0, pct));
  $("#ring").style.setProperty("--p", pct.toFixed(1));
  $("#progressBar").style.width = pct.toFixed(1) + "%";
}

function ticker() {
  if (!S.countdownEnd) return;
  const rem = S.countdownEnd - Date.now() / 1000;
  $("#countdown").textContent = fmtHMS(rem);
  let pct = 0;
  if (S.countdownStart && S.countdownEnd > S.countdownStart) {
    pct = (1 - rem / (S.countdownEnd - S.countdownStart)) * 100;
  }
  setProgress(pct);
  $("#ringValue").textContent = Math.round(Math.min(100, Math.max(0, pct))) + "%";
  document.title = `${fmtHMS(rem)} · LibSeat`;
}

function setBusy(busy) {
  S.busy = busy;
  const lock = busy || loginRefreshBusy;
  $("#btnStart").disabled = lock;
  $("#btnNow").disabled = lock;
  $("#dryRunToggle").disabled = lock;
  $("#btnStop").disabled = !busy;
  $("#btnRefreshLibs").disabled = lock;
  $("#btnRules").disabled = lock;
  $("#libSelect").disabled = lock;
  $("#modeSelect").disabled = lock;
  $("#btnRefreshLogin").disabled = lock;
}

// ---------------------------------------------------------------- 登录 / 场馆

let loginRefreshBusy = false;

async function refreshLogin() {
  if (loginRefreshBusy) return;
  const ok = window.confirm(
    "将自动操作电脑版微信（短暂切到前台并点击），走官方入口刷新图书馆登录态。\n\n" +
    "约需 30–75 秒。期间请不要动鼠标和键盘，并保持电脑解锁、微信已登录。\n\n" +
    "现在开始？"
  );
  if (!ok) return;
  loginRefreshBusy = true;
  setBusy(S.busy);
  const btn = $("#btnRefreshLogin");
  const oldLabel = btn.textContent;
  btn.disabled = true;
  btn.textContent = "更新登录中…";
  toast("正在自动更新登录，请不要操作鼠标键盘…", "warn");
  try {
    const r = await api("/api/refresh_login", {});
    toast(r.message || "登录已更新", "ok");
    await checkLogin(true);
  // 登录有效后，座位图/场馆可能才刚能读取；重新拉一次让界面立即可用。
    try { await refreshLibs(); } catch (e) { /* 由已有提示展示 */ }
  } catch (e) {
    toast("更新登录失败：" + e.message, "error");
    await checkLogin(true);
  } finally {
    loginRefreshBusy = false;
    setBusy(S.busy);
    btn.disabled = false;
    btn.textContent = oldLabel;
  }
}

async function checkLogin(silent) {
  try {
    const r = await api("/api/check", {});
    if (r.login && r.login.ok) {
      $("#loginPill").classList.remove("bad");
      $("#loginPill").classList.add("ok");
      $("#loginText").textContent = `已登录 · ${r.login.name || ""}`;
      if (!silent) toast(`登录有效：${r.login.name || ""}`, "ok");
      return true;
    }
    $("#loginPill").classList.remove("ok");
    $("#loginPill").classList.add("bad");
    $("#loginText").textContent = "登录失效";
    toast("登录失效：" + (r.login && r.login.msg || "未知原因"), "error");
    return false;
  } catch (e) {
    toast(e.message, "error");
    return false;
  }
}

async function refreshLibs() {
  const r = await api("/api/libs", { mode: S.bookingMode });
  S.libs = r.libs || [];
  S.libsKey = S.bookingMode + "|" + S.libs.map((x) => `${x.lib_id}:${x.build_id ?? ""}:${x.seats_has ?? ""}`).join(",");
  renderLibs();
  if (S.libs.length) {
    toast(`已加载 ${S.libs.length} 个场馆`, "ok");
    if (r.warning) toast(r.warning, "warn");
    fetchLayout();
    fetchSeatMap(true);
  }
}

function renderLibs() {
  const sel = $("#libSelect");
  if (!S.libs.length) {
    sel.innerHTML = '<option value="">没有可用场馆</option>';
    return;
  }
  const want = S.selectedLibId || Number(S.cfg?.lib_id) || 0;
  const found = S.libs.some((x) => Number(x.lib_id) === Number(want));
  S.selectedLibId = found ? Number(want) : Number(S.libs[0].lib_id);
  sel.innerHTML = S.libs.map((x) => {
    const sub = x.seats_total ? ` · 余${x.seats_has ?? "-"}/${x.seats_total}` : "";
    const floor = x.lib_floor !== null && x.lib_floor !== undefined && x.lib_floor !== "" && !String(x.lib_name || "").includes(x.lib_floor)
      ? `(${x.lib_floor}F)` : "";
    const closed = x.is_open === false ? " [关闭]" : "";
    const group = x.campus_name ? `[${x.campus_name}] ` : x.group_name ? `[${x.group_name}] ` : "";
    return `<option value="${esc(x.lib_id)}">${esc(group)}${esc(x.lib_name)}${esc(floor)}${esc(closed)}${esc(sub)}</option>`;
  }).join("");
  sel.value = String(S.selectedLibId);
}

function currentLib() {
  return S.libs.find((x) => Number(x.lib_id) === Number(S.selectedLibId)) || null;
}

let layoutReq = 0;
async function fetchLayout() {
  const lib = currentLib();
  if (!lib || !S.hasCookie) return;
  const my = ++layoutReq;
  $("#seatStats").innerHTML = '<span class="stat muted">正在读取座位图…</span>';
  try {
    const r = await api("/api/layout", {
      lib_id: lib.lib_id, lib_type: lib.lib_type, seat_preferences: S.prefs,
      mode: S.bookingMode, build_id: lib.build_id || 0,
    });
    if (my !== layoutReq) return;
    const parts = [
      `<span class="stat"><b>${r.total ?? "?"}</b> 个座位</span>`,
      `<span class="stat ${r.candidates ? "ok" : "warn"}">命中 <b>${r.candidates ?? "?"}</b> 个候选</span>`,
    ];
    if (r.sample && r.sample.length) {
      parts.push(`<span class="stat muted">如 ${esc(r.sample.slice(0, 3).join("、"))}</span>`);
    }
    $("#seatStats").innerHTML = parts.join("");
  } catch (e) {
    if (my === layoutReq) {
      $("#seatStats").innerHTML = `<span class="stat warn">${esc(e.message)}</span>`;
    }
  }
}

async function loadRules() {
  const lib = currentLib();
  if (!lib) return toast("请先选择场馆", "warn");
  const box = $("#ruleSummary");
  box.classList.remove("hidden");
  box.textContent = "正在读取接口说明…";
  try {
    const r = await api("/api/rules", { lib_id: lib.lib_id });
    const x = r.rule || {};
    if (x.note) {
      const rows = [
        ["所属馆舍", x.campus_name || "—", ""],
        ["开放时间", x.open_time_str || "—", x.close_time_str || ""],
        ["次日预约", x.advance_booking || "—", ""],
        ["座位状态", x.seat_status || "—", ""],
        ["预约接口", x.reservation_api || "—", ""],
      ];
      box.innerHTML = rows.map(([k, a, b]) =>
        `<span><b>${esc(k)}</b>：${esc(a)}${b && b !== "—" ? ` – ${esc(b)}` : ""}</span>`
      ).join(" · ") + `<br><span class="muted">${esc(x.note)}</span>`;
      return;
    }
    const rows = [
      ["开放时间", x.open_time_str || x.open_time || "—", x.close_time_str || x.close_time || "—"],
      ["advance_booking", x.advance_booking ?? "—"],
      ["座位使用时长 lib_seat_ttl", x.lib_seat_ttl ?? "—"],
      ["暂离保留 lib_hold_ttl", x.lib_hold_ttl ?? "—"],
      ["验证/签到 lib_validate_time", x.lib_validate_time ?? "—"],
    ];
    box.innerHTML = rows.map(([k, a, b]) =>
      `<span><b>${esc(k)}</b>：${esc(a)}${b !== undefined && b !== "—" ? ` – ${esc(b)}` : ""}</span>`
    ).join(" · ") + '<br><span class="muted">这是接口返回的场馆规则原始字段，不等同于每日放号时刻；放号时间请以官方页面/公告为准。</span>';
  } catch (e) {
    box.textContent = "规则读取失败：" + e.message;
  }
}

// ---------------------------------------------------------------- 座位图

function axisIndex(values, maxGap) {
  const uniq = Array.from(new Set(values)).sort((a, b) => a - b);
  const map = new Map();
  let idx = 0;
  uniq.forEach((v, i) => {
    if (i > 0) {
      const d = Math.round(v - uniq[i - 1]);
      idx += Math.min(Math.max(d, 1), maxGap);
    }
    map.set(v, idx);
  });
  return { map, count: idx + 1 };
}

async function fetchSeatMap(quiet) {
  const lib = currentLib();
  const empty = $("#mapEmpty");
  const box = $("#seatMap");
  if (!lib) {
    S.map = null;
    S.mapSel = [];
    box.innerHTML = "";
    empty.textContent = "选择场馆后显示座位图";
    empty.classList.remove("hidden");
    return;
  }
  if (!S.hasCookie) {
    S.map = null;
    box.innerHTML = "";
    empty.textContent = "缺少登录态，请先点「更新登录」后再看实时座位";
    empty.classList.remove("hidden");
    return;
  }
  const my = ++S.mapReq;
  try {
    const r = await api("/api/seatmap", {
      lib_id: lib.lib_id, lib_type: lib.lib_type, build_id: lib.build_id || 0, mode: S.bookingMode,
    });
    if (my !== S.mapReq) return;
    S.map = r;
    const t = new Date().toLocaleTimeString("zh-CN", { hour12: false });
    $("#mapMeta").textContent = `余 ${r.seats_left} / ${r.total} · ${t}`;
    empty.classList.add("hidden");
    renderSeatMap();
  } catch (e) {
    if (my !== S.mapReq) return;
    S.map = null;
    S.mapSel = [];
    box.innerHTML = "";
    empty.textContent = "座位图加载失败：" + e.message;
    empty.classList.remove("hidden");
    $("#mapMeta").textContent = "";
    if (!quiet) toast(e.message, "error");
  }
}

function renderSeatMap() {
  const lay = S.map;
  const box = $("#seatMap");
  if (!lay) return;
  const all = (lay.seats || []).filter(
    (s) => Number.isFinite(Number(s.x)) && Number.isFinite(Number(s.y)));
  const seats = all.filter((s) => s.seat !== false && s.name !== "");
  const furns = all.filter((s) => s.seat === false);
  if (!seats.length) {
    box.innerHTML = "";
    $("#mapEmpty").textContent = "没有座位数据";
    $("#mapEmpty").classList.remove("hidden");
    return;
  }
  const frag = document.createDocumentFragment();
  const selNames = new Set(S.mapSel.map((x) => x.name));
  // 新版 /library-seat-design 给的是像素坐标与宽高，直接按比例绘制；
  // 旧版仍是稀疏网格坐标，沿用原来的行列压缩算法。
  const pixelMode = all.some((s) => s.width != null && s.height != null);
  let cell = 0, rowStep = 0, size = 0, xs = null, ys = null, scale = 1, pad = 22;
  if (pixelMode) {
    const maxW = Math.max(120, ...all.map((s) => Number(s.x) + Number(s.width || 40)));
    const maxH = Math.max(120, ...all.map((s) => Number(s.y) + Number(s.height || 40)));
    const avail = Math.max(320, $("#mapWrap").clientWidth - pad * 2 - 18);
    scale = Math.max(0.34, Math.min(1.05, avail / maxW));
    box.style.width = `${Math.ceil(maxW * scale + pad * 2)}px`;
    box.style.height = `${Math.ceil(maxH * scale + pad * 2)}px`;
    box.classList.add("pixel-map");
  } else {
    xs = axisIndex(all.map((s) => Number(s.x)), 3);
    ys = axisIndex(all.map((s) => Number(s.y)), 3);
    const avail = Math.max(320, $("#mapWrap").clientWidth - 22);
    cell = Math.max(16, Math.min(32, Math.floor(avail / xs.count)));
    rowStep = cell * 1.55;
    size = cell - 2;
    box.style.width = `${xs.count * cell}px`;
    box.style.height = `${ys.count * rowStep}px`;
    box.classList.remove("pixel-map");
  }

  for (const s of furns) {
    const d = document.createElement("i");
    d.className = `furn ${s.state || "bar"}`;
    if (pixelMode) {
      d.style.left = `${pad + Number(s.x) * scale}px`;
      d.style.top = `${pad + Number(s.y) * scale}px`;
      d.style.width = `${Math.max(3, Number(s.width || 40) * scale)}px`;
      d.style.height = `${Math.max(3, Number(s.height || 20) * scale)}px`;
      if (Number(s.rotation)) d.style.transform = `rotate(${Number(s.rotation)}deg)`;
    } else {
      const col = xs.map.get(Number(s.x));
      const row = ys.map.get(Number(s.y));
      const vertical = s.state === "entrance" && Number(s.x) === Number(lay.max_x ?? 1e9);
      if (vertical) {
        d.style.left = `${col * cell + cell * 0.3}px`;
        d.style.top = `${row * rowStep + 1}px`;
        d.style.width = `${Math.max(4, cell * 0.38)}px`;
        d.style.height = `${size}px`;
      } else {
        d.style.left = `${col * cell + 1}px`;
        d.style.top = `${row * rowStep + cell * 0.3}px`;
        d.style.width = `${size}px`;
        d.style.height = `${Math.max(5, cell * 0.45)}px`;
      }
    }
    frag.appendChild(d);
  }

  for (const s of seats) {
    const el = document.createElement("div");
    el.className = `seat ${s.state || "free"}`;
    if (selNames.has(s.name)) el.classList.add("selected");
    let boxW, boxH, fontSize;
    if (pixelMode) {
      boxW = Math.max(13, Number(s.width || 40) * scale);
      boxH = Math.max(13, Number(s.height || 40) * scale);
      el.style.left = `${pad + Number(s.x) * scale}px`;
      el.style.top = `${pad + Number(s.y) * scale}px`;
      el.style.width = `${boxW}px`;
      el.style.height = `${boxH}px`;
      if (Number(s.rotation)) el.style.transform = `rotate(${Number(s.rotation)}deg)`;
      fontSize = Math.max(7, Math.min(12, Math.floor(Math.min(boxW, boxH) * 0.44)));
    } else {
      const col = xs.map.get(Number(s.x));
      const row = ys.map.get(Number(s.y));
      boxW = boxH = size;
      el.style.left = `${col * cell + 1}px`;
      el.style.top = `${row * rowStep + 1}px`;
      el.style.width = `${size}px`;
      el.style.height = `${size}px`;
      fontSize = Math.max(7, Math.min(12, Math.floor(size * 0.46)));
    }
    el.dataset.name = s.name;
    el.dataset.key = s.key || "";
    const num = document.createElement("span");
    num.className = "num";
    num.textContent = s.name;
    num.style.fontSize = `${fontSize}px`;
    el.appendChild(num);
    const order = S.mapSel.findIndex((x) => x.name === s.name);
    if (order >= 0) {
      const b = document.createElement("i");
      b.className = "order";
      b.textContent = String(order + 1);
      el.appendChild(b);
    }
    frag.appendChild(el);
  }
  box.innerHTML = "";
  box.appendChild(frag);
  updatePickedBar();
}

function updatePickedBar() {
  const n = S.mapSel.length;
  $("#pickedText").textContent = n
    ? `已选 ${n} 个（本次作为 1 组）：${S.mapSel.map((x) => x.name).join(" → ")}`
    : "未选座位";
  $("#btnAddPicked").disabled = n === 0;
  $("#btnClearPicked").disabled = n === 0;
}

function seatPreferenceCount() {
  return S.prefs.reduce((n, p) => n + (p.mode === "names" && Array.isArray(p.values) ? p.values.length : 0), 0);
}

function ensureAttemptsForSeats() {
  const total = seatPreferenceCount();
  const input = $("#attemptsInput");
  if ((Number(input.value) || 0) < total) input.value = Math.min(30, total);
}

function hasSeatPreference(name) {
  return S.prefs.some((p) => p.mode === "names" && Array.isArray(p.values) && p.values.includes(String(name)));
}

function onMapClick(e) {
  const el = e.target.closest(".seat");
  if (!el || !el.dataset.name) return;
  if (!el.classList.contains("free") && !el.classList.contains("selected")) return;
  const name = el.dataset.name;
  const idx = S.mapSel.findIndex((x) => x.name === name);
  if (idx >= 0) {
    S.mapSel.splice(idx, 1);
  } else {
    if (hasSeatPreference(name)) return toast("该座位已在座位偏好中", "warn");
    const existing = seatPreferenceCount();
    if (existing >= 30) return toast("座位偏好合计最多 30 个座位，已加满", "warn");
    if (existing + S.mapSel.length >= 30) {
      return toast(`本次已选满剩余的 ${30 - existing} 个名额；请先加入本组`, "warn");
    }
    // 本次可继续点选多个座位；点「加入座位偏好」时整批作为一组成一项。
    S.mapSel.push({ name, key: el.dataset.key || "" });
  }
  syncMapSelection();
  updatePickedBar();
}

// 只改选中态，不重建座位图：连续快点也不会因为 DOM 被替换而丢点击
function syncMapSelection() {
  const sel = new Map(S.mapSel.map((x, i) => [x.name, i + 1]));
  for (const el of document.querySelectorAll("#seatMap .seat")) {
    const order = sel.get(el.dataset.name);
    el.classList.toggle("selected", order !== undefined);
    let badge = el.querySelector(".order");
    if (order === undefined) {
      if (badge) badge.remove();
      continue;
    }
    if (!badge) {
      badge = document.createElement("i");
      badge.className = "order";
      el.appendChild(badge);
    }
    badge.textContent = String(order);
  }
}

function addPickedToPrefs() {
  if (!S.mapSel.length) return;
  const vals = S.mapSel.map((x) => x.name);
  const existing = seatPreferenceCount();
  const room = Math.max(0, 30 - existing);
  const add = vals.filter((v) => !hasSeatPreference(v));
  if (!add.length) return toast("该座位已在座位偏好中", "warn");
  if (add.length > room) {
    return toast(`指定座位合计最多 30 个，当前还可添加 ${room} 个，请减少本次选择`, "warn");
  }
  // 本次选中的全部座位作为一组，保留组内点选顺序；追加到「任意座位」兜底之前。
  let at = S.prefs.findIndex((p) => p.mode === "any");
  if (at < 0) at = S.prefs.length;
  S.prefs.splice(at, 0, { mode: "names", values: add });
  const total = seatPreferenceCount();
  const groups = S.prefs.filter((p) => p.mode === "names").length;
  // 让「最多尝试」至少覆盖全部已加入的优先座位（最大 30）。
  ensureAttemptsForSeats();
  S.mapSel = [];
  renderPrefs();
  saveConfig();
  fetchLayout();
  renderSeatMap();
  toast(`已加入 1 组（${add.length} 个座位），共 ${total}/30 个座位、${groups} 组`, "ok");
}

// ---------------------------------------------------------------- 偏好

function normalizePrefs(p) {
  if (!Array.isArray(p)) return [];
  const out = [];
  for (const x of p) {
    if (!x || !x.mode) continue;
    if (x.mode === "names") {
      const vals = (Array.isArray(x.values) ? x.values : [x.values])
        .map((v) => String(v).trim()).filter(Boolean);
      if (vals.length) out.push({ mode: "names", values: vals });
    } else if (x.mode === "regex" && x.pattern) {
      out.push({ mode: "regex", pattern: String(x.pattern) });
    } else if (x.mode === "any") {
      out.push({ mode: "any" });
    }
  }
  return out;
}

function renderPrefs() {
  const list = $("#prefList");
  list.innerHTML = "";
  S.prefs.forEach((p, i) => {
    const li = document.createElement("li");
    li.className = "pref-item";
    const badge = p.mode === "names" ? `指定 ${p.values.length} 个` : p.mode === "regex" ? "区域" : "任意";
    const text = p.mode === "names" ? p.values.join(" → ")
      : p.mode === "regex" ? p.pattern : "任意座位";
    li.innerHTML = `
      <span class="pref-index">${i + 1}</span>
      <span class="pref-badge ${p.mode}">${badge}</span>
      <span class="pref-body">${esc(text)}</span>
      <span class="pref-actions">
        <button class="mini-btn" data-act="up" data-i="${i}" ${i === 0 ? "disabled" : ""} title="上移">↑</button>
        <button class="mini-btn" data-act="down" data-i="${i}" ${i === S.prefs.length - 1 ? "disabled" : ""} title="下移">↓</button>
        <button class="mini-btn del" data-act="del" data-i="${i}" title="删除">×</button>
      </span>`;
    list.appendChild(li);
  });
  $("#prefEmpty").classList.toggle("hidden", S.prefs.length > 0);
  const groups = S.prefs.filter((p) => p.mode === "names").length;
  $("#prefCount").textContent = `指定座位 ${seatPreferenceCount()}/30 个（${groups} 组）`;
}

function openPrefModal() {
  S.prefMode = "names";
  $("#prefInput").value = "";
  syncPrefModal();
  $("#prefBackdrop").classList.remove("hidden");
  setTimeout(() => $("#prefInput").focus(), 50);
}

function syncPrefModal() {
  document.querySelectorAll("#prefModeSeg button").forEach((b) => {
    b.classList.toggle("active", b.dataset.mode === S.prefMode);
  });
  const any = S.prefMode === "any";
  $("#prefInputWrap").classList.toggle("hidden", any);
  if (S.prefMode === "names") {
    $("#prefInputLabel").textContent = "座位名称";
    $("#prefInput").placeholder = "例如：237, 240, 238";
    $("#prefHint").textContent = "与座位图上的名称一致；多个用逗号或空格分隔。一次提交作为 1 组，组内按输入顺序尝试，合计最多 30 个座位。";
  } else if (S.prefMode === "regex") {
    $("#prefInputLabel").textContent = "区域匹配规则（正则）";
    $("#prefInput").placeholder = "例如：^A区-";
    $("#prefHint").textContent = "对座位名称做正则匹配，^A区- 表示 A 区所有座位。";
  }
}

function savePrefModal() {
  const mode = S.prefMode;
  if (mode === "any") {
    S.prefs.push({ mode: "any" });
  } else if (mode === "names") {
    const parts = $("#prefInput").value.split(/[,，\s]+/).map((s) => s.trim()).filter(Boolean);
    const vals = parts.filter((v, i) => parts.indexOf(v) === i);
    if (!vals.length) return toast("请输入座位名称", "warn");
    const existing = seatPreferenceCount();
    const room = Math.max(0, 30 - existing);
    const add = vals.filter((v) => !hasSeatPreference(v));
    if (!add.length) return toast("输入的座位都已在座位偏好中", "warn");
    if (add.length > room) return toast(`指定座位合计最多 30 个，当前还可添加 ${room} 个`, "warn");
    // 一次提交作为一组，保留座位在输入中的顺序。
    S.prefs.push({ mode: "names", values: add });
    ensureAttemptsForSeats();
    const groups = S.prefs.filter((p) => p.mode === "names").length;
    toast(`已加入 1 组（${add.length} 个座位），共 ${seatPreferenceCount()}/30 个座位、${groups} 组`, "ok");
  } else {
    const pat = $("#prefInput").value.trim();
    if (!pat) return toast("请输入匹配规则", "warn");
    try { new RegExp(pat); } catch (e) { return toast("正则表达式无效", "error"); }
    S.prefs.push({ mode: "regex", pattern: pat });
  }
  $("#prefBackdrop").classList.add("hidden");
  renderPrefs();
  saveConfig();
  fetchLayout();
}

// ---------------------------------------------------------------- 保存 / 启动

let saveTimer = null;
function numInput(sel, fallback) {
  const raw = $(sel).value;
  const v = raw === "" ? NaN : Number(raw);
  return Number.isFinite(v) ? v : fallback;
}

function saveConfig() {
  clearTimeout(saveTimer);
  saveTimer = setTimeout(async () => {
    const lib = currentLib();
    try {
      const isTomorrow = S.bookingMode === "tomorrow";
      const payload = {
        booking_mode: S.bookingMode,
        seat_preferences: S.prefs,
        max_attempts: numInput("#attemptsInput", 10),
        lib_id: S.selectedLibId || 0,
        lib_type: lib ? lib.lib_type : Number(S.cfg?.lib_type || 0),
        build_id: lib ? (lib.build_id || 0) : Number(S.cfg?.build_id || 0),
      };
      if (isTomorrow) {
        payload.tomorrow_trigger_time = $("#timeInput").value || "17:00:00";
        payload.tomorrow_advance_ms = numInput("#advanceInput", 0);
      } else {
        payload.trigger_time = $("#timeInput").value || "07:45:00";
        payload.advance_ms = numInput("#advanceInput", 120);
      }
      const r = await api("/api/config", payload);
      S.cfg = r.config;
    } catch (e) { /* 静默 */ }
  }, 400);
}

async function start(now) {
  const lib = currentLib();
  if (!lib) return toast("请先选择场馆，必要时点「刷新场馆」", "warn");
  if (!S.prefs.length) return toast("请至少添加一个座位偏好", "warn");
  if (!S.hasCookie) return toast("缺少登录态，请先点「更新登录」", "error");
  const dryRun = !!$("#dryRunToggle").checked;
  const isTomorrow = S.bookingMode === "tomorrow";
  const payload = {
    mode: S.bookingMode,
    time: $("#timeInput").value || (isTomorrow ? "17:00:00" : "07:45:00"),
    now: !!now,
    dry_run: dryRun,
    lib_id: lib.lib_id,
    lib_type: lib.lib_type,
    build_id: lib.build_id || 0,
    advance_ms: numInput("#advanceInput", isTomorrow ? 0 : 120),
    max_attempts: numInput("#attemptsInput", 10),
    prefetch_seconds: Number(S.cfg?.prefetch_seconds ?? 90),
    seat_preferences: S.prefs,
  };
  try {
    await api("/api/start", payload);
    toast(dryRun ? (now ? "已开始演练（不提交）" : "已开始定时演练（不提交）")
      : (isTomorrow ? (now ? "已开始明日立即尝试" : "已开始等待 17:00 明日预约")
        : (now ? "已开始立即尝试" : "已开始等待")), "ok");
    S.lastPhase = "checking";
  } catch (e) {
    toast(e.message, "error");
  }
}

async function stop() {
  try {
    await api("/api/stop", {});
    toast("已发送停止请求", "warn");
  } catch (e) {
    toast(e.message, "error");
  }
}

// ---------------------------------------------------------------- 结果 / 历史 / 日志

function renderResult(res) {
  const card = $("#resultCard");
  if (!res) { card.classList.add("hidden"); S.resultKey = ""; return; }
  const key = `${res.at}|${res.ok}|${res.message}|${res.seat}`;
  if (key === S.resultKey) return;
  S.resultKey = key;
  card.classList.remove("hidden");
  card.classList.toggle("bad", !res.ok);
  $("#resultIcon").textContent = res.ok ? "✓" : "!";
  $("#resultTitle").textContent = res.dry_run
    ? (res.ok ? "演练完成（未提交）" : res.reason === "stopped" ? "演练已停止" : "演练未成功（未提交）")
    : res.ok ? (res.reason === "already" ? "次日已有预约" : "抢座成功")
      : res.reason === "stopped" ? "已停止"
      : res.reason === "captcha" ? "需要验证码"
      : res.reason === "cookie" ? "登录已失效"
      : res.reason === "queue" ? "排队未成功"
      : res.reason === "network" ? "网络异常"
      : res.reason === "error" ? "出错了"
      : "未抢到";
  $("#resultTime").textContent = res.at || "";
  $("#resultSeat").textContent = res.seat || (res.reason === "no_seat" ? "无可用座位" : "—");
  $("#resultMsg").textContent = res.message || "";
}

function renderHistory(list) {
  const key = JSON.stringify(list.slice(0, 6).map((x) => [x.time, x.ok, x.seat, x.message]));
  if (key === S.historyKey) return;
  S.historyKey = key;
  const ul = $("#historyList");
  ul.innerHTML = list.slice(0, 6).map((x) => `
    <li>
      <span class="h-dot ${x.ok ? "ok" : ""}"></span>
      <span class="h-seat">${esc(x.seat || (x.ok ? "成功" : "失败"))}</span>
      <span class="muted">${esc(x.ok ? "已预约" : x.message || "")}</span>
      <span class="h-time">${esc(x.time)}</span>
    </li>`).join("");
  $("#historyEmpty").classList.toggle("hidden", list.length > 0);
}

function appendLogs(items) {
  if (!items.length) return;
  const box = $("#logs");
  const nearBottom = box.scrollTop + box.clientHeight >= box.scrollHeight - 30;
  for (const it of items) {
    if (it.seq !== undefined) {
      if (it.seq <= S.logSeq) continue;
      S.logSeq = it.seq;
    }
    const div = document.createElement("div");
    let lv = it.level || "info";
    if (lv === "critical") lv = "error";
    div.className = "ln " + lv;
    div.innerHTML = `<span class="t">${esc(it.t)}</span>${esc(it.msg)}`;
    box.appendChild(div);
  }
  while (box.children.length > 400) box.removeChild(box.firstChild);
  if (nearBottom) box.scrollTop = box.scrollHeight;
}

// ---------------------------------------------------------------- 设置

function toDatetimeLocal(value) {
  if (value === null || value === undefined || value === "") return "";
  const raw = String(value).trim();
  const d = /^\d+(\.\d+)?$/.test(raw) ? new Date(Number(raw) * 1000) : new Date(raw);
  if (Number.isNaN(d.getTime())) return "";
  const p = (n) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}T${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`;
}

function openSettings() {
  $("#pushToken").value = S.cfg?.pushplus_token || "";
  $("#wecomHook").value = S.cfg?.wecom_webhook || "";
  $("#cookieExpiresInput").value = toDatetimeLocal(S.cfg?.cookie_expires_at);
  $("#settingsBackdrop").classList.remove("hidden");
}

async function saveSettings() {
  try {
    const localExp = $("#cookieExpiresInput").value;
    let expiresValue = "";
    if (localExp) {
      const ts = new Date(localExp).getTime();
      if (!Number.isFinite(ts)) return toast("到期时刻格式无效", "error");
      expiresValue = String(Math.floor(ts / 1000));
    }
    const r = await api("/api/config", {
      pushplus_token: $("#pushToken").value.trim(),
      wecom_webhook: $("#wecomHook").value.trim(),
      cookie_expires_at: expiresValue,
    });
    S.cfg = r.config;
    $("#cookieExpiresInput").value = toDatetimeLocal(S.cfg.cookie_expires_at);
    $("#settingsBackdrop").classList.add("hidden");
    toast("设置已保存", "ok");
  } catch (e) {
    toast(e.message, "error");
  }
}

async function testPush() {
  try {
    const r = await api("/api/config", {
      pushplus_token: $("#pushToken").value.trim(),
      wecom_webhook: $("#wecomHook").value.trim(),
    });
    S.cfg = r.config;
    await api("/api/push/test", {});
    toast("已发送测试推送，请查看微信", "ok");
  } catch (e) {
    toast(e.message, "error");
  }
}

let quitArmed = false;
let quitTimer = null;

function bindQuit() {
  const btn = $("#btnQuit");
  btn.addEventListener("click", async () => {
    if (!quitArmed) {
      quitArmed = true;
      btn.classList.add("armed");
      btn.textContent = "再点一次确认退出";
      clearTimeout(quitTimer);
      quitTimer = setTimeout(() => {
        quitArmed = false;
        btn.classList.remove("armed");
        btn.textContent = "退出程序";
      }, 3000);
      return;
    }
    clearTimeout(quitTimer);
    btn.disabled = true;
    btn.textContent = "正在退出…";
    try {
      await api("/api/quit", {});
      document.body.innerHTML = '<div class="bye">LibSeat 已退出，可以关闭此页面。</div>';
    } catch (e) {
      btn.disabled = false;
      btn.textContent = "退出程序";
      quitArmed = false;
      btn.classList.remove("armed");
      toast("退出失败：" + e.message, "error");
    }
  });
}

// ---------------------------------------------------------------- 事件

function bindEvents() {
  $("#loginPill").addEventListener("click", () => checkLogin(false));
  $("#btnSettings").addEventListener("click", openSettings);
  $("#btnDismissBanner").addEventListener("click", () => {
    S.dismissedBanner = true;
    $("#cookieBanner").classList.add("hidden");
  });

  $("#btnRefreshLibs").addEventListener("click", () => {
    refreshLibs().catch((e) => toast(e.message, "error"));
  });
  $("#btnRules").addEventListener("click", loadRules);
  $("#btnRefreshLogin").addEventListener("click", refreshLogin);
  $("#modeSelect").addEventListener("change", (e) => {
    S.bookingMode = e.target.value === "today" ? "today" : "tomorrow";
    S.mapSel = [];
    S.map = null;
    S.libsKey = "";
    $("#ruleSummary").classList.add("hidden");
    loadModeInputs();
    updateModeUi();
    saveConfig();
    refreshLibs().catch((err) => toast(err.message, "error"));
  });
  $("#libSelect").addEventListener("change", (e) => {
    S.selectedLibId = Number(e.target.value) || 0;
    S.mapSel = [];
    $("#ruleSummary").classList.add("hidden");
    saveConfig();
    fetchLayout();
    fetchSeatMap(true);
  });

  $("#seatMap").addEventListener("click", onMapClick);
  $("#btnAddPicked").addEventListener("click", addPickedToPrefs);
  $("#btnClearPicked").addEventListener("click", () => {
    S.mapSel = [];
    if (S.map) renderSeatMap(); else updatePickedBar();
  });
  $("#btnRefreshMap").addEventListener("click", () => fetchSeatMap(false));

  $("#btnStart").addEventListener("click", () => start(false));
  $("#btnNow").addEventListener("click", () => start(true));
  $("#btnStop").addEventListener("click", stop);

  $("#btnAddPref").addEventListener("click", openPrefModal);
  $("#btnCancelPref").addEventListener("click", () => $("#prefBackdrop").classList.add("hidden"));
  $("#btnSavePref").addEventListener("click", savePrefModal);

  document.querySelectorAll("#prefModeSeg button").forEach((b) => {
    b.addEventListener("click", () => {
      S.prefMode = b.dataset.mode;
      syncPrefModal();
    });
  });

  $("#prefList").addEventListener("click", (e) => {
    const btn = e.target.closest("button[data-act]");
    if (!btn) return;
    const i = Number(btn.dataset.i);
    const act = btn.dataset.act;
    if (act === "up" && i > 0) [S.prefs[i - 1], S.prefs[i]] = [S.prefs[i], S.prefs[i - 1]];
    else if (act === "down" && i < S.prefs.length - 1) [S.prefs[i + 1], S.prefs[i]] = [S.prefs[i], S.prefs[i + 1]];
    else if (act === "del") S.prefs.splice(i, 1);
    renderPrefs();
    saveConfig();
    fetchLayout();
  });

  ["#timeInput", "#advanceInput", "#attemptsInput"].forEach((sel) => {
    $(sel).addEventListener("change", saveConfig);
  });

  $("#btnClearLogs").addEventListener("click", () => { $("#logs").innerHTML = ""; });

  $("#btnCancelSettings").addEventListener("click", () => $("#settingsBackdrop").classList.add("hidden"));
  $("#btnSaveSettings").addEventListener("click", saveSettings);
  $("#btnTestPush").addEventListener("click", testPush);
  $("#btnCheckLogin").addEventListener("click", () => checkLogin(false));
  bindQuit();

  // 点击遮罩关闭弹窗
  [["#prefBackdrop", "#btnCancelPref"], ["#settingsBackdrop", "#btnCancelSettings"]].forEach(([bd]) => {
    $(bd).addEventListener("click", (e) => {
      if (e.target === $(bd)) $(bd).classList.add("hidden");
    });
  });
}

boot();
