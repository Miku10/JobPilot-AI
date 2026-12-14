// MAIN world 注入:旁听页面**自己发出**的请求响应。
// 只观察、不构造请求、不改请求头、不读 Cookie;命中岗位接口白名单才把 JSON 回传。
//
// 2026-12-14 修复「拦截器共送来 0 个响应」:
// 旧实现的正则要求 URL 里出现 `zhipin.com`,而站点实际是用**相对路径**
// (形如 /wapi/zpgeek/search/joblist.json?...)调接口的,于是每一条都判定不命中。
// 现在先把 URL 解析成绝对地址,并把匹配改为"只看路径特征",不再依赖域名出现。
(function () {
  const ORIGIN = location.origin;

  const abs = (u) => {
    try {
      return new URL(String(u == null ? "" : u), location.href).href;
    } catch (e) {
      return String(u || "");
    }
  };

  const post = (payload) => {
    try {
      window.postMessage(Object.assign({ __jp_api: 1 }, payload), ORIGIN);
    } catch (e) { /* 响应过大或不可序列化时忽略该条 */ }
  };

  // 心跳:证明"钩子确实装上了"。没有它就无法区分
  // 「没注入」与「注入了但页面没发匹配的请求」。
  // 放量三次:立即、300ms 后、1500ms 后 —— MAIN 与 ISOLATED 是并发注入的,
  // relay 可能晚于钩子就位而漏掉首条。
  const beat = () => post({ kind: "hook", href: location.href,
                             frameTop: window === window.top });

  // 心跳必须放在"是否已挂钩"的判断之前:
  // 扩展重载后页面还开着时,后台会用 chrome.scripting.executeScript 补注入,
  // 那一次注入必须重新发心跳,否则弹窗永远显示"拦截器未收到心跳"。
  beat();
  try { setTimeout(beat, 300); setTimeout(beat, 1500); } catch (e) { /* ignore */ }

  if (window.__jpHooked) return;   // 钩子已装过:不重复包 fetch/XHR,但心跳照发
  window.__jpHooked = true;

  // 岗位列表/详情接口的路径特征(与后端 collector.PLATFORMS 对齐,但按路径匹配)
  const PATTERNS = [
    /\/wapi\/zpgeek\/[^?#]*(joblist|search|jobcard|job)/i,
    /\/wapi\/zpgeek\/joblist/i,
    /\/c\/i\/sou/i,
    /\/api\/[^?#]*(job|search|position|work)/i,
  ];

  const isHit = (url) => {
    try {
      return PATTERNS.some((re) => re.test(url));
    } catch (e) {
      return false;
    }
  };

  let seenCount = 0;
  let hitCount = 0;
  const DIAG_LIMIT = 40;   // 非命中响应只回传前 40 条,避免刷爆消息通道

  const handle = (rawUrl, text) => {
    const url = abs(rawUrl);
    if (!url) return;
    if (!seenCount) beat();   // 第一次真的抓到响应,补一次心跳
    seenCount += 1;
    const hit = isHit(url);

    if (!text || text.length > 4_000_000) {
      if (hit || seenCount <= DIAG_LIMIT) post({ kind: "resp", url: url.slice(0, 500), hit: false });
      return;
    }

    let obj = null;
    try {
      obj = JSON.parse(text);
    } catch (e) {
      obj = null;
    }
    if (!obj) {
      if (hit || seenCount <= DIAG_LIMIT) post({ kind: "resp", url: url.slice(0, 500), hit: false });
      return;
    }

    if (hit) hitCount += 1;
    if (!hit && seenCount > DIAG_LIMIT) return;
    post({ kind: "resp", url: url.slice(0, 500), hit, json: hit ? obj : undefined,
           seen: seenCount, hits: hitCount });
  };

  // --- fetch ---
  const _fetch = window.fetch;
  if (typeof _fetch === "function") {
    window.fetch = function (input, init) {
      const url = typeof input === "string" ? input : (input && input.url) || "";
      const p = _fetch.apply(this, arguments);
      try {
        p.then((res) => {
          try {
            // 只读白名单接口(以及早期少量诊断样本)的 body
            if (isHit(abs(url)) || seenCount <= DIAG_LIMIT) {
              res.clone().text().then((t) => handle(url, t)).catch(() => {});
            }
          } catch (e) { /* ignore */ }
        }).catch(() => {});
      } catch (e) { /* ignore */ }
      return p;
    };
  }

  // --- XMLHttpRequest ---
  const _open = XMLHttpRequest.prototype.open;
  const _send = XMLHttpRequest.prototype.send;
  XMLHttpRequest.prototype.open = function (method, url) {
    this.__jpUrl = url;
    return _open.apply(this, arguments);
  };
  XMLHttpRequest.prototype.send = function () {
    this.addEventListener("load", () => {
      try {
        let text = null;
        if (this.responseType === "" || this.responseType === "text") text = this.responseText;
        else if (this.responseType === "json") text = JSON.stringify(this.response);
        if (text == null) return;
        handle(this.__jpUrl || this.responseURL || "", text);
      } catch (e) { /* ignore */ }
    });
    return _send.apply(this, arguments);
  };

  window.__jpOn = true;
})();