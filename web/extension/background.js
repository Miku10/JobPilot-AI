// 后台:负责注入内容脚本、向"可配置的同步地址"提交数据。
// 约束:只提交页面可见文字与站点名称;不读取 Cookie/存储;地址与令牌都由用户配置。

const DEFAULTS = {
  endpoint: "http://127.0.0.1:8000",   // 可改成 http://192.168.66.130:8000 等
  token: "",
};

// 站点名称映射:命中则用中文名,否则用域名本身(用户可在弹窗里改)
const SITE_NAMES = [
  [/zhipin\.com$/i, "BOSS直聘"],
  [/zhaopin\.com$/i, "智联招聘"],
  [/yupao(jz)?\.com$/i, "鱼泡直聘"],
  [/liepin\.com$/i, "猎聘"],
  [/lagou\.com$/i, "拉勾"],
  [/58\.com$/i, "58同城"],
  [/ganji\.com$/i, "赶集网"],
  [/job\.mohrss\.gov\.cn$/i, "中国公共招聘网"],
];

function siteNameFor(host) {
  const h = (host || "").toLowerCase();
  for (const [re, name] of SITE_NAMES) if (re.test(h)) return name;
  return h || "未知站点";
}

async function getConfig() {
  const cfg = await chrome.storage.sync.get(DEFAULTS);
  return { ...DEFAULTS, ...cfg };
}

chrome.runtime.onMessage.addListener((msg, sender, sendResponse) => {
  if (msg && msg.type === "capture") {
    capture(msg.tabId, msg.siteName).then(sendResponse).catch((e) =>
      sendResponse({ ok: false, error: String(e && e.message || e) }));
    return true;   // 异步响应
  }
  if (msg && msg.type === "probe") {
    probe(msg.tabId).then(sendResponse).catch((e) =>
      sendResponse({ ok: false, error: String(e && e.message || e) }));
    return true;
  }
});

async function probe(tabId) {
  const res = await runInPage(tabId);
  if (!res || !res.ok) return { ok: false, error: (res && res.error) || "无法读取页面" };
  return { ok: true, host: res.host, siteName: siteNameFor(res.host), length: res.length,
           title: res.title, url: res.url, links: (res.links || []).length,
           scoped: !!res.scoped, scopeLen: res.scopeLen || 0,
           candidates: res.candidates || [], fields: res.fields || {} };
}

async function runInPage(tabId) {
  try {
    const [injected] = await chrome.scripting.executeScript({
      target: { tabId },
      files: ["content.js"],
    });
    return injected && injected.result;
  } catch (e) {
    return { ok: false, error: "无法在此页面运行(可能是 chrome:// 或商店页):" + e.message };
  }
}

async function capture(tabId, siteNameOverride) {
  const cfg = await getConfig();
  if (!cfg.token) return { ok: false, error: "还没配置采集令牌:点插件图标→设置,粘贴 JobPilot 的令牌" };

  const page = await runInPage(tabId);
  if (!page || !page.ok) return { ok: false, error: (page && page.error) || "无法读取页面" };
  if ((page.length || 0) < 20) {
    return { ok: false, error: "页面正文太短,请在岗位详情页点击采集" };
  }

  const siteName = (siteNameOverride || "").trim() || siteNameFor(page.host);
  const body = JSON.stringify({
    token: cfg.token,
    page_url: page.url,
    page_title: page.title,
    text: page.text,
    attested: true,
    client: "extension",       // 标记采集客户端
    site_name: siteName,       // 用户可改的站点名称,用于来源标记
    page_fields: page.fields || {},   // 详情区读到的标题/公司/薪资/城市
    scoped: !!page.scoped,            // 是否成功锁定详情区(左列表右详情同屏时很关键)
  });

  const base = String(cfg.endpoint || "").replace(/\/+$/, "");
  let resp;
  try {
    resp = await fetch(base + "/api/v1/capture", {
      method: "POST",
      headers: { "Content-Type": "text/plain;charset=UTF-8" },
      credentials: "omit",     // 绝不附带任何 Cookie
      body,
    });
  } catch (e) {
    return { ok: false, error: `连不上 ${base}(${e.message})。检查同步地址与服务状态。` };
  }

  let data = {};
  try { data = await resp.json(); } catch (e) { data = { message: resp.statusText }; }
  const d = (data && data.detail && typeof data.detail === "object") ? data.detail : data;
  if (resp.status === 200 && d && d.ok) {
    return { ok: true, job: d, siteName };
  }
  if (resp.status === 401) return { ok: false, error: "采集令牌无效:请在设置里重新粘贴" };
  return { ok: false, error: (d && d.message) || `HTTP ${resp.status}` };
}

