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
      <b>详情区锁定:${r.scoped ? "是" : "否"}</b>(${r.scopeLen || 0} 字符)·
      <b>职位描述:${r.descLen || 0} 字</b><br/>
      读到的字段:标题 <code>${escapeHtml(f.title || "空")}</code> · 公司 <code>${escapeHtml(f.company_name || "空")}</code> · 薪资 <code>${escapeHtml(f.salary_text || "空")}</code> · 城市 <code>${escapeHtml(f.city || "空")}</code><br/>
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
  btn.disabled = true; btn.textContent = "采集中…(薪资需等接口,约 6 秒)";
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

// 旁听开关:开启后 background 才缓冲页面自己收到的岗位接口数据并批量上报
const PLATFORM_BY_HOST = [[/zhipin\.com$/i, "boss"], [/zhaopin\.com$/i, "zhaopin"],
                          [/yupao(jz)?\.com$/i, "yupao"]];

async function refreshArm() {
  const btn = $("arm");
  if (!btn) return;
  let st = await chrome.runtime.sendMessage({ type: "status" });
  let injectInfo = null;
  if (st && st.armed) {
    // 打开弹窗就补注入一次:扩展重载/更新后,已在打开状态的页面没有钩子,
    // 靠这一步当场恢复,不需要用户手动刷新页面。
    const tab = await activeTab();
    const p = await chrome.runtime.sendMessage({ type: "ping", tabId: tab && tab.id });
    if (p && p.ok) { st = p; injectInfo = p.injected || null; }
  }
  const s = (st && st.seen) || {};
  const hooked = (s.hooked || 0) > 0;
  const relayed = (s.relays || 0) > 0;
  const injectErr = (injectInfo || []).filter((x) => x[1] !== "ok");
  if (st && st.armed) {
    btn.textContent = "结束旁听并入库";
    btn.className = "primary";
    let line = `旁听中（${st.platform}）· 已缓冲 ${st.buffered || 0} 条 · 已入库 ${st.count || 0} 条`
      + `<br>钩子状态：拦截器${hooked ? "<b>已装上</b>" : "<b style=\"color:#b3261e\">未收到心跳</b>"}`
      + ` · 中继${relayed ? "已装上" : "<b style=\"color:#b3261e\">未收到</b>"}`
      + `<br>本页共看到 <b>${s.total || 0}</b> 个响应，命中岗位接口 <b>${s.hit || 0}</b> 个，解析出岗位 <b>${s.jobs || 0}</b> 条`
      + ((st && st.error) ? `<br><b style="color:#b3261e">操作失败：${escapeHtml(st.error)}</b>` : "");
    if (hooked && relayed && (s.total || 0) === 0) {
      line += `<br>钩子都装上了、页面却没发匹配的接口请求:请确认本页是否真的在列表/详情页,`
        + `或把地址栏里的接口 URL 发给我。`;
    } else if (!hooked || !relayed) {
      line += `<br><b>补注入失败或未生效</b>:请确认本页是 zhipin.com / zhaopin.com / yupao.com 的页面,`
        + `并在 chrome://extensions 里确认插件已启用、无报错。`
        + (injectErr.length ? `<br><span style="color:#b3261e">${injectErr.map((x) => `${x[0]}: ${x[1]}`).join("; ")}</span>` : "");
    } else if ((s.hit || 0) === 0) {
      line += `<br>钩子已装上但没有命中岗位接口。最近看到的:${escapeHtml(s.lastUrl || "无")}`;
    } else {
      line += `<br>最近命中:${escapeHtml(s.lastUrl || "")}`;
    }
    if (s.detailShape) {
      line += `<details><summary>详情接口字段(诊断)</summary>`
        + `<pre style="white-space:pre-wrap;font-size:10px">${escapeHtml(JSON.stringify(s.detailShape, null, 1))}</pre></details>`;
    }
    $("armState").innerHTML = line;
  } else {
    btn.textContent = "开始旁听本页接口（推荐）";
    btn.className = "ghost";
  }
}

$("arm").onclick = async () => {
  const st = await chrome.runtime.sendMessage({ type: "status" });
  if (st && st.armed) {
    const r = await chrome.runtime.sendMessage({ type: "disarm" });
    const err = r && r.error
      ? `<div style="color:#b3261e">上报未成功:${escapeHtml(r.error)}</div>` : "";
    const noDesc = r && r.flushed > 0 && !r.enriched
      ? `<div style="color:#b3261e">自动点开卡片没有生效(详情响应 0 次),这批记录可能仍缺职位描述。`
        + `请在页面上手动点开几个岗位再结束旁听。</div>` : "";
    out(`<span class="ok">已结束旁听</span><div>本次上报 ${r && r.flushed || 0} 批,`
      + `入库 ${r && r.imported || 0} 条,补到描述 ${r && r.enriched || 0} 条。岗位库稍后自动刷新。</div>${noDesc}${err}`);
  } else {
    const tab = await activeTab();
    const host = (tab && tab.url || "").replace(/^https?:\/\//, "").split("/")[0];
    let platform = "boss";
    for (const [re, code] of PLATFORM_BY_HOST) if (re.test(host)) { platform = code; break; }
    await chrome.runtime.sendMessage({ type: "arm", platform, tabId: tab && tab.id,
                                       siteName: $("siteName").value.trim() });
    out(`<span class="ok">已开始旁听，正在重载页面以装上钩子</span>`
      + `<div>页面刷新后请<strong>等列表加载完</strong>，再点插件查看计数；`
      + `需要时向下翻页，每页都会被动收集。</div>`);
  }
  refreshArm();
};

refreshArm();
