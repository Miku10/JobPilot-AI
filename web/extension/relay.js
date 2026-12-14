// ISOLATED world:把 MAIN world 旁听到的结构化响应转给后台。
// 仅当后台处于"已授权采集"状态时后台才会接收,插件不主动发任何请求。
(function () {
  const send = (msg) => {
    try {
      chrome.runtime.sendMessage(msg, () => { void chrome.runtime.lastError; });
    } catch (e) { /* SW 未就绪或序列化失败,忽略该条 */ }
  };

  // 中继心跳:必须在"是否已装"判断之前。
  // 扩展重载后页面仍开着时,后台会用 chrome.scripting.executeScript 补注入,
  // 那一次必须重新告诉后台"中继在这里",否则弹窗会一直显示"中继未收到"。
  send({ type: "jp_evt", kind: "relay", page: location.href, host: location.hostname });

  if (window.__jpRelay) return;   // 监听器只装一次
  window.__jpRelay = true;

  window.addEventListener("message", (ev) => {
    if (ev.source !== window) return;
    const d = ev.data;
    if (!d || d.__jp_api !== 1) return;
    send({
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
    });
  });
})();
