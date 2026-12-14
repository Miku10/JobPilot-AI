// 从当前页取"岗位详情"内容。只读可见文字,不碰 Cookie/存储。
// 关键:BOSS/智联 常见"左侧列表 + 右侧详情"同屏,若取 document.body 会把
// 多个列表项拼进一条岗位。这里优先锁定详情容器,再回退到整页。
//
// 调用方式:chrome.scripting.executeScript 传 args:[{ action }]
//   action 缺省/"read"  → 读当前详情
//   action:"open"       → 点开列表里第 N 张卡片(BOSS 列表接口不含职位描述,
//                         描述只在点开详情后的 job/detail.json 里)
(function (opts) {
  opts = opts || (typeof globalThis !== "undefined" ? globalThis.__jpOpts : null) || {};
  const action = (opts && opts.action) || "read";
  if (action === "open") {
    const CARD_SELECTORS = [
      "li.job-card-box", ".job-card-box", ".job-card-wrapper", ".job-card-left",
      ".job-list-box li", ".job-list li",
    ];
    let cards = [];
    for (const sel of CARD_SELECTORS) {
      const found = Array.from(document.querySelectorAll(sel))
        .filter((el) => (el.innerText || "").trim().length > 10);
      if (found.length > cards.length) cards = found;
    }
    const idx = Math.max(0, Number(opts.index) || 0);
    if (!cards.length || idx >= cards.length) {
      return { ok: false, opened: false, total: cards.length, index: idx,
               reason: cards.length ? "index 超出范围" : "没找到岗位卡片" };
    }
    const card = cards[idx];
    // 把这张卡片对应的岗位标识带回去:列表接口不含描述,后台需要知道
    // "刚点开的这张卡片对应哪条记录"。链接里的 id 与接口 encryptJobId 不一定一致,
    // 所以标题+公司作为兜底匹配键。
    const link = card.querySelector('a[href*="job_detail"]');
    const m = link && String(link.href || "").match(/job_detail\/([^.?/]+)/);
    const label = [
      (card.querySelector(".job-name") || {}).innerText,
      (card.querySelector(".company-name") || {}).innerText,
    ].map((x) => String(x || "").replace(/\s+/g, " ").trim()).filter(Boolean);

    // 关键:BOSS 的卡片选中监听挂在指针/鼠标事件上,单纯 el.click() **不会切换选中**
    // (实测:自动点开全部无效,只有用户手动点才切)。这里派发完整事件序列。
    const target = card.querySelector(".job-card-left, .job-name, a") || card;
    const rect = target.getBoundingClientRect
      ? target.getBoundingClientRect()
      : { left: 0, top: 0, width: 0, height: 0 };
    const cx = rect.left + Math.max(2, rect.width / 2);
    const cy = rect.top + Math.max(2, rect.height / 2);
    const mk = (Ctor, type, extra) => {
      try {
        return new Ctor(type, Object.assign({
          bubbles: true, cancelable: true, view: window,
          clientX: cx, clientY: cy, button: 0, buttons: 1,
        }, extra || {}));
      } catch (e) { return null; }
    };
    const fire = (ev) => { if (ev) target.dispatchEvent(ev); };

    card.scrollIntoView({ block: "nearest" });
    fire(mk(PointerEvent, "pointerover", { pointerId: 1, pointerType: "mouse" }));
    fire(mk(PointerEvent, "pointerdown", { pointerId: 1, pointerType: "mouse" }));
    fire(mk(MouseEvent, "mousedown"));
    fire(mk(PointerEvent, "pointerup", { pointerId: 1, pointerType: "mouse" }));
    fire(mk(MouseEvent, "mouseup"));
    // 阻止链接跳转:只想要 SPA 的选中行为
    const clickEv = mk(MouseEvent, "click");
    if (clickEv) {
      target.addEventListener("click", (e) => { if (e.target === target) e.preventDefault(); }, { once: true });
      target.dispatchEvent(clickEv);
    }
    return { ok: true, opened: true, total: cards.length, index: idx,
             job_id: m ? m[1] : "", title: label[0] || "", company: label[1] || "" };
  }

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

  if (action === "check") {
    // 校验上一次点开是否真的切换了选中项。不校验就会"静默失败":
    // 看起来在补描述,实际一条都没换(实测 el.click() 就是这样)。
    const active = document.querySelector(
      ".job-card-box.active, .job-card-box.selected, .job-card-wrapper.active");
    return {
      ok: true,
      detailTitle: firstText(TITLE_SELECTORS),
      detailDescLen: description.length,
      activeTitle: active ? String(active.innerText || "").replace(/\s+/g, " ").trim().slice(0, 60) : "",
    };
  }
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
