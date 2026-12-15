// 逐张点开岗位卡片并读取右侧详情面板的职位描述。
//
// 参考 https://github.com/huluobo2237-pixel/JobCopilot 的已验证做法:
//   card.scrollIntoView() → card.click() → 等 1600ms → 读 .job-detail-box 的 innerText
// 两个关键点(都是我方上一版做错的地方):
//   1. 必须点**卡片本身**。点卡片里的 <a href="/job_detail/…"> 会变成链接跳转,
//      而不是切换右侧详情面板;
//   2. 描述直接取详情容器的整块 innerText,**不要求以"职位描述"标题开头**
//      —— 上一版要求标题开头,结果 350 字的容器被判成 0 字。
//
// 由 chrome.scripting.executeScript 调用,args:[{ index }]。返回 Promise(会被 await)。
(async function (opts) {
  opts = opts || (typeof globalThis !== "undefined" ? globalThis.__jpOpts : null) || {};

  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

  const CARD_SELECTORS = [
    "li.job-card-box", ".job-card-box", ".job-card-wrapper",
    ".job-list-box li", ".job-list li",
  ];
  const DETAIL_SELECTORS = [
    ".job-detail-box", "[class*='job-detail']", ".detail-content", ".job-detail",
  ];
  const DETAIL_FALLBACK = [".job-sec-text", "[class*='job-sec']", "[class*='job-desc']"];

  let cards = [];
  for (const sel of CARD_SELECTORS) {
    const found = Array.from(document.querySelectorAll(sel))
      .filter((el) => (el.innerText || "").trim().length > 10);
    if (found.length > cards.length) cards = found;
  }

  const idx = Math.max(0, Number(opts.index) || 0);
  const total = cards.length;
  if (!total) return { ok: false, total: 0, index: 0, reason: "没找到岗位卡片" };
  if (idx >= total) return { ok: true, done: true, total, index: idx, jd: "" };

  const card = cards[idx];

  // 卡片自身的标识:用于把描述对回列表接口那条记录
  const text = (sel) => {
    const el = card.querySelector(sel);
    return el ? String(el.innerText || el.textContent || "").replace(/\s+/g, " ").trim() : "";
  };
  const linkEl = card.querySelector('a[href*="/job_detail/"]') || card.querySelector("a[href]");
  const href = linkEl ? String(linkEl.href || "") : "";
  const idMatch = href.match(/job_detail\/([^.?]+)\.html/);
  const title = text(".job-name") || text("[class*='job-name']") || text("a");
  const salary = text(".job-salary") || text("[class*='salary']");
  const company = text(".company-name") || text("[class*='company-name']") ||
    text(".company-info") || text("[class*='company']");
  const job_id = idMatch ? idMatch[1] : (title + "|" + salary);

  // 点开:点卡片本身,不点里面的链接,也不阻止默认行为
  card.scrollIntoView({ block: "center" });
  await sleep(400);
  card.click();
  await sleep(1600);

  let jd = "";
  for (const sel of DETAIL_SELECTORS) {
    const el = document.querySelector(sel);
    const t = el ? String(el.innerText || "").trim() : "";
    if (t.length > jd.length) jd = t;
  }
  if (!jd) {
    const parts = [];
    for (const sel of DETAIL_FALLBACK) {
      document.querySelectorAll(sel).forEach((el) => {
        const t = String(el.innerText || "").trim();
        if (t) parts.push(t);
      });
      if (parts.length) break;
    }
    jd = parts.join("\n");
  }

  // 城市:详情区顶部那行(实测比列表卡片准)
  let city = "";
  const area = document.querySelector(".job-area, .job-primary .location, .info-location");
  if (area) city = String(area.innerText || "").replace(/\s+/g, "").trim();

  return {
    ok: true, total, index: idx, job_id, title, salary, company, city,
    jd: jd.slice(0, 8000), jdLen: jd.length,
  };
})();
