const DEFAULTS = { endpoint: "http://127.0.0.1:8000", token: "" };
const $ = (id) => document.getElementById(id);

function out(html) { $("out").innerHTML = `<div class="box">${html}</div>`; }

async function loadCfg() {
  const cfg = { ...DEFAULTS, ...(await chrome.storage.sync.get(DEFAULTS)) };
  $("endpoint").value = cfg.endpoint || DEFAULTS.endpoint;
  $("token").value = cfg.token || "";
  return cfg;
}

async function activeTab() {
  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  return tab;
}

// 当前站点名:能读到页面就用映射结果,读不到就留空让用户填
async function initSite() {
  const tab = await activeTab();
  if (!tab || !tab.id) return;
  const r = await chrome.runtime.sendMessage({ type: "probe", tabId: tab.id });
  if (r && r.ok) {
    $("siteName").value = r.siteName || "";
    const cands = (r.candidates || []).map((c) => `${c.sel} ×${c.count} 最长${c.maxLen}`).join("\n");
    const f = r.fields || {};
    out(`当前页:${escapeHtml(r.siteName || r.host)} · 正文 ${r.length} 字符<br/>
      <b>详情区锁定:${r.scoped ? "是" : "否"}</b>(${r.scopeLen || 0} 字符)<br/>
      读到的字段:标题 <code>${escapeHtml(f.title || "空")}</code> · 公司 <code>${escapeHtml(f.company_name || "空")}</code> · 薪资 <code>${escapeHtml(f.salary_text || "空")}</code><br/>
      <details><summary>选择器命中(诊断)</summary><pre style="white-space:pre-wrap;font-size:10.5px">${escapeHtml(cands || "无命中")}</pre></details>`);
  } else {
    out(`读不到此页:${escapeHtml((r && r.error) || "未知原因")}`);
  }
}

function escapeHtml(s) {
  return String(s == null ? "" : s).replace(/[&<>"]/g,
    (m) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[m]));
}

$("go").onclick = async () => {
  const btn = $("go");
  btn.disabled = true; btn.textContent = "采集中…";
  try {
    const tab = await activeTab();
    const siteName = $("siteName").value.trim();
    const r = await chrome.runtime.sendMessage({ type: "capture", tabId: tab.id, siteName });
    if (r && r.ok) {
      const j = r.job || {};
      out(`<span class="ok">已入库</span>
        <div class="kv"><span>岗位</span><b>${escapeHtml(j.title)}</b></div>
        <div class="kv"><span>公司</span><b>${escapeHtml(j.company_name || "—")}</b></div>
        <div class="kv"><span>城市</span><b>${escapeHtml(j.city || "—")}</b></div>
        <div class="kv"><span>薪资</span><b>${escapeHtml(j.salary_display || "面议")}</b></div>
        <div class="kv"><span>来源</span><b>${escapeHtml(r.siteName || "")}${j.status === "updated" ? "(已存在,已更新)" : ""}</b></div>
        <div class="kv"><span>匹配</span><b>${j.matched_queued ? "已排队" : "未触发(先建画像)"}</b></div>`);
    } else {
      out(`<span class="bad">采集失败</span><div>${escapeHtml((r && r.error) || "未知错误")}</div>`);
    }
  } finally {
    btn.disabled = false; btn.textContent = "采集当前页";
  }
};

$("save").onclick = async () => {
  const endpoint = $("endpoint").value.trim().replace(/\/+$/, "") || DEFAULTS.endpoint;
  const token = $("token").value.trim();
  await chrome.storage.sync.set({ endpoint, token });
  // 地址可配置:动态申请该来源的 host 权限(MV3 要求)
  try {
    const origin = new URL(endpoint).origin + "/*";
    await chrome.permissions.request({ origins: [origin] });
  } catch (e) { /* 用户拒绝或地址非法时忽略,采集时会给出明确错误 */ }
  out(`<span class="ok">已保存</span><div>同步地址:${escapeHtml(endpoint)}</div>`);
};

$("test").onclick = async () => {
  const endpoint = ($("endpoint").value.trim() || DEFAULTS.endpoint).replace(/\/+$/, "");
  const token = $("token").value.trim();
  if (!token) { out(`<span class="bad">请先填令牌</span>`); return; }
  out("正在测试…");
  try {
    // 用"过短正文"探测:返回 400 说明地址可达且令牌有效;401 说明令牌不对
    const r = await fetch(endpoint + "/api/v1/capture", {
      method: "POST",
      headers: { "Content-Type": "text/plain;charset=UTF-8" },
      credentials: "omit",
      body: JSON.stringify({ token, page_url: "https://example.com/", text: "x", attested: true,
                             client: "extension", site_name: "连通性测试" }),
    });
    if (r.status === 400) out(`<span class="ok">连接正常</span><div>令牌有效,地址可达。</div>`);
    else if (r.status === 401) out(`<span class="bad">令牌无效</span><div>请回 JobPilot「数据连接」页复制最新令牌。</div>`);
    else out(`<span class="bad">HTTP ${r.status}</span><div>地址可达但返回异常。</div>`);
  } catch (e) {
    out(`<span class="bad">连不上</span><div>${escapeHtml(endpoint)}(${escapeHtml(e.message)})</div>`);
  }
};

loadCfg().then(initSite);
