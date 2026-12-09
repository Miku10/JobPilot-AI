"""采集桥页(HTTPS 站点 → HTTP 本地服务)。

为什么需要它:BOSS/智联是 https 页面,Chrome 禁止 https 页面向 http 地址发起
fetch/XHR(混合内容,连 http://127.0.0.1 也拦),所以书签里的 fetch 必然失败。

顶层导航(window.open)不受该限制。桥页本身是 http 页面,它与同源服务通信没有障碍;
书签通过 postMessage(浏览器内消息通道,不经过网络)把正文交给桥页,由桥页提交入库。

数据不进 URL 查询串,因此不会出现在浏览器历史或服务访问日志里。
"""
from __future__ import annotations

CAPTURE_INBOX_HTML = """<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="robots" content="noindex,nofollow">
<title>JobPilot 采集</title>
<style>
  :root { color-scheme: light dark; }
  body { font-family: system-ui, "Microsoft YaHei", sans-serif; margin: 0; padding: 20px 18px 26px;
         background: #f6f7fb; color: #16203a; }
  .wrap { max-width: 560px; margin: 0 auto; }
  h3 { margin: 0 0 6px; font-size: 16px; letter-spacing: -.01em; }
  .sub { color: #55607a; font-size: 12.5px; line-height: 1.7; margin: 0 0 14px; }
  .card { background: #fff; border: 1px solid #dfe4ee; border-radius: 12px; padding: 14px 16px;
          box-shadow: 0 1px 2px rgba(12,18,40,.06); }
  .row { display: flex; justify-content: space-between; gap: 12px; padding: 7px 0;
         border-bottom: 1px solid #eef1f7; font-size: 12.5px; }
  .row:last-child { border-bottom: 0; }
  .k { color: #6b7590; flex: none; }
  .v { text-align: right; word-break: break-all; font-weight: 600; }
  .ok { color: #087f63; } .bad { color: #b3261e; }
  .btn { appearance: none; border: 0; border-radius: 9px; padding: 8px 14px; font-size: 12.5px;
         font-weight: 700; background: #4557d8; color: #fff; cursor: pointer; }
  .btn.sec { background: #eef0f8; color: #33405c; }
  .acts { display: flex; gap: 8px; margin-top: 14px; }
  textarea { width: 100%; box-sizing: border-box; min-height: 120px; margin-top: 10px;
             font: 12px/1.6 Consolas, monospace; color: #33405c; border: 1px solid #dfe4ee;
             border-radius: 8px; padding: 8px; background: #fbfcfe; }
</style>
</head>
<body>
<div class="wrap">
  <h3 id="t">等待页面投递…</h3>
  <p class="sub" id="s">在招聘网站岗位详情页点击「JobPilot 采集此页」书签即可。本页只接收正文并提交到本机服务,不读取 Cookie。</p>
  <div class="card" id="c"></div>
  <div class="acts">
    <button class="btn" id="retry" hidden>重新提交</button>
    <button class="btn sec" onclick="close()">关闭</button>
  </div>
  <textarea id="raw" hidden placeholder="投递失败时,可全选这里的正文,回到 JobPilot「采集器」粘贴"></textarea>
</div>
<script>
var last = null;

function show(title, sub, rows, cls) {
  document.getElementById("t").textContent = title;
  document.getElementById("s").textContent = sub;
  document.getElementById("c").innerHTML = (rows || []).map(function (r) {
    return '<div class="row"><span class="k">' + esc(r[0]) + '</span><span class="v ' + (r[2] || "") + '">' + esc(r[1]) + "</span></div>";
  }).join("");
  document.getElementById("retry").hidden = !last || cls === "ok";
}

function esc(x) {
  return String(x == null ? "" : x).replace(/[&<>"]/g, function (m) {
    return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[m];
  });
}

async function submit(d) {
  last = d;
  var txt = String(d.text || "");
  if (txt.length < 20) { show("收到的内容太短", "请在岗位详情页(不是列表页)点击书签。", [], "bad"); return; }
  show("正在提交…", "目标:本机的 JobPilot 服务", [["正文长度", txt.length + " 字符"]]);
  try {
    var r = await fetch("/api/v1/capture", {
      method: "POST",
      headers: { "Content-Type": "text/plain;charset=UTF-8" },
      credentials: "same-origin",
      body: JSON.stringify({
        token: d.token,
        page_url: d.page_url,
        page_title: d.page_title,
        text: txt,
        attested: true
      })
    });
    var t = await r.text();
    var j; try { j = JSON.parse(t); } catch (e) { j = { message: t.slice(0, 160) }; }
    var body = (j && j.detail && typeof j.detail === "object") ? j.detail : j;
    if (r.status === 200 && body && body.ok) {
      show("已采集入库", body.status === "updated" ? "该岗位已存在,已更新采集时间" : (body.note || "已进入岗位库"), [
        ["岗位", body.title],
        ["公司", body.company_name || "—"],
        ["城市", body.city || "—"],
        ["薪资", body.salary_display || "面议"],
        ["来源", body.source_name || "—", "ok"],
        ["匹配", body.matched_queued ? "已排队" : "未触发(还没有求职画像)"]
      ], "ok");
      document.getElementById("raw").hidden = false;
      document.getElementById("raw").value = txt;
    } else if (r.status === 401) {
      show("令牌无效", "服务可能重装或令牌已重置。请回到 JobPilot「数据连接」重新拖书签,或用「采集器」粘贴。",
           [["状态", "401", "bad"]], "bad");
      document.getElementById("raw").hidden = false;
      document.getElementById("raw").value = txt;
    } else {
      show("采集失败 (" + r.status + ")", body.message || JSON.stringify(body).slice(0, 160),
           [["状态", String(r.status), "bad"]], "bad");
      document.getElementById("raw").hidden = false;
      document.getElementById("raw").value = txt;
    }
  } catch (e) {
    show("提交失败", "无法连接本机服务:" + e, [["错误", String(e), "bad"]], "bad");
    document.getElementById("raw").hidden = false;
    document.getElementById("raw").value = txt;
  }
}

/** 供书签投递;也便于自动化测试直接调用 */
window.__jobpilotInboxHandle = function (d) { return submit(d); };

window.addEventListener("message", function (ev) {
  var d = ev.data || {};
  if (d && d.__jobpilot_ping === 1) {
    // 书签侧可能晚于本页 ready 才挂上监听,收到 ping 就重发一次
    try { if (window.opener) window.opener.postMessage({ __jobpilot_ready: 1 }, "*"); } catch (e) {}
    return;
  }
  if (!d || d.__jobpilot_capture !== 1) return;
  submit(d);
});

// 通知发起页(书签所在标签)本桥页已就绪。只发送一个就绪标志,不含任何数据。
try {
  if (window.opener) window.opener.postMessage({ __jobpilot_ready: 1 }, "*");
} catch (e) { /* 跨源限制不影响投递 */ }

// 无 opener 且 URL 带内容时(手动打开),提示用法
if (!window.opener) {
  document.getElementById("s").textContent =
    "本页等待由书签投递内容。若未自动投递,请回到岗位详情页重新点击书签,或在 JobPilot「采集器」粘贴正文。";
}
</script>
</body>
</html>"""
