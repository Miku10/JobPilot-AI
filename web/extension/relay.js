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
        type: "jp_evt",
        kind: String(d.kind || "resp"),
        url: String(d.url || "").slice(0, 500),
        hit: !!d.hit,
        json: d.json,
        seen: d.seen,
        hits: d.hits,
        href: String(d.href || location.href).slice(0, 500),
        frameTop: d.frameTop !== false,
        page: location.href,
        host: location.hostname,
      }, () => { void chrome.runtime.lastError; });
    } catch (e) { /* 响应过大时序列化失败,忽略该条 */ }
  });

  // 让后台知道中继也装上了(与拦截器的心跳分开,便于分别定位)
  try {
    chrome.runtime.sendMessage({ type: "jp_evt", kind: "relay", page: location.href,
                                 host: location.hostname }, () => { void chrome.runtime.lastError; });
  } catch (e) { /* ignore */ }
})();