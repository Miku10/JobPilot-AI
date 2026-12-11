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
