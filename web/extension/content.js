// 从当前页取"岗位详情"内容。只读可见文字,不碰 Cookie/存储。
// 关键:BOSS/智联 常见"左侧列表 + 右侧详情"同屏,若取 document.body 会把
// 多个列表项拼进一条岗位。这里优先锁定详情容器,再回退到整页。
(function () {
  const DETAIL_SELECTORS = [
    ".job-detail-box", ".job-detail", ".detail-content", "#job-detail",
    ".job-sec", ".position-detail", ".job-description", ".job-intro-container",
    ".job-summary", "article", "main",
  ];
  const TITLE_SELECTORS = [".job-banner .name", ".job-name", ".name h1", "h1", ".job-title"];
  // 实测:BOSS 同屏详情页的公司名不在 .company-info a 里,补多个候选
  const COMPANY_SELECTORS = [
    ".company-info a", ".company-info .name", ".job-banner .company-name",
    ".company-name", ".job-detail-company .name", ".sider-company .name",
    ".company-info", ".job-primary .company",
  ];
  const SALARY_SELECTORS = [".job-banner .salary", ".salary", ".job-salary"];
  const CITY_SELECTORS = [
    ".job-banner .location", ".job-area", ".job-primary .location",
    ".info-location", ".job-location", ".city",
  ];

  const firstText = (sels) => {
    for (const s of sels) {
      const el = document.querySelector(s);
      const t = el && (el.innerText || "").trim();
      if (t) return t.replace(/\s+/g, " ").slice(0, 120);
    }
    return "";
  };

  // 详情容器:取文字量最大的一个(避免选到只含标题的空壳)
  let detail = null, bestLen = 0;
  const candidates = [];
  for (const s of DETAIL_SELECTORS) {
    let maxLen = 0, count = 0;
    document.querySelectorAll(s).forEach((el) => {
      const len = (el.innerText || "").length;
      count += 1;
      if (len > maxLen) maxLen = len;
      if (len > bestLen) { bestLen = len; detail = el; }
    });
    if (count) candidates.push({ sel: s, count, maxLen });
  }
  const scoped = detail && bestLen > 200;
  const text = (scoped ? detail.innerText : (document.body ? document.body.innerText : "")) || "";

  const fields = {
    title: firstText(TITLE_SELECTORS),
    company_name: firstText(COMPANY_SELECTORS),
    salary_text: firstText(SALARY_SELECTORS),
    city: firstText(CITY_SELECTORS),
  };
  // 标题若等于页面标题,视为没取到(交给后端按正文/公司判断)
  if (fields.title && fields.title === (document.title || "").trim()) fields.title = "";

  return {
    ok: true,
    url: location.href,
    host: location.hostname,
    title: document.title || "",
    text: text.replace(/[ \t\u3000]+/g, " ").replace(/\n{3,}/g, "\n\n").slice(0, 20000),
    length: text.length,
    scoped: !!scoped,          // 是否成功锁定详情区
    scopeLen: bestLen,
    candidates,                // 每个候选选择器的命中数与最大文字量(诊断用)
    files: { url: location.href, docTitle: document.title || "" },
    fields,
  };
})();