// ── 采集会话:用户点「开始旁听」后,才缓冲页面**自己收到**的岗位接口数据 ──
// 不构造请求、不改请求头、不读 Cookie。数据是服务端返回给该页面并正在展示的。
//
// 关键(MV3 生命周期,参考 JobCopilot 的做法):Service Worker 在约 30s 空闲后
// 会被 Chrome 回收,模块级变量随之清零。此前 arm/buffer/seen 只存在于内存,于是
// 「点了开始旁听 → 等页面加载/用户读弹窗 → SW 被回收 → arm 变 null
// → 之后拦截到的数据全被当成未旁听直接丢弃」。
// 这是"拦截器送来了数据却一条都没入库"的一条独立成因,与正则无关。
// 因此:会话状态持久化到 storage,并在每次处理消息前先回灌。
let arm = null;
let buffer = [];
// total = 拦截器看到的响应数;hit = 命中岗位接口的响应数;matched = 真解析出岗位的响应数。
// hooked/relays 是"钩子是否装上"的独立证据:此前只有 total,为 0 时无法判断是没注入
// 还是页面没发匹配请求,排查来回多花了两轮。
let seen = { total: 0, hit: 0, matched: 0, jobs: 0, hooked: 0, relays: 0,
             hookedHref: "", lastUrl: "", lastAt: 0 };
let hydrated = false;

const STATE_KEY = "jp_collect_state";
const ARM_TTL_MS = 30 * 60 * 1000;   // 旁听最长 30 分钟,超时自动收

function freshSeen() {
  return { total: 0, hit: 0, matched: 0, jobs: 0, hooked: 0, relays: 0,
           hookedHref: "", lastUrl: "", lastAt: 0 };
}

async function persist() {
  const snap = { arm, seen, buffer: buffer.slice(0, 300), saved_at: Date.now() };
  try {
    await chrome.storage.session.set({ [STATE_KEY]: snap });
  } catch (e) {
    // session 不可用时退回 local(仍然只存岗位字段,不存任何页面凭证)
    try { await chrome.storage.local.set({ [STATE_KEY]: snap }); } catch (e2) { /* 忽略 */ }
  }
}

async function hydrate() {
  if (hydrated) return;
  hydrated = true;
  let snap = null;
  try {
    snap = (await chrome.storage.session.get(STATE_KEY))[STATE_KEY];
    if (!snap) snap = (await chrome.storage.local.get(STATE_KEY))[STATE_KEY];
  } catch (e) { /* 没有快照就当全新 */ }
  if (!snap) return;
  seen = Object.assign(freshSeen(), snap.seen || {});
  buffer = Array.isArray(snap.buffer) ? snap.buffer : [];
  arm = snap.arm || null;
  if (arm) delete arm.error;      // 上一次 SW 生命周期里的错误不该继续显示
  if (arm && Date.now() - (arm.started || 0) > ARM_TTL_MS) {
    await flush();
    arm = null;
  }
}

async function clearState() {
  try {
    await chrome.storage.session.remove(STATE_KEY);
    await chrome.storage.local.remove(STATE_KEY);
  } catch (e) { /* 忽略 */ }
}

const ALIASES = {
  job_id: ["encryptJobId", "jobId", "id", "positionId"],
  title: ["jobName", "title", "positionName", "jobTitle"],
  salary: ["salaryDesc", "salary", "salaryStr", "wage"],
  company: ["brandName", "companyName", "company", "orgName"],
  city: ["cityName", "city", "workCity"],
  district: ["areaDistrict", "areaName", "districtName"],
  experience: ["jobExperience", "experienceName"],
  degree: ["jobDegree", "degreeName"],
  labels: ["jobLabels", "tags", "skills"],
  stage: ["brandStageName", "financeStage"],
  industry: ["brandIndustry", "industryName"],
  scale: ["brandScaleName", "companySize"],
  desc: ["jobDescription", "description", "jobDesc"],
};

// 明确不上报的字段:招聘者身份与凭证类
const DROP = ["bossName", "encryptBossId", "securityId", "lid", "bossAvatar", "contact"];

function pick(raw) {
  const rec = {};
  for (const [field, keys] of Object.entries(ALIASES)) {
    for (const k of keys) {
      const v = raw[k];
      if (v === undefined || v === null || v === "") continue;
      rec[field] = Array.isArray(v) ? v.slice(0, 12).join("、") : String(v).slice(0, 1200);
      break;
    }
  }
  DROP.forEach((k) => delete rec[k]);
  return rec;
}

function extractJobs(obj) {
  const lists = [];
  (function walk(node, depth) {
    if (depth > 4 || !node) return;
    if (Array.isArray(node)) {
      if (node.length && node.every((x) => x && typeof x === "object")) lists.push(node);
      node.slice(0, 4).forEach((v) => walk(v, depth + 1));
      return;
    }
    if (typeof node === "object") Object.values(node).forEach((v) => walk(v, depth + 1));
  })(obj, 0);
  const out = [];
  for (const list of lists) {
    for (const raw of list) {
      if (!raw || typeof raw !== "object") continue;
      const rec = pick(raw);
      if (rec.title) out.push(rec);
    }
    if (out.length >= 60) break;
  }
  return out;
}

