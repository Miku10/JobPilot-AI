// ISOLATED world:把 MAIN world 旁听到的结构化响应转给后台。
// 仅当后台处于"已授权采集"状态时后台才会接收,插件不主动发任何请求。
(function () {
  if (window.__jpRelay) return;
  window.__jpRelay = true;

  window.addEventListener("message", (ev) => {
    if (ev.source !== window) return;
    const d = ev.data;
    if (!d || d.__jp_api !== 1) return;
    try {
      chrome.runtime.sendMessage({
        type: "api_payload",
        url: String(d.url || "").slice(0, 500),
        json: d.json,
        page: location.href,
        host: location.hostname,
      }, () => { void chrome.runtime.lastError; });
    } catch (e) { /* 响应过大时序列化失败,忽略该条 */ }
  });
})();
