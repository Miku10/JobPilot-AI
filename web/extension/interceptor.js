// MAIN world 注入:旁听页面**自己发出**的请求响应。
// 只观察、不构造请求、不改请求头、不读 Cookie;命中岗位接口白名单才把 JSON 回传。
(function () {
  if (window.__jpHooked) return;
  window.__jpHooked = true;

  // 与后端 collector.PLATFORMS 的 patterns 保持一致
  const PATTERNS = [
    /zhipin\.com\/wapi\/zpgeek\/(search|job)\/?(joblist|list)/i,
    /zhaopin\.com\/c\/i\/sou/i,
    /zhaopin\.com\/api\/(job|search)/i,
    /yupao.*?\/api\/.*?(job|work)/i,
  ];

  const post = (url, json) => {
    try {
      window.postMessage({ __jp_api: 1, url, json }, location.origin);
    } catch (e) { /* 序列化失败忽略 */ }
  };

  const handle = (url, text) => {
    if (!url || !PATTERNS.some((re) => re.test(url))) return;
    if (!text || text.length > 4_000_000) return;
    try {
      const obj = JSON.parse(text);
      // 只回传结构化数据;体积控制由接收侧再做一次裁剪
      post(url, obj);
    } catch (e) { /* 非 JSON 忽略 */ }
  };

  const _fetch = window.fetch;
  if (typeof _fetch === "function") {
    window.fetch = function (input, init) {
      const url = typeof input === "string" ? input : (input && input.url) || "";
      return _fetch.apply(this, arguments).then((res) => {
        try {
          res.clone().text().then((t) => handle(url, t)).catch(() => {});
        } catch (e) { /* ignore */ }
        return res;
      });
    };
  }

  const _open = XMLHttpRequest.prototype.open;
  const _send = XMLHttpRequest.prototype.send;
  XMLHttpRequest.prototype.open = function (method, url) {
    this.__jpUrl = url;
    return _open.apply(this, arguments);
  };
  XMLHttpRequest.prototype.send = function () {
    this.addEventListener("load", () => {
      try {
        if (this.responseType === "" || this.responseType === "text") {
          handle(this.__jpUrl, this.responseText);
        }
      } catch (e) { /* ignore */ }
    });
    return _send.apply(this, arguments);
  };

  window.__jpOn = true;
})();
