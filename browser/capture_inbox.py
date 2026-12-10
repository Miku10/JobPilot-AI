"""采集桥页(HTTPS 站点 → HTTP 本地服务)。

为什么需要它:BOSS/智联是 https 页面,Chrome 禁止 https 页面向 http 地址发起
fetch/XHR(混合内容,连 http://127.0.0.1 也拦),所以书签里的 fetch 必然失败。

顶层导航(window.open)不受该限制。桥页本身是 http 页面,与同源服务通信无障碍;
书签通过 postMessage(浏览器内消息通道,不经过网络)把正文交给桥页。

关键顺序:书签必须**先开本窗口再做任何弹窗**。Chrome 的瞬时用户激活会被
alert/confirm 消耗,激活过期后 window.open 会被弹窗拦截器挡掉
(这是上一版"点了没反应"的真实原因)。因此确认环节放在本页完成,
用户还能在入库前看到解析预览并修改字段。

正文不进 URL 查询串,因此不会出现在浏览器历史或服务访问日志里。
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
  body { font-family: system-ui, "Microsoft YaHei", sans-serif; margin: 0; padding: 18px;
         background: #f6f7fb; color: #16203a; }
  .wrap { max-width: 620px; margin: 0 auto; }
  h3 { margin: 0 0 6px; font-size: 16px; letter-spacing: -.01em; }
  .sub { color: #55607a; font-size: 12.5px; line-height: 1.7; margin: 0 0 12px; }
  .card { background: #fff; border: 1px solid #dfe4ee; border-radius: 12px; padding: 13px 15px;
          box-shadow: 0 1px 2px rgba(12,18,40,.06); margin-bottom: 12px; }
  .row { display: flex; justify-content: space-between; gap: 12px; padding: 6px 0;
         border-bottom: 1px solid #eef1f7; font-size: 12.5px; }
  .row:last-child { border-bottom: 0; }
  .k { color: #6b7590; flex: none; }
  .v { text-align: right; word-break: break-all; font-weight: 600; }
  .ok { color: #087f63; } .bad { color: #b3261e; }
  .btn { appearance: none; border: 0; border-radius: 9px; padding: 9px 15px; font-size: 12.5px;
         font-weight: 700; background: #4557d8; color: #fff; cursor: pointer; }
  .btn.sec { background: #eef0f8; color: #33405c; }
  .btn:disabled { opacity: .55; cursor: default; }
  .acts { display: flex; gap: 8px; flex-wrap: wrap; }
  label { display: block; font-size: 11.5px; color: #55607a; margin: 10px 0 4px; font-weight: 650; }
  input, select, textarea { width: 100%; box-sizing: border-box; height: 32px; padding: 0 9px;
    border: 1px solid #cfd7e6; border-radius: 8px; font-size: 12.5px; background: #fff; color: #16203a; }
  textarea { height: auto; min-height: 96px; padding: 8px; font: 12px/1.6 Consolas, monospace; }
  .grid { display: grid; grid-template-columns: 1fr 1fr; gap: 0 12px; }
  .note { font-size: 11.5px; color: #6b7590; line-height: 1.7; }
  .check { display: flex; gap: 8px; align-items: center; margin: 12px 0; font-size: 12px; color: #55607a; }
  .check input { width: 16px; height: 16px; }
  details { margin-top: 10px; }
  summary { font-size: 12px; color: #55607a; cursor: pointer; }
</style>
</head>
<body>
<div class="wrap">
  <h3 id="t">等待页面投递…</h3>
  <p class="sub" id="s">在招聘网站岗位详情页点击「JobPilot 采集此页」书签即可。本页只接收正文,不读取 Cookie。</p>
  <div id="c"></div>
  <div class="acts" id="acts"></div>
</div>
<script>
var last = null;

function esc(x) {
  return String(x == null ? "" : x).replace(/[&<>"]/g, function (m) {
    return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[m];
  });
}
function head(title, sub) {
  document.getElementById("t").textContent = title;
  document.getElementById("s").textContent = sub;
}
function info(rows, cls) {
  document.getElementById("c").innerHTML = '<div class="card">' + (rows || []).map(function (r) {
    return '<div class="row"><span class="k">' + esc(r[0]) + '</span><span class="v ' + (r[2] || "") + '">' + esc(r[1]) + "</span></div>";
  }).join("") + "</div>";
}

function renderEditor(p, d) {
  head("确认入库前请核对", "识别结果可以逐字段修改;确认后才写入本机岗位库。");
  document.getElementById("c").innerHTML = '<div class="card">'
    + '<div class="grid">'
    + '<div><label>岗位名称</label><input id="fTitle" value="' + esc(p.title) + '"></div>'
    + '<div><label>公司</label><input id="fCompany" value="' + esc(p.company_name || "") + '"></div>'
    + '<div><label>城市</label><input id="fCity" value="' + esc(p.city || "") + '"></div>'
    + '<div><label>薪资</label><input id="fSalary" value="' + esc(p.salary_display || "") + '"></div>'
    + '<div><label>职业类型</label><select id="fTrack">'
    +   '<option value="white_collar"' + (p.career_track !== "blue_collar" ? " selected" : "") + '>白领 / 专业型</option>'
    +   '<option value="blue_collar"' + (p.career_track === "blue_collar" ? " selected" : "") + '>蓝领 / 技能型</option>'
    + '</select></div>'
    + '<div><label>来源</label><input value="' + esc(p.source_name || "") + '" disabled></div>'
    + '</div>'
    + (p.confidence_notes && p.confidence_notes.length
        ? '<div class="note" style="color:#96601c;margin-top:10px">需确认:' + p.confidence_notes.map(esc).join(" · ") + '</div>'
        : '')
    + '<label>岗位正文</label><textarea id="fDesc">' + esc(p.description_text) + '</textarea>'
    + '<label class="check"><input type="checkbox" id="fAttest" checked>'
    + '我确认以上内容是我本人主动获取并有权处理,仅用于个人求职辅助</label>'
    + '</div>';
  document.getElementById("acts").innerHTML =
      '<button class="btn" id="bSave">确认入库</button>'
    + '<button class="btn sec" onclick="close()">放弃</button>';
  document.getElementById("bSave").onclick = function () { save(d); };
}

function fieldVal(id) { var el = document.getElementById(id); return el ? el.value : null; }

async function save(d) {
  var btn = document.getElementById("bSave");
  if (btn) { btn.disabled = true; btn.textContent = "写入中…"; }
  var attest = document.getElementById("fAttest");
  var ov = {};
  if (fieldVal("fTitle")) ov.title = fieldVal("fTitle");
  if (fieldVal("fCompany") !== null) ov.company_name = fieldVal("fCompany");
  if (fieldVal("fCity") !== null) ov.city = fieldVal("fCity");
  if (fieldVal("fSalary")) ov.salary_text = fieldVal("fSalary");
  if (fieldVal("fTrack")) ov.career_track = fieldVal("fTrack");
  if (fieldVal("fDesc")) ov.description_text = fieldVal("fDesc");
  d = Object.assign({}, d, { overrides: ov, attested: attest ? attest.checked : true });
  try {
    var r = await fetch("/api/v1/capture", {
      method: "POST",
      headers: { "Content-Type": "text/plain;charset=UTF-8" },
      credentials: "same-origin",
      body: JSON.stringify({
        token: d.token,
        page_url: d.page_url,
        page_title: d.page_title || "",
        text: d.text,
        attested: d.attested,
        overrides: d.overrides
      })
    });
    var t = await r.text(); var j;
    try { j = JSON.parse(t); } catch (e) { j = { message: t.slice(0, 160) }; }
    var b = (j && j.detail && typeof j.detail === "object") ? j.detail : j;
    if (r.status === 200 && b && b.ok) {
      head("已采集入库", b.status === "updated" ? "该岗位已存在,已更新采集时间" : (b.note || ""));
      info([["岗位", b.title], ["公司", b.company_name || "—"], ["城市", b.city || "—"],
            ["薪资", b.salary_display || "面议"], ["来源", b.source_name || "—", "ok"],
            ["匹配", b.matched_queued ? "已排队" : "未触发(还没有求职画像)"]]);
      document.getElementById("acts").innerHTML =
          '<button class="btn sec" onclick="location.reload()">关闭本页</button>';
    } else if (r.status === 401) {
      head("令牌无效", "服务可能重装或令牌已重置。请回到 JobPilot「数据连接」重新拖书签,或改用「采集器」。");
      info([["状态", "401", "bad"]]);
    } else {
      head("采集失败 (" + r.status + ")", (b && b.message) || JSON.stringify(b).slice(0, 160));
      info([["状态", String(r.status), "bad"]]);
    }
  } catch (e) {
    head("提交失败", "无法连接本机服务:" + e);
    info([["错误", String(e), "bad"]]);
  }
}

async function submit(d) {
  last = d;
  var txt = String(d.text || "");
  if (txt.length < 20) {
    head("收到的内容太短", "请在岗位详情页(不是城市列表页)点击书签。");
    return;
  }
  head("识别中…", "站点:" + (d.page_url || "").replace(/^https?:\\/\\//, "").slice(0, 60));
  info([["正文长度", txt.length + " 字符"]]);
  try {
    var r = await fetch("/api/v1/capture/preview", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      credentials: "same-origin",
      body: JSON.stringify({ token: d.token, text: txt, page_url: d.page_url, page_title: d.page_title || "" })
    });
    if (r.status !== 200) {
      // 预览不可用(例如尚未通过访问门禁):退化为直接提交,不阻塞采集
      renderFallback(d, txt, "预览不可用(可能需要先通过访问门禁),已按原文提交。");
      return;
    }
    renderEditor(await r.json(), d);
  } catch (e) {
    renderFallback(d, txt, "预览调用失败:" + e);
  }
}

function renderFallback(d, txt, why) {
  head("确认入库", why + " 请核对下面正文,确认后再入库。");
  document.getElementById("c").innerHTML = '<div class="card">'
    + '<label>页面正文(共 ' + txt.length + ' 字符,可删掉无关内容)</label>'
    + '<textarea id="fDesc" style="min-height:220px">' + esc(txt) + '</textarea>'
    + '<label class="check"><input type="checkbox" id="fAttest" checked>'
    + '我确认以上内容是我本人主动获取并有权处理,仅用于个人求职辅助</label></div>';
  document.getElementById("acts").innerHTML =
      '<button class="btn" id="bSave">确认入库</button>'
    + '<button class="btn sec" onclick="close()">放弃</button>';
  document.getElementById("bSave").onclick = function () {
    var box = document.getElementById("fDesc");
    save(Object.assign({}, d, { text: box ? box.value : txt }));
  };
}

/** 供书签投递;也便于自动化测试直接调用 */
window.__jobpilotInboxHandle = function (d) { return submit(d); };

window.addEventListener("message", function (ev) {
  var d = ev.data || {};
  if (d && d.__jobpilot_ping === 1) {
    try { if (window.opener) window.opener.postMessage({ __jobpilot_ready: 1 }, "*"); } catch (e) {}
    return;
  }
  if (!d || d.__jobpilot_capture !== 1) return;
  // 只接受本站打开的窗口投递
  if (ev.origin !== location.origin && ev.source !== window.opener) return;
  submit(d);
});

try {
  if (window.opener) window.opener.postMessage({ __jobpilot_ready: 1 }, "*");
} catch (e) { /* 不影响投递 */ }

if (!window.opener) {
  document.getElementById("s").textContent =
    "本页由书签自动打开。若未自动投递,请回到岗位详情页重新点击书签;或在 JobPilot「采集器」粘贴正文。";
}
</script>
</body>
</html>"""