async function flush() {
  if (!buffer.length || !arm) return 0;
  const cfg = await getConfig();
  if (!cfg.token) return 0;
  const items = buffer.splice(0, buffer.length);
  const base = String(cfg.endpoint || "").replace(/\/+$/, "");
  try {
    const r = await fetch(base + "/api/v1/capture/api", {
      method: "POST",
      headers: { "Content-Type": "text/plain;charset=UTF-8" },
      credentials: "omit",     // 绝不附带任何 Cookie
      body: JSON.stringify({ token: cfg.token, client: "extension", platform: arm.platform,
                             site_name: arm.siteName, records: items }),
    });
    const d = await r.json().catch(() => ({}));
    arm.count += (d && (d.imported || d.collected)) || 0;
    arm.lastError = null;
    await persist();
    return items.length;
  } catch (e) {
    // 失败要把数据放回去,否则这一批就静默消失了
    buffer.unshift(...items);
    arm.lastError = String(e && e.message || e).slice(0, 160);
    await persist();
    return 0;
  }
}

let persistTimer = null;
function schedulePersist() {
  if (persistTimer) return;
  persistTimer = setTimeout(async () => {
    persistTimer = null;
    try { await persist(); } catch (e) { /* 忽略 */ }
  }, 700);
}

function handleEvent(msg) {
  const kind = String(msg.kind || "resp");
  if (kind === "hook") {
    seen.hooked += 1;
    seen.hookedHref = String(msg.href || "").slice(0, 200);
    schedulePersist();
    return { ok: true, hooked: true };
  }
  if (kind === "relay") {
    seen.relays += 1;
    schedulePersist();
    return { ok: true };
  }
  seen.total += 1;
  if (msg.hit) seen.hit += 1;
  seen.lastUrl = String(msg.url || "").slice(0, 160);
  seen.lastAt = Date.now();
  const recs = extractJobs(msg.json);
  if (recs.length) { seen.matched += 1; seen.jobs += recs.length; }
  if (recs.length && arm) {
    buffer.push(...recs);
    if (buffer.length >= 30) flush();
    else schedulePersist();
  } else {
    schedulePersist();
  }
  return { ok: true, armed: !!arm, buffered: buffer.length };
}

chrome.runtime.onMessage.addListener((msg, sender, sendResponse) => {
  if (!msg) return;
  // 本监听器只接管采集会话相关消息;其余(capture/probe)交给上面那个监听器。
  // 若在这里对未知类型也回一句,会把「采集当前页」的响应抢掉。
  const mine = ["jp_evt", "api_payload", "arm", "disarm", "status"];
  if (!mine.includes(msg.type)) return;
  (async () => {
    await hydrate();
    if (msg.type === "jp_evt" || msg.type === "api_payload") {
      sendResponse(handleEvent(msg));
      return;
    }
    if (msg.type === "arm") {
      arm = { platform: msg.platform || "boss", siteName: msg.siteName || "",
              started: Date.now(), count: 0 };
      buffer = [];
      seen = freshSeen();
      // 钩子来自 manifest 的静态 content_scripts(world:MAIN),
      // 但必须重载一次页面:保证钩子比页面自己的首次接口请求更早装上。
      // 不用 chrome.scripting.registerContentScripts 动态注册 ——
      // 那要求 hosts 授权,而插件只申请了 127.0.0.1,会静默失败。
      if (msg.tabId) {
        chrome.tabs.reload(msg.tabId, { bypassCache: true }).catch((e) => {
          arm.error = "无法重载页面:" + (e && e.message || e);
        });
      } else {
        arm.error = "读不到当前标签页,请在本页重新点击";
      }
      await persist();
      sendResponse({ ok: true });
      return;
    }
    if (msg.type === "disarm") {
      const n = await flush();
      const c = arm ? arm.count : 0;
      arm = null;
      buffer = [];
      await persist();
      await clearState();
      sendResponse({ ok: true, flushed: n, imported: c });
      return;
    }
    if (msg.type === "status") {
      sendResponse({ ok: true, armed: !!arm, buffered: buffer.length, seen,
                     error: arm && (arm.error || arm.lastError),
                     platform: arm && arm.platform, siteName: arm && arm.siteName,
                     count: arm ? arm.count : 0 });
      return;
    }
  })().catch((e) => {
    try { sendResponse({ ok: false, error: String(e && e.message || e) }); } catch (e2) { /* 忽略 */ }
  });
  return true;   // 异步响应
});

// 周期上报:SW 被回收后 setInterval 会失效,alarms 能在唤醒后继续触发。
try {
  chrome.alarms.create("jp-flush", { periodInMinutes: 1 });
  chrome.alarms.onAlarm.addListener(async (a) => {
    if (!a || a.name !== "jp-flush") return;
    await hydrate();
    if (buffer.length) await flush();
  });
} catch (e) { /* 无 alarms 权限时退回定时器 */ }
setInterval(() => { if (buffer.length) flush(); }, 6000);
