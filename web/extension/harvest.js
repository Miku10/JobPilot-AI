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

  const clean = (s) => String(s == null ? "" : s).replace(/\s+/g, " ").trim();
  const text = (sel) => clean(card.querySelector(sel)
    ? (card.querySelector(sel).innerText || card.querySelector(sel).textContent) : "");
  // 卡片整行文本:实测城市是明文(如「长沙·岳麓区·含浦」),而薪资数字被
  // BOSS 用自定义字形渲染,innerText 只剩「元」——所以城市从卡片取,
  // 薪资只能靠拦截到的列表接口(那里是明文)。
  const cardLines = String(card.innerText || "").split("\n").map((s) => s.trim()).filter(Boolean);
  const CITY_LINE_RE = /^([\u4e00-\u9fa5]{2,8}(?:市)?)(?:[·\-]\s*([\u4e00-\u9fa5]{2,10}))*$/;
  // 薪资写法差异大:15-20K / 8千-1.2万 / 10-15万 / 350-450元/天 / 11-20K·13薪
  const SALARY_RE = /(\d+(?:\.\d+)?\s*(?:[Kk千万])?\s*[-~—]\s*\d+(?:\.\d+)?\s*(?:[Kk千万])|(?:\d+(?:\.\d+)?\s*(?:[Kk千万])?\s*[-~—]\s*)?\d+(?:\.\d+)?\s*元\s*\/\s*[天月日])\s*(?:·\s*\d+\s*薪)?/;

  let city = "";
  let salary = "";
  for (const l of cardLines) {
    if (!city) {
      const cm = l.match(CITY_LINE_RE);
      if (cm && /[·\-]/.test(l)) city = cm[1];
    }
    if (!salary) {
      const sm = l.match(SALARY_RE);
      if (sm) salary = sm[0].replace(/\s+/g, "");
    }
  }
  const linkEl = card.querySelector('a[href*="/job_detail/"]') || card.querySelector("a[href]");
  const href = linkEl ? String(linkEl.href || "") : "";
  const idMatch = href.match(/job_detail\/([^.?]+)\.html/);
  const title = text(".job-name") || text("[class*='job-name']") || text("a");
  const company = text(".company-name") || text("[class*='company-name']") ||
    text(".company-info") || text("[class*='company']");
  const job_id = idMatch ? idMatch[1] : (title + "|" + salary);

  // 点开:点卡片本身,不点里面的链接,也不阻止默认行为
  card.scrollIntoView({ block: "center" });
  await sleep(400);
  card.click();
  await sleep(1600);

  let raw = "";
  for (const sel of DETAIL_SELECTORS) {
    const el = document.querySelector(sel);
    const t = el ? String(el.innerText || "").trim() : "";
    if (t.length > raw.length) raw = t;
  }
  if (!raw) {
    const parts = [];
    for (const sel of DETAIL_FALLBACK) {
      document.querySelectorAll(sel).forEach((el) => {
        const t = String(el.innerText || "").trim();
        if (t) parts.push(t);
      });
      if (parts.length) break;
    }
    raw = parts.join("\n");
  }

  // 详情面板里混着大量非描述内容(实测):
  //   前段:「想要什么工作 / 添加求职意向 / 元 / 长沙 / 3-5年 / 本科」
  //   中段:「收藏 / 立即沟通 / 举报 / 微信扫码分享」
  //   然后才是「职位描述」正文
  // 整块塞进描述会让岗位详情看起来像一坨菜单。这里从「职位描述」锚点起截取,
  // 并在遇到按钮/公司信息行时截断。
  // UI 噪声行:实测这些会被当成岗位职责正文抓进去
  // 「去App / 前往App / 与BOSS随时沟通 / 收藏 / 立即沟通 / 举报 / 微信扫码分享」
  // 只对短行生效(<=24 字),避免误删正文里"沟通能力强"这类真实描述。
  const NOISE_LINE = /^(去\s*App|去APP|前往\s*App|下载\s*App|下载BOSS直聘|与?BOSS随时沟通|BOSS随时沟通|立即沟通|继续沟通|我要沟通|微信扫码分享|扫码分享|分享|收藏|已收藏|举报|相关职位|查看更多.*|展开全部|收起|返回顶部)$/i;
  const NOISE_STOP = /^(公司信息|公司简介|工作地址|联系地址|附近公司|相似职位|免责声明)$/;
  const ANCHOR = /^(职位描述|岗位职责|工作内容|职位介绍)$/;
  const lines = raw.split("\n").map((s) => s.trim()).filter(Boolean);
  let a = -1;
  for (let i = 0; i < lines.length; i++) {
    if (ANCHOR.test(lines[i])) { a = i; break; }
  }
  const body = a >= 0 ? lines.slice(a + 1) : lines;
  const kept = [];
  for (const l of body) {
    if (kept.length >= 3 && NOISE_STOP.test(l)) break;
    if (l.length <= 24 && NOISE_LINE.test(l)) continue;   // 跳过按钮/推广行
    kept.push(l);
  }
  // 不再把"职位描述"这个标题本身写进正文(界面上已有标题)
  const jd = kept.join("\n").trim();
  if (!city) {
    const area = document.querySelector(".job-area, .job-primary .location, .info-location");
    if (area) city = clean(area.innerText).replace(/[·\-].*$/, "");
  }

  return {
    ok: true, total, index: idx, job_id, title, salary, company, city,
    jd: jd.slice(0, 8000), jdLen: jd.length,
  };
})();
