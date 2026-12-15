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
           // descLen / descDiag 必须透传:此前 probe 手工拼返回值时把它们漏掉了,
           // 弹窗于是永远显示「职位描述:0 字」,而 content.js 实际可能已经取到 ——
           // 这个假信号让我连续两轮去改本来已经正确的提取逻辑。
           descLen: res.descLen || 0, descDiag: res.descDiag || null,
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

const PLATFORM_BY_HOST = [[/zhipin\.com$/i, "boss"], [/zhaopin\.com$/i, "zhaopin"],
                          [/yupao(jz)?\.com$/i, "yupao"]];

function platformOf(host) {
  const h = String(host || "");
  for (const [re, code] of PLATFORM_BY_HOST) if (re.test(h)) return code;
  return "boss";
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

  // 薪资/城市在 BOSS 上是字体混淆,DOM 读出来是空的。
  // 如果用户没开旁听,这里临时开 6 秒:先补注入,再等页面自己的接口响应进来,
  // 用明文补上 DOM 读不到的字段。已经有新鲜数据就跳过,不重复等。
  let fresh = lastDetail && lastDetail.page === page.url && Date.now() - lastDetail.at < 120000;
  if (!fresh && isJobUrl(page.url)) {
    const prev = arm;
    arm = { platform: platformOf(page.host), siteName, started: Date.now(), count: 0, tabId };
    await ensureInjected(tabId);
    await new Promise((r) => setTimeout(r, 6000));
    fresh = lastDetail && lastDetail.page === page.url && Date.now() - lastDetail.at < 15000;
    arm = prev;
    await persist();
  }

  const fields = Object.assign({}, page.fields || {});
  if (fresh) {
    const d = lastDetail.rec;
    if (!fields.salary_text && d.salary) fields.salary_text = d.salary;
    if (!fields.city && d.city) fields.city = [d.city, d.district].filter(Boolean).join("·");
    if (!fields.company_name && d.company) fields.company_name = d.company;
    if (!fields.title && d.title) fields.title = d.title;
    // 岗位描述:DOM 在 BOSS 上是字体混淆的,接口正文才是明文。
    // 只有接口更长时才覆盖(后端也会再比一次长度)。
    if (d.desc && String(d.desc).length > String(fields.description_text || "").length) {
      fields.description_text = String(d.desc).slice(0, 6000);
    }
  }
  const body = JSON.stringify({
    token: cfg.token,
    page_url: page.url,
    page_title: page.title,
    text: page.text,
    attested: true,
    client: "extension",       // 标记采集客户端
    site_name: siteName,       // 用户可改的站点名称,用于来源标记
    page_fields: fields,       // 详情区读到的标题/公司/薪资/城市(含接口补全)
    scoped: !!page.scoped,     // 是否成功锁定详情区(左列表右详情同屏时很关键)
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

// ── 自动旁听 ──
// 用户要求:打开对应岗位网页时才监听,自动同步推送,不需要手动点开始/结束。
// 约束:只对 zhipin/zhaopin/yupao 生效(manifest 的 matches 也是这些);
// 没有岗位页打开时自动收口,不后台常驻。
const AUTO_KEY = "jp_auto_listen";
const AUTO_HARVEST_MAX = 20;   // 自动模式下每轮最多点开 20 张卡片补字段
let autoListen = true;         // 默认开启
let autoHarvestTimer = null;

async function loadAuto() {
  try {
    const d = await chrome.storage.local.get(AUTO_KEY);
    if (typeof d[AUTO_KEY] === "boolean") autoListen = d[AUTO_KEY];
  } catch (e) { /* 用默认值 */ }
}

function hostOf(url) {
  try { return new URL(url).hostname.toLowerCase(); } catch (e) { return ""; }
}

async function jobTabs() {
  try {
    const tabs = await chrome.tabs.query({});
    return tabs.filter((t) => t.url && isJobUrl(t.url));
  } catch (e) {
    return [];
  }
}

async function closeAutoSession() {
  if (!arm) return;
  try {
    await completeRecords();
    await flush();
  } catch (e) { /* 忽略 */ }
  arm = null;
  buffer = [];
  await persist();
}

async function autoSync() {
  await loadAuto();
  const tabs = await jobTabs();
  if (!autoListen || !tabs.length) {
    if (arm && arm.auto) await closeAutoSession();
    return;
  }
  const current = arm && arm.auto ? tabs.find((t) => String(t.id) === String(arm.tabId)) : null;
  const tab = current || tabs[0];
  if (!arm || !arm.auto || String(arm.tabId) !== String(tab.id)) {
    if (arm && arm.auto) await closeAutoSession();
    const host = hostOf(tab.url);
    arm = { platform: platformOf(host), siteName: siteNameFor(host),
            started: Date.now(), count: 0, tabId: tab.id, auto: true };
    buffer = [];
    seen = freshSeen();
    await ensureInjected(tab.id);
    // 必须重载一次:薪资和公司名在 BOSS 的 DOM 里是字体混淆/结构不稳定的,
    // 只有列表接口 joblist.json 的响应是明文。而列表在插件接管之前就已经加载完了,
    // 不重载就永远拦不到它 —— 实测三张卡片薪资全空,正是这个原因。
    // 只在"首次接管这个标签页"时重载一次,之后翻页/点击都被动收集,不再刷页面。
    try { await chrome.tabs.reload(tab.id, { bypassCache: true }); } catch (e) { /* 忽略 */ }
    await persist();
    // 页面加载后让列表先出来,再有界地补一轮四字段(不无脑狂点)
    if (autoHarvestTimer) clearTimeout(autoHarvestTimer);
    autoHarvestTimer = setTimeout(() => {
      autoHarvestTimer = null;
      harvestBounded(tab.id).catch(() => {});
    }, 3000);
  }
  if (Date.now() - (arm.started || 0) > ARM_TTL_MS / 2) {
    await closeAutoSession();
    await autoSync();
  }
}

async function harvestBounded(tabId) {
  if (!arm || String(arm.tabId) !== String(tabId)) return 0;
  let fixed = 0;
  for (let i = 0; i < AUTO_HARVEST_MAX; i++) {
    if (!arm) break;
    const h = await harvestOne(tabId, i);
    if (!h || !h.ok || h.done) break;
    fixed += mergeHarvest(h);
    if (!buffer.some((rec) => missingOf(rec).length)) break;
  }
  if (fixed) {
    if (arm) arm.enriched = (arm.enriched || 0) + fixed;
    await flush();          // 补齐即推送,不等用户点结束
    await persist();
  }
  return fixed;
}

chrome.tabs.onRemoved.addListener(async () => {
  await hydrate();
  await autoSync();          // 最后一个岗位页关掉 → 自动收口并推送剩余
});

chrome.tabs.onActivated.addListener(async () => {
  await hydrate();
  await autoSync();
});

function freshSeen() {
  return { total: 0, hit: 0, matched: 0, jobs: 0, hooked: 0, relays: 0,
           hookedHref: "", lastUrl: "", lastAt: 0 };
}

async function persist() {
  const snap = {
    arm, seen, buffer: buffer.slice(0, 300), saved_at: Date.now(),
    // 详情描述必须持久化:SW 约 30 秒就回收,不存的话补到的描述全部丢失,
    // 表现为"只有当前打开的那一个岗位有描述"
    details: [...details.entries()].slice(-200),
    detailsByKey: [...detailsByKey.entries()].slice(-200),
  };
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
  details = new Map(Array.isArray(snap.details) ? snap.details : []);
  detailsByKey = new Map(Array.isArray(snap.detailsByKey) ? snap.detailsByKey : []);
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

// ── 按需注入(参考 JobCopilot:不赌 manifest 注入是否生效) ──
// manifest 的 content_scripts 只在“页面加载时”注入。如果扩展是在页面之后才
// 重载/安装的,当前这个页面就永远没有钩子 —— 弹窗会一直显示“拦截器未收到心跳”。
// 这里用 chrome.scripting.executeScript 直接补一次,两段分别指定 world。
const JOB_DOMAINS = ["zhipin.com", "zhaopin.com", "yupao.com", "yupaojz.com"];

function isJobUrl(url) {
  try {
    const h = new URL(url).hostname.toLowerCase();
    return JOB_DOMAINS.some((d) => h === d || h.endsWith("." + d));
  } catch (e) {
    return false;
  }
}

async function ensureInjected(tabId) {
  const out = [];
  for (const [file, world] of [["interceptor.js", "MAIN"], ["relay.js", "ISOLATED"]]) {
    try {
      await chrome.scripting.executeScript({
        target: { tabId, allFrames: false },
        files: [file],
        world,
        injectImmediately: true,
      });
      out.push([file, "ok"]);
    } catch (e) {
      out.push([file, String((e && e.message) || e).slice(0, 140)]);
    }
  }
  return out;
}

chrome.tabs.onUpdated.addListener(async (tabId, info, tab) => {
  if (!info || info.status !== "complete") return;
  await hydrate();
  // 自动旁听:用户打开岗位页就接管;非岗位页一律不动
  await autoSync();
  if (!arm || !arm.auto) {
    if (!arm || !arm.tabId || String(arm.tabId) !== String(tabId)) return;
    if (tab && tab.url && !isJobUrl(tab.url)) return;
  }
  if (arm && String(arm.tabId) === String(tabId)) {
    const r = await ensureInjected(tabId);
    arm.inject = r;
    await persist();
  }
});

const ALIASES = {
  job_id: ["encryptJobId", "jobId", "id", "positionId"],
  // 去掉 "title" 这类通用键:实测它会把页面标题
  // 「「长沙招聘」-2026年长沙人才招聘信息 - BOSS直聘」当成岗位名入库,
  // 产生一条缺薪资缺地点的垃圾记录
  title: ["jobName", "jobTitle", "positionName", "jobNameG", "dJobName"],
  salary: ["salaryDesc", "salary", "salaryStr", "wage"],
  company: ["brandName", "companyName", "company", "orgName"],
  city: ["cityName", "city", "workCity"],
  district: ["areaDistrict", "areaName", "districtName"],
  experience: ["jobExperience", "experienceName"],
  degree: ["jobDegree", "degreeName"],
  labels: ["jobLabels", "skillLabel", "skillTags", "tags", "skills", "positionLabel"],
  stage: ["brandStageName", "financeStage"],
  industry: ["brandIndustry", "industryName"],
  scale: ["brandScaleName", "companySize"],
  // BOSS 详情接口用 postDescription,列表接口常用 jobDescription;
  // 此前只认后者,于是详情页采集时岗位描述整段丢失(截图里只剩"1-3年/本科/100-499人")。
  desc: ["postDescription", "jobDescription", "description", "jobDesc", "content",
         "jobDetail", "positionDesc"],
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
  // 描述字段名在不同接口里不一样(postDescription / jobInfo / 以及未公开的名字)。
  // 别名表没命中时,取对象里**最长的一段文本**作为描述 —— 岗位描述必然是
  // 响应里最长的字段,标签/薪资/公司名都短得多。这比猜字段名可靠。
  if (!rec.desc) {
    let best = "";
    for (const [k, v] of Object.entries(raw)) {
      if (typeof v !== "string" || v.length <= best.length) continue;
      if (DROP.includes(k)) continue;
      if (/^(http|data:)/i.test(v)) continue;          // 链接/图片不算描述
      best = v;
    }
    if (best.length >= 40) rec.desc = best.slice(0, 6000);
  }
  return rec;
}

function stripHtml(s) {
  return String(s || "")
    .replace(/<br\s*\/?>/gi, "\n")
    .replace(/<\/p>\s*<p[^>]*>/gi, "\n")
    .replace(/<[^>]+>/g, "")
    .replace(/&nbsp;/g, " ").replace(/&amp;/g, "&")
    .replace(/&lt;/g, "<").replace(/&gt;/g, ">")
    .replace(/[ \t]+/g, " ")
    .replace(/\n{3,}/g, "\n\n")
    .trim();
}

// 从响应里提取岗位记录。
// 关键:BOSS 的**详情接口** job/detail.json 返回的是单个对象
// (zpData.jobInfo.postDescription),不是数组。此前只收集"对象数组",
// 于是详情响应里的岗位描述永远不会被提取 —— 入库只剩标签行。
// 现在同时支持:数组里的每条记录(列表接口)+ 带标题的单个对象(详情接口)。
function extractJobs(obj) {
  const out = [];
  const seen = new Set();

  const take = (raw) => {
    if (!raw || typeof raw !== "object" || Array.isArray(raw)) return;
    const rec = pick(raw);
    if (!rec.title) return;
    if (rec.desc) rec.desc = stripHtml(rec.desc).slice(0, 6000);
    // 描述清掉标签后太短,说明只是薪资/标签之类,不算描述
    if (rec.desc && rec.desc.length < 40) delete rec.desc;
    if (!rec.desc && !rec.salary && !rec.company) return;   // 只有标题的碎片不要
    const key = rec.job_id || `${rec.title}|${rec.company || ""}`;
    if (seen.has(key)) return;
    seen.add(key);
    out.push(rec);
  };

  (function walk(node, depth) {
    if (depth > 6 || !node || out.length >= 80) return;
    if (Array.isArray(node)) {
      node.slice(0, 80).forEach((v) => walk(v, depth + 1));
      return;
    }
    if (typeof node === "object") {
      take(node);
      Object.values(node).forEach((v) => walk(v, depth + 1));
    }
  })(obj, 0);

  return out;
}

async function flush() {
  if (!buffer.length || !arm) return { sent: 0 };
  const cfg = await getConfig();
  if (!cfg.token) return { sent: 0, error: "还没配置采集令牌" };
  // 完整性闸门:职位名称/职位描述/薪资/工作地点 缺一不可。
  // 缺字段的记录留在缓冲里等 harvest 补,不带着空值入库
  // (用户明确要求:四个字段必须都拿到)。
  const items = buffer.filter((rec) => !missingOf(rec).length);
  const pending = buffer.filter((rec) => missingOf(rec).length);
  buffer.length = 0;
  buffer.push(...pending);
  arm.incomplete = pending.slice(0, 20).map((rec) => ({
    title: rec.title || "(无标题)", missing: missingOf(rec),
  }));
  if (!items.length) {
    await persist();
    return { sent: 0, incomplete: arm.incomplete };
  }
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
    if (r.ok && d && d.ok) {
      arm.count += (d.imported || d.collected) || 0;
      arm.lastError = null;
      await persist();
      return { sent: items.length, imported: d.imported || 0, incomplete: arm.incomplete };
    }
    // 服务端拒绝(令牌错/字段不合规):数据放回,错误显示给用户,不再静默
    buffer.push(...items);
    arm.lastError = `上报被拒 HTTP ${r.status}: ${String((d && d.message) || r.statusText).slice(0, 120)}`;
    await persist();
    return { sent: 0, error: arm.lastError };
  } catch (e) {
    buffer.push(...items);
    arm.lastError = `连不上 ${base}(${String((e && e.message) || e).slice(0, 120)})`;
    await persist();
    return { sent: 0, error: arm.lastError };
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

// ── 自报诊断 ──
// 目的:定位"四字段为什么拿不到"时不再依赖用户截图。
// 只上报计数与字段是否存在的统计,不上报页面正文、不上报任何凭证。
async function sendDiag() {
  try {
    const cfg = await getConfig();
    if (!cfg.token) return;
    const base = String(cfg.endpoint || "").replace(/\/+$/, "");
    const all = buffer.slice(0, 60);
    const has = (k) => all.filter((r) => String(r[k] || "").trim()).length;
    await fetch(base + "/api/v1/capture/diag", {
      method: "POST",
      headers: { "Content-Type": "text/plain;charset=UTF-8" },
      credentials: "omit",
      body: JSON.stringify({
        token: cfg.token,
        platform: arm && arm.platform,
        page_host: arm && arm.siteName,
        seen,
        buffered: buffer.length,
        imported: arm ? (arm.count || 0) : 0,
        incomplete: arm ? (arm.incomplete || []) : [],
        fieldStats: {
          total: all.length,
          title: has("title"),
          salary: has("salary"),
          city: has("city"),
          company: has("company"),
          desc: has("desc"),
        },
        harvest: arm ? { rounds: arm.harvested || 0, enriched: arm.enriched || 0,
                         detailCount: arm.detailCount || 0, inject: arm.inject || null,
                         log: arm.harvestLog || null, err: arm.lastHarvestError || null } : {},
      }),
    });
  } catch (e) { /* 诊断失败不影响采集 */ }
}

// ── 补职位描述:点开卡片后读详情面板(参考 JobCopilot 的已验证做法) ──
// BOSS 的列表接口(joblist.json)不含职位描述。JobCopilot 的做法是
// `card.click()` → 等 1.6s → 读 `.job-detail-box` 的整块 innerText。
// 我方上一版失败的原因不是"合成事件被拦",而是:
//   1) 点的是卡片里的 <a href="/job_detail/…"> → 变成链接跳转,面板没切换;
//   2) 读描述时要求文本以"职位描述"开头 → 350 字的详情容器被判成 0 字。
// 现在由 harvest.js 一次完成"点卡片 + 读面板",每轮上限 40 张。
const HARVEST_MAX = 40;
let enriching = false;

async function harvestOne(tabId, index) {
  try {
    // 关键:chrome.scripting.executeScript 的 `args` **只对 `func` 生效,
    // 和 `files` 一起用会直接报错**。上一版就栽在这里:每次注入都抛异常,
    // completeRecords 第一轮就 break,诊断里 harvest.rounds 恒为 0,
    // 16 条记录的职位描述一条都没补上(而手工注入 harvest.js 实测能取到 680 字)。
    // 改成两步:先用 func+args 把参数写进页面全局,再注入 harvest.js 读它。
    await chrome.scripting.executeScript({
      target: { tabId },
      func: (i) => { globalThis.__jpOpts = { index: i }; },
      args: [index],
    });
    const [res] = await chrome.scripting.executeScript({
      target: { tabId },
      files: ["harvest.js"],
    });
    return (res && res.result) || { ok: false, reason: "无返回" };
  } catch (e) {
    return { ok: false, error: String((e && e.message) || e).slice(0, 140) };
  }
}

// 采集结果必须齐的四项(用户明确要求):职位名称、职位描述、薪资、工作地点
const REQUIRED_FIELDS = {
  title: "职位名称",
  desc: "职位描述",
  salary: "薪资",
  city: "工作地点",
};

function missingOf(rec) {
  if (!rec) return Object.values(REQUIRED_FIELDS);
  return Object.keys(REQUIRED_FIELDS)
    .filter((k) => !String(rec[k] == null ? "" : rec[k]).trim())
    .map((k) => REQUIRED_FIELDS[k]);
}

function mergeHarvest(h) {
  // 把 harvest 读到的字段补进对应记录:缺什么补什么,
  // 不覆盖列表接口已有的明文薪资(接口的比 DOM 可靠)。
  //
  // 匹配按三档降级。实测只认 job_id / 标题+公司 时 16 条只补上 1 条:
  // 卡片里的公司名经常读不到,不能因为公司为空就整条对不上号。
  if (!h) return 0;
  const norm = (s) => String(s || "").replace(/\s+/g, "").toLowerCase();
  const idKey = h.job_id ? `id:${h.job_id}` : "";
  const tcKey = h.title ? `tc:${norm(h.title)}|${norm(h.company)}` : "";
  const tKey = h.title ? `t:${norm(h.title)}` : "";
  let hit = 0;
  for (const rec of buffer) {
    const recId = rec.job_id ? `id:${rec.job_id}` : "";
    const recTc = rec.title ? `tc:${norm(rec.title)}|${norm(rec.company)}` : "";
    const recT = rec.title ? `t:${norm(rec.title)}` : "";
    const matched = (idKey && recId === idKey) || (tcKey && recTc === tcKey)
      || (tKey && recT === tKey);
    if (!matched) continue;
    let touched = false;
    if (!rec.title && h.title) { rec.title = h.title; touched = true; }
    if (!rec.salary && h.salary) { rec.salary = h.salary; touched = true; }
    if (!rec.city && h.city) { rec.city = h.city; touched = true; }
    if (!rec.company && h.company) { rec.company = h.company; touched = true; }
    if (!rec.desc && h.jd && h.jd.length >= 20) { rec.desc = h.jd; touched = true; }
    if (touched) hit += 1;
  }
  return hit;
}

async function completeRecords() {
  if (enriching || !arm || !arm.tabId) return 0;
  if (!buffer.some((rec) => missingOf(rec).length)) return 0;
  enriching = true;
  let fixed = 0;
  let tried = 0;
  let cards = 0;
  try {
    // 每轮只点 10 张并记游标:MV3 service worker 单次事件有存活上限,
    // 一口气跑 40 张(每张约 2 秒)会被中途回收,变成"补了一半就停"。
    // 剩下的交给下一次 alarm / 打开弹窗接着做。
    const start = arm.cursor || 0;
    let miss = 0;
    for (let i = start; i < start + 10; i++) {
      if (!arm) break;
      tried += 1;
      const h = await harvestOne(arm.tabId, i);
      // 单张卡片取不到就跳过,不要中断整轮:
      // 实测第 12 张返回"无返回"时直接 break,导致后面 3 条永远补不到描述
      if (!h || !h.ok) {
        miss += 1;
        arm.lastHarvestError = (h && (h.error || h.reason)) || "注入失败";
        arm.cursor = i + 1;
        if (miss >= 3) break;          // 连续 3 张都失败才认为页面不可用
        continue;
      }
      miss = 0;
      cards = h.total || cards;
      if (h.done) { arm.cursor = 0; break; }
      fixed += mergeHarvest(h);
      arm.cursor = i + 1;
      if (!buffer.some((rec) => missingOf(rec).length)) break;
    }
    if (arm) {
      if (cards && arm.cursor >= cards) arm.cursor = 0;
      arm.enriched = (arm.enriched || 0) + fixed;
      arm.harvested = (arm.harvested || 0) + tried;
      // 诊断:下一轮我能直接从服务器看到扫了几张、补了几条、卡在哪
      arm.harvestLog = {
        tried, cards, filled: fixed, cursor: arm.cursor || 0,
        stillMissing: buffer.filter((r) => missingOf(r).length).length,
        lastError: arm.lastHarvestError || null,
      };
    }
    await persist();
    return fixed;
  } finally {
    enriching = false;
  }
}

let lastDetail = null;
let details = new Map();
// 按 "岗位标题|公司" 兜底匹配:列表接口的 job_id 与详情接口的 id 不保证一致
let detailsByKey = new Map();
let lastDetailAt = 0;

// 详情接口(job/detail.json)的字段名不公开,而且**没有职位标题字段**。
// 此前 extractJobs 要求对象里有 title 才保留,于是详情响应被整条丢弃,
// 表现为"只有一个岗位有描述(那恰好是 DOM 里能读到的),其他全是空的"。
// 这里不猜字段名:取响应里最长的文本作为描述,标题由"刚点开的那张卡片"提供。
function detailRecs(obj) {
  let best = "";
  (function walk(node, depth) {
    if (depth > 5 || !node) return;
    if (Array.isArray(node)) { node.slice(0, 20).forEach((v) => walk(v, depth + 1)); return; }
    if (typeof node === "object") {
      for (const [k, v] of Object.entries(node)) {
        if (typeof v !== "string" || v.length <= best.length) continue;
        if (DROP.includes(k) || /secret|token|password|avatar|url|logo/i.test(k)) continue;
        if (/^(http|data:)/i.test(v)) continue;
        best = v;
      }
      Object.values(node).forEach((v) => walk(v, depth + 1));
    }
  })(obj, 0);
  const text = stripHtml(best);
  if (text.length < 30) return [];
  return [{ title: "", desc: text.slice(0, 6000) }];
}

function keyOf(rec) {
  if (!rec) return "";
  return rec.job_id ? `id:${rec.job_id}`
    : `tc:${String(rec.title || "").trim()}|${String(rec.company || "").trim()}`;
}

function getDetail(rec) {
  if (!rec) return null;
  if (rec.job_id && details.has(rec.job_id)) return details.get(rec.job_id);
  const k = keyOf(rec);
  return (k && detailsByKey.get(k)) || null;
}

function detailFrom(recs, pageUrl) {
  if (!recs || !recs.length) return null;
  for (const rec of recs) {
    if (!rec.desc) continue;
    if (rec.job_id) details.set(rec.job_id, rec);
    const k = keyOf(rec);
    if (k) detailsByKey.set(k, rec);
  }
  const id = String(pageUrl || "").match(/job_detail\/([^.?/]+)/);
  if (id) {
    const hit = recs.find((r) => r.job_id && String(r.job_id) === id[1]);
    if (hit) return hit;
  }
  return recs.length === 1 ? recs[0] : null;
}

function pickJobId(obj) {
  let id = "";
  (function walk(node, depth) {
    if (id || depth > 5 || !node || typeof node !== "object") return;
    if (Array.isArray(node)) { node.slice(0, 10).forEach((v) => walk(v, depth + 1)); return; }
    for (const k of ["encryptJobId", "jobId", "positionId", "jobNumber"]) {
      const v = node[k];
      if (typeof v === "string" && v) { id = v; return; }
      if (typeof v === "number") { id = String(v); return; }
    }
    Object.values(node).forEach((v) => walk(v, depth + 1));
  })(obj, 0);
  return id;
}

function fieldShape(obj, depth) {
  // 只报字段名与类型/长度,不报内容:用于定位详情接口的真实字段名
  if (depth > 3 || !obj || typeof obj !== "object") return typeof obj;
  if (Array.isArray(obj)) return `array(${obj.length})`;
  const out = {};
  for (const [k, v] of Object.entries(obj).slice(0, 25)) {
    if (typeof v === "string") out[k] = `str(${v.length})`;
    else if (typeof v === "number") out[k] = "num";
    else if (Array.isArray(v)) out[k] = `arr(${v.length})`;
    else if (v && typeof v === "object") out[k] = fieldShape(v, depth + 1);
    else out[k] = typeof v;
  }
  return out;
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
  if (/detail\.json/i.test(String(msg.url || "")) && msg.json) {
    seen.detailShape = fieldShape(msg.json, 0);
    lastDetailAt = Date.now();
    if (arm) arm.detailCount = (arm.detailCount || 0) + 1;
  }
  const recs = extractJobs(msg.json);
  // 详情接口(job/detail.json):**只用来补字段,不能当成新岗位入库**。
  // 详情响应里没有 cityName / salaryDesc,一旦入库就永远缺「工作地点/薪资」,
  // 被四字段闸门挡在缓冲里(实测:缓冲 2 条全部推不上去,就是这个问题),
  // 而且会和列表接口那条同岗位重复。
  if (/detail\.json/i.test(String(msg.url || ""))) {
    const id = pickJobId(msg.json);
    const pool = [...detailRecs(msg.json), ...recs.filter((r) => r.desc)];
    for (const d of pool) {
      const rec = Object.assign({}, d, { job_id: d.job_id || id });
      if (rec.job_id) details.set(rec.job_id, rec);
      if (rec.title) detailsByKey.set(`tc:${rec.title}|${rec.company || ""}`, rec);
      if (rec.desc) {
        lastDetail = { rec, page: msg.page, at: Date.now() };
        if (arm) arm.enriched = (arm.enriched || 0) + 1;
      }
    }
    // 立刻回填到已有缓冲记录
    let filled = 0;
    for (const rec of buffer) {
      if (rec.desc) continue;
      const d = getDetail(rec);
      if (d && d.desc) { rec.desc = d.desc; filled += 1; }
    }
    schedulePersist();
    if (filled && buffer.some((r) => !missingOf(r).length)) flush();
    return { ok: true, armed: !!arm, buffered: buffer.length, filled };
  }
  if (recs.length) { seen.matched += 1; seen.jobs += recs.length; }
  const detail = detailFrom(recs, msg.page);
  if (detail) lastDetail = { rec: detail, page: msg.page, at: Date.now() };
  if (recs.length && arm) {
    // 列表接口没有职位描述:把旁听到的详情描述按 job_id 合并进缓冲记录
    for (const rec of recs) {
      if (rec.desc) continue;
      const d = getDetail(rec);
      if (d && d.desc) rec.desc = d.desc;
    }
    // 同一岗位只缓冲一次(按 job_id,其次按 标题|公司)
    const have = new Set(buffer.map((r) => keyOf(r)));
    const fresh = recs.filter((r) => !have.has(keyOf(r)));
    buffer.push(...fresh);
    if (buffer.length >= 30) flush();
    else schedulePersist();
    // 有记录缺字段就排队去点开详情补(不阻塞消息处理)
    if (buffer.some((r) => missingOf(r).length)) completeRecords();
  } else {
    schedulePersist();
  }
  return { ok: true, armed: !!arm, buffered: buffer.length, withDesc: details.size };
}

chrome.runtime.onMessage.addListener((msg, sender, sendResponse) => {
  if (!msg) return;
  // 本监听器只接管采集会话相关消息;其余(capture/probe)交给上面那个监听器。
  // 若在这里对未知类型也回一句,会把「采集当前页」的响应抢掉。
  const mine = ["jp_evt", "api_payload", "arm", "disarm", "status", "ping", "auto"];
  if (!mine.includes(msg.type)) return;
  (async () => {
    await hydrate();
    if (msg.type === "jp_evt" || msg.type === "api_payload") {
      sendResponse(handleEvent(msg));
      return;
    }
    if (msg.type === "arm") {
      arm = { platform: msg.platform || "boss", siteName: msg.siteName || "",
              started: Date.now(), count: 0, tabId: msg.tabId || null };
      buffer = [];
      seen = freshSeen();
      if (msg.tabId) {
        // 先补一次注入(页面可能早就加载完了,manifest 注入已错过时机),
        // 再重载页面拿一份干净的拦截窗口;onUpdated 里还会再补一次。
        arm.inject = await ensureInjected(msg.tabId);
        chrome.tabs.reload(msg.tabId, { bypassCache: true }).catch((e) => {
          arm.error = "无法重载页面:" + ((e && e.message) || e);
        });
      } else {
        arm.error = "读不到当前标签页,请在本页重新点击";
      }
      await persist();
      sendResponse({ ok: true, inject: arm.inject || null });
      return;
    }
    if (msg.type === "ping") {
      // 弹窗打开时调用:补注入 + 等心跳回传。用户不用刷新页面也能恢复。
      const injected = msg.tabId ? await ensureInjected(msg.tabId) : [];
      await new Promise((r) => setTimeout(r, 500));
      // 顺带推进一次:补齐缺字段的记录并把齐全的推上去。
      // 否则会出现"已缓冲 10 条 · 已入库 0 条"一直不动,要等 1 分钟定时器。
      try {
        await completeRecords();
        if (buffer.length) await flush();
      } catch (e) { /* 忽略,不影响诊断信息返回 */ }
      await persist();
      if (arm) sendDiag();
      sendResponse({ ok: true, injected, armed: !!arm, seen,
                     buffered: buffer.length, count: arm ? arm.count : 0,
                     auto: autoListen,
                     incomplete: arm ? (arm.incomplete || []) : [],
                     error: arm && (arm.error || arm.lastError),
                     platform: arm && arm.platform, siteName: arm && arm.siteName });
      return;
    }
    if (msg.type === "disarm") {
      // 先把缺字段的记录补齐再上报,否则结束旁听时描述/薪资/地点还是空的
      const fixed = await completeRecords();
      const result = await flush();
      const c = arm ? arm.count : 0;
      const enriched = arm ? (arm.enriched || 0) : 0;
      const incomplete = arm ? (arm.incomplete || []) : [];
      const err = arm && (arm.lastError || null);
      arm = null;
      buffer = [];
      await persist();
      await clearState();
      sendResponse({ ok: true, flushed: result.sent || 0, imported: c,
                     enriched, fixed, incomplete,
                     error: err || result.error || null });
      return;
    }
    if (msg.type === "status") {
      sendResponse({ ok: true, armed: !!arm, buffered: buffer.length, seen,
                     error: arm && (arm.error || arm.lastError),
                     platform: arm && arm.platform, siteName: arm && arm.siteName,
                     auto: autoListen, autoArmed: !!(arm && arm.auto),
                     incomplete: arm ? (arm.incomplete || []) : [],
                     count: arm ? arm.count : 0 });
      return;
    }
    if (msg.type === "auto") {
      autoListen = !!msg.enabled;
      try { await chrome.storage.local.set({ [AUTO_KEY]: autoListen }); } catch (e) { /* 忽略 */ }
      await autoSync();
      sendResponse({ ok: true, auto: autoListen, armed: !!arm, buffered: buffer.length });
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
    // 自动模式下:定时把已补齐的记录推上去(实时同步),
    // 岗位页都关掉时自动收口。
    await autoSync();
    if (buffer.length) await flush();
    if (arm) await sendDiag();
  });
} catch (e) { /* 无 alarms 权限时退回定时器 */ }
setInterval(() => { if (buffer.length) flush(); }, 6000);
