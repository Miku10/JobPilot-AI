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
    ".job-detail-box", ".job-detail-text", ".job-sec-text", ".job-description",
    ".position-detail", ".markdown-detail", ".job-agent-text", ".job-detail-box .text",
    ".detail-content",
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
    const ANCHOR = /(职位描述|岗位职责|工作内容|职位介绍|岗位描述)/;
    // 按钮行是整行匹配;公司信息/工作地址这类可能带尾巴(如「公司信息 不需要融资 100-499人」),
    // 所以按包含判断
    const STOP_EXACT = /^(去\s*App|去APP|前往\s*App|下载\s*App|下载BOSS直聘|与?BOSS随时沟通|BOSS随时沟通|收藏|已收藏|立即沟通|继续沟通|我要沟通|举报|微信扫码分享|扫码分享|分享|相关职位|查看更多.*|展开全部|收起|返回顶部)$/i;
    const STOP_HAS = /(公司信息|公司简介|工作地址|联系地址|免责声明|附近公司|相似职位)/;

    // 从锚点处切出正文,并在按钮行截断
    const sliceFrom = (t) => {
      const lines = String(t || "").split("\n").map((s) => s.trim()).filter(Boolean);
      const i = lines.findIndex((l) => l.length <= 14 && ANCHOR.test(l));
      const body = i >= 0 ? lines.slice(i + 1) : lines;
      const kept = [];
      for (const l of body) {
        if (kept.length >= 3 && (STOP_HAS.test(l) && l.length <= 40)) break;
        if (l.length <= 24 && STOP_EXACT.test(l)) continue;   // 跳过按钮/推广行
        kept.push(l);
      }
      return { text: kept.join("\n"), anchored: i >= 0 };
    };

    const found = [];
    // 1) 显式的描述容器:整块文本直接算候选(不要求标题开头)
    for (const sel of DESC_SELECTORS) {
      document.querySelectorAll(sel).forEach((el) => {
        const t = String(el.innerText || "").trim();
        if (t.length >= 20) found.push(t);
      });
    }
    // 2) 全页扫描:只要**前 400 字内出现锚点**就算候选。
    //    实测 BOSS 详情容器开头是「想要什么工作 / 添加求职意向 / 元 / 长沙 / 3-5年」
    //    这类菜单文字,锚点在中间 —— 上一版要求"以标题开头",
    //    结果 633 字的容器被判成 0 字(用户截图里正是这个)。
    document.querySelectorAll("div,section,article").forEach((el) => {
      const t = String(el.innerText || "").trim();
      if (t.length < 40 || t.length > 20000) return;
      if (!ANCHOR.test(t.slice(0, 400))) return;
      found.push(t);
    });
    if (!found.length) return "";

    const scored = found.map((t) => {
      const s = sliceFrom(t);
      return {
        body: s.text, anchored: s.anchored,
        score: s.text.length + (s.text.match(/\d+[、.．]/g) || []).length * 40,
      };
    }).filter((x) => x.body.length >= 20);
    if (!scored.length) return "";
    scored.sort((a, b) => (Number(b.anchored) - Number(a.anchored)) || (b.score - a.score));
    return scored[0].body.slice(0, 8000);
  };

  const description = pickDescription();

  // 诊断:当描述为 0 字时,必须能看出是"没有详情容器"还是"锚点没命中"。
  // 上一轮就是卡在只能看到 0,看不到原因。
  const descDiag = (() => {
    let box = "";
    for (const sel of DESC_SELECTORS) {
      const el = document.querySelector(sel);
      const t = el ? String(el.innerText || "").trim() : "";
      if (t.length > box.length) box = t;
    }
    const A = /(职位描述|岗位职责|工作内容|职位介绍|岗位描述)/;
    return {
      boxLen: box.length,
      anchorAt: box.search(A),
      picked: description.length,
      sample: box.replace(/\s+/g, " ").slice(0, 70),
    };
  })();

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
    descDiag,                       // 描述为 0 时的原因线索
    candidates,                // 每个候选选择器的命中数与最大文字量(诊断用)
    files: { url: location.href, docTitle: document.title || "" },
    fields,
  };
})();
