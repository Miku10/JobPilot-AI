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

  // 职位描述:实测 BOSS 详情页的"职位描述"是**明文**(不像薪资那样做字体混淆)。
  // 注意搜索范围必须是**整个 document**:BOSS 常见"左列表 + 右详情"同屏,
  // 上面挑出来的 detail 容器经常是左侧列表面板,在里面找描述永远是空
  // —— 这正是上一版"重新装了插件仍然采不到职位描述"的原因。
  const DESC_HEAD_RE = /(职位描述|岗位职责|工作内容|职位介绍|岗位描述|Job Description)/;
  const DESC_STOP_RE = /(公司信息|公司简介|工作地址|联系地址|举报|免责声明|附近公司|相似职位)/;
  const DESC_SELECTORS = [
    ".job-detail-text", ".job-sec-text", ".job-description", ".position-detail",
    ".markdown-detail", ".job-agent-text", ".job-detail-box .text", ".detail-content",
  ];

  const trimToStop = (t) => {
    const lines = String(t || "").split("\n");
    const kept = [];
    for (const ln of lines) {
      if (kept.length > 4 && DESC_STOP_RE.test(ln.trim())) break;
      kept.push(ln);
    }
    return kept.join("\n").trim();
  };

  const pickDescription = () => {
    const found = [];
    for (const sel of DESC_SELECTORS) {
      document.querySelectorAll(sel).forEach((el) => {
        const t = trimToStop((el.innerText || "").trim());
        if (t.length >= 60) found.push(t);
      });
    }
    document.querySelectorAll("div,section,article").forEach((el) => {
      const t = (el.innerText || "").trim();
      if (t.length < 60 || t.length > 20000) return;
      if (!DESC_HEAD_RE.test(t.slice(0, 40))) return;
      found.push(trimToStop(t));
    });
    if (!found.length) return "";
    // 取"包含最多实质内容"的那段:优先有 3 条以上编号项/长句的那段
    const score = (t) => t.length + (t.match(/\d+[、.．]/g) || []).length * 40;
    found.sort((a, b) => score(b) - score(a));
    return found[0].slice(0, 8000);
  };

  const description = pickDescription();
  const scopedText = (scoped ? detail.innerText : (document.body ? document.body.innerText : "")) || "";
  // 描述落在锁定容器之外时,把它并回正文,后端才能解析到职责/要求
  const text = (description && scopedText.indexOf(description.slice(0, 40)) < 0)
    ? (scopedText + "\n\n" + description)
    : scopedText;

  const fields = {
    title: firstText(TITLE_SELECTORS),
    company_name: firstText(COMPANY_SELECTORS),
    salary_text: firstText(SALARY_SELECTORS),
    city: firstText(CITY_SELECTORS),
    description_text: description,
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
    descLen: description.length,   // 描述取到了多少字(0 = 没找到"职位描述"区)
    candidates,                // 每个候选选择器的命中数与最大文字量(诊断用)
    files: { url: location.href, docTitle: document.title || "" },
    fields,
  };
})();
