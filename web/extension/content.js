// 读取当前页面"用户能看到的文字",不做任何自动化操作。
// 约束:不读 document.cookie、不读 localStorage、不读任何凭证。
(function () {
  function visibleText() {
    const sel = ["article", "main", ".job-detail", ".job-description", ".job-sec",
      "#job-detail", ".position-detail", ".job-info", ".content", ".job-detail-box"];
    for (const s of sel) {
      const el = document.querySelector(s);
      if (el && (el.innerText || "").length > 200) return el.innerText;
    }
    return document.body ? document.body.innerText : "";
  }

  function jobLinks() {
    // 列表页:收集当前页可见的岗位详情链接(仅展示用,由用户决定是否逐个采集)
    const out = [];
    const seen = new Set();
    document.querySelectorAll("a[href*='job_detail'], a[href*='/job/']").forEach((a) => {
      const href = a.href;
      if (!href || seen.has(href)) return;
      const text = (a.innerText || "").trim().replace(/\s+/g, " ");
      if (text.length < 4) return;
      seen.add(href);
      out.push({ url: href, title: text.slice(0, 80) });
    });
    return out.slice(0, 40);
  }

  const text = (visibleText() || "")
    .replace(/[ \t\u3000]+/g, " ")
    .replace(/\n{3,}/g, "\n\n")
    .slice(0, 20000);

  return {
    ok: true,
    url: location.href,
    host: location.hostname,
    title: document.title || "",
    text,
    length: text.length,
    links: jobLinks(),
  };
})();
